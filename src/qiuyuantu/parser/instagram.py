"""Instagram 图片帖 / 多图帖：yt-dlp 只认视频，图片那几项一律报 No video formats found，
整条帖子就失败了（issue #5：一条 20 张图的帖子）。

未登录打开 /p/{code} 时，页面内嵌的 JSON 里就有整条帖子（xig_polaris_media.if_not_gated_logged_out），
多图帖每一项的 image_versions2.candidates 第一个就是原图（实测 3072x4096）。做法和 yt-dlp 一样：
先开一次首页拿 csrftoken / mid 这些 cookie，再开帖子页。
"""

from __future__ import annotations

import json
import re
from urllib.parse import urljoin, urlparse

from ..utils import create_async_client
from .base import ImgInfo, MediaAsset, VideoAuthor, VideoInfo
from .quality import number

_POST_PATH = re.compile(r"^/(?:[\w.]+/)?p/([\w-]+)")
_JSON_SCRIPT = re.compile(r'<script type="application/json"[^>]*>(.*?)</script>', re.S)
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-us,en;q=0.5",
    "Sec-Fetch-Mode": "navigate",
}


def _path(url: str) -> str:
    parsed = urlparse(url)
    host = parsed.hostname or ""
    return parsed.path if host == "instagram.com" or host.endswith(".instagram.com") else ""


def post_code(url: str) -> str:
    """instagram.com/p/{code} 或 instagram.com/{用户}/p/{code} 的 code，不是帖子返回空串。"""
    m = _POST_PATH.match(_path(url))
    return m.group(1) if m else ""


def may_be_post(url: str) -> bool:
    path = _path(url)
    return bool(_POST_PATH.match(path) or re.fullmatch(r"/share/[\w-]+/?", path))


async def image_post(url: str) -> VideoInfo | None:
    """拿不到（不是帖子、要登录、页面改版）返回 None，由调用方报原来的错。"""
    code = post_code(url)
    if not code and may_be_post(url):
        # 分享码不是帖子编号。只读站内帖子跳转，不跟进登录页或其他目标。
        async with create_async_client(follow_redirects=False) as client:
            redirect = await client.get(url, headers=_HEADERS)
        code = post_code(urljoin(url, redirect.headers.get("location", "")))
    if not code:
        return None
    async with create_async_client(timeout=20) as client:
        await client.get("https://www.instagram.com/", headers=_HEADERS)
        resp = await client.get(f"https://www.instagram.com/p/{code}", headers=_HEADERS)
    post = find_post(resp.text, code)
    return to_video_info(post, code) if post else None


def find_post(html: str, code: str) -> dict | None:
    """页面里还有作者的其它帖子（推荐区），按 code 认出这一条。"""
    for blob in _JSON_SCRIPT.findall(html):
        if "xig_polaris_media" not in blob:
            continue
        try:
            media = _find_key(json.loads(blob), "xig_polaris_media")
        except ValueError:
            continue
        post = (media or {}).get("if_not_gated_logged_out") or {}
        if post.get("code") == code:
            return post
    return None


def _find_key(obj, key: str):
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        children = obj.values()
    elif isinstance(obj, list):
        children = obj
    else:
        return None
    for child in children:
        if (found := _find_key(child, key)) is not None:
            return found
    return None


def to_video_info(post: dict, code: str) -> VideoInfo | None:
    items = post.get("carousel_media") or [post]
    images = [ImgInfo(url=url) for item in items if item.get("media_type") == 1 and (url := _original(item))]
    videos = [
        (url, _original(item))
        for item in items
        if item.get("media_type") == 2 and (url := _largest(item.get("video_versions") or []))
    ]
    if not images and not videos:
        return None
    user = post.get("user") or {}
    # 只有一个视频时照常作为主视频；多个视频（含图视混排）逐个列为素材，避免只剩第一个
    single = videos[0] if len(videos) == 1 else ("", "")
    return VideoInfo(
        title=((post.get("caption") or {}).get("text") or "").strip()[:80],
        video_url=single[0],
        cover_url=images[0].url if images else _original(items[0]),
        images=images,
        assets=[]
        if single[0]
        else [MediaAsset(url=url, cover_url=cover, kind="video", ext="mp4") for url, cover in videos],
        author=VideoAuthor(uid=str(user.get("pk") or ""), name=user.get("username") or "", avatar=""),
        source="instagram",
        page_url=f"https://www.instagram.com/p/{code}/",
    )


def _original(item: dict) -> str:
    """从实际尺寸选择图片；平台的 candidates 不保证一直按尺寸排序。"""
    candidates = (item.get("image_versions2") or {}).get("candidates") or []
    return _largest(candidates)


def _largest(candidates: list[dict]) -> str:
    best = max(
        (c for c in candidates if c.get("url")),
        key=lambda c: (number(c.get("width")) * number(c.get("height")), number(c.get("bit_rate"))),
        default={},
    )
    return best.get("url", "")
