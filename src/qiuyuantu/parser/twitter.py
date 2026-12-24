"""Twitter / X：支持 twitter.com、x.com、t.co 短链的推文，视频、GIF 和图集。

主路是 X 官方嵌入用的 syndication 接口；敏感 / 墓碑 / 要登录的推文它拿不到，换 fxtwitter 再试一次。
"""

import math
import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from ..utils import create_async_client
from .base import BaseParser, ImgInfo, MediaAsset, VideoAuthor, VideoInfo
from .errors import ParseError

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
_TWEET_ID = re.compile(r"^/(?:(?:\w+|i/web)/)?status(?:es)?/(\d+)")
_CLIP_TYPES = ("video", "animated_gif")


def _original_image(url: str) -> str:
    parsed = urlparse(url)
    if parsed.hostname != "pbs.twimg.com" or not parsed.path.startswith("/media/"):
        return url
    path = re.sub(r":(?:small|medium|large|orig)$", "", parsed.path)
    query = dict(parse_qsl(parsed.query))
    query["name"] = "orig"
    return urlunparse(parsed._replace(path=path, query=urlencode(query)))


def _best_mp4(variants: list | None) -> str:
    """码率最高的 MP4（m3u8 之类的跳过）。"""
    mp4 = [
        v
        for v in variants or []
        if v.get("url") and (v.get("content_type") == "video/mp4" or v.get("container") == "mp4")
    ]
    return max(mp4, key=lambda v: v.get("bitrate") or 0)["url"] if mp4 else ""


def _is_missing(tweet: dict) -> bool:
    return not tweet or tweet.get("__typename") == "TweetTombstone"


@dataclass
class _Clip:
    url: str
    cover: str
    duration: float = 0
    width: int = 0
    height: int = 0


def _post_info(title: str, author: VideoAuthor, clips: list[_Clip], images: list[ImgInfo]) -> VideoInfo:
    # 多段视频各有自己的封面和下载地址，不能当成同一段视频的清晰度。
    single = clips[0] if len(clips) == 1 else None
    return VideoInfo(
        title=title,
        author=author,
        images=images,
        video_url=single.url if single else "",
        cover_url=clips[0].cover if clips else images[0].url,
        duration=single.duration if single else 0,
        width=single.width if single else 0,
        height=single.height if single else 0,
        assets=[] if single else [MediaAsset(url=c.url, cover_url=c.cover, kind="video", ext="mp4") for c in clips],
    )


def _from_syndication(tweet: dict) -> VideoInfo:
    clips, images = [], []
    for item in tweet.get("mediaDetails") or []:
        cover = item.get("media_url_https", "")
        if item.get("type") == "photo" and cover:
            images.append(ImgInfo(url=_original_image(cover)))
        elif item.get("type") in _CLIP_TYPES:
            video = item.get("video_info") or {}
            size = item.get("original_info") or {}
            if url := _best_mp4(video.get("variants")):
                clips.append(
                    _Clip(
                        url,
                        cover,
                        float(video.get("duration_millis") or 0) / 1000,
                        size.get("width") or 0,
                        size.get("height") or 0,
                    )
                )

    # 顶层 video 通常重复第一段，仅在明细没有可用 MP4 时使用。
    top = tweet.get("video") or {}
    if not clips and (url := _best_mp4(top.get("variants"))):
        clips.append(_Clip(url, top.get("poster", "")))
    if not clips and not images:
        raise Exception("该推文中没有找到视频或图片")

    user = tweet.get("user") or {}
    author = VideoAuthor(
        uid=user.get("id_str", ""),
        name=user.get("name") or user.get("screen_name", ""),
        avatar=user.get("profile_image_url_https", ""),
    )
    return _post_info(tweet.get("text", ""), author, clips, images)


def _from_fxtwitter(tweet: dict) -> VideoInfo | None:
    # v2 的 404 同时涵盖暂时不可用、私密、停用和删除，不能只按 HTTP 状态判断。
    if tweet.get("type") == "tombstone":
        reason = tweet.get("reason")
        if reason == "deleted":
            raise ParseError("deleted", "X 提示帖子已删除")
        if reason == "suspended":
            raise ParseError("restricted", "X 提示作者账号已停用")
        if reason in {"private", "blocked"}:
            raise ParseError("restricted", "X 限制了这条帖子的访问")
        raise ParseError("restricted", "X 暂时没有提供这条帖子，请稍后再试")
    clips, images = [], []
    for item in (tweet.get("media") or {}).get("all") or []:
        if item.get("type") == "photo" and item.get("url"):
            images.append(ImgInfo(url=_original_image(item["url"])))
        elif item.get("type") in ("video", "gif") and (url := _best_mp4(item.get("formats")) or item.get("url")):
            clips.append(
                _Clip(
                    url,
                    item.get("thumbnail_url", ""),
                    float(item.get("duration") or 0),
                    item.get("width") or 0,
                    item.get("height") or 0,
                )
            )
    if not clips and not images:
        return None
    user = tweet.get("author") or {}
    author = VideoAuthor(
        uid=str(user.get("id") or ""),
        name=user.get("name") or user.get("screen_name") or "",
        avatar=user.get("avatar_url") or "",
    )
    return _post_info(tweet.get("text") or "", author, clips, images)


class Twitter(BaseParser):
    async def parse_share_url(self, share_url: str) -> VideoInfo:
        # t.co 短链要先跟一次跳转拿到推文地址
        if "t.co/" in share_url:
            share_url = await self._resolve_tco_url(share_url)
        return await self.parse_video_id(self._extract_tweet_id(share_url))

    async def parse_video_id(self, video_id: str) -> VideoInfo:
        tweet = await self._fetch_syndication(video_id)
        if _is_missing(tweet) or not (tweet.get("mediaDetails") or tweet.get("video")):
            from ..progress import emit

            emit("fallback", fallback=True)
            # 敏感 / 墓碑 / 需要登录的推文 syndication 拿不到，换 fxtwitter 试一次
            return await self._fetch_fxtwitter(video_id)
        return _from_syndication(tweet)

    async def _fetch_syndication(self, tweet_id: str) -> dict:
        url = f"https://cdn.syndication.twimg.com/tweet-result?id={tweet_id}&token={self._get_token(tweet_id)}"
        headers = {"User-Agent": _UA, "Accept": "application/json", "Referer": "https://platform.twitter.com/"}
        async with create_async_client() as client:
            response = await client.get(url, headers=headers)
        return response.json() if response.status_code == 200 else {}

    async def _fetch_fxtwitter(self, tweet_id: str) -> VideoInfo:
        async with create_async_client(follow_redirects=True) as client:
            response = await client.get(
                f"https://api.fxtwitter.com/2/status/{tweet_id}", headers={"User-Agent": _UA}, timeout=15
            )
        if response.status_code != 404:
            response.raise_for_status()
        tweet = response.json().get("status")
        if not tweet:
            raise ParseError("restricted", "暂时没有拿到 X 帖子数据")
        if info := _from_fxtwitter(tweet):
            return info
        raise ParseError("empty", "这条 X 帖子里没有图片或视频")

    async def _resolve_tco_url(self, tco_url: str) -> str:
        """t.co 短链 -> 真实地址（301 / 302 的 location）；没跳转就原样返回。"""
        async with create_async_client(follow_redirects=False) as client:
            response = await client.get(tco_url, headers={"User-Agent": _UA})
        if response.status_code in (301, 302) and (location := response.headers.get("location")):
            return location
        return tco_url

    @staticmethod
    def _extract_tweet_id(share_url: str) -> str:
        """支持带用户名的推文地址，以及省略用户名的 /status/<id>。"""
        parsed = urlparse(share_url)
        host = parsed.hostname or ""
        if host not in {"twitter.com", "x.com"} and not host.endswith((".twitter.com", ".x.com")):
            raise ParseError("unsupported", "请提供 X 帖子链接")
        match = _TWEET_ID.match(parsed.path)
        if not match:
            raise ValueError(f"无法从 URL 中提取推文 ID: {share_url}")
        return match.group(1)

    @staticmethod
    def _get_token(tweet_id: str) -> str:
        """syndication 接口要的 token：(tweetId / 1e15 * π) 转成字符串，去掉 "0" 和 "."。"""
        return str(float(tweet_id) / 1e15 * math.pi).replace("0", "").replace(".", "")
