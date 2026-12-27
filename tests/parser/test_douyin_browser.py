"""抖音图文兜底浏览器：轮询到图齐就返回、页面重载不算坏、并发上限与用完即关。不起真浏览器。"""

import asyncio
import contextlib
import os
import signal
import subprocess
import sys
import time

import pytest

from qiuyuantu.parser import douyin
from qiuyuantu.parser.douyin import DouYin, _WarmBrowser
from qiuyuantu.parser.douyin_browser import Context, Page, _command
from qiuyuantu.parser.errors import ParseError


class FakePage:
    def __init__(self, doms=()):
        self.doms = list(doms)
        self.evaluations = 0
        self.closed = False
        self.url = "about:blank"

    async def evaluate(self, _script):
        self.evaluations += 1
        item = self.doms.pop(0) if len(self.doms) > 1 else self.doms[0]
        if isinstance(item, Exception):
            raise item
        return item

    async def navigate(self, url):
        self.url = url

    async def wait_dom(self):
        pass

    async def close(self):
        self.closed = True

    def is_closed(self):
        return self.closed


def _dom(n, total, detail=True):
    return {"images": [f"https://p3/{i}" for i in range(n)], "total": total, "detail": detail}


def test_returns_as_soon_as_all_images_are_there():
    page = FakePage([_dom(0, None), _dom(2, 6), _dom(6, 6)])
    dom = asyncio.run(DouYin._extract_note_dom(page))
    assert len(dom["images"]) == 6
    assert page.evaluations == 3


def test_page_reload_mid_poll_is_not_a_browser_failure():
    reload = Exception("Page.evaluate: Execution context was destroyed, most likely because of a navigation")
    page = FakePage([reload, _dom(1, 1)])
    assert len(asyncio.run(DouYin._extract_note_dom(page))["images"]) == 1


def test_other_evaluate_errors_still_raise():
    page = FakePage([RuntimeError("Target crashed")])
    with pytest.raises(RuntimeError):
        asyncio.run(DouYin._extract_note_dom(page))


def test_aweme_info_without_images_returns_immediately():
    page = FakePage([_dom(0, 0)])
    dom = asyncio.run(DouYin._extract_note_dom(page))
    assert dom["total"] == 0 and page.evaluations == 1


def test_note_not_found_page_gives_up_at_once(monkeypatch):
    """页面只显示「图文不存在」：一轮就给出没有公开的定论，不再重开一次白等 15 秒。"""
    page = FakePage([{**_dom(0, None, detail=False), "gone": True}])
    opened = []

    class Browser:
        @contextlib.asynccontextmanager
        async def page(self):
            opened.append(1)
            yield page

    monkeypatch.setattr(douyin, "_warm_browser", Browser())
    parser = DouYin()
    parser._note = True
    with pytest.raises(ParseError) as exc:
        asyncio.run(parser._note_via_browser("1"))
    assert exc.value.reason == "restricted" and "没有公开给未登录用户" in str(exc.value)
    assert "cookies" not in str(exc.value)
    assert opened == [1] and page.evaluations == 1


class ChallengedPage(Page):
    """按 CDP 真实事件顺序下发主文档，验证页可能在 navigate 返回前就开始重载。"""

    def __init__(self, first, reloaded=None, doms=()):
        super().__init__(None, "target")
        self._main_frame = "main"
        self.bodies = {"first": first, "reload": reloaded}
        self.dom = FakePage(doms or [_dom(1, 1)])
        self.loaded = False

    @property
    def evaluations(self):
        return self.dom.evaluations

    def respond(self, key, url, *, frame="main", status=200):
        data = {"requestId": key, "type": "Document", "frameId": frame, "response": {"url": url, "status": status}}
        self.event("Network.responseReceived", data)
        self.event("Network.loadingFinished", {"requestId": key})

    async def send(self, method, **params):
        if method == "Page.navigate":
            url = params["url"]
            self.respond("redirect", url, status=302)
            self.respond("iframe", "https://example.org/", frame="child")
            self.respond("first", url)
            if self.bodies["reload"] is not None:
                self.respond("reload", url)
            self.event("Page.domContentEventFired", {})
            return {}
        if method == "Runtime.evaluate":
            return {"result": {"value": await self.dom.evaluate(params["expression"])}}
        assert method == "Network.getResponseBody"
        return {"body": self.bodies[params["requestId"]], "base64Encoded": False}

    async def wait_dom(self):
        self.loaded = True
        await super().wait_dom()


async def test_cancelled_page_creation_closes_target_when_its_id_arrives():
    started = asyncio.Event()
    allocated = asyncio.Event()
    closed = []

    class Browser:
        async def call(self, method, **params):
            if method == "Target.createTarget":
                started.set()
                await allocated.wait()
                return {"targetId": "late"}
            assert method == "Target.closeTarget"
            closed.append(params["targetId"])
            return {"success": True}

    task = asyncio.create_task(Context(Browser(), "context", "ua").new_page())
    await started.wait()
    task.cancel()
    allocated.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed == ["late"]


async def test_disconnected_tab_releases_body_reload_and_dom_waiters():
    page = ChallengedPage("")
    page.event(
        "Network.responseReceived",
        {
            "requestId": "pending",
            "type": "Document",
            "frameId": "main",
            "response": {"url": "https://www.douyin.com/note/1", "status": 200},
        },
    )
    first = await page.next_document()
    page.disconnected()
    assert await asyncio.wait_for(first.text(), 1) == ""
    with pytest.raises(ConnectionError):
        await asyncio.wait_for(page.next_document(), 1)
    with pytest.raises(ConnectionError):
        await asyncio.wait_for(page.wait_dom(), 1)


def _note_html(video_id="1", *, live=False, fields=None):
    import json

    image = {"uri": "a/b", "urlList": ["https://p3/a/b~q75.jpeg"], **(fields or {})}
    note = {"awemeId": video_id, "awemeType": 68, "images": [image]}
    if live:
        note["images"][0]["video"] = {"playAddr": [{}, {"src": "https://v3/video/tos/live.mp4"}]}
    payload = "5:" + json.dumps({"aweme": note}, separators=(",", ":"))
    return f"<script>self.__pace_f.push([1,{json.dumps(payload)}])</script>" + "x" * douyin._MIN_NOTE_HTML


def _open_note(monkeypatch, page):
    class Browser:
        @contextlib.asynccontextmanager
        async def page(self):
            yield page

    monkeypatch.setattr(douyin, "_warm_browser", Browser())
    return asyncio.run(asyncio.wait_for(DouYin()._open_note("1", "https://www.douyin.com/note/1", 0), 5))


@pytest.mark.parametrize("middle", ["lost", "loading", "large"])
async def test_multiple_reloads_consume_final_document_without_reopening_page(middle):
    page = ChallengedPage("验证中")
    url = "https://www.douyin.com/note/1"
    page.respond("first", url)
    first = await page.next_document()
    if middle == "loading":
        page.event(
            "Network.responseReceived",
            {
                "type": "Document",
                "frameId": "main",
                "requestId": "middle",
                "response": {"url": url, "status": 200},
            },
        )
    else:
        if middle == "large":
            page.bodies["middle"] = "x" * 72914
        page.respond("middle", url)  # lost 时旧响应体已无法读取
    page.bodies["last"] = _note_html(live=True)
    page.respond("last", url)
    dom = await asyncio.wait_for(douyin._note_from_documents(first, page, "1"), 1)
    assert dom["lives"] == {"b": "https://v3/video/tos/live.mp4"}
    assert not page.reloading


def test_reloaded_html_after_verification_page_is_read_without_waiting_for_render(monkeypatch):
    page = ChallengedPage("<html>验证中</html>", _note_html(live=True))
    dom = _open_note(monkeypatch, page)
    assert dom["from_html"] and dom["images"] == ["https://p3/a/b~q75.jpeg"]
    assert douyin._note_images(dom)[0].live_photo_url == "https://v3/video/tos/live.mp4"
    assert not page.loaded and page.evaluations == 0, "没有再等页面加载，也没有去 DOM 里轮询"


@pytest.mark.parametrize(
    ("fields", "api_result", "render"),
    [
        ({"clipType": "$undefined", "livePhotoType": "$undefined", "video": None}, "filtered", False),
        ({"clipType": "$undefined", "livePhotoType": "$undefined", "video": None}, "pending", True),
        ({"clipType": 2, "livePhotoType": "$undefined", "video": None}, "live", True),
        ({"clipType": 2, "livePhotoType": "$undefined"}, "filtered", True),
        ({"clipType": 5, "livePhotoType": 1, "video": None}, "filtered", True),
    ],
)
async def test_only_confirmed_static_photos_skip_player(monkeypatch, fields, api_result, render):
    url = "https://p3/a/b~q75.jpeg"
    live = "https://v3/video/tos/live.mp4"
    page = ChallengedPage(_note_html(fields=fields), doms=[{**_dom(1, 1), "images": [url], "lives": {"b": live}}])

    # wait_for 在不同 Python 版本中的调度顺序不同，显式控制接口和页面哪个先完成。
    api_handled = asyncio.Event()
    page_read = asyncio.Event()

    @contextlib.asynccontextmanager
    async def open_page():
        if api_result != "pending":
            await api_handled.wait()
        yield page
        page_read.set()

    async def slides(video_id):
        if api_result == "pending":
            await page_read.wait()
        if api_result != "live":
            raise ParseError("login")
        return {"aweme_details": [{"images": [{"url_list": [url], "live_photo_type": 1}]}]}

    parser = DouYin()
    monkeypatch.setattr(douyin._warm_browser, "page", open_page)
    monkeypatch.setattr(douyin, "_browser_available", lambda: True)
    monkeypatch.setattr(douyin.stages, "note_browser", api_handled.set)
    monkeypatch.setattr(douyin, "_configured_cookie", lambda: "")
    monkeypatch.setattr(parser, "_get_slides_info", slides)
    info = await asyncio.wait_for(parser.parse_share_url("https://www.douyin.com/note/1"), 2)
    assert page.evaluations == int(render)
    assert info.images[0].live_photo_url == (live if render else "")
    assert not info.incomplete


@pytest.mark.parametrize("structured", [True, False])
def test_incomplete_html_is_enriched_from_the_same_page(monkeypatch, structured):
    url = "https://v3/video/tos/live.mp4"
    first = {**_dom(1, 1), "images": ["https://p3/a/b~q75.webp"], "lives": None}
    rendered = {**first, "lives": {"b": url}} if structured else {**first, "live": url}
    page = ChallengedPage(_note_html(), doms=[first, rendered])
    dom = _open_note(monkeypatch, page)
    image = douyin._note_images(dom)[0]
    assert image.url == "https://p3/a/b~q75.jpeg" and image.live_photo_url == url
    assert not douyin._unverified_lives(dom)
    assert page.evaluations == 2


def test_note_keeps_html_images_if_live_verification_fails(monkeypatch):
    dom = _open_note(monkeypatch, ChallengedPage(_note_html(), doms=[RuntimeError("Target closed")]))
    assert douyin._note_images(dom)[0].url == "https://p3/a/b~q75.jpeg"
    assert douyin._unverified_lives(dom)


async def test_incomplete_html_uses_full_player_order_and_matches_exact_photo_ids():
    a, ab = "https://p3/a~q75.jpeg", "https://p3/ab~q75.jpeg"
    dom = douyin._dom_from_aweme({"images": [{"uri": "ab"}, {"uri": "a", "urlList": [a]}]})
    rendered = {**_dom(2, 2), "ordered": [ab, a], "lives": {"a": "live-a", "ab": "live-ab"}}
    assert douyin._unverified_lives(dom)
    result = await DouYin._verify_html_lives(FakePage([rendered]), dom)
    assert [(img.url, img.live_photo_url) for img in douyin._note_images(result)] == [(ab, "live-ab"), (a, "live-a")]
    assert not douyin._unverified_lives(result)


def test_verification_page_that_never_reloads_falls_back_to_rendered_page(monkeypatch):
    monkeypatch.setattr(douyin, "_CHALLENGE_RELOAD_WAIT", 0.05)
    page = ChallengedPage("<html>验证中</html>")
    dom = _open_note(monkeypatch, page)
    assert page.loaded and len(dom["images"]) == 1 and not dom.get("from_html")


def test_reloaded_page_without_note_data_falls_back_to_rendered_page(monkeypatch):
    page = ChallengedPage("<html>验证中</html>", "<html>又一张验证页</html>")
    dom = _open_note(monkeypatch, page)
    assert page.loaded and not dom.get("from_html")


def test_full_page_without_note_data_does_not_wait_for_a_reload(monkeypatch):
    # 完整页面里没有这条图文（图文不存在、其实是视频）：不会有重载，别白等
    monkeypatch.setattr(douyin, "_CHALLENGE_RELOAD_WAIT", 60)
    page = ChallengedPage("x" * douyin._MIN_NOTE_HTML)
    dom = _open_note(monkeypatch, page)
    assert page.loaded and not dom.get("from_html")


class FakeContext:
    def __init__(self):
        self.pages = []

    async def new_page(self):
        self.pages.append(FakePage())
        return self.pages[-1]


@pytest.fixture
def pool(monkeypatch):
    wb = _WarmBrowser(2)
    ctx = FakeContext()

    async def ensure():
        return ctx

    monkeypatch.setattr(wb, "_ensure_context", ensure)
    return wb, ctx


def test_at_most_two_pages_at_once_and_each_closed_after_use(pool):
    wb, ctx = pool
    active, peak = 0, 0

    async def use():
        nonlocal active, peak
        async with wb.page():
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1

    async def run():
        await asyncio.gather(*(use() for _ in range(5)))

    asyncio.run(run())
    assert peak == 2, "同时最多两个页面"
    # 停在抖音页面上会一直烧 CPU、切空白页内存又不还，所以用完就关
    assert len(ctx.pages) == 5 and all(p.closed for p in ctx.pages)


def test_failed_page_is_closed_and_error_propagates(pool):
    wb, ctx = pool

    async def run():
        with pytest.raises(TimeoutError):
            async with wb.page():
                raise TimeoutError("goto timed out")

    asyncio.run(run())
    assert ctx.pages[0].closed


@pytest.mark.parametrize("stall", ["renew", "page"])
async def test_quality_timeout_closes_page_and_keeps_first_live_photo(pool, monkeypatch, stall):
    browser, ctx = pool
    parser = DouYin()
    small = "https://p3/a/b~tplv-dy-aweme-images-v2:1440:1922:q75.jpeg"
    live = "https://v3/video/tos/live.mp4"

    async def renew():
        if stall == "renew":
            async with browser.page():
                await asyncio.Event().wait()
        return True

    async def open_note(video_id, page_url, attempt):
        if attempt:
            async with browser.page():
                await asyncio.Event().wait()
        return {"images": [small], "lives": {"b": live}}

    monkeypatch.setattr(douyin, "_warm_browser", browser)
    monkeypatch.setattr(douyin, "_QUALITY_WAIT", 0.05)
    monkeypatch.setattr(browser, "renew_context", renew)
    monkeypatch.setattr(parser, "_open_note", open_note)
    info = await asyncio.wait_for(parser._note_via_browser("1"), 1)
    assert [(img.url, img.live_photo_url) for img in info.images] == [(small, live)]
    assert len(ctx.pages) == 1 and ctx.pages[0].closed and not browser._active


@pytest.mark.parametrize("required", [set(), {"a"}])
async def test_missing_headless_shell_only_warns_for_known_live_photos(monkeypatch, required):
    launches = 0

    async def missing_shell():
        nonlocal launches
        launches += 1
        raise FileNotFoundError("chrome-headless-shell")

    monkeypatch.setattr(douyin.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(douyin.Browser, "launch", missing_shell)
    monkeypatch.setattr(douyin, "_warm_browser", _WarmBrowser(1))
    info = douyin.VideoInfo(video_url="", cover_url="", images=[douyin.ImgInfo(url="https://p3/a.jpeg")])
    await DouYin()._fill_missing_lives(info, "1", None, required)
    assert launches == 1
    assert info.incomplete is bool(required)
    assert bool(info.notice) is bool(required)


@pytest.mark.parametrize("cancel", [False, True])
async def test_live_check_only_keeps_an_open_page_warm_after_timeout(pool, monkeypatch, cancel):
    monkeypatch.setattr(douyin, "_browser_available", lambda: True)
    browser, ctx = pool
    monkeypatch.setattr(douyin, "_warm_browser", browser)
    monkeypatch.setattr(douyin, "_LIVE_FILL_WAIT", 0.05)
    parser = DouYin()
    started = asyncio.Event()
    release = asyncio.Event()
    checks = []

    async def open_note(video_id, page_url, attempt):
        checks.append(asyncio.current_task())
        if len(checks) == 2:
            started.set()
        async with browser.page():
            await release.wait()
        return {}  # 正常会重试一次，已超时的补全应在此结束。

    monkeypatch.setattr(parser, "_open_note", open_note)
    infos = [douyin.VideoInfo(title="", video_url="", cover_url="") for _ in range(2)]
    async with browser.page():  # 只剩一个空位，两个补全任务一个在跑、一个在排队
        requests = [
            asyncio.create_task(parser._fill_missing_lives(info, str(i), None, set())) for i, info in enumerate(infos)
        ]
        await started.wait()
        if cancel:
            for request in requests:
                request.cancel()
        await asyncio.gather(*requests, return_exceptions=cancel)
        if not cancel:
            assert all(info.incomplete for info in infos)
            assert checks[0] in douyin._background
        release.set()
        await asyncio.gather(*checks, return_exceptions=True)
    assert len(ctx.pages) == 2 and all(page.closed for page in ctx.pages)
    assert not douyin._background


async def test_distinct_empty_notes_recycle_browser_once_within_existing_attempts(monkeypatch):
    browser = _WarmBrowser(2)
    monkeypatch.setattr(douyin, "_warm_browser", browser)
    parser = DouYin()
    parser._note = True
    calls = []
    closed = []

    async def close():
        closed.append(len(calls))

    async def open_note(video_id, page_url, attempt):
        calls.append((video_id, attempt))
        if closed and video_id == "2":
            return _dom(1, 1)
        return _dom(0, None, detail=False)

    monkeypatch.setattr(browser, "_close_all", close)
    monkeypatch.setattr(parser, "_open_note", open_note)
    assert await parser._note_via_browser("1") is None
    assert not closed
    info = await parser._note_via_browser("2")
    assert len(info.images) == 1 and closed == [3]
    assert calls == [("1", 0), ("1", 1), ("2", 0), ("2", 1)]
    for video_id in ("3", "4"):
        assert await parser._note_via_browser(video_id) is None
    assert closed == [3]


async def test_busy_browser_and_successful_note_interrupt_recycling(pool, monkeypatch):
    browser, _ = pool
    empty = _dom(0, None, detail=False)

    async def unexpected_close():
        pytest.fail("另有页面在用或中间成功过，不应关闭浏览器")

    monkeypatch.setattr(browser, "_close_all", unexpected_close)
    await browser.observe_note("1", empty)
    async with browser.page():
        await browser.observe_note("2", empty)
    await browser.observe_note("3", _dom(1, 1))
    await browser.observe_note("4", empty)


def _group_alive(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    # 孤儿进程可能还没被 1 号进程回收，僵尸不算活着
    states = subprocess.run(["ps", "-eo", "pgid=,stat="], capture_output=True, text=True, check=True).stdout
    return any(int(g) == pgid and not s.startswith("Z") for g, s in map(str.split, states.splitlines()))


@pytest.mark.skipif(os.name != "posix", reason="守护进程依赖 POSIX 进程组")
def test_browser_and_profile_are_removed_when_the_parent_is_killed(tmp_path):
    """主进程被 SIGKILL 时没有清理机会，浏览器和临时目录也不能留下。用脚本代替真浏览器。"""
    profile = tmp_path / "profile with space"
    profile.mkdir()
    browser = tmp_path / "browser"
    browser.write_text("#!/bin/sh\nsleep 60 &\nwait\n")
    browser.chmod(0o755)
    launcher = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, start_new_session=True)\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    parent = subprocess.Popen(
        [sys.executable, "-c", launcher, *_command(browser, str(profile))], stdout=subprocess.PIPE, text=True
    )
    pgid = int(parent.stdout.readline())
    try:
        time.sleep(0.3)
        assert _group_alive(pgid) and profile.exists()
        parent.kill()
        parent.wait()
        deadline = time.monotonic() + 10
        while (_group_alive(pgid) or profile.exists()) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not _group_alive(pgid) and not profile.exists()
    finally:
        parent.kill()
        parent.stdout.close()
        with contextlib.suppress(ProcessLookupError):
            os.killpg(pgid, signal.SIGKILL)


def test_default_pool_size_from_env():
    assert douyin._BROWSER_PAGES >= 1
