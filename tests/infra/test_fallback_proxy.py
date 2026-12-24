"""YouTube 抽查「确认不是机器人」时换备用出口（WARP）重试，直链也走同一个出口。"""

import asyncio

import pytest

from qiuyuantu import utils
from qiuyuantu.convert import fallback_exit, net
from qiuyuantu.parser import ytdlp

BOT = "ERROR: [youtube] abc: Sign in to confirm you’re not a bot. Use --cookies-from-browser"


@pytest.fixture
def warp(monkeypatch):
    monkeypatch.setenv("PARSE_VIDEO_FALLBACK_PROXY", "http://warp:1080")
    monkeypatch.setattr(net, "_FALLBACK_URLS", {})


@pytest.mark.parametrize(
    ("msg", "configured", "expected"),
    [
        (BOT, True, True),
        ("Sign in to confirm your age", True, False),  # 年龄限制换出口也没用
        (BOT, False, False),
    ],
)
def test_wants_fallback(monkeypatch, msg, configured, expected):
    if configured:
        monkeypatch.setenv("PARSE_VIDEO_FALLBACK_PROXY", "http://warp:1080")
    else:
        monkeypatch.delenv("PARSE_VIDEO_FALLBACK_PROXY", raising=False)
    assert utils.wants_fallback(RuntimeError(msg)) is expected


def test_parse_retries_through_fallback_and_remembers_urls(warp, monkeypatch):
    calls = []

    def extract(url, proxy=None):
        calls.append(proxy)
        if proxy is None:
            raise RuntimeError(BOT)
        return {
            "title": "t",
            "duration": 3,
            "formats": [
                {
                    "url": "https://rr1.googlevideo.com/a",
                    "vcodec": "avc1",
                    "acodec": "mp4a",
                    "ext": "mp4",
                    "height": 360,
                }
            ],
        }

    monkeypatch.setattr(ytdlp.YtDlp, "_extract", staticmethod(extract))
    info = asyncio.run(ytdlp.YtDlp().parse_share_url("https://www.youtube.com/watch?v=abc"))
    assert calls == [None, "http://warp:1080"]
    assert info.video_url == "https://rr1.googlevideo.com/a"
    assert net.proxy_for_url(info.video_url) == "http://warp:1080"
    assert net.proxy_for_url("https://www.youtube.com/watch?v=abc") == "http://warp:1080"
    assert net.proxy_for_url("https://rr1.googlevideo.com/other") != "http://warp:1080"


def test_other_errors_are_not_retried(warp, monkeypatch):
    calls = []

    def extract(url, proxy=None):
        calls.append(proxy)
        raise RuntimeError("Video unavailable")

    monkeypatch.setattr(ytdlp.YtDlp, "_extract", staticmethod(extract))
    with pytest.raises(RuntimeError):
        asyncio.run(ytdlp.YtDlp().parse_share_url("https://www.youtube.com/watch?v=abc"))
    assert calls == [None]


def test_fallback_proxy_host_is_trusted_by_ssrf_guard(warp):
    assert "warp" in net._trusted_hosts()


def _formats():
    return {
        "title": "t",
        "duration": 3,
        "formats": [
            {"url": "https://rr1.googlevideo.com/a", "vcodec": "avc1", "acodec": "mp4a", "ext": "mp4", "height": 360}
        ],
    }


def _parse_many(count, url="https://www.youtube.com/watch?v=abc"):
    async def run():
        for _ in range(count):
            await ytdlp.YtDlp().parse_share_url(url)

    asyncio.run(run())


@pytest.mark.parametrize("fallback_error", [BOT, "HTTP Error 403: Forbidden"])
def test_youtube_does_not_submit_again_after_fallback_rejection(warp, monkeypatch, fallback_error):
    calls = []

    def extract(url, proxy=None):
        calls.append(proxy)
        raise RuntimeError(fallback_error if proxy else BOT)

    async def renew(seen):
        pytest.fail("备用解析已被拒绝，不应再换出口重试")

    monkeypatch.setattr(ytdlp.YtDlp, "_extract", staticmethod(extract))
    monkeypatch.setattr(fallback_exit, "renew", renew)
    with pytest.raises(RuntimeError):
        _parse_many(1)
    assert calls == [None, "http://warp:1080"]


def test_repeated_bot_checks_skip_direct_until_probe_window(warp, monkeypatch):
    calls, direct_blocked = [], [True]

    def extract(url, proxy=None):
        calls.append(proxy)
        if proxy is None and direct_blocked[0]:
            raise RuntimeError(BOT)
        return _formats()

    monkeypatch.setattr(ytdlp.YtDlp, "_extract", staticmethod(extract))
    _parse_many(3)
    assert calls == [None, "http://warp:1080", None, "http://warp:1080", "http://warp:1080"]
    # 到期后放一次直连试探；默认出口恢复就不再绕路。
    calls.clear()
    direct_blocked[0] = False
    ytdlp._direct.until = 0
    _parse_many(2)
    assert calls == [None, None]


@pytest.mark.parametrize("skipping", [True, False])
def test_failing_fallback_retries_direct_next_time(warp, monkeypatch, skipping):
    calls = []

    def extract(url, proxy=None):
        calls.append(proxy)
        if proxy is None:
            raise RuntimeError(BOT)
        raise RuntimeError("Connection reset by peer")

    monkeypatch.setattr(ytdlp.YtDlp, "_extract", staticmethod(extract))
    ytdlp._direct.blocked()
    if skipping:
        ytdlp._direct.blocked()
    with pytest.raises(RuntimeError):
        _parse_many(1)
    assert calls == (["http://warp:1080"] if skipping else [None, "http://warp:1080"])
    assert not ytdlp._direct.skipping()


def test_breaker_waits_longer_each_time_direct_is_still_refused(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(ytdlp.time, "monotonic", lambda: now[0])
    breaker = ytdlp._DirectBreaker()
    breaker.blocked()
    waits = []
    for _ in range(8):
        breaker.blocked()
        breaker.blocked()  # 同时失败的另一个请求不能把时长再翻一倍
        waits.append(breaker.until - now[0])
        now[0] = breaker.until
    assert waits == [600, 1200, 2400, 4800, 9600, 19200, 21600, 21600]
    # 单个视频解析失败照旧跳过，但不继续加长；恢复后从头算
    breaker.reset()
    for _ in range(3):
        breaker.blocked(refused=False)
        now[0] = max(now[0], breaker.until)
    assert breaker.pause == 600


def test_breaker_only_applies_to_youtube(warp, monkeypatch):
    calls = []

    def extract(url, proxy=None):
        calls.append(proxy)
        return _formats()

    monkeypatch.setattr(ytdlp.YtDlp, "_extract", staticmethod(extract))
    ytdlp._direct.blocked()
    ytdlp._direct.blocked()
    _parse_many(1, "https://vimeo.com/123")
    assert calls == [None]
