"""从真实用户的解析成败里尽早发现平台故障，补每小时自检的空档。

自检一小时一轮、连续三轮失败才告警，平台改版后要两三个小时才知道。抖音这类用量大的平台，
几分钟内就有好几个人解析失败，用 CUSUM（累积和检验）就能看出来：失败加分、成功扣分，
分数不低于 0，累到 THRESHOLD 告警，扣回 0 算恢复。

- 每次从统计库重放最近 WINDOW 秒的事件，不另存分数：进程重启不丢，稍后才认定为真人的事件也能补进来。
- 只看高可信真人；作品删了、要登录、缓存命中这类说明不了平台好坏的结果不计。
- 同一个人反复试同一条坏链接只算一次失败，至少 MIN_PEOPLE 个人失败才告警。
- 用量太小或平时失败率就高的平台不看，等攒够次数还不如自检快，仍由自检负责。
"""

from __future__ import annotations

import asyncio
import logging
import math
import statistics
import time
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from . import alerts, audience, stats

log = logging.getLogger(__name__)

INTERVAL = 120
WINDOW = 24 * 3600
BASELINE = 7 * 86400  # WINDOW 之前的这么久用来估平时的失败率

FAULT_RATE = 0.5  # 要尽快发现的故障：一半解析失败
MIN_NORMAL_RATE = 0.02  # 平时几乎不失败的平台也按 2% 算，免得一两次偶然失败就加很多分
MAX_NORMAL_RATE = 0.1
MIN_EVENTS = 400  # 一周不到这么多次的平台不看
# 越高误报越少、发现越慢。按 2026-12 的用量模拟（到达均匀、失败互相独立）：抖音全挂中位 6 分钟告警，小红书约 50 分钟，
# 平时失败率 1%~3% 时一年误报不到一次
THRESHOLD = 12.0
MIN_PEOPLE = 3
SAME_PERSON_SECONDS = 600

# 和自检告警同一口径：解析出错、没拿到内容、超时、连不上、被拦
_FAULTS = ("parse", "empty", "timeout", "network", "blocked")

Event = tuple[float, str, bool]  # 时间、哈希后的 IP、是否成功


@dataclass
class Cusum:
    """一个平台的累积和。normal_rate 是平时的失败率。"""

    normal_rate: float
    score: float = 0.0
    alarmed: bool = False
    _failed_at: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._up = math.log(FAULT_RATE / self.normal_rate)
        self._down = math.log((1 - FAULT_RATE) / (1 - self.normal_rate))

    def add(self, ts: float, person: str, ok: bool) -> None:
        if ok:
            self.score = max(0.0, self.score + self._down)
            if self.score == 0:
                self.alarmed = False
                self._failed_at.clear()
            return
        if ts - self._failed_at.get(person, -math.inf) < SAME_PERSON_SECONDS:
            return
        self._failed_at[person] = ts
        # 封顶：故障拖得再久，修好后也只要十几次成功就能恢复
        self.score = min(THRESHOLD, self.score + self._up)
        if self.score >= THRESHOLD and len(self._failed_at) >= MIN_PEOPLE:
            self.alarmed = True


def normal_rate(days: list[tuple[int, int]]) -> float | None:
    """平时的失败率，days 是每天的 (次数, 失败次数)；次数太少或平时就常失败的平台返回 None，不判断。

    取各天失败率的中位数：故障拖过一天、混进基准以后，不会把失败当成常态而误报恢复。
    """
    if sum(n for n, _ in days) < MIN_EVENTS:
        return None
    rate = statistics.median(failed / n for n, failed in days)
    return max(MIN_NORMAL_RATE, rate) if rate <= MAX_NORMAL_RATE else None


def in_trouble(events: Iterable[Event], rate: float) -> bool:
    """按时间顺序重放事件，返回最后是否处在故障中。"""
    cusum = Cusum(rate)
    for ts, person, ok in events:
        cusum.add(ts, person, ok)
    return cusum.alarmed


def _load(now: float) -> dict[str, tuple[float, list[Event]]]:
    """{平台: (平时失败率, 最近的事件)}，只含够格判断的平台。"""
    marks = ",".join("?" * len(_FAULTS))
    wanted = f"kind = 'parse' AND source != '' AND (ok = 1 AND reason != 'cache' OR ok = 0 AND reason IN ({marks}))"
    table = audience.event_table("human")
    since = now - WINDOW
    with stats._db() as conn:
        baseline = conn.execute(
            f"SELECT source, COUNT(*), SUM(1 - ok) FROM {table} WHERE {wanted} AND ts >= ? AND ts < ? "
            "GROUP BY source, CAST((? - ts) / 86400 AS INTEGER)",
            (*_FAULTS, since - BASELINE, since, since),
        ).fetchall()
        rows = conn.execute(
            f"SELECT source, ts, ip, ok FROM {table} WHERE {wanted} AND ts >= ? ORDER BY ts", (*_FAULTS, since)
        ).fetchall()
    days: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for source, n, failed in baseline:
        days[source].append((n, failed))
    watched = {source: (rate, []) for source, counts in days.items() if (rate := normal_rate(counts)) is not None}
    for source, ts, person, ok in rows:
        if source in watched:
            watched[source][1].append((ts, person, bool(ok)))
    return watched


def troubled(now: float | None = None) -> list[str]:
    """现在解析大面积失败的平台。"""
    if not stats.DB_PATH.exists():
        return []
    return [source for source, (rate, events) in _load(now or time.time()).items() if in_trouble(events, rate)]


def enabled() -> bool:
    return stats.enabled() and alerts.enabled()


async def loop() -> None:
    while True:
        await asyncio.sleep(INTERVAL)
        try:
            await alerts.check_users(await asyncio.to_thread(troubled))
        except Exception:  # noqa: BLE001 - 查不了或发不出去，下一轮再试
            log.exception("用户解析告警失败")
