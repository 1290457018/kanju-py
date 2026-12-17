"""播放线路解析 + 容灾（纯标准库移植自 playback/lines.js + _seg_probe.js）。

核心流程（resolve_with_failover）：
  上游拿线路清单 → 规范化/排序 → 逐条（换票）→ 探测（HTTP 非 2xx 跳过、
  占位图/HTML 判无效）→ 解析 PMT/NAL 得编码（HEVC 标记 playable=False）→
  选择「确认可播 > 编码未知 > HEVC 兜底」，全失败才回退 HEVC。

上游 client 由调用方注入，需提供 call(method, path, opts) -> {'data': ...}
（与 JS upstream.call 同形）。缓存简化为进程内 TTL 字典，不落盘。

对外接口：
    resolve_with_failover(token, upstream_client, **opts) -> dict
    probe(url, ...) / probe_segment(...) / probe_single_packet(...)
    normalize_line(...) / rank_line(...) / parse_master(...) / to_playback_info(...)
"""
from __future__ import annotations

import concurrent.futures
import re
import time
from urllib.parse import urljoin, urlsplit

from codec import detect as detect_from_bytes, find_ts_offset, detect_from_ts_nal, is_placeholder

UA = ("Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36")
PROBE_TIMEOUT_MS = 8000
SNIFF_TIMEOUT_MS = 25000
SEG_BYTES = 8192
REFERER_TRIES = [None, "https://www.toutiao.com/", "https://www.bilibili.com/", "https://kanju.ai/"]

SOURCE_LABEL = {
    "lv3": "官方S", "lv2": "官方Z", "bytedance": "官方B", "rrys": "官方R",
    "dong": "官方D", "Dong": "官方D", "cloudflare": "海外C",
    "cloudflare-4k": "海外4K", "bilibili": "B站", "huo": "官方V",
    "lv5": "限时4K", "youku": "优酷",
}
PROVIDER_LABEL = {
    "bytedance": "官方B", "bytevod-lv3": "官方S", "bytevod-lv2": "官方Z",
    "official-r": "官方R", "dong": "官方D", "bytevod-cloudflare": "海外C",
    "bytevod-cloudflare-4k": "海外4K", "official-hot-playback": "B站",
}
_LANG_RE = re.compile(r"·\s*(粤语|普通话|国语|台配|日语|英语|韩语)\s*$")
_BYTERANGE_RE = re.compile(r"^#EXT-X-BYTERANGE:\s*(\d+)(?:@(\d+))?/i")


# ── 简化缓存：进程内 TTL，不落盘 ──────────────────────────────────────────
class _TTLCache:
    def __init__(self):
        self.hevc: dict[str, float] = {}
        self.fail: dict[str, tuple[str, float]] = {}
        self.lines: dict[str, list] = {}
        self.lines_max = 300
        self.hevc_ttl = 30 * 60
        self.fail_ttl = 45

    def is_hevc(self, provider):
        t = self.hevc.get(provider)
        if t and t > time.time():
            return True
        self.hevc.pop(provider, None)
        return False

    def mark_hevc(self, provider):
        self.hevc[provider] = time.time() + self.hevc_ttl

    def fail_cached(self, provider):
        v = self.fail.get(provider)
        if v and v[1] > time.time():
            return v[0]
        self.fail.pop(provider, None)
        return None

    def mark_fail(self, provider, error):
        self.fail[provider] = (error, time.time() + self.fail_ttl)

    def clear(self):
        self.hevc.clear()
        self.fail.clear()

    @staticmethod
    def is_structural_error(err):
        if not err:
            return False
        return "返回 HTML 而非媒体流" in str(err) or bool(re.match(r"^HTTP 4\d\d$", str(err)))


LINE_CACHE = _TTLCache()


# ── 线路规范化与排序 ────────────────────────────────────────────────────────
def parse_label(raw):
    s = str(raw or "").strip()
    m = _LANG_RE.search(s)
    lang = m.group(1) if m else None
    base = s[:s.rfind(m.group(0))].strip() if m else s
    if re.search(r"AI\s*4K", base, re.I):
        quality = "AI4K"
    elif re.search(r"4K", base, re.I):
        quality = "4K"
    elif "1080" in base:
        quality = "1080P"
    elif "720" in base:
        quality = "720P"
    elif "高清" in base:
        quality = "高清"
    else:
        quality = None
    if "限时" in base:
        family = "限时"
    elif "官方" in base:
        family = "官方"
    elif base in ("优酷", "爱奇艺", "腾讯视频", "芒果TV", "哔哩哔哩"):
        family = "平台"
    else:
        family = "其他"
    return {"base": base, "lang": lang, "quality": quality, "family": family}


def normalize_line(l: dict) -> dict:
    raw_label = l.get("display_label") or l.get("label")
    meta = parse_label(raw_label)
    url = str(l.get("url") or "")
    is_ticket = url.startswith("resolve://")
    provider = l.get("provider_id") or l.get("provider")
    play_from = l.get("play_from")
    return {
        "id": l.get("playback_source_id") or l.get("id"),
        "provider": provider,
        "label": raw_label,
        "baseLabel": meta["base"],
        "lang": meta["lang"],
        "quality": meta["quality"],
        "family": meta["family"],
        "playFrom": play_from,
        "sourceLabel": SOURCE_LABEL.get(play_from) or SOURCE_LABEL.get(str(play_from or "").lower())
                       or PROVIDER_LABEL.get(provider) or play_from,
        "urlKind": l.get("url_kind"),
        "resolveMode": l.get("resolve_mode"),
        "needsResolve": bool(l.get("resolve_required") is True or l.get("url_kind") == "resolve_ticket" or is_ticket),
        "url": None if is_ticket else l.get("url"),
        "ticket": url[10:] if is_ticket else None,
        "selected": bool(l.get("selected")),
        "weight": l.get("preference_weight") or 0,
        "minLevel": l.get("minimum_user_level") or 0,
        "isOfficial": l.get("isOfficial") is True,
    }


def rank_line(l: dict) -> int:
    official = 1 if l.get("resolveMode") == "parse" else 0
    label = str(l.get("label") or "")
    res = 3 if re.search(r"4K", label, re.I) else 2 if re.search(r"1080", label, re.I) \
        else 1 if re.search(r"720", label, re.I) else 0
    return official * 1000 + res * 100 + min(99, round((l.get("weight") or 0) / 20))


def sort_final(a, b):
    av = 0 if a.get("playable") is False else 1
    bv = 0 if b.get("playable") is False else 1
    if av != bv:
        return bv - av
    return rank_line(b) - rank_line(a)


def is_official_line(l: dict) -> bool:
    return (l.get("resolveMode") == "parse" or l.get("isOfficial") is True
            or "官方" in str(l.get("label") or l.get("sourceLabel") or ""))


def parse_master(text: str) -> list[dict]:
    lines = [s.strip() for s in text.split("\n") if s.strip()]
    variants = []
    for i, line in enumerate(lines):
        if not line.startswith("#EXT-X-STREAM-INF"):
            continue
        bw = int((re.search(r"BANDWIDTH=(\d+)", line) or [0, 0])[1] or 0)
        m = re.search(r"RESOLUTION=([\dx]+)", line)
        uri = lines[i + 1] if i + 1 < len(lines) and not lines[i + 1].startswith("#") else None
        if uri:
            variants.append({"bandwidth": bw, "resolution": m.group(1) if m else None, "uri": uri})
    return variants


# ── HTTP 取字节（http.client，跟随重定向） ─────────────────────────────────
def _http_get(url, headers, timeout, max_bytes=None, max_hops=5):
    import http.client
    hops = 0
    u = url
    while True:
        p = urlsplit(u)
        scheme = p.scheme.lower()
        if scheme not in ("http", "https"):
            raise ValueError("bad protocol")
        port = p.port or (443 if scheme == "https" else 80)
        path = p.path or "/"
        if p.query:
            path += "?" + p.query
        conn = (http.client.HTTPSConnection(p.hostname, port, timeout=timeout) if scheme == "https"
                else http.client.HTTPConnection(p.hostname, port, timeout=timeout))
        try:
            conn.request("GET", path, headers=headers)
            res = conn.getresponse()
            loc = res.getheader("location")
            if 300 <= res.status < 400 and loc:
                res.read()
                hops += 1
                if hops > max_hops:
                    raise RuntimeError("too many redirects")
                u = urljoin(u, loc)
                continue
            data = res.read(max_bytes) if max_bytes else res.read()
            return {"status": res.status, "headers": {k.lower(): v for k, v in res.getheaders()},
                    "data": data, "final_url": u}
        finally:
            try:
                conn.close()
            except Exception:
                pass


def _fetch_limited(url, headers, timeout, max_bytes):
    """返回 (status, data)；超时/异常返回 (0, b'')。"""
    try:
        r = _http_get(url, headers, timeout, max_bytes=max_bytes)
        return r["status"], r["data"]
    except Exception:
        return 0, b""


def fetch_range(url: str, referer: str | None, start: int, length: int) -> dict:
    """_seg_probe.fetchRange：按 Range 取分片字节。"""
    headers = {"user-agent": UA, "referer": referer or "", "range": f"bytes={start}-{start + length - 1}",
               "accept": "*/*"}
    try:
        r = _http_get(url, headers, timeout=4, max_bytes=length)
        ok = r["status"] == 200 or r["status"] == 206
        return {"ok": ok, "status": r["status"], "bytes": r["data"] if ok else None}
    except Exception:
        return {"ok": False, "status": 0, "bytes": None}


def pick_first_segment(lines: list[str], base_url: str) -> dict | None:
    """_seg_probe.pickFirstSegment：首个分片行 + 其前序 BYTERANGE。"""
    seg_idx = -1
    for i, t in enumerate(lines):
        if t and not t.startswith("#"):
            seg_idx = i
            break
    if seg_idx < 0:
        return None
    try:
        href = urljoin(base_url, lines[seg_idx].strip())
    except Exception:
        return None
    byterange = None
    running = 0
    for k in range(seg_idx):
        t = lines[k].strip()
        if not t.lower().startswith("#ext-x-byterange:"):
            continue
        m = re.match(r"^#EXT-X-BYTERANGE:\s*(\d+)(?:@(\d+))?", t, re.I)
        if not m:
            continue
        length = int(m.group(1))
        off = int(m.group(2)) if m.group(2) is not None else None
        if off is not None:
            running = off
        byterange = {"length": length, "offset": off if off is not None else running,
                     "implicit": off is None}
    return {"href": href, "byterange": byterange}


def _seg_result(ok=True, **kw):
    out = {"ok": ok, "codecs": None, "codecLabel": None, "hevc": False,
           "container": None, "byterange": None, "tsOffset": None, "error": None}
    out.update(kw)
    return out


def _apply_detection(out, det, ts_offset=None):
    out["codecs"] = det["codec"]
    out["codecLabel"] = det["label"]
    out["hevc"] = det["hevc"]
    out["container"] = det.get("container") or "ts"
    if ts_offset is not None:
        out["tsOffset"] = ts_offset
    return out


def probe_segment(seg_url: str, referer: str | None, byterange: dict | None) -> dict:
    """_seg_probe.probeSegment：8KB 探测，先按 BYTERANGE 偏移，再扫 TS 边界。"""
    out = _seg_result(byterange=byterange)
    start = (byterange or {}).get("offset") or 0
    length = max(SEG_BYTES, min((byterange or {}).get("length") or SEG_BYTES, SEG_BYTES))
    r = fetch_range(seg_url, referer, start, length)
    if not r["ok"]:
        out.update(ok=False, error=f"分片 HTTP {r['status']}")
        return out
    b = r["bytes"] or b""
    det = detect_from_bytes(b)
    if det:
        return _apply_detection(out, det, start)

    off = find_ts_offset(b)
    if off >= 0:
        sub = b[off:]
        det = detect_from_bytes(sub) or detect_from_ts_nal(sub)
        if det:
            return _apply_detection(out, det, start + off)

    if is_placeholder(b):
        if start != 0:  # BYTERANGE 偏移可能写错，从 0 再拉一次
            r2 = fetch_range(seg_url, referer, 0, SEG_BYTES)
            if r2["ok"]:
                b2 = r2["bytes"] or b""
                off2 = find_ts_offset(b2)
                sub2 = b2[off2:] if off2 >= 0 else b2
                det2 = detect_from_bytes(sub2) or detect_from_ts_nal(sub2)
                if det2:
                    return _apply_detection(out, det2, off2 if off2 >= 0 else 0)
        out.update(ok=False, error="分片返回占位图或文本，非媒体流")
        return out
    return out  # 非图片/文本的未知容器：不否定，交给浏览器试


def probe_single_packet(href: str, referer: str | None, byterange: dict | None) -> dict:
    """_seg_probe.probeSinglePacket：940 字节小窗复核（慢站兜底）。"""
    out = {"ok": False, "codecs": None, "codecLabel": None, "hevc": False, "confirmed": False}
    offsets = []
    if (byterange or {}).get("offset") is not None:
        offsets.append(byterange["offset"])
    offsets.append(0)
    for start in offsets:
        try:
            rr = fetch_range(href, referer, start, 940)
            if not rr["ok"] or not rr["bytes"] or len(rr["bytes"]) < 188:
                continue
            buf = rr["bytes"]
            base = 0
            if buf[0] != 0x47:
                off = find_ts_offset(buf)
                if off < 0:
                    continue
                base = off
            slice_ = buf[base:]
            det = detect_from_ts_nal(slice_) or detect_from_bytes(slice_)
            if det:
                out.update(ok=True, confirmed=True, codecs=det["codec"], codecLabel=det["label"],
                           hevc=det["hevc"], container=det.get("container") or "ts")
                return out
        except Exception:
            continue
    return out


def probe(url: str, *, depth: int = 1, sniff_timeout: float = SNIFF_TIMEOUT_MS / 1000) -> dict:
    """探测单条线路：返回 {ok, status, latency_ms, kind, playable, codecs, ...}。

    三层判定（与 lines.js probe 等价）：
      ① HTTP 非 2xx 跳过（401/403 逐档 Referer 重试）；
      ② 分片是 PNG/JPEG/HTML 占位图 → 判无效（ok=False）；
      ③ 解析 PMT/NAL 得编码 → HEVC 标 playable=False。
    """
    t0 = time.time()
    out = {"ok": False, "url": url, "latency_ms": None, "status": None,
           "kind": "unknown", "variants": [], "error": None, "playable": None}
    try:
        res = None
        last_status = 0
        for ref in REFERER_TRIES:
            headers = {"user-agent": UA, "accept": "*/*"}
            if ref:
                headers["referer"] = ref
            try:
                r = _http_get(url, headers, timeout=PROBE_TIMEOUT_MS / 1000, max_bytes=2048)
                last_status = r["status"]
                if 200 <= r["status"] < 300:
                    res = r
                    out["referer"] = ref
                    break
                if r["status"] not in (401, 403):
                    break
            except Exception:
                continue
        out["status"] = res["status"] if res else last_status
        out["latency_ms"] = int((time.time() - t0) * 1000)
        if not res:
            out["error"] = f"HTTP {last_status or 'ERR'}"
            return out
        ct = str(res["headers"].get("content-type", "")).lower()
        head_buf = res["data"]
        head = head_buf.decode("utf-8", "replace")

        # 直接媒体流（mp4/flv/octet-stream）：只读头部嗅探编码，不读全片
        if (ct.startswith("video/") or "audio/" in ct or "octet-stream" in ct) \
                and "mpegurl" not in ct and "m3u8" not in ct:
            out.update(kind="mp4", ok=True, playable=True,
                       size=int(res["headers"].get("content-length", 0) or 0) or None)
            hh = {"user-agent": UA, "range": "bytes=0-511"}
            if out.get("referer"):
                hh["referer"] = out["referer"]
            st, hb = _fetch_limited(url, hh, 5, 512)
            if st == 200 or st == 206:
                det = detect_from_bytes(hb)
                if det:
                    out.update(codecs=det["codec"], codecLabel=det["label"], hevc=det["hevc"],
                               container=det.get("container") or "mp4", playable=not det["hevc"])
            return out

        # 魔数优先：ct=image/jpeg 但正文是 ftypisom 的情况极常见
        sniff = detect_from_bytes(head_buf) if len(head_buf) >= 16 else None
        if sniff:
            out.update(kind="hls" if sniff.get("container") == "ts" else "mp4",
                       container=sniff.get("container") or "mp4", codecs=sniff["codec"],
                       codecLabel=sniff["label"], hevc=sniff["hevc"], ok=True,
                       playable=not sniff["hevc"], sniffed=True,
                       size=int(res["headers"].get("content-length", 0) or 0) or None)
            return out

        if head.startswith("#EXTM3U") or "mpegurl" in ct:
            out["kind"] = "hls"
            out["ok"] = True
            out["variants"] = parse_master(head)
            if out["variants"] and depth > 0:
                best = sorted(out["variants"], key=lambda v: v.get("bandwidth") or 0, reverse=True)[0]
                child = urljoin(url, best["uri"])
                sub = probe(child, depth=depth - 1, sniff_timeout=sniff_timeout)
                out["pick"] = dict(sub, url=child)
                out["segmentsOk"] = sub["ok"]
                out["latency_ms"] = max(out["latency_ms"] or 0, sub["latency_ms"] or 0)
                if not sub["ok"]:
                    out.update(ok=False, error=f"变体不可用: {sub['error']}")
                return out

            out["segmentCount"] = len([l for l in head.split("\n") if l.strip() and not l.startswith("#")])
            m_codec = re.search(r'CODECS="([^"]*)"', head, re.I)
            codec_line = m_codec.group(1) if m_codec else ""
            m_res = re.search(r"RESOLUTION=(\d+)x(\d+)", head, re.I)
            out["codecs"] = codec_line or None
            out["height"] = int(m_res.group(2)) if m_res else None
            out["hevc"] = bool(re.search(r"hev1|hvc1|h\.?265|dvh[ei]", codec_line, re.I))
            # AES 加密流：分片是密文，无法嗅探；hls.js 有 key 即可播
            if re.search(r"#EXT-X-KEY:(?!METHOD=NONE)", head, re.I):
                out.update(encrypted=True, confirmed=False, playable=True, note="AES 加密流，编码未知")
                return out
            if not out["codecs"]:
                lines2 = [s.strip() for s in head.split("\n")]
                seg = pick_first_segment(lines2, url)
                if seg:
                    try:
                        sp = probe_segment(seg["href"], url, seg["byterange"])
                    except Exception:
                        sp = None
                    if sp:
                        out["byterange"] = sp["byterange"]
                        out["tsOffset"] = sp["tsOffset"]
                        if sp["codecs"]:
                            out.update(codecs=sp["codecs"], codecLabel=sp["codecLabel"],
                                       hevc=sp["hevc"], container=sp["container"] or "ts", confirmed=True)
                        elif not sp["ok"]:
                            out.update(ok=False, error=sp["error"] or "分片不可用")
                            return out
                    if not out.get("confirmed"):
                        one = probe_single_packet(seg["href"], url, seg["byterange"])
                        if one["codecs"]:
                            out.update(codecs=one["codecs"], codecLabel=one["codecLabel"],
                                       hevc=one["hevc"], container="ts", confirmed=True)
            out["playable"] = (not out["hevc"]) if out.get("confirmed") else None
            return out

        if "video/" in ct or re.search(r"\.(mp4|m4v|flv|mkv)(\?|$)", url, re.I):
            out.update(kind="mp4", ok=True, playable=True,
                       size=int(res["headers"].get("content-length", 0) or 0) or None)
            return out

        out.update(kind="html", error="返回 HTML 而非媒体流")
        return out
    except Exception as e:
        out["latency_ms"] = int((time.time() - t0) * 1000)
        out["error"] = str(e)
        return out


def probe_soft(url: str, *, timeout: float = 5.0) -> dict:
    """probeSoft：超时/异常一律当作「未知」，不用探测结果否决换票成功的线路。"""
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        f = ex.submit(probe, url)
        try:
            return f.result(timeout=timeout)
        except Exception:
            f.cancel()
            return {"ok": None, "playable": None, "unknown": True, "error": "probe_timeout"}


def resolve_line(line: dict, upstream_client) -> dict:
    """换票：parse 族 -> 真实地址；主域失败自动切备用域重试一次。"""
    if not line.get("needsResolve"):
        return dict(line, url=line.get("url"), resolved=True,
                    urlKind=line.get("urlKind") or ("hls" if re.search(r"m3u8|hls", str(line.get("url")), re.I) else "mp4"))
    last = None
    for base in (None, getattr(upstream_client, "UPSTREAM_ALT", None)):
        try:
            opts = {"body": {"ticket": line["ticket"]}}
            if base:
                opts["base"] = base
            res = upstream_client.call("POST", "/v1/playback/resolve-line?view=compact", opts)
            data = res.get("data") or {}
            l = data.get("line") or {}
            return dict(line, url=l.get("url"), urlKind=l.get("url_kind"), resolved=True,
                        expiresAt=None, tokenScenario=l.get("token_scenario"))
        except Exception as e:
            last = e
            if not base:
                continue
    raise last if last else RuntimeError("resolve failed")


def _all_lines_view(all_lines, prefer_provider=None):
    view = []
    for l in all_lines:
        hevc = LINE_CACHE.is_hevc(l["provider"])
        view.append({
            "provider": l["provider"], "label": l.get("label") or None,
            "sourceLabel": l.get("sourceLabel") or None, "quality": l.get("quality") or None,
            "lang": l.get("lang") or None, "family": l.get("family") or None,
            "isOfficial": is_official_line(l), "urlKind": l.get("urlKind") or None,
            "playable": False if hevc else None, "codecs": "hevc" if hevc else None,
            "probed": hevc,
        })
    # sortFinal：不可播沉底 + rank 降序
    view.sort(key=lambda x: (0 if x["playable"] is False else 1, -rank_line(x)))
    return view


def resolve_with_failover(token: str, upstream_client, *, prefer_provider: str | None = None,
                          max_tries: int = 6, allow_retry: bool = True,
                          official_only: bool = False, probe_timeout: float = 5.0,
                          fast: bool = False) -> dict:
    """核心容灾解析入口。返回 {ok, line:{url, probe...}, tried, allLines, ...}。

    prefer_provider 指定时锁定该线路（不换线）；否则逐条换票→探测→三线判定。
    """
    from urllib.parse import quote

    res = upstream_client.call("GET", f"/v1/playback/resolve/{quote(str(token), safe='')}")
    data = (res or {}).get("data") or {}
    raw = data.get("line_options") or []
    cached = LINE_CACHE.lines.get(token) or []
    effective = raw if raw else cached
    if raw:
        LINE_CACHE.lines[token] = list(raw)
        if len(LINE_CACHE.lines) > LINE_CACHE.lines_max:
            LINE_CACHE.lines.pop(next(iter(LINE_CACHE.lines)))
    if not effective:
        return {"ok": False, "reason": "no_line", "tried": [], "allLines": []}

    all_lines = [normalize_line(l) for l in effective]
    all_lines.sort(key=rank_line, reverse=True)
    official = [l for l in all_lines if l.get("resolveMode") == "parse"]
    direct = [l for l in all_lines if l.get("resolveMode") != "parse"]
    if prefer_provider:
        want = next((l for l in all_lines if l["provider"] == prefer_provider), None)
        order = ([want] if want else []) + [l for l in official if l["provider"] != prefer_provider] + direct
    else:
        order = official + direct
    candidates = [l for l in order if l][:max_tries]
    all_view = _all_lines_view(all_lines, prefer_provider)

    # ── 用户手动锁定：不做 failover ────────────────────────────────
    if prefer_provider:
        want = next((l for l in all_lines if l["provider"] == prefer_provider), None)
        if want:
            t0 = time.time()
            one = {"ok": False, "error": "locked_probe_failed"}
            try:
                rl = resolve_line(want, upstream_client)
                if not rl.get("url"):
                    one = {"ok": False, "playable": True, "error": "无直链"}
                else:
                    pr = probe(rl["url"])
                    one = {"ok": pr["ok"] is True, "url": rl["url"],
                           "playable": True if pr["playable"] is True else (False if pr["playable"] is False else None),
                           "codecs": pr.get("codecs") or None,
                           "latency": pr.get("latency_ms") if pr.get("latency_ms") is not None
                                      else int((time.time() - t0) * 1000),
                           "error": pr.get("error"), "confirmed": bool(pr.get("confirmed"))}
            except Exception as e:
                one = {"ok": False, "error": str(e)}
            tried_one = [{"provider": want["provider"], "label": want.get("label"), "ok": one["ok"] is True,
                          "playable": one.get("playable"), "confirmed": one.get("confirmed") is True,
                          "codecs": one.get("codecs"), "latency": one.get("latency"), "error": one.get("error"),
                          "cached": False, "locked": True}]
            if one.get("codecs") == "hevc":
                LINE_CACHE.mark_hevc(want["provider"])
            if one["ok"] and one.get("url"):
                return {"ok": True, "line": dict(want, url=one["url"], probe=one),
                        "tried": tried_one, "allLines": _all_lines_view(all_lines), "locked": True}
            return {"ok": False, "reason": "locked_line_unavailable", "line": want["provider"],
                    "tried": tried_one, "allLines": _all_lines_view(all_lines), "locked": True}

    tried = []
    known_hevc = []
    pool = []
    deferred = []
    for l in candidates:
        if LINE_CACHE.is_hevc(l["provider"]):
            tried.append({"provider": l["provider"], "ok": True, "playable": False,
                          "codecs": "hevc", "latency": 0, "cached": True, "error": None})
            known_hevc.append(l)
            continue
        fe = LINE_CACHE.fail_cached(l["provider"])
        if fe:
            tried.append({"provider": l["provider"], "ok": False, "playable": True,
                          "codecs": None, "latency": 0, "cached": True, "error": fe})
            continue
        if official_only and not is_official_line(l):
            deferred.append(l)
            tried.append({"provider": l["provider"], "label": l.get("label"), "ok": True,
                          "playable": None, "codecs": None, "latency": None, "cached": False,
                          "deferred": True, "error": None})
            continue
        pool.append(l)

    if not pool:
        if official_only and deferred:
            return {"ok": False, "reason": "official_exhausted", "officialExhausted": True,
                    "deferredCount": len(deferred), "tried": tried, "allLines": all_view}
        if allow_retry:
            LINE_CACHE.clear()
            return resolve_with_failover(token, upstream_client, prefer_provider=prefer_provider,
                                         max_tries=max_tries, allow_retry=False,
                                         official_only=official_only, probe_timeout=probe_timeout)
        return {"ok": False, "reason": "only_hevc" if known_hevc else "all_cached_fail",
                "tried": tried, "allLines": all_view}

    # ── 并行换票 + 探测（ThreadPoolExecutor） ───────────────────────
    def job(l):
        t0 = time.time()
        try:
            resolved = resolve_line(l, upstream_client)
            if not resolved.get("url"):
                return (l, resolved, None,
                        {"provider": l["provider"], "ok": False, "playable": True, "codecs": None,
                         "latency": int((time.time() - t0) * 1000), "error": "无直链"})
            # 快速模式：换票成功立即返回，不做线路探测（探测慢会拖死前端）。
            # playable=None 表示未确认，前端照常起播；用户不满意可手动换线。
            if fast:
                rec = {"provider": l["provider"], "ok": True, "playable": None, "codecs": None,
                       "latency": int((time.time() - t0) * 1000), "error": None,
                       "cached": False, "confirmed": False}
                return (l, resolved, None, rec)
            p = probe_soft(resolved["url"], timeout=probe_timeout)
            rec = {"provider": l["provider"], "ok": p.get("ok"),
                   "playable": True if p.get("playable") is True else (False if p.get("playable") is False else None),
                   "codecs": p.get("codecs") or None,
                   "latency": p.get("latency_ms") if p.get("latency_ms") is not None
                              else int((time.time() - t0) * 1000),
                   "error": p.get("error"), "cached": False, "confirmed": bool(p.get("confirmed"))}
            return (l, resolved, p, rec)
        except Exception as e:
            return (l, None, None, {"provider": l["provider"], "ok": False, "playable": True,
                                    "codecs": None, "latency": None, "error": str(e)})

    results = []
    early_out = None
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(pool)) as ex:
        futs = {ex.submit(job, l): l for l in pool}
        for fut in concurrent.futures.as_completed(futs):
            try:
                r = fut.result()
            except Exception:
                continue
            results.append(r)
            l, resolved, p, rec = r
            # 抢到第一条「确认可播」的官方源 → 立即返回
            if early_out is None and rec.get("ok") and rec.get("playable") is True and is_official_line(l) and resolved:
                early_out = {"ok": True, "early": True,
                             "line": dict(resolved, probe=p),
                             "tried": [rec], "allLines": all_view, "deferredCount": len(deferred)}
                for f in futs:
                    f.cancel()
                break
            # 次优：换票成功拿到 URL（未确认可播）→ 也立即返回，先起播再说
            if early_out is None and rec.get("ok") and resolved and resolved.get("url") \
                    and rec.get("playable") is not False and is_official_line(l):
                early_out = {"ok": True, "early": True, "unconfirmed": True, "degraded": True,
                             "line": dict(resolved, probe=p if p else {"ok": True, "playable": None}),
                             "tried": [rec], "allLines": all_view, "deferredCount": len(deferred)}
                for f in futs:
                    f.cancel()
                break
            # fast 模式：任意线路换票成功即返回（不限于官方源）
            if fast and early_out is None and rec.get("ok") and resolved and resolved.get("url"):
                early_out = {"ok": True, "early": True, "unconfirmed": True, "degraded": True,
                             "line": dict(resolved, probe=p if p else {"ok": True, "playable": None}),
                             "tried": [rec], "allLines": all_view, "deferredCount": len(deferred)}
                for f in futs:
                    f.cancel()
                break

    if early_out is not None:
        return early_out

    playable, unknown, fallback = [], [], None
    hevc_fallback_line = None
    for l, resolved, p, rec in results:
        tried.append(rec)
        if LINE_CACHE.is_structural_error(rec.get("error")):
            LINE_CACHE.mark_fail(l["provider"], rec["error"])
        if not rec["ok"]:
            continue
        if rec["playable"] is False:
            if fallback is None and resolved:
                fallback = dict(resolved, probe=p)
                hevc_fallback_line = l
            LINE_CACHE.mark_hevc(l["provider"])
            continue
        item = {"resolved": resolved, "probe": p, "line": l, "latency": rec.get("latency") or 0, "rec": rec}
        (playable if rec["playable"] is True else unknown).append(item)

    # 选择：官方确认可播 > 采集站确认可播 > 官方未知 > 采集站未知 > HEVC 兜底
    def pick(items, only_official=False):
        sub = [x for x in items if is_official_line(x["line"])] if only_official else items
        if not sub:
            return None
        return sorted(sub, key=lambda x: x["latency"])[0]

    for items in (playable, unknown):
        best = pick(items, True) or pick(items, False)
        if best:
            out = {"ok": True, "line": dict(best["resolved"], probe=best["probe"]),
                   "tried": tried, "allLines": all_view, "deferredCount": len(deferred)}
            if items is unknown:
                out.update(degraded=True, unconfirmed=True)
            return out
    if fallback:
        return {"ok": True, "degraded": True, "line": fallback, "tried": tried,
                "allLines": all_view, "deferredCount": len(deferred)}
    # 兜底：任何换票成功拿到 URL 的线路都可试播
    for _, resolved, _, rec in results:
        if resolved and resolved.get("url"):
            return {"ok": True, "degraded": True, "unconfirmed": True,
                    "line": dict(resolved, probe={"ok": True, "playable": None,
                                                  "codecs": rec.get("codecs")}),
                    "tried": tried, "allLines": all_view}
    if official_only and deferred:
        return {"ok": False, "reason": "official_exhausted", "officialExhausted": True,
                "deferredCount": len(deferred), "tried": tried, "allLines": all_view}
    return {"ok": False, "reason": "all_failed", "tried": tried, "allLines": all_view}


def to_playback_info(resolved: dict) -> dict:
    p = resolved.get("probe") or {}
    v = (p.get("variants") or [{}])[0]
    return {
        "url": resolved.get("url"),
        "type": "application/vnd.apple.mpegurl" if p.get("kind") == "hls" else "video/mp4",
        "kind": p.get("kind"), "quality": v.get("resolution"), "bandwidth": v.get("bandwidth"),
        "latency": p.get("latency_ms"), "variants": p.get("variants") or [],
        "provider": resolved.get("provider"), "label": resolved.get("label"),
        "isOfficial": resolved.get("resolveMode") == "parse", "confirmed": bool(p.get("confirmed")),
    }


# ── 末尾自测 ────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("== lines.py 自测 ==")
    # 1. parse_master / pick_first_segment
    master = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=1280x720\nlow.m3u8\n" \
             "#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1920x1080\nhigh.m3u8\n"
    variants = parse_master(master)
    assert len(variants) == 2 and variants[1]["bandwidth"] == 3000000
    seg = pick_first_segment(["#EXT-X-BYTERANGE:2276868@120", "#EXTINF:6.0,", "seg000.png"],
                             "https://cdn.example.com/v/list.m3u8")
    assert seg["href"] == "https://cdn.example.com/v/seg000.png"
    assert seg["byterange"]["offset"] == 120

    # 2. normalize_line / rank_line
    line = normalize_line({"playback_source_id": "x", "provider_id": "bytevod-lv5",
                           "label": "新4K-限时等级专属 · 粤语", "play_from": "lv5",
                           "url": "resolve://TICKET123", "resolve_mode": "parse",
                           "resolve_required": True, "preference_weight": 100})
    assert line["needsResolve"] and line["ticket"] == "TICKET123" and line["quality"] == "4K"
    assert line["lang"] == "粤语" and rank_line(line) == 1305
    line2 = normalize_line({"provider_id": "bytedance", "label": "1080P-官方B",
                            "url": "https://cdn.example.com/a.m3u8", "play_from": "bytedance"})
    assert not line2["needsResolve"] and line2["url"].endswith(".m3u8")

    # 3. 占位图识别（来自 codec）
    assert is_placeholder(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    assert is_placeholder(b"\xff\xd8\xff\xe0\x00\x10JFIF")
    assert is_placeholder(b"  <html><body>403</body></html>")
    assert not is_placeholder(b"\x47" + b"\x00" * 187)

    # 4. 模拟上游 client：逐条换票 → 探测 → HEVC 降级
    TS_HEVC = bytearray(188 * 16)
    for i in range(16):
        TS_HEVC[i * 188] = 0x47
        TS_HEVC[i * 188 + 1] = 0x40
        TS_HEVC[i * 188 + 3] = 0x10
    # PMT 放在第一个包：pointer=0, table_id=0x02, section_len=30, ES stream_type=0x24 (HEVC)
    pmt = TS_HEVC[0:188]
    pmt[4] = 0x00                      # pointer
    pmt[5] = 0x02                      # table_id = PMT
    pmt[6] = 0xB0
    pmt[7] = 30                        # section_length
    pmt[16] = (0x00 << 8) | 0x00       # program_info_length (q-2,q-1 = idx14,15)
    pmt[17] = 0x24                     # stream_type HEVC
    pmt[18] = 0xE0
    pmt[19] = 0x64
    pmt[20] = 0x00
    pmt[21] = 0x00                     # ES info length
    HEAD = bytes(pmt) + bytes(TS_HEVC[188:])

    class FakeUpstream:
        UPSTREAM_ALT = "https://alt.example.com"
        def __init__(self):
            self.calls = []
        def call(self, method, path, opts=None):
            self.calls.append((method, path))
            if method == "GET":
                return {"data": {"line_options": [
                    {"playback_source_id": "a", "provider_id": "bytevod-lv5", "label": "4K-限时4K",
                     "url": "resolve://TICK1", "resolve_mode": "parse", "resolve_required": True},
                    {"playback_source_id": "b", "provider_id": "bytevod-lv2", "label": "1080P-官方Z",
                     "url": "resolve://TICK2", "resolve_mode": "parse", "resolve_required": True},
                    {"playback_source_id": "c", "provider_id": "site-v", "label": "720P-采集V",
                     "url": "https://bad.example.com/index.m3u8", "resolve_mode": "direct"},
                ]}}
            ticket = (opts or {}).get("body", {}).get("ticket")
            urls = {"TICK1": "https://cdn.example.com/hevc.m3u8",
                    "TICK2": "https://cdn.example.com/h264.m3u8"}
            return {"data": {"line": {"url": urls.get(ticket), "url_kind": "hls"}}}

    class FakeResp:
        def __init__(self, data, status=200, ct="application/vnd.apple.mpegurl"):
            import io
            self.status = status
            self._data = data
            self.headers = {"content-type": ct}
        def read(self, n=None):
            return self._data
        def getheader(self, name):
            return self.headers.get(str(name).lower())
        def getheaders(self):
            return list(self.headers.items())
        def close(self):
            pass

    class FakeConn:
        last_kind = "hevc"
        def __init__(self, *a, **kw):
            pass
        def request(self, method, path, headers=None):
            self.path = path
            self.headers = headers or {}
            if "h264" in path:
                FakeConn.last_kind = "h264"
            elif "hevc" in path:
                FakeConn.last_kind = "hevc"
        def getresponse(self):
            p = self.path or ""
            if p.endswith(".m3u8") or "m3u8" in p:
                return FakeResp(b"#EXTM3U\n#EXTINF:6.0,\nseg0.ts\n".decode().encode())
            if "hevc" in p:
                return FakeResp(HEAD, 200, "video/mp2t")
            if "h264" in p:
                # H.264 PMT: stream_type 0x1B
                h264 = bytearray(HEAD)
                h264[17] = 0x1B
                return FakeResp(bytes(h264), 200, "video/mp2t")
            if "seg0.ts" in p:
                data = bytearray(HEAD)
                if FakeConn.last_kind == "h264":
                    data[17] = 0x1B
                return FakeResp(bytes(data), 200, "video/mp2t")
            return FakeResp(b"<html>blocked</html>", 200, "text/html")
        def close(self):
            pass

    import http.client
    old_http, old_https = http.client.HTTPConnection, http.client.HTTPSConnection
    http.client.HTTPConnection = FakeConn
    http.client.HTTPSConnection = FakeConn
    LINE_CACHE.clear()
    try:
        result = resolve_with_failover("EP1", FakeUpstream(), max_tries=3)
        print("  选择线路:", result.get("line", {}).get("url"), "ok=", result["ok"])
        assert result["ok"] is True, result
        assert "h264" in result["line"]["url"], "应选择 H.264 线路（HEVC 降级）"
        hevc_tries = [t for t in result["tried"] if t["provider"] == "bytevod-lv5"]
        assert hevc_tries and hevc_tries[0]["playable"] is False, "HEVC 应标记 playable=False"
        assert LINE_CACHE.is_hevc("bytevod-lv5"), "HEVC 负面缓存未生效"
        print("  三线判定 + HEVC 降级 + 换票: PASS")
        print("  tried:", result["tried"])
    finally:
        http.client.HTTPConnection = old_http
        http.client.HTTPSConnection = old_https
    print("ALL SELFTESTS PASSED")
