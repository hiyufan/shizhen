"""用户解析告警：多人连续失败要快，一个人反复试、作品删除、用量太小都不能误报。"""

import asyncio
import json

import pytest

from qiuyuantu import alerts, stats, user_trend

NOW = 1_790_000_000.0
DAY = 86400


def _insert(rows):
    """rows: (时间, 平台, 哈希 IP, 是否成功, 原因, 受众)"""
    with stats._db() as conn:
        for ts, source, ip, ok, reason, who in rows:
            event = conn.execute(
                "INSERT INTO events VALUES (?, 'parse', ?, ?, ?, ?, 0)", (ts, ip, source, int(ok), reason)
            ).lastrowid
            conn.execute("INSERT INTO event_audience VALUES (?, NULL, '', ?, '', 1)", (event, who))


def _normal(source="douyin", per_day=100, days=7):
    return [
        (NOW - (day + 1) * DAY - 60 - i * 600, source, f"u{i}", True, "", "human")
        for day in range(1, days + 1)
        for i in range(per_day)
    ]


def _failures(n, *, source="douyin", reason="parse", who="human", ip="bad{}"):
    return [(NOW - 600 + i * 30, source, ip.format(i), False, reason, who) for i in range(n)]


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(stats, "DB_PATH", tmp_path / "stats.db")


def test_nothing_recorded_yet(database):
    assert user_trend.troubled(NOW) == []


@pytest.mark.parametrize(
    ("recent", "expected"),
    [
        (_failures(4), ["douyin"]),
        (_failures(2), []),
        (_failures(12, ip="same"), []),  # 一个人反复试同一条
        (_failures(12, reason="deleted"), []),
        (_failures(12, reason="login"), []),
        (_failures(12, who="unknown"), []),
        (_failures(12, source="kuaishou"), []),  # 平时用量太小
    ],
)
def test_only_widespread_platform_failures_count(database, recent, expected):
    _insert(_normal() + _normal("kuaishou", per_day=10) + recent)
    assert user_trend.troubled(NOW) == expected


def test_recovers_after_a_run_of_successes():
    cusum = user_trend.Cusum(0.02)
    for i in range(50):  # 故障再久，分数也封顶
        cusum.add(i * 60, f"u{i}", False)
    assert cusum.alarmed
    cusum.add(4000, "a", True)
    assert cusum.alarmed  # 偶尔成功一次不算恢复
    for i in range(20):
        cusum.add(4100 + i, "a", True)
    assert not cusum.alarmed


def test_baseline_ignores_a_past_outage():
    assert user_trend.normal_rate([(100, 1)] * 5 + [(100, 90)] * 2) == user_trend.MIN_NORMAL_RATE
    assert user_trend.normal_rate([(100, 16)] * 7) is None  # 平时就常失败
    assert user_trend.normal_rate([(20, 0)] * 7) is None


def test_two_alert_sources_do_not_clear_each_other(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(alerts, "ALERT_TO", "me@example.com")
    monkeypatch.setattr(alerts, "STATE_PATH", tmp_path / "alerts.json")
    monkeypatch.setattr(alerts.feedback, "mail_enabled", lambda: True)
    monkeypatch.setattr(alerts.feedback, "_send_mail", lambda _to, subject, _text: sent.append(subject))
    failed, fine = [(False, "parse")] * 3, [(True, "")] * 3

    asyncio.run(alerts.check_users(["douyin"]))
    asyncio.run(alerts.check_users(["douyin"]))
    assert sent == ["求原图告警：用户解析大量失败"]
    asyncio.run(alerts.check({"douyin": fine}))
    assert len(sent) == 1  # 自检正常不代表用户那边好了
    asyncio.run(alerts.check({"douyin": failed}))
    asyncio.run(alerts.check_users([]))
    assert sent[1:] == ["求原图告警：有平台自检连续失败", "求原图：告警已恢复"]
    assert set(json.loads((tmp_path / "alerts.json").read_text())) == {"platform:douyin"}
