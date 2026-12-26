"""诚品线上单个商品。相册原图、详情图和嵌入视频来自公开商品资料。"""

import asyncio
import re
from urllib.parse import urlsplit

import httpx
from lxml import html

from ..convert import config
from ..utils import create_async_client
from .base import BaseParser, ContentEntry, ImgInfo, MediaAsset, VideoInfo
from .errors import ParseError

_SITE = "https://www.eslite.com/"
_PRODUCT = re.compile(r"/product/([0-9]+)/?")
_MEDIA_HOSTS = {"s.eslite.com", "s2.eslite.com"}


def _media_url(value: str) -> str:
    url = "https:" + value if value.startswith("//") else value
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc.lower() not in _MEDIA_HOSTS:
        return ""
    return parsed._replace(fragment="").geturl()


def _gallery(product: dict) -> list[str]:
    photos = sorted(product.get("photos") or [], key=lambda row: row["position"])
    images = []
    for photo in photos:
        if not photo.get("is_active", True):
            continue
        for key in ("original_path", "large_path", "medium_path", "small_path"):
            if url := _media_url(photo.get(key) or ""):
                images.append(url)
                break
    return images


def _details(product: dict) -> tuple[list[str], list[str], list[str]]:
    from ..convert.youtube_native import video_id

    images, videos, embeds = [], [], []
    parts = [item.get("description") for item in product.get("descriptions") or []]
    parts.extend(item.get("html") for item in product.get("product_attachments") or [])
    for part in parts:
        if not part or "<" not in part:
            continue
        fragment = html.fragment_fromstring(part, create_parent=True)
        for node in fragment.iter("img", "video", "source", "iframe"):
            src = (node.get("src") or "").strip()
            if node.tag == "iframe":
                if ident := video_id(src):
                    embeds.append(ident)
            elif url := _media_url(src):
                if node.tag == "img":
                    images.append(url)
                elif urlsplit(url).path.lower().endswith(".mp4"):
                    videos.append(url)
    return images, list(dict.fromkeys(videos)), list(dict.fromkeys(embeds))


async def _unique_images(gallery: list[str], details: list[str]) -> list[str]:
    # 详情会把相册文件换个名字再上传一次。只在有额外详情图时比对 CDN 文件标识，不下载整组原图。
    urls = list(dict.fromkeys([*gallery, *details]))
    if len(urls) < 2 or not set(details).difference(gallery):
        return urls
    limit = asyncio.Semaphore(4)
    async with create_async_client(timeout=3, headers={"User-Agent": config.DESKTOP_UA}) as client:

        async def fingerprint(url: str):
            try:
                async with limit:
                    response = await client.head(url)
            except httpx.HTTPError:
                return url
            tag = response.headers.get("etag")
            if response.is_success and tag and not tag.startswith("W/"):
                return tag, response.headers.get("content-length")
            return url

        keys = await asyncio.gather(*(fingerprint(url) for url in urls))
    unique = {}
    for key, url in zip(keys, urls, strict=True):
        unique.setdefault(key, url)
    return list(unique.values())


class Eslite(BaseParser):
    async def parse_share_url(self, share_url: str) -> VideoInfo:
        page = urlsplit(share_url)
        match = _PRODUCT.fullmatch(page.path)
        if page.hostname not in {"www.eslite.com", "eslite.com"} or not match:
            raise ParseError("unsupported", "请使用诚品线上单个商品的链接")
        return await self.parse_video_id(match[1])

    async def parse_video_id(self, video_id: str) -> VideoInfo:
        if not re.fullmatch(r"[0-9]+", video_id):
            raise ParseError("unsupported")
        product = await self.get_json(
            f"https://athena.eslite.com/api/v1/products/{video_id}",
            headers={"User-Agent": config.DESKTOP_UA, "Referer": _SITE},
        )
        if product.get("product_guid") != video_id:
            raise ParseError("parse", "诚品没有返回对应商品的信息")
        details, videos, embeds = _details(product)
        images = await _unique_images(_gallery(product), details)
        if not images and not videos and not embeds:
            raise ParseError("empty")
        return VideoInfo(
            title=product.get("name") or "",
            page_url=f"{_SITE}product/{video_id}",
            video_url=videos[0] if len(videos) == 1 else "",
            cover_url=images[0] if images else "",
            images=[ImgInfo(url=url) for url in images],
            assets=[MediaAsset(url=url, kind="video", ext="mp4") for url in videos] if len(videos) > 1 else [],
            entries=[
                ContentEntry(url=f"https://www.youtube.com/watch?v={ident}", kind="video", title=f"YouTube · {number}")
                for number, ident in enumerate(embeds, 1)
            ],
        )
