#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""弹幕只读模块（移植自 danmaku/index.js）。从上游拿 manifest + 分段，gzip 解压、sha256 校验。"""
import gzip
import hashlib
import json
import re
import threading
import time
import urllib.parse
import urllib.request

TTL = 300.0
MAX_ENTRIES = 64
_cache = {}          # key -> (until, value)
_flight = {}
_lock = threading.Lock()
_sem = threading.Semaphore(2)

_ALLOWED_HOST = re.compile(r"(^|\.)wikjdd\.cn$", re.I)
_TOKEN_RE = re.compile(r"^av_[A-Za-z0-9_-]{8,512}$")
_MANIFEST_RE = re.compile(r"^danm[au]ku\.manifest\.v1$")
_SEGMENT_RE = re.compile(r"^danm[au]ku\.segment\.v1$")


def _allowed(value, base=None):
    """校验 CDN 域名只允许 wikjdd.cn（https）。"""
    u = urllib.parse.urljoin(base or "", value)
    p = urllib.parse.urlsplit(u)
    if p.scheme != "https":
        raise ValueError("danmaku_cdn_not_allowed")
    if p.port and p.port != 443:
        raise ValueError("danmaku_cdn_not_allowed")
    if p.username or p.password:
        raise ValueError("danmaku_cdn_not_allowed")
    if not _ALLOWED_HOST.search(p.hostname or ""):
        raise ValueError("danmaku_cdn_not_allowed")
    return u


def _get_buffer(url):
    req = urllib.request.Request(url, headers={"accept": "application/json", "user-agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as r:
        if r.status != 200:
            raise RuntimeError("danmaku_http_%d" % r.status)
        data = r.read(2 * 1024 * 1024 + 1)
    if len(data) > 2 * 1024 * 1024:
        raise RuntimeError("danmaku_file_too_large")
    return data


def _memo(key, fn):
    now = time.time()
    with _lock:
        h = _cache.get(key)
        if h and now < h[0]:
            return h[1]
        if key in _flight:
            return _flight[key]
    # 单飞
    def run():
        try:
            val = fn()
            with _lock:
                _cache[key] = (time.time() + TTL, val)
                while len(_cache) > MAX_ENTRIES:
                    _cache.pop(next(iter(_cache)))
            return val
        finally:
            with _lock:
                _flight.pop(key, None)
    fut = {}
    fut["p"] = None
    with _lock:
        _flight[key] = True  # 占位，防并发重复
    try:
        val = run()
        return val
    finally:
        pass


def _manifest(token, up_call):
    """拿 manifest（含 segments 列表）。up_call 是 server 的 up.call。"""
    def fetch():
        r = up_call("GET", "/v1/danmuku/episodes/" + urllib.parse.quote(token, safe="") + "/source")
        s = r.get("data") or {}
        if s.get("status") == "missing":
            return {"missing": True}
        if s.get("status") != "ready" or not s.get("manifestUrl"):
            raise RuntimeError("danmaku_source_not_ready")
        url = _allowed(s["manifestUrl"])
        buf = _get_buffer(url)
        m = json.loads(buf.decode("utf-8", "replace"))
        if not _MANIFEST_RE.match(str(m.get("schema_version") or "")):
            raise RuntimeError("invalid_danmaku_manifest")
        if m.get("timebase") != "milliseconds":
            raise RuntimeError("invalid_danmaku_manifest")
        segs = m.get("segments")
        if not isinstance(segs, list) or len(segs) > 1000:
            raise RuntimeError("invalid_danmaku_manifest")
        return {"url": url, "data": m}
    return _memo("m|" + token, fetch)


def _segment(seg, base):
    def fetch():
        u = _allowed(seg.get("url"), base)
        if urllib.parse.urlsplit(u).scheme + "://" + urllib.parse.urlsplit(u).netloc != \
           urllib.parse.urlsplit(base).scheme + "://" + urllib.parse.urlsplit(base).netloc:
            raise RuntimeError("danmaku_segment_origin_mismatch")
        b = _get_buffer(u)
        if len(b) >= 2 and b[0] == 0x1F and b[1] == 0x8B:
            b = gzip.decompress(b)
        if len(b) > 4 * 1024 * 1024:
            raise RuntimeError("danmaku_segment_too_large")
        want = str(seg.get("sha256") or "")
        if not re.match(r"^[a-f0-9]{64}$", want, re.I):
            raise RuntimeError("invalid_danmaku_segment")
        if hashlib.sha256(b).hexdigest() != want.lower():
            raise RuntimeError("danmaku_digest_mismatch")
        p = json.loads(b.decode("utf-8", "replace"))
        if not _SEGMENT_RE.match(str(p.get("schema_version") or "")):
            raise RuntimeError("invalid_danmaku_segment")
        if int(p.get("from_ms", -1)) != int(seg.get("from_ms", -2)) or \
           int(p.get("to_ms", -1)) != int(seg.get("to_ms", -2)):
            raise RuntimeError("invalid_danmaku_segment")
        items = p.get("items") or []
        if not isinstance(items, list) or len(items) > 20000:
            raise RuntimeError("invalid_danmaku_segment")
        return items
    return _memo("s|" + u if False else "s|" + str(seg.get("url")), fetch)


def read_episode(token, from_ms, to_ms, up_call):
    """返回 {ok,status,items:[{timeMs,mode,color,fontSize,text,id}]}。"""
    if not _TOKEN_RE.match(token or ""):
        return {"ok": False, "code": "invalid_episode", "message": "缺少有效的集标识"}
    lo = max(0, min(604800000, int(from_ms or 0)))
    hi = min(lo + 300000, int(to_ms or lo + 300000))
    if not _sem.acquire(blocking=False):
        _sem.acquire()  # 简单阻塞等待
    try:
        m = _manifest(token, up_call)
        if m.get("missing"):
            return {"ok": True, "status": "missing", "items": []}
        base = m["url"]
        data = m["data"]
        desc = [s for s in (data.get("segments") or [])
                if int(s.get("to_ms", 0)) > lo and int(s.get("from_ms", 0)) < hi]
        if len(desc) > 8:
            raise RuntimeError("danmaku_window_too_large")
        items = []
        for s in desc:
            arr = _segment(s, base)
            for x in arr:
                if not isinstance(x, list) or len(x) < 5 or len(items) >= 10000:
                    continue
                try:
                    t = float(x[0])
                except Exception:
                    continue
                text = str(x[4] or "").strip()
                if not (t == t) or t < lo or t >= hi or not text or len(text) > 1000:
                    continue
                items.append({
                    "timeMs": t,
                    "mode": int(x[1]) if _num(x[1]) else 1,
                    "color": max(0, min(16777215, int(x[2]) if _num(x[2]) else 16777215)),
                    "fontSize": max(10, min(36, int(x[3]) if _num(x[3]) else 25)),
                    "text": text,
                    "id": str(x[5]) if len(x) > 5 and x[5] is not None else "",
                })
        items.sort(key=lambda a: a["timeMs"])
        return {"ok": True, "status": "ready", "total": int(data.get("comment_count") or 0),
                "durationMs": int(data.get("duration_ms") or 0), "fromMs": lo, "toMs": hi, "items": items}
    finally:
        _sem.release()


def _num(v):
    try:
        float(v)
        return True
    except Exception:
        return False
