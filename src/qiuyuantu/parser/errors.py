"""结构化的解析错误：前端能据此说人话，而不是统一一句"解析失败"。"""

from __future__ import annotations

import re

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
    "too_large": "这条视频太大，服务器这条线路一次搬不动",
    "offline": "这个直播间现在没有在直播",
    "parse": "平台页面结构变了，解析器需要更新",
}


class ParseError(Exception):
    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason if reason in REASONS else "parse"
        self.detail = detail
        super().__init__(REASONS[self.reason] + (f"（{detail}）" if detail else ""))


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
    name = exc.__class__.__name__
    text = f"{name}: {exc}"
    if name in ("TimeoutError", "ReadTimeout", "ConnectTimeout", "PoolTimeout"):
        return ParseError("timeout")
    if "中继" in text:
        return ParseError("network", str(exc)[:80])
    if name in ("ConnectError", "RemoteProtocolError", "ProxyError", "NetworkError"):
        return ParseError("network")
    for reason, pattern in _RULES:
        if pattern.search(text):
            return ParseError(reason)
    return ParseError("parse", str(exc)[:120])
