"""HLS/m3u8 中继（纯标准库移植自 playback/relay.js）。

功能：
  - sign_url / verify_token：base64url(url) + '.' + HMAC-SHA256[:16] 防开放代理
  - rewrite_m3u8：把清单里所有 URI 重写为 /relay/ 代签地址（含 KEY/MAP 内嵌 URI、
    BYTERANGE 伪装分片偏移处理）
  - fetch / fetch_stream：http.client 拉流，透传 Range、逐档 Referer 重试、跟随 302
  - is_allowed_url：只允许 http/https，拒绝私网地址（SSRF 防护）
  - sniff_kind / disguise_offset：伪装分片真实偏移识别

对外接口供主 server 调用；不引用 Node 的 traffic 统计模块（简化项）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
from urllib.parse import urljoin, urlsplit

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36")

def _load_secret():
    """优先环境变量；否则持久化到 data/relay-secret.txt，重启后复用同一密钥。"""
    env = os.environ.get("RELAY_SECRET")
    if env:
        return env
    try:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "relay-secret.txt")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if os.path.isfile(p):
            s = open(p, encoding="utf-8").read().strip()
            if s:
                return s
        s = base64.b16encode(os.urandom(24)).decode("ascii")
        with open(p, "w", encoding="utf-8") as f:
            f.write(s)
        return s
    except Exception:
        return base64.b16encode(os.urandom(24)).decode("ascii")

RELAY_SECRET = _load_secret()
MAX_INFLIGHT = int(os.environ.get("RELAY_MAX_INFLIGHT", "6"))
MAX_PLAYLIST_BYTES = int(os.environ.get("RELAY_MAX_PLAYLIST", str(2 * 1024 * 1024)))
UPSTREAM_TIMEOUT = float(os.environ.get("RELAY_UPSTREAM_TIMEOUT", "8"))

_PRIVATE_RE = re.compile(
    r"^(127\.|10\.|192\.168\.|169\.254\.|0\.0\.0\.0|localhost|::1|\[::1\])"
    r"|(^172\.(1[6-9]|2\d|3[01])\.)", re.I)
_IMAGE_EXT_RE = re.compile(r"\.(png|jpe?g|gif|webp|bmp)(\?|$)", re.I)
_IMAGE_CT_RE = re.compile(r"^image/", re.I)
_BYTERANGE_RE = re.compile(r"^#EXT-X-BYTERANGE:\s*(\d+)(?:@(\d+))?\s*$", re.I)
_URI_ATTR_RE = re.compile(r'URI="([^"]+)"')


def is_allowed_url(u: str) -> bool:
    """JS isAllowedUrl：仅 http/https，且非私网/本机地址。"""
    try:
        p = urlsplit(u)
        if p.scheme.lower() not in ("http", "https"):
            return False
        if not p.hostname or _PRIVATE_RE.match(p.hostname):
            return False
        return True
    except Exception:
        return False


def sign_url(raw_url: str) -> str:
    """生成 /relay/<base64url>.<hmac16> 代签地址。"""
    b = base64.urlsafe_b64encode(raw_url.encode("utf-8")).decode("ascii").rstrip("=")
    mac = hmac.new(RELAY_SECRET.encode("utf-8"), b.encode("ascii"), hashlib.sha256).hexdigest()[:16]
    return f"/relay/{b}.{mac}"


def verify_token(token: str) -> str | None:
    """校验代签 token，成功返回原始 URL，失败返回 None。

    token 可以是 sign_url 的完整返回值（/relay/<b64>.<mac>），也可以是
    路由提取出的裸 token（<b64>.<mac>）——主 server 两种传法都支持。
    """
    if token.startswith("/relay/"):
        token = token[len("/relay/"):]
    i = token.rfind(".")
    if i < 0:
        return None
    b, mac = token[:i], token[i + 1:]
    want = hmac.new(RELAY_SECRET.encode("utf-8"), b.encode("ascii"), hashlib.sha256).hexdigest()[:16]
    if not hmac.compare_digest(mac, want):
        return None
    try:
        pad = "=" * (-len(b) % 4)
        u = base64.urlsafe_b64decode((b + pad).encode("ascii")).decode("utf-8")
        return u if is_allowed_url(u) else None
    except Exception:
        return None


def _with_offset(abs_url: str, off: int | None) -> str:
    if not off:
        return abs_url
    return abs_url + ("&" if "?" in abs_url else "?") + "__off=" + str(off)


def rewrite_m3u8(text: str, base_url: str) -> str:
    """把 m3u8 文本里所有分片/子列表/内嵌 URI 重写为 /relay/ 地址。

    JS rewritePlaylist 等价逻辑：
      - #EXT-X-BYTERANGE:len@off + 图片后缀分片 -> 签名 URL 带 __off 参数，
        并且真正删除该 BYTERANGE 行（防止 hls.js 二次偏移）。
      - URI="..." 属性（KEY/MAP/MEDIA）逐个代签。
      - 空行统一剔除（#EXTINF 与 URI 之间不允许空行）。
    """
    out: list[str] = []
    pending_range: tuple[int, int | None] | None = None
    pending_range_idx = -1
    for line in text.split("\n"):
        t = line.strip()
        if not t:
            continue
        if t.startswith("#"):
            m = _BYTERANGE_RE.match(t)
            if m:
                pending_range = (int(m.group(1)), int(m.group(2)) if m.group(2) else None)
                pending_range_idx = len(out)
                out.append(t)
                continue
            out.append(_URI_ATTR_RE.sub(
                lambda mm: 'URI="' + (
                    sign_url(urljoin(base_url, mm.group(1)))
                    if _safe_urljoin(base_url, mm.group(1)) else mm.group(1)
                ) + '"', t))
            continue
        try:
            abs_url = urljoin(base_url, t)
            if not is_allowed_url(abs_url):
                out.append(t)
                pending_range = None
                pending_range_idx = -1
                continue
            is_imageish = bool(_IMAGE_EXT_RE.search(urlsplit(abs_url).path))
            if pending_range and pending_range[1] and is_imageish:
                out.append(sign_url(_with_offset(abs_url, pending_range[1])))
                if pending_range_idx >= 0:
                    del out[pending_range_idx]
                    pending_range_idx = -1
            else:
                out.append(sign_url(abs_url))
        except Exception:
            out.append(t)
        pending_range = None
        pending_range_idx = -1
    return "\n".join(l for l in out if l != "")


def _safe_urljoin(base: str, ref: str) -> str | None:
    try:
        a = urljoin(base, ref)
        return a if is_allowed_url(a) else None
    except Exception:
        return None


class _DirectCache:
    """direct.js 的 30 分钟缓存简化版：仅内存，不落盘。"""
    def __init__(self):
        self.data: dict[str, tuple[bool, str, float]] = {}
        self.ttl = 30 * 60

    def get(self, key):
        v = self.data.get(key)
        if v and v[2] > __import__("time").time():
            return {"ok": v[0], "why": v[1]}
        self.data.pop(key, None)
        return None

    def set(self, key, ok, why):
        self.data[key] = (ok, why, __import__("time").time() + self.ttl)


DIRECT_CACHE = _DirectCache()


def _direct_key(url: str) -> str:
    """direct.js keyOf：path + query 的 FNV-1a 哈希（避免同 CDN 不同片共用键）。"""
    import zlib
    p = urlsplit(url)
    q = p.query
    h = 0x811C9DC5
    for ch in q:
        h = ((h ^ ord(ch)) * 0x01000193) & 0xFFFFFFFF
    return f"{p.scheme}://{p.netloc}{p.path}#{h:08x}"


def can_direct(url: str) -> dict:
    """direct.js canDirect：CORS 探测决定浏览器能否直连（免本站中继）。

    规则：上游必须回 ACAO、不能有 302、不能是图片伪装分片；
    网络层错误视为「暂时可直连」且不缓存（避免一次抖动污染 30 分钟）。
    """
    import http.client
    hit = DIRECT_CACHE.get(_direct_key(url))
    if hit:
        return hit
    p = urlsplit(url)
    if p.scheme.lower() not in ("http", "https"):
        return {"ok": False, "why": "bad_protocol"}
    headers = {
        "user-agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36",
        "range": "bytes=0-1", "accept": "*/*", "accept-encoding": "identity",
        "origin": "https://probe.invalid", "referer": "https://probe.invalid/",
    }
    conn = None
    try:
        port = p.port or (443 if p.scheme == "https" else 80)
        path = p.path or "/"
        if p.query:
            path += "?" + p.query
        conn = (http.client.HTTPSConnection(p.hostname, port, timeout=5) if p.scheme == "https"
                else http.client.HTTPConnection(p.hostname, port, timeout=5))
        conn.request("GET", path, headers=headers)
        res = conn.getresponse()
        sc = res.status
        res.read()
        if 300 <= sc < 400:
            result = {"ok": False, "why": "redirect"}
        elif sc >= 400:
            result = {"ok": False, "why": f"http_{sc}"}
        else:
            acao = res.getheader("access-control-allow-origin")
            if not acao:
                result = {"ok": False, "why": "no_cors"}
            elif acao != "*" and acao != f"{p.scheme}://{p.netloc}":
                result = {"ok": False, "why": "cors_mismatch"}
            elif _IMAGE_CT_RE.match(str(res.getheader("content-type") or "")):
                result = {"ok": False, "why": "disguised"}
            else:
                result = {"ok": True, "why": "ok"}
    except Exception as e:
        result = {"ok": True, "why": f"neterr_pass:{type(e).__name__}", "transient": True}
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass
    if not result.get("transient"):
        DIRECT_CACHE.set(_direct_key(url), result["ok"], result["why"])
    return result


def sniff_kind(buf: bytes) -> str:
    """识别字节流真实类型：ts / mp4 / image / unknown。"""
    if not buf or len(buf) < 4:
        return "unknown"
    if buf[0] == 0x47:
        return "ts"
    if len(buf) >= 8 and buf[4:8] == b"ftyp":
        return "mp4"
    if buf[0] == 0x89 and buf[1:4] == b"PNG":
        return "image"
    if buf[0] == 0xFF and buf[1] == 0xD8:
        return "image"
    if buf[:3] == b"ID3":
        return "ts"
    if buf[:3] == b"\x00\x00\x01":
        return "ts"
    return "unknown"


def disguise_offset(buf: bytes, declared_offset: int | None = None) -> int:
    """JS disguiseOffset：优先用清单声明的偏移（须验证附近有 TS 同步字节），否则扫描。"""
    if isinstance(declared_offset, int) and 0 < declared_offset < len(buf):
        if sniff_kind(buf[declared_offset:declared_offset + 8]) == "ts":
            return declared_offset
    limit = min(len(buf) - 189 * 2, 2048)
    for i in range(max(0, limit)):
        if buf[i] == 0x47 and buf[i + 188] == 0x47 and buf[i + 376] == 0x47:
            return i
    return 0


class FetchResult:
    """fetch() 返回值：status / headers / data / final_url / referer。"""

    __slots__ = ("status", "headers", "data", "final_url", "referer")

    def __init__(self, status, headers, data, final_url, referer=None):
        self.status = status
        self.headers = headers
        self.data = data
        self.final_url = final_url
        self.referer = referer

    def __repr__(self):
        return f"FetchResult(status={self.status}, bytes={len(self.data)}, url={self.final_url!r})"


def fetch(raw_url: str, *, range_header: str | None = None, timeout: float = UPSTREAM_TIMEOUT,
          max_hops: int = 5, referer: str | None = None, method: str = "GET",
          max_bytes: int | None = None) -> FetchResult:
    """拉流：跟随最多 max_hops 次 302，透传 Range，按候选表逐档 Referer 重试。

    与 JS fetchStream 一致：遇到 403/401 换下一档 Referer；其它 4xx/5xx 直接失败。
    referer 参数显式指定时只用该档（None 表示不发 Referer）。
    """
    import http.client
    from urllib.parse import urlsplit

    hops = 0
    u = raw_url
    ref_candidates = [referer] if referer is not None else [
        None, "https://www.toutiao.com/", "https://www.bilibili.com/", "https://kanju.ai/"]
    while True:
        if not is_allowed_url(u):
            raise ValueError("blocked url")
        p = urlsplit(u)
        host = p.hostname
        port = p.port or (443 if p.scheme == "https" else 80)
        path = p.path or "/"
        if p.query:
            path += "?" + p.query
        conn = (http.client.HTTPSConnection(host, port, timeout=timeout) if p.scheme == "https"
                else http.client.HTTPConnection(host, port, timeout=timeout))
        try:
            redirected = False
            last_status = 0
            for ref_idx, ref in enumerate(ref_candidates):
                headers = {"user-agent": UA, "accept": "*/*", "accept-encoding": "identity"}
                if ref:
                    headers["referer"] = ref
                    headers["origin"] = f"{p.scheme}://{p.netloc}"
                if range_header:
                    headers["range"] = range_header
                try:
                    conn.request(method, path, headers=headers)
                    res = conn.getresponse()
                    sc = res.status
                    last_status = sc
                    location = res.getheader("location")
                    if 300 <= sc < 400 and location:
                        res.read()
                        hops += 1
                        if hops > max_hops:
                            raise RuntimeError("too many redirects")
                        u = urljoin(u, location)
                        redirected = True
                        break
                    if sc in (403, 401) and ref_idx < len(ref_candidates) - 1:
                        res.read()
                        continue
                    if sc >= 400:
                        err = RuntimeError(f"upstream {sc}")
                        setattr(err, "status", sc)
                        raise err
                    data = res.read(max_bytes) if max_bytes else res.read()
                    return FetchResult(sc, dict(res.getheaders()), data, u, ref)
                except (RuntimeError, ValueError, OSError):
                    raise
            else:
                # 全部 Referer 都被 403/401 拒绝：按最后一个状态报错
                err = RuntimeError(f"upstream {last_status}")
                setattr(err, "status", last_status)
                raise err
            if not redirected:
                break
        finally:
            try:
                conn.close()
            except Exception:
                pass


# 兼容 JS 导出名
fetch_stream = fetch


def handle_relay(handler, token: str, query: dict | None = None):
    """处理 /relay/:token 请求：验证签名 -> 拉流 -> m3u8 重写 -> 回写 HTTP 响应。
    handler 是 server.Handler 实例（提供 send_bytes / headers / command）。"""
    query = query or {}
    url = verify_token(token)
    if not url:
        handler.send_bytes(b"bad relay token", "text/plain", 403); return
    # 伪装分片偏移由 rewrite_m3u8 写入签名 URL，拉上游前必须剥离（JS handleRelay 等价逻辑）
    import re as _re
    disguise_off = 0
    m = _re.search(r"[?&]__off=(\d+)", url)
    if m:
        disguise_off = int(m.group(1))
        url = _re.sub(r"[?&]__off=\d+", "", url).rstrip("?&")
    range_hdr = handler.headers.get("Range")
    try:
        res = fetch(url, range_header=range_hdr, timeout=UPSTREAM_TIMEOUT)
    except Exception as e:
        handler.send_bytes(("relay error: %s" % e).encode(), "text/plain; charset=utf-8", 502); return
    ct = (res.headers.get("content-type") or "").lower()
    body = res.data
    if disguise_off > 0 and len(body) > disguise_off:
        body = body[disguise_off:]
        ct = "video/mp2t"
    # m3u8 清单：重写分片地址为 /relay/，避免 CORS + 保留 referer
    if ("mpegurl" in ct) or body.lstrip().startswith(b"#EXTM3U"):
        try:
            text = body.decode("utf-8", "replace")
            text = rewrite_m3u8(text, res.final_url)
            body = text.encode("utf-8")
            ct = "application/vnd.apple.mpegurl"
        except Exception:
            pass
    extra = {
        "Access-Control-Allow-Origin": "*",
        "Cache-Control": "no-store",
        "Accept-Ranges": "bytes",
    }
    if res.headers.get("content-range"):
        extra["Content-Range"] = res.headers["content-range"]
    status = 206 if range_hdr and res.headers.get("content-range") else 200
    handler.send_bytes(body, ct or "application/octet-stream", status=status, extra=extra)


def fetch_image(url: str):
    """海报代理：拉图片返回 (bytes, content_type)。"""
    res = fetch(url, timeout=min(UPSTREAM_TIMEOUT, 12), max_bytes=6 * 1024 * 1024,
                referer="https://kanju.ai/")
    ct = (res.headers.get("content-type") or "image/jpeg").split(";")[0].strip()
    return res.data, ct


# ── 末尾自测（纯函数，无需网络） ──────────────────────────────────────────
if __name__ == "__main__":
    print("== relay.py 自测 ==")
    u = "https://cdn.example.com/v/seg1.ts?token=abc"
    tok = sign_url(u)
    assert tok.startswith("/relay/") and tok.count(".") == 1
    assert verify_token(tok) == u, "签名回读失败"
    assert verify_token(tok[:-1] + "0") is None, "篡改签名应被拒绝"
    assert verify_token("/relay/" + base64.urlsafe_b64encode(b"http://127.0.0.1/x").decode().rstrip("=")
                        + "." + hmac.new(RELAY_SECRET.encode(), base64.urlsafe_b64encode(b"http://127.0.0.1/x").decode().rstrip("=").encode(), hashlib.sha256).hexdigest()[:16]) is None, "私网 URL 应被拒绝"

    playlist = "\n".join([
        "#EXTM3U",
        "#EXT-X-VERSION:3",
        "#EXT-X-KEY:METHOD=AES-128,URI=\"key.bin\"",
        "#EXT-X-BYTERANGE:2276868@120",
        "#EXTINF:6.0,",
        "segment_000000.png",
        "#EXTINF:6.0,",
        "https://other.example.com/seg2.ts",
        "",
    ])
    rewritten = rewrite_m3u8(playlist, "https://cdn.example.com/v/index.m3u8")
    lines = rewritten.split("\n")
    assert len([l for l in lines if l == ""]) == 0, "空行未剔除"
    assert "#EXT-X-BYTERANGE" not in rewritten, "图片伪装分片的 BYTERANGE 应被删除"
    assert 'URI="/relay/' in rewritten, "KEY 内嵌 URI 未代签"
    decoded = [verify_token(l) for l in lines if l.startswith("/relay/")]
    m = re.search(r'URI="(/relay/[^"]+)"', rewritten)
    assert m and verify_token(m.group(1)) == "https://cdn.example.com/v/key.bin"
    assert "https://cdn.example.com/v/segment_000000.png?__off=120" in decoded, decoded
    assert "https://other.example.com/seg2.ts" in decoded, decoded
    assert sniff_kind(b"\x47" + b"\x00" * 187) == "ts"
    assert sniff_kind(b"\x89PNG\r\n\x1a\n") == "image"
    assert disguise_offset(b"\x89PNG" + b"\x00" * 116 + (b"\x47" + b"\x00" * 187) * 4) == 120
    print("sign/verify/rewrite/sniff/disguise: PASS")
