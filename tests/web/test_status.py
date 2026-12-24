"""公开的 /status 页：自检怎么判平台好坏、页面数据怎么算。"""

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from qiuyuantu import audience, status, web
from qiuyuantu.convert import net, youtube_native
from qiuyuantu.parser.base import VideoInfo
from qiuyuantu.parser.errors import ParseError
from qiuyuantu.parser.ytdlp import YtDlp


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(status, "DB_PATH", tmp_path / "status.db")
    monkeypatch.setattr(status.stats, "DB_PATH", tmp_path / "stats.db")


def _parser(results: dict):
    async def parse(link):
        outcome = results[link]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return parse


@pytest.mark.parametrize(
    ("results", "expected"),
    [
        ({"a": "info"}, (True, "")),
        ({"a": ParseError("blocked", "限流了")}, (False, "blocked")),
        # 第一条作品被删了：换下一条，平台本身是好的
        ({"a": ParseError("deleted", "没了"), "b": "info"}, (True, "")),
        # 全删了：记成链接失效，不算平台失败
        ({"a": ParseError("deleted", "没了"), "b": ParseError("deleted", "也没了")}, (False, "canary")),
    ],
)
def test_probe_one(results, expected):
    ok, reason, _ = asyncio.run(status.probe_one("douyin", list(results), _parser(results)))
    assert (ok, reason) == expected


@pytest.mark.parametrize("platform,enabled", [("youtube", True), ("youtube", False), ("douyin", True)])
async def test_native_probe_has_time_for_complete_download(monkeypatch, platform, enabled):
    budgets = []

    async def wait_for(coro, timeout):
        budgets.append(timeout)
        return await coro

    async def media(_info):
        pass

    monkeypatch.setattr(youtube_native, "enabled", lambda: enabled)
    monkeypatch.setattr(status.asyncio, "wait_for", wait_for)
    monkeypatch.setattr(status, "_probe_youtube_media", media)
    ok, _, _ = await status.probe_one(platform, ["a"], _parser({"a": "info"}))
    expected = status.PROBE_TIMEOUT
    if platform == "youtube" and enabled:
        expected += status.config.YOUTUBE_NATIVE_TIMEOUT
    assert ok and budgets == [expected]


@pytest.mark.parametrize("code,body,expected", [(206, b"media", True), (403, b"denied", False), (200, b"", False)])
async def test_youtube_probe_reads_media_not_just_metadata(monkeypatch, code, body, expected):
    info = VideoInfo(video_url="https://cdn.example/video.mp4", cover_url="", video_headers={"Cookie": "session=test"})

    async def parse(_url):
        return info

    def respond(request):
        assert request.headers["Range"] == "bytes=0-1023"
        assert request.headers["Cookie"] == "session=test"
        return httpx.Response(code, headers={"content-type": "video/mp4"}, stream=httpx.ByteStream(body))

    monkeypatch.setattr(net, "safe_client", lambda **_kw: httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    ok, reason, _ = await status.probe_one("youtube", ["video"], parse)
    assert ok is expected
    if code == 403:
        assert reason == "blocked"
    elif not body:
        assert reason == "empty"


async def test_youtube_rotates_samples_and_stays_on_a_failing_one(monkeypatch):
    """每轮只查一条；成功后换下一条，失败的那条要连着查到它恢复，否则凑不齐连续失败、不会告警。"""
    checked = []

    async def parse(url):
        checked.append(url)
        if url == "b" and checked.count("b") <= 2:
            raise ParseError("blocked")
        return url

    async def media(_info):
        pass

    monkeypatch.setattr(status, "_probe_youtube_media", media)
    results = [(await status.probe_one("youtube", ["a", "b"], parse))[0] for _ in range(5)]
    assert checked == ["a", "b", "b", "b", "a"]
    assert results == [True, False, False, True, True]


async def test_youtube_skips_a_deleted_sample_within_the_round(monkeypatch):
    async def media(_info):
        pass

    monkeypatch.setattr(status, "_probe_youtube_media", media)
    monkeypatch.setitem(status._turn, "youtube", 1)
    ok, _, _ = await status.probe_one("youtube", ["a", "b"], _parser({"a": "ok", "b": ParseError("deleted")}))
    assert ok and status._turn["youtube"] == 1


async def test_youtube_probe_reuses_only_its_own_successful_media_read(monkeypatch):
    reads = []
    links = status.probe_links()["youtube"]

    def extract(url):
        return {"url": f"https://cdn.example/{youtube_native.video_id(url)}.mp4", "ext": "mp4"}

    async def read(info):
        reads.append(info.video_url)

    monkeypatch.setattr(youtube_native, "enabled", lambda: True)
    monkeypatch.setattr(YtDlp, "_extract", staticmethod(extract))
    monkeypatch.setattr(youtube_native, "check_media", read)
    for _ in range(4):
        ok, _, _ = await status.probe_one("youtube", links, YtDlp().parse_share_url)
        assert ok
    assert reads == [extract(url)["url"] for url in links] * 2


def test_probe_links_from_env(monkeypatch):
    monkeypatch.setenv("PARSE_VIDEO_STATUS_PROBES", '{"redbook": ["https://xhslink.cn/o/x"], "nope": ["y"]}')
    links = status.probe_links()
    assert links["redbook"] == ["https://xhslink.cn/o/x"] and "nope" not in links
    assert links["douyin"]  # 代码里自带的还在


def test_probe_links_are_capped(monkeypatch):
    monkeypatch.setenv("PARSE_VIDEO_STATUS_PROBES", '{"threads": ["a", "b", "c", "d"]}')
    links = status.probe_links()
    assert links["threads"] == ["a", "b", "c"]
    assert links["pixiv"] and links["wechat-mp"]  # 新平台自带样本
    assert links["kuaishou"] == []  # 没有内置样本的等服务器配置


async def _round(monkeypatch, links, results):
    asked = []
    parse = _parser(results)

    async def counted(link):
        asked.append(link)
        return await parse(link)

    monkeypatch.setattr(status, "probe_links", lambda: links)
    await status.run_once(counted)
    return asked


@pytest.mark.parametrize("platform", ["threads", "pixiv", "wechat-mp"])
async def test_new_platforms_use_one_working_sample_per_round(monkeypatch, platform):
    asked = await _round(monkeypatch, {platform: ["a", "b"]}, {"a": "info", "b": "info"})
    row = {x["platform"].key: x for x in status.snapshot()["platforms"]}[platform]
    assert asked == ["a"] and row["last"]["ok"]


@pytest.mark.parametrize(
    "history,asked",
    [
        ([], True),
        ([(0.2, "")], False),  # 刚部署重启，上一轮还新鲜
        ([(1, "")], True),
        ([(1, "blocked"), (2, "")], True),
        ([(1, "blocked"), (2, "blocked")], False),  # 连着被限流：放慢
        ([(3, "blocked"), (4, "blocked")], True),
        ([(1, "timeout"), (2, "timeout")], True),
    ],
)
async def test_recent_or_rate_limited_platforms_are_skipped(monkeypatch, history, asked):
    for rounds, reason in history:
        status.record("threads", not reason, reason, ts=status.time.time() - rounds * status.INTERVAL)
    assert await _round(monkeypatch, {"threads": ["a"]}, {"a": "info"}) == (["a"] if asked else [])


def test_probe_failure_logs_stage_but_not_the_sample(monkeypatch, caplog):
    gone = "https://www.threads.com/share/gone?token=private-value"
    slow = "https://www.threads.com/share/slow?token=private-value"
    err = status.stages.mark(ParseError("timeout", "private-value"), "shortlink")
    results = {gone: ParseError("deleted", gone), slow: err}
    ok, reason, _ = asyncio.run(status.probe_one("threads", [gone, slow], _parser(results)))
    assert (ok, reason) == (False, "timeout")
    assert "threads 失败 sample=2 reason=timeout" in caplog.text and "stage=shortlink" in caplog.text
    assert "private-value" not in caplog.text and "threads.com" not in caplog.text


def test_snapshot_and_headline():
    now = 1_790_000_000.0
    for hours_ago in (30, 2, 1):
        status.record("douyin", True, ms=900, ts=now - hours_ago * 3600)
    status.record("youtube", False, "login", ts=now - 600)
    status.record("bilibili", False, "canary", ts=now - 600)  # 链接失效不算数
    snap = status.snapshot(now)
    by_key = {x["platform"].key: x for x in snap["platforms"]}
    assert by_key["douyin"]["last"]["ok"] and by_key["douyin"]["week_ok"] == 3 and by_key["douyin"]["median_ms"] == 900
    assert by_key["bilibili"]["last"] is None
    assert snap["down"] == ["YouTube"] and snap["n_checked"] == 2
    assert "YouTube 解析失败，其余 1 个正常" in status.headline(snap)
    assert sum(d["n"] for d in by_key["douyin"]["days"]) == 3


def test_headline_before_first_probe():
    assert "收集中" in status.headline(status.snapshot())


def test_user_stats_skip_user_side_failures(monkeypatch):
    monkeypatch.setattr(status.stats, "TOKEN", "t")
    monkeypatch.setattr(status.stats, "ignored_ip", lambda ip: False)
    with status.stats.request_context(
        muted=False, visit=None, evidence=audience.Evidence("human", "browser-interaction")
    ):
        for ok, reason in ((True, ""), (False, "blocked"), (False, "deleted"), (True, "cache")):
            status.stats.record("parse", "1.2.3.4", source="kuaishou", ok=ok, reason=reason)
    status.stats.record("parse", "1.2.3.4", source="kuaishou", ok=False, reason="blocked")
    status.stats.flush()
    kuaishou = {x["platform"].key: x for x in status.snapshot()["platforms"]}["kuaishou"]
    assert kuaishou["users"] == {"n": 2, "ok": 1}


def test_status_page_renders():
    status.record("douyin", True, ms=1200)
    r = TestClient(web.app).get("/status")
    assert r.status_code == 200 and r.headers["cache-control"] == "private, max-age=300"
    assert "各平台解析状态" in r.text and "1 个平台全部能正常解析" in r.text and "FAQPage" in r.text
    assert "/status" in TestClient(web.app).get("/sitemap.xml").text


T, F = True, False
NET = (F, "timeout")


@pytest.mark.parametrize(
    ("history", "keys"),
    [
        # 2026-10-15 那种：大部分平台连续两轮都超时 → 服务器级，一封就够（不再逐个平台报）
        ({"douyin": [NET, NET], "redbook": [NET, NET], "bilibili": [NET, NET], "youtube": [(T, "")] * 2}, {"server"}),
        ({"douyin": [NET, (T, "")], "redbook": [NET, NET], "bilibili": [NET, NET]}, {"server"}),  # 两个也算「一半以上」
        ({"douyin": [NET, (T, "")], "redbook": [NET, (T, "")], "bilibili": [(T, "")] * 2}, set()),  # 只失败一轮
        # 单个平台连续三轮解析出错：多半改版了
        ({"douyin": [(F, "parse")] * 3, "redbook": [(T, "")] * 3, "bilibili": [(T, "")] * 3}, {"platform:douyin"}),
        # 已知限制、自检链接失效不算
        ({"douyin-note": [(F, "login")] * 3, "douyin": [(F, "canary")] * 3, "x": [(T, "")] * 3}, set()),
    ],
)
def test_alert_rules(history, keys):
    from qiuyuantu import alerts

    assert set(alerts.problems(history)) == keys


def test_alert_sent_once_then_recovery(monkeypatch, tmp_path):
    """同一个问题只发一次；恢复了发一封；状态落在文件里，部署重启后不重发。"""
    from qiuyuantu import alerts

    sent = []
    monkeypatch.setattr(alerts, "ALERT_TO", "me@example.com")
    monkeypatch.setattr(alerts, "STATE_PATH", tmp_path / "alerts.json")
    monkeypatch.setattr(alerts.feedback, "mail_enabled", lambda: True)
    monkeypatch.setattr(alerts.feedback, "_send_mail", lambda to, subject, text: sent.append((to, subject)))
    down = {p: [NET, NET] for p in ("douyin", "redbook", "bilibili")}
    up = {p: [(T, ""), NET] for p in ("douyin", "redbook", "bilibili")}

    asyncio.run(alerts.check(down))
    asyncio.run(alerts.check(down))  # 还没好：不重发
    assert [s[1] for s in sent] == ["求原图告警：服务器可能连不上外网"]
    asyncio.run(alerts.check(up))
    assert sent[-1] == ("me@example.com", "求原图：告警已恢复") and len(sent) == 2
    asyncio.run(alerts.check(up))
    assert len(sent) == 2 and (tmp_path / "alerts.json").read_text() == "{}"


def test_alert_mail_links_to_this_site_only_when_configured(monkeypatch):
    from qiuyuantu import alerts

    monkeypatch.setattr(alerts, "STATUS_PAGE", "https://example.test/status")
    assert "状态页：https://example.test/status" in alerts._alert_text({"server": "断网"})[1]
    monkeypatch.setattr(alerts, "STATUS_PAGE", "")
    _, text = alerts._recovered_text([], {})
    assert "状态页" not in text and "ynvan" not in text
