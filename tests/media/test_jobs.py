"""后台任务结束后必须还配额、记统计。"""

import asyncio

import pytest

from qiuyuantu.convert import jobs
from qiuyuantu.web import limits


def test_finished_jobs_release_quota_and_record(monkeypatch):
    recorded = []
    monkeypatch.setattr(jobs.usage_stats, "record", lambda kind, ip, **kw: recorded.append((kind, kw["ok"])))
    quota = limits.Concurrency("任务", 2)

    async def ok(job):
        pass

    async def boom(job):
        raise RuntimeError("x")

    async def run():
        # 超过配额数量的任务依次跑完，每个都能提交：之前名额只占不还，第 3 个起一直 429
        for fn in (ok, boom, ok, ok):
            quota.acquire("1.2.3.4")
            job = jobs.start("download", fn, on_release=lambda: quota.release("1.2.3.4"))
            await job.task

    asyncio.run(run())
    assert recorded == [("job", True), ("job", False), ("job", True), ("job", True)]


@pytest.fixture
def queue(monkeypatch, tmp_path):
    """每类任务只有 1 个名额的干净队列；返回记下来的统计。"""
    recorded = []
    monkeypatch.setattr(jobs, "_jobs", {})
    monkeypatch.setattr(jobs.config, "MAX_CONCURRENT_JOBS", 1)
    monkeypatch.setattr(jobs.config, "MAX_CONCURRENT_DOWNLOADS", 1)
    monkeypatch.setattr(jobs.config, "OUTPUTS_DIR", tmp_path)
    monkeypatch.setattr(jobs.usage_stats, "record", lambda kind, ip, **kw: recorded.append(kw["ok"]))
    jobs._semaphore.cache_clear()
    yield recorded
    jobs._semaphore.cache_clear()


async def _forever(job):
    await asyncio.Event().wait()


async def _quick(job):
    pass


async def _stop(*running):
    for job in running:
        job.task.cancel()
    await asyncio.gather(*(job.task for job in running), return_exceptions=True)


def test_slow_download_does_not_block_conversion(queue):
    async def run():
        download = jobs.start("download", _forever)
        await asyncio.sleep(0)
        waiting = jobs.start("prepare", _quick)
        rendering = jobs.start("prepare", _quick, pool=jobs.CONVERT)
        gif = jobs.start("gif", _quick)
        await asyncio.wait_for(asyncio.gather(rendering.task, gif.task), 1)
        assert (gif.status, rendering.status, waiting.status) == ("done", "done", "queued")
        assert jobs.stats()["downloading"] == 1 and jobs.stats()["converting"] == 0
        await _stop(download, waiting)

    asyncio.run(run())


@pytest.mark.parametrize(("limit", "downloads"), [(50, 47), (4, 2), (1, 1)])
async def test_downloads_leave_room_for_conversion_within_global_limit(queue, monkeypatch, limit, downloads):
    monkeypatch.setattr(jobs.config, "MAX_CONCURRENT_JOBS", 3)
    monkeypatch.setattr(jobs.config, "MAX_QUEUED_JOBS", limit)
    active = [jobs.start("download", _forever) for _ in range(downloads)]
    with pytest.raises(jobs.QueueFull):
        jobs.start("prepare", _quick)
    for _ in range(limit - downloads):
        active.append(jobs.start("prepare", _forever, pool=jobs.CONVERT))
    with pytest.raises(jobs.QueueFull):
        jobs.start("gif", _quick)
    await _stop(*active)
    assert jobs.pending_count() == 0


@pytest.mark.parametrize("let_it_reach_the_queue", [True, False])
def test_cancelling_a_queued_job_frees_everything_at_once(queue, let_it_reach_the_queue):
    released = []

    async def run():
        running = jobs.start("download", _forever)
        await asyncio.sleep(0)
        job = jobs.start("prepare", _quick, "sid", owner="a", on_release=lambda: released.append(1))
        if let_it_reach_the_queue:
            await asyncio.sleep(0)
        assert jobs.leave(job, "a")
        assert (job.status, job.error) == ("error", "已取消")
        assert jobs.find_pending("prepare", "sid") is None
        assert jobs.pending_count() == 1  # 只剩正在跑的那个
        await asyncio.gather(job.task, return_exceptions=True)
        assert released == [1] and job.finished_at
        assert queue == []  # 用户取消不算失败
        assert not jobs.leave(job, "a")
        await _stop(running)

    asyncio.run(run())


def test_shared_job_runs_until_the_last_waiter_leaves(queue):
    released = []

    async def run():
        job = jobs.start("prepare", _forever, "sid", owner="a", on_release=lambda: released.append(1))
        jobs.join(job, "b")
        jobs.join(job, "b")  # 同一个 IP 后面的另一个人
        await asyncio.sleep(0)
        assert not jobs.leave(job, "a")
        assert released == [1]  # 发起人走了就不再占他的名额
        assert not jobs.leave(job, "a")  # 重复取消不能替别人离开
        assert not jobs.leave(job, "b")
        assert job.status == "running"
        assert jobs.leave(job, "b")
        assert jobs.find_pending("prepare", "sid") is None  # 收尾中的任务不再接人
        await asyncio.gather(job.task, return_exceptions=True)
        assert job.status == "error" and released == [1]

    asyncio.run(run())


def test_cancelled_job_leaves_no_partial_output(queue, tmp_path):
    async def half(job):
        (tmp_path / f"{job.id}.gif").write_bytes(b"half")
        (tmp_path / f"dl_{job.id}.mp4.part").write_bytes(b"half")
        await asyncio.Event().wait()

    async def run():
        (tmp_path / "other.gif").write_bytes(b"keep")
        job = jobs.start("gif", half, owner="a")
        await asyncio.sleep(0.01)
        jobs.leave(job, "a")
        await asyncio.gather(job.task, return_exceptions=True)
        assert [p.name for p in tmp_path.iterdir()] == ["other.gif"]

    asyncio.run(run())
