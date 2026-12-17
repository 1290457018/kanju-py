"""
kanju.ai 上游「签名 + 上游客户端」模块的 Python 等价移植。

对应源码（Node.js）:
  backend/src/upstream/sign.js
  backend/src/upstream/client.js

纯标准库实现（Python 3.10+，无第三方依赖），适配 Alpine Python 容器。

签名协议（与 sign.js 完全一致）:
    message   = `${METHOD}\\n${canonical_path(path_or_url)}\\n${ts}\\n${nonce}`
    signature = HMAC-SHA256(key=SIGN_KEY, message).digest('hex')
    ts        = Date.now() 的毫秒时间戳（字符串）
    nonce     = crypto.randomBytes(16).toString('hex')（32 个小写 hex 字符）

三条铁律（移植时逐条保持）:
  1) 签名必须对**规范化后**的 path+query 原文计算；/canonical_path 同时用于签名与
     实际发送 URL，保证两者逐字节一致。若 query 由 urlencode 生成，必须先规范化再
     同时喂给签名函数和请求函数（见 UpstreamClient.build_url）。
  2) timestamp 是毫秒，每次现取现签。
  3) nonce 是 16 字节随机数的小写 hex，一次一用。

canonical_path 的行为对齐 Node.js `new URL(pathOrUrl, 'https://kanju.ai')` 的
`u.pathname + u.search`（已用 node 实测多组用例，见文件末尾自测）:
  * 丢弃 origin / fragment，相对路径以 https://kanju.ai 为 base；
  * `//host/path` 的 host 被当作 origin 丢弃，只保留 /path；
  * 路径做 WHATWG dot-segment 归一化（/a/../b -> /b、/a/./b -> /a/b），且
    `%2e`/`%2E` 视为点段（JS 的 URL 会先解码点段再做归一化）；
  * 路径中已有的 `%xx` 保留原始大小写；非法百分号序列（如 %zz、裸露的 %）原样保留；
  * 路径中的裸空格 / 非 ASCII 字符按 UTF-8 百分号编码，**大写 hex**（空格 -> %20）；
  * query 完全保留原始编码顺序与重复键；已有 `%xx` 保留原始大小写；裸空格 -> %20，
    裸非 ASCII -> 大写 hex 的 UTF-8 编码；`+` 保持为 `+`（不解码成空格）；
    `?`、`&`、`=`、`;`, `,`、`/`、`@`、`:`、`"`、`<`、`>`、`` ` ``、`{`、`|`、`}`、
    `^`、`[`、`]`、反斜杠、`*` 等 query 允许的字符原样保留；`#` 之后是 fragment 被丢弃。

注意本文件只移植 sign.js 的全部逻辑与 client.js 的「底层 HTTP 请求 + JSON 解析」
部分。client.js 中的账号池调度、会话重放、额度熔断、重试、代理三级容错、透明 GET
缓存等属于上层业务逻辑，不在本模块范围内；差异详见文件末尾注释。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping, MutableMapping, Optional

# ---------------------------------------------------------------------------
# sign.js
# ---------------------------------------------------------------------------

try:
    SIGN_KEY = os.environ.get("KANJU_SIGN_KEY") or (
        "557d0e4ae929f438da6bd84412374e6086b8af09b3fed54bf22601d5bf8c54a0"
    )
except Exception:  # 极端环境下 os.environ 不可用时使用静态密钥
    SIGN_KEY = "557d0e4ae929f438da6bd84412374e6086b8af09b3fed54bf22601d5bf8c54a0"

CLIENT_HEADERS = {
    "x-ai-movie-client-name": "dianyingtiantang-frontend",
    "x-ai-movie-client-version": "1.0.0",
    "x-ai-movie-build-version": (
        "dianyingtiantang-v2026.10.30.2-api-build-boundary-ee3385411179-web"
    ),
    "x-ai-movie-protocol-version": "2026-07-05.library-v2.playback-v1",
}

# 上游基址：默认直连 kanju.ai；若容器出口 IP 被 kanju 风控 reset，
# 设 KANJU_BASE 指向 CF Worker 中转（如 https://relay.77xyz.loc.cc），
# 由 CF 边缘出口代请求 kanju.ai，签名协议不变（签名只含 path+query，不含 origin）。
DEFAULT_BASE = os.environ.get("KANJU_BASE", "https://kanju.ai").rstrip("/")


# ---------------------------------------------------------------------------
# JS `new URL(x, base).pathname + .search` 的等价实现
# ---------------------------------------------------------------------------

def _is_dot_segment(raw: str) -> bool:
    """判断 path 段是否等价于 '.' / '..'（JS URL 会解码 %2e 后再判断）。"""
    decoded = urllib.parse.unquote(raw).lower()
    return decoded == "." or decoded == ".."


def _remove_dot_segments(path: str) -> str:
    """按 WHATWG URL 规则处理 '/' 分隔的 path 段，含 %2e / %2E 点段。"""
    if not path:
        return "/"
    leading_slash = path.startswith("/")
    parts = path.split("/")
    stack: list[str] = []
    for part in parts:
        if part == "" or part == ".":
            # 保留中间的空段（JS: /v2//a/b 的双斜杠不折叠）
            if part == "" and stack and stack[-1] != "" and not leading_slash:
                stack.append("")
            elif part == "":
                stack.append("")
            continue
        if _is_dot_segment(part):
            if urllib.parse.unquote(part).lower() == "..":
                if stack and stack[-1] != "":
                    stack.pop()
                elif stack and stack[-1] == "" and len(stack) > 1:
                    # '/a/../../b' 作废到根，根斜杠本身保留
                    stack.pop()
                    if not stack:
                        stack.append("")
            continue
        stack.append(part)
    res = "/".join(stack)
    if leading_slash and not res.startswith("/"):
        res = "/" + res
    return res or "/"


def _pct_encode_js(data: bytes, preserve_existing_escapes: bool) -> str:
    """
    字节级百分号规范化：对齐 JS URL 序列化器。

    - 合法的 %HH 原样保留（大小写不变）——这是关键，JS 不会重写既有编码；
    - 非法序列 '%'、'%z'、'%zz' 原样保留（JS 同样不动它们）；
    - 其他字节按 WHATWG percent-encode set 判断：不在集合里的 ASCII 原样，
      否则编码成 %HH（大写 hex），非 ASCII 一律 UTF-8 -> %HH（大写）。
    """
    out: list[str] = []
    i = 0
    n = len(data)
    while i < n:
        b = data[i]
        if b == 0x25:  # '%'
            if i + 2 < n:
                h1, h2 = data[i + 1], data[i + 2]
                if _is_hex(h1) and _is_hex(h2):
                    out.append(chr(b) + chr(h1) + chr(h2))
                    i += 3
                    continue
            # 非法序列：原样输出，逐字节
            out.append("%")
            i += 1
            continue
        if b < 0x80:
            ch = chr(b)
            if _needs_encode(b, preserve_existing_escapes):
                out.append("%%%02X" % b)
            else:
                out.append(ch)
            i += 1
        else:
            # UTF-8 字节序列 -> 大写 hex
            out.append("%%%02X" % b)
            i += 1
    return "".join(out)


def _is_hex(b: int) -> bool:
    return 0x30 <= b <= 0x39 or 0x41 <= b <= 0x46 or 0x61 <= b <= 0x66


# WHATWG URL 的 UTF-8 编码集合（按字节），已用 node 实测校准：
#   C0 control (0x00-0x1F) + space (0x20) + C1 control (0x7F-0x9F) 恒编码；
#   path 额外编码: " # < > ? ` { }
#   query 额外编码: " # < > '   （注意 ? ` { } 在 query 中允许原样保留）
_C0_C1_AND_SPACE = frozenset(range(0x00, 0x21)) | frozenset(range(0x7F, 0xA0))
_PATH_ENCODE = _C0_C1_AND_SPACE | frozenset(ord(c) for c in '"#<>?`{}')
_QUERY_ENCODE = _C0_C1_AND_SPACE | frozenset(ord(c) for c in '"#<\'>')


def _needs_encode(b: int, query: bool) -> bool:
    if query:
        return b in _QUERY_ENCODE
    return b in _PATH_ENCODE


def canonical_path(path_or_url: str) -> str:
    """
    返回与 Node.js `new URL(path_or_url, 'https://kanju.ai')` 的
    `pathname + search` 等价的字符串； fragment 被丢弃。

    签名和实际请求必须使用本函数的输出，否则 query 编码/大写 hex 不一致会验签失败。
    """
    if path_or_url is None:
        s = ""
    elif isinstance(path_or_url, str):
        s = path_or_url
    else:
        s = str(path_or_url)

    # JS URL 会先剥离首尾 C0 控制字符和空白
    s = s.strip("\x00\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c\x0d"
                "\x0e\x0f\x10\x11\x12\x13\x14\x15\x16\x17\x18\x19\x1a"
                "\x1b\x1c\x1d\x1e\x1f ")

    # 分离 fragment（JS 的 URL 把 '#' 之后当作 hash，不参与 path+search）
    hash_i = s.find("#")
    if hash_i >= 0:
        s = s[:hash_i]

    # 用 urllib.parse 拆解 origin / path / query
    parts = urllib.parse.urlsplit(s)
    if parts.scheme and parts.netloc:
        path = parts.path
        query = parts.query
    else:
        # 无 scheme://host 的情形：JS 以 https://kanju.ai 为 base 解析。
        # 若输入形如 'host:1234/x'，JS 会把它当 scheme='host:' 的相对 URL，
        # 这里用 urljoin 兜住主流情况。
        joined = urllib.parse.urljoin(DEFAULT_BASE + "/", s)
        parts = urllib.parse.urlsplit(joined)
        path, query = parts.path, parts.query

    if not path.startswith("/"):
        path = "/" + path

    # 路径：先做点段归一化（按解码后的段判断），再按 path encode set 逐字节编码
    path = _remove_dot_segments(path)
    path_enc = _pct_encode_js(path.encode("utf-8", "surrogatepass"), False)
    # 确保以 '/' 开头
    if not path_enc.startswith("/"):
        path_enc = "/" + path_enc

    # query：逐字节规范化，保留原有 %HH 大小写、'/'、'&'、'+' 等
    query_enc = _pct_encode_js(query.encode("utf-8", "surrogatepass"), True)

    return path_enc + ("?" + query_enc if query_enc else "")


def sign(method: str, path_or_url: str, ts: str, nonce: str) -> str:
    """返回 HMAC-SHA256 签名的 hex 字符串（小写），与 sign.js 一致。"""
    msg = (
        str(method).upper()
        + "\n"
        + canonical_path(path_or_url)
        + "\n"
        + str(ts)
        + "\n"
        + str(nonce)
    )
    return hmac.new(
        SIGN_KEY.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def build_headers(
    method: str, path_or_url: str, extra: Optional[Mapping[str, str]] = None
) -> dict[str, str]:
    """构造上游请求头；ts/nonce 现取现签，extra 可覆盖任意头。"""
    ts = str(int(time.time() * 1000))  # Date.now()
    nonce = secrets.token_hex(16)     # 16 字节随机数的 hex（32 字符）
    headers: dict[str, str] = {
        "accept": "application/json",
        **CLIENT_HEADERS,
        "x-ai-movie-timestamp": ts,
        "x-ai-movie-nonce": nonce,
        "x-ai-movie-signature": sign(method, path_or_url, ts, nonce),
    }
    if extra:
        headers.update(dict(extra))
    return headers


# ---------------------------------------------------------------------------
# client.js: raw() + UpstreamError（底层 HTTP 与 JSON 解析部分）
# ---------------------------------------------------------------------------

class UpstreamError(Exception):
    """对应 client.js 的 UpstreamError（status / code / quotaExhausted）。"""

    def __init__(
        self,
        message: str,
        status: Optional[int] = None,
        code: Optional[str] = None,
        quota_exhausted: bool = False,
    ) -> None:
        super().__init__(message)
        self.name = "UpstreamError"
        self.status = status
        self.code = code
        self.quota_exhausted = bool(quota_exhausted)


class UpstreamClient:
    """
    封装对 https://kanju.ai 的请求：GET/POST，自动签名头，超时，返回解析 JSON 或 raw。

    等价于 client.js 的 `raw()`（不含账号池 / 重试 / 缓存等上层逻辑）。
    """

    UA = (
        "Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36"
    )

    def __init__(
        self,
        base: str = DEFAULT_BASE,
        timeout: float = 6.0,
        cookies: Optional[str] = None,
        extra_headers: Optional[Mapping[str, str]] = None,
        opener: Optional[urllib.request.OpenerDirector] = None,
    ) -> None:
        self.base = base.rstrip("/")
        self.UPSTREAM = self.base
        # 备用域：仅直连 kanju.ai 时启用；走 Worker 中转时禁用（Worker 自身已容错）
        if self.base == "https://kanju.ai":
            self.UPSTREAM_ALT = os.environ.get("UPSTREAM_ALT", "https://kanju10.ai").rstrip("/")
        else:
            self.UPSTREAM_ALT = os.environ.get("UPSTREAM_ALT", "").rstrip("/")
        self.timeout = float(
            os.environ.get("UPSTREAM_TIMEOUT_MS", str(int(timeout * 1000)))
        ) / 1000.0
        self.cookies = cookies
        self.extra_headers = dict(extra_headers or {})
        self.opener = opener or urllib.request.build_opener()

    @staticmethod
    def build_url(base: str, path_or_url: str) -> str:
        """
        把 (base, path_or_url) 拼成实际发送的绝对 URL。

        关键：发送用的 path+query 与签名用的 canonical_path 必须是同一字符串。
        对完整 URL 先 canonical_path 取出规范化的 path+query，再拼到 base 上，
        这样即使 path_or_url 里带 Unicode / 空格 / 相对路径，也不会出现
        「签 A 发 B」。若 query 由 urlencode 生成，也请先拼进 path_or_url 再调用本方法。
        """
        return base.rstrip("/") + canonical_path(path_or_url)

    def build_headers(
        self,
        method: str,
        path_or_url: str,
        body: Any = None,
        extra: Optional[Mapping[str, str]] = None,
    ) -> dict[str, str]:
        """构造完整请求头：签名头 + origin/referer/UA + cookie + content-type。"""
        headers: dict[str, str] = {
            "origin": self.base,
            "referer": self.base + "/",
            "user-agent": self.UA,
        }
        if self.cookies:
            headers["cookie"] = self.cookies
        if body is not None:
            headers["content-type"] = "application/json"
        if self.extra_headers:
            headers.update(self.extra_headers)
        if extra:
            headers.update(dict(extra))
        return build_headers(method, path_or_url, headers)

    def request(
        self,
        method: str,
        path_or_url: str,
        body: Any = None,
        extra_headers: Optional[Mapping[str, str]] = None,
        raw_response: bool = False,
    ) -> tuple[int, Any]:
        """
        发起请求，返回 (status, data)。

        data 为解析后的 JSON（dict/list/...）；响应体为空 -> None；JSON 解析失败
        -> {'raw': text} 字符串包裹（与 client.js 的 catch { data={raw:text} } 一致）。
        raw_response=True 时 data 为原始响应文本 str。
        """
        method = method.upper()
        bases = [self.base]
        if self.UPSTREAM_ALT and self.UPSTREAM_ALT not in bases:
            bases.append(self.UPSTREAM_ALT)
        last_net_err = None
        for idx, base in enumerate(bases):
            # 签名按目标域的 origin/referer 头重算（path+query 不变，签名 body 不含 origin，
            # 但 origin/referer 头要匹配当前域，避免备用域校验失败）
            headers = self.build_headers(method, path_or_url, body, extra_headers)
            headers["origin"] = base
            headers["referer"] = base + "/"
            url = self.build_url(base, path_or_url)
            data_bytes: Optional[bytes] = None
            if body is not None:
                data_bytes = json.dumps(
                    body, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")
            req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
            try:
                with self.opener.open(req, timeout=self.timeout) as resp:
                    status = resp.getcode()
                    text = resp.read().decode("utf-8", "replace")
                return self._finish(status, text, raw_response)
            except urllib.error.HTTPError as exc:
                # 4xx/5xx 是业务响应（如 403 风控/401），不切域，直接返回给上层
                status = exc.code
                text = exc.read().decode("utf-8", "replace")
                return self._finish(status, text, raw_response)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                # 连接层失败（reset/timeout/拒绝）：记录并尝试下一个域
                last_net_err = exc
                if idx < len(bases) - 1:
                    continue
                reason = getattr(exc, "reason", exc)
                if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
                    raise UpstreamError("上游超时", status=504, code="timeout") from exc
                raise UpstreamError(
                    "上游连接失败: " + str(reason), status=502, code="network"
                ) from exc
        raise UpstreamError("上游连接失败", status=502, code="network")

    def _finish(self, status, text, raw_response):
        if raw_response:
            return status, text
        if not text:
            return status, None
        try:
            return status, json.loads(text)
        except (ValueError, TypeError):
            return status, {"raw": text}

    # 常用别名：等价于 call('GET'/'POST', ...)，但只做单次请求（无账号池）
    def get(
        self, path_or_url: str, **kwargs: Any
    ) -> tuple[int, Any]:
        return self.request("GET", path_or_url, **kwargs)

    def post(
        self, path_or_url: str, body: Any = None, **kwargs: Any
    ) -> tuple[int, Any]:
        return self.request("POST", path_or_url, body=body, **kwargs)


# client.js 中本模块刻意未移植的上层逻辑（均为业务编排，非签名/HTTP 层）:
#   - 账号池 pool.pick/add/cookieString/absorbCookies/touch/save/recheckExhausted/
#     refreshQuota/noteError/markQuotaExhausted（依赖 ../accounts/pool）
#   - ensureAccount / createAnonymousAccount：自动建匿名号与调度
#   - call() 的 401 换号、403/429 额度熔断、5xx 同账号重试（maxAttempts=2）
#   - isQuotaError 判定 / refreshAllQuotas 定时额度刷新（15 分钟）
#   - dualFetch 三级代理容错（HK_PROXY -> MH_PROXY -> 直连）与 UPSTREAM_ALT 备用域
#   - callCached 透明 GET 缓存（TTL 分级、stale-while-revalidate、UA_MAX=400 LRU）
#   如需这些能力，请在上层自行组合本模块的 UpstreamClient。


# ---------------------------------------------------------------------------
# 自测
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    # 先做不依赖网络的签名/规范化本地校验
    assert canonical_path("/v1/feed/home?scope=public&mode=preview") == (
        "/v1/feed/home?scope=public&mode=preview"
    )
    assert canonical_path("/v1/feed/home?scope=public&mode=preview#frag") == (
        "/v1/feed/home?scope=public&mode=preview"
    )
    assert canonical_path("/v1/../v2//a/./b?x=1") == "/v2//a/b?x=1"
    assert canonical_path("/v1/catalog/abc/中文?tag=火&q=a b") == (
        "/v1/catalog/abc/%E4%B8%AD%E6%96%87?tag=%E7%81%AB&q=a%20b"
    )
    # JS 保留已有 %HH 的大小写，新编码的字符用大写 hex
    assert canonical_path("/v1/x?u=%e7%81%ab&v=火&p=a+b&r=a%20b") == (
        "/v1/x?u=%e7%81%ab&v=%E7%81%AB&p=a+b&r=a%20b"
    )
    assert canonical_path("//other.host/p?q=1") == "/p?q=1"
    assert canonical_path("https://KANJU.AI:443/v1/x?a=1") == "/v1/x?a=1"
    # %2e 点段按 WHATWG 规则归一化
    assert canonical_path("/v1/catalog/%2e%2e/x?q=1") == "/v1/x?q=1"
    assert canonical_path("/v1/catalog/a%2Fb/../c?q=1") == "/v1/catalog/c?q=1"
    assert canonical_path("") == "/"

    h = build_headers("GET", "/v1/feed/home?scope=public&mode=preview")
    assert len(h["x-ai-movie-nonce"]) == 32
    assert h["x-ai-movie-signature"] == sign(
        "GET",
        "/v1/feed/home?scope=public&mode=preview",
        h["x-ai-movie-timestamp"],
        h["x-ai-movie-nonce"],
    )
    print("本地校验通过")
    print("签名样例 (ts=1700000000000, nonce=0123456789abcdef0123456789abcdef):")
    print(
        "  sign('GET', '/v1/feed/home?scope=public&mode=preview', ts, nonce) =",
        sign(
            "GET",
            "/v1/feed/home?scope=public&mode=preview",
            "1700000000000",
            "0123456789abcdef0123456789abcdef",
        ),
    )

    # 实网自测：GET /v1/feed/home?scope=public&mode=preview 是否 200 且 JSON 有效
    path = "/v1/feed/home?scope=public&mode=preview"
    client = UpstreamClient()
    print("请求 URL:", client.build_url(client.base, path))
    try:
        status, data = client.get(path)
        print("HTTP 状态:", status)
        if status == 200 and isinstance(data, dict):
            print("自测结果: 200 且返回有效 JSON, 顶层键:", sorted(data.keys())[:10])
        else:
            print("自测结果: 响应体:", repr(data)[:500])
    except UpstreamError as exc:
        # 沙箱内无外网时按设计打印签名样例（上面已打印），这里说明原因
        print("网络不可用，跳过实网自测:", exc)
