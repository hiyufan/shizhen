"""Bluesky 帖子（bsky.app/profile/<用户>/post/<id>）：公开接口读帖子，再从作者的数据服务器取上传的原文件。

网页和 App 显示的是 CDN 重新压缩过的图，视频是分段的 HLS。帖子记录里有原文件的编号（cid），
作者所在的数据服务器（PDS）凭它匿名给出原文件，官方服务器会跳到一分钟有效的存储地址，所以结果里
保留跳转前的固定地址。PDS 可以自建，地址从账号的公开身份文档里读；由代理转发时按不可信主机处理。
"""

from __future__ import annotations

import asyncio
import re
from urllib.parse import urlencode, urlparse, urlsplit

import httpx

from . import mp4_probe
from .base import BaseParser, ImgInfo, VideoAuthor, VideoInfo
from .errors import ParseError

API = "https://public.api.bsky.app/xrpc"
BLOB_PATH = "/xrpc/com.atproto.sync.getBlob"
# 查不到作者的数据服务器时用官方入口，托管在官方的账号会由它跳到正确的服务器
DEFAULT_PDS = "https://bsky.social"
PROBE_SECONDS = 3
# 原文件地址看不出是图还是视频。片段不会发给对方，只让本站限流时认出图片，多图帖不占视频的并发名额
IMAGE_MARK = "#image"
THUMBNAIL = "https://cdn.bsky.app/img/feed_thumbnail/plain/"

QUOTED = "以下媒体来自此帖引用的原帖，作者信息保留原作者。"
_LOGIN_ONLY = "!no-unauthenticated"
_POST = re.compile(r"/profile/([A-Za-z0-9.:_%-]{3,253})/post/([A-Za-z0-9._~-]{1,64})/?\Z")
_DID = re.compile(r"did:(?:plc:[a-z2-7]{24}|web:[A-Za-z0-9.-]{3,253})\Z")
_CID = re.compile(r"[A-Za-z0-9]{20,128}\Z")


def post_ref(url: str) -> tuple[str, str] | None:
    """帖子链接 → (用户名或 DID, 帖子 ID)。"""
    match = _POST.match(urlparse(url).path)
    return (match[1].replace("%3A", ":").replace("%3a", ":"), match[2]) if match else None


def is_blob_url(url: str) -> bool:
    return urlparse(url).path == BLOB_PATH


def is_image_url(url: str) -> bool:
    """原图和 CDN 缩略图都没有文件扩展名，两者都不占视频并发名额。"""
    return url.startswith(THUMBNAIL) or (url.endswith(IMAGE_MARK) and is_blob_url(url))


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _cid(blob) -> str:
    blob = _dict(blob)
    cid = str(_dict(blob.get("ref")).get("$link") or blob.get("cid") or "")  # 早期帖子直接写 cid
    return cid if _CID.match(cid) else ""


def _own_media(record: dict) -> tuple[list[str], str, dict]:
    """帖子自己带的媒体：(图片 cid, 视频 cid, 视频宽高)。"""
    embed = _dict(record.get("embed"))
    media = _dict(embed.get("media")) or embed  # 引用帖同时带图时，图在 media 里
    items = media.get("images") or media.get("items") or []
    images = [cid for item in items if (cid := _cid(_dict(item).get("image")))]
    return images, _cid(media.get("video")), _dict(media.get("aspectRatio"))


def _check_visible(author: dict) -> None:
    if any(_dict(label).get("val") == _LOGIN_ONLY for label in author.get("labels") or []):
        raise ParseError("restricted", "作者设置了只有登录 Bluesky 后才能看")


def _quoted(post: dict) -> dict | None:
    embed = _dict(post.get("embed"))
    view = _dict(embed.get("record"))
    view = _dict(view.get("record")) or view  # recordWithMedia 多包一层
    return view if _dict(view.get("author")).get("did") and _dict(view.get("value")) else None


def _pick(post: dict) -> tuple[dict, dict, bool]:
    """有媒体的那条：(作者, 帖子记录, 是否来自引用)。自己没有媒体才看它引用的帖子。"""
    author, record = _dict(post.get("author")), _dict(post.get("record"))
    images, video, _ = _own_media(record)
    if images or video:
        return author, record, False
    if quoted := _quoted(post):
        images, video, _ = _own_media(quoted["value"])
        if images or video:
            return quoted["author"], quoted["value"], True
    raise ParseError("empty", "这条 Bluesky 帖子没有图片或视频")


def _pds_of(document: dict) -> str:
    """只用首个匹配的 PDS。地址只含 HTTPS 主机和可选端口，保证原文件走代理的固定沙箱路径。"""
    for item in document.get("service") or []:
        service = _dict(item)
        if service.get("type") != "AtprotoPersonalDataServer" or not str(service.get("id")).endswith("#atproto_pds"):
            continue
        endpoint = urlsplit(str(service.get("serviceEndpoint") or ""))
        if endpoint.scheme != "https" or not endpoint.hostname or endpoint.username is not None:
            return ""
        if endpoint.path not in ("", "/") or endpoint.query or endpoint.fragment or endpoint.port == 0:
            return ""
        return f"https://{endpoint.netloc}"
    return ""


async def _add_video(info: VideoInfo, url: str, ratio: dict) -> None:
    info.video_url = url
    try:
        actual = await asyncio.wait_for(mp4_probe.probe(url), PROBE_SECONDS)
    except asyncio.TimeoutError:
        actual = None
    if actual:
        info.width, info.height = actual.width, actual.height
        info.video_fps, info.video_bitrate, info.video_codec = actual.fps, actual.bitrate, actual.codec
    # 帖子里的宽高可能只是比例（如 16:9），太小的不当分辨率显示
    elif min(ratio.get("width") or 0, ratio.get("height") or 0) >= 100:
        info.width, info.height = int(ratio["width"]), int(ratio["height"])


class Bluesky(BaseParser):
    async def parse_share_url(self, share_url: str) -> VideoInfo:
        ref = post_ref(share_url)
        if not ref:
            raise ParseError("unsupported", "请使用 Bluesky 单条帖子的链接，不支持个人主页和列表")
        return await self.parse_video_id("/".join(ref))

    async def _did(self, actor: str) -> str:
        if not actor.startswith("did:"):
            try:
                found = await self.get_json(f"{API}/com.atproto.identity.resolveHandle", params={"handle": actor})
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 400:
                    raise ParseError("deleted", "Bluesky 找不到这个用户，可能已改名或注销") from exc
                raise
            actor = str(_dict(found).get("did") or "")
        if not _DID.match(actor):
            raise ParseError("unsupported", "请使用 Bluesky 单条帖子的链接，不支持个人主页和列表")
        return actor

    async def _pds(self, did: str) -> str:
        if did.startswith("did:web:"):
            url = f"https://{did.removeprefix('did:web:')}/.well-known/did.json"
        else:
            url = f"https://plc.directory/{did}"
        try:
            return _pds_of(_dict(await self.get_json(url, timeout=8))) or DEFAULT_PDS
        except (httpx.HTTPError, ValueError):
            return DEFAULT_PDS

    async def _post(self, did: str, key: str) -> dict:
        data = await self.get_json(
            f"{API}/app.bsky.feed.getPosts", params={"uris": f"at://{did}/app.bsky.feed.post/{key}"}
        )
        posts = _dict(data).get("posts")
        if not posts:
            raise ParseError("deleted", "Bluesky 找不到这条帖子，可能已删除")
        return _dict(posts[0])

    async def parse_video_id(self, video_id: str) -> VideoInfo:
        actor, _, key = video_id.partition("/")
        post = await self._post(await self._did(actor), key)
        _check_visible(_dict(post.get("author")))
        author, record, quoted = _pick(post)
        _check_visible(author)
        did = str(author.get("did") or "")
        if not _DID.match(did):
            raise ParseError("parse", "Bluesky 返回的作者信息不完整")
        images, video, ratio = _own_media(record)
        pds = await self._pds(did)

        def blob(cid: str) -> str:
            return f"{pds}{BLOB_PATH}?{urlencode({'did': did, 'cid': cid})}"

        def preview(cid: str) -> str:
            return f"{THUMBNAIL}{did}/{cid}"

        info = VideoInfo(
            video_url="",
            cover_url=preview(images[0]) if images else f"https://video.bsky.app/watch/{did}/{video}/thumbnail.jpg",
            title=" ".join(str(record.get("text") or "").split())[:120],
            images=[ImgInfo(url=blob(cid) + IMAGE_MARK, preview_url=preview(cid)) for cid in images],
            author=VideoAuthor(
                uid=did,
                name=str(author.get("displayName") or author.get("handle") or ""),
                avatar=str(author.get("avatar") or ""),
            ),
            page_url=f"https://bsky.app/profile/{_dict(post.get('author')).get('did')}/post/{key}",
            notice=QUOTED if quoted else "",
        )
        if video:
            await _add_video(info, blob(video), ratio)
        return info
