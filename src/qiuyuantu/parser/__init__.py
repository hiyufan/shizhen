import asyncio
import logging
import traceback
from urllib.parse import urlparse

from .. import progress, stages
from ..convert.signal import public_url
from ..utils import BILI_SHORT_HOSTS, current_source, redact_urls
from . import cooldown, shortlinks
from .acfun import AcFun
from .ai_video import Doubao, Jimeng
from .animation import Animation, file_kind
from .applemusic import AppleMusic
from .base import VideoInfo, VideoSource
from .bilibili import BiliBili
from .bilibili_assets import BiliAssets, is_asset_page
from .bluesky import Bluesky
from .cctv import CCTV
from .direct import direct_media
from .discord import Discord
from .discord import is_sticker_page as is_discord_sticker
from .doupai import DouPai
from .douyin import DouYin
from .emotes import BetterTTV, FrankerFaceZ, SevenTV
from .errors import ParseError, classify
from .eslite import Eslite
from .goofish import SHORT_HOSTS, TAOBAO_ITEM_HOSTS, Goofish
from .haokan import HaoKan
from .hoyoplay import HoYoPlay
from .huaweimusic import SHARE_HOSTS, HuaweiMusic
from .huya import HuYa
from .kuaishou import KuaiShou
from .line import Line
from .lishipin import LiShiPin
from .lvzhou import LvZhou
from .meipai import MeiPai
from .miyoushe import MiYouShe
from .music import NetEaseMusic, QQMusic
from .noto import NotoEmoji
from .pinterest import DOMAINS as PINTEREST_DOMAINS
from .pinterest import Pinterest
from .pipigaoxiao import PiPiGaoXiao
from .pipixia import PiPiXia
from .pixiv import Pixiv
from .pixiv_sketch import PixivSketch
from .qqvideo import QQVideo
from .quanmin import QuanMin
from .quanminkge import QuanMinKGe
from .redbook import RedBook
from .signal import Signal
from .sixroom import SixRoom
from .sohu import Sohu
from .steam import Steam
from .telegram import Telegram, is_sticker_page
from .telegram_post import is_post_page as is_telegram_post
from .threads import Threads
from .tieba import TieBa
from .toutiao import TouTiao
from .twitter import Twitter
from .wechat_channels import WeChatChannels, is_share_page
from .wechat_mp import WeChatMP
from .weibo import WeiBo
from .weishi import WeiShi
from .wutheringwaves import WutheringWaves
from .xiaoheihe import XiaoHeiHe
from .xigua import XiGua
from .xinpianchang import XinPianChang
from .ytdlp import YtDlp, specific_extractor
from .zuiyou import ZuiYou

logger = logging.getLogger(__name__)

# 视频来源与解析器的映射关系
video_source_info_mapping = {
    VideoSource.Jimeng: {"domain_list": ["jimeng.jianying.com"], "parser": Jimeng},
    VideoSource.Doubao: {"domain_list": ["www.doubao.com"], "parser": Doubao},
    VideoSource.Pinterest: {"domain_list": list(PINTEREST_DOMAINS), "parser": Pinterest},
    VideoSource.Eslite: {"domain_list": ["eslite.com"], "parser": Eslite},
    # 淘宝 / 天猫商品没有匿名取法，接到闲鱼解析器只为直接说明原因（见 goofish.TAOBAO_ITEM_HOSTS）
    VideoSource.Goofish: {
        "domain_list": ["goofish.com", "2.taobao.com", *SHORT_HOSTS, *TAOBAO_ITEM_HOSTS],
        "parser": Goofish,
    },
    VideoSource.Animation: {"domain_list": [], "parser": Animation},
    VideoSource.Signal: {"domain_list": ["signal.art"], "parser": Signal},
    VideoSource.SevenTV: {"domain_list": ["7tv.app", "7tv.io"], "parser": SevenTV},
    VideoSource.BetterTTV: {"domain_list": ["betterttv.com"], "parser": BetterTTV},
    VideoSource.FrankerFaceZ: {"domain_list": ["frankerfacez.com"], "parser": FrankerFaceZ},
    VideoSource.Line: {"domain_list": ["store.line.me", "line.me"], "parser": Line},
    VideoSource.NotoEmoji: {"domain_list": ["fonts.gstatic.com"], "parser": NotoEmoji},
    VideoSource.PixivSketch: {"domain_list": ["sketch.pixiv.net"], "parser": PixivSketch},
    VideoSource.Pixiv: {
        "domain_list": ["pixiv.net", "pixiv.me", "i.pximg.net", "phixiv.net", "ppxiv.net", "pixiv.cat", "pixiv.re"],
        "parser": Pixiv,
    },
    VideoSource.Threads: {"domain_list": ["threads.com", "threads.net"], "parser": Threads},
    # m.toutiao.com/is/ 短链、/w/ 微头条；文章和视频由解析器明确说明暂不支持
    VideoSource.TouTiao: {"domain_list": ["toutiao.com"], "parser": TouTiao},
    VideoSource.TieBa: {"domain_list": ["tieba.baidu.com"], "parser": TieBa},
    VideoSource.Bluesky: {"domain_list": ["bsky.app"], "parser": Bluesky},
    VideoSource.XiaoHeiHe: {"domain_list": ["xiaoheihe.cn"], "parser": XiaoHeiHe},
    VideoSource.Steam: {"domain_list": ["store.steampowered.com", "steamcommunity.com", "s.team"], "parser": Steam},
    VideoSource.HoYoPlay: {"domain_list": ["hyp-api.mihoyo.com"], "parser": HoYoPlay},
    VideoSource.WutheringWaves: {"domain_list": ["prod-alicdn-gamestarter.kurogame.com"], "parser": WutheringWaves},
    VideoSource.MiYouShe: {"domain_list": ["miyoushe.com"], "parser": MiYouShe},
    VideoSource.BiliAssets: {"domain_list": [], "parser": BiliAssets},
    VideoSource.Telegram: {"domain_list": [], "parser": Telegram},
    VideoSource.Discord: {"domain_list": [], "parser": Discord},
    VideoSource.WeChatChannels: {"domain_list": [], "parser": WeChatChannels},
    VideoSource.WeChatMP: {"domain_list": ["mp.weixin.qq.com"], "parser": WeChatMP},
    VideoSource.AppleMusic: {"domain_list": ["music.apple.com"], "parser": AppleMusic},
    VideoSource.HuaweiMusic: {
        "domain_list": [*sorted(SHARE_HOSTS), "url.cloud.huawei.com"],
        "parser": HuaweiMusic,
    },
    VideoSource.QQMusic: {
        "domain_list": ["y.qq.com"],
        "parser": QQMusic,
    },
    VideoSource.NetEaseMusic: {
        "domain_list": ["music.163.com", "163cn.tv"],
        "parser": NetEaseMusic,
    },
    VideoSource.AcFun: {
        "domain_list": ["www.acfun.cn"],
        "parser": AcFun,
    },
    VideoSource.CCTV: {
        "domain_list": ["tv.cctv.cn", "tv.cctv.com"],
        "parser": CCTV,
    },
    VideoSource.DouPai: {
        "domain_list": ["doupai.cc"],
        "parser": DouPai,
    },
    VideoSource.DouYin: {
        # douyin.com 连同所有子域名：搜索页 so.、无 www 的网页版、直播频道页 live. 都在这里给出明确答复，
        # 不再落到 yt-dlp 兜底，被报成「要登录」或「不支持的格式」。webcast.amemv.com 是 App 分享直播间的落地页
        "domain_list": ["douyin.com", "www.iesdouyin.com", "webcast.amemv.com"],
        "parser": DouYin,
    },
    VideoSource.HaoKan: {
        "domain_list": [
            "haokan.baidu.com",
            "haokan.hao123.com",
        ],
        "parser": HaoKan,
    },
    VideoSource.BiliBili: {
        "domain_list": [
            "www.bilibili.com",
            *BILI_SHORT_HOSTS,
            "m.bilibili.com",
            "t.bilibili.com",
        ],
        "parser": BiliBili,
    },
    VideoSource.HuYa: {
        "domain_list": ["v.huya.com"],
        "parser": HuYa,
    },
    VideoSource.KuaiShou: {
        # App 分享短链 v.kuaishou.com；网页版 www / live.kuaishou.com、手机落地页 c.kuaishou.com /
        # v.m.chenzhongtech.com / m.gifshow.com 的作品链接也认（解析器从路径里取作品 ID）
        "domain_list": ["kuaishou.com", "chenzhongtech.com", "gifshow.com"],
        "parser": KuaiShou,
    },
    VideoSource.LiShiPin: {
        "domain_list": ["www.pearvideo.com"],
        "parser": LiShiPin,
    },
    VideoSource.LvZhou: {
        "domain_list": ["oasis.weibo.cn"],
        "parser": LvZhou,
    },
    VideoSource.MeiPai: {
        "domain_list": ["meipai.com"],
        "parser": MeiPai,
    },
    VideoSource.PiPiGaoXiao: {
        "domain_list": ["h5.pipigx.com", "h5.ippzone.com"],
        "parser": PiPiGaoXiao,
    },
    VideoSource.PiPiXia: {
        "domain_list": ["h5.pipix.com"],
        "parser": PiPiXia,
    },
    VideoSource.QuanMin: {
        "domain_list": ["xspshare.baidu.com", "quanmin.baidu.com", "mbd.baidu.com"],
        "parser": QuanMin,
    },
    VideoSource.QuanMinKGe: {
        "domain_list": ["kg.qq.com"],
        "parser": QuanMinKGe,
    },
    VideoSource.SixRoom: {
        "domain_list": ["6.cn"],
        "parser": SixRoom,
    },
    VideoSource.Sohu: {
        "domain_list": ["tv.sohu.com", "my.tv.sohu.com"],
        "parser": Sohu,
    },
    VideoSource.WeiBo: {
        "domain_list": [
            "weibo.com",
            # m.weibo.cn 的微博手机链接（以前绿洲登记的是整个 weibo.cn，把它们抢走了；绿洲已停运）
            "m.weibo.cn",
            # App 分享出来的 mapp.api.weibo.cn/fx/<编号>.html，302 到 m.weibo.cn/status/<mid>
            "mapp.api.weibo.cn",
        ],
        "parser": WeiBo,
    },
    VideoSource.WeiShi: {
        "domain_list": ["isee.weishi.qq.com", "video.weishi.qq.com", "h5.weishi.qq.com"],
        "parser": WeiShi,
    },
    VideoSource.XiGua: {
        # m.ixigua.com/video/<id> 是手机网页版链接，以前没列进来，会被当成未知站点交给 yt-dlp
        "domain_list": ["v.ixigua.com", "www.ixigua.com", "m.ixigua.com"],
        "parser": XiGua,
    },
    VideoSource.XinPianChang: {
        "domain_list": ["xinpianchang.com"],
        "parser": XinPianChang,
    },
    VideoSource.ZuiYou: {
        "domain_list": ["share.xiaochuankeji.cn"],
        "parser": ZuiYou,
    },
    VideoSource.RedBook: {
        "domain_list": [
            "www.xiaohongshu.com",
            "rednote.com",
            "xhslink.com",
            "xhslink.cn",
        ],
        "parser": RedBook,
    },
    VideoSource.Twitter: {
        "domain_list": [
            "twitter.com",
            "x.com",
            "t.co",
            "mobile.twitter.com",
        ],
        "parser": Twitter,
    },
    VideoSource.QQVideo: {
        "domain_list": ["v.qq.com", "m.v.qq.com"],
        "parser": QQVideo,
    },
    VideoSource.YtDlp: {
        "domain_list": [
            "youtube.com",
            "youtu.be",
            "tiktok.com",
            "tt.site",
            "instagram.com",
            "vimeo.com",
            "facebook.com",
            "fb.watch",
            "twitch.tv",
            "reddit.com",
            "pinterest.com",
            "pin.it",
            "dailymotion.com",
        ],
        "parser": YtDlp,
    },
}


# 这些站点原生解析失败时退回 yt-dlp（B 站开始强制 WBI 签名、海外出口 412 之类）。
# 以前是每次都和 yt-dlp 同时跑、等它列出高清档位，整次解析被拖到 ~1100ms；
# 现在原生解析器自己从 DASH 接口拿档位，yt-dlp 只在失败时才上。
_FALLBACK_TO_YTDLP = {VideoSource.BiliBili}


async def _ytdlp_extra(share_url: str):
    # 走边缘中继又没有真代理时, yt-dlp 只能从服务器自己的出口访问, 海外机房必 412, 别白等几秒
    from ..convert import relay
    from ..utils import proxy_for

    if relay.enabled() and not proxy_for():
        return None
    progress.emit("fallback", fallback=True)
    try:
        return await asyncio.wait_for(YtDlp().parse_share_url(share_url), 25)
    except Exception:
        return None


def detect_source(share_url: str) -> VideoSource:
    """链接属于哪个平台；没有专用解析器的站点统统交给 yt-dlp 兜底。

    按主机名匹配（本身或子域名）。以前是在整个链接里找子串，pinterest.com / reddit.com
    里藏着 "t.co"，会被当成 X 的链接；参数里带个 x.com 也一样。
    """
    if file_kind(share_url):
        return VideoSource.Animation
    try:
        if is_asset_page(share_url):
            return VideoSource.BiliAssets
        if is_sticker_page(share_url) or is_telegram_post(share_url):
            return VideoSource.Telegram
        if is_discord_sticker(share_url):
            return VideoSource.Discord
        if is_share_page(share_url):
            return VideoSource.WeChatChannels
        host = (urlparse(share_url).hostname or "").lower()
    except ValueError:
        host = ""
    for item_source, item_source_info in video_source_info_mapping.items():
        for domain in item_source_info["domain_list"]:
            if host == domain or host.endswith("." + domain):
                return item_source
    return VideoSource.YtDlp


async def _run_parser(source: VideoSource, share_url: str) -> VideoInfo:
    parser = video_source_info_mapping[source]["parser"]()
    try:
        return await parser.parse_share_url(share_url)
    except Exception as exc:  # noqa: BLE001
        if not await _worth_ytdlp(source, share_url, classify(exc).reason):
            raise
        extra = await _ytdlp_extra(share_url)
        if extra is None or not (extra.formats or extra.video_url or extra.images):
            raise
        extra.source = source.value
        return extra


async def _worth_ytdlp(source: VideoSource, share_url: str, reason: str) -> bool:
    if source == VideoSource.YtDlp:
        return False
    if source in _FALLBACK_TO_YTDLP and reason not in ("deleted", "unsupported", "copyright"):
        # 内容删了 / 链接不对 / 版权内容：换 yt-dlp 也是一样的结果，别让用户多等几秒
        return True
    # 专用解析器不认的链接格式，yt-dlp 若有专门认它的提取器就让它试一次，
    # 免得平台新增的链接样式在补上之前一直失败；它也失败时仍报专用解析器的原因。
    return reason == "unsupported" and bool(await asyncio.to_thread(specific_extractor, share_url))


async def parse_video_share_url(share_url: str) -> VideoInfo:
    """解析分享链接，获取视频信息；失败时抛 ParseError（带 reason，失败在哪一步用 stages.describe 取）。"""
    with stages.tracing():
        return await _parse_share(share_url)


async def _parse_share(share_url: str) -> VideoInfo:
    if shortlinks.is_short(share_url):
        # t.cn 之类的通用短链先跟到落地地址，才知道该交给哪个解析器
        share_url = await shortlinks.expand(share_url)
    if not file_kind(share_url) and (direct := direct_media(share_url)):
        # 平台 CDN 上的图片 / 视频文件地址：不用解析（见 direct.py）
        direct.page_url = share_url
        return direct
    source = detect_source(share_url)
    token = current_source.set(source.value)
    try:
        with cooldown.guard(source.value, share_url):
            video_info = await _run_parser(source, share_url)
    except Exception as exc:  # noqa: BLE001 - 统一归类
        err = classify(exc)
        if err.reason == "parse" and not isinstance(exc, ParseError):
            # 归不了类才说"页面结构变了"。这是唯一需要站长看一眼的分支，
            # 不留现场的话事后只能靠复现去猜（而链接可能已经失效）。
            trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            url = redact_urls(public_url(share_url))
            logger.warning("解析失败无法归类 source=%s url=%s\n%s", source.value, url, redact_urls(trace))
        if err is exc:
            raise  # 写成 raise err from exc 会让它的 __cause__ 指向自己，真正的起因就丢了
        raise err from exc
    finally:
        current_source.reset(token)
    video_info.source = video_info.source or source.value
    video_info.page_url = video_info.page_url or share_url
    if not (
        video_info.video_url
        or video_info.images
        or video_info.music_url
        or video_info.formats
        or video_info.assets
        or video_info.entries
        or video_info.documents
        or video_info.streams
        or video_info.content_kind == "directory"
    ):
        raise ParseError("empty")
    return video_info


async def parse_video_id(source: VideoSource, video_id: str) -> VideoInfo:
    """按平台 + 作品 ID 解析（上游的老接口）。"""
    if not video_id or not source:
        raise ValueError("video_id or source is empty")
    # 旧接口同样需要平台上下文，否则国内代理和中继不会接管它的请求。
    token = current_source.set(source.value)
    try:
        with cooldown.guard(source.value, video_id):
            return await video_source_info_mapping[source]["parser"]().parse_video_id(video_id)
    finally:
        current_source.reset(token)
