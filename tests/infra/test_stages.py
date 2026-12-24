"""解析失败记在哪一步：短链、中继、接口、浏览器；日志里不带链接参数和凭证。不碰外网。"""

import asyncio
import base64
import json
import logging

import httpx
import pytest

from qiuyuantu import parser as parsers
from qiuyuantu import stages, utils
from qiuyuantu.convert import net, relay
from qiuyuantu.parser.douyin import DouYin
from qiuyuantu.parser.errors import ParseError
from qiuyuantu.web import parse as web_parse

THREADS_SHARE = "https://www.threads.com/share/_qnW5t1Du?xmt=secret-value"
THREADS_POST = "https://www.threads.com/@someone/post/Dfbw28jkon0"
DOUYIN_SHARE = "https://v.douyin.com/abcdefg/"


@pytest.fixture
def direct(monkeypatch):
    """直连的请求交给 handler，保留真实的请求钩子。"""

    async def safe(_url):
        return True

    monkeypatch.setattr(net, "is_safe_url_async", safe)

    def install(handler):
        def client(**kwargs):
            kwargs.pop("proxy", None)
            hooks = {"request": [net._ssrf_request_hook]}
            return httpx.AsyncClient(transport=httpx.MockTransport(handler), event_hooks=hooks, **kwargs)

        monkeypatch.setattr(net, "safe_client", client)

    return install


@pytest.fixture
def relayed(monkeypatch):
    """国内平台走中继；handler 扮演中继。"""

    def install(handler):
        transport = relay.RelayTransport("https://edge.example.com/relay", "relay-secret")
        transport._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(relay, "enabled", lambda: True)
        monkeypatch.setattr(relay, "shared_transport", lambda: transport)

    return install


async def _failure(url: str) -> str:
    with pytest.raises(ParseError) as err:
        await parsers.parse_video_share_url(url)
    return stages.describe(err.value)


def _raise(exc_type):
    def handler(request):
        raise exc_type("secret-value", request=request)

    return handler


@pytest.mark.parametrize("url,stage", [(THREADS_SHARE, "shortlink"), (THREADS_POST, "api")])
async def test_direct_timeout_names_the_request_that_failed(direct, url, stage):
    direct(_raise(httpx.ReadTimeout))
    assert await _failure(url) == f"stage={stage} error=ReadTimeout"


async def test_short_link_without_a_target_is_a_short_link_failure(direct):
    direct(lambda request: httpx.Response(200))
    assert await _failure(THREADS_SHARE) == "stage=shortlink error=ParseError"


async def test_page_failure_after_the_redirect_is_not_blamed_on_the_short_link(direct):
    def handler(request):
        if request.url.path.startswith("/share/"):
            return httpx.Response(302, headers={"location": THREADS_POST})
        return httpx.Response(429)

    direct(handler)
    assert await _failure(THREADS_SHARE) == "stage=api error=HTTPStatusError http=429"


async def test_unsupported_link_fails_before_any_request(direct):
    direct(_raise(httpx.ReadTimeout))
    assert await _failure("https://www.douyin.com/user/someone") == "stage=none error=ParseError"


def _target_unreachable(request):
    return httpx.Response(200, headers={"x-relay-status": "599", "x-relay-error": "secret-value"})


@pytest.mark.parametrize(
    "handler,expected",
    [
        (_raise(httpx.ConnectTimeout), "stage=relay detail=connect error=ConnectTimeout"),
        (_raise(httpx.RemoteProtocolError), "stage=relay detail=broken error=RemoteProtocolError"),
        (lambda request: httpx.Response(502, text="secret-value"), "stage=relay detail=http_502 error=TransportError"),
        (_target_unreachable, "stage=relay detail=target error=ConnectError"),
        # 中继要等平台回完才回，读超时分不出是谁慢：留在短链这一步，注明经过中继
        (_raise(httpx.ReadTimeout), "stage=shortlink via=relay error=ReadTimeout"),
    ],
)
async def test_relay_failures_are_told_apart_from_the_platform(relayed, handler, expected):
    relayed(handler)
    assert await _failure(DOUYIN_SHARE) == expected


def _filtered_note(request):
    """中继：短链跳到图文，接口说这条不给匿名数据。"""
    if "v.douyin.com" in str(request.url):
        status, pairs, body = "302", [["location", "https://www.iesdouyin.com/share/note/7424432820954598707/"]], {}
    else:
        status, pairs, body = "200", [], {"aweme_details": None, "filter_list": [{"reason": 8}]}
    headers = {"x-relay-status": status, "x-relay-headers": base64.b64encode(json.dumps(pairs).encode()).decode()}
    return httpx.Response(200, json=body, headers=headers)


@pytest.mark.parametrize("available,stage", [(True, "browser"), (False, "api")])
async def test_browser_without_a_result_is_a_browser_failure(relayed, monkeypatch, available, stage):
    async def nothing(self, video_id):
        return None

    relayed(_filtered_note)
    monkeypatch.setattr(DouYin, "_render_note", nothing)
    monkeypatch.setattr("qiuyuantu.parser.douyin._browser_available", lambda: available)
    assert (await _failure(DOUYIN_SHARE)).startswith(f"stage={stage} ")


@pytest.mark.parametrize(
    "reply,expected",
    [
        (_raise(httpx.ConnectError), "stage=relay detail=connect error=ConnectError"),
        (_raise(httpx.ReadTimeout), "stage=api via=relay error=ReadTimeout"),
    ],
)
async def test_interface_failure_after_the_short_link_keeps_its_cause(relayed, reply, expected):
    def handler(request):
        return _video_redirect() if "v.douyin.com" in str(request.url) else reply(request)

    relayed(handler)
    assert await _failure(DOUYIN_SHARE) == expected


def _video_redirect():
    pairs = [["location", "https://www.iesdouyin.com/share/video/7424432820954598707/"]]
    encoded = base64.b64encode(json.dumps(pairs).encode()).decode()
    return httpx.Response(200, headers={"x-relay-status": "302", "x-relay-headers": encoded})


async def test_browser_warming_up_in_parallel_is_not_blamed_for_a_slow_interface(relayed, monkeypatch):
    started = asyncio.Event()

    async def hang(self, video_id):
        started.set()
        await asyncio.sleep(60)

    async def handler(request):
        if "v.douyin.com" not in str(request.url):
            await asyncio.sleep(60)
        return _filtered_note(request)

    relayed(handler)
    monkeypatch.setattr(DouYin, "_render_note", hang)
    monkeypatch.setattr("qiuyuantu.parser.douyin._browser_available", lambda: True)
    with pytest.raises(asyncio.TimeoutError) as err:
        await asyncio.wait_for(parsers.parse_video_share_url(DOUYIN_SHARE), 0.2)
    assert started.is_set()
    assert stages.describe(err.value) == "stage=api via=relay error=TimeoutError"


async def test_overall_deadline_keeps_the_step_that_was_running(relayed, monkeypatch):
    async def hang(self, video_id):
        await asyncio.sleep(60)

    relayed(_filtered_note)
    monkeypatch.setattr(DouYin, "_render_note", hang)
    monkeypatch.setattr("qiuyuantu.parser.douyin._browser_available", lambda: True)
    with pytest.raises(asyncio.TimeoutError) as err:
        await asyncio.wait_for(parsers.parse_video_share_url(DOUYIN_SHARE), 0.2)
    assert stages.describe(err.value) == "stage=browser error=TimeoutError"


async def test_concurrent_parses_do_not_share_a_stage(direct):
    async def slow(request):
        await asyncio.sleep(0.02 if request.url.path.startswith("/share/") else 0)
        raise httpx.ReadTimeout("", request=request)

    direct(slow)
    first, second = await asyncio.gather(_failure(THREADS_SHARE), _failure(THREADS_POST))
    assert first.startswith("stage=shortlink ") and second.startswith("stage=api ")


async def test_user_failure_logs_the_stage_without_link_parameters(direct, caplog):
    direct(_raise(httpx.ReadTimeout))
    with caplog.at_level(logging.INFO):
        result = await web_parse._extract(THREADS_SHARE)
    line = "解析失败阶段 url=https://www.threads.com/share/_qnW5t1Du reason=timeout stage=shortlink error=ReadTimeout"
    assert line in caplog.text and "secret-value" not in caplog.text
    assert set(result) == {"code", "msg", "reason"}  # 阶段只进日志，不给页面


async def test_unclassified_traceback_hides_link_parameters(monkeypatch, caplog):
    async def broken(source, url):
        raise RuntimeError(f"odd reply for url '{url}'")

    monkeypatch.setattr(parsers, "_run_parser", broken)
    link = "https://www.xiaohongshu.com/explore/1?xsec_token=secret-value"
    with caplog.at_level(logging.WARNING), pytest.raises(ParseError):
        await parsers.parse_video_share_url(link)
    assert "RuntimeError: odd reply for url 'https://www.xiaohongshu.com/explore/1'" in caplog.text
    assert "secret-value" not in caplog.text


@pytest.mark.parametrize(
    "text,expected",
    [
        ("看 https://a.example/x?token=1&b=2#frag 这里", "看 https://a.example/x 这里"),
        ("for url 'https://a.example/x?token=1'", "for url 'https://a.example/x'"),
        ("https://a.example/x#key=1", "https://a.example/x"),
        ("https://a.example/x 没有参数?", "https://a.example/x 没有参数?"),
    ],
)
def test_redact_urls(text, expected):
    assert utils.redact_urls(text) == expected


def test_success_leaves_no_trace_behind():
    async def run():
        with stages.tracing():
            stages.note_api()
        stages.note_api()  # 解析之外的请求不记
        return stages.describe(ParseError("timeout"))

    assert asyncio.run(run()) == "stage=none error=ParseError"
