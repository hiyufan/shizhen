import re
from urllib.parse import parse_qs, urlparse

from ..utils import get_val_from_url_by_query_key
from .baidu import video_formats
from .base import BaseParser, VideoAuthor, VideoInfo
from .errors import ParseError
from .haokan import HaoKan
from .quality import apply_video_formats


class QuanMin(BaseParser):
    """度小视（原全民小视频）"""

    async def parse_share_url(self, share_url: str) -> VideoInfo:
        parsed = urlparse(share_url)
        if parsed.hostname == "xspshare.baidu.com":
            return await self.parse_video_id(get_val_from_url_by_query_key(share_url, "vid"))
        # /v/ 旧链接现在跳到百度视频分享页，与好看视频共用作品编号。
        if parsed.hostname == "quanmin.baidu.com" and (match := re.fullmatch(r"/v/([0-9]{1,20})/?", parsed.path)):
            return await HaoKan().parse_video_id(match[1])
        if parsed.hostname == "mbd.baidu.com" and parsed.path == "/newspage/data/videoshare":
            nid = parse_qs(parsed.query).get("nid", [""])[0]
            if match := re.fullmatch(r"sv_([0-9]{1,20})", nid):
                return await HaoKan().parse_video_id(match[1])
        raise ParseError("unsupported", "请粘贴度小视的单条视频分享链接")

    async def parse_video_id(self, video_id: str) -> VideoInfo:
        body = await self.get_json(
            "https://quanmin.hao222.com/wise/growth/api/sv/immerse"
            f"?source=share-h5&pd=qm_share_mvideo&_format=json&vid={video_id}"
        )
        if body["errno"] != 0:
            raise ValueError(body["error"])  # 平台给的原因，交给 classify 归类
        data = body["data"]
        meta = data["meta"]
        if meta["statusText"]:
            raise ValueError(meta["statusText"])  # 作品状态（删了 / 审核中）
        author = data["author"]
        info = VideoInfo(
            video_url="",
            cover_url=meta["image"],
            title=meta["title"] or data["shareInfo"]["title"],
            author=VideoAuthor(uid=author["id"], name=author["name"], avatar=author["icon"]),
        )
        return apply_video_formats(info, await video_formats(meta["video_info"], "https://quanmin.baidu.com/"))
