"""即梦、豆包的公开视频分享页。只取分享作品，不读取会话或同页推荐。"""

import re
from urllib.parse import parse_qsl, urljoin, urlparse

from .base import BaseParser, VideoAuthor, VideoInfo
from .errors import ParseError
from .quality import number

JIMENG = "https://jimeng.jianying.com"
DOUBAO = "https://www.doubao.com"


def _media(url: str, *domains: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    allowed = any(host == domain or host.endswith("." + domain) for domain in domains)
    if parsed.scheme != "https" or parsed.username or parsed.port or not allowed:
        raise ParseError("parse", "分享页返回的媒体地址无效")
    return url


class Jimeng(BaseParser):
    async def parse_share_url(self, share_url: str) -> VideoInfo:
        parsed = urlparse(share_url)
        if parsed.hostname != "jimeng.jianying.com" or parsed.scheme not in {"https", "http"}:
            raise ParseError("unsupported", "请粘贴即梦视频分享链接")
        if re.fullmatch(r"/s/[A-Za-z0-9_-]+/?", parsed.path):
            parsed = urlparse(urljoin(share_url, await self.redirect_target(share_url)))
        if parsed.hostname != "jimeng.jianying.com" or parsed.path != "/activities/reflux/mproject":
            raise ParseError("unsupported", "请复制即梦单条视频的分享链接")
        params = dict(parse_qsl(parsed.query))
        ident = params.get("id", "")
        if not re.fullmatch(r"[0-9]{1,20}", ident):
            raise ParseError("unsupported", "即梦分享链接缺少作品编号")
        response = await self.post_json(
            JIMENG + "/luckycat/cn/jianying/campaign/v1/dreamina/share/landing_page",
            headers={"Referer": JIMENG + "/", "User-Agent": self.ua("iOS")},
            params={"aid": "581595", "app_name": "dreamina", "duanwai_huiliu_page": "1"},
            json={"item_id": ident, "query_params": params},
        )
        page = (response.get("data") or {}).get("page_info") or {}
        # 合集与推荐视频的结构相同，分享目标只在 creation 中。
        creation = page.get("creation") or {}
        meta = creation.get("metadata") or {}
        if response.get("err_no") != 0 or str(meta.get("video_id")) != ident:
            raise ParseError("restricted", "即梦未公开这条视频或分享已失效")
        download = meta.get("download_info") or {}
        video = _media(download.get("url") or meta.get("video_url"), "jimeng.com", "jianying.com")
        if not video:
            raise ParseError("empty", "即梦没有提供视频文件")
        creator = (creation.get("creator_info") or {}).get("creator") or {}
        return VideoInfo(
            video_url=video,
            cover_url=_media(meta.get("cover_url"), "byteimg.com"),
            title="即梦视频 " + ident,
            author=VideoAuthor(name=creator.get("user_name") or ""),
            video_headers={"Referer": JIMENG + "/"},
        )

    async def parse_video_id(self, video_id: str) -> VideoInfo:
        raise ParseError("unsupported", "请提供完整的即梦视频分享链接")


class Doubao(BaseParser):
    async def parse_share_url(self, share_url: str) -> VideoInfo:
        parsed = urlparse(share_url)
        if (
            parsed.scheme not in {"https", "http"}
            or parsed.hostname != "www.doubao.com"
            or parsed.path != "/video-sharing"
        ):
            raise ParseError("unsupported", "请在豆包视频上选择分享，不支持聊天链接")
        params = dict(parse_qsl(parsed.query))
        share_id, vid = params.get("share_id", ""), params.get("video_id", "")
        if not re.fullmatch(r"[0-9]{1,20}", share_id) or not re.fullmatch(r"[A-Za-z0-9]{32}", vid):
            raise ParseError("unsupported", "豆包视频分享链接不完整")
        response = await self.post_json(
            DOUBAO + "/creativity/share/get_video_share_info",
            headers={"Referer": DOUBAO + "/", "User-Agent": self.ua("iOS")},
            params={"aid": "497858", "device_platform": "web"},
            json={"share_id": share_id, "vid": vid, "creation_id": params.get("creation_id", "")},
        )
        data = response.get("data") or {}
        play = data.get("play_info") or {}
        if response.get("code") != 0 or not play.get("main"):
            raise ParseError("restricted", "豆包未公开这条视频或分享已失效")
        return VideoInfo(
            video_url=_media(play["main"], "doubao.com"),
            cover_url=_media(play.get("poster_url"), "douyinpic.com"),
            title="豆包视频 " + share_id,
            author=VideoAuthor(name=(data.get("user_info") or {}).get("nickname") or ""),
            width=int(number(play.get("width"))),
            height=int(number(play.get("height"))),
            video_headers={"Referer": DOUBAO + "/"},
        )

    async def parse_video_id(self, video_id: str) -> VideoInfo:
        raise ParseError("unsupported", "请提供完整的豆包视频分享链接")
