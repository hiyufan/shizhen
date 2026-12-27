"""边缘中继的 httpx transport：回程压缩的解码、边缘取图地址。不碰外网。"""

import asyncio
import base64
import gzip
import hashlib
import hmac
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from qiuyuantu.convert import relay

PAGE = "<html>" + "小红书笔记 " * 2000 + "</html>"


def _transport(handler) -> relay.RelayTransport:
    tr = relay.RelayTransport("https://edge.example.com/relay", "tok")
    tr._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return tr


def _relay_reply(body: bytes, **extra: str) -> httpx.Response:
    pairs = [["content-type", "text/html; charset=utf-8"]]
    headers = {"x-relay-status": "200", "x-relay-headers": base64.b64encode(json.dumps(pairs).encode()).decode()}
    return httpx.Response(200, content=body, headers={**headers, **extra})


async def _get(tr: relay.RelayTransport) -> httpx.Response:
    async with httpx.AsyncClient(transport=tr) as client:
        return await client.get("https://www.xiaohongshu.com/explore/1")


async def test_asks_for_gzip_and_decodes_it():
    seen = {}

    def handler(request):
        seen.update(request.headers)
        return _relay_reply(gzip.compress(PAGE.encode()), **{"x-relay-encoding": "gzip"})

    resp = await _get(_transport(handler))
    assert seen["x-relay-accept"] == "gzip"
    assert resp.text == PAGE and resp.headers["content-type"].startswith("text/html")


async def test_old_relay_without_compression_still_works():
    resp = await _get(_transport(lambda request: _relay_reply(PAGE.encode())))
    assert resp.text == PAGE


@pytest.mark.parametrize("cancel", [False, True])
async def test_slow_probe_does_not_block_other_platforms(monkeypatch, cancel):
    now = 1000
    monkeypatch.setattr(relay, "time", SimpleNamespace(monotonic=lambda: now, time=lambda: now))
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def handler(request):
        calls.append(request.method)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "Thu, 01 Jan 1970 00:17:10 GMT"})
        if len(calls) == 2:
            started.set()
            await release.wait()
        return _relay_reply(b"ok")

    tr = _transport(handler)
    url = "https://v.douyin.com/abc/"
    async with httpx.AsyncClient(transport=tr) as client:
        with pytest.raises(relay.RelayRateLimited) as err:
            await client.post(url)
        assert err.value.retry_after == 30
        await tr.ping()
        now += 29
        with pytest.raises(relay.RelayRateLimited) as err:
            await client.get(url)
        assert err.value.retry_after == 1 and not err.value.first and len(calls) == 1
        now += 1
        trial = asyncio.create_task(client.get(url))
        await asyncio.wait_for(started.wait(), 1)
        # 首个试探还没回来，另一个请求也能试探。
        assert (await asyncio.wait_for(client.get(url), 1)).text == "ok" and len(calls) == 3
        if cancel:
            trial.cancel()
            with pytest.raises(asyncio.CancelledError):
                await trial
        else:
            release.set()
            assert (await trial).text == "ok"
        assert (await client.get(url)).text == "ok" and len(calls) == 4


@pytest.mark.parametrize("limited", [True, False])
async def test_recovery_limits_bursts_and_rechecks_cooldown_before_sending(limited):
    started, release = asyncio.Event(), asyncio.Event()
    sent = 0

    async def handler(request):
        nonlocal sent
        sent += 1
        if sent == 2:
            started.set()
        await release.wait()
        return httpx.Response(429) if limited else _relay_reply(b"ok")

    tr = _transport(handler)
    tr._resume_at = relay.time.monotonic() - 1
    async with httpx.AsyncClient(transport=tr) as client:
        tasks = [asyncio.create_task(client.get(f"https://www.bilibili.com/{i}")) for i in range(51)]
        await asyncio.wait_for(started.wait(), 1)
        initial = sent
        release.set()
        results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2)
    assert initial == 2
    if limited:
        assert sent == 2 and all(isinstance(r, relay.RelayRateLimited) for r in results)
    else:
        assert sent == 51 and all(r.text == "ok" for r in results)


async def test_recovery_queue_respects_pool_timeout_and_reuses_cancelled_slot():
    started, release = asyncio.Event(), asyncio.Event()
    sent = 0

    async def handler(request):
        nonlocal sent
        sent += 1
        if sent == 2:
            started.set()
        if sent <= 2:
            await release.wait()
        return _relay_reply(b"ok")

    tr = _transport(handler)
    tr._resume_at = relay.time.monotonic() - 1
    url = "https://www.bilibili.com/slow"
    async with httpx.AsyncClient(transport=tr) as client:
        first, second = (asyncio.create_task(client.get(url)) for _ in range(2))
        await asyncio.wait_for(started.wait(), 1)
        with pytest.raises(httpx.PoolTimeout):
            await client.get(url, timeout=httpx.Timeout(5, pool=0))
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert (await asyncio.wait_for(client.get(url), 1)).text == "ok"
        release.set()
        await second
    assert sent == 3 and tr._recovery is None and not tr._resume_at


async def test_probes_waiting_on_slow_targets_give_their_slots_back(monkeypatch):
    """头两个试探都卡在目标站时，别的平台稍后就能继续，不会跟着排队超时。"""
    monkeypatch.setattr(relay, "_PROBE_YIELD", 0.02)
    release = asyncio.Event()

    async def handler(request):
        if "slow" in request.url.params["url"]:
            await release.wait()
        return _relay_reply(b"ok")

    tr = _transport(handler)
    tr._resume_at = relay.time.monotonic() - 1
    async with httpx.AsyncClient(transport=tr) as client:
        slow = [asyncio.create_task(client.get("https://www.bilibili.com/slow")) for _ in range(2)]
        await asyncio.sleep(0)
        fast = [client.get(f"https://www.xiaohongshu.com/{i}") for i in range(20)]
        assert all(r.text == "ok" for r in await asyncio.wait_for(asyncio.gather(*fast), 2))
        assert not any(task.done() for task in slow)
        release.set()
        assert all(r.text == "ok" for r in await asyncio.gather(*slow))
    assert tr._recovery is None and not tr._resume_at


async def test_unanswered_probes_share_a_limit_across_cooldowns(monkeypatch):
    monkeypatch.setattr(relay, "_PROBE_YIELD", 0)
    limit = relay._MAX_IN_FLIGHT_PROBES
    full, reject, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    sent = 0

    async def handler(request):
        nonlocal sent
        sent += 1
        if sent == limit:
            full.set()
            await asyncio.wait_for(reject.wait(), 2)
            return httpx.Response(429)
        await asyncio.wait_for(release.wait(), 2)
        return _relay_reply(b"ok")

    tr = _transport(handler)
    tr._resume_at = time.monotonic() - 1
    url = "https://www.bilibili.com/slow"
    async with httpx.AsyncClient(transport=tr) as client:
        tasks = [asyncio.create_task(client.get(url)) for _ in range(limit)]
        await asyncio.wait_for(full.wait(), 1)
        with pytest.raises(httpx.PoolTimeout):
            await client.get(url, timeout=httpx.Timeout(5, pool=0.05))
        reject.set()
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        assert len(done) == 1 and isinstance(done.pop().exception(), relay.RelayRateLimited)

        # 新一轮冷却到期，上一轮仍有五个请求未结束，只能再发一个。
        tr._resume_at = time.monotonic() - 1
        probe = asyncio.create_task(client.get(url))
        await asyncio.sleep(0)
        with pytest.raises(httpx.PoolTimeout):
            await client.get(url, timeout=httpx.Timeout(5, pool=0.05))
        assert sent == limit + 1
        cancelled = pending.pop()
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        replacement = asyncio.create_task(client.get(url))
        await asyncio.sleep(0)
        assert sent == limit + 2
        release.set()
        assert all(r.text == "ok" for r in await asyncio.gather(*pending, probe, replacement))
    assert tr._recovery is None and not tr._resume_at


async def test_relay_pause_is_capped(monkeypatch):
    now = 1000
    monkeypatch.setattr(relay, "time", SimpleNamespace(monotonic=lambda: now, time=lambda: now))
    replies = iter([httpx.Response(429, headers={"Retry-After": "86400"}), _relay_reply(b"ok")])
    async with httpx.AsyncClient(transport=_transport(lambda request: next(replies))) as client:
        with pytest.raises(relay.RelayRateLimited) as err:
            await client.get("https://www.xiaohongshu.com/explore/1")
        assert err.value.retry_after == relay.MAX_PAUSE
        now += relay.MAX_PAUSE
        assert (await client.get("https://www.xiaohongshu.com/explore/1")).text == "ok"


async def test_unreachable_target_during_probe_still_ends_the_pause():
    replies = iter([httpx.Response(429), _relay_reply(b"", **{"x-relay-status": "599"})])
    tr = _transport(lambda request: next(replies))
    async with httpx.AsyncClient(transport=tr) as client:
        with pytest.raises(relay.RelayRateLimited):
            await client.get("https://www.xiaohongshu.com/explore/1")
        tr._resume_at = relay.time.monotonic() - 1
        with pytest.raises(httpx.ConnectError):
            await client.get("https://www.xiaohongshu.com/explore/1")
    assert not tr._resume_at


async def test_rate_limit_seen_during_probe_restarts_the_pause():
    started, release = asyncio.Event(), asyncio.Event()

    async def handler(request):
        if "slow" not in request.url.params["url"]:
            return httpx.Response(429)
        started.set()
        await release.wait()
        return _relay_reply(b"ok")

    tr = _transport(handler)
    async with httpx.AsyncClient(transport=tr) as client:
        tr._resume_at = relay.time.monotonic() - 1
        trial = asyncio.create_task(client.get("https://www.bilibili.com/slow"))
        await asyncio.wait_for(started.wait(), 1)
        with pytest.raises(relay.RelayRateLimited):
            await client.get("https://www.xiaohongshu.com/explore/1")
        release.set()
        assert (await trial).text == "ok"
    # 试探成功不能抹掉刚收到的限流
    assert tr._resume_at > relay.time.monotonic()


async def test_target_rate_limit_does_not_pause_the_relay():
    replies = iter([_relay_reply(b"", **{"x-relay-status": "429"}), _relay_reply(b"ok")])
    async with httpx.AsyncClient(transport=_transport(lambda request: next(replies))) as client:
        assert (await client.get("https://v.douyin.com/abc/")).status_code == 429
        assert (await client.get("https://www.xiaohongshu.com/explore/1")).text == "ok"


async def test_byte_cap_is_sent_only_when_the_caller_asks_for_it():
    # 中继收完正文才回：按范围取媒体片段的调用方给出上限，源站不理会 Range 时边缘节点读够就停
    seen = []

    def handler(request):
        seen.append(request.headers.get("x-relay-max"))
        return _relay_reply(b"ok")

    async with httpx.AsyncClient(transport=_transport(handler)) as client:
        await client.get("https://cdn.example.com/a.mp4", headers={"Range": "bytes=0-65535"})
        await client.get("https://cdn.example.com/a.mp4", extensions={relay.MAX_BYTES: 65536})
    assert seen == [None, "65536"]


@pytest.mark.parametrize(
    "body",
    [
        gzip.compress(PAGE.encode())[:-20],  # 中继边收边压边发，上游断在半路时 gzip 尾巴是缺的
        bytes.fromhex("1f8b0800000000000003") + b"\xff\xff\xff\xff",  # 压缩数据中间坏了：抛的是 zlib.error
        b"<html>not gzip</html>",
        b"",
    ],
    ids=["truncated", "corrupt-deflate", "not-gzip", "empty"],
)
async def test_broken_gzip_is_a_network_error(body):
    # 按网络问题报，别当成「页面结构变了」
    tr = _transport(lambda request: _relay_reply(body, **{"x-relay-encoding": "gzip"}))
    with pytest.raises(httpx.ReadError, match="中继"):
        await _get(tr)


async def test_caller_timeout_cuts_off_a_relay_that_never_answers():
    # 真开一个只收不回的端口：替身 transport 不执行超时，测不出它到底有没有生效
    async def silent(reader, writer):
        await reader.read()
        writer.close()

    server = await asyncio.start_server(silent, "127.0.0.1", 0)
    transport = relay.RelayTransport(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/relay", "tok")
    try:
        async with httpx.AsyncClient(transport=transport, timeout=0.2) as client:
            started = time.monotonic()
            with pytest.raises(httpx.ReadTimeout):
                await client.get("https://www.douyin.com/")
            assert time.monotonic() - started < 5
    finally:
        server.close()


@pytest.mark.parametrize(
    ("asked", "sent"),
    [
        (httpx.Timeout(5), (5, 5, 5, 5)),
        (httpx.Timeout(30, connect=3, read=120), (3, 40, 30, 30)),  # 只收紧，不放宽中继自己的上限
        (None, (40, 40, 40, 40)),
    ],
)
async def test_each_timeout_phase_reaches_the_relay_request(asked, sent):
    seen = []

    def handler(request):
        seen.append(request.extensions["timeout"])
        return _relay_reply(b"ok")

    async with httpx.AsyncClient(transport=_transport(handler), timeout=asked) as client:
        await client.get("https://www.douyin.com/")
    assert tuple(seen[0][phase] for phase in ("connect", "read", "write", "pool")) == sent


@pytest.mark.parametrize(("kwargs", "read"), [({}, relay.DEFAULT_TIMEOUT), ({"timeout": 8}, 8)])
async def test_parsers_without_a_timeout_keep_the_relay_default(monkeypatch, kwargs, read):
    # httpx 自己的默认是 5 秒；没写超时的解析器不能因为超时开始生效就被悄悄收紧到 5 秒
    from qiuyuantu import utils
    from qiuyuantu.convert import net

    seen = []

    def handler(request):
        seen.append(request.extensions["timeout"]["read"])
        return _relay_reply(b"ok")

    transport = _transport(handler)
    monkeypatch.setattr(net, "_pool", {})
    monkeypatch.setattr(relay, "enabled", lambda: True)
    monkeypatch.setattr(relay, "shared_transport", lambda: transport)
    token = utils.current_source.set("douyin")
    try:
        async with utils.create_async_client(**kwargs) as client:
            await client.get("https://www.douyin.com/")
    finally:
        utils.current_source.reset(token)
    assert seen == [read]


class _ResetStream(httpx.AsyncByteStream):
    """响应头到了之后流被重置：边缘运行时读不了源站正文时就是这个样子。"""

    async def __aiter__(self):
        raise httpx.RemoteProtocolError("<StreamReset stream_id:1, error_code:2, remote_reset:True>")
        yield b""


def _reset_reply(status: int) -> httpx.Response:
    pairs = [["location", "https://i.y.qq.com/v8/playsong.html?songmid=abc"]] if status == 302 else []
    headers = {"x-relay-status": str(status), "x-relay-headers": base64.b64encode(json.dumps(pairs).encode()).decode()}
    return httpx.Response(200, headers={**headers, "x-relay-encoding": "gzip"}, stream=_ResetStream())


async def test_redirect_survives_a_body_the_edge_could_not_read():
    # 跳转配了个声明 gzip 的 0 字节正文：Location 在头里，照常交给上层跟跳转
    response = await _get(_transport(lambda request: _reset_reply(302)))
    assert response.status_code == 302 and response.content == b""
    assert response.headers["location"] == "https://i.y.qq.com/v8/playsong.html?songmid=abc"


async def test_broken_body_of_a_normal_page_is_still_an_error():
    with pytest.raises(httpx.RemoteProtocolError):
        await _get(_transport(lambda request: _reset_reply(200)))


def test_edge_image_url_is_stable_within_the_hour(monkeypatch):
    monkeypatch.setattr(relay, "RELAY_URL", "https://edge.example.com/relay")
    monkeypatch.setattr(relay, "RELAY_TOKEN", "tok")
    img = "https://sns-img-hw.xhscdn.com/abc"
    hour = 1_800_000_000 // 3600 * 3600
    monkeypatch.setattr(time, "time", lambda: hour + 10)
    first = relay.edge_img_url(img, 600)
    monkeypatch.setattr(time, "time", lambda: hour + 3500)
    assert relay.edge_img_url(img, 600) == first, "同一小时里地址要一样，浏览器缓存才用得上"
    # 不管落在一小时里的哪一秒，至少还能用 ttl 秒
    assert int(httpx.URL(first).params["e"]) >= hour + 3500 + 600


def test_edge_media_urls_only_for_whitelisted_video_cdns(monkeypatch):
    monkeypatch.setattr(relay, "RELAY_URL", "https://edge.example.com/relay")
    monkeypatch.setattr(relay, "RELAY_TOKEN", "tok")
    video = "https://v95-se-zjwztc-default.365yg.com/x/video/tos/cn/a.mp4"
    url = httpx.URL(relay.edge_media_url(video, 3600))
    assert str(url.copy_with(query=None)) == "https://edge.example.com/media"
    exp = int(url.params["e"])
    want = hmac.new(b"tok", f"media\n{exp}\n{video}".encode(), hashlib.sha256).hexdigest()[:32]
    assert url.params["s"] == want and url.params["url"] == video
    # 图片的签名和视频的不通用：同一个地址两种签名不一样
    assert relay.edge_img_url("https://p3.douyinpic.com/a.jpeg", 3600) is not None
    assert relay.edge_media_url("https://p3.douyinpic.com/a.jpeg", 3600) is None
    assert relay.edge_media_url("https://evil.example.com/a.mp4", 3600) is None
    assert relay.edge_media_url("https://cn-hbyc-ct-01-01.bilivideo.com/upgcxcode/a.mp4", 3600)


def test_relay_client_speaks_http2():
    # 并发请求共用一条连接：HTTP/1.1 时第二个请求要另开冷连接，B站 解析多 1~2 秒
    assert relay.RelayTransport("https://edge.example.com/relay", "tok")._client._transport._pool._http2


# --------------------------------------------------------------------------- 走中继的请求不在本机查 DNS


@pytest.fixture
def no_dns(monkeypatch):
    """本机 DNS 查了哪些域名。"""
    from qiuyuantu.convert import net

    asked = []

    async def getaddrinfo(self, host, *args, **kwargs):
        asked.append(host)
        return [(2, 1, 6, "", ("93.184.216.34", 0))]

    monkeypatch.setattr(net, "_dns_cache", {})
    monkeypatch.setattr("asyncio.base_events.BaseEventLoop.getaddrinfo", getaddrinfo)
    return asked


def _relay_redirect(location: str) -> httpx.Response:
    pairs = [["location", location]]
    headers = {"x-relay-status": "302", "x-relay-headers": base64.b64encode(json.dumps(pairs).encode()).decode()}
    return httpx.Response(200, headers=headers)


async def test_relayed_requests_skip_local_dns_but_follow_every_hop(no_dns):
    from qiuyuantu.convert import net

    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        target = request.url.params["url"]
        seen.append(target)
        if target.endswith("/short"):
            return _relay_redirect("https://www.xiaohongshu.com/explore/1")
        return _relay_reply(b"ok")

    client = net.safe_client(transport=_transport(handler), follow_redirects=True)
    r = await client.get("https://xhslink.cn/short")
    assert r.status_code == 200 and seen == ["https://xhslink.cn/short", "https://www.xiaohongshu.com/explore/1"]
    assert no_dns == []  # 连接是边缘节点发起的，本机解析出的 IP 用不上


@pytest.mark.parametrize(
    "target", ["http://127.0.0.1:8000/x", "http://169.254.169.254/", "http://localhost/", "ftp://a.com/"]
)
async def test_relayed_requests_still_block_internal_targets(no_dns, target):
    from qiuyuantu.convert import net

    def handler(request: httpx.Request) -> httpx.Response:
        return _relay_redirect(target)

    client = net.safe_client(transport=_transport(handler), follow_redirects=True)
    # 302 跳到内网也一样拦（ftp 这类协议 httpx 自己就不跟）
    with pytest.raises((net.UnsafeURL, httpx.UnsupportedProtocol)):
        await client.get("https://xhslink.cn/short")
    assert not net.is_safe_url_relayed(target)


async def test_direct_requests_still_resolve(no_dns):
    from qiuyuantu.convert import net

    assert await net.is_safe_url_async("https://www.youtube.com/watch?v=1")
    assert no_dns == ["www.youtube.com"]
