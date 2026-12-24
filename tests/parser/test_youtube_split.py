"""没有合一直链时接受分轨，以及下载复用解析结果。"""

import copy

import httpx
import pytest

from qiuyuantu.convert import fetch, net, youtube_info
from qiuyuantu.convert import youtube_native as native
from qiuyuantu.parser import ytdlp
from qiuyuantu.parser.ytdlp import YtDlp

VIDEO_ID = "YE7VzlLtp-4"
PAGE = f"https://www.youtube.com/watch?v={VIDEO_ID}"
WARP = "http://warp:1080"
BOT = "Sign in to confirm you’re not a bot"


def _track(name, height, **extra):
    base = {"format_id": name, "url": f"https://rr1.googlevideo.com/{name}", "ext": "mp4", "protocol": "https"}
    return base | {"height": height, "width": height * 16 // 9, "vcodec": "avc1.64", "acodec": "none"} | extra


SPLIT = {
    "id": VIDEO_ID,
    "title": "t",
    "duration": 3,
    # yt-dlp 处理后的结果，顶层带着自选合并档的清晰度
    "height": 1080,
    "width": 1920,
    "fps": 30,
    "tbr": 9000,
    "webpage_url": PAGE,
    "extractor_key": "Youtube",
    "automatic_captions": {"en": [{"url": "https://example.com"}]},
    "formats": [_track("low", 360), _track("high", 1080), _track("audio", 0, vcodec="none", acodec="mp4a", ext="m4a")],
}


@pytest.fixture
def media(monkeypatch):
    """假的媒体服务器：返回 (请求过的地址, 出口)，status 可改。"""
    state = {"status": 206, "reads": []}

    async def body():
        yield b"x" * 1024

    def respond(request):
        return httpx.Response(state["status"], content=body(), headers={"content-type": "video/mp4"})

    def client(*, for_url, **_kw):
        state["reads"].append((for_url, net.proxy_for_url(for_url)))
        return httpx.AsyncClient(transport=httpx.MockTransport(respond))

    monkeypatch.setattr(native.net, "safe_client", client)
    monkeypatch.setattr(native, "enabled", lambda: True)
    monkeypatch.setattr(net, "_FALLBACK_URLS", {})
    monkeypatch.setenv("PARSE_VIDEO_FALLBACK_PROXY", WARP)
    for name in ("PARSE_VIDEO_PROXY_YOUTUBE", "PARSE_VIDEO_PROXY"):
        monkeypatch.delenv(name, raising=False)

    async def no_native(*_a, **_kw):
        raise RuntimeError("no native")

    monkeypatch.setattr(native, "parse", no_native)
    return state


@pytest.mark.parametrize("native_enabled", [True, False])
async def test_readable_split_tracks_do_not_trigger_fallback(media, monkeypatch, native_enabled):
    monkeypatch.setattr(native, "enabled", lambda: native_enabled)
    calls = []

    def extract(_url, proxy=None):
        calls.append(proxy)
        return copy.deepcopy(SPLIT)

    monkeypatch.setattr(YtDlp, "_extract", staticmethod(extract))
    with native.fresh() as checked:
        info = await YtDlp().parse_share_url(PAGE)
    assert calls == [None] and ytdlp._direct.failures == 0
    assert info.video_url == "" and [f.label for f in info.formats] == ["1080p", "360p", "仅音频"]
    assert media["reads"] == [("https://rr1.googlevideo.com/high", None)]
    assert info.video_url in checked  # 自检不再重复读


async def test_split_track_from_fallback_is_read_through_the_same_exit(media, monkeypatch):
    def extract(_url, proxy=None):
        if not proxy:
            raise RuntimeError(BOT)
        return copy.deepcopy(SPLIT)

    monkeypatch.setattr(YtDlp, "_extract", staticmethod(extract))
    await YtDlp().parse_share_url(PAGE)
    assert media["reads"] == [("https://rr1.googlevideo.com/high", WARP)]
    assert youtube_info.recall(PAGE, WARP) and not youtube_info.recall(PAGE, None)


async def test_unreadable_split_tracks_still_try_the_fallback_exit(media, monkeypatch):
    calls = []

    def extract(_url, proxy=None):
        calls.append(proxy)
        return copy.deepcopy(SPLIT)

    media["status"] = 403
    monkeypatch.setattr(YtDlp, "_extract", staticmethod(extract))
    with pytest.raises(httpx.HTTPStatusError):
        await YtDlp().parse_share_url(PAGE)
    assert calls == [None, WARP] and not youtube_info.recall(PAGE, WARP)


def test_remembered_info_expires_and_is_not_shared_by_reference(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(youtube_info.time, "monotonic", lambda: now[0])
    youtube_info.remember(PAGE, SPLIT, None)
    first = youtube_info.recall(f"https://youtu.be/{VIDEO_ID}", "")
    assert "automatic_captions" not in first
    first["formats"].clear()
    assert youtube_info.recall(PAGE, None)["formats"]
    now[0] = youtube_info._TTL
    assert youtube_info.recall(PAGE, None) is None


@pytest.fixture
def download(monkeypatch, tmp_path):
    monkeypatch.delenv("PARSE_VIDEO_PROXY_YOUTUBE", raising=False)
    monkeypatch.delenv("PARSE_VIDEO_PROXY", raising=False)
    monkeypatch.setattr(net, "_FALLBACK_URLS", {})
    runs = []

    def start(error=None, cancelled=False):
        def run(_opts, _url, out_dir, stem, *, parsed=None):
            runs.append(bool(parsed))
            if parsed and error:
                raise error
            path = out_dir / f"{stem}.mp4"
            path.write_bytes(b"media")
            return {"requested_downloads": [{"filepath": str(path)}]}

        monkeypatch.setattr(fetch, "_ytdlp_run", run)
        youtube_info.remember(PAGE, SPLIT, None)
        return fetch.ytdlp_download(PAGE, "b", tmp_path, "v", report=lambda *_: None, cancelled=lambda: cancelled)

    return start, runs


def test_download_reuses_parsed_formats(download):
    start, runs = download
    assert start().read_bytes() == b"media" and runs == [True]


def test_stale_formats_are_extracted_again(download):
    start, runs = download
    assert start(RuntimeError("HTTP Error 403: Forbidden")).is_file()
    assert runs == [True, False] and youtube_info.recall(PAGE, None) is None


@pytest.mark.parametrize("error,cancelled", [(fetch.TooLarge("太大"), False), (RuntimeError("cancelled"), True)])
def test_size_limit_and_cancel_do_not_extract_again(download, error, cancelled):
    start, runs = download
    with pytest.raises(type(error)):
        start(error, cancelled)
    assert runs == [True]
