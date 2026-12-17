"""匿名账号池 + 额度/熔断管理（等价移植自 kanju-proxy 的 accounts/pool.js）。

纯标准库，Python 3.10+，适配 Alpine Python 容器。

状态机（每个账号，存在 acc["state"]）：
    ready     正常，可被调度
    low       剩余额度 < low_water（默认 15%），降权但仍可用
    exhausted 额度为 0 或上游明确报额度错误，熔断到次日 05:00（跨天自动复活）
    dead      连续失败 >= max_fail，或 cookie 失效（401），需重建

持久化格式（注意是对象，不是裸数组）：
    {"accounts": [ {...}, ... ], "nextId": 1, "savedAt": "..."}

写入采用临时文件 + os.replace 原子替换；cookie 必须持久化，匿名账号不可找回。

主要接口见 AccountPool 类；模块级函数代理到 get_pool() 返回的默认单例。
"""

from __future__ import annotations

import copy
import datetime as _dt
import json
import os
import re
import tempfile
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence


def now_ms() -> int:
    """当前 Unix 毫秒时间戳。"""
    return int(time.time() * 1000)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _daily_reset_ms(ts_ms: Optional[int] = None) -> int:
    """次日 05:00:00（本地时间）的毫秒时间戳，对齐 JS setHours(24,5,0,0)。"""
    ts = (ts_ms if ts_ms is not None else now_ms()) / 1000.0
    now = _dt.datetime.fromtimestamp(ts).astimezone()
    reset = now.replace(hour=5, minute=0, second=0, microsecond=0)
    if reset.timestamp() <= ts:
        reset += _dt.timedelta(days=1)
    return int(reset.timestamp() * 1000)


def parse_daily_from_text(text: Any) -> int:
    """从『每日 90 万词元』这类文案中解析出 900000；解析不到返回 0。"""
    m = re.search(r"([\d.]+)\s*万", str(text or ""))
    return int(round(float(m.group(1)) * 10000)) if m else 0


class UpstreamQuotaError(Exception):
    """上游明确表示额度耗尽（401/403/429 等由调用方映射）。"""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


class AccountPool:
    """账号池。线程安全（所有对池的读写都在 self._lock 内）。

    构造参数：
        store_path: accounts.json 路径；默认取环境变量 ACCOUNT_STORE，
                    否则为本项目上级 data/accounts.json。
        low_water: 低额度阈值（0~1），默认环境变量 QUOTA_LOW_WATER 或 0.15。
        max_fail: 判死失败次数阈值，默认环境变量 MAX_FAIL 或 4。

    主要方法（详见各方法 docstring）：
        load() / save() / accounts() / add(acc) / remove(id)
        pick() / usable(acc) / score(acc) / set_active(id) / get_active()
        cookie_string(acc) / absorb_cookies(acc, headers)
        refresh_quota(acc, call_fn) / touch(id, ok, err) / note_error(id, msg)
        mark_quota_exhausted(id) / revive_dead(id)
        recheck_exhausted(call_fn, force=False) / purge_dead(force=False)
        ready_count() / prewarm_once(create_fn, force=False)
        start_recheck(call_fn) / start_prewarm(create_fn) / stop_background()
        create_anonymous_account(...)  <- 新建匿名账号占位接口
    """

    def __init__(
        self,
        store_path: Optional[str] = None,
        low_water: Optional[float] = None,
        max_fail: Optional[int] = None,
    ) -> None:
        # 存储在模块同级 data/ 下，不污染上级目录
        self.store_path = store_path or os.environ.get("ACCOUNT_STORE") or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "data", "accounts.json"
        )
        self.low_water = float(low_water) if low_water is not None else _env_float("QUOTA_LOW_WATER", 0.15)
        self.max_fail = int(max_fail) if max_fail is not None else _env_int("MAX_FAIL", 4)
        self._accounts: Dict[str, Dict[str, Any]] = {}
        self._next_id: int = 1
        self._active_id: Optional[str] = None
        self._lock = threading.RLock()
        self._background_stop = threading.Event()
        self._timers: List[threading.Thread] = []
        # 新建匿名账号的注入点：fn() -> dict（至少含 id/cookies），见 create_anonymous_account
        self.anonymous_factory: Optional[Callable[[], Dict[str, Any]]] = None
        self.load()

    # ---------------- 持久化 ----------------

    def load(self) -> "AccountPool":
        """从 accounts.json 载入。兼容 {'accounts':[],'nextId':n} 与裸数组两种历史格式。
        文件不存在/损坏时静默按空池处理（首次运行正常）。返回 self。"""
        try:
            with open(self.store_path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            arr = raw if isinstance(raw, list) else (raw.get("accounts") or [])
            with self._lock:
                self._accounts = {}
                for acc in arr:
                    if not isinstance(acc, dict) or acc.get("id") is None:
                        continue
                    acc.setdefault("cookies", {})
                    acc.setdefault("fails", 0)
                    acc.setdefault("state", "ready")
                    self._accounts[str(acc["id"])] = acc
                if isinstance(raw, list):
                    self._next_id = len(self._accounts) + 1
                else:
                    self._next_id = int(raw.get("nextId") or (len(self._accounts) + 1))
        except (OSError, ValueError, TypeError):
            pass
        return self

    def save(self) -> None:
        """原子写入 accounts.json（临时文件 + os.replace），自动创建父目录。"""
        with self._lock:
            data = {
                "accounts": list(self._accounts.values()),
                "nextId": self._next_id,
                "savedAt": _dt.datetime.now(_dt.timezone.utc).isoformat().replace("+00:00", "Z"),
            }
            parent = os.path.dirname(self.store_path) or "."
            os.makedirs(parent, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".accounts-", suffix=".tmp", dir=parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, ensure_ascii=False, indent=2)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self.store_path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)

    # ---------------- 基础查询 ----------------

    def accounts(self) -> List[Dict[str, Any]]:
        """返回账号字典的浅拷贝列表（与原 JS 的 pool.values() 对应）。"""
        with self._lock:
            return list(self._accounts.values())

    def get(self, account_id: Any) -> Optional[Dict[str, Any]]:
        """按 id 取账号；不存在返回 None。"""
        with self._lock:
            return self._accounts.get(str(account_id))

    def size(self) -> int:
        with self._lock:
            return len(self._accounts)

    def usable(self, acc: Optional[Mapping[str, Any]]) -> bool:
        """账号是否可被调度；exhausted 跨过次日 05:00 自动复位为 ready。
        没有非空 cookie 的账号（旧建号失败的残留）直接判不可用。"""
        if not acc:
            return False
        # 必须有非空 cookie，否则换票必 401
        ck = acc.get("cookies") or {}
        if not any(str(v or "").strip() for v in ck.values()):
            return False
        state = acc.get("state")
        if state == "dead":
            return False
        if state == "exhausted":
            with self._lock:
                if now_ms() > _daily_reset_ms():
                    acc["state"] = "ready"
                    acc["fails"] = 0
                    return True
            return False
        return True

    def score(self, acc: Mapping[str, Any]) -> float:
        """调度打分：剩余额度占比 * 100 - 失败数 * 20 - low 状态扣 15。越高越优先。"""
        q = acc.get("quota") or {}
        total = q.get("total")
        remain = max(0.0, (float(total) - float(q.get("used") or 0)) / float(total)) if total else 0.5
        return remain * 100 - int(acc.get("fails") or 0) * 20 - (15 if acc.get("state") == "low" else 0)

    def set_active(self, account_id: Optional[Any]) -> None:
        """设置会话粘滞账号（只要仍可用就一直优先它）；None 清除。"""
        with self._lock:
            self._active_id = str(account_id) if account_id is not None else None

    def get_active(self) -> Optional[str]:
        with self._lock:
            return self._active_id

    def pick(self) -> Optional[Dict[str, Any]]:
        """按分数选最优可用账号；设置了 active 且该账号仍可用时优先粘滞；无可用号返回 None。"""
        with self._lock:
            usable = [a for a in self._accounts.values() if self.usable(a)]
            if not usable:
                return None
            if self._active_id:
                for acc in usable:
                    if acc["id"] == self._active_id:
                        return acc
            return sorted(usable, key=self.score, reverse=True)[0]

    def list(self) -> List[Dict[str, Any]]:
        """返回面向前端/主服务的账号摘要列表（含 remainRatio、usable 等字段）。"""
        out = []
        with self._lock:
            for a in self._accounts.values():
                q = a.get("quota") or {}
                total = q.get("total")
                ratio = max(0.0, (float(total) - float(q.get("used") or 0)) / float(total)) if total else None
                out.append({
                    "id": a.get("id"),
                    "role": q.get("role"),
                    "level": q.get("level"),
                    "used": q.get("used"),
                    "total": total,
                    "remainRatio": ratio,
                    "state": a.get("state"),
                    "usable": self.usable(a),
                    "fails": a.get("fails", 0),
                    "createdAt": a.get("createdAt"),
                    "lastCheck": a.get("lastCheck"),
                    "lastError": a.get("lastError"),
                })
        return out

    # ---------------- 增删与 cookie ----------------

    def add(self, acc: Mapping[str, Any]) -> Dict[str, Any]:
        """新增账号并立即持久化。缺 id 时自动生成 acc_<base36时间>_<nextId>。
        返回池内的账号字典（调用方可继续 absorb_cookies）。"""
        with self._lock:
            item = dict(acc)
            if not item.get("id"):
                item["id"] = "acc_%s_%d" % (format(int(time.time() * 1000), "x"), self._next_id)
                self._next_id += 1
            else:
                try:  # 上游数字 id 与 nextId 同步，避免后续 id 冲突
                    self._next_id = max(self._next_id, int(str(item["id"])) + 1)
                except (TypeError, ValueError):
                    pass
            item["cookies"] = dict(item.get("cookies") or {})
            item["fails"] = 0
            item["state"] = item.get("state") or "ready"
            item["createdAt"] = item.get("createdAt") or now_ms()
            self._accounts[str(item["id"])] = item
            self.save()
            return item

    def remove(self, account_id: Any) -> bool:
        """删除账号（cookie 泄露/主动下线时使用）。返回是否删掉了。"""
        with self._lock:
            if str(account_id) in self._accounts:
                del self._accounts[str(account_id)]
                if self._active_id == str(account_id):
                    self._active_id = None
                self.save()
                return True
            return False

    @staticmethod
    def cookie_string(acc: Mapping[str, Any]) -> str:
        """把 acc['cookies'] 拼成 'k=v; k2=v2' 请求头。"""
        return "; ".join("%s=%s" % (k, v) for k, v in (acc.get("cookies") or {}).items())

    @staticmethod
    def absorb_cookies(acc: Dict[str, Any], headers: Any) -> Dict[str, str]:
        """从 HTTP 响应头吸收 Set-Cookie 到 acc['cookies']。

        headers 可以是：
          - email.message.Message / http.client.HTTPMessage（urllib 响应头，推荐）
          - Mapping（键 'set-cookie' / 'Set-Cookie'，值为字符串或字符串列表）
          - 单个 Set-Cookie 字符串
        返回更新后的 cookies 字典（不自动 save，由调用方决定）。
        """
        cookies = acc.setdefault("cookies", {})
        values: List[str] = []
        if hasattr(headers, "get_all"):
            values = list(headers.get_all("Set-Cookie") or [])
        elif isinstance(headers, Mapping):
            for key, value in headers.items():
                if str(key).lower() == "set-cookie":
                    values.extend(value if isinstance(value, (list, tuple)) else [value])
        elif headers:
            values = [str(headers)]
        for raw in values:
            # 一个 Set-Cookie 头里可能塞多个 cookie，按 ', (?=name=)' 拆
            for part in re.split(r",\s*(?=[^;=,\s]+=[^;,]*)", str(raw)):
                kv = part.split(";", 1)[0]
                if "=" not in kv:
                    continue
                k, v = kv.split("=", 1)
                k, v = k.strip(), v.strip()
                if k and v:
                    cookies[k] = v
        return cookies

    # ---------------- 状态机 ----------------

    def create_anonymous_account(
        self,
        account_id: Optional[Any] = None,
        cookies: Optional[Mapping[str, str]] = None,
        quota: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        """【占位接口】新建匿名账号并入池。

        本项目刻意不内置上游 HTTP 建号逻辑（签名/POST /v1/users/anonymous 属 upstream 模块职责）。
        两种用法：
          1. 注入 self.anonymous_factory = fn，fn() 返回含 id/cookies/quota 的 dict；
             本方法调用它、入池并返回账号字典；未注入时抛 NotImplementedError。
          2. 主服务建好号后直接传 account_id/cookies/quota 调用本方法入池。
        """
        if self.anonymous_factory is None and account_id is None:
            raise NotImplementedError(
                "请先设置 pool.anonymous_factory（fn() -> dict），或直接传入 account_id/cookies/quota"
            )
        data: Dict[str, Any] = dict(self.anonymous_factory()) if self.anonymous_factory else {}
        if account_id is not None:
            data["id"] = account_id
        if cookies is not None:
            data["cookies"] = dict(cookies)
        if quota is not None:
            data["quota"] = dict(quota)
        data.setdefault("quota", {"role": "guest", "used": 0, "total": 900000})
        return self.add(data)

    def refresh_quota(self, acc: Dict[str, Any], call_fn: Callable[..., Any]) -> Dict[str, Any]:
        """刷新单个账号额度并更新状态机。返回同一个 acc。

        call_fn(method, path, opts) 为同步上游调用函数：
            opts = {'cookies': cookie_string(acc), 'account': acc}
            返回 {'data': {...}, 'status': int} 或至少含 'data' 的 Mapping；
            抛异常表示失败（异常对象可带 .status，401 直接判 dead）。
        上游额度字段：daily_token_limit / token_quota / level_benefits[token_quota].description
                      / tokens_used_today / used_tokens / used。
        """
        try:
            opts = {"cookies": self.cookie_string(acc), "account": acc}
            result = call_fn("GET", "/v1/users/me/quota", opts)
            if hasattr(result, "__await__"):  # 兼容传入 async 函数：事件循环需已运行
                import asyncio
                result = asyncio.get_event_loop().run_until_complete(result)
            data = (result.get("data") or {}) if isinstance(result, Mapping) else {}
            ben = next(
                (b for b in (data.get("level_benefits") or []) if isinstance(b, Mapping)
                 and b.get("key") == "token_quota"),
                None,
            )
            total = float(
                data.get("daily_token_limit")
                or data.get("token_quota")
                or parse_daily_from_text(ben.get("description") if ben else None)
                or 900000
            )
            used = float(data.get("tokens_used_today", data.get("used_tokens", data.get("used", 0))) or 0)
            with self._lock:
                acc["quota"] = {"role": data.get("role") or "guest", "level": data.get("level"),
                                "used": used, "total": total}
                acc["fails"] = 0
                acc["lastError"] = None
                acc["state"] = (
                    "exhausted" if used >= total
                    else "low" if (total - used) / total < self.low_water
                    else "ready"
                )
                acc["lastCheck"] = now_ms()
        except Exception as exc:  # noqa: BLE001 - 与 JS catch 对齐，任何异常都记为账号失败
            with self._lock:
                acc["fails"] = int(acc.get("fails") or 0) + 1
                acc["lastError"] = str(exc)
                if getattr(exc, "status", None) == 401 or acc["fails"] >= self.max_fail:
                    acc["state"] = "dead"
                acc["lastCheck"] = now_ms()
        return acc

    def touch(self, account_id: Any, ok: bool, err: Optional[str] = None) -> None:
        """一次真实请求的结果回写：成功清零失败数；失败累计，达到 max_fail 判 dead。"""
        with self._lock:
            acc = self._accounts.get(str(account_id))
            if not acc:
                return
            if ok:
                acc["fails"] = 0
                if acc.get("state") != "low":
                    acc["state"] = "ready"
            else:
                acc["fails"] = int(acc.get("fails") or 0) + 1
                if err:
                    acc["lastError"] = err
                if acc["fails"] >= self.max_fail:
                    acc["state"] = "dead"
            acc["lastCheck"] = now_ms()
            self.save()

    def note_error(self, account_id: Any, msg: str) -> None:
        """只记错误不影响健康度：上游 5xx / 超时 / 网络异常是上游的问题，不是账号的问题。"""
        with self._lock:
            acc = self._accounts.get(str(account_id))
            if not acc:
                return
            acc["lastError"] = msg or acc.get("lastError")
            acc["lastCheck"] = now_ms()
            self.save()

    def mark_quota_exhausted(self, account_id: Any) -> None:
        """额度错误（403/429）触发熔断：state=exhausted，由 recheck 或跨天复活。"""
        with self._lock:
            acc = self._accounts.get(str(account_id))
            if acc:
                acc["state"] = "exhausted"
                acc["lastCheck"] = now_ms()
                self.save()

    def revive_dead(self, reason: str = "manual") -> int:
        """把所有 dead 号复活为 ready（误杀兜底；401 会在下次请求立刻再判死）。返回复活数量。"""
        n = 0
        with self._lock:
            for acc in self._accounts.values():
                if acc.get("state") == "dead":
                    acc["state"] = "ready"
                    acc["fails"] = 0
                    acc["lastError"] = "复活: %s" % reason
                    n += 1
            if n:
                self.save()
        return n

    def purge_dead(self, force: bool = False, dead_ttl_ms: Optional[int] = None,
                   dead_max_keep: Optional[int] = None) -> int:
        """清理 dead 号。默认只删超过 TTL 的；force 清到只剩 dead_max_keep 个。
        TTL 默认环境变量 DEAD_TTL_MS 或 1 小时；保留数默认 DEAD_MAX_KEEP 或 5。
        返回删除数量。"""
        ttl = dead_ttl_ms if dead_ttl_ms is not None else max(60000, _env_int("DEAD_TTL_MS", 3600000))
        keep = dead_max_keep if dead_max_keep is not None else max(0, _env_int("DEAD_MAX_KEEP", 5))
        now = now_ms()
        removed = 0
        with self._lock:
            deads = sorted(
                (a for a in self._accounts.values() if a.get("state") == "dead"),
                key=lambda a: (a.get("lastCheck") or a.get("createdAt") or 0),
                reverse=True,
            )
            for idx, acc in enumerate(deads):
                expired = now - (acc.get("lastCheck") or acc.get("createdAt") or 0) > ttl
                if (idx >= keep) if force else (expired and idx >= keep):
                    del self._accounts[str(acc["id"])]
                    removed += 1
            if removed:
                self.save()
        return removed

    def recheck_exhausted(self, call_fn: Callable[..., Any], force: bool = False,
                          recheck_ms: Optional[int] = None) -> List[str]:
        """定期复核 exhausted 号（不能只在无号可用时才复核，否则误熔断的号永远救不回来）。
        call_fn 同 refresh_quota；force=True 忽略冷却时间。返回本次复活账号 id 列表。"""
        interval = recheck_ms if recheck_ms is not None else max(1000, _env_int("QUOTA_RECHECK_MS", 180000))
        if not self._recheck_lock.acquire(blocking=False):
            return []
        try:
            now = now_ms()
            if not force and now - self._last_sweep < interval:
                return []
            self._last_sweep = now
            revived: List[str] = []
            for acc in self.accounts():
                if acc.get("state") != "exhausted":
                    continue
                if not force and acc.get("lastCheck") and now - acc["lastCheck"] < interval:
                    continue
                self.refresh_quota(acc, call_fn)
                if acc.get("state") not in ("exhausted", "dead"):
                    revived.append(str(acc["id"]))
            self.save()
            return revived
        finally:
            self._recheck_lock.release()

    _recheck_lock: Any = None  # 在下方 __init__ 之后由类体初始化器补充
    _last_sweep: int = 0

    def ready_count(self) -> int:
        """当前 state=='ready' 的账号数（不含 low/exhausted/dead）。"""
        with self._lock:
            return sum(1 for a in self._accounts.values() if a.get("state") == "ready")

    def prewarm_once(
        self,
        create_fn: Optional[Callable[[], Any]] = None,
        force: bool = False,
        target: Optional[int] = None,
        low: Optional[int] = None,
        gap_ms: Optional[int] = None,
    ) -> int:
        """跑一轮预热带：串行建号（绝不并发轰上游），补到 target；失败即停不连环重试。
        create_fn 默认用 anonymous_factory / create_anonymous_account。
        返回本轮新建成功数。"""
        if not self._prewarm_lock.acquire(blocking=False):
            return 0
        target = target if target is not None else max(1, _env_int("PREWARM_TARGET", 6))
        low = low if low is not None else max(1, _env_int("PREWARM_LOW", 3))
        gap = gap_ms if gap_ms is not None else max(300, _env_int("PREWARM_GAP_MS", 1500))
        fn = create_fn or (lambda: self.create_anonymous_account())
        made = 0
        try:
            if not force and self.ready_count() >= low:
                return 0
            while self.ready_count() < target:
                try:
                    fn()
                    made += 1
                    self.save()
                except Exception as exc:  # noqa: BLE001 - 失败只记录，下轮再试
                    self._log("[prewarm] 建号失败(%s)，下轮重试" % str(exc)[:60])
                    break
                if self.ready_count() < target:
                    time.sleep(gap / 1000.0)
            if made:
                self._log("[prewarm] 补充 %d 个号，当前 ready=%d/%d" % (made, self.ready_count(), target))
            return made
        finally:
            self._prewarm_lock.release()

    _prewarm_lock: Any = None

    @staticmethod
    def _log(msg: str) -> None:
        try:
            print(msg, flush=True)
        except OSError:
            pass

    # ---------------- 后台巡检（标准库 threading，守护线程不阻塞退出） ----------------

    def start_recheck(self, call_fn: Callable[..., Any], interval_ms: Optional[int] = None) -> None:
        """启动后台定时额度复核（每 QUOTA_RECHECK_MS 或指定间隔扫一遍熔断号）。重复调用无效。"""
        interval = interval_ms if interval_ms is not None else max(1000, _env_int("QUOTA_RECHECK_MS", 180000))
        self._start_loop("recheck", lambda: self.recheck_exhausted(call_fn), interval)

    def start_prewarm(self, create_fn: Optional[Callable[[], Any]] = None,
                      interval_ms: Optional[int] = None) -> None:
        """启动后台预热巡检：启动先清理死号并强制补号，之后每 PREWARM_MS 巡检一次。
        create_fn 通常是 upstream.create_anonymous_account 的 Python 等价实现。"""
        interval = interval_ms if interval_ms is not None else max(5000, _env_int("PREWARM_MS", 20000))
        self.purge_dead(force=True)
        self._start_loop("prewarm", lambda: (
            self.purge_dead(), self.prewarm_once(create_fn)
        ), interval, immediate=True)

    def _start_loop(self, name: str, fn: Callable[[], Any], interval_ms: int,
                    immediate: bool = False) -> None:
        if any(t.name == "accountpool-%s" % name for t in self._timers):
            return
        def loop() -> None:
            if immediate:
                try:
                    fn()
                except Exception:
                    pass
            while not self._background_stop.wait(interval_ms / 1000.0):
                try:
                    fn()
                except Exception:
                    pass
        t = threading.Thread(target=loop, name="accountpool-%s" % name, daemon=True)
        self._timers.append(t)
        t.start()

    def stop_background(self) -> None:
        """停止 start_recheck / start_prewarm 启动的后台线程（进程退出前可显式调用）。"""
        self._background_stop.set()
        self._timers = []

    # ---------------- 便捷导出 ----------------

    def export_state(self) -> Dict[str, Any]:
        """导出可 JSON 序列化的当前状态（调试/健康检查用）。"""
        return {"accounts": copy.deepcopy(list(self._accounts.values())),
                "nextId": self._next_id, "activeId": self._active_id}


AccountPool._recheck_lock = threading.Lock()
AccountPool._prewarm_lock = threading.Lock()

_default_pool: Optional[AccountPool] = None
_default_pool_lock = threading.Lock()


def get_pool() -> AccountPool:
    """返回进程级默认账号池（首次调用时按环境变量创建）。"""
    global _default_pool
    with _default_pool_lock:
        if _default_pool is None:
            _default_pool = AccountPool()
        return _default_pool


def reset_pool(pool: Optional[AccountPool] = None) -> AccountPool:
    """替换默认池（测试或自定义 store_path 时使用）。"""
    global _default_pool
    with _default_pool_lock:
        _default_pool = pool if pool is not None else AccountPool()
        return _default_pool


# 模块级代理函数：与主 server 直接 from accounts_pool import pick, touch 等用法兼容
def load() -> AccountPool: return get_pool().load()
def save() -> None: return get_pool().save()
def accounts() -> List[Dict[str, Any]]: return get_pool().accounts()
def add(acc: Mapping[str, Any]) -> Dict[str, Any]: return get_pool().add(acc)
def pick() -> Optional[Dict[str, Any]]: return get_pool().pick()
def list_accounts() -> List[Dict[str, Any]]: return get_pool().list()
def usable(acc: Optional[Mapping[str, Any]]) -> bool: return get_pool().usable(acc)
def score(acc: Mapping[str, Any]) -> float: return get_pool().score(acc)
def set_active(account_id: Optional[Any]) -> None: return get_pool().set_active(account_id)
def get_active() -> Optional[str]: return get_pool().get_active()
def cookie_string(acc: Mapping[str, Any]) -> str: return AccountPool.cookie_string(acc)
def absorb_cookies(acc: Dict[str, Any], headers: Any) -> Dict[str, str]:
    return AccountPool.absorb_cookies(acc, headers)
def refresh_quota(acc: Dict[str, Any], call_fn: Callable[..., Any]) -> Dict[str, Any]:
    return get_pool().refresh_quota(acc, call_fn)
def touch(account_id: Any, ok: bool, err: Optional[str] = None) -> None:
    return get_pool().touch(account_id, ok, err)
def note_error(account_id: Any, msg: str) -> None: return get_pool().note_error(account_id, msg)
def mark_quota_exhausted(account_id: Any) -> None: return get_pool().mark_quota_exhausted(account_id)
def revive_dead(reason: str = "manual") -> int: return get_pool().revive_dead(reason)
def purge_dead(force: bool = False) -> int: return get_pool().purge_dead(force)
def recheck_exhausted(call_fn: Callable[..., Any], force: bool = False) -> List[str]:
    return get_pool().recheck_exhausted(call_fn, force)
def ready_count() -> int: return get_pool().ready_count()
def prewarm_once(create_fn: Optional[Callable[[], Any]] = None, force: bool = False) -> int:
    return get_pool().prewarm_once(create_fn, force)
def start_recheck(call_fn: Callable[..., Any]) -> None: return get_pool().start_recheck(call_fn)
def start_prewarm(create_fn: Optional[Callable[[], Any]] = None) -> None:
    return get_pool().start_prewarm(create_fn)
def stop_background() -> None: return get_pool().stop_background()
def create_anonymous_account(account_id: Optional[Any] = None,
                             cookies: Optional[Mapping[str, str]] = None,
                             quota: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    return get_pool().create_anonymous_account(account_id, cookies, quota)


def _selftest() -> None:
    """自测：纯本地，覆盖持久化格式、cookie、打分、熔断、low/exhausted、dead 与新建占位。"""
    import shutil
    import unittest.mock as mock

    tmpdir = tempfile.mkdtemp(prefix="acctpool-test-")
    try:
        store = os.path.join(tmpdir, "accounts.json")
        p = AccountPool(store, low_water=0.15, max_fail=3)

        a1 = p.add({"id": "acc_a", "cookies": {"sid": "A"}, "quota": {"used": 100, "total": 1000, "role": "guest"}})
        a2 = p.add({"id": "acc_b", "quota": {"used": 950, "total": 1000, "role": "guest"}})
        assert p.size() == 2
        assert p.pick()["id"] == "acc_a", p.score(a1) > p.score(a2)
        p.absorb_cookies(a1, {"Set-Cookie": "k1=v1; Path=/, k2=v2; HttpOnly"})
        assert a1["cookies"] == {"sid": "A", "k1": "v1", "k2": "v2"}, a1["cookies"]
        assert "k1=v1" in p.cookie_string(a1)

        with open(store, encoding="utf-8") as fh:
            raw = json.load(fh)
        assert isinstance(raw, dict) and isinstance(raw["accounts"], list) and raw["nextId"] >= 1
        assert raw["accounts"][0]["id"] == "acc_a"

        p.set_active("acc_b")
        assert p.get_active() == "acc_b" and p.pick()["id"] == "acc_b"
        p.set_active(None)

        p.refresh_quota(a1, lambda m, path, opts: {"data": {"daily_token_limit": 1000,
                                                             "tokens_used_today": 900, "role": "guest"}})
        assert a1["state"] == "low", a1
        p.touch("acc_b", False, "cookie 失效(401)")
        p.touch("acc_b", False, "again")
        assert p.get("acc_b")["fails"] == 2
        p.touch("acc_b", False, "again")
        assert p.get("acc_b")["state"] == "dead"
        assert p.pick()["id"] == "acc_a"  # low 仍可用
        assert p.revive_dead("test") == 1

        p.mark_quota_exhausted("acc_b")
        assert p.get("acc_b")["state"] == "exhausted" and not p.usable(p.get("acc_b"))
        p.refresh_quota(p.get("acc_b"), lambda m, path, opts: {"data": {"daily_token_limit": 1000,
                                                                         "tokens_used_today": 10}})
        assert p.get("acc_b")["state"] == "ready", p.get("acc_b")  # 误熔断复核复活

        # 新建匿名账号占位：未注入 factory 时抛 NotImplementedError；注入后自动入池
        try:
            p.create_anonymous_account()
            raise AssertionError("应当抛 NotImplementedError")
        except NotImplementedError:
            pass
        p.anonymous_factory = lambda: {"id": "acc_new", "cookies": {"sid": "N"}}
        made = p.create_anonymous_account()
        assert made["id"] == "acc_new" and p.get("acc_new") is not None

        p2 = AccountPool(store)  # 重新加载验证持久化
        assert p2.size() >= 3 and p2.get("acc_new")["cookies"]["sid"] == "N"
        assert p2.list()[0]["remainRatio"] is not None
        assert parse_daily_from_text("每日 90 万词元") == 900000

        # prewarm 串行补号（用假建号函数，不联网）
        p2.anonymous_factory = lambda: {"id": "warm_%d" % p2._next_id, "cookies": {}}
        n = p2.prewarm_once(force=True, target=4, low=3, gap_ms=1)
        assert n >= 1 and p2.ready_count() >= 4
        assert '"accounts"' in open(store, encoding="utf-8").read()
        print("[selftest] accounts_pool: OK  (size=%d, prewarm=%d)" % (p2.size(), n))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    _selftest()
