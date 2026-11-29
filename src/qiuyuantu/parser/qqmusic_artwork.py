"""QQ 音乐公开歌曲与专辑动态封面；只读取封面 VID，不获取歌曲或 MV。"""

from __future__ import annotations

import json
import re
from urllib.parse import urlparse, urlunparse

from parsel import Selector

from ..utils import gather_or_cancel
from . import mp4_probe
from .base import BaseParser

_GATEWAY = "https://u.y.qq.com/cgi-bin/musicu.fcg"
_COVER_MID = re.compile(
    r"/music/photo_new/T002(?:R[0-9]+x[0-9]+)?M000([A-Za-z0-9]+)(?:_[0-9]+)?\.(?:jpg|jpeg|png|webp|avif)$"
)
_SONG_STATE = re.compile(r"\bwindow\.__INITIAL_DATA__\s*=\s*(?=\{)")
_SONG_TITLE_UNDEFINED = re.compile(r'("title_hilight":\s*)undefined(?=\s*[,}])')
_SONG_SQUARE_SLOT = 10
_SONG_PORTRAIT_SLOT = 25


def cover_album_mid(cover: str) -> str:
    match = _COVER_MID.fullmatch(urlparse(cover).path)
    return match[1] if match else ""


async def _request(parser: BaseParser, module: str, method: str, param: dict) -> dict:
    data = await parser.post_json(
        _GATEWAY,
        json={"comm": {"ct": 24, "cv": 0}, "req": {"module": module, "method": method, "param": param}},
        timeout=10,
    )
    if not isinstance(data, dict) or not isinstance(data.get("req"), dict):
        raise ValueError("QQ 音乐动态封面信息不完整")
    reply = data["req"]
    if data.get("code") != 0 or reply.get("code") != 0:
        raise ValueError("QQ 音乐暂时没有返回动态封面信息")
    result = reply.get("data")
    if not isinstance(result, dict):
        raise ValueError("QQ 音乐动态封面信息不完整")
    return result


def _video_url(value: str) -> str:
    if not isinstance(value, str):
        return ""
    try:
        parsed = urlparse(value)
        port = parsed.port
    except ValueError:
        return ""
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme not in {"http", "https"}
        or not host.endswith(".stream.tencentmusic.com")
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 80, 443}
        or not parsed.path.endswith(".mp4")
    ):
        return ""
    return urlunparse(parsed._replace(scheme="https", netloc=host, fragment=""))


def _file_rank(item: dict) -> int:
    value = item.get("filetype")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,4}", value):
        return int(value)
    return -1


def _file_url(item: dict) -> str:
    # 网关同时定义流量优惠、普通和公共地址；逐个校验，不能因首个地址失效就漏掉同档备用。
    for key in ("freeflow_url", "url", "comm_url", "validUrl"):
        values = item.get(key)
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, list):
            continue
        for value in values:
            if url := _video_url(value):
                return url
    return ""


def _best_video(data: dict, vid: str, *, artwork_only: bool = False) -> str:
    detail = data.get(vid) or {}
    if not isinstance(detail, dict):
        return ""
    # 专辑头图也可能放宣传片；补取时只收网关标为封面素材（videoType=8）的有限短片。
    duration = detail.get("duration")
    if artwork_only and (type(duration) not in {int, float} or not 0 < duration <= 120):
        return ""
    files = detail.get("mp4") or []
    if not isinstance(files, list):
        return ""
    # filetype 是平台的档位编号；只在成功且有真实地址的档位里选，空的高档位不能盖过可用视频。
    for item in sorted((row for row in files if isinstance(row, dict)), key=_file_rank, reverse=True):
        if _file_rank(item) < 0 or item.get("code") != 0 or (artwork_only and item.get("videoType") != 8):
            continue
        if url := _file_url(item):
            return url
    return ""


def _valid_vid(value: str) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9]{1,64}", value) is not None


def _page_song(page: Selector, ident: str) -> dict:
    script = page.xpath("//script[contains(text(), 'window.__INITIAL_DATA__')]/text()").get("")
    if not (match := _SONG_STATE.search(script)):
        return {}
    try:
        state, _ = json.JSONDecoder().raw_decode(_SONG_TITLE_UNDEFINED.sub(r"\g<1>null", script[match.end() :]))
    except ValueError:
        return {}
    for song in state.get("songList") or []:
        if isinstance(song, dict) and ident in (song.get("mid"), str(song.get("id"))):
            return song
    return {}


def song_cover_vids(page: Selector, ident: str) -> tuple[str, str]:
    """当前歌曲的完整与方形 VID；空位表示该构图未声明。"""
    videos = _page_song(page, ident).get("vs")
    if not isinstance(videos, list):
        return "", ""

    def vid_at(slot: int) -> str:
        return videos[slot] if len(videos) > slot and _valid_vid(videos[slot]) else ""

    return vid_at(_SONG_PORTRAIT_SLOT), vid_at(_SONG_SQUARE_SLOT)


async def song_dynamic_cover(parser: BaseParser, vids: tuple[str, str], *, square: bool = False) -> str:
    preferred = vids[::-1] if square else vids
    data = await _video_details(parser, list(dict.fromkeys(vid for vid in preferred if vid)))
    for vid in preferred:
        if vid and (url := _best_video(data, vid, artwork_only=True)):
            return url
    raise ValueError("QQ 音乐返回了单曲动态封面编号，但暂时没有可用的视频地址")


async def _video_details(parser: BaseParser, vids: list[str]) -> dict:
    return await _request(parser, "music.stream.MvUrlProxy", "GetMvUrls", {"vids": vids})


def _cover_candidates(basic: dict) -> list[tuple[str, bool]]:
    """动态专用字段优先；部分专辑只把封面动画放在头图，头图另核视频类型与时长。"""
    primary = basic.get("dynamicCoverVid") or ""
    candidates = [(primary, False)] if _valid_vid(primary) else []
    media = basic.get("headMediaList") or []
    headers = [basic.get("headVideoVid")]
    if isinstance(media, list):
        # 先去掉空值与重复项再限制 VID 数，避免占位项挤掉后面的真实封面；扫描本身也有界。
        headers += [row.get("vid") for row in media[:32] if isinstance(row, dict)]
    seen = {vid for vid, _ in candidates}
    for vid in headers:
        if _valid_vid(vid) and vid not in seen:
            candidates.append((vid, True))
            seen.add(vid)
    return candidates[:4]


async def _square_url(urls: list[str], parser: BaseParser) -> str:
    """原生方形素材免去竖版裁切；只在实测尺寸、帧率都不低于默认源时采用。"""
    if len(urls) == 1:
        return urls[0]
    measured = await gather_or_cancel(
        *(mp4_probe.probe(url, parser.get_default_headers(), via_relay=True) for url in urls)
    )
    baseline = measured[0]
    if baseline is None:
        return urls[0]
    side = min(baseline.width, baseline.height)
    candidates = [
        (url, fmt)
        for url, fmt in zip(urls, measured, strict=True)
        if fmt is not None and fmt.width == fmt.height and fmt.width >= side and fmt.fps + 0.1 >= baseline.fps
    ]
    best = max(candidates, key=lambda row: (row[1].width, row[1].fps), default=None)
    return best[0] if best else urls[0]


async def dynamic_cover(parser: BaseParser, album_mid: str, *, square: bool = False) -> str:
    if not album_mid:
        return ""
    album = await _request(parser, "music.musichallAlbum.AlbumInfoServer", "GetAlbumDetail", {"albumMid": album_mid})
    basic = album.get("basicInfo")
    if not isinstance(basic, dict):
        raise ValueError("QQ 音乐专辑信息不完整")
    candidates = _cover_candidates(basic)
    if not candidates:
        return ""
    data = await _video_details(parser, [vid for vid, _ in candidates])
    urls = list(
        dict.fromkeys(url for vid, header in candidates if (url := _best_video(data, vid, artwork_only=header)))
    )
    if not urls:
        if not candidates[0][1]:
            raise ValueError("QQ 音乐返回了动态封面编号，但暂时没有可用的视频地址")
        return ""
    return await _square_url(urls, parser) if square else urls[0]
