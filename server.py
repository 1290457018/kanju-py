#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kanju-proxy Python port - main HTTP server (stdlib only)."""
import os, sys, json, time, re, hmac, hashlib, base64, threading
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, urlencode, quote, unquote

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

PORT = int(os.environ.get("PORT", "33847"))
HOST = os.environ.get("HOST", "0.0.0.0")
PUBLIC = os.path.join(BASE, "public")
DATA = os.path.join(BASE, "data")
os.makedirs(DATA, exist_ok=True)

RELAY_SECRET = os.environ.get("RELAY_SECRET", "kanju-py-default-secret-change-me")

# 子模块（延迟导入，缺失时给出清晰错误）
try:
    import upstream as up
    import accounts_pool as pool
    import cms as cmsmod
    import codec as codecmod
    import relay as relaymod
    import lines as linesmod
    import danmaku
except Exception as e:
    print("[kanju] module import error:", e, flush=True)
    raise

# 共享的上游客户端实例（带账号 cookie 调度）
_up_client = up.UpstreamClient()

def up_call(method, path, body=None, **kw):
    """适配层：把 UpstreamClient 的 (status,data) 转成 server 期望的 {status,data}。
    兼容两种调用：
      - server 内部: up.call(method, path, real_body)  -> body 直接是请求体
      - lines.py 换票: up.call(method, path, {'body':{...}, 'base':...}) -> opts dict
    自动注入当前账号 cookie；401 时换号重试一次。"""
    # lines.py 用 opts dict 形式：解包 body/base
    actual_body = body
    target_base = None
    if isinstance(body, dict) and ("body" in body or "base" in body or "noCache" in body):
        opts = body
        actual_body = opts.get("body")
        target_base = opts.get("base")
        for k in ("timeoutMs",):
            if k in opts:
                kw.setdefault("timeout", opts[k] / 1000.0)
    def do():
        acc = None
        try:
            acc = pick_account()
        except Exception:
            acc = None
        if acc:
            try:
                _up_client.cookies = pool.cookie_string(acc) or None
            except Exception:
                _up_client.cookies = None
        else:
            _up_client.cookies = None
        old_base = _up_client.base
        if target_base:
            _up_client.base = target_base.rstrip("/")
        try:
            return _up_client.request(method, path, actual_body, **kw)
        finally:
            _up_client.base = old_base
    status, data = do()
    # 401/403 额度类错误：换号重试一次
    if status in (401, 403) and kw.get("noCache") is not False:
        try:
            acc = pick_account()
            if acc: pool.note_error(acc.get("id"), str(status))
        except Exception:
            pass
        status, data = do()
    return {"status": status, "data": data}

# 绑定到 up 模块，让 server 里所有 up.call 走适配层
up.call = up_call

def pick_account():
    """从账号池选一个可用账号的 cookie"""
    try:
        return pool.pick()
    except Exception:
        return None

def _extract_session_cookie(setck):
    """从 Set-Cookie 里提取 ai_movie_session 的真值（跳过 Max-Age=0 的清空头）"""
    if not setck:
        return None
    # 多个 Set-Cookie 用逗号分隔；找 ai_movie_session 且非 Max-Age=0 的那条
    parts = setck.split(",")
    best = None
    for p in parts:
        p = p.strip()
        if p.startswith("ai_movie_session="):
            if "Max-Age=0" in p or "01 Jan 1970" in p:
                continue  # 清空头，跳过
            best = p.split(";")[0].strip()  # ai_movie_session=xxx
    if best:
        return best
    # 兜底：取第一条非空的
    for p in parts:
        p = p.strip()
        if p.startswith("ai_movie_session=") and "Max-Age=0" not in p:
            return p.split(";")[0].strip()
    return None

def ensure_account():
    """确保账号池有带有效 cookie 的可用账号；否则自动建匿名号并持久化 cookie。"""
    try:
        acc = pool.pick()
        if acc and pool.cookie_string(acc):
            return True
    except Exception:
        pass
    try:
        import urllib.request, json as _json
        url = _up_client.build_url(_up_client.base, "/v1/users/anonymous")
        hdr = _up_client.build_headers("POST", "/v1/users/anonymous", {})
        req = urllib.request.Request(url, data=_json.dumps({}).encode(), headers=hdr, method="POST")
        resp = _up_client.opener.open(req, timeout=15)
        body = resp.read().decode("utf-8", "replace")
        data = _json.loads(body) if body else {}
        uid = (data.get("user") or {}).get("id") or "anon"
        acc = pool.add({"id": uid, "name": (data.get("user") or {}).get("display_name") or "anonymous"})
        # 用账号池的 absorb_cookies 吸收 Set-Cookie（只留真值，跳过清空头）
        pool.absorb_cookies(acc, resp.headers)
        ck = pool.cookie_string(acc)
        print("[kanju] created anonymous account", uid, "cookie_ok=", bool(ck), flush=True)
        return bool(ck)
    except Exception as e:
        print("[kanju] ensure_account failed:", e, flush=True)
        return False

# 启动时后台建号（不阻塞 server 启动）
def _boot_account():
    import time as _t
    _t.sleep(2)
    ensure_account()

MIME = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".json": "application/json; charset=utf-8",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml", ".ico": "image/x-icon", ".mp4": "video/mp4",
}

# ---------- 缓存 ----------
class TTLCache:
    def __init__(self, maxn=500):
        self.d = {}
        self.maxn = maxn
        self.lock = threading.Lock()
    def get(self, k, ttl):
        with self.lock:
            v = self.d.get(k)
            if v and time.time() - v[0] < ttl:
                return v[1]
        return None
    def get_stale(self, k, maxttl):
        with self.lock:
            v = self.d.get(k)
            if v and time.time() - v[0] < maxttl:
                return v[1]
        return None
    def set(self, k, val):
        with self.lock:
            if len(self.d) >= self.maxn:
                try: self.d.pop(next(iter(self.d)))
                except Exception: pass
            self.d[k] = (time.time(), val)

home_cache = TTLCache(60)
rank_cache = TTLCache(200)
search_cache = TTLCache(500)
HOME_TTL = 180
HOME_STALE = 86400
SEARCH_TTL = 300
RANK_TTL = 180

# ---------- 卡片归一化 ----------
def proxy_img(url):
    if not isinstance(url, str) or not url.startswith("http"):
        return None
    return img_sign(url)

def img_sign(url):
    tok = base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
    sig = hmac.new(RELAY_SECRET.encode(), tok.encode(), hashlib.sha256).hexdigest()[:16]
    return "/img/%s.%s" % (tok, sig)

def pick_poster(c):
    if not isinstance(c, dict):
        return None
    for k in ("poster_url", "carousel_url", "backdrop_url", "vertical_cover_url", "cover_url"):
        u = c.get(k)
        if isinstance(u, str) and u.startswith("http") and "placeholder-poster.svg" not in u:
            return proxy_img(u) or u
    return None

def pick_poster_loose(c):
    p = pick_poster(c)
    if p: return p
    if isinstance(c, dict):
        for k in ("poster", "cover_url", "cover", "image_url", "image", "thumb", "thumbnail"):
            u = c.get(k)
            if isinstance(u, str) and u.startswith("http"):
                return proxy_img(u) or u
    return None

def dedupe_cards(lst):
    if not isinstance(lst, list): return lst
    by = {}; order = []
    for c in lst:
        if not c: continue
        k = "%s|%s" % (c.get("title", ""), c.get("year", ""))
        if k not in by:
            by[k] = c; order.append(k); continue
        prev = by[k]
        if not prev.get("poster") and c.get("poster"):
            c["heat"] = max(c.get("heat", 0) or 0, prev.get("heat", 0) or 0)
            by[k] = c
        elif prev.get("poster") and c.get("poster"):
            prev["heat"] = max(prev.get("heat", 0) or 0, c.get("heat", 0) or 0)
    return [by[k] for k in order]

def card_of(c, with_groups=False):
    d = {
        "id": c.get("id"), "title": c.get("title"), "kind": c.get("content_kind"),
        "year": c.get("year"), "area": c.get("area"), "genres": c.get("genres") or [],
        "remarks": c.get("remarks"), "poster": pick_poster_loose(c),
        "heat": c.get("heat_value") or 0,
        "playable": (c.get("availability") or {}).get("playable", True) is not False,
        "playState": (c.get("availability") or {}).get("state"),
    }
    if with_groups:
        d["groups"] = [
            {"id": g.get("id"), "label": g.get("label"), "type": g.get("type"), "count": g.get("episode_count")}
            for g in (c.get("playback_groups") or [])
        ]
    return d

def norm_eps(lst):
    out = []
    for e in (lst or []):
        out.append({
            "id": e.get("id"), "number": e.get("number"), "title": e.get("title"),
            "token": e.get("token"), "episodeToken": e.get("episode_token") or e.get("token"),
            "duration": e.get("duration"), "playable": e.get("playable", True),
        })
    return out

def is_hls(line):
    if not isinstance(line, dict): return False
    if str(line.get("urlKind") or line.get("url_kind") or "").lower() == "m3u8": return True
    return ".m3u8" in str(line.get("url") or "").lower()

# ---------- 业务处理器 ----------
def _pool_list():
    try: return pool.list_accounts()
    except Exception: return pool.list()

def api_health(q, p, body):
    return {"ok": True, "ts": int(time.time() * 1000), "upstream": up.DEFAULT_BASE, "accounts": len(_pool_list())}

def api_home(q, p, body):
    cur = q.get("cursor", [None])[0]
    params = {"scope": "public", "mode": "page" if cur else "preview", "sections": "3", "cards": "12"}
    if cur: params["cursor"] = cur
    ckey = "home|" + urlencode(params)
    hit = home_cache.get(ckey, HOME_TTL)
    if hit: return dict(hit, cached=True)
    stale = home_cache.get_stale(ckey, HOME_STALE)
    def build(data):
        return {
            "ok": True,
            "sections": [
                {
                    "id": s.get("id"), "title": s.get("title"), "subtitle": s.get("subtitle"),
                    "type": s.get("type"),
                    "cards": [card_of(c, True) for c in (s.get("cards") or [])],
                } for s in (data.get("sections") or [])
            ],
            "nextCursor": data.get("next_cursor"),
            "sourceStatuses": data.get("source_statuses") or [],
        }
    try:
        r = up.call("GET", "/v1/feed/home?" + urlencode(params))
        val = build(r.get("data") or {})
        home_cache.set(ckey, val)
        return val
    except Exception as e:
        if stale: return dict(stale, cached=True, stale=True, error="upstream_slow")
        return {"ok": False, "code": "home_failed", "message": str(e)}

def api_rank(q, p, body):
    kind = q.get("kind", [None])[0]; genre = q.get("genre", [None])[0]
    try: limit = int(q.get("limit", ["30"])[0])
    except Exception: limit = 30
    key = "%s|%s|%s" % (kind, genre, limit)
    hit = rank_cache.get(key, RANK_TTL)
    if hit: return dict(hit, cached=True)
    KINDS = ["movie", "series", "anime", "variety", "short_drama", "documentary"]
    from concurrent.futures import ThreadPoolExecutor
    def fetch(k):
        params = {"page": "1", "limit": "20", "kind": k}
        if genre: params["genre"] = genre
        try: return (up.call("GET", "/v1/browse/catalog?" + urlencode(params)).get("data") or {}).get("cards") or []
        except Exception: return []
    kinds = [kind] if kind else KINDS
    cards = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for lst in ex.map(fetch, kinds):
            for c in lst:
                if c.get("id"): cards[c["id"]] = c
    if not cards:
        stale = rank_cache.get_stale(key, 86400)
        if stale: return dict(stale, stale=True)
        return {"ok": False, "code": "rank_failed", "message": "排行数据为空"}
    ordered = sorted(cards.values(), key=lambda c: (c.get("heat_value") or 0, c.get("playback_count") or 0), reverse=True)
    items = dedupe_cards([card_of(c) for c in ordered])[:limit]
    val = {"ok": True, "kind": kind, "genre": genre, "items": items}
    rank_cache.set(key, val)
    return val

def api_search(q, p, body):
    kw = (q.get("q", [""])[0] or "").strip()
    if not kw: return {"ok": False, "code": "empty_query", "message": "请输入关键词"}
    try: lim = int(q.get("limit", ["20"])[0])
    except Exception: lim = 20
    pg = q.get("page", ["1"])[0]
    skey = "search|%s|%s|%s" % (kw, pg, lim)
    hit = search_cache.get(skey, SEARCH_TTL)
    if hit: return dict(hit, cached=True)
    stale = search_cache.get_stale(skey, 86400)
    params = {"intent": "catalog_search", "q": kw, "limit": str(lim)}
    if pg: params["page"] = pg
    try:
        r = up.call("GET", "/v1/browse/catalog?" + urlencode(params))
        data = r.get("data") or {}
        val = {
            "ok": True, "keyword": kw,
            "items": dedupe_cards([card_of(c) for c in (data.get("cards") or [])]),
            "suggest": [], "pagination": data.get("pagination"),
            "sourceStatuses": data.get("source_statuses") or [],
        }
        search_cache.set(skey, val)
        return val
    except Exception as e:
        if stale: return dict(stale, stale=True)
        return {"ok": False, "code": "search_failed", "message": str(e)}

movie_cache = TTLCache(120)

def api_movie(q, p, body):
    mid = (p[0] if p else None) or q.get("id", [""])[0]
    if not mid: return {"ok": False, "reason": "no_id", "message": "缺少影片 id"}
    want_all = q.get("episodes", [None])[0] != "window"
    ck = "movie|%s|%s" % (mid, want_all)
    hit = movie_cache.get(ck, 300)
    if hit: return hit
    params = {"episodes": "all"} if want_all else {"episodes": "window", "episode_limit": q.get("episode_limit", ["20"])[0]}
    r = up.call("GET", "/v1/catalog/" + quote(mid, safe="") + "?" + urlencode(params))
    d = r.get("data") or {}
    out = {
        "ok": True,
        "movie": {
            "id": d.get("id"), "title": d.get("title"), "kind": d.get("content_kind"),
            "year": d.get("year"), "area": d.get("area"), "language": d.get("language"),
            "genres": d.get("genres"), "actors": d.get("actors"), "directors": d.get("directors"),
            "poster": pick_poster(d), "backdrop": d.get("backdrop_url"),
            "remarks": d.get("remarks"), "description": d.get("description"),
            "updateStatus": d.get("update_status"), "progressText": d.get("episode_progress_text"),
            "episodeCount": d.get("episode_count"), "availableCount": d.get("available_episode_count"),
        },
        "episodes": norm_eps(d.get("episodes")),
        "episodeCount": d.get("episode_count"), "totalEpisodeCount": d.get("total_episode_count"),
        "pagination": d.get("episode_pagination"),
        "variants": [{"id": v.get("id"), "label": v.get("season_label"), "year": v.get("year"), "count": v.get("episode_count")} for v in (d.get("variants") or [])],
        "seasons": d.get("seasons") or [], "playbackGroups": d.get("playback_groups") or [],
    }
    if out.get("episodes") or out.get("movie"):
        movie_cache.set(ck, out)
    return out

def api_episodes(q, p, body):
    mid = (p[0] if p else None) or q.get("id", [""])[0]
    if not mid: return {"ok": False, "reason": "no_id", "message": "缺少影片 id", "episodes": []}
    offset = q.get("offset", ["0"])[0]
    params = {"offset": str(offset), "limit": q.get("limit", ["48"])[0]}
    d = (up.call("GET", "/v1/catalog/" + quote(mid, safe="") + "/episodes?" + urlencode(params)).get("data") or {})
    return {"ok": True, "episodes": norm_eps(d.get("episodes")), "pagination": d.get("episode_pagination")}

def api_play(q, p, body):
    token = (p[0] if p else None) or q.get("token", [""])[0]
    if not token: return {"ok": False, "message": "缺少播放 token"}
    try:
        ensure_account()
    except Exception:
        pass
    r = linesmod.resolve_with_failover(token, up, official_only=True,
                                       max_tries=4, probe_timeout=2.5, fast=True)
    if not r.get("ok"):
        return {"ok": False, "nativeExhausted": True, "tried": r.get("tried", []), "lines": r.get("lines", [])}
    line = r["line"]
    url = line.get("url")
    hls = is_hls(line)
    val = {
        "ok": True, "url": url, "kind": "hls" if hls else "mp4",
        "provider": line.get("provider"), "label": line.get("label"),
        "triedCount": len(r.get("tried", [])), "degraded": r.get("degraded", False),
        "lines": r.get("lines", []), "allLines": r.get("allLines", []),
    }
    # 直连判定：MP4 源让浏览器直连 CDN（浏览器在国内连国内 CDN 快；
    # 容器在新加坡中转国内 CDN 会超时）。HLS 必须走中转（m3u8 分片需重写）。
    val["direct"] = bool(not hls and url and url.startswith("http"))
    val["relayUrl"] = relaymod.sign_url(url)
    return val

def api_probe(q, p, body):
    u = q.get("url", [""])[0]
    if not u: return {"ok": False, "message": "url required"}
    pr = linesmod.probe(u)
    return dict(pr, url=u)

def api_accounts(q, p, body):
    return {"ok": True, "accounts": _pool_list(), "active": pool.get_active()}

def api_accounts_refresh(q, p, body):
    try:
        acc = pool.create_anonymous(up_call)
        return {"ok": True, "account": acc, "accounts": _pool_list()}
    except Exception as e:
        return {"ok": False, "message": str(e)}

def api_session(q, p, body):
    lst = _pool_list()
    active = pool.get_active()
    if not active and lst:
        active = lst[0].get("id")
        pool.set_active(active)
    cur = next((a for a in lst if str(a.get("id")) == str(active)), None)
    return {"ok": True, "active": cur, "accounts": lst, "activeId": active, "fallback": None}

def api_session_switch(q, p, body):
    aid = (body or {}).get("id") or (body or {}).get("accountId")
    return pool.set_active(aid)

def api_hb(q, p, body):
    return {"ok": True, "ts": int(time.time() * 1000)}

# CMS handlers
def api_cms(q, p, body, action):
    try:
        if action == "sites": return {"ok": True, "sites": cmsmod.site_list()}
        if action == "home":
            return {"ok": True, "sections": cmsmod.home(limit=int(q.get("limit", ["24"])[0]))}
        if action == "search":
            kw = q.get("q", [""])[0]
            try: pg = int(q.get("page", ["1"])[0])
            except Exception: pg = 1
            return {"ok": True, "items": cmsmod.search(kw, page=pg), "keyword": kw}
        if action == "detail":
            wd = q.get("wd", [""])[0] or q.get("id", [""])[0]
            return {"ok": True, "data": cmsmod.detail(wd)}
        if action == "sources":
            # 前端: /api/cms/sources?title=&ep=&pages=
            title = q.get("title", [""])[0]
            try: pages = int(q.get("pages", ["2"])[0])
            except Exception: pages = 2
            fn = getattr(cmsmod, "sources", None) or getattr(cmsmod, "search_sources", None)
            items = fn(title, pages=pages) if fn else cmsmod.search(title)
            return {"ok": True, "items": items, "count": len(items)}
        if action == "play":
            # 前端: ?id=&source=&ep=  或  ?url=
            raw = q.get("url", [""])[0]
            cid = q.get("id", [""])[0]
            src = q.get("source", [""])[0]
            ep = q.get("ep", ["1"])[0]
            if raw:
                return {"ok": True, "url": raw, "direct": False}
            fn = getattr(cmsmod, "play", None)
            if fn:
                return {"ok": True, **fn(cid, src, ep)}
            return {"ok": False, "message": "cms play unavailable"}
    except Exception as e:
        return {"ok": False, "message": str(e)}
    return {"ok": False, "message": "unknown cms action"}

def api_cast_devices(q, p, body):
    return {"ok": True, "devices": []}

def api_cast_pair(q, p, body):
    return {"ok": False, "message": "投屏配对需浏览器原生 Remote Playback / AirPlay"}

def api_danmaku(q, p, body):
    token = (q.get("episode", [""])[0] or q.get("token", [""])[0])
    try:
        frm = int(float(q.get("from", ["0"])[0] or 0))
    except Exception:
        frm = 0
    try:
        to = int(float(q.get("to", [str(frm + 300000)])[0] or (frm + 300000)))
    except Exception:
        to = frm + 300000
    try:
        return danmaku.read_episode(token, frm, to, up_call)
    except Exception as e:
        return {"ok": False, "code": "danmaku_error", "message": str(e)}

ROUTES = {
    ("GET", "/api/health"): api_health,
    ("GET", "/api/home"): api_home,
    ("GET", "/api/rank"): api_rank,
    ("GET", "/api/search"): api_search,
    ("GET", "/api/movie"): api_movie,
    ("GET", "/api/episodes"): api_episodes,
    ("GET", "/api/play"): api_play,
    ("GET", "/api/probe"): api_probe,
    ("GET", "/api/accounts"): api_accounts,
    ("POST", "/api/accounts/refresh"): api_accounts_refresh,
    ("GET", "/api/session"): api_session,
    ("POST", "/api/session/switch"): api_session_switch,
    ("GET", "/api/hb"): api_hb,
    ("POST", "/api/hb"): api_hb,
    ("GET", "/api/danmaku"): api_danmaku,
    ("GET", "/api/cast/devices"): api_cast_devices,
    ("POST", "/api/cast/pair"): api_cast_pair,
}

PREFIX_ROUTES = [
    ("GET", re.compile(r"^/api/movie/([^/]+)$"), api_movie),
    ("GET", re.compile(r"^/api/episodes/([^/]+)$"), api_episodes),
    ("GET", re.compile(r"^/api/play/([^/]+)$"), api_play),
    ("GET", re.compile(r"^/api/cms/(sites|home|search|detail|play)$"), None),  # handled specially
]

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, fmt, *args):
        pass
    def send_json(self, obj, status=200, extra=None):
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers()
        try: self.wfile.write(payload)
        except Exception: pass
    def send_bytes(self, data, ctype, status=200, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers()
        try: self.wfile.write(data)
        except Exception: pass
    def read_json(self):
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n <= 0: return {}
            return json.loads(self.rfile.read(n))
        except Exception: return {}
    def do_OPTIONS(self):
        self.send_json({}, 200)
    def do_GET(self):
        self.dispatch()
    def do_POST(self):
        self.dispatch()
    def dispatch(self):
        try:
            u = urlparse(self.path)
            path = unquote(u.path)
            q = parse_qs(u.query, keep_blank_values=True)
            body = self.read_json() if self.command == "POST" else {}
            # 媒体中继
            if path.startswith("/relay/"):
                relaymod.handle_relay(self, path[len("/relay/"):], q); return
            # 海报代理
            if path.startswith("/img/"):
                handle_img(self, path[len("/img/"):], q); return
            # 精确路由
            fn = ROUTES.get((self.command, path))
            p = []
            if fn is None:
                for meth, rx, f in PREFIX_ROUTES:
                    if meth == self.command:
                        m = rx.match(path)
                        if m:
                            p = list(m.groups())
                            fn = f
                            break
            # CMS 特殊路由
            if path.startswith("/api/cms/"):
                action = path[len("/api/cms/"):]
                self.send_json(api_cms(q, p, body, action)); return
            if fn:
                try:
                    self.send_json(fn(q, p, body))
                except Exception as e:
                    self.send_json({"ok": False, "code": "handler_error", "message": str(e)}, 502)
                return
            # 静态文件
            if not path.startswith("/api/"):
                serve_static(self, path); return
            self.send_json({"ok": False, "code": "not_found", "path": path}, 404)
        except Exception as e:
            try: self.send_json({"ok": False, "code": "server_error", "message": str(e)}, 500)
            except Exception: pass

import gzip as _gzip

# 可 gzip 的文本类型
_GZIP_EXT = {".js", ".css", ".html", ".json", ".svg", ".txt", ".mjs", ".map"}

def serve_static(handler, path):
    rel = "index.html" if path in ("/", "") else path.lstrip("/")
    full = os.path.abspath(os.path.join(PUBLIC, rel))
    if not full.startswith(os.path.abspath(PUBLIC)) or not os.path.isfile(full):
        handler.send_bytes(b"Not found", "text/plain; charset=utf-8", 404); return
    ext = os.path.splitext(full)[1].lower()
    try:
        data = open(full, "rb").read()
    except Exception:
        handler.send_bytes(b"error", "text/plain", 500); return
    ctype = MIME.get(ext, "application/octet-stream")
    extra = {}
    # 静态资源缓存头（配合 CF 边缘缓存）
    if ext in _GZIP_EXT:
        extra["Cache-Control"] = "public, max-age=604800"
    elif ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff2", ".ttf"):
        extra["Cache-Control"] = "public, max-age=604800"
    # gzip 压缩文本资源（体积降 3-4 倍，源站带宽紧张时关键）
    accept_enc = (handler.headers.get("Accept-Encoding") or "").lower()
    if "gzip" in accept_enc and ext in _GZIP_EXT and len(data) > 1024:
        try:
            data = _gzip.compress(data, 6)
            extra["Content-Encoding"] = "gzip"
            extra["Vary"] = "Accept-Encoding"
        except Exception:
            pass
    handler.send_bytes(data, ctype, extra=extra)

def handle_img(handler, token, q):
    try:
        raw = token.split(".")[0]
        pad = "=" * (-len(raw) % 4)
        url = base64.urlsafe_b64decode(raw + pad).decode()
        sig = hmac.new(RELAY_SECRET.encode(), raw.encode(), hashlib.sha256).hexdigest()[:16]
        if "." in token and token.split(".", 1)[1] != sig:
            handler.send_bytes(b"bad sig", "text/plain", 403); return
        data, ctype = relaymod.fetch_image(url)
        b64 = q.get("b64", ["0"])[0] == "1"
        if b64:
            handler.send_json({"ok": True, "data": "data:%s;base64,%s" % (ctype, base64.b64encode(data).decode())})
        else:
            handler.send_bytes(data, ctype, extra={"Cache-Control": "public, max-age=86400"})
    except Exception as e:
        handler.send_bytes(("img error: %s" % e).encode(), "text/plain", 502)

def main():
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print("[kanju] Python port listening on %s:%d" % (HOST, PORT), flush=True)
    threading.Thread(target=_boot_account, daemon=True).start()
    srv.serve_forever()

if __name__ == "__main__":
    main()
