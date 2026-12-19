"""读取公开音乐封面和网易云动态配图，不获取歌曲播放地址。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar
from urllib.parse import parse_qs, urljoin, urlparse, urlunparse

import httpx
from parsel import Selector

from . import netease_guest, qqmusic_artwork
from .base import BaseParser, FormatInfo, ImgInfo, VideoAuthor, VideoInfo
from .errors import ParseError

logger = logging.getLogger(__name__)

_KINDS = {"song", "album", "playlist"}
_QQ_PATHS = {"song": "songDetail", "album": "albumDetail", "playlist": "playlist", "mv": "mv"}
_SHORT_HOPS = 4
# 动态封面是附加项：首次领游客身份经中继约 5 秒，再慢就先给静态封面，不拖住整次解析
_DYNAMIC_TIMEOUT = 12.0
_Target = TypeVar("_Target")


@dataclass(frozen=True)
class _NetEaseEvent:
    event_id: str
    user_id: str

    @property
    def page_url(self) -> str:
        return f"https://music.163.com/event?id={self.event_id}&uid={self.user_id}"


def _host_in(host: str, domains: tuple[str, ...]) -> bool:
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def _identifier(value: str, *, numeric: bool = False) -> str:
    pattern = r"[0-9]{1,20}" if numeric else r"[A-Za-z0-9]{1,64}"
    if not re.fullmatch(pattern, value):
        raise ParseError("unsupported", "音乐链接里没有有效的作品 ID")
    return value


def _legacy_id(value: str) -> tuple[str, str]:
    kind, separator, ident = value.partition(":")
    kind, ident = (kind, ident) if separator else ("song", value)
    if kind not in _KINDS:
        raise ParseError("unsupported", "请使用歌曲、专辑或歌单链接")
    return kind, ident


async def _short_target(
    parser: BaseParser, url: str, hosts: tuple[str, ...], target: Callable[[str], _Target]
) -> _Target:
    """短链逐跳读 Location，认得出作品就停，返回 target(url) 的结果。

    不去抓落地页：要的只是地址里的作品 ID，App 分享落地页又大又慢，还可能中途断开。
    """
    if (urlparse(url).hostname or "").lower() not in hosts:
        return target(url)
    for _ in range(_SHORT_HOPS):
        location = await parser.redirect_target(url)
        if not location:
            break
        url = urljoin(url, location)
        with contextlib.suppress(ParseError):
            return target(url)
    return target(url)


def _cover_info(title: str, cover: str, author: VideoAuthor, page_url: str) -> VideoInfo:
    if not cover:
        raise ParseError("empty", "没有找到音乐封面")
    return VideoInfo(
        video_url="",
        cover_url=cover,
        title=title or "音乐封面",
        author=author,
        images=[ImgInfo(url=cover)],
        page_url=page_url,
    )


def netease_target(url: str) -> tuple[str, str] | _NetEaseEvent:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not _host_in((parsed.hostname or "").lower(), ("music.163.com",)):
        raise ParseError("unsupported", "不是网易云音乐的作品链接")
    # 桌面版 #/playlist?id=… 的参数位于 fragment，手机分享页还有 /m/ 前缀。
    target = urlparse(parsed.fragment) if parsed.fragment.startswith("/") else parsed
    query = parse_qs(target.query)
    if re.fullmatch(r"/(?:m/)?event/?", target.path):
        event_id = _identifier(query.get("id", [""])[0], numeric=True)
        user_id = _identifier(query.get("uid", [""])[0], numeric=True)
        return _NetEaseEvent(event_id, user_id)
    match = re.fullmatch(r"/(?:m/)?(song|album|playlist)(?:/([0-9]+))?/?", target.path)
    if not match:
        raise ParseError("unsupported", "请使用网易云音乐的歌曲、专辑、歌单或单条动态链接")
    ident = match[2] or query.get("id", [""])[0]
    return match[1], _identifier(ident, numeric=True)


def netease_cover(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not _host_in(parsed.hostname or "", ("music.126.net",)):
        raise ParseError("empty", "网易云音乐没有提供有效的封面地址")
    # param / thumbnail 是缩略图参数。保留原文件，歌单封面可能实际为动态 WebP。
    return urlunparse(parsed._replace(scheme="https", query="", fragment=""))


def _netease_detail(data: dict, kind: str) -> tuple[str, str, VideoAuthor]:
    if data.get("code") != 200:
        reason = {404: "deleted", 301: "login", 401: "login", 403: "blocked", -460: "blocked", -462: "blocked"}
        raise ParseError(reason.get(data.get("code"), "parse"), "网易云音乐暂时没有返回作品信息")
    if kind == "song":
        detail = next(iter(data.get("songs") or []), {})
        cover = (detail.get("album") or {}).get("picUrl") or ""
    else:
        detail = data.get(kind) or {}
        cover = detail.get("coverImgUrl" if kind == "playlist" else "picUrl") or ""
    if not detail:
        raise ParseError("deleted", "音乐作品不存在或不可公开访问")
    creator = detail.get("creator") or {}
    artists = detail.get("artists") or [detail.get("artist") or {}]
    author = VideoAuthor(
        uid=str(creator.get("userId") or ""),
        name=creator.get("nickname") or " / ".join(artist.get("name") or "" for artist in artists).strip(" /"),
        avatar=creator.get("avatarUrl") or "",
    )
    return detail.get("name") or "", cover, author


def _cover_song(kind: str, ident: str, data: dict) -> str:
    """动态封面挂在歌曲上，专辑里的歌共用专辑那一段，取第一首去问；歌单没有动态封面。"""
    if kind == "song":
        return ident
    songs = data.get("songs") if kind == "album" else None
    return str(songs[0].get("id") or "") if songs and isinstance(songs[0], dict) else ""


class NetEaseMusic(BaseParser):
    """网易云音乐封面和公开动态配图。"""

    def get_default_headers(self) -> dict[str, str]:
        return {"User-Agent": self.ua("windows"), "Referer": "https://music.163.com/"}

    async def _detail(self, kind: str, ident: str) -> dict:
        paths = {
            "song": f"/api/song/detail?ids=%5B{ident}%5D",
            "album": f"/api/v1/album/{ident}",
            "playlist": f"/api/v6/playlist/detail?id={ident}&n=0",
        }
        return await self.get_json("https://music.163.com" + paths[kind])

    async def parse_share_url(self, share_url: str) -> VideoInfo:
        target = await _short_target(self, share_url, ("163cn.tv",), netease_target)
        if isinstance(target, _NetEaseEvent):
            return await self._event_images(target)
        kind, ident = target
        data = await self._detail(kind, ident)
        title, cover, author = _netease_detail(data, kind)
        info = _cover_info(title, netease_cover(cover), author, f"https://music.163.com/{kind}?id={ident}")
        if song := _cover_song(kind, ident, data):
            info.formats = await self._dynamic_formats(song)
        return info

    async def _event_images(self, target: _NetEaseEvent) -> VideoInfo:
        page = Selector(await self.get_text(target.page_url))
        raw = page.xpath('string(//textarea[@id="event-data"])').get("").strip()
        event = json.loads(raw) if raw else {}
        user = event.get("user") or {}
        if str(event.get("id")) != target.event_id or str(user.get("userId")) != target.user_id:
            raise ParseError("restricted", "网易云音乐网页没有返回指定动态")
        # 分享卡片的 og:image 可能是头像，正文原图只来自这条动态的 pics。
        images = [
            ImgInfo(url=netease_cover(pic["originUrl"])) for pic in event.get("pics") or [] if pic.get("originUrl")
        ]
        if not images:
            raise ParseError("empty", "这条网易云音乐动态没有可下载的图片")
        body = json.loads(event.get("json") or "{}")
        title = body.get("title") or (body.get("msg") or "").strip()[:60] or "网易云音乐动态"
        return VideoInfo(
            video_url="",
            cover_url="",
            title=title,
            images=images,
            author=VideoAuthor(uid=target.user_id, name=user.get("nickname") or "", avatar=user.get("avatarUrl") or ""),
            page_url=target.page_url,
        )

    async def _dynamic_formats(self, song: str) -> list[FormatInfo]:
        # 视频地址的签名几十分钟就过期，结果又会被缓存，所以只给服务端档位，下载时重新取（见 convert/artwork.py）
        try:
            url = await asyncio.wait_for(netease_guest.dynamic_cover(self, song), _DYNAMIC_TIMEOUT)
        except (httpx.HTTPError, ValueError, TypeError, asyncio.TimeoutError) as err:
            logger.info("网易云动态封面没取到，只给静态封面：%s", type(err).__name__)
            return []
        return [FormatInfo(label="动态封面", format_spec="netease-artwork", ext="mp4")] if url else []

    async def dynamic_cover(self, page_url: str) -> str:
        """下载时用：按作品页重新取一次动态封面地址，没有返回空串。"""
        target = netease_target(page_url)
        if isinstance(target, _NetEaseEvent):
            return ""
        kind, ident = target
        if kind == "playlist":
            return ""
        song = ident if kind == "song" else _cover_song(kind, ident, await self._detail(kind, ident))
        return await netease_guest.dynamic_cover(self, song) if song else ""

    async def parse_video_id(self, video_id: str) -> VideoInfo:
        kind, ident = _legacy_id(video_id)
        return await self.parse_share_url(f"https://music.163.com/{kind}?id={_identifier(ident, numeric=True)}")


def qq_target(url: str) -> tuple[str, str]:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not _host_in((parsed.hostname or "").lower(), ("y.qq.com",)):
        raise ParseError("unsupported", "不是 QQ 音乐的作品链接")
    match = re.fullmatch(
        r"/n/(?:ryqq(?:_v2)?|yqq)/(songDetail|albumDetail|song|album|playlist|mv)/([A-Za-z0-9]+)(?:\.html)?/?",
        parsed.path,
    )
    if match:
        kind = ({value: key for key, value in _QQ_PATHS.items()} | {key: key for key in _KINDS})[match[1]]
        return kind, _identifier(match[2], numeric=kind == "playlist")
    return _qq_query_target(parsed.path, parse_qs(parsed.query))


def _qq_query_target(path: str, query: dict[str, list[str]]) -> tuple[str, str]:
    # App 的分享页使用 taoge / album / song.html；旧桌面详情页也使用 query ID。
    routes = {
        "/n2/m/share/details/taoge.html": ("playlist", ("id", "disstid")),
        "/n2/m/share/details/album.html": ("album", ("albummid", "albumid", "id")),
        "/n3/other/pages/details/album.html": ("album", ("albummid", "albumid", "id")),
        "/n2/m/share/details/song.html": ("song", ("songmid", "songid", "id")),
        "/n/yqq/playlist.html": ("playlist", ("id", "disstid")),
        "/n/yqq/album.html": ("album", ("albummid", "albumid", "id")),
        "/n/yqq/song.html": ("song", ("songmid", "songid", "id")),
        "/v8/playsong.html": ("song", ("songmid", "songid", "id")),
    }
    if path not in routes:
        raise ParseError("unsupported", "请使用 QQ 音乐的歌曲、专辑、歌单或 MV 链接")
    kind, keys = routes[path]
    ident = next((query[key][0] for key in keys if query.get(key)), "")
    return kind, _identifier(ident, numeric=kind == "playlist")


def qq_cover(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not _host_in(parsed.hostname or "", ("y.qq.com", "y.gtimg.cn")):
        raise ParseError("empty", "QQ 音乐没有提供有效的封面地址")
    path = parsed.path
    host = parsed.netloc
    if path.startswith("/music/photo_new/"):
        host = "y.gtimg.cn"
        # MV 横版预览没有对应的 800×800 文件，源图不可用时保留网页尺寸。
        if not path.startswith("/music/photo_new/T015"):
            path = re.sub(r"R([0-9]+)x([0-9]+)", lambda m: f"R{max(800, int(m[1]))}x{max(800, int(m[2]))}", path)
    # /0 在 QQ 音乐并不代表原图，会返回 120px。公开歌单的 /1000 可取高清封面。
    elif path.startswith("/music_cover/"):
        path = re.sub(r"/([0-9]+)$", lambda m: f"/{max(1000, int(m[1]))}", path)
    return urlunparse(parsed._replace(scheme="https", netloc=host, path=path, query="", fragment=""))


def _qq_cover_candidates(cover: str) -> list[str]:
    if re.search(r"/T015R[0-9]+x[0-9]+M101", cover):
        return [re.sub(r"T015R[0-9]+x[0-9]+M101", "T015M101", cover)]
    match = re.search(r"/T002R([0-9]+)x([0-9]+)M000", cover)
    if not match:
        return []
    original = re.sub(r"T002R[0-9]+x[0-9]+M000", "T002M000", cover)
    variants = [
        re.sub(r"R[0-9]+x[0-9]+", f"R{size}x{size}", cover)
        for size in (1500, 1200)
        if size > max(int(match[1]), int(match[2]))
    ]
    return [original, *variants]


def _qq_recording_album_url(page: Selector, song_url: str) -> str:
    for text in page.css('script[type="application/ld+json"]::text').getall():
        try:
            data = json.loads(text)
        except ValueError:
            continue
        graph = data.get("@graph") if isinstance(data, dict) else None
        if not isinstance(graph, list):
            continue
        for recording in graph:
            if not isinstance(recording, dict) or recording.get("@type") != "MusicRecording":
                continue
            if recording.get("url") == song_url and isinstance(album := recording.get("inAlbum"), dict):
                url = album.get("url")
                if album.get("@type") == "MusicAlbum" and isinstance(url, str):
                    return url
    return ""


def _qq_song_album(canonical: str, page: Selector) -> str:
    if url := _qq_recording_album_url(page, canonical):
        with contextlib.suppress(ParseError, ValueError):
            target, mid = qq_target(url)
            if target == "album":
                return mid
    # 歌曲正文的「专辑」链接也是页面直接声明的关联。只接受单一专辑，避免误用推荐内容。
    albums = set(page.css(".data_info__item_song > a::attr(href)").re(r"^/n/ryqq_v2/albumDetail/([A-Za-z0-9]{1,64})$"))
    return albums.pop() if len(albums) == 1 else ""


def _qq_artwork_album(kind: str, canonical: str, page: Selector, cover: str) -> str:
    # 有些歌曲用 T062 单曲图，里面的编号不是所属专辑的 MID。
    album = _qq_song_album(canonical, page) if kind == "song" else ""
    return album or qqmusic_artwork.cover_album_mid(cover)


class QQMusic(BaseParser):
    """QQ 音乐服务端渲染页中的公开 Open Graph 信息。"""

    def get_default_headers(self) -> dict[str, str]:
        return {"User-Agent": self.ua("windows"), "Referer": "https://y.qq.com/"}

    async def _best_cover(self, url: str) -> str:
        cover = qq_cover(url)
        # 无 R 尺寸段的是源文件；实测同一专辑为 2048px，而网页默认只给 300px。
        # 部分旧封面没有该路径，验证成功才替换，不能返回一个猜出来的 404 地址。
        for candidate in _qq_cover_candidates(cover):
            try:
                response = await self.fetch("HEAD", candidate, timeout=5)
            except httpx.HTTPError:
                continue
            if response.headers.get("content-type", "").startswith("image/"):
                return candidate
        return cover

    async def parse_share_url(self, share_url: str) -> VideoInfo:
        kind, ident = await _short_target(self, share_url, ("c6.y.qq.com", "c.y.qq.com"), qq_target)
        canonical = f"https://y.qq.com/n/ryqq_v2/{_QQ_PATHS[kind]}/{ident}"
        html = await self.get_text(canonical, follow_redirects=True)
        sel = Selector(html)
        cover = sel.css('meta[property="og:image"]::attr(content)').get(default="")
        if not cover:
            raise ParseError("empty", "QQ 音乐页面没有封面，作品可能已下架或不可公开访问")
        title = sel.css('meta[property="og:title"]::attr(content)').get(default="")
        title = re.sub(r"\s*-\s*QQ音乐.*$", "", title).strip()
        author = VideoAuthor(name=sel.css('meta[property="og:music:artist"]::attr(content)').get(default=""))
        info = _cover_info(title, await self._best_cover(cover), author, canonical)
        if kind in {"song", "album"}:
            await self._add_dynamic_formats(info, kind, sel, cover)
        return info

    async def _page_dynamic_cover(
        self, kind: str, canonical: str, page: Selector, cover: str, *, square: bool = False
    ) -> tuple[str, str]:
        if kind == "song":
            vids = qqmusic_artwork.song_cover_vids(page, canonical.rsplit("/", 1)[-1])
            if any(vids):
                return await qqmusic_artwork.song_dynamic_cover(self, vids, square=square), "song"
        if album_mid := _qq_artwork_album(kind, canonical, page, cover):
            return await qqmusic_artwork.dynamic_cover(self, album_mid, square=square), "album"
        return "", ""

    async def _add_dynamic_formats(self, info: VideoInfo, kind: str, page: Selector, cover: str) -> None:
        try:
            url, origin = await asyncio.wait_for(
                self._page_dynamic_cover(kind, info.page_url, page, cover), _DYNAMIC_TIMEOUT
            )
            if not origin:
                raise ValueError("缺少可确认的封面来源")
        except (httpx.HTTPError, ValueError, TypeError, asyncio.TimeoutError) as err:
            logger.info("QQ 音乐动态封面没取到，只给静态封面：%s", type(err).__name__)
            info.incomplete = True
            info.notice = "暂时没能确认动态封面，可先保存静态封面，稍后重新解析。"
            return
        # CDN 地址带限时签名，沿用服务端档位，在下载时重新读取页面与视频信息。
        if url:
            album_fallback = kind == "song" and origin == "album"
            if album_fallback:
                info.notice = "未找到这首歌公开的独立动效，以下动态封面来自所属专辑。"
            info.formats = [
                FormatInfo(
                    label="专辑方形动态封面" if album_fallback else "方形动态封面",
                    format_spec="qqmusic-artwork:square",
                    ext="mp4",
                ),
                FormatInfo(
                    label="专辑完整原版" if album_fallback else "完整原版", format_spec="qqmusic-artwork", ext="mp4"
                ),
            ]

    async def dynamic_cover(self, page_url: str, *, square: bool = False) -> str:
        kind, ident = qq_target(page_url)
        if kind not in {"song", "album"}:
            return ""
        canonical = f"https://y.qq.com/n/ryqq_v2/{_QQ_PATHS[kind]}/{ident}"
        html = await self.get_text(canonical, follow_redirects=True)
        sel = Selector(html)
        cover = sel.css('meta[property="og:image"]::attr(content)').get(default="")
        url, _ = await self._page_dynamic_cover(kind, canonical, sel, cover, square=square)
        return url

    async def parse_video_id(self, video_id: str) -> VideoInfo:
        kind, ident = _legacy_id(video_id)
        return await self.parse_share_url(f"https://y.qq.com/n/ryqq_v2/{_QQ_PATHS[kind]}/{_identifier(ident)}")
