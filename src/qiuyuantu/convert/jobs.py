"""极简后台任务队列，带进度。

下载和转换各有自己的并发名额：下载主要在等网络，一个最长几分钟；转换主要占 CPU，多半几秒做完。共用名额时
几个慢下载就能让后面的小 GIF 一直排着。代价是一边空着时另一边也不借用，换来的是转换不会被下载堵住。
"""

from __future__ import annotations

import asyncio
import functools
import time
import traceback
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

# 起别名：本模块自己有个 stats() 函数，同名会把统计模块覆盖掉
from .. import stats as usage_stats
from . import config
from .net import scrub

JobFn = Callable[["Job"], Awaitable[None]]
ReleaseFn = Callable[[], None]

DOWNLOAD = "download"  # 主要等网络：服务端下载、准备原视频、平台实况打包
CONVERT = "convert"  # 主要占 CPU：转 GIF / 实况、渲染动画素材
_DOWNLOAD_TYPES = {"download", "prepare", "live"}


@dataclass
class Job:
    id: str
    type: str
    source_id: str | None = None
    status: str = "queued"
    progress: float = 0.0
    message: str = ""
    error: str | None = None
    result_path: str | None = None
    filename: str | None = None
    preview: str | None = None
    extra: dict = field(default_factory=dict)
    owner: str | None = None  # 客户端 IP，用于配额
    pool: str = CONVERT
    # 谁还在等这个任务：客户端 IP -> 次数。同一个 IP 后面可能有好几个人，按次数记
    waiters: Counter[str] = field(default_factory=Counter)
    on_release: ReleaseFn | None = None  # 还发起人的配额，只调一次
    cancelled: bool = False  # 等的人都走了
    abort: bool = False  # 超时 / 取消后置位；跑在线程里的 yt-dlp 靠它自己停下来
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    task: asyncio.Task | None = None

    def set(self, progress: float | None = None, message: str | None = None) -> None:
        if progress is not None:
            self.progress = max(0.0, min(1.0, progress))
        if message is not None:
            self.message = message

    def release(self) -> None:
        release, self.on_release = self.on_release, None
        if release:
            release()

    def view(self) -> dict:
        size = None
        if self.result_path and Path(self.result_path).exists():
            size = Path(self.result_path).stat().st_size
        return {
            "id": self.id,
            "type": self.type,
            "status": self.status,
            "progress": round(self.progress, 4),
            "message": self.message,
            "error": self.error,
            "filename": self.filename,
            "filesize": size,
            "source_id": self.source_id,
            "preview": self.preview,
            "extra": self.extra,
        }


_jobs: dict[str, Job] = {}


@functools.cache
def _semaphore(pool: str) -> asyncio.Semaphore:
    """同一类任务同时跑的上限；第一次用时才建，免得在 import 时绑到别的事件循环上。"""
    return asyncio.Semaphore(config.MAX_CONCURRENT_DOWNLOADS if pool == DOWNLOAD else config.MAX_CONCURRENT_JOBS)


def get(job_id: str) -> Job | None:
    return _jobs.get(job_id)


def _pending_by_pool() -> Counter[str]:
    return Counter(j.pool for j in _jobs.values() if j.status in ("queued", "running"))


def pending_count() -> int:
    return _pending_by_pool().total()


def _queue_full(pool: str) -> bool:
    pending = _pending_by_pool()
    limit = config.MAX_QUEUED_JOBS
    # 给转换留一批执行名额。小队列最多预留一半，只有一个名额时先到先用。
    reserved = min(config.MAX_CONCURRENT_JOBS, limit // 2)
    return pending.total() >= limit or (pool == DOWNLOAD and pending[DOWNLOAD] >= limit - reserved)


def find_pending(job_type: str, source_id: str) -> Job | None:
    """同一个来源正在准备中的任务；爆款链接几个人同时点，只下载一次。"""
    for j in _jobs.values():
        # 已经要求停下、还在收尾的不算，接上去只会等到「已取消」
        if j.type == job_type and j.source_id == source_id and j.status in ("queued", "running") and not j.abort:
            return j
    return None


def join(job: Job, client: str) -> None:
    """又一个人等同一个任务：别人取消时不能把它停掉。"""
    job.waiters[client] += 1


def known_paths() -> set[Path]:
    """任务的结果文件和工作目录；清孤儿时要绕开。"""
    known: set[Path] = set()
    for j in _jobs.values():
        extra = j.extra or {}
        for p in (j.result_path, extra.get("preview_path"), extra.get("mov_path")):
            if p:
                known.add(Path(p).resolve())
        known.add((config.OUTPUTS_DIR / f"{j.id}_work").resolve())
    return known


def stats() -> dict:
    running = Counter(j.pool for j in _jobs.values() if j.status == "running")
    return {
        "pending": pending_count(),
        "running": running.total(),
        "converting": running[CONVERT],
        "downloading": running[DOWNLOAD],
        "max_concurrent": config.MAX_CONCURRENT_JOBS,
        "max_downloads": config.MAX_CONCURRENT_DOWNLOADS,
        "max_queue": config.MAX_QUEUED_JOBS,
    }


class QueueFull(Exception):
    pass


def _timeout_message() -> str:
    limit = config.JOB_TIMEOUT_SECONDS
    human = f"{limit // 60} 分钟" if limit >= 60 else f"{limit} 秒"
    return f"超过 {human}还没做完，已放弃。试试缩短时长或降低尺寸"


async def _execute(job: Job, fn: JobFn) -> None:
    """跑任务本体，把结果记成 done / error。超时和取消都会置 abort，让线程里的 yt-dlp 自己停下来。"""
    job.status = "running"
    try:
        await asyncio.wait_for(fn(job), timeout=config.JOB_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        job.abort = True
        job.status, job.error = "error", _timeout_message()
    except asyncio.CancelledError:
        job.abort = True
        job.status, job.error = "error", "已取消"
        raise
    except Exception as e:  # noqa: BLE001 - 错误信息给页面显示
        traceback.print_exc()
        job.status, job.error = "error", scrub(str(e)) or e.__class__.__name__
    else:
        job.status, job.progress = "done", 1.0


def _discard_outputs(job: Job) -> None:
    """中途停下的任务留下的半成品。产物文件名都带任务编号；工作目录由任务自己清。"""
    for path in config.OUTPUTS_DIR.glob(f"*{job.id}*"):
        if path.is_file():
            path.unlink(missing_ok=True)


def _finish(job: Job) -> None:
    """任务协程结束后的收尾。排队时就被取消的任务从没执行过，状态也在这里落定。"""
    job.finished_at = time.time()
    # 先还配额：后面清文件、记统计哪怕出错，也不能让这个 IP 的名额一直占着
    job.release()
    if job.status in ("queued", "running"):
        job.status, job.error = "error", "已取消"
    if job.status == "error" and job.abort:
        _discard_outputs(job)
    if job.status == "error" and job.cancelled:
        return  # 用户自己不要了，不是任务失败，别拉低成功率
    usage_stats.record(
        "job",
        job.owner or "",
        source=job.type,
        ok=job.status == "done",
        reason=(job.error or "")[:32],
        ms=(job.finished_at - job.created_at) * 1000,
    )


def start(
    job_type: str,
    fn: JobFn,
    source_id: str | None = None,
    *,
    owner: str | None = None,
    on_release: ReleaseFn | None = None,
    pool: str | None = None,
) -> Job:
    """pool 不给就按任务类型定；同样叫 prepare 的动画渲染要写明 CONVERT。

    排队执行 fn(job)。超过队列上限直接拒绝；单个任务超时会被取消并杀掉 ffmpeg。"""
    pool = pool or (DOWNLOAD if job_type in _DOWNLOAD_TYPES else CONVERT)
    if _queue_full(pool):
        raise QueueFull("服务器正忙，排队的任务太多了，请稍后再试")
    job = Job(
        id=uuid.uuid4().hex[:12], type=job_type, source_id=source_id, owner=owner, pool=pool, on_release=on_release
    )
    if owner:
        join(job, owner)
    _jobs[job.id] = job

    async def runner() -> None:
        async with _semaphore(pool):
            await _execute(job, fn)

    job.task = asyncio.create_task(runner())
    # 收尾不能写在 runner 的 finally 里：任务还没开始跑就被取消时，协程一行都不会执行
    job.task.add_done_callback(lambda _task: _finish(job))
    return job


def leave(job: Job, client: str) -> bool:
    """client 不等了。还有别人在等就让任务继续，最后一个人走了才真的取消；返回任务是否因此取消。"""
    if not job.task or job.task.done() or job.abort:
        return False
    if job.waiters[client]:
        job.waiters[client] -= 1
    if client == job.owner and not job.waiters[client]:
        # 发起人走了、别人还等着：任务照跑，但不再占发起人的名额
        job.release()
    if job.waiters.total():
        return False
    job.abort = job.cancelled = True
    if job.status == "queued":
        job.status, job.error = "error", "已取消"  # 立刻让出排队名额，不等事件循环转到它
    job.task.cancel()
    return True


def sweep() -> None:
    cutoff = time.time() - config.JOB_TTL_SECONDS
    for jid, job in list(_jobs.items()):
        if job.finished_at and job.finished_at < cutoff:
            _jobs.pop(jid, None)
            extra = job.extra or {}
            for path in (job.result_path, extra.get("preview_path"), extra.get("mov_path")):
                if path:
                    Path(path).unlink(missing_ok=True)
