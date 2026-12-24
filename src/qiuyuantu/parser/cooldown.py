"""平台的受限冷却：服务器出口连续被拦后，先停一段时间不再请求这个平台。

- Threads 收到 HTTP 429 就暂停对应线路，服务器指定了 Retry-After 时按它给出的时间等待。
- 其它平台只认「平台拦的是出口」的明确信号（见 errors.platform_blocked）。作品已删除、作者限制、需要登录、超时，
  以及原因不确定的失败都不计数，单条作品解析不了不会停掉整个平台。
- 同一个作品反复失败只算一次，换分享参数、短链或入口也一样（见 identify）；
  几个不同的作品在 WINDOW 内都被拦才冷却，中间有一次成功就重新数。
- 冷却到期后同一时间只放一次试探：成功就恢复，仍被拦就停得更久（每次乘 BACKOFF，
  最长 MAX_COOLDOWN），恢复后再从 COOLDOWN 算起；试探没有定论（作品删了、超时、
  用户取消）时把名额让给下一个请求，不恢复成全量，也不延长冷却。
"""

from __future__ import annotations

import contextlib
import logging
import math
import time
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import httpx

from .errors import ParseError, platform_blocked

log = logging.getLogger("uvicorn.error")

THRESHOLD = 3
WINDOW = 600
COOLDOWN = 300
BACKOFF = 1.5
MAX_COOLDOWN = 1800
TRIAL_WAIT = 15  # 别的请求正在试探时，建议等多久再来


class CoolingDown(ParseError):
    """解析暂时受限，retry_after 是建议等待的秒数。"""

    def __init__(self, retry_after: float, *, rate_limited: bool = False) -> None:
        super().__init__("blocked")
        self.retry_after = max(1, math.ceil(retry_after))
        if rate_limited:
            self.args = (f"请求太频繁了，{self.retry_after} 秒后再试",)
            return
        minutes = math.ceil(self.retry_after / 60)
        self.args = (f"这个平台连续拦下了服务器的访问，为避免限制加重已暂停请求，约 {minutes} 分钟后恢复尝试",)


@dataclass(frozen=True)
class _Permit:
    epoch: int
    trial: bool


class Gate:
    """一个平台的状态：正常 → 冷却 → 到期后单次试探 → 正常或再次冷却。"""

    def __init__(self, name: str, *, rate_limit_only: bool = False) -> None:
        self.name = name
        self.rate_limit_only = rate_limit_only
        self.reset()

    def reset(self) -> None:
        self._blocked: dict[str, float] = {}  # 作品 -> 最近一次被拦的时间
        self._until: float | None = None  # None = 正常
        self._pause = COOLDOWN  # 下一次冷却停多久
        self._trial = False
        # 状态每变一次加一。变化之前就发出去的请求，结果不再影响新状态
        self._epoch = getattr(self, "_epoch", 0) + 1

    def admit(self) -> _Permit:
        if self._until is None:
            return _Permit(self._epoch, trial=False)
        remaining = self._until - time.monotonic()
        if remaining > 0:
            raise CoolingDown(remaining, rate_limited=self.rate_limit_only)
        if self._trial:
            raise CoolingDown(TRIAL_WAIT, rate_limited=self.rate_limit_only)
        self._trial = True
        return _Permit(self._epoch, trial=True)

    def succeeded(self, permit: _Permit) -> None:
        if permit.epoch != self._epoch:
            return
        if permit.trial:
            log.info("受限冷却：%s 试探成功，恢复请求", self.name)
            self.reset()
        else:
            self._blocked.clear()

    def failed(self, permit: _Permit, work: str, error: BaseException) -> float | None:
        if permit.epoch != self._epoch:
            return None
        if self.rate_limit_only:
            self._trial = False
            if isinstance(error, httpx.HTTPStatusError) and error.response.status_code == 429:
                return self._cool(_retry_after(error.response))
            return None
        blocked = platform_blocked(error)
        if permit.trial:
            self._trial = False
            if blocked:
                self._cool()
        elif blocked:
            now = time.monotonic()
            self._blocked = {key: at for key, at in self._blocked.items() if now - at < WINDOW}
            self._blocked[work] = now
            if len(self._blocked) >= THRESHOLD:
                self._cool()
        return None

    def _cool(self, delay: float | None = None) -> float:
        pause = self._pause if delay is None else delay
        self.reset()
        self._until = time.monotonic() + pause
        self._pause = min(max(pause, COOLDOWN) * BACKOFF, MAX_COOLDOWN)
        log.warning("受限冷却：%s 暂停请求 %d 秒", self.name, pause)
        return pause


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after", "").strip()
    if not value:
        return None
    if value.isdecimal():
        return float(value)
    try:
        return max(0, parsedate_to_datetime(value).timestamp() - time.time())
    except (ValueError, OverflowError):
        return None


_gates = {name: Gate(name) for name in ("redbook", "bilibili", "douyin", "kuaishou")}
# 默认线路受限时备用线路仍可用。整次解析也被限流才暂停所有 Threads 请求。
_gates["threads-direct"] = Gate("threads-direct", rate_limit_only=True)
_gates["threads"] = Gate("threads", rate_limit_only=True)
# 西瓜的作品走抖音的同一个接口，限制也是同一份
_SHARED = {"xigua": "douyin"}


@dataclass
class _Attempt:
    work: str


_attempt: ContextVar[_Attempt | None] = ContextVar("cooldown_attempt", default=None)


def identify(work: str) -> None:
    """解析器认出作品 ID 后登记，计数按作品去重。哪些参数决定作品只有解析器知道（modal_id、bvid……），
    短链也要跟过跳转才知道指向哪个作品。"""
    if work and (attempt := _attempt.get()):
        attempt.work = work


def _without_query(link: str) -> str:
    """还没认出作品就被拦（多半是短链）时用的键：不带分享参数。"""
    parsed = urlparse(link)
    return f"{parsed.netloc}{parsed.path}".rstrip("/")


@contextlib.contextmanager
def guard(source: str, link: str) -> Iterator[None]:
    """包住对平台的一次完整解析；冷却中直接抛 CoolingDown，不发请求。没有接入的平台原样放行。"""
    gate = _gates.get(_SHARED.get(source, source))
    if gate is None:
        yield
        return
    permit = gate.admit()
    attempt = _Attempt(_without_query(link))
    token = _attempt.set(attempt)
    try:
        yield
    except BaseException as exc:  # 取消也要归还试探名额
        delay = gate.failed(permit, attempt.work, exc)
        # 内层保留原始 HTTP 状态供解析器选择线路，整次解析失败时才向用户报等待时间。
        if delay is not None and source == "threads":
            raise CoolingDown(delay, rate_limited=True) from exc
        raise
    finally:
        _attempt.reset(token)
    gate.succeeded(permit)


def reset() -> None:
    for gate in _gates.values():
        gate.reset()
