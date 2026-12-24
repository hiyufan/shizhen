"""解析失败反馈：凭证、邮箱加密、/api/feedback、建 issue、关了先复测再发邮件。GitHub 和邮箱都是假的。"""

import asyncio
import base64
import json
import sqlite3
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from qiuyuantu import feedback, web
from qiuyuantu.parser.cooldown import CoolingDown
from qiuyuantu.parser.errors import ParseError
from qiuyuantu.web import limits
from qiuyuantu.web import parse as parse_api

LINK = "https://v.kuaishou.com/n86DkRPN"


@pytest.fixture
def fb(monkeypatch, tmp_path):
    monkeypatch.setattr(feedback, "REPO", "me/fb")
    monkeypatch.setattr(feedback, "GH_TOKEN", "ghp_test")
    monkeypatch.setattr(feedback, "_KEY_B64", base64.b64encode(b"k" * 32).decode())
    monkeypatch.setattr(feedback, "SMTP_USER", "bot@qq.com")
    monkeypatch.setattr(feedback, "SMTP_PASS", "authcode")
    monkeypatch.setattr(feedback, "SITE_URL", "https://example.test")
    monkeypatch.setattr(feedback, "DB_PATH", tmp_path / "feedback.db")
    monkeypatch.setattr(limits.feedback_limit, "_buckets", {})
    sent = []
    monkeypatch.setattr(feedback, "_send_mail", lambda to, subject, text: sent.append((to, subject, text)))
    return sent


def ticket(reason="empty"):
    return feedback.make_ticket(LINK, reason, "kuaishou", "解析成功但没有拿到任何视频或图片")


# --------------------------------------------------------------------------- 凭证与加密


def test_ticket_only_for_fixable_failures(fb):
    assert feedback.read_ticket(ticket("empty"))["u"] == LINK
    for reason in ("deleted", "restricted", "login", "blocked"):
        assert ticket(reason) is None, reason


def test_ticket_is_off_when_feature_not_configured(fb, monkeypatch):
    monkeypatch.setattr(feedback, "GH_TOKEN", "")
    assert ticket() is None


def test_feedback_needs_the_public_site_url_for_mail_links(fb, monkeypatch):
    # 邮件里「点这里打开」要指向本站；以前没配时默认指向 ynvan.com
    monkeypatch.setattr(feedback, "SITE_URL", "")
    assert not feedback.enabled() and ticket() is None


def test_tampered_or_expired_ticket_is_rejected(fb, monkeypatch):
    t = ticket()
    body, sig = t.split(".")
    forged = feedback._b64(
        json.dumps({"u": "https://evil.example/", "r": "empty", "p": "x", "m": "", "t": int(time.time())}).encode()
    )
    assert feedback.read_ticket(f"{forged}.{sig}") is None
    assert feedback.read_ticket("garbage") is None
    monkeypatch.setattr(feedback.time, "time", lambda: time.time_ns() / 1e9 + feedback.TICKET_TTL + 60)
    assert feedback.read_ticket(t) is None


def test_email_is_encrypted_at_rest(fb):
    blob = feedback.encrypt_email("someone@example.com")
    assert b"someone" not in blob and feedback.decrypt_email(blob) == "someone@example.com"
    assert feedback.encrypt_email("a@b.cn") != feedback.encrypt_email("a@b.cn")  # 随机 nonce


# --------------------------------------------------------------------------- 接口


@pytest.fixture
def client(fb, monkeypatch):
    parse_api.cache.clear()
    monkeypatch.setattr(limits.parse_limit, "_buckets", {})

    async def fail(url):
        raise ParseError("empty", "解析成功但没有拿到任何视频或图片")

    async def always_safe(url):
        return True

    monkeypatch.setattr(parse_api, "parse_video_share_url", fail)
    monkeypatch.setattr(parse_api, "is_safe_url_async", always_safe)
    return TestClient(web.app)


def test_failed_parse_carries_ticket_and_feedback_is_stored_encrypted(client, fb):
    r = client.get("/api/parse", params={"url": LINK}).json()
    assert r["reason"] == "empty" and r["feedback"]
    out = client.post("/api/feedback", json={"ticket": r["feedback"], "email": "u@example.com"}).json()
    assert out == {"ok": True, "duplicate": False, "email": True}
    again = client.post("/api/feedback", json={"ticket": r["feedback"]}).json()
    assert again["duplicate"] is True and again["email"] is False
    rows = sqlite3.connect(feedback.DB_PATH).execute("SELECT link, email FROM reports").fetchall()
    assert [row[0] for row in rows] == [LINK, LINK]
    assert b"u@example.com" not in rows[0][1] and rows[1][1] is None


def test_feedback_validation_and_rate_limit(client):
    t = client.get("/api/parse", params={"url": LINK}).json()["feedback"]
    assert client.post("/api/feedback", json={"ticket": "x.y"}).status_code == 400
    assert client.post("/api/feedback", json={"ticket": t, "email": "not-an-email"}).status_code == 400
    codes = [client.post("/api/feedback", json={"ticket": t}).status_code for _ in range(6)]
    assert codes[:3] == [200, 200, 200] and codes[-1] == 429


def test_feedback_endpoint_hidden_when_not_configured(client, monkeypatch):
    monkeypatch.setattr(feedback, "REPO", "")
    assert client.post("/api/feedback", json={"ticket": "a.b"}).status_code == 404


# --------------------------------------------------------------------------- GitHub 同步与通知


class FakeGitHub:
    def __init__(self):
        self.issues, self.comments, self.reopened, self.next = {}, [], [], 1
        self.errors = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, body = request.url.path, json.loads(request.content or b"{}")
        assert request.headers["authorization"] == "Bearer ghp_test"
        if request.method == "POST" and path.endswith("/issues"):
            n, self.next = self.next, self.next + 1
            self.issues[n] = {"number": n, "state": "open", "title": body["title"], "body": body["body"]}
            return httpx.Response(201, json=self.issues[n])
        n = int(path.split("/issues/")[1].split("/")[0])
        if status := self.errors.get((request.method, n)):
            return httpx.Response(status)
        if path.endswith("/comments"):
            self.comments.append((n, body["body"]))
            return httpx.Response(201, json={})
        if request.method == "PATCH":
            self.issues[n].update(body)
            self.reopened.append(n)
            return httpx.Response(200, json=self.issues[n])
        return httpx.Response(200, json=self.issues[n])


def run(gh, reparse):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(gh.handler)) as c:
            await feedback.run_once(reparse, c)

    asyncio.run(go())


async def ok(link):
    return object()


def report(email="", link=LINK):
    feedback.add_report(feedback.read_ticket(ticket()) | {"u": link}, email, "iphash")


def test_one_issue_per_link_and_no_email_in_github(fb):
    gh = FakeGitHub()
    report("u@example.com")
    report()
    run(gh, ok)
    assert list(gh.issues) == [1] and len(gh.comments) == 1
    issue = gh.issues[1]
    assert "快手" in issue["title"] and LINK in issue["body"]
    assert f"?url={LINK.replace(':', '%3A').replace('/', '%2F')}&src=issue" in issue["body"]  # 点进来的不计入统计
    assert "example.com" not in issue["body"] + gh.comments[0][1]


def test_closed_issue_is_retested_then_emailed_and_email_deleted(fb):
    gh = FakeGitHub()
    report("u@example.com")
    report()
    run(gh, ok)
    gh.issues[1].update(state="closed", state_reason="completed")
    run(gh, ok)
    assert [(to, subj) for to, subj, _ in fb] == [("u@example.com", "你在求原图反馈的链接已经能解析了")]
    assert LINK in fb[0][2]
    rows = sqlite3.connect(feedback.DB_PATH).execute("SELECT email, outcome FROM reports").fetchall()
    assert rows == [(None, "fixed"), (None, "fixed")]
    run(gh, ok)
    assert len(fb) == 1  # 不会重复发


@pytest.mark.parametrize("status", [410, 404, 503])
def test_unavailable_issue_does_not_block_other_notifications(fb, status):
    gh = FakeGitHub()
    report("old@example.com")
    report("another@example.com")
    report("next@example.com", LINK + "2")
    run(gh, ok)
    gh.errors["GET", 1] = status
    gh.issues[2].update(state="closed", state_reason="completed")
    checked = []

    async def reparse(link):
        checked.append(link)

    run(gh, reparse)
    assert checked == [LINK + "2"]
    assert [mail[0] for mail in fb] == ["next@example.com"]
    with feedback._db() as conn:
        rows = conn.execute("SELECT outcome, email IS NULL, notified IS NULL FROM reports WHERE issue = 1")
        assert [tuple(row) for row in rows] == [("deleted", 1, 1) if status == 410 else ("", 0, 1)] * 2

    gh.errors.clear()
    gh.issues[1].update(state="closed", state_reason="completed")
    run(gh, reparse)
    assert len(fb) == (1 if status == 410 else 3)


def test_new_feedback_after_deletion_only_notifies_the_new_reporter(fb):
    gh = FakeGitHub()
    report("old@example.com")
    run(gh, ok)
    gh.errors["POST", 1] = 404
    gh.errors["GET", 1] = 410
    report("new@example.com")
    run(gh, ok)
    assert list(gh.issues) == [1, 2] and not fb
    gh.issues[2].update(state="closed", state_reason="completed")
    run(gh, ok)
    assert [mail[0] for mail in fb] == ["new@example.com"]
    assert not feedback._pending_by_issue()


def test_closed_but_still_failing_is_reopened_without_email(fb):
    gh = FakeGitHub()
    report("u@example.com")
    run(gh, ok)
    gh.issues[1].update(state="closed", state_reason="completed")

    async def still_broken(link):
        raise ParseError("empty", "还是空的")

    run(gh, still_broken)
    assert fb == [] and gh.reopened == [1] and gh.issues[1]["state"] == "open"
    assert sqlite3.connect(feedback.DB_PATH).execute("SELECT email IS NOT NULL FROM reports").fetchone()[0] == 1


def test_retest_during_platform_cooldown_waits_for_the_next_round(fb):
    gh = FakeGitHub()
    report("u@example.com")
    run(gh, ok)
    gh.issues[1].update(state="closed", state_reason="completed")

    async def paused(link):
        raise CoolingDown(60)

    run(gh, paused)
    assert fb == [] and not gh.reopened
    run(gh, ok)
    assert len(fb) == 1


def test_wontfix_sends_explanation(fb):
    gh = FakeGitHub()
    report("u@example.com")
    run(gh, ok)
    gh.issues[1].update(state="closed", state_reason="not_planned")
    run(gh, ok)
    assert [subj for _, subj, _ in fb] == ["关于你在求原图反馈的链接"]


def test_emails_are_purged_after_90_days(fb, monkeypatch):
    report("u@example.com")
    monkeypatch.setattr(feedback.time, "time", lambda: time.time_ns() / 1e9 + 91 * 86400)
    assert feedback.purge_old_emails() == 1


def test_public_issue_hides_link_params_but_keeps_report_id(fb):
    gh = FakeGitHub()
    t = feedback.read_ticket(
        feedback.make_ticket("https://www.xiaohongshu.com/explore/abc?xsec_token=SECRET&x=1", "empty", "redbook", "空")
    )
    feedback.add_report(t, "u@example.com", "iphash")
    run(gh, ok)
    body = gh.issues[1]["body"]
    assert "SECRET" not in body + gh.issues[1]["title"]
    assert "https://www.xiaohongshu.com/explore/abc" in body and "反馈编号**：1" in body
    full = sqlite3.connect(feedback.DB_PATH).execute("SELECT link FROM reports WHERE id = 1").fetchone()[0]
    assert "xsec_token=SECRET" in full  # 完整链接留在本机


class _FakeSMTP:
    log: list = []

    def __init__(self, host, port, timeout=None):
        self.log.append(("connect", type(self).__name__, host, port))

    def starttls(self, context=None):
        self.log.append(("starttls",))

    def login(self, user, password):
        self.log.append(("login", user))

    def send_message(self, msg):
        self.log.append(("send", msg["From"], msg["To"]))

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeSMTPSSL(_FakeSMTP):
    pass


@pytest.mark.parametrize(
    ("port", "expected"),
    [
        (465, [("connect", "_FakeSMTPSSL", "smtp.qq.com", 465)]),  # QQ 邮箱：一上来就是 TLS
        (587, [("connect", "_FakeSMTP", "smtp.qq.com", 587), ("starttls",)]),  # Brevo：先连上再升级
    ],
)
def test_smtp_connection_by_port(monkeypatch, port, expected):
    _FakeSMTP.log = []
    monkeypatch.setattr(feedback.smtplib, "SMTP", _FakeSMTP)
    monkeypatch.setattr(feedback.smtplib, "SMTP_SSL", _FakeSMTPSSL)
    monkeypatch.setattr(feedback, "SMTP_HOST", "smtp.qq.com")
    monkeypatch.setattr(feedback, "SMTP_PORT", port)
    monkeypatch.setattr(feedback, "SMTP_USER", "login@smtp-relay.example")
    monkeypatch.setattr(feedback, "SMTP_PASS", "secret")
    monkeypatch.setattr(feedback, "SMTP_FROM", "admin@example.com")
    feedback._send_mail("u@example.com", "主题", "正文")
    # 登录用登录名，发件人用 SMTP_FROM（中继服务两者不同）
    assert _FakeSMTP.log == [
        *expected,
        ("login", "login@smtp-relay.example"),
        ("send", "求原图 <admin@example.com>", "u@example.com"),
    ]
