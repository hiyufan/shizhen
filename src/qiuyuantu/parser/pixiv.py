"""匿名读取 Pixiv 公开作品；目录与纯文本保持独立结果语义。

自部署者可以另配自己的账号读取登录可见的作品，默认关闭，条件见 account_cookie。
"""

from __future__ import annotations

import contextlib
import functools
import logging
import os
import re
from urllib.parse import urljoin, urlparse

import httpx

from .base import BaseParser, FormatInfo, ImgInfo, MediaAsset, TextDocument, VideoAuthor, VideoInfo
from .errors import ParseError
from .pixiv_catalog import PixivCatalog
from .pixiv_links import ROOT, PixivLink, classify_link, safe_media

log = logging.getLogger(__name__)

SENSITIVE_LEVEL = 4  # sl 达到 4 时，Pixiv 不给未登录访客图片地址


def account_cookie() -> str:
    """自部署者的 Pixiv 登录 Cookie。没开整站登录就当没配，免得任何访客都能借这个账号取限制级内容。"""
    cookie = os.getenv("PARSE_VIDEO_PIXIV_COOKIE", "").strip()
    if cookie and not (os.getenv("PARSE_VIDEO_USERNAME") and os.getenv("PARSE_VIDEO_PASSWORD")):
        _warn_public_site()
        return ""
    return cookie


@functools.cache
def _warn_public_site() -> None:
    log.warning("没有设置 PARSE_VIDEO_USERNAME / PARSE_VIDEO_PASSWORD，已忽略 PARSE_VIDEO_PIXIV_COOKIE")


class Pixiv(PixivCatalog, BaseParser):
    def __init__(self) -> None:
        self._cookie = ""  # 只在匿名读不到作品后填上，之后同一作品的分页和帧包沿用

    def get_default_headers(self) -> dict[str, str]:
        return {"User-Agent": self.ua("windows"), "Referer": ROOT + "/"}

    async def api(self, path: str, **kw):
        if self._cookie:
            kw["headers"] = {**self.get_default_headers(), "Cookie": self._cookie}
        data = await self.get_json(ROOT + path, **kw)
        if not isinstance(data, dict) or data.get("error") is not False:
            raise ParseError("restricted", "Pixiv 未提供这条公开内容")
        return data.get("body")

    async def _work(self, path: str, *, novel: bool = False) -> dict:
        """先匿名读；只有登录才可见的作品才用上账号，减少账号的请求量。"""
        body = await self.api(path)
        if not _needs_account(body):
            return body
        self._cookie = account_cookie()
        if not self._cookie:
            raise ParseError("account_only", _account_reason(body, novel=novel))
        try:
            body = await self.api(path)
        except httpx.HTTPStatusError as err:
            if err.response.status_code != 401:
                raise
            raise ParseError("account_only", "服务器上配置的 Pixiv 登录已失效") from err
        if _hidden(body):
            raise ParseError("account_only", "配置的 Pixiv 账号看不到这件作品，请检查它的浏览范围设置")
        return body

    async def parse_share_url(self, share_url: str) -> VideoInfo:
        link = classify_link(share_url)
        if link.kind == "redirect":
            target = urljoin(share_url, await self.redirect_target(share_url))
            link = classify_link(target)
            if link.kind != "user":
                raise ParseError("unsupported", "作者短链没有返回公开主页")
            share_url = target
        if link.kind == "file":
            return await self._file(share_url)
        if link.kind in {"artwork", "unlisted"}:
            return await self.artwork(link)
        if link.kind == "novel":
            return await self.novel(link.ident)
        return await self.catalog(link, share_url)

    async def parse_video_id(self, video_id: str) -> VideoInfo:
        return await self.parse_share_url(ROOT + "/artworks/" + video_id)

    async def _file(self, url: str) -> VideoInfo:
        path = urlparse(url).path
        if match := re.search(r"/([0-9]+)_ugoira[0-9]+x[0-9]+\.zip$", path):
            info = await self.parse_video_id(match[1])
            if not any(asset.url == url for asset in info.assets):
                raise ParseError("unsupported", "帧包与当前作品不匹配，请复制作品链接")
            return info
        if not safe_media(url) or not re.search(r"\.(?:jpe?g|png|gif|webp)$", path, re.I):
            raise ParseError("unsupported", "请复制 Pixiv 作品链接")
        # 缩略图、详情页大图（img-master、custom-thumb 等）的文件名以作品 ID 开头，换成整件作品的原图；
        # 作品读不到（如 R-18）时退回这张文件本身，它本来就是用户手里的地址。
        thumb = re.match(r"([1-9][0-9]{0,19})(?:-[0-9a-zA-Z]+)?_p[0-9]+_", path.rsplit("/", 1)[-1])
        if thumb and "/img-original/" not in path:
            with contextlib.suppress(ParseError):
                info = await self.parse_video_id(thumb[1])
                info.notice = info.notice or "这是缩略图地址，已换成整件作品的原图。"
                return info
        return VideoInfo(
            "",
            url,
            title="Pixiv",
            images=[ImgInfo(url)],
            page_url=url,
            notice="这是单个图片文件；需要整篇作品时，请复制作品链接。",
        )

    async def artwork(self, link: PixivLink) -> VideoInfo:
        suffix = "unlisted/" if link.kind == "unlisted" else ""
        body = await self._work("/ajax/illust/" + suffix + link.ident)
        ident = str(body.get("illustId") or body.get("id") or "")
        if not ident.isdecimal() or (link.kind == "artwork" and ident != link.ident):
            raise ParseError("parse", "作品身份不匹配")
        require_public(body)
        original = safe_media((body.get("urls") or {}).get("original"))
        if not original:
            raise ParseError("restricted", "Pixiv 没有提供原始图片")
        page = ROOT + "/artworks/" + ("unlisted/" + link.ident if suffix else ident)
        info = VideoInfo(
            "",
            safe_media((body.get("urls") or {}).get("regular")) or original,
            title=str(body.get("title") or ident),
            author=author(body),
            page_url=page,
        )
        if body.get("illustType") == 2:
            if not _image_identity(original, ident):
                raise ParseError("parse", "动画首帧与作品不匹配")
            await self._animation(info, ident, suffix + link.ident)
            # 独立原图可能大于帧包中的帧；另列首帧，不把它冒充完整动画。
            info.assets.append(MediaAsset(original, "首帧原图", "image", original))
            return info
        count = body.get("pageCount")
        if type(count) is not int or not 1 <= count <= 500:
            raise ParseError("too_large", "图集超过 500 页或页数无效")
        pages = (
            [{"urls": {"original": original}}]
            if count == 1
            else await self.api("/ajax/illust/" + suffix + link.ident + "/pages")
        )
        if not isinstance(pages, list) or len(pages) != count:
            raise ParseError("parse", "图集页数不完整")
        info.images = [ImgInfo(safe_media((row.get("urls") or {}).get("original"))) for row in pages]
        if not all(image.url and _image_identity(image.url, ident) for image in info.images):
            raise ParseError("parse", "图集图片与作品不匹配")
        return info

    async def _animation(self, info: VideoInfo, ident: str, endpoint: str) -> VideoInfo:
        body = await self.api("/ajax/illust/" + endpoint + "/ugoira_meta")
        frames = animation_frames(body.get("frames"))
        urls = list(dict.fromkeys(body.get(key) for key in ("originalSrc", "src") if body.get(key)))
        for index, url in enumerate(urls):
            if not safe_media(url) or not re.search(rf"/{ident}_ugoira[0-9]+x[0-9]+\.zip$", urlparse(url).path):
                raise ParseError("parse", "动画帧包与作品不匹配")
            info.assets.append(MediaAsset(url, "帧包" if index == 0 else "预览帧包", "archive", info.cover_url, "zip"))
        if not urls:
            raise ParseError("restricted", "Pixiv 没有提供动画帧包")
        info.animation_frames = frames
        info.duration = sum(frame["delay"] for frame in frames) / 1000
        if len(frames) <= 600 and info.duration <= 30:
            info.formats = [FormatInfo(label="MP4", format_spec="pixiv-ugoira", ext="mp4")]
        info.notice = "帧包与时序文件一起保存才能还原动画；帧包尺寸可能小于独立原始图片。"
        if not info.formats:
            info.notice = "这段动画超过转换限制，可以下载帧包与时序文件。"
        return info

    async def novel(self, ident: str) -> VideoInfo:
        body = await self._work("/ajax/novel/" + ident, novel=True)
        if str(body.get("id")) != ident:
            raise ParseError("parse", "小说身份不匹配")
        require_public(body)
        content = body.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ParseError("restricted", "Pixiv 未提供小说正文")
        if len(content.encode("utf-8")) > 1_000_000:
            raise ParseError("too_large", "小说正文超过 1 MB")
        page = ROOT + "/novel/show.php?id=" + ident
        title = str(body.get("title") or ident)
        info = VideoInfo(
            "",
            safe_media(body.get("coverUrl")),
            title=title,
            author=author(body),
            page_url=page,
            documents=[TextDocument(title, content)],
            content_kind="document",
            notice="TXT 保留 Pixiv 原文标记；封面、上传插图与引用作品分别列出。",
        )
        if info.cover_url:
            info.assets.append(MediaAsset(info.cover_url, "封面"))
        embedded = body.get("textEmbeddedImages") or {}
        for index, image in enumerate(embedded.values()):
            if url := safe_media((image.get("urls") or {}).get("original")):
                info.assets.append(MediaAsset(url, str(index + 1)))
        from .pixiv_catalog import novel_references

        info.entries = novel_references(content)
        return info


def _hidden(body: dict) -> bool:
    """作品在，但没给图片地址或小说正文。"""
    return not ((body.get("urls") or {}).get("original") or body.get("content"))


def _adult(body: dict) -> bool:
    return str(body.get("xRestrict", 0)) != "0"


def _sensitive(body: dict) -> bool:
    level = str(body.get("sl") or 0)
    return level.isdecimal() and int(level) >= SENSITIVE_LEVEL


def _needs_account(body: dict) -> bool:
    if str(body.get("restrict", 0)) != "0":
        return False  # 作者限定的读者，有账号也不读
    return _adult(body) or (_hidden(body) and (_sensitive(body) or body.get("isLoginOnly") is True))


def _account_reason(body: dict, *, novel: bool) -> str:
    if _adult(body):
        return "这是 R-18 内容，Pixiv 只向登录并开启成人内容显示的账号提供"
    if _sensitive(body):
        if novel:
            return "Pixiv 把这篇小说标为敏感内容，登录后才能阅读正文"
        return "Pixiv 把这件作品标为敏感内容，只向登录的账号提供原图"
    return "作者把这件作品设成了登录后才能看"


def require_public(body: dict) -> None:
    if str(body.get("restrict", 0)) != "0":
        raise ParseError("restricted", "作者只向部分用户公开了这条内容")


def author(body: dict) -> VideoAuthor:
    return VideoAuthor(str(body.get("userId") or ""), str(body.get("userName") or ""))


def _image_identity(url: str, ident: str) -> bool:
    return bool(
        re.match(
            re.escape(ident) + r"(?:-[a-zA-Z0-9]+)?_(?:p[0-9]+|ugoira[0-9]+)\.", urlparse(url).path.rsplit("/", 1)[-1]
        )
    )


def animation_frames(rows) -> list[dict]:
    if not isinstance(rows, list) or not 1 <= len(rows) <= 10_000:
        raise ParseError("too_large", "动画帧数超过限制")
    frames = []
    for row in rows:
        if not isinstance(row, dict):
            raise ParseError("parse", "动画帧列表无效")
        name, delay = row.get("file"), row.get("delay")
        if not isinstance(name, str) or not re.fullmatch(r"[0-9]{6}\.(?:jpg|jpeg|png|gif)", name):
            raise ParseError("parse", "动画帧文件名无效")
        if type(delay) is not int or not 0 < delay <= 60_000:
            raise ParseError("parse", "动画帧时长无效")
        frames.append({"file": name, "delay": delay})
    if len({row["file"] for row in frames}) != len(frames) or sum(row["delay"] for row in frames) > 600_000:
        raise ParseError("too_large", "动画超过 10 分钟或帧列表重复")
    return frames
