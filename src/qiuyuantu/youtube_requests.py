"""YouTube 解析的并发预算和阶段日志。自检与用户解析共用名额，下载任务单独调度。"""

import asyncio
import contextlib
import functools
import itertools
import logging
import os
import time
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar

from .parser.errors import ParseError, classify

log = logging.getLogger("uvicorn.error")
_LIMIT = max(1, int(os.getenv("PARSE_VIDEO_YOUTUBE_PARSE_CONCURRENCY", "2")))
_QUEUE_SECONDS = 8
_ids = itertools.count(1)
_current: ContextVar[str] = ContextVar("youtube_request", default="")
# 取消协程无法中断正在运行的同步提取。用专用线程池限制仍在收尾的请求和并行分支。
_pool = ThreadPoolExecutor(max_workers=_LIMIT, thread_name_prefix="youtube-parse")


def parse_pool() -> ThreadPoolExecutor | None:
    return _pool if _current.get() else None


@functools.cache
def _slots() -> asyncio.Semaphore:
    return asyncio.Semaphore(_LIMIT)


@contextlib.contextmanager
def stage(name: str) -> Iterator[None]:
    """同一次解析的并行分支共享编号。日志只记阶段、耗时和分类，避免上游异常泄露签名地址。"""
    if not (request := _current.get()):
        yield
        return
    started = time.monotonic()
    reason = "ok"
    try:
        yield
    except asyncio.CancelledError:
        reason = "cancelled"
        raise
    except Exception as err:
        reason = classify(err).reason
        raise
    finally:
        ms = (time.monotonic() - started) * 1000
        log.info("youtube request=%s stage=%s ms=%.0f result=%s", request, name, ms, reason)


@contextlib.asynccontextmanager
async def parsing(*, probe: bool) -> AsyncIterator[None]:
    token = _current.set(f"{'probe' if probe else 'parse'}-{next(_ids)}")
    slots = _slots()
    try:
        with stage("total"):
            with stage("queue"):
                try:
                    await asyncio.wait_for(slots.acquire(), _QUEUE_SECONDS)
                except asyncio.TimeoutError:
                    raise ParseError("timeout", "YouTube 解析正忙，稍后再试") from None
            try:
                yield
            finally:
                slots.release()
    finally:
        _current.reset(token)
