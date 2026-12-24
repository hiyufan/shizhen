"""受限冷却：平台连续拦截服务器后停止请求，到期只放一次试探；单条作品的问题不影响整个平台。"""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from qiuyuantu.convert import bilibili as bilibili_download
from qiuyuantu.parser import base, bilibili, cooldown, douyin, kuaishou, parse_video_id, parse_video_share_url, redbook
from qiuyuantu.parser.base import VideoSource
from qiuyuantu.parser.cooldown import COOLDOWN, THRESHOLD, WINDOW, CoolingDown, guard
from qiuyuantu.parser.errors import ParseError, PlatformBlocked, platform_blocked


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(value=1000.0)
    monkeypatch.setattr(cooldown, "time", SimpleNamespace(monotonic=lambda: now.value))
    return now


@pytest.fixture
def platform(monkeypatch):
    """所有平台请求都由 reply(request) 回答；返回收到的请求地址。"""
    state = SimpleNamespace(calls=[], reply=None)

    def handle(request):
        state.calls.append(str(request.url))
        return state.reply(request)

    def client(**kw):
        kw.pop("timeout", None)
        return httpx.AsyncClient(transport=httpx.MockTransport(handle), **kw)

    for module in (base, bilibili, douyin, kuaishou, redbook):
        monkeypatch.setattr(module, "create_async_client", client)

    monkeypatch.setattr("qiuyuantu.parser.xigua.create_async_client", client)

    async def nothing(*_args):
        return None

    monkeypatch.setattr(bilibili.BiliBili, "_ensure_buvid", nothing)
    monkeypatch.setattr("qiuyuantu.parser._ytdlp_extra", nothing)
    monkeypatch.setattr(douyin.DouYin, "_note_via_browser", nothing)
    monkeypatch.setattr(redbook.RedBook, "_prefer_mobile", False)
    for name in ("XHS", "BILI", "DOUYIN"):
        monkeypatch.delenv(f"PARSE_VIDEO_{name}_COOKIE", raising=False)
    return state


def _fail(error, link="a", source="redbook"):
    with pytest.raises(type(error)), guard(source, link):
        raise error


def _trip(source="redbook"):
    for i in range(THRESHOLD):
        _fail(PlatformBlocked(), f"link{i}", source)


def _refused(source="redbook") -> CoolingDown:
    with pytest.raises(CoolingDown) as exc, guard(source, "new"):
        pytest.fail("冷却中不应该请求平台")
    return exc.value


# --------------------------------------------------------------------------- 状态变化


def test_different_links_blocked_in_a_row_pause_only_that_platform(clock):
    _trip()
    err = _refused()
    assert err.reason == "blocked" and err.retry_after == COOLDOWN
    assert "已暂停请求" in str(err) and f"约 {COOLDOWN // 60} 分钟" in str(err)
    with guard("bilibili", "x"), guard("weibo", "x"):
        pass


def test_one_link_failing_repeatedly_counts_once(clock):
    for _ in range(THRESHOLD * 3):
        _fail(PlatformBlocked(), "same")
    with guard("redbook", "other"):
        pass


@pytest.mark.parametrize("gap", ["success", "time"])
def test_blocks_that_are_not_consecutive_do_not_add_up(clock, gap):
    for i in range(THRESHOLD - 1):
        _fail(PlatformBlocked(), f"link{i}")
    if gap == "success":
        with guard("redbook", "ok"):
            pass
    else:
        clock.value += WINDOW
    _fail(PlatformBlocked(), "last")
    with guard("redbook", "next"):
        pass


def test_only_one_trial_after_cooldown_then_success_recovers(clock):
    _trip()
    clock.value += COOLDOWN - 1
    _refused()
    clock.value += 1
    with guard("redbook", "trial"):
        assert _refused().retry_after == cooldown.TRIAL_WAIT
    with guard("redbook", "a"), guard("redbook", "b"):
        pass


def test_each_blocked_trial_pauses_longer_until_one_succeeds(clock):
    _trip()
    pauses = [_refused().retry_after]
    for _ in range(6):
        clock.value += pauses[-1]
        _fail(TimeoutError(), "inconclusive")  # 没有定论的试探不拉长间隔
        _fail(PlatformBlocked(), "trial")
        pauses.append(_refused().retry_after)
    assert pauses == [300, 450, 675, 1013, 1519, 1800, 1800]

    clock.value += pauses[-1]
    with guard("redbook", "trial"):
        pass
    _trip()
    assert _refused().retry_after == COOLDOWN


@pytest.mark.parametrize("error", [ParseError("deleted"), TimeoutError(), asyncio.CancelledError()])
def test_inconclusive_trial_hands_over_without_reopening(clock, error):
    _trip()
    clock.value += COOLDOWN
    _fail(error, "trial")
    with guard("redbook", "next trial"):
        _refused()


def test_requests_sent_before_the_pause_do_not_change_it(clock):
    slow_ok, slow_blocked = guard("redbook", "slow1"), guard("redbook", "slow2")
    slow_ok.__enter__()
    slow_blocked.__enter__()
    _trip()
    clock.value += COOLDOWN / 2
    slow_ok.__exit__(None, None, None)
    err = PlatformBlocked()
    assert not slow_blocked.__exit__(PlatformBlocked, err, None)
    assert _refused().retry_after == COOLDOWN / 2


def test_xigua_shares_the_douyin_pause(clock):
    _trip("xigua")
    _refused("douyin")


def test_status_in_the_link_is_not_mistaken_for_a_block():
    request = httpx.Request("GET", "https://www.xiaohongshu.com/explore/64034120000429")
    error = httpx.HTTPStatusError("502 for " + str(request.url), request=request, response=httpx.Response(502))
    assert not platform_blocked(error)
    assert not platform_blocked(ParseError("blocked"))


# --------------------------------------------------------------------------- 各平台的真实解析路径

DOUYIN = "https://www.douyin.com/video/{}"
KUAISHOU = "https://www.kuaishou.com/short-video/3xabcdefgh{}"
BILIBILI = "https://www.bilibili.com/video/BV1xx411c7m{}"
REDBOOK = "https://www.xiaohongshu.com/explore/64a0000000000000000000{}?xsec_token=t"


def _text(text, status=200):
    return lambda _request: httpx.Response(status, text=text)


def _json(data):
    return lambda _request: httpx.Response(200, json=data)


def _redirect(url):
    return lambda request: (
        httpx.Response(302, headers={"location": url}) if str(request.url) != url else httpx.Response(200, text="")
    )


def _kuaishou(result):
    return _text("<script>window.INIT_STATE = " + json.dumps({"k": {"result": result, "photo": {}}}) + "</script>")


async def _parse_many(link, count=THRESHOLD):
    reasons = []
    for i in range(count):
        with pytest.raises(ParseError) as exc:
            await parse_video_share_url(link.format(10 + i))
        assert not isinstance(exc.value, CoolingDown)
        reasons.append(exc.value.reason)
    return set(reasons)


@pytest.mark.parametrize(
    ("link", "reply"),
    [
        (REDBOOK, _text("<title>安全限制</title><p>访问频繁 300013</p>")),
        (REDBOOK, _text("<title>安全验证</title>")),
        (REDBOOK, _redirect("https://www.xiaohongshu.com/web-login/captcha")),
        (REDBOOK, _text("", 429)),
        (BILIBILI, _text("", 412)),
        (BILIBILI, _json({"code": -412, "message": "请求被拦截"})),
        (DOUYIN, _text("", 403)),
        (DOUYIN, _text("")),
        (KUAISHOU, _text("<title>安全验证</title>请拖动滑块")),
        (KUAISHOU, _text("", 403)),
    ],
)
async def test_platform_block_stops_requests_until_one_trial(platform, clock, link, reply):
    platform.reply = reply
    assert await _parse_many(link) == {"blocked"}

    platform.calls.clear()
    with pytest.raises(CoolingDown):
        await parse_video_share_url(link.format(90))
    assert not platform.calls

    clock.value += COOLDOWN
    results = await asyncio.gather(
        *(parse_video_share_url(link.format(91 + i)) for i in range(4)), return_exceptions=True
    )
    assert platform.calls and sum(isinstance(r, CoolingDown) for r in results) == 3


def _short_links(**targets):
    """短链跳到给定地址，其余请求一律 403。"""

    def reply(request):
        target = targets.get(request.url.path.strip("/"))
        return httpx.Response(302, headers={"location": target}) if target else httpx.Response(403)

    return reply


NOTE = "64a000000000000000000010"
SAME_WORK = {
    "douyin": [
        "https://www.douyin.com/video/7001?from=a",
        "https://www.douyin.com/video/7001?from=b",
        "https://www.douyin.com/jingxuan?modal_id=7001",
        "https://v.douyin.com/s1/",
        "https://v.douyin.com/s2/",
        "https://www.ixigua.com/7001",
    ],
    "bilibili": [
        "https://www.bilibili.com/video/BV1xx411c7mD?share_source=a",
        "https://www.bilibili.com/video/bv1xx411c7mD/?p=2",
        "https://www.bilibili.com/festival/x?bvid=BV1xx411c7mD",
        "https://b23.tv/s3",
        "https://b23.tv/s4",
    ],
    "kuaishou": [
        "https://www.kuaishou.com/short-video/3xabcdefgh10?from=a",
        "https://c.kuaishou.com/fw/photo/3xabcdefgh10?from=b",
        "https://v.kuaishou.com/s5",
        "https://v.kuaishou.com/s6",
    ],
    "redbook": [
        f"https://www.xiaohongshu.com/explore/{NOTE}?xsec_token=a",
        f"https://www.xiaohongshu.com/discovery/item/{NOTE}?xsec_token=b",
        "http://xhslink.com/s7",
        "http://xhslink.com/s8",
    ],
}


@pytest.mark.parametrize("source", SAME_WORK)
async def test_one_work_shared_in_many_ways_counts_once(platform, clock, source):
    links = SAME_WORK[source]
    platform.reply = _short_links(
        **{
            f"s{i}": SAME_WORK[name][0]
            for name, ids in {"douyin": (1, 2), "bilibili": (3, 4), "kuaishou": (5, 6), "redbook": (7, 8)}.items()
            for i in ids
        }
    )
    for link in links:
        with pytest.raises(ParseError) as exc:
            await parse_video_share_url(link)
        assert exc.value.reason == "blocked" and not isinstance(exc.value, CoolingDown), link
    if source in ("douyin", "bilibili"):
        with pytest.raises(PlatformBlocked):  # 旧的按 ID 接口也算同一个作品
            await parse_video_id(VideoSource(source), "7001" if source == "douyin" else "BV1xx411c7mD")
    assert len(cooldown._gates[source]._blocked) == 1


async def test_works_told_apart_only_by_a_parameter_still_add_up(platform, clock):
    platform.reply = _text("", 403)
    link = "https://www.douyin.com/jingxuan?modal_id=70{}"
    assert await _parse_many(link) == {"blocked"}
    with pytest.raises(CoolingDown):
        await parse_video_share_url(link.format(99))


@pytest.mark.parametrize(
    ("link", "reply", "reason"),
    [
        (REDBOOK, _redirect("https://www.xiaohongshu.com/404"), "deleted"),
        (REDBOOK, _redirect("https://www.xiaohongshu.com/404/sec_Ab12?source=xhs_sec_server"), "restricted"),
        (REDBOOK, _redirect("https://www.xiaohongshu.com/login?redirectPath=x"), "login"),
        # 普通页面的页脚也有「安全」：提示照旧，但不能算平台拦截
        (REDBOOK, _text("<title>小红书</title><footer>网络安全举报</footer>"), "blocked"),
        (REDBOOK, _text("<title>儿童安全座椅测评 - 小红书</title>"), "blocked"),
        (BILIBILI, _json({"code": -404, "message": "啥都木有"}), "deleted"),
        (BILIBILI, _json({"code": -352, "message": "风控校验失败"}), "restricted"),
        (DOUYIN, _json({"aweme_details": None, "filter_list": [{"reason": 8}]}), "restricted"),
        (KUAISHOU, _kuaishou(2), "deleted"),
        (KUAISHOU, _kuaishou(0), "restricted"),
        (KUAISHOU, _text("<title>快手</title><script src='/captcha.js'></script>"), "blocked"),
    ],
)
async def test_single_work_problems_never_pause_the_platform(platform, link, reply, reason):
    platform.reply = reply
    assert await _parse_many(link, THRESHOLD * 2) == {reason}


@pytest.mark.parametrize("link", [REDBOOK, BILIBILI, DOUYIN, KUAISHOU])
async def test_network_failures_never_pause_the_platform(platform, link):
    def reply(request):
        raise httpx.ConnectTimeout("slow", request=request)

    platform.reply = reply
    assert "blocked" not in await _parse_many(link, THRESHOLD * 2)


async def test_partly_refused_douyin_interface_is_not_a_block(platform):
    def reply(request):
        if "slidesinfo" in str(request.url) and "request_source" in str(request.url):
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(403)

    platform.reply = reply
    with pytest.raises(ParseError) as exc:
        await douyin.DouYin()._get_slides_info("1")
    assert exc.value.reason == "timeout" and not platform_blocked(exc.value)


@pytest.mark.parametrize("link", ["https://v.kuaishou.com/abc", "https://v.douyin.com/abc/", "https://b23.tv/abc"])
async def test_refused_short_link_is_not_called_deleted(platform, link):
    platform.reply = _text("", 403)
    with pytest.raises(ParseError) as exc:
        await parse_video_share_url(link)
    assert exc.value.reason == "blocked"


async def test_legacy_id_interface_and_bilibili_download_respect_the_pause(platform, tmp_path):
    _trip("bilibili")
    with pytest.raises(CoolingDown):
        await parse_video_id(VideoSource.BiliBili, "BV1xx411c7mD")
    with pytest.raises(CoolingDown):
        await bilibili_download.download(BILIBILI.format(1), "ba", tmp_path, "x", lambda *_: None)
    assert not platform.calls
