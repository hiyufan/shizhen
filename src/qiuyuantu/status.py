"""各平台解析状态（公开的 /status 页）：每小时拿几条固定链接自检一遍，再配上真实用户近 7 天的成功率。

只靠用户数据不够：快手、B 站一天可能没人用，页面上就是空的，也分不清是平台挂了还是没人来。
自检直接调解析器，不走接口、不进使用统计。结果落在 data/status.db，留 90 天。

自检链接：公开、稳定的放在代码里；小红书、快手这类没有现成公开链接的，用
PARSE_VIDEO_STATUS_PROBES 补（JSON：{"redbook": ["链接", ...]}），只存在服务器上，页面不显示链接，日志里也只写第几条。
没配样本的平台不检测。

请求量：每个平台每轮只解析一条有效样本（YouTube 几条轮着来），平台之间一个接一个；刚重启、上一轮还新鲜的跳过；
连着两轮被限流的平台隔几轮再试，免得越查越封。

链接本身失效（作品删了）不算平台出问题：换下一条试，全都失效记成 canary，不计入成功率，日志里提醒站长换。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import random
import statistics
import time
from dataclasses import dataclass

from . import alerts, db, stages, stats
from .convert import config
from .parser.base import VideoInfo
from .parser.errors import classify

log = logging.getLogger(__name__)

DB_PATH = config.DATA_DIR / "status.db"
RETENTION_DAYS = 90
MIN_INTERVAL = 600  # 不许设得更密，免得给平台添请求
INTERVAL = max(MIN_INTERVAL, int(os.environ.get("PARSE_VIDEO_STATUS_INTERVAL", 3600)))
JITTER = 0.1  # 每轮多等 0~10%，不总在整点那几秒发请求
BLOCKED_ROUNDS = 3  # 连着两轮被限流后，隔这么多轮再查一次
MAX_SAMPLES = 3  # 每个平台最多用几条样本
FIRST_DELAY = 300  # 部署完先让服务稳一会儿，也免得频繁部署时每次都打一轮
PROBE_TIMEOUT = 60
TZ_OFFSET = 8 * 3600  # 页面按北京时间分天
DAYS = 14

_SCHEMA = (
    "PRAGMA journal_mode=WAL;"
    "CREATE TABLE IF NOT EXISTS probes ("
    " ts REAL NOT NULL, platform TEXT NOT NULL, ok INTEGER NOT NULL, reason TEXT NOT NULL DEFAULT '',"
    " ms INTEGER NOT NULL DEFAULT 0);"
    "CREATE INDEX IF NOT EXISTS probes_ts ON probes (ts);"
)


@dataclass(frozen=True)
class Platform:
    key: str  # 自检记录里的名字
    label: str
    source: str  # 使用统计里的 source；"" = 不单独展示用户数据
    path: str  # 对应的落地页
    note: str  # 这个平台已知的限制，页面上常驻
    probes: tuple[str, ...] = ()


PLATFORMS = (
    Platform(
        "douyin",
        "抖音视频",
        "douyin",
        "/douyin",
        "不用登录，一般 1 秒左右出结果。网页端最高给到 720p。",
        ("https://v.douyin.com/8x0AeP8prW8/",),
    ),
    Platform(
        "douyin-note",
        "抖音图文",
        "",
        "/douyin",
        "要在服务器上打开网页取图，比视频慢，一般 3–5 秒。作者设了登录可见的拿不到。",
        ("https://v.douyin.com/4sip49cAUX8/",),
    ),
    Platform(
        "redbook",
        "小红书",
        "redbook",
        "/xiaohongshu",
        "链接要完整，缺了 xsec_token 会失败。笔记删了或设为私密也会失败。",
    ),
    Platform(
        "kuaishou",
        "快手",
        "kuaishou",
        "/kuaishou",
        "视频和图集都能取；实况只能拿到静态照片，会动的部分快手分享页不给。",
    ),
    Platform(
        "bilibili",
        "B站",
        "bilibili",
        "/bilibili",
        "不登录最高 1080p，720p 以上由服务器合并画面和声音。",
        ("https://www.bilibili.com/video/BV1GJ411x7h7",),
    ),
    Platform(
        "threads",
        "Threads",
        "threads",
        "/threads",
        "只能取公开帖子里的图片和视频。仅部分人可见或已删除的拿不到。",
        ("https://www.threads.com/@threads/post/DhQrC3ZlfsD",),  # Threads 官方账号
    ),
    Platform(
        "pixiv",
        "Pixiv",
        "pixiv",
        "/pixiv-download",
        "不登录能取公开作品的原图。R-18 和仅部分人可见的作品拿不到。",
        ("https://www.pixiv.net/artworks/151302250",),
    ),
    Platform(
        "wechat-mp",
        "公众号",
        "wechat-mp",
        "/wechat-article",
        "文章里的图片和视频都能取。微信有时会要求先做人机验证，在微信里复制链接更稳。",
        # 微信官方账号的文章
        ("https://mp.weixin.qq.com/s?__biz=MjM5NjM4MDAxMg==&mid=404803992&idx=1&sn=adb0c0b056922f0992de5a13b05f1e1c",),
    ),
    Platform(
        "youtube",
        "YouTube",
        "youtube",
        "/youtube",
        "自检同时读取一小段媒体。YouTube 可能按出口和视频要求机器人验证，单条成功不代表全部可用。",
        (
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://www.youtube.com/watch?v=iN1N8o3Miv4",
        ),
    ),
)

REASON_LABELS = {
    "timeout": "超时",
    "login": "平台要求登录",
    "blocked": "被平台限流",
    "restricted": "平台限制",
    "account_only": "平台要求登录",
    "network": "网络出错",
    "parse": "平台改版",
    "empty": "没拿到内容",
    "unsupported": "不支持",
    "copyright": "版权内容",
    "too_large": "视频太大",
    "offline": "未开播",
}

FAQ = [
    (
        "抖音解析不了怎么办？",
        "先看上面抖音那一栏。自检正常，说明平台那边没问题，多半是链接本身：作品删了、设成私密或仅登录可见，"
        "或者复制的不是分享链接。回 App 里点分享、复制链接，整段贴进来再试。自检也失败，就是抖音那边改了东西，"
        "一般几小时到一两天内修好。",
    ),
    (
        "小红书提示解析失败？",
        "最常见的是链接不完整：从浏览器地址栏截的网址缺 xsec_token，会直接失败。在 App 里点分享、复制链接，"
        "整段贴进来。笔记删了或设成私密也拿不到。",
    ),
    (
        "这些数据是怎么来的？",
        "每小时用几条固定的公开链接，把各平台实际解析一遍，记下成功没有、花了多久；"
        "连续被限流的平台会隔久一点再查。「用户解析」是近 7 天真实用户的解析次数和成功率，"
        "作品已删除、贴错链接这类不是平台的问题，不算进去。数据在打开页面时实时算。",
    ),
    (
        "这里显示正常，我的链接还是不行？",
        "解析失败的提示下面有「反馈这个问题」，点一下就会进待修列表，留了邮箱的话，修好会发邮件告诉你。",
    ),
]

# 链接本身的问题，不是平台的问题
_LINK_ROT = ("deleted",)
# 用户这边的原因（贴错链接、作品删了），不算进平台成功率
_USER_SIDE = ("deleted", "unsupported", "copyright", "cache", "offline", "account_only")


def _db():
    return db.transaction(DB_PATH, _SCHEMA)


def probe_links() -> dict[str, list[str]]:
    links = {p.key: list(p.probes) for p in PLATFORMS}
    raw = os.environ.get("PARSE_VIDEO_STATUS_PROBES", "").strip()
    if raw:
        try:
            extra = json.loads(raw)
        except ValueError:
            log.warning("PARSE_VIDEO_STATUS_PROBES 不是合法 JSON，忽略")
            extra = {}
        for key, value in extra.items():
            if key in links and isinstance(value, list):
                links[key] = [str(v) for v in value if v]
    return {key: value[:MAX_SAMPLES] for key, value in links.items()}


def _due(platform: str, now: float) -> bool:
    """这一轮该不该查：半个间隔内查过的跳过（频繁部署时每次重启都会从头来一轮），连着被限流的放慢。"""
    with _db() as conn:
        rows = conn.execute(
            "SELECT ts, reason FROM probes WHERE platform = ? ORDER BY ts DESC LIMIT 2", (platform,)
        ).fetchall()
    if not rows:
        return True
    blocked = len(rows) == 2 and all(reason == "blocked" for _, reason in rows)
    rounds = BLOCKED_ROUNDS if blocked else 1
    return now - rows[0][0] >= (rounds - 0.5) * INTERVAL


def record(platform: str, ok: bool, reason: str = "", ms: float = 0, ts: float | None = None) -> None:
    with _db() as conn:
        conn.execute(
            "INSERT INTO probes VALUES (?, ?, ?, ?, ?)",
            (ts or time.time(), platform, int(ok), reason[:32], int(ms)),
        )


def _probe_timeout(platform: str) -> float:
    from .convert import youtube_native

    # Allow the bounded native download after ordinary extraction, as well as metadata requests.
    if platform == "youtube" and youtube_native.enabled():
        return PROBE_TIMEOUT + config.YOUTUBE_NATIVE_TIMEOUT
    return PROBE_TIMEOUT


async def _fresh_parse(platform: str, parse, link: str):
    """YouTube 兜底下好的文件会缓存、被用到就续期；自检每小时一次，要是读缓存，
    第一次走通以后就永远报正常。自检时绕开缓存，现拿一份最低清晰度的。"""
    from .convert import youtube_native

    if platform != "youtube":
        return await parse(link)
    with youtube_native.fresh() as checked:
        info = await parse(link)
        if not checked or info.video_url not in checked:
            with stages.stage(stages.MEDIA):
                await _probe_youtube_media(info)
        return info


# 有多条样本的平台下一轮从第几条查起，见 probe_one
_turn: dict[str, int] = {}


async def probe_one(platform: str, links: list[str], parse) -> tuple[bool, str, float]:
    """每轮一条有效样本就够，链接失效才换下一条。

    YouTube 是按视频限制的，只查一条不够，成功后下一轮换一条；失败的话下一轮还查这一条，
    单条视频的问题也能连续失败、发出告警。每轮把样本全查一遍，自检的请求会比用户的还多。"""
    reason, ms = "canary", 0.0
    first = _turn.get(platform, 0) if platform == "youtube" else 0
    for offset in range(len(links)):
        index = (first + offset) % len(links)
        started = time.monotonic()
        try:
            await asyncio.wait_for(_fresh_parse(platform, parse, links[index]), _probe_timeout(platform))
            _turn[platform] = index + 1
            return True, "", (time.monotonic() - started) * 1000
        except asyncio.TimeoutError as err:
            reason, where = "timeout", stages.describe(err)
        except Exception as err:  # noqa: BLE001
            reason, where = classify(err).reason, stages.describe(err)
        ms = (time.monotonic() - started) * 1000
        if reason not in _LINK_ROT:
            _turn[platform] = index
            log.warning("状态自检：%s 失败 sample=%d reason=%s ms=%.0f %s", platform, index + 1, reason, ms, where)
            return False, reason, ms
        log.warning("状态自检：%s 的第 %d 条自检链接失效了，换一条", platform, index + 1)
        reason = "canary"
    return False, reason, ms


async def _probe_youtube_media(info: VideoInfo) -> None:
    """只读 1 KB 并关闭连接，不能把仅能列出清晰度、实际下载 403 的结果报成正常。"""
    from .convert import youtube_native

    await youtube_native.check_media(info)


async def run_once(parse) -> None:
    for platform, links in probe_links().items():
        if not links or not await asyncio.to_thread(_due, platform, time.time()):
            continue
        ok, reason, ms = await probe_one(platform, links, parse)
        with contextlib.suppress(Exception):
            await asyncio.to_thread(record, platform, ok, reason, ms)
        if reason == "canary":
            log.warning("状态自检：%s 的自检链接全部失效，请在 PARSE_VIDEO_STATUS_PROBES 里换一条", platform)
    try:
        await alerts.check(await asyncio.to_thread(recent_runs))
    except Exception:  # noqa: BLE001 - 告警发不出去不能拖垮自检，下一轮再试
        log.exception("自检告警失败")


def recent_runs(per_platform: int = 3) -> dict[str, list[tuple[bool, str]]]:
    """每个平台最近几轮自检的 (成功, 原因)，新的在前；给 alerts.check 判断连续失败。"""
    out: dict[str, list[tuple[bool, str]]] = {}
    with _db() as conn:
        for (platform,) in conn.execute("SELECT DISTINCT platform FROM probes WHERE ts > ?", (time.time() - 86400,)):
            rows = conn.execute(
                "SELECT ok, reason FROM probes WHERE platform = ? ORDER BY ts DESC LIMIT ?", (platform, per_platform)
            ).fetchall()
            out[platform] = [(bool(ok), reason) for ok, reason in rows]
    return out


async def loop(parse) -> None:
    """后台任务：每 INTERVAL 秒自检一轮，顺手清掉过期记录。"""
    await asyncio.sleep(FIRST_DELAY)
    while True:
        with contextlib.suppress(Exception):
            await run_once(parse)
        with contextlib.suppress(Exception):
            await asyncio.to_thread(prune)
        await asyncio.sleep(INTERVAL * (1 + random.random() * JITTER))


def prune() -> int:
    with _db() as conn:
        return conn.execute("DELETE FROM probes WHERE ts < ?", (time.time() - RETENTION_DAYS * 86400,)).rowcount


# --------------------------------------------------------------------------- 页面数据


def _day(ts: float) -> int:
    return int((ts + TZ_OFFSET) // 86400)


def _user_stats(since: float) -> dict[str, dict]:
    """真实用户近 7 天按平台的解析次数和成功率（作品删了、链接贴错这类不算平台的账）。"""
    if not stats.DB_PATH.exists():
        return {}
    marks = ",".join("?" * len(_USER_SIDE))
    with stats._db() as conn:
        rows = conn.execute(
            f"SELECT source, COUNT(*), SUM(ok) FROM audience_events "
            "WHERE audience = 'human' AND kind = 'parse' AND ts >= ? "
            f"AND reason NOT IN ({marks}) GROUP BY source",
            (since, *_USER_SIDE),
        ).fetchall()
    return {s: {"n": n, "ok": ok or 0} for s, n, ok in rows}


def snapshot(now: float | None = None) -> dict:
    """/status 页要的全部数据。"""
    now = now or time.time()
    since = now - DAYS * 86400
    rows = []
    if DB_PATH.exists():
        with _db() as conn:
            rows = conn.execute(
                "SELECT ts, platform, ok, reason, ms FROM probes WHERE ts >= ? ORDER BY ts", (since,)
            ).fetchall()
    users = _user_stats(now - 7 * 86400)
    today = _day(now)
    days = list(range(today - DAYS + 1, today + 1))
    out = []
    for p in PLATFORMS:
        mine = [r for r in rows if r[1] == p.key and r[3] != "canary"]
        last = mine[-1] if mine else None
        week = [r for r in mine if r[0] >= now - 7 * 86400]
        per_day = {d: [0, 0] for d in days}
        for ts, _, ok, _, _ in mine:
            if (d := _day(ts)) in per_day:
                per_day[d][0] += 1
                per_day[d][1] += ok
        ok_ms = [r[4] for r in week if r[2]]
        u = users.get(p.source) if p.source else None
        out.append(
            {
                "platform": p,
                "last": {"ts": last[0], "ok": bool(last[2]), "reason": last[3], "ms": last[4]} if last else None,
                "week_n": len(week),
                "week_ok": sum(r[2] for r in week),
                "median_ms": int(statistics.median(ok_ms)) if ok_ms else 0,
                "days": [{"day": d, "n": per_day[d][0], "ok": per_day[d][1]} for d in days],
                "users": u if u and u["n"] else None,
            }
        )
    checked = [x for x in out if x["last"]]
    return {
        "now": now,
        "platforms": out,
        "checked_at": max((x["last"]["ts"] for x in checked), default=0),
        "down": [x["platform"].label for x in checked if not x["last"]["ok"]],
        "n_checked": len(checked),
    }


def bj_time(ts: float, now: float | None = None) -> str:
    """北京时间：今天的只写几点几分，往前的带上日期。"""
    t = time.gmtime(ts + TZ_OFFSET)
    if _day(ts) == _day(now or time.time()):
        return f"{t.tm_hour:02d}:{t.tm_min:02d}"
    return f"{t.tm_mon} 月 {t.tm_mday} 日 {t.tm_hour:02d}:{t.tm_min:02d}"


def day_label(day: int) -> str:
    t = time.gmtime(day * 86400)
    return f"{t.tm_mon} 月 {t.tm_mday} 日"


def spaced(label: str) -> str:
    """中文里夹英文名前后空一格：「去解析 YouTube 链接」「去解析抖音链接」。"""
    return f" {label} " if label[:1].isascii() else label


def headline(snap: dict) -> str:
    """页面第一句话，也拿去当 description：搜索结果里直接看到现在的状态。"""
    n = snap["n_checked"]
    if not n:
        return "自检数据还在收集中：服务启动 5 分钟后开始第一轮，之后每小时一次。"
    when = bj_time(snap["checked_at"], snap["now"])
    if not snap["down"]:
        return f"{when} 检测：{n} 个平台全部能正常解析。"
    down = "、".join(snap["down"])
    gap = " " if down[-1:].isascii() else ""  # 「YouTube 解析失败」「抖音图文解析失败」
    return f"{when} 检测：{down}{gap}解析失败，其余 {n - len(snap['down'])} 个正常。"
