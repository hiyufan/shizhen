"""百度贴吧帖子（tieba.baidu.com/p/<id>）：取楼主发的图片和视频。

网页版帖子对机房 IP 一律返回「百度安全验证」（2026-12 实测），所以改用贴吧 App 读帖子的接口：
请求和响应都是 protobuf，不带账号、签名和 Cookie 就能读公开帖子。海外直连可用，不在 utils.CN_SOURCES 里。

每条图片有三档：cdn_src（宽 720）、big_cdn_src（宽 960–1920）和 origin_src（平台保存的原图），下载取最后一档。
地址里的 tbpicau 是带日期的签名，去掉就取不到；图床不校验 Referer。
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

from ..protobuf import encode, fields
from ..utils import gather_or_cancel
from . import mp4_probe
from .base import BaseParser, FormatInfo, ImgInfo, MediaAsset, VideoAuthor, VideoInfo
from .errors import ParseError

API = "https://tiebac.baidu.com/c/f/pb/page?cmd=302001"
# 接口按客户端版本决定返回的结构，换版本前要重新核对下面的字段号
CLIENT_VERSION = "12.64.1.1"
ANDROID = 2
PAGE_SIZE = 30
MAX_PAGES = 3
LONG_THREAD = "帖子较长，只取了楼主前 90 楼里的图片和视频。"  # PAGE_SIZE × MAX_PAGES
DELETED = 4
PROBE_SECONDS = 3

_PATH = re.compile(r"/p/(\d{1,20})(?:/|$)")
_IMAGE_TYPES = {3, 20}
_VIDEO_TYPE = 5


@dataclass
class _Page:
    title: str = ""
    total: int = 1
    author: VideoAuthor = field(default_factory=VideoAuthor)
    contents: list[dict] = field(default_factory=list)


def thread_id(url: str) -> str:
    parsed = urlparse(url)
    if match := _PATH.search(parsed.path):
        return match.group(1)
    query = parse_qs(parsed.query)
    ident = (query.get("kz") or query.get("tid") or [""])[0]
    return ident if re.fullmatch(r"[0-9]{1,20}", ident) else ""


def _message(data: bytes | None) -> dict[int, list]:
    """字段号 -> 出现过的值；缺的字段按空消息处理。"""
    grouped: dict[int, list] = {}
    for number, value in fields(data or b""):
        grouped.setdefault(number, []).append(value)
    return grouped


def _child(message: dict[int, list], number: int) -> dict[int, list]:
    return _message(message.get(number, [b""])[0])


def _text(message: dict[int, list], number: int) -> str:
    value = message.get(number, [b""])[0]
    return value.decode("utf-8", "replace").strip() if isinstance(value, bytes) else ""


def _number(message: dict[int, list], number: int) -> int:
    value = message.get(number, [0])[0]
    return value if isinstance(value, int) else 0


def _https(url: str) -> str:
    return "https://" + url[7:] if url.startswith("http://") else url


def _request(ident: str, page: int) -> bytes:
    common = encode([(1, ANDROID), (2, CLIENT_VERSION)])
    # 4 帖子 ID、5 只看楼主、13 每页楼数、18 页码、25 客户端信息
    data = encode([(4, int(ident)), (5, 1), (13, PAGE_SIZE), (18, page), (25, common)])
    return encode([(1, data)])


def _read(body: bytes) -> _Page:
    try:
        return _parse(body)
    except ValueError as exc:
        raise ParseError("parse", "贴吧返回的帖子数据读不出来") from exc


def _parse(body: bytes) -> _Page:
    root = _message(body)
    error = _child(root, 1)
    if code := _number(error, 1):
        if code == DELETED:
            raise ParseError("deleted", "贴吧提示帖子可能已被删除")
        raise ParseError("parse", f"贴吧返回 {code} {_text(error, 2)}".strip())
    data = _child(root, 2)
    thread = _child(data, 8)
    user = _child(thread, 18)
    contents = [_message(raw) for post in data.get(6, []) for raw in _message(post).get(5, [])]
    uid = _number(user, 2)
    return _Page(
        title=_text(thread, 3),
        total=max(1, _number(_child(data, 3), 5)),
        author=VideoAuthor(uid=str(uid) if uid else "", name=_text(user, 4) or _text(user, 3)),
        contents=contents,
    )


def _images(contents: list[dict]) -> list[ImgInfo]:
    images: dict[str, ImgInfo] = {}
    for item in contents:
        if _number(item, 1) not in _IMAGE_TYPES:
            continue
        small, big, origin = (_https(_text(item, number)) for number in (8, 9, 25))
        if url := origin or big or small:
            images.setdefault(url.split("?", 1)[0], ImgInfo(url=url, preview_url=small or big))
    return list(images.values())


def _videos(contents: list[dict]) -> list[dict]:
    videos: dict[str, dict] = {}
    for item in contents:
        url = _https(_text(item, 3))
        if _number(item, 1) == _VIDEO_TYPE and url:
            videos.setdefault(
                url.split("?", 1)[0], {"url": url, "cover": _https(_text(item, 4)), "duration": _number(item, 13)}
            )
    return list(videos.values())


async def _probe(url: str) -> FormatInfo | None:
    # 元数据可能在文件尾部，要多读一次；只为标清晰度，不让用户多等
    try:
        return await asyncio.wait_for(mp4_probe.probe(url), PROBE_SECONDS)
    except asyncio.TimeoutError:
        return None


async def _apply_videos(info: VideoInfo, videos: list[dict]) -> None:
    if len(videos) == 1:
        video = videos[0]
        info.video_url, info.cover_url = video["url"], video["cover"] or info.cover_url
        info.duration = video["duration"]
        # 接口里的宽高是上传时的尺寸，给的地址是转码后的文件（实测标 960×480、实际 854×426），以文件为准
        if actual := await _probe(video["url"]):
            info.width, info.height = actual.width, actual.height
            info.video_fps, info.video_bitrate, info.video_codec = actual.fps, actual.bitrate, actual.codec
        return
    # 几个视频互相独立，不是同一视频的清晰度，逐个列出
    info.assets = [MediaAsset(url=v["url"], kind="video", cover_url=v["cover"], ext="mp4") for v in videos]


class TieBa(BaseParser):
    async def parse_share_url(self, share_url: str) -> VideoInfo:
        ident = thread_id(share_url)
        if not ident:
            raise ParseError("unsupported", "请使用贴吧单个帖子的链接，不支持吧主页和个人主页")
        return await self.parse_video_id(ident)

    async def _page(self, ident: str, page: int) -> _Page:
        response = await self.fetch(
            "POST",
            API,
            headers={**self.get_default_headers(), "x_bd_data_type": "protobuf"},
            files={"data": ("file", _request(ident, page))},
        )
        return _read(response.content)

    async def parse_video_id(self, video_id: str) -> VideoInfo:
        first = await self._page(video_id, 1)
        rest = await gather_or_cancel(
            *(self._page(video_id, page) for page in range(2, min(first.total, MAX_PAGES) + 1))
        )
        contents = [item for page in (first, *rest) for item in page.contents]
        images, videos = _images(contents), _videos(contents)
        if not images and not videos:
            raise ParseError("empty", "楼主没有在这个帖子里发图片或视频")
        info = VideoInfo(
            video_url="",
            cover_url=images[0].url if images else videos[0]["cover"],
            title=first.title[:120],
            images=images,
            author=first.author,
            page_url=f"https://tieba.baidu.com/p/{video_id}",
        )
        await _apply_videos(info, videos)
        if first.total > MAX_PAGES:
            info.notice = LONG_THREAD
        return info
