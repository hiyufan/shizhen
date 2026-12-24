"""国内平台的受限冷却：服务器出口连续被拦后，先停一段时间不再请求这个平台。

- 只认「平台拦的是出口」的明确信号（见 errors.platform_blocked）。作品已删除、作者限制、需要登录、超时，
  以及原因不确定的失败都不计数，单条作品解析不了不会停掉整个平台。
- 同一条链接反复失败只算一次；几条不同的链接在 WINDOW 内都被拦才冷却，中间有一次成功就重新数。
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
from dataclasses import dataclass

from .errors import ParseError, platform_blocked

log = logging.getLogger("uvicorn.error")

THRESHOLD = 3
WINDOW = 600
COOLDOWN = 300
BACKOFF = 1.5
MAX_COOLDOWN = 1800
TRIAL_WAIT = 15  # 别的请求正在试探时，建议等多久再来


class CoolingDown(ParseError):
    """冷却期内没有请求平台就直接返回；retry_after 是建议等待的秒数。"""

    def __init__(self, retry_after: float) -> None:
        super().__init__("blocked")
        self.retry_after = max(1, math.ceil(retry_after))
        minutes = math.ceil(self.retry_after / 60)
        self.args = (f"这个平台连续拦下了服务器的访问，为避免限制加重已暂停请求，约 {minutes} 分钟后恢复尝试",)


@dataclass(frozen=True)
class _Permit:
    epoch: int
    trial: bool


class Gate:
    """一个平台的状态：正常 → 冷却 → 到期后单次试探 → 正常或再次冷却。"""

    def __init__(self, name: str) -> None:
        self.name = name
        self.reset()

    def reset(self) -> None:
        self._blocked: dict[str, float] = {}  # 链接 -> 最近一次被拦的时间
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
            raise CoolingDown(remaining)
        if self._trial:
            raise CoolingDown(TRIAL_WAIT)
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

    def failed(self, permit: _Permit, link: str, *, blocked: bool) -> None:
        if permit.epoch != self._epoch:
            return
        if permit.trial:
            self._trial = False
            if blocked:
                self._cool()
        elif blocked:
            now = time.monotonic()
            self._blocked = {key: at for key, at in self._blocked.items() if now - at < WINDOW}
            self._blocked[link] = now
            if len(self._blocked) >= THRESHOLD:
                self._cool()

    def _cool(self) -> None:
        pause = self._pause
        self.reset()
        self._until = time.monotonic() + pause
        self._pause = min(pause * BACKOFF, MAX_COOLDOWN)
        log.warning("受限冷却：%s 连续被拦，暂停请求 %d 秒", self.name, pause)


_gates = {name: Gate(name) for name in ("redbook", "bilibili", "douyin", "kuaishou")}
# 西瓜的作品走抖音的同一个接口，限制也是同一份
_SHARED = {"xigua": "douyin"}


@contextlib.contextmanager
def guard(source: str, link: str) -> Iterator[None]:
    """包住对平台的一次完整解析；冷却中直接抛 CoolingDown，不发请求。没有接入的平台原样放行。"""
    gate = _gates.get(_SHARED.get(source, source))
    if gate is None:
        yield
        return
    permit = gate.admit()
    try:
        yield
    except BaseException as exc:  # 取消也要归还试探名额
        gate.failed(permit, link, blocked=platform_blocked(exc))
        raise
    gate.succeeded(permit)


def reset() -> None:
    for gate in _gates.values():
        gate.reset()
