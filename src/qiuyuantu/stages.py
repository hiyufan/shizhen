"""解析失败发生在哪一步：短链、中继、接口还是浏览器。只供日志使用，不返回给页面。

「超时」两个字分不清是短链没跳出来、中继连不上、平台接口不回，还是浏览器打不开页面。这里分两路记：

- 中继和浏览器在出错的地方给异常贴上标签（mark / stage），归类成 ParseError、被 wait_for 换成
  TimeoutError 之后，沿着异常链还能找回来。并行的分支各带各的标签，不会互相覆盖。
- 其余的看最后在等什么：等浏览器时由解析器说明，否则看最后发出的请求，发往短链域名就是短链，
  其它是接口。请求由出站客户端的 SSRF 检查统一
  报上来（见 convert.net），跟随跳转的每一跳都算，解析器不用逐个改。

写进日志的只有固定的阶段名、异常类名和状态码。异常原文、链接、请求头都可能带签名、令牌或用户信息，不写。
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, TypeVar

from .utils import BILI_SHORT_HOSTS

SHORTLINK, RELAY, API, BROWSER, MEDIA = "shortlink", "relay", "api", "browser", "media"

# 通用短链服务，parser/shortlinks.py 也用这份
GENERIC_SHORT_HOSTS = {
    "t.cn",
    "sinaurl.cn",
    "bit.ly",
    "tinyurl.com",
    "is.gd",
    "ow.ly",
    "buff.ly",
    "cutt.ly",
    "rebrand.ly",
}
# 再加上各平台自己的
_SHORT_HOSTS = {
    *GENERIC_SHORT_HOSTS,
    *BILI_SHORT_HOSTS,
    "v.douyin.com",
    "xhslink.com",
    "xhslink.cn",
    "v.kuaishou.com",
    "pixiv.me",
    "pin.it",
    "t.co",
    "163cn.tv",
    "s.team",
    "m.tb.cn",
    "e.tb.cn",
}
_THREADS_HOSTS = {"threads.com", "threads.net"}

E = TypeVar("E", bound=BaseException)


@dataclass
class _Trace:
    last: str = ""  # 最后在等哪一步；空串表示还没发过请求
    relayed: bool = False  # 最后一个请求是不是经中继发的


@dataclass(frozen=True)
class _Tag:
    stage: str
    relayed: bool = False
    detail: str = ""


_trace: ContextVar[_Trace | None] = ContextVar("parse_stage", default=None)


def _is_short(host: str, path: str) -> bool:
    host = host.lower().removeprefix("www.")
    # Threads 的分享短链和正文同一个域名，只能看路径
    return host in _SHORT_HOSTS or (host in _THREADS_HOSTS and path.startswith("/share/"))


def note_request(url: Any, *, relayed: bool = False) -> None:
    """出站客户端每发一个请求（含跳转的每一跳）报一次；url 是 httpx.URL。"""
    if (trace := _trace.get()) is not None:
        trace.last = SHORTLINK if _is_short(url.host or "", url.path) else API
        trace.relayed = relayed


def note_api() -> None:
    """不经 httpx 的接口请求（yt-dlp）。"""
    if (trace := _trace.get()) is not None:
        trace.last, trace.relayed = API, False


def note_browser() -> None:
    """主流程开始等浏览器时调用；和接口并行预热时不要调用，那时失败的还是接口。

    只靠异常上的标签不够：Python 3.11 及更早的 wait_for 把协程放进单独的任务，嵌套两层后，
    外层取消时内层的 CancelledError 连同标签一起丢了。
    """
    if (trace := _trace.get()) is not None:
        trace.last, trace.relayed = BROWSER, False


def _chain(exc: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        following = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
        if isinstance(current, asyncio.CancelledError) and not isinstance(following, asyncio.CancelledError):
            return  # 取消可能落在处理上一个错误的途中，那个错误和这次取消无关
        current = following


def _tag(exc: BaseException) -> _Tag | None:
    return next((tag for e in _chain(exc) if (tag := getattr(e, "_parse_stage", None))), None)


def mark(exc: E, stage: str, *, relayed: bool = False, detail: str = "") -> E:
    """给异常贴上阶段；链上已经有标签的保留最早那个，它离出错的地方最近。"""
    if _tag(exc) is None:
        exc._parse_stage = _Tag(stage, relayed, detail)  # type: ignore[attr-defined]
    return exc


@contextlib.contextmanager
def stage(name: str) -> Iterator[None]:
    """整段都属于同一步时用。取消也要贴：总时限到了，异常就是从这里被取消的。"""
    try:
        yield
    except BaseException as exc:
        mark(exc, name)
        raise


@contextlib.contextmanager
def tracing() -> Iterator[None]:
    """包住一次解析：出去的异常没有标签时，按最后一个请求贴。"""
    trace = _Trace()
    token = _trace.set(trace)
    try:
        yield
    except BaseException as exc:
        if trace.last:
            mark(exc, trace.last, relayed=trace.relayed)
        raise
    finally:
        _trace.reset(token)


def describe(exc: BaseException) -> str:
    """日志里的一段：stage=shortlink via=relay error=ReadTimeout。stage=none 表示没发请求就失败了。"""
    tag = _tag(exc) or _Tag("none")
    parts = [f"stage={tag.stage}"]
    if tag.relayed:
        parts.append("via=relay")
    if tag.detail:
        parts.append(f"detail={tag.detail}")
    chain = list(_chain(exc))
    # 最里面那个才是真正出的错，外面的是归类时换上的；总时限到了链底是取消，报外面的超时
    root = next((e for e in reversed(chain) if not isinstance(e, asyncio.CancelledError)), exc)
    parts.append(f"error={type(root).__name__}")
    status = next((code for e in chain if (code := _status(e))), 0)
    if status:
        parts.append(f"http={status}")
    return " ".join(parts)


def _status(exc: BaseException) -> int:
    code = getattr(getattr(exc, "response", None), "status_code", 0)
    return code if isinstance(code, int) else 0
