#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""苹果CMS v10 采集站备用片源（纯标准库移植自 cms/sources.js）。"""
import os, re, json, time, urllib.parse, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor

TIMEOUT = float(os.environ.get("CMS_TIMEOUT_MS", "8000")) / 1000

DEFAULT_SITES = [
    {"key": "ffzy", "name": "非凡资源", "base": "https://api.ffzyapi.com/api.php/provide/vod/"},
    {"key": "hhzy", "name": "豪华资源", "base": "https://hhzyapi.com/api.php/provide/vod/"},
    {"key": "hongniu", "name": "红牛资源", "base": "https://www.hongniuzy2.com/api.php/provide/vod/"},
    {"key": "jinying", "name": "金鹰资源", "base": "https://jyzyapi.com/api.php/provide/vod/"},
    {"key": "mdzy", "name": "魔都资源", "base": "https://www.mdzyapi.com/api.php/provide/vod/"},
    {"key": "uku", "name": "U酷资源", "base": "https://api.ukuapi88.com/api.php/provide/vod/"},
    {"key": "zuida", "name": "最大资源", "base": "https://api.zuidapi.com/api.php/provide/vod/"},
    {"key": "zy360", "name": "360资源", "base": "https://360zyzz.com/api.php/provide/vod/"},
]
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"


def site_list():
    raw = os.environ.get("CMS_SITES")
    if raw:
        try:
            arr = json.loads(raw)
            if isinstance(arr, list) and arr:
                return [{"key": s.get("key", "?"), "name": s.get("name", s.get("key", "?")), "base": s.get("base", "")} for s in arr]
        except Exception:
            pass
    return [{"key": s["key"], "name": s["name"]} for s in DEFAULT_SITES]


def parse_play_urls(play_url):
    out = []
    for seg in str(play_url or "").split("#"):
        i = seg.find("$")
        if i < 0:
            continue
        name = seg[:i].strip()
        url = seg[i + 1:].strip()
        if "$$$" in url or re.search(r"\$https?://", url, re.I):
            found = re.findall(r"https?://[^\s$]+", url)
            if not found:
                continue
            url = next((u for u in found if re.search(r"\.(m3u8|mp4|mkv|flv|ts)(\?|$)", u, re.I)), found[-1])
        if not re.match(r"^https?://", url, re.I):
            continue
        is_media = bool(re.search(r"\.(m3u8|mp4|mkv|flv|ts)(\?|#|$)", url, re.I))
        is_share = bool(re.search(r"/share/|[?&]share=", url, re.I))
        if not is_media and not is_share and not re.search(r"/(hls|playlist)/", url, re.I):
            continue
        out.append({"name": name or "第%d集" % (len(out) + 1), "url": url, "needsResolve": is_share and not is_media})
    return out


def _normalize(site_key, it):
    content = re.sub(r"<[^>]+>", "", str(it.get("vod_content") or it.get("vod_blurb") or "")).strip()
    return {
        "source": site_key,
        "vod_id": it.get("vod_id", it.get("vodId")),
        "title": str(it.get("vod_name") or it.get("vodName") or "").strip(),
        "year": str(it.get("vod_year") or "").strip() or None,
        "area": str(it.get("vod_area") or "").strip() or None,
        "kind": str(it.get("type_name") or it.get("vod_class") or "").strip() or None,
        "remarks": str(it.get("vod_remarks") or "").strip() or None,
        "pic": it.get("vod_pic"),
        "actors": [s.strip() for s in str(it.get("vod_actor") or "").split(",") if s.strip()],
        "director": str(it.get("vod_director") or "").strip() or None,
        "content": content,
        "episodes": parse_play_urls(it.get("vod_play_url") or it.get("vodPlayUrl")),
        "updated_at": it.get("vod_time"),
    }


def _fetch_site(site, params):
    q = urllib.parse.urlencode(params)
    url = site["base"] + "?" + q
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        return data
    except Exception:
        return None


def _query(site, ac, keyword=None, page=1):
    params = {"ac": ac}
    if keyword:
        params["wd"] = keyword
    if ac == "list":
        params["pg"] = str(page)
    data = _fetch_site(site, params)
    if not data:
        return []
    return data.get("list") or []


def search(keyword, page=1):
    """按关键词并发搜索各站，返回归一化条目（去重 title+year）。"""
    def one(site):
        ac = site.get("searchAc", "search")
        items = _query(site, ac, keyword, page)
        return [_normalize(site["key"], it) for it in items]
    out, seen = [], set()
    with ThreadPoolExecutor(max_workers=8) as ex:
        for lst in ex.map(one, DEFAULT_SITES):
            for it in lst:
                if not it.get("title"):
                    continue
                k = (it["title"], it.get("year"))
                if k in seen:
                    continue
                seen.add(k)
                out.append(it)
    return out


def sources(title, pages=2):
    """按剧名找采集源（前端 /api/cms/sources 用）。"""
    items = search(title, page=1)
    return [{
        "source": it["source"], "vod_id": it["vod_id"], "title": it["title"],
        "year": it.get("year"), "episodes": it.get("episodes", []),
        "count": len(it.get("episodes", [])), "pic": it.get("pic"),
    } for it in items]


def home(limit=24):
    """CMS 首页：各站最新列表。"""
    def one(site):
        items = _query(site, "list", None, 1)
        return [_normalize(site["key"], it) for it in items[:limit]]
    sections = []
    name_map = {s["key"]: s["name"] for s in DEFAULT_SITES}
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(one, s): s for s in DEFAULT_SITES}
        for fut, site in futs.items():
            try:
                items = fut.result()
            except Exception:
                items = []
            if items:
                sections.append({"id": site["key"], "title": name_map.get(site["key"], site["key"]), "cards": items[:limit]})
    return sections


def detail(wd):
    """按剧名取详情（第一个命中的站）。"""
    for it in search(wd, 1):
        if it.get("title") and wd and (wd in it["title"] or it["title"] in wd):
            return it
    items = search(wd, 1)
    return items[0] if items else None


def play(vod_id, source, ep):
    """取某一集播放地址。source=站key, vod_id, ep=集号(从1)。"""
    site = next((s for s in DEFAULT_SITES if s["key"] == source), None)
    if not site:
        return {"ok": False, "message": "未知采集站"}
    items = _query(site, "detail", None, 1)  # detail 需要 id 参数，下面单独处理
    params = {"ac": "detail", "ids": str(vod_id)}
    data = _fetch_site(site, params)
    lst = (data or {}).get("list") or []
    if not lst:
        return {"ok": False, "message": "采集站无详情"}
    it = _normalize(source, lst[0])
    eps = it.get("episodes") or []
    try:
        idx = int(ep) - 1
    except Exception:
        idx = 0
    if 0 <= idx < len(eps):
        return {"ok": True, "url": eps[idx]["url"], "name": eps[idx]["name"], "episodes": eps, "direct": False}
    return {"ok": False, "message": "集数不存在", "episodes": eps}


if __name__ == "__main__":
    print("站点:", [s["key"] for s in site_list()])
    p = parse_play_urls("第1集$https://x.com/a.m3u8#第2集$https://x.com/b.mp4")
    print("解析:", p)
    assert len(p) == 2 and p[0]["name"] == "第1集"
    print("cms.py selftest PASS")
