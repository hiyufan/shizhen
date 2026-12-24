"""小黑盒帖子图文（www.xiaoheihe.cn/app/bbs/link/<id>）：读网页源码里的静态正文，下载原图。

站方给搜索引擎准备的静态正文（<article id="post-static">）只有电脑版 UA 能拿到，手机 UA 会跳到
另一个没有正文的分享页。站点地图里收录的帖子才有静态正文，2026-12 时约 23 万篇（2025-01 起）；
其余帖子的数据接口要设备指纹，机房 IP 还会弹验证码，这里不绕过，直接说明取不到。

正文里的图是缩略图：<图片>/thumb.png?imageMogr2/…，去掉处理参数和 /thumb 就是原图 <图片>.png
（2026-12 实测 46 张都能取到，尺寸不小于缩略图）。海外直连可用，图床不校验 Referer。
"""

from __future__ import annotations

import html
import re
from urllib.parse import parse_qs, urlparse

from .base import BaseParser, ImgInfo, VideoAuthor, VideoInfo
from .errors import ParseError

IMAGE_DOMAIN = "max-c.com"

_ID = r"[0-9a-z]{4,32}"
_PATH = re.compile(rf"/app/bbs/link/({_ID})/?\Z")
_SHARE_PATHS = {"/v3/bbs/app/api/web/share", "/bbs/post_share"}
_ARTICLE = re.compile(r'<article id="post-static"[^>]*>(.*?)</article>', re.S)
_TITLE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S)
_AUTHOR = re.compile(r"<p>([^<]*)</p>\s*<time\b")
_IMAGE = re.compile(r'<img\b[^>]*?\bsrc="([^"]+)"')
_THUMB = re.compile(r"/thumb(\.\w+)\Z")


def post_id(url: str) -> str:
    parsed = urlparse(url)
    if match := _PATH.match(parsed.path):
        return match.group(1)
    if parsed.path.rstrip("/") in _SHARE_PATHS:
        ident = parse_qs(parsed.query).get("link_id", [""])[0]
        return ident if re.fullmatch(_ID, ident) else ""
    return ""


def _image(src: str) -> ImgInfo | None:
    src = html.unescape(src)
    parsed = urlparse(src)
    host = parsed.hostname or ""
    if parsed.scheme != "https" or not (host == IMAGE_DOMAIN or host.endswith("." + IMAGE_DOMAIN)):
        return None
    original = parsed._replace(path=_THUMB.sub(r"\1", parsed.path), query="", fragment="")
    return ImgInfo(url=original.geturl(), preview_url=src)


def _images(article: str) -> list[ImgInfo]:
    images: dict[str, ImgInfo] = {}
    for src in _IMAGE.findall(article):
        if image := _image(src):
            images.setdefault(image.url, image)
    return list(images.values())


def _first(pattern: re.Pattern[str], article: str) -> str:
    match = pattern.search(article)
    return html.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip() if match else ""


class XiaoHeiHe(BaseParser):
    def get_default_headers(self) -> dict[str, str]:
        return {"User-Agent": self.ua("windows")}

    async def parse_share_url(self, share_url: str) -> VideoInfo:
        ident = post_id(share_url)
        if not ident:
            raise ParseError("unsupported", "请使用小黑盒单个帖子的分享链接")
        return await self.parse_video_id(ident)

    async def parse_video_id(self, video_id: str) -> VideoInfo:
        page = f"https://www.xiaoheihe.cn/app/bbs/link/{video_id}"
        match = _ARTICLE.search(await self.get_text(page, follow_redirects=True))
        if not match:
            raise ParseError("restricted", "小黑盒网页没有公开这个帖子的内容，可能已删除或只能在 App 里看")
        article = match.group(1)
        images = _images(article)
        if not images:
            raise ParseError("empty", "这个小黑盒帖子里没有图片，视频暂不支持")
        return VideoInfo(
            video_url="",
            cover_url=images[0].url,
            title=_first(_TITLE, article)[:120],
            images=images,
            author=VideoAuthor(name=_first(_AUTHOR, article)),
            page_url=page,
        )
