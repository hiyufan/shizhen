"""原生兜底的缓存、签名文件代理、协议边界，以及超时后的子进程回收。"""

import asyncio
import sys
import types
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from qiuyuantu import status, web
from qiuyuantu.convert import config, net, store, tasks
from qiuyuantu.convert import youtube_native as native
from qiuyuantu.parser import ytdlp
from qiuyuantu.parser.base import VideoInfo
from qiuyuantu.parser.errors import ParseError
from qiuyuantu.parser.ytdlp import YtDlp
from qiuyuantu.web import limits
from qiuyuantu.web import media as media_api
from qiuyuantu.web import parse as parse_api
from qiuyuantu.web import proxy as proxy_api

VIDEO_ID = "iN1N8o3Miv4"
PAGE = f"https://www.youtube.com/watch?v={VIDEO_ID}"
_REAL_HLS = native._hls  # 夹具默认换成「没有 HLS」，测 HLS 本身时用这个


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "_sources", {})
    monkeypatch.setattr(native, "_results", {})
    native._semaphore.cache_clear()
    monkeypatch.setattr(config, "SOURCES_DIR", tmp_path / "sources")
    monkeypatch.setattr(config, "OUTPUTS_DIR", tmp_path / "outputs")
    monkeypatch.setattr(config, "UPLOADS_DIR", tmp_path / "uploads")
    monkeypatch.setattr(config, "BIN_DIR", tmp_path / "bin")
    monkeypatch.setattr(native, "enabled", lambda: True)

    # 默认没有 HLS，用例走浏览器那条路；测 HLS 的用例自己换掉
    async def no_hls(*_a, **_kw):
        raise native._NoHls("没有可用的 HLS 格式")

    monkeypatch.setattr(native, "_hls", no_hls)


class _Calls(list):
    """(视频, 清晰度, 出口) 的列表；.budgets 是每次传给下载器的大小 / 时限参数。"""

    budgets: list


@pytest.fixture
def worker(monkeypatch):
    calls = _Calls()
    calls.budgets = budgets = []

    async def fake(vid, height, work, proxy, **budget):
        calls.append((vid, height, proxy))
        budgets.append(budget)
        path = work / "native" / "video.mp4"
        path.parent.mkdir()
        path.write_bytes(b"verified-media" * 200)
        return {
            "id": vid,
            "file": str(path),
            "title": "韩语课程",
            "author": "作者",
            "duration": 592.1,
            "thumbnail": "https://i.ytimg.com/vi/example.jpg",
            "heights": [360, 720, 1080],
            "streams": [
                {"codec_type": "video", "width": 1280, "height": height, "avg_frame_rate": "30/1"},
                {"codec_type": "audio"},
            ],
        }

    monkeypatch.setattr(native, "_worker", fake)
    return calls


@pytest.mark.parametrize("url", [PAGE, f"https://youtu.be/{VIDEO_ID}?t=30", f"https://m.youtube.com/shorts/{VIDEO_ID}"])
def test_video_id_is_canonical(url):
    assert native.video_id(url) == VIDEO_ID


@pytest.mark.parametrize(
    "url",
    [
        f"https://youtube.com.evil.example/watch?v={VIDEO_ID}",
        f"https://example.com/?v={VIDEO_ID}",
        "file:///watch?v=iN1N8o3Miv4",
        "https://www.youtube.com/watch?v=../../etc/passwd",
    ],
)
def test_rejects_unrelated_hosts_and_ids(url):
    assert native.video_id(url) is None


@pytest.mark.asyncio
async def test_cache_and_public_metadata(worker, monkeypatch):
    monkeypatch.setenv("PARSE_VIDEO_FALLBACK_PROXY", "http://warp:1080")
    info = await native.parse(PAGE)
    again = await native.parse(PAGE)
    assert worker == [(VIDEO_ID, 720, "http://warp:1080")]
    assert info == again
    assert info.source == "youtube" and info.height == 720 and info.duration == 592.1
    assert info.author.name == "作者" and info.title == "韩语课程"
    assert [f.format_spec for f in info.formats] == ["youtube-native:1080", "youtube-native:audio"]
    src = native.source_for_asset(info.video_url)
    assert src.fps == 30 and Path(src.path).is_file()
    assert not list(config.SOURCES_DIR.glob(".youtube-native-*"))
    assert native.source_for_asset(info.video_url + "?file=/etc/passwd") is None


async def test_8k_download_is_not_rejected_by_a_fixed_resolution_ladder(worker, tmp_path):
    result = await native.download(PAGE, "youtube-native:4320", tmp_path / "downloads", "8k")
    assert result.is_file()
    assert worker[0][1] == 4320


async def test_download_refuses_silent_resolution_downgrade(worker, monkeypatch, tmp_path):
    src, result = await native.ensure(PAGE, 720)

    async def lower(*_args, **_kwargs):
        return src, result

    monkeypatch.setattr(native, "ensure", lower)
    with pytest.raises(ValueError, match="所选清晰度"):
        await native.download(PAGE, "youtube-native:2160", tmp_path / "downloads", "4k")
    assert not (tmp_path / "downloads" / "4k.mp4").exists()


BOT = "Sign in to confirm you’re not a bot"


@pytest.mark.asyncio
async def test_cached_alias_survives_failing_extractors_and_busy_browser(worker, monkeypatch):
    info = await native.parse(PAGE)
    calls = []

    def extract(_url, proxy=None):
        calls.append(proxy)
        raise RuntimeError(BOT)

    monkeypatch.setattr(YtDlp, "_extract", staticmethod(extract))
    async with native._semaphore():
        alias = await asyncio.wait_for(YtDlp().parse_share_url(f"https://youtu.be/{VIDEO_ID}?t=30"), 0.5)
    assert alias == info and len(worker) == 1 and calls == [None]


@pytest.mark.asyncio
async def test_unreadable_direct_result_also_tries_fallback_exit(worker, monkeypatch):
    """默认出口「提取成功」却没有可读直链时不报被拦；也要换备用出口，不能只等原生兜底。"""
    monkeypatch.setenv("PARSE_VIDEO_FALLBACK_PROXY", "http://warp:1080")
    calls = []
    video_only = {
        "url": "https://rr1.googlevideo.com/v",
        "vcodec": "avc1",
        "acodec": "none",
        "ext": "mp4",
        "height": 720,
    }
    merged = {"url": "https://rr1.googlevideo.com/a", "vcodec": "avc1", "acodec": "mp4a", "ext": "mp4", "height": 360}

    def extract(_url, proxy=None):
        calls.append(proxy)
        return {"title": "t", "duration": 3, "formats": [video_only, merged] if proxy else [video_only]}

    async def check(info):
        if not info.video_url:
            raise ParseError("empty", "没有可读取的视频直链")

    async def slow_native(_url, *, challenged):
        await asyncio.Event().wait()

    monkeypatch.setattr(YtDlp, "_extract", staticmethod(extract))
    monkeypatch.setattr(native, "check_media", check)
    monkeypatch.setattr(native, "parse", slow_native)
    for _ in range(3):
        info = await asyncio.wait_for(YtDlp().parse_share_url(PAGE), 1)
        assert info.video_url == "https://rr1.googlevideo.com/a"
    # 连着两次用不了就先跳过默认出口
    assert calls == [None, "http://warp:1080", None, "http://warp:1080", "http://warp:1080"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback", ["works", "blocked", "hangs", "slow_direct"])
async def test_cached_result_gives_way_to_recovered_fallback_exit(worker, monkeypatch, fallback):
    """兜底缓存只有它自己那几档；备用出口恢复后要能换回完整结果，换不到时立刻用缓存。"""
    cached_info = await native.parse(PAGE)
    monkeypatch.setenv("PARSE_VIDEO_FALLBACK_PROXY", "http://warp:1080")
    monkeypatch.setattr(ytdlp, "_REFRESH_SECONDS", 0.05)
    full = VideoInfo(video_url="https://rr1.googlevideo.com/full.mp4", cover_url="")

    async def direct(*_args):
        if fallback == "slow_direct":
            await asyncio.Event().wait()
        raise RuntimeError(BOT)

    async def fallback_info(_self, _url):
        if fallback == "blocked":
            raise RuntimeError(BOT)
        if fallback == "hangs":
            await asyncio.Event().wait()
        return full

    monkeypatch.setattr(ytdlp, "run_ytdlp", direct)
    monkeypatch.setattr(YtDlp, "_fallback_info", fallback_info)
    async with native._semaphore():
        result = await asyncio.wait_for(YtDlp().parse_share_url(PAGE), 1)
    assert result == (full if fallback == "works" else cached_info)
    assert len(worker) == 1


@pytest.mark.asyncio
async def test_parse_cache_drops_evicted_local_media(worker):
    info = await native.parse(PAGE)
    cache = parse_api.ParseCache()
    cache.put(PAGE, {"code": 200, "data": {"video_url": info.video_url}})
    assert cache.get(PAGE) is not None
    Path(native.source_for_asset(info.video_url).path).unlink()
    assert cache.get(PAGE) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("winner", ["native", "fallback", "restricted", "unavailable", "cancel"])
async def test_recovery_overlaps_attempts_and_stops_unused_work(monkeypatch, winner):
    native_started, fallback_started = asyncio.Event(), asyncio.Event()
    stopped = []
    info = VideoInfo(video_url="https://example.com/video.mp4", cover_url="")

    async def fallback(_self, _url):
        fallback_started.set()
        try:
            await native_started.wait()
            if winner == "fallback":
                return info
            if winner == "restricted":
                raise RuntimeError("Sign in to confirm your age")
            if winner == "unavailable":
                # WARP 偶尔对正常视频这么说，不能据此放弃原生兜底
                raise RuntimeError("Video unavailable. This content isn't available.")
            await asyncio.Event().wait()
        finally:
            stopped.append("fallback")

    async def parse(_url, *, challenged):
        native_started.set()
        try:
            await fallback_started.wait()
            if winner in ("native", "unavailable"):
                await asyncio.sleep(0.05)
                return info
            await asyncio.Event().wait()
        finally:
            stopped.append("native")

    monkeypatch.setattr(YtDlp, "_fallback_info", fallback)
    monkeypatch.setattr(native, "parse", parse)
    task = asyncio.create_task(YtDlp()._race_fallbacks(PAGE))
    await asyncio.wait_for(asyncio.gather(native_started.wait(), fallback_started.wait()), 1)
    if winner == "cancel":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    elif winner == "restricted":
        with pytest.raises(RuntimeError, match="confirm your age"):
            await task
    else:
        assert await asyncio.wait_for(task, 1) is info
    assert sorted(stopped) == ["fallback", "native"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["other_id", "escaped_file", "missing_audio", "empty_file"])
async def test_rejects_unverified_worker_result(worker, monkeypatch, tmp_path, bad):
    original = native._worker

    async def corrupt(*args, **kwargs):
        result = await original(*args, **kwargs)
        if bad == "other_id":
            result["id"] = "dQw4w9WgXcQ"
        elif bad == "escaped_file":
            outside = tmp_path / "outside.mp4"
            outside.write_bytes(b"outside" * 500)
            result["file"] = str(outside)
        elif bad == "missing_audio":
            result["streams"] = result["streams"][:1]
        else:
            Path(result["file"]).write_bytes(b"")
        return result

    monkeypatch.setattr(native, "_worker", corrupt)
    with pytest.raises(RuntimeError, match="经过验证"):
        await native.ensure(PAGE)
    assert not native._results and not store._sources


@pytest.mark.asyncio
async def test_parser_uses_native_after_both_extractors_fail(worker, monkeypatch):
    monkeypatch.setenv("PARSE_VIDEO_FALLBACK_PROXY", "http://warp:1080")
    calls = []
    loop, seen = asyncio.get_running_loop(), asyncio.Event()
    parse = native.parse

    def blocked(_url, proxy=None):
        calls.append(proxy)
        if proxy:
            loop.call_soon_threadsafe(seen.set)
        raise RuntimeError("Sign in to confirm you’re not a bot")

    async def after_fallback(url, *, challenged):
        await asyncio.wait_for(seen.wait(), 1)
        return await parse(url, challenged=challenged)

    monkeypatch.setattr(YtDlp, "_extract", staticmethod(blocked))
    monkeypatch.setattr(native, "parse", after_fallback)
    info = await YtDlp().parse_share_url(PAGE)
    assert calls == [None, "http://warp:1080"]
    assert native.source_for_asset(info.video_url) is not None


@pytest.mark.asyncio
async def test_age_or_deleted_content_does_not_start_native(worker, monkeypatch):
    monkeypatch.delenv("PARSE_VIDEO_FALLBACK_PROXY", raising=False)

    def restricted(*_a):
        raise RuntimeError("Sign in to confirm your age")

    monkeypatch.setattr(YtDlp, "_extract", staticmethod(restricted))
    with pytest.raises(RuntimeError, match="confirm your age"):
        await YtDlp().parse_share_url(PAGE)
    assert not worker


@pytest.mark.asyncio
async def test_metadata_success_with_forbidden_media_uses_native(worker, monkeypatch):
    monkeypatch.setenv("PARSE_VIDEO_FALLBACK_PROXY", "http://warp:1080")
    monkeypatch.setattr(net, "_FALLBACK_URLS", {})
    media = "https://rr1.googlevideo.com/videoplayback"
    monkeypatch.setattr(
        YtDlp, "_extract", staticmethod(lambda *_a: {"url": media, "ext": "mp4", "extractor_key": "Youtube"})
    )
    checked = []
    seen = asyncio.Event()
    parse = native.parse

    async def forbidden(info):
        checked.append(net.proxy_for_url(info.video_url))
        if len(checked) == 2:
            seen.set()
        response = httpx.Response(403, request=httpx.Request("GET", media))
        response.raise_for_status()

    async def after_fallback(url, *, challenged):
        await asyncio.wait_for(seen.wait(), 1)
        return await parse(url, challenged=challenged)

    monkeypatch.setattr(native, "check_media", forbidden)
    monkeypatch.setattr(native, "parse", after_fallback)
    info = await YtDlp().parse_share_url(PAGE)
    assert len(checked) == 2 and checked[-1] == "http://warp:1080"
    assert native.is_asset_url(info.video_url) and len(worker) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content_type,body,ok", [("video/mp4", b"video", True), ("text/html", b"error", False), ("video/mp4", b"", False)]
)
async def test_media_probe_closes_response_and_rejects_empty_or_text(monkeypatch, content_type, body, ok):
    seen = []

    def transport(request):
        seen.append(request.headers["range"])
        return httpx.Response(206, headers={"content-type": content_type}, stream=httpx.ByteStream(body))

    client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
    monkeypatch.setattr(net, "safe_client", lambda **_kw: client)
    info = VideoInfo(video_url="https://rr1.googlevideo.com/a", cover_url="")
    if ok:
        await native.check_media(info)
    else:
        with pytest.raises(ParseError):
            await native.check_media(info)
    assert seen == ["bytes=0-1023"] and client.is_closed


@pytest.mark.asyncio
@pytest.mark.parametrize("native_error", [RuntimeError("原生 WebPoClient 未就绪"), asyncio.TimeoutError()])
async def test_bot_check_survives_missing_formats_and_failed_browser(monkeypatch, native_error):
    monkeypatch.setenv("PARSE_VIDEO_FALLBACK_PROXY", "http://warp:1080")

    def extract(_url, proxy=None):
        raise RuntimeError("Requested format is not available" if proxy else BOT)

    async def failed(_url, *, challenged):
        raise native_error

    monkeypatch.setattr(YtDlp, "_extract", staticmethod(extract))
    monkeypatch.setattr(native, "parse", failed)
    with pytest.raises(RuntimeError, match="not a bot"):
        await YtDlp().parse_share_url(PAGE)


@pytest.mark.asyncio
async def test_native_failure_preserves_original_blocked_error(worker, monkeypatch):
    def blocked(*_args):
        raise RuntimeError("Sign in to confirm you’re not a bot")

    async def unavailable(_url, *, challenged):
        raise RuntimeError("Video unavailable")

    monkeypatch.setattr(YtDlp, "_extract", staticmethod(blocked))
    monkeypatch.setattr(native, "parse", unavailable)
    with pytest.raises(RuntimeError, match="not a bot"):
        await YtDlp().parse_share_url(PAGE)


@pytest.mark.asyncio
async def test_source_fetch_reuses_native_file_without_network(worker, monkeypatch):
    info = await native.parse(PAGE)
    src = native.source_for_asset(info.video_url)
    path = await tasks._download_source_file(None, "another-source", info.video_url, {}, PAGE, "")
    assert path.read_bytes() == Path(src.path).read_bytes()
    Path(src.path).unlink()
    with pytest.raises(ValueError, match="过期"):
        await tasks._download_source_file(None, "another-source", info.video_url, {}, PAGE, "")


def test_cached_proxy_range_and_prepare(worker, monkeypatch):
    info = asyncio.run(native.parse(PAGE))
    src = native.source_for_asset(info.video_url)
    client = TestClient(web.app)
    for limiter in (limits.proxy_limit, limits.job_limit):
        monkeypatch.setattr(limiter, "_buckets", {})
    sent = []
    monkeypatch.setattr(limits.proxy_daily, "add", lambda ip, size: sent.append(size))

    async def no_dns(*_a):
        raise AssertionError("本地已签名媒体不应查询 DNS 或访问网络")

    monkeypatch.setattr(proxy_api, "is_safe_url_async", no_dns)
    monkeypatch.setattr(media_api, "is_safe_url_async", no_dns)
    url = info.video_url
    sig = net.sign(url)
    result = client.get("/api/proxy", params={"url": url, "sig": sig}, headers={"Range": "bytes=10-19"})
    assert result.status_code == 206
    assert result.content == Path(src.path).read_bytes()[10:20]
    assert result.headers["content-range"] == f"bytes 10-19/{Path(src.path).stat().st_size}"
    assert sum(sent) == 10
    assert client.get("/api/proxy", params={"url": url, "sig": "wrong"}).status_code == 403
    prepared = client.post("/api/prepare", json={"url": url, "sig": sig}).json()
    assert prepared["ready"] and prepared["source"]["id"] == src.id
    Path(src.path).unlink()
    assert client.get("/api/proxy", params={"url": url, "sig": sig}).status_code == 410


@pytest.mark.asyncio
async def test_status_checks_local_cached_bytes(worker):
    info = await native.parse(PAGE)
    await status._probe_youtube_media(info)
    Path(native.source_for_asset(info.video_url).path).write_bytes(b"")
    with pytest.raises(ParseError, match="没有数据"):
        await status._probe_youtube_media(info)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["timeout", "cancel", "no_plan"])
async def test_timeout_or_cancellation_reaps_worker_child_process(monkeypatch, tmp_path, stop):
    script = tmp_path / "worker.py"
    pidfile = tmp_path / "child.pid"
    script.write_text(
        "import subprocess,sys,json,time,signal\n"
        "signal.signal(signal.SIGINT, signal.default_int_handler)\n"
        "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],start_new_session=True,"
        "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n"
        f"open({str(pidfile)!r},'w').write(str(p.pid))\n"
        "print(json.dumps({'stage':'_process','group':p.pid}),flush=True)\n"
        "time.sleep(2)\n"
        "print(json.dumps({'stage':'verified'}),flush=True)\n"
    )
    monkeypatch.setattr(config, "YOUTUBE_NATIVE_SCRIPT", script)
    monkeypatch.setattr(config, "YOUTUBE_NATIVE_PYTHON", sys.executable)
    monkeypatch.setattr(config, "YOUTUBE_NATIVE_TIMEOUT", 10 if stop == "no_plan" else 1)
    monkeypatch.setattr(native, "_PARSE_PLAN_WAIT", 0.5)
    started = asyncio.Event()
    task = asyncio.create_task(
        native._worker(VIDEO_ID, 720, tmp_path, "", fit=stop == "no_plan", on_event=lambda _: started.set())
    )
    if stop == "cancel":
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
    with pytest.raises(asyncio.CancelledError if stop == "cancel" else asyncio.TimeoutError):
        await task
    child = int(pidfile.read_text())
    state = Path(f"/proc/{child}/stat")
    assert not state.exists() or state.read_text().split()[2] == "Z"


# --------------------------------------------------------------------------- 解析 / 任务的预算


@pytest.mark.asyncio
async def test_parse_fits_its_time_budget_but_jobs_get_the_full_limit(worker, tmp_path):
    info = await native.parse(PAGE)
    budget = worker.budgets[0]
    assert budget.pop("timeout") == pytest.approx(config.YOUTUBE_NATIVE_TIMEOUT, abs=1)
    assert budget == {"fit": True, "max_bytes": config.YOUTUBE_NATIVE_PARSE_BYTES, "on_event": None}
    reports = []
    out = await native.download(PAGE, "youtube-native:1080", tmp_path / "out", "v", lambda *a: reports.append(a))
    assert worker[-1][1] == 1080 and out.is_file()
    budget = worker.budgets[-1]
    assert "fit" not in budget and budget["max_bytes"] == config.MAX_SOURCE_BYTES
    assert budget["timeout"] == pytest.approx(config.YOUTUBE_NATIVE_JOB_TIMEOUT, abs=1)
    assert config.YOUTUBE_NATIVE_JOB_TIMEOUT > config.YOUTUBE_NATIVE_TIMEOUT
    # 解析时下好的那份清晰度一样就直接用，不再开浏览器
    same = await native.download(PAGE, "youtube-native:720", tmp_path / "out", "same")
    assert len(worker) == 2 and same.read_bytes() == Path(native.source_for_asset(info.video_url).path).read_bytes()


@pytest.mark.asyncio
async def test_native_files_are_hardlinked_not_copied(worker, tmp_path):
    info = await native.parse(PAGE)
    src = Path(native.source_for_asset(info.video_url).path)
    out = await native.download(PAGE, "youtube-native:720", tmp_path / "out", "v")
    path = await tasks._download_source_file(None, "another", info.video_url, {}, PAGE, "")
    assert out.stat().st_ino == path.stat().st_ino == src.stat().st_ino
    src.unlink()  # 缓存过期删掉原文件，已经交给任务的那份还在
    assert out.read_bytes() and path.read_bytes()


@pytest.mark.asyncio
async def test_status_probe_skips_cache_and_takes_lowest_quality(worker, monkeypatch):
    await native.parse(PAGE)

    def blocked(_url, proxy=None):
        raise RuntimeError("Sign in to confirm you’re not a bot")

    monkeypatch.setattr(YtDlp, "_extract", staticmethod(blocked))
    monkeypatch.setenv("PARSE_VIDEO_FALLBACK_PROXY", "http://warp:1080")
    # 用户再解析：命中缓存
    await YtDlp().parse_share_url(PAGE)
    assert len(worker) == 1
    # 自检：每次都真去 YouTube 拿一份 144p，不被缓存续期骗成「正常」
    for _ in range(2):
        ok, reason, _ = await status.probe_one("youtube", [PAGE], YtDlp().parse_share_url)
        assert (ok, reason) == (True, "")
    assert [c[1] for c in worker] == [720, 144, 144]
    assert native.cached(PAGE)[0].height == 720  # 用户的缓存没被自检换掉


@pytest.mark.asyncio
async def test_busy_browser_slots_refuse_parse_quickly(worker, monkeypatch):
    monkeypatch.setattr(native, "_PARSE_SLOT_WAIT", 0.05)
    monkeypatch.setattr(config, "YOUTUBE_NATIVE_CONCURRENCY", 1)
    native._semaphore.cache_clear()
    async with native._semaphore():
        with pytest.raises(native.Refused) as err:
            await native.parse(PAGE)
    assert err.value.reason == "timeout" and "正忙" in str(err.value)


@pytest.mark.asyncio
async def test_too_large_is_reported_instead_of_the_bot_check(worker, monkeypatch):
    monkeypatch.setenv("PARSE_VIDEO_FALLBACK_PROXY", "http://warp:1080")

    def blocked(_url, proxy=None):
        raise RuntimeError("Sign in to confirm you’re not a bot")

    async def too_large(_url, *, challenged):
        raise native.Refused("too_large", "40 分钟的视频在 144p 也有约 150 MB")

    monkeypatch.setattr(YtDlp, "_extract", staticmethod(blocked))
    monkeypatch.setattr(native, "parse", too_large)
    with pytest.raises(ParseError) as err:
        await YtDlp().parse_share_url(PAGE)
    assert err.value.reason == "too_large" and "40 分钟" in str(err.value)


@pytest.mark.asyncio
async def test_browser_startup_limit_ends_at_download_plan(monkeypatch, tmp_path):
    script = tmp_path / "worker.py"
    script.write_text(
        """import time
print('{"stage":"plan"}', flush=True)
time.sleep(0.6)
print('{"stage":"verified"}')
"""
    )
    monkeypatch.setattr(config, "YOUTUBE_NATIVE_SCRIPT", script)
    monkeypatch.setattr(config, "YOUTUBE_NATIVE_PYTHON", sys.executable)
    monkeypatch.setattr(native, "_PARSE_PLAN_WAIT", 0.4)
    result = await native._worker(VIDEO_ID, 720, tmp_path, "", fit=True, timeout=3)
    assert result["stage"] == "verified"


@pytest.mark.parametrize("reason, expected", [(BOT, "blocked"), ("Sign in to confirm your age", "login")])
def test_player_restriction_survives_generic_worker_failure(reason, expected):
    events = native._Events(1, None)
    events.feed(f'{{"stage":"player","status":"LOGIN_REQUIRED","reason":"{reason}"}}'.encode())
    events.feed(b'{"stage":"failed","error":"player failed"}')
    assert events.refusal.reason == expected


@pytest.mark.asyncio
async def test_worker_reports_size_plan_bytes_and_too_large(monkeypatch, tmp_path):
    script = tmp_path / "helper.py"
    script.write_text(
        "import json,sys\n"
        "assert '--fit' in sys.argv and sys.argv[sys.argv.index('--max-bytes')+1] == '1000'\n"
        "for e in [{'stage':'plan','bytes':400},{'stage':'bytes','done':200},{'stage':'merging'},"
        "{'stage':'too_large','height':144,'bytes':5e8,'duration':2400,'limit':1000},{'stage':'failed','error':'x'}]:\n"
        " print(json.dumps(e),flush=True)\n"
        "sys.exit(1)\n"
    )
    monkeypatch.setattr(config, "YOUTUBE_NATIVE_SCRIPT", script)
    monkeypatch.setattr(config, "YOUTUBE_NATIVE_PYTHON", sys.executable)
    reports = []
    with pytest.raises(native.Refused) as err:
        on_event = native._job_progress(lambda *a: reports.append(a))
        await native._worker(VIDEO_ID, 720, tmp_path, "", fit=True, max_bytes=1000, on_event=on_event)
    assert err.value.reason == "too_large" and "40 分钟的视频在 144p 约 500 MB" in str(err.value)
    assert [round(p, 2) for p, _ in reports] == [0.02, 0.45, 0.92]


def test_hardlinked_copies_count_once_toward_disk_quota(monkeypatch):
    monkeypatch.setattr(store, "_DATA_DIRS", (config.SOURCES_DIR, config.OUTPUTS_DIR))
    config.SOURCES_DIR.mkdir(parents=True)
    config.OUTPUTS_DIR.mkdir(parents=True)
    src = config.SOURCES_DIR / "a.mp4"
    src.write_bytes(b"x" * 1000)
    native.link_or_copy(src, config.OUTPUTS_DIR / "b.mp4")
    assert store.disk_usage() == 1000


# --------------------------------------------------------------------------- HLS（不开浏览器）


def _hls_result(work, vid=VIDEO_ID, height=720):
    path = work / "video.mp4"
    path.write_bytes(b"hls-media" * 200)
    return {
        "id": vid,
        "via": "hls",
        "file": str(path),
        "title": "韩语课程",
        "duration": 592.0,
        "heights": [360, 720, 1080],
        "streams": [
            {"codec_type": "video", "width": 1280, "height": height, "avg_frame_rate": "30.0"},
            {"codec_type": "audio"},
        ],
    }


@pytest.mark.asyncio
async def test_hls_success_skips_the_browser(worker, monkeypatch):
    budgets = []

    async def hls(vid, height, work, proxy, **budget):
        budgets.append(budget)
        return _hls_result(work, vid, height)

    monkeypatch.setattr(native, "_hls", hls)
    info = await native.parse(PAGE)
    assert not worker and info.height == 720 and native.cached(PAGE)
    assert budgets[0] == {
        "fit": True,
        "max_bytes": config.YOUTUBE_HLS_PARSE_BYTES,
        "timeout": config.YOUTUBE_NATIVE_TIMEOUT - native._BROWSER_RESERVE,
        "on_event": None,
    }
    assert [f.format_spec for f in info.formats] == ["youtube-native:1080", "youtube-native:audio"]
    await native.download(PAGE, "youtube-native:1080", config.OUTPUTS_DIR, "v")
    assert budgets[1]["max_bytes"] == config.MAX_SOURCE_BYTES and budgets[1]["fit"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("challenged", [True, False])
async def test_only_previews_stop_browser_only_after_confirmed_bot_check(worker, monkeypatch, challenged):
    monkeypatch.setenv("PARSE_VIDEO_FALLBACK_PROXY", "http://warp:1080")

    def extract(_url, proxy=None):
        raise RuntimeError(BOT if challenged and not proxy else "Requested format is not available")

    async def previews(*_args, **_kwargs):
        info = {"duration": 592, "formats": [{"format_id": "sb0", "protocol": "mhtml"}]}
        native._hls_plan(info, 144, 1 << 30, fit=True)

    monkeypatch.setattr(YtDlp, "_extract", staticmethod(extract))
    monkeypatch.setattr(native, "_hls", previews)
    if challenged:
        with pytest.raises(ParseError) as exc:
            await YtDlp().parse_share_url(PAGE)
        assert exc.value.reason == "blocked" and not worker
    else:
        info = await YtDlp().parse_share_url(PAGE)
        assert native.is_asset_url(info.video_url) and len(worker) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("message, reason", [(BOT, "blocked"), ("Sign in to confirm your age", "login")])
async def test_explicit_hls_restriction_stops_before_browser(worker, monkeypatch, message, reason):
    async def denied(*_args, **_kwargs):
        raise RuntimeError(message)

    monkeypatch.setattr(native, "_hls", denied)
    with pytest.raises(native.Refused) as exc:
        await native.parse(PAGE)
    assert exc.value.reason == reason and not worker


@pytest.mark.asyncio
async def test_hls_failure_clears_partial_files_then_opens_browser(worker, monkeypatch):
    seen = []

    async def broken(vid, height, work, proxy, **budget):
        (work / "video.f232.mp4.part").write_bytes(b"x")
        raise RuntimeError("HTTP Error 403: Forbidden")

    async def fake_worker(vid, height, work, proxy, **budget):
        seen.append(sorted(p.name for p in work.iterdir()))
        return await worker_impl(vid, height, work, proxy, **budget)

    worker_impl = native._worker
    monkeypatch.setattr(native, "_hls", broken)
    monkeypatch.setattr(native, "_worker", fake_worker)
    info = await native.parse(PAGE)
    assert seen == [[]] and len(worker) == 1 and info.height == 720


@pytest.mark.asyncio
async def test_hls_too_large_is_final_for_parse_but_jobs_ask_the_browser(worker, monkeypatch):
    async def too_large(*_a, **_kw):
        raise native._too_large({"height": 144, "bytes": 5e8, "duration": 7200, "limit": 1.5e8})

    monkeypatch.setattr(native, "_hls", too_large)
    with pytest.raises(native.Refused) as err:
        await native.parse(PAGE)
    assert err.value.reason == "too_large" and not worker
    # 任务的估算偏保守：浏览器有准确大小，让它再判断
    await native.download(PAGE, "youtube-native:1080", config.OUTPUTS_DIR, "v")
    assert [c[1] for c in worker] == [1080]


def _fmt(fid, height=0, vcodec="none", acodec="none", tbr=0, protocol="m3u8_native"):
    return {
        "format_id": fid,
        "height": height,
        "vcodec": vcodec,
        "acodec": acodec,
        "tbr": tbr,
        "protocol": protocol,
        "url": "https://manifest.googlevideo.com/x",
    }


_HLS_INFO = {
    "duration": 600,
    "formats": [
        # 真实的 HLS 音轨 acodec / tbr 都是空的
        _fmt("233", acodec=None, tbr=None),
        _fmt("234", acodec=None, tbr=None),
        _fmt("232", 720, "avc1.4D401F", tbr=1500),
        _fmt("311", 720, "avc1.4D4020", tbr=3000),  # 720p60
        _fmt("609", 720, "vp09.00.31.08", tbr=2000),  # 1080p 以内不要 VP9
        _fmt("231", 480, "avc1.4D401E", tbr=800),
        _fmt("270", 1080, "avc1.640028", tbr=4500),
        _fmt("136", 720, "avc1.4D401F", tbr=1000, protocol="https"),  # TV 直链经 WARP 403，不用
    ],
}


def test_hls_plan_prefers_exact_sizes_of_matching_https_tracks():
    exact = {
        "duration": 600,
        "formats": [
            *_HLS_INFO["formats"],
            {
                "format_id": "298",
                "height": 720,
                "fps": 60,
                "vcodec": "avc1.4D4020",
                "acodec": "none",
                "filesize": 150_000_000,
            },
            {
                "format_id": "136",
                "height": 720,
                "fps": 30,
                "vcodec": "avc1.4D401F",
                "acodec": "none",
                "filesize": 80_000_000,
            },
            {"format_id": "140", "vcodec": "none", "acodec": "mp4a.40.2", "filesize": 10_000_000},
        ],
    }
    for f in exact["formats"]:
        if f["format_id"] == "311":
            f["fps"] = 60.0
    # 311（720p60 H.264）对应 298，234 对应 140；按码率估会是 (3000 + 128) * 125 * 600 = 234.6 MB
    assert native._hls_plan(exact, 720, 300 << 20, fit=True) == ("311+234", 720, 160_000_000)


def test_hls_plan_picks_h264_and_steps_down_to_fit():
    # 720p 挑码率高的 60 帧：(3000 + 128) kbit/s * 600 s
    assert native._hls_plan(_HLS_INFO, 720, 300 << 20, fit=True) == ("311+234", 720, 234_600_000)
    assert native._hls_plan(_HLS_INFO, 720, 100 << 20, fit=True)[:2] == ("231+234", 480)
    assert native._hls_plan(_HLS_INFO, 1080, 1 << 30, fit=False)[:2] == ("270+234", 1080)
    with pytest.raises(native.Refused) as err:
        native._hls_plan(_HLS_INFO, 720, 1 << 20, fit=True)
    assert err.value.reason == "too_large" and "480p" in str(err.value)
    with pytest.raises(native.Refused):  # 用户点名的清晰度放不下不偷偷降
        native._hls_plan(_HLS_INFO, 720, 100 << 20, fit=False)
    with pytest.raises(native._NoHls):  # 没有 HLS 音轨
        video_only = [f for f in _HLS_INFO["formats"] if f["vcodec"] != "none"]
        native._hls_plan({"duration": 600, "formats": video_only}, 720, 1 << 30, fit=True)


def test_hls_hooks_stop_on_cancel_and_size_limit():
    import yt_dlp

    events = []
    hooks = native._HlsHooks(1000, events.append)
    hooks.progress({"status": "downloading", "filename": "v", "downloaded_bytes": 600})
    with pytest.raises(RuntimeError, match="大小上限"):
        hooks.progress({"status": "downloading", "filename": "a", "downloaded_bytes": 600})
    hooks.stop.set()
    with pytest.raises(yt_dlp.utils.DownloadCancelled):
        hooks.progress({"status": "downloading", "filename": "v", "downloaded_bytes": 700})
    assert events == [{"stage": "bytes", "done": 600}]


@pytest.mark.asyncio
async def test_hls_timeout_stops_the_download_thread(monkeypatch, tmp_path):
    """超时后 yt-dlp 的线程要真停下来，不能在后台接着下、往删掉的目录里写。"""
    import threading

    import yt_dlp

    finished = threading.Event()

    class FakeYDL:
        def __init__(self, params):
            self.params = params

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download, process):
            return {"id": VIDEO_ID, **_HLS_INFO}

        def process_ie_result(self, info, download):
            try:
                for i in range(10_000):
                    for hook in self.params["progress_hooks"]:
                        hook({"status": "downloading", "filename": "v", "downloaded_bytes": i})
                    threading.Event().wait(0.01)
            finally:
                finished.set()

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    started = asyncio.get_running_loop().time()
    with pytest.raises(asyncio.TimeoutError):
        await _REAL_HLS(VIDEO_ID, 720, tmp_path, "", timeout=0.3)
    assert finished.is_set() and asyncio.get_running_loop().time() - started < 5


# --------------------------------------------------------------------------- 档位与编码（iPhone 相册只收 H.264 / HEVC）

_PORTRAIT = [
    {"format_id": "137", "height": 1920, "width": 1080, "vcodec": "avc1.640028", "acodec": "none"},
    {"format_id": "399", "height": 1920, "width": 1080, "vcodec": "av01.0.08M.08", "acodec": "none"},
    {"format_id": "397", "height": 1080, "width": 608, "vcodec": "vp9", "acodec": "none"},  # Shorts 里只有 VP9 的一档
    {"format_id": "315", "height": 2160, "width": 3840, "vcodec": "av01.0.12M.08", "acodec": "none"},
    {"format_id": "313", "height": 2160, "width": 3840, "vcodec": "vp9", "acodec": "none"},
]


def test_tiers_use_short_side_and_keep_h264_up_to_1080p():
    """竖屏高 1920 也是 1080p：只列 H.264；2K 以上只有 VP9 / AV1，标 VP9（下载时同样优先它）。"""
    assert native.tiers(_PORTRAIT) == [[2160, 2160, "vp9"], [1920, 1080, "avc1.640028"]]


def test_hls_picks_h264_for_portrait_1080p_and_vp9_above():
    hls = [
        _fmt("234", acodec=None, tbr=None),
        _fmt("614", 1920, "vp09.00.40.08", tbr=5000) | {"width": 1080},
        _fmt("270", 1920, "avc1.640028", tbr=4500) | {"width": 1080},
        _fmt("701", 2160, "av01.0.12M.08", tbr=20000) | {"width": 3840},
        _fmt("625", 2160, "vp09.00.51.08", tbr=18000) | {"width": 3840},
    ]
    _, videos = native._hls_formats(hls, 4320)
    assert {h: f["format_id"] for h, f in videos.items()} == {1920: "270", 2160: "625"}


@pytest.mark.asyncio
async def test_parse_labels_tiers_by_short_side_with_codec(worker, monkeypatch):
    original = native._worker

    async def with_tiers(*args, **kwargs):
        return await original(*args, **kwargs) | {"tiers": native.tiers(_PORTRAIT)}

    monkeypatch.setattr(native, "_worker", with_tiers)
    info = await native.parse(PAGE)
    assert [(f.label, f.codec, f.format_spec) for f in info.formats][:2] == [
        ("2160p", "vp9", "youtube-native:2160"),
        ("1080p", "avc1.640028", "youtube-native:1920"),
    ]


def _load_worker(monkeypatch):
    """浏览器下载器是独立脚本，测试环境没有 deno / playwright，用替身模块只测它的选档逻辑。"""
    import importlib.util
    import types

    monkeypatch.setitem(sys.modules, "deno", types.SimpleNamespace(find_deno_bin=lambda: "deno"))
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.async_api", types.SimpleNamespace(async_playwright=None))
    path = Path(__file__).parents[2] / "docker/youtube/worker.py"
    spec = importlib.util.spec_from_file_location("youtube_worker_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_browser_worker_follows_the_same_tier_rules(monkeypatch):
    worker_script = _load_worker(monkeypatch)
    mime = {"avc1.640028": 'video/mp4; codecs="avc1.640028"', "vp9": 'video/webm; codecs="vp9"'}
    mime["av01.0.12M.08"] = 'video/mp4; codecs="av01.0.12M.08"'
    mime["av01.0.08M.08"] = 'video/mp4; codecs="av01.0.08M.08"'
    adaptive = [{"height": f["height"], "width": f["width"], "mimeType": mime[f["vcodec"]]} for f in _PORTRAIT]
    response = {"streamingData": {"adaptiveFormats": adaptive}}
    assert worker_script.tiers(response) == native.tiers(_PORTRAIT)
    assert worker_script.codec_filter(response, 1920) == "[vcodec^=avc1]"
    assert worker_script.codec_filter(response, 2160) == "[vcodec=vp9]"


def test_browser_worker_helpers_keep_the_session_contract(monkeypatch, tmp_path):
    worker_script = _load_worker(monkeypatch)
    cookies = [
        {"domain": ".youtube.com", "path": "/", "secure": True, "expires": -1, "name": "VISITOR", "value": "v"},
        {"domain": "www.youtube.com", "path": "/", "secure": False, "expires": 1.9e9, "name": "PREF", "value": "p"},
    ]
    assert worker_script.cookie_lines(cookies) == [
        "# Netscape HTTP Cookie File",
        ".youtube.com\tTRUE\t/\tTRUE\t0\tVISITOR\tv",
        "www.youtube.com\tFALSE\t/\tFALSE\t1900000000\tPREF\tp",
    ]
    flags = {"serializedExperimentFlags": "a=1&html5_generate_content_po_token=true"}
    assert worker_script.content_bound({"WEB_PLAYER_CONTEXT_CONFIGS": {"x": flags, "y": "skip"}})
    assert not worker_script.content_bound({"WEB_PLAYER_CONTEXT_CONFIGS": {"x": {"serializedExperimentFlags": ""}}})
    ok = {"videoDetails": {"videoId": VIDEO_ID, "lengthSeconds": "12"}, "playabilityStatus": {"status": "OK"}}
    assert worker_script.check_player(ok, VIDEO_ID) == (ok["videoDetails"], 12.0)
    for bad in (
        {**ok, "playabilityStatus": {"status": "LOGIN_REQUIRED"}},
        {**ok, "videoDetails": {"videoId": "other", "lengthSeconds": "12"}},
        {**ok, "videoDetails": {"videoId": VIDEO_ID, "lengthSeconds": "0"}},
    ):
        with pytest.raises(RuntimeError):
            worker_script.check_player(bad, VIDEO_ID)
    html = worker_script.watch_html({"A": 1}, {"r": 2}, {"i": 3}, "<body>")
    assert html.startswith('<html><script>ytcfg.set({"A": 1});var ytInitialPlayerResponse = {"r": 2}')
    assert html.endswith(';var ytInitialData = {"i": 3};</script></html><body>')
    command = worker_script.chromium_command("/chrome", 9222, "/profile", "http://warp:1080")
    assert command[:2] == ["/chrome", "--proxy-server=http://warp:1080"] and command[-1] == "about:blank"
    assert "--remote-debugging-port=9222" in command and "--proxy-server" not in " ".join(
        worker_script.chromium_command("/chrome", 9222, "/profile", "")
    )
    args = types.SimpleNamespace(max_bytes=1 << 20, proxy="http://warp:1080", pot_url="http://bgutil:4416")
    opts = worker_script.ytdlp_options(args, {"streamingData": {}}, 720, tmp_path / "c.txt", "UA", tmp_path)
    assert opts["format"].startswith("bv[protocol=sabr][height<=720]") and opts["proxy"] == args.proxy
    assert opts["extractor_args"]["youtubepot-bgutilhttp"] == {"base_url": [args.pot_url]}
    assert opts["http_headers"] == {"User-Agent": "UA"} and opts["outtmpl"] == str(tmp_path / "video.%(ext)s")
