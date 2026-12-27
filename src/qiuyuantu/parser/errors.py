"""结构化的解析错误：前端能据此说人话，而不是统一一句"解析失败"。"""

from __future__ import annotations

import math
import re
from urllib.parse import urlparse

import httpx

from ..convert.relay import RelayRateLimited

# reason -> 给用户看的一句话
REASONS = {
    "deleted": "这条内容已经被删除、设为私密，或者链接过期了",
    "login": "这个平台现在要求登录才能看，需要站长给服务器配置 cookies",
    "blocked": "平台暂时限制了服务器的访问，过几分钟再试，或者换个链接",
    "unsupported": "还不支持这个链接的格式",
    "copyright": "番剧、电影、付费课程这类平台版权内容不提供下载",
    "network": "连不上对方平台，稍后再试",
    "timeout": "对方平台响应太慢，稍后再试",
    "empty": "解析成功但没有拿到任何视频或图片",
    "restricted": (
        "平台没有对外提供这条内容的数据，可能是作者限制了分享，也可能要登录才能拿到。"
        "内容本身通常还在，用 App 打开一般能看"
    ),
    "account_only": "平台只向登录的账号提供这条内容，这里取不到",
    "too_large": "这条视频太大，服务器这条线路一次搬不动",
    "offline": "这个直播间现在没有在直播",
    "parse": "平台页面结构变了，解析器需要更新",
}


class ParseError(Exception):
    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason if reason in REASONS else "parse"
        self.detail = detail
        super().__init__(REASONS[self.reason] + (f"（{detail}）" if detail else ""))


class CoolingDown(ParseError):
    """解析暂时受限，retry_after 是建议等待的秒数。"""

    def __init__(self, retry_after: float, *, rate_limited: bool = False) -> None:
        super().__init__("blocked")
        self.retry_after = max(1, math.ceil(retry_after))
        if rate_limited:
            self.args = (f"请求太频繁了，{self.retry_after} 秒后再试",)
            return
        minutes = math.ceil(self.retry_after / 60)
        self.args = (f"这个平台连续拦下了服务器的访问，为避免限制加重已暂停请求，约 {minutes} 分钟后恢复尝试",)


class PlatformBlocked(ParseError):
    """平台拦的是服务器出口，不是某一条作品。只有证据明确时才用：它会计入受限冷却（见 cooldown.py）。"""

    platform_blocked = True

    def __init__(self, detail: str = "") -> None:
        super().__init__("blocked", detail)


# 平台网关拒绝出口时的状态码；作品删除、私密走 404 或正文里的业务码
BLOCK_STATUS = frozenset({403, 412, 429})
# 要整个词组：作品自己的标题里也会有「安全座椅」「实验验证」
_VERIFY_TITLE = re.compile(
    r"安全(?:验证|限制|检测|提示)|人机验证|滑块验证|验证码|^验证$|(?:访问|操作|请求).{0,4}频繁|网络连接异常|captcha",
    re.I,
)
_VERIFY_PATH = re.compile(r"captcha|verify", re.I)


def platform_blocked(exc: BaseException) -> bool:
    """只看明确信号，不用 classify 的文字匹配：报错里带着链接，作品 ID 里碰巧有 403 也会被认成受限。"""
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in BLOCK_STATUS
    return getattr(exc, "platform_blocked", False)


def refuse_blocked(response: httpx.Response, platform: str) -> None:
    """不检查状态码的请求（短链跳转、落地页）用：被网关拒绝时说清楚，别当成作品已删除。"""
    if response.status_code in BLOCK_STATUS:
        raise PlatformBlocked(f"{platform}拒绝了服务器的访问 ({response.status_code})")


def is_verification_page(url: str, title: str) -> bool:
    """跳到了验证页，或标题就是验证 / 安全提示。正文里零星出现「安全」「captcha」不算，普通页面也会有。"""
    return bool(_VERIFY_TITLE.search(title) or _VERIFY_PATH.search(urlparse(url).path))


_RULES: list[tuple[str, re.Pattern[str]]] = [
    # YouTube 的验证提示还带 Sign in / cookies，有时前面还有 Video unavailable。
    ("blocked", re.compile(r"confirm you.{0,3}re not a bot", re.I)),
    ("login", re.compile(r"sign in to confirm your age", re.I)),
    # yt-dlp 只拿到图片帖或视频的预览缩略图时，也可能报没有符合条件的格式。
    (
        "empty",
        re.compile(r"No video formats found|There is no video in this post|Requested format is not available", re.I),
    ),
    (
        "restricted",
        re.compile(
            r"isn't available to everyone|seen by certain audiences|members-only content"
            r"|\[youtube\].*Premieres in\b",
            re.I,
        ),
    ),
    ("unsupported", re.compile(r"\[youtube:tab\].*does not have a .* tab\b", re.I)),
    (
        "deleted",
        re.compile(
            r"status_deleted|作品不见了|已被删除|不存在|undefined|private|removed|unavailable|has been deleted"
            r"|404|没有作品|tombstone|parse video ID|video ID from",
            re.I,
        ),
    ),
    ("login", re.compile(r"sign in|log ?in|login|cookies|authentication|登录|账号|需要.*登录", re.I)),
    (
        "blocked",
        re.compile(
            r"429|too many|rate ?limit|forbidden|403|412|风控|验证|captcha|bot|blocked|access denied"
            r"|encrypt_data_miss|限流|拒绝了服务器",
            re.I,
        ),
    ),
    ("timeout", re.compile(r"timed? ?out|timeout", re.I)),
    ("network", re.compile(r"connect|connection|network|dns|ssl|reset by peer|remote ?protocol", re.I)),
    (
        "unsupported",
        re.compile(r"unsupported|not support|does not have source|无法从 URL|not implemented|暂不支持", re.I),
    ),
]


def classify(exc: BaseException) -> ParseError:
    """把上游 / yt-dlp / httpx 抛出来的各种异常归到几个原因里。"""
    if isinstance(exc, ParseError):
        return exc
    if isinstance(exc, RelayRateLimited):
        return CoolingDown(exc.retry_after, rate_limited=True)
    name = exc.__class__.__name__
    text = f"{name}: {exc}"
    if name in ("TimeoutError", "ReadTimeout", "ConnectTimeout", "PoolTimeout"):
        return ParseError("timeout")
    if "中继" in text:
        return ParseError("network")
    if name in ("ConnectError", "RemoteProtocolError", "ProxyError", "NetworkError"):
        return ParseError("network")
    for reason, pattern in _RULES:
        if pattern.search(text):
            return ParseError(reason)
    return ParseError("parse", str(exc)[:120])
