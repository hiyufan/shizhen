"""SEO 用的落地页定义：同一个工具，按搜索意图给每类需求一个独立 URL、标题和文案。

首页拿"视频图片提取 / GIF / 实况"这些泛词，落地页各拿一个精确词（"抖音去水印"、"视频转GIF"…），
互相内链，并和 guides.py 里的教程互链。文案都是给人看的，不堆关键词。

标题控制在 30 个汉字以内（百度截断位置），描述 80 个汉字以内。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field

from .guides import GUIDES, Guide

SITE_NAME = "求原图"
SITE_URL = os.environ.get("PARSE_VIDEO_SITE_URL", "").rstrip("/")  # 如 https://example.com；不填就按请求地址
UPDATED = "2026-10-27"

# 站长验证 / 统计代码：直接贴 <meta> 或 <script> 片段
SITE_VERIFICATION_HTML = os.environ.get("PARSE_VIDEO_SITE_VERIFICATION", "")
ANALYTICS_HTML = os.environ.get("PARSE_VIDEO_ANALYTICS", "")
# IndexNow（Bing / Yandex / Seznam / Naver）的提交凭据。这是公开的验证串不是
# 机密：web/pages.py 提供 /{key}.txt 路由，scripts/push_urls.py 用它推送新页面。
INDEXNOW_KEY = "f26b149a71c74f67b3a5d9793914505a"


@dataclass
class Page:
    slug: str  # "" 表示首页
    title: str  # <title>，关键词在前、品牌在后
    description: str
    h1: str  # 允许 <em>（斜体强调的拉丁词）和 <br>
    lead: str
    keywords: str
    placeholder: str = "粘贴分享链接…"
    nav_label: str = ""  # 页脚互链里显示的名字
    faq: list[tuple[str, str]] = field(default_factory=list)  # 这一页专属的问答，排在通用问答前面
    body: list[tuple[str, str]] = field(default_factory=list)  # 这一页独有的正文 (h2, html)，放在工具下方
    guides: list[str] = field(default_factory=list)  # 相关教程 slug
    # 这一页要带上的通用问答（COMMON_FAQ 的键）。整套 7 条只在首页出；落地页各挑最相关的 3 条，
    # 否则 600 多字的通用问答在 9 个页面上一字不差地重复，把各页独有内容稀释成一成左右。
    common: list[str] = field(default_factory=lambda: list(DEFAULT_COMMON))
    updated: str = UPDATED  # 单页修订只更新自己的 sitemap 日期
    sources: tuple[str, ...] = ()  # 对应已注册解析来源，允许同一来源覆盖多个搜索意图
    domains: tuple[str, ...] = ()  # yt-dlp 显式接入域名的搜索入口，新增域名需同步覆盖

    @property
    def path(self) -> str:
        return "/" + self.slug if self.slug else "/"

    @property
    def all_faq(self) -> list[tuple[str, str]]:
        return self.faq + [COMMON_FAQ[k] for k in self.common if k in COMMON_FAQ]


COMMON_FAQ: dict[str, tuple[str, str]] = {
    "links": (
        "支持哪些链接？",
        "支持抖音、小红书、快手、微博、Threads、Instagram、TikTok 等作品，公众号文章媒体、闲鱼商品，以及 QQ 音乐、网易云、Apple Music 和华为音乐封面。相近功能有共用入口，按平台公开资源提供结果。",
    ),
    "watermark": (
        "视频有水印吗？图片是原图吗？",
        "视频取的是平台无水印的播放地址；小红书图片会换成原图分辨率，抖音图集取的是不带水印的 JPEG 原始尺寸。个别平台只提供 720p 的无水印版本。",
    ),
    "iphone": (
        "实况照片怎么导入 iPhone？",
        'iOS 只让 App 往相册写实况，网页做不到。iPhone 上解析后点"存实况视频到相册"，再用剪映或视频转实况的 App（比如免费的"一键实况"）转一下；有 Mac 的话，把实况包里的 JPG 和 MOV 一起拖进 Mac 的"照片"App 就是实况，开了 iCloud 照片会同步到 iPhone。',
    ),
    "android": (
        "安卓动态照片怎么用？",
        "下载的 MVIMG_xxx.MP.jpg 直接保存到手机相册，Google 相册、三星、小米、OPPO、vivo 等相册会识别为动态照片，长按即可播放。",
    ),
    "gifsize": (
        "GIF 太大怎么办？",
        "GIF 的体积主要由宽度 × 帧率 × 时长决定。480 像素宽、12 帧、10 秒大约 10 MB；改成 360 像素宽、10 帧、5 秒就只有 2–3 MB。",
    ),
    "ratelimit": (
        '提示"请求太频繁"？',
        "为了让服务对所有人可用，每个 IP 每分钟的解析次数和同时进行的转换任务数有限制。等一会儿再试就好。",
    ),
    "free": (
        "需要注册或付费吗？",
        "不需要。所有功能免费，不用登录，也不会保存你粘贴的链接和下载的文件（临时文件一小时内自动清理）。",
    ),
}

DEFAULT_COMMON = ["watermark", "ratelimit", "free"]
ALL_COMMON = list(COMMON_FAQ)

PUBLIC_ASSET_EXAMPLES = {
    "stream-emotes": [
        ("7TV PETPET", "https://7tv.app/emotes/01FSNK0GP000038GDBZ91HT6SQ"),
        ("BTTV SourPls", "https://betterttv.com/emotes/566ca38765dbbdab32ec0560"),
        ("FFZ ZrehplaR", "https://www.frankerfacez.com/emoticon/9"),
    ],
    "line-stickers": [("LINE", "https://store.line.me/stickershop/product/5428032/en")],
    "animated-emoji": [("Noto Emoji", "https://fonts.gstatic.com/s/e/notoemoji/latest/1f929/512.webp")],
    "svga-to-gif": [("SVGA", "https://raw.githubusercontent.com/svga/SVGA-Samples/master/kingset.svga")],
    "animation-converter": [("PAG", "https://pag.io/file/like.pag")],
}

PAGES: list[Page] = [
    Page(
        slug="telegram-post-download",
        sources=("telegram",),
        title="Telegram公开频道图片视频下载_单条帖子图集提取 - 求原图",
        description="粘贴 Telegram 公开频道或公开群的单条帖子链接，保存网页提供的图片、相册与视频。图片为网页预览规格，私有和受保护内容不可读取。",
        h1="Telegram 公开图片，<br>视频与图集一起保存。",
        lead="复制 t.me 中具体帖子的链接。无需账号或 Bot；先检查网页实际公开的图片和视频，频道主页不能代替单条帖子。",
        keywords="Telegram频道图片下载,Telegram公开视频下载,t.me帖子下载,Telegram图集保存",
        placeholder="粘贴 t.me/频道名/帖子编号 等公开单帖链接…",
        nav_label="Telegram 公开帖子",
        body=[
            (
                "公开频道与群的单帖",
                "支持 t.me、telegram.me 或 telegram.dog 的公开帖子，包括带 /s/ 的预览地址与公开话题消息。相册图片和视频分别展示，不抓取整个频道。",
            ),
            (
                "图片是网页预览尺寸",
                "Telegram 嵌入页提供的图片最长边为 800 像素。这里保存的是网页实际文件，不是 App 中的原尺寸；想要原尺寸请在 Telegram 里保存。",
            ),
            (
                "视频大小与可见性限制",
                "网页公开提供的视频可以下载或转换；超过网页版大小上限的视频可能只显示封面。私有频道、受保护内容和不可公开访问的消息不会被解锁。",
            ),
        ],
        faq=[
            ("t.me/c/ 私有消息链接可以读取吗？", "不能。私有频道或群的消息只对成员可见，匿名工具无法读取。"),
            (
                "这是 Telegram 贴纸下载工具吗？",
                "这是公开帖子入口；贴纸包或 TGS、WebP 贴纸请使用 Telegram 贴纸工具，两个入口读取的素材不同。",
            ),
        ],
        common=["ratelimit", "free"],
        guides=["social-post-download", "video-to-gif"],
        updated="2026-11-14",
    ),
    Page(
        slug="huawei-music-cover",
        sources=("huaweimusic",),
        title="华为音乐动态封面提取_WebP原图与MP4视频下载 - 求原图",
        description="粘贴华为音乐歌曲、专辑或歌单分享链接，提取公开动态 WebP 和静态封面，可下载转换后的无声 MP4，或转 GIF、实况照片。",
        h1="华为音乐封面，<br>静态动态都能留。",
        lead="复制华为音乐分享链接。动态封面可保留原始 WebP，也能下载无声 MP4；没有公开动画时只提供静态封面。",
        keywords="华为音乐动态封面提取,华为音乐封面下载,华为音乐动态封面MP4,WebP转视频",
        placeholder="粘贴华为音乐歌曲、专辑或歌单分享链接…",
        nav_label="华为音乐封面",
        body=[
            (
                "歌曲和专辑封面",
                "支持华为音乐歌曲与专辑分享页，以及 url.cloud.huawei.com 音乐短链。专辑只取自身或同专辑同封面的动画，不替换成推荐歌曲。",
            ),
            (
                "WebP 与 MP4 分别下载",
                "「下载动态 WebP」保留平台原文件；「下载 MP4」逐帧生成无声视频，保留实际尺寸和帧时序。MP4 是转换结果，不是歌曲、MV 或空间音频预览。",
            ),
            (
                "歌单先选曲再保存",
                "歌单按页列出歌曲，选中一首后再提取其封面；不自动下载整份歌单。动态素材可继续转 GIF、iPhone 实况包或安卓动态照片。",
            ),
        ],
        faq=[
            (
                "App 里会动，这里为什么只有静态封面？",
                "只有分享页公开了动态封面文件时才能提取。客户端专有特效或未公开素材无法还原，也不会把静态图伪造成动画。",
            ),
            (
                "华为音乐封面都是 1000 像素吗？",
                "已验证的动态样本为 1000×1000，但不能据此保证所有作品相同。下载以平台实际素材为准，不放大成所谓高清。",
            ),
        ],
        guides=["huawei-music-cover-download", "music-cover-download", "video-to-live-photo"],
        common=["ratelimit", "free"],
        updated="2026-11-14",
    ),
    Page(
        slug="threads",
        sources=("threads",),
        title="Threads图片视频下载_分享短链与引用原帖媒体提取 - 求原图",
        description="解析 Threads 帖子与分享短链，保存公开图片和视频。外层仅有文字的引用帖可读取公开原帖媒体，保留原作者，视频可继续转换。",
        h1="Threads 图片视频，<br>分享链接直接保存。",
        lead="粘贴帖子或 /share/ 分享短链，检查标题、作者和媒体。引用帖的图片视频来自原帖时，结果会明确说明。",
        keywords="Threads图片下载,Threads视频下载,Threads引用帖下载,threads.net分享链接",
        placeholder="粘贴 threads.com、threads.net 帖子或分享短链…",
        nav_label="Threads 图片视频",
        body=[
            (
                "单帖与轮播",
                "支持 threads.com、threads.net 的公开帖子与 /share/ 短链。图片按实际尺寸选取可用大图，混合轮播保留图片与视频。",
            ),
            (
                "引用帖保留原作者",
                "外层帖子没有媒体时，仅沿它明确引用的原帖取图或视频，最多三层。不会把回复、推荐帖或外链预览当作目标作品。",
            ),
            (
                "视频下载后继续转换",
                "公开 MP4 可下载，或截取片段转 GIF、实况包和动态照片。隐私、年龄或地区限制可能让原帖不可公开读取。",
            ),
        ],
        faq=[
            (
                "为什么引用帖会显示另一个作者？",
                "作者信息对应实际提供媒体的原帖，来源页面仍保留你粘贴的外层帖子，避免把转引者当作原作者。",
            ),
            (
                "能批量下载账号或回复中的媒体吗？",
                "这里只处理当前分享帖子及其明确引用关系，不批量抓取账号、回复或推荐列表。",
            ),
        ],
        guides=["social-post-download", "video-to-gif"],
        common=["ratelimit", "free"],
        updated="2026-11-14",
    ),
    Page(
        slug="bluesky",
        sources=("bluesky",),
        title="Bluesky图片视频下载_单条帖子链接提取上传原文件 - 求原图",
        description="粘贴 Bluesky 单条帖子链接，保存作者上传的原图和视频。支持多图帖、引用帖和自建服务器账号，不用登录，视频可转 GIF 与实况照片。",
        h1="Bluesky 图片视频，<br>直接保存原文件。",
        lead="复制单条帖子的链接，取到的是作者上传的文件，不是网页里重新压缩过的图片。",
        keywords="Bluesky图片下载,Bluesky视频下载,Bluesky原图,bsky.app下载",
        placeholder="粘贴 bsky.app 帖子链接…",
        nav_label="Bluesky 图片视频",
        body=[
            (
                "取作者上传的原文件",
                "Bluesky 网页显示的图片重新压缩过，视频也是分段播放的版本。这里读取作者上传的那一份。上传前已经被 App 压缩的图片不会变得更清晰。",
            ),
            (
                "引用帖和自建服务器",
                "帖子自己有图片或视频时只取自己的；只有文字时，读取它引用的那条帖子，并保留原作者。账号数据放在自建服务器上的帖子也能解析。",
            ),
            (
                "视频可以继续转换",
                "视频可直接下载，也能截取片段转成 GIF、实况照片和动态照片。外链卡片里的图片和 GIF 不会提取。",
            ),
        ],
        faq=[
            (
                "为什么有的公开账号提示取不到？",
                "作者可以设置只让登录用户查看。遇到这类账号会直接说明，不会绕过这个设置。",
            ),
            ("能下载整个账号的图片吗？", "不能，每次只处理一条帖子，也不会提取回复里的图片。"),
        ],
        guides=["social-post-download", "video-to-gif"],
        common=["ratelimit", "free"],
        updated="2026-12-24",
    ),
    Page(
        slug="weibo",
        sources=("weibo", "lvzhou"),
        title="微博原图视频与实况图下载_支持公开分享链接解析 - 求原图",
        description="粘贴单条微博、视频页或 App 分享链接，提取公开图集、视频与自带实况图。保存实际图片规格，视频可转 GIF 或实况照片。",
        h1="微博原图与视频，<br>实况图也能保存。",
        lead="粘贴单条微博、微博视频页或 App 分享链接。转发微博优先显示自己的配图和视频，只有转发文字时再读取原微博的公开媒体。",
        keywords="微博原图下载,微博视频下载,微博实况图保存,绿洲图片提取",
        placeholder="粘贴微博单帖、视频页或 App 分享链接…",
        nav_label="微博原图与实况",
        body=[
            (
                "微博正文图集",
                "微博图集优先选择可验证的大图规格，下载以平台实际文件为准；GIF 保留原格式，不因预览静止就转成单张图片。",
            ),
            (
                "视频和自带实况",
                "视频列出当前公开播放档位，自带实况图可配对保存。直播与直播回放不支持；不保证每条微博都有高分辨率或实况文件。",
            ),
            (
                "绿洲分享链接兼容",
                "同一入口也可尝试 oasis.weibo.cn 的公开绿洲分享页。旧页面必须仍可访问；不会恢复已删除作品或承诺历史链接始终可用。",
            ),
        ],
        faq=[
            ("可以下载整个微博账号吗？", "请使用单条作品链接。工具不会自动抓取账号主页、全部转发或评论。"),
            (
                "微博实况图为什么只显示静态照片？",
                "实况照片由图片和视频组成。请保留配对文件，并使用支持相应格式的相册导入；普通图片查看器通常只显示照片。",
            ),
        ],
        guides=["social-post-download", "video-to-live-photo"],
        common=["ratelimit", "free"],
        updated="2026-12-19",
    ),
    Page(
        slug="wechat-article",
        sources=("wechat-mp",),
        title="微信公众号文章图片视频提取_正文原图在线下载 - 求原图",
        description="粘贴 mp.weixin.qq.com 公众号文章链接，提取公开正文图片、图片消息与可用 MP4 视频。图集逐张保存，视频支持 GIF 和实况转换。",
        h1="微信公众号，<br>原图与视频一起保存。",
        lead="在微信文章菜单里复制完整链接，提取正文图片和文章公开提供的视频。请使用文章地址，不要粘贴公众号主页。",
        keywords="微信公众号图片提取,公众号文章原图下载,微信文章视频下载,mp.weixin.qq.com图片",
        placeholder="粘贴 mp.weixin.qq.com 公众号文章链接…",
        nav_label="公众号图片视频",
        body=[
            (
                "正文图与图片消息",
                "普通图文读取正文中的图片，图片消息保留公开图集；按来源可用规格提供下载，已有图片水印不会被清除。",
            ),
            (
                "文章视频单独保存",
                "文章自有视频按实际公开档位提供下载或转换。文章嵌入的视频号和音频可能不在公开数据里；视频号分享链接请使用视频号工具。",
            ),
            (
                "完整链接更可靠",
                "支持常见 /s/ 短路径和包含文章参数的链接。复制不完整、文章删除或微信要求验证时可能失败，请从微信文章菜单重新复制。",
            ),
        ],
        faq=[
            ("能把整篇文章保存成文档吗？", "这个入口提取媒体，不导出公众号正文文档，也不批量抓取整个账号。"),
            (
                "提示未知错误或需要验证怎么办？",
                "先从微信文章菜单复制完整链接再试。需要平台验证的页面不能保证匿名读取，不要求你上传账号 Cookie 或系统证书。",
            ),
        ],
        guides=["share-link-download", "video-to-live-photo"],
        common=["ratelimit", "free"],
        updated="2026-11-14",
    ),
    Page(
        slug="xianyu-images",
        sources=("goofish",),
        title="闲鱼商品图片视频下载_公开商品分享链接原图提取 - 求原图",
        description="解析闲鱼公开商品和分享短链，提取商品图片及可用视频，保留平台实际文件。仅支持单个公开商品，淘宝天猫商品暂不支持。",
        h1="闲鱼原图，<br>视频也能直接下载。",
        lead="复制闲鱼单个商品的分享链接，预览图片和视频，再选择要保存的文件。已有水印会随原文件保留。",
        keywords="闲鱼商品图片下载,闲鱼原图提取,闲鱼视频下载,goofish分享链接",
        placeholder="粘贴闲鱼商品链接或闲鱼分享短链…",
        nav_label="闲鱼商品图片",
        body=[
            (
                "公开商品图片和视频",
                "读取对应商品公开提供的图片和播放文件，按真实格式保存。不会根据后缀猜出不存在的高清原图，也不会自动去除商品图片水印。",
            ),
            (
                "分享短链先核对商品",
                "闲鱼短链会先定位到商品页。淘宝与天猫商品没有同样的匿名入口，即使使用相似短链，也不会被当作闲鱼商品解析。",
            ),
            (
                "只处理你选中的商品",
                "不抓取卖家全部商品、聊天、订单或账号信息。商品下架、删除或平台要求登录时，可能无法读取公开媒体。",
            ),
        ],
        faq=[
            ("淘宝、天猫商品也能下载吗？", "暂不支持。相似的分享短链不代表同一平台，也不代表商品详情可匿名访问。"),
            (
                "下载的商品图片为什么还有水印？",
                "工具保存平台提供的文件；水印已写进图片时会保留，不能承诺无水印或恢复卖家上传前的原文件。",
            ),
        ],
        guides=["share-link-download", "video-to-gif"],
        common=["ratelimit", "free"],
        updated="2026-11-14",
    ),
    Page(
        slug="eslite-images",
        sources=("eslite",),
        title="诚品线上商品原图下载_书封、商品相册和详情图提取 - 求原图",
        description="粘贴诚品线上（誠品線上）商品链接，下载书籍封面、商品相册和详情里的图片。优先保存公开原图，嵌入的 YouTube 视频可单独解析。",
        h1="<em>Eslite</em> 书封和相册，<br>原图直接下载。",
        lead="复制诚品线上单件商品的网址，粘贴到这里。选一张书封，或把整组商品图一起保存。",
        keywords="诚品线上商品图片下载,誠品線上原圖,诚品书封下载,Eslite商品图,诚品详情图",
        placeholder="粘贴 www.eslite.com/product/ 开头的商品链接…",
        nav_label="诚品商品原图",
        body=[
            (
                "从书封到商品细节",
                "打开商品页，复制浏览器地址栏里的链接。相册图片按商品页的顺序排列，详情里额外的图片排在后面。搜索结果和分类页请先点进具体商品。",
            ),
            (
                "原图有多大？",
                "同一张图常有多种尺寸。优先取诚品提供的原文件，缺少原图时取最大的可用版本。可以在下载后查看文件的像素尺寸。",
            ),
        ],
        faq=[
            (
                "为什么图片比页面上看到的少？",
                "同一个文件可能同时出现在相册和商品介绍中。能确认文件相同时，只保留第一次出现的那张。",
            ),
            (
                "商品介绍里的视频怎么下载？",
                "遇到 YouTube 视频，点「解析视频」查看可用清晰度。视频的访问限制由 YouTube 决定。",
            ),
        ],
        guides=["share-link-download", "video-to-gif"],
        common=["ratelimit", "free"],
        updated="2026-12-26",
    ),
    Page(
        slug="toutiao",
        sources=("toutiao",),
        title="今日头条视频与微头条图片下载_公开分享链接解析 - 求原图",
        description="解析今日头条视频页、微头条图文和 App 分享短链，保存平台实际提供的图片与视频。头条文章和微头条内嵌视频暂不支持。",
        h1="微头条图片，<br>视频分享也能解析。",
        lead="复制微头条或视频本身的分享链接。图文保存页面给出的图片，视频页读取可用播放档位；头条文章暂不支持。",
        keywords="微头条图片下载,今日头条视频下载,头条分享链接解析,微头条原图",
        placeholder="粘贴今日头条视频或微头条分享链接…",
        nav_label="头条视频与图片",
        body=[
            (
                "微头条按帖保存图片",
                "微头条保留当前帖子公开图片和顺序。图片可能带签名，只保存页面实际可用的规格，不移除参数后冒充更高清原图。",
            ),
            (
                "视频请分享视频本身",
                "普通视频页可提取公开播放地址；微头条里仅以内嵌形式存在的视频暂不支持，请打开视频本身再复制分享链接。",
            ),
            (
                "文章与账号目录不在范围内",
                "/article/ 等头条文章暂不提取正文或媒体，也不自动下载账号全部内容。App 分享短链会先解析到对应作品。",
            ),
        ],
        faq=[
            (
                "头条文章链接为什么不能解析？",
                "当前入口支持视频页与微头条图文，文章使用不同页面结构，暂不支持。请核对分享的是哪种内容。",
            ),
            ("能保证每张图片都比预览大吗？", "不能。图片尺寸由页面公开资源决定，保存现有文件不会补出更大的源文件。"),
        ],
        guides=["social-post-download", "share-link-download"],
        common=["ratelimit", "free"],
        updated="2026-11-14",
    ),
    Page(
        slug="tieba",
        sources=("tieba",),
        title="百度贴吧图片视频下载_公开帖子楼主原图批量保存 - 求原图",
        description="粘贴百度贴吧帖子链接，提取楼主发布的原图和视频，图片逐张保存，视频可转 GIF 与实况。不需要登录，不包含其他人的回帖和整个吧的内容。",
        h1="贴吧原图，<br>复制链接就能保存。",
        lead="复制单个帖子的链接，按楼层顺序列出楼主发的图片和视频。图片取平台保存的原图，不是页面里的缩略图。",
        keywords="贴吧图片下载,贴吧原图保存,百度贴吧视频下载,贴吧图片批量下载",
        placeholder="粘贴百度贴吧帖子链接…",
        nav_label="贴吧图片视频",
        body=[
            (
                "只取楼主发的图片和视频",
                "帖子里楼主自己发的图片和视频按楼层顺序列出，其他人的回帖和楼中楼不会混进来。帖子很长时只读取前 90 楼，并在结果里说明。",
            ),
            (
                "保存的是平台原图",
                "帖子页面显示的是缩小后的预览，这里下载平台保存的原图。发帖时已经被压缩，或者自带水印的图片，会按原样保存。",
            ),
            (
                "链接要对应单个帖子",
                "支持 tieba.baidu.com/p/ 开头的帖子链接，带分享参数也可以。吧主页、个人主页和搜索结果不能解析，已删除的帖子会直接说明。",
            ),
        ],
        faq=[
            ("能下载回帖里别人发的图片吗？", "暂时不能。目前只提取楼主自己发的图片和视频，避免把无关回帖混进结果。"),
            (
                "过一段时间后图片打不开怎么办？",
                "贴吧的图片和视频地址带有效期，过期后重新粘贴帖子链接解析一次即可。",
            ),
        ],
        guides=["social-post-download", "share-link-download"],
        common=["ratelimit", "free"],
        updated="2026-12-24",
    ),
    Page(
        slug="xiaoheihe",
        sources=("xiaoheihe",),
        title="小黑盒帖子图片下载_公开图文分享链接原图提取 - 求原图",
        description="粘贴小黑盒帖子分享链接，提取正文里的图片，下载平台保存的原图和 GIF。只支持网页公开了正文的图文帖，视频暂不支持。",
        h1="小黑盒原图，<br>复制链接就能保存。",
        lead="复制单个图文帖的分享链接，按正文顺序列出图片。下载的是平台保存的原图，不是网页里的缩略图。",
        keywords="小黑盒图片下载,小黑盒原图,小黑盒帖子图片保存,小黑盒GIF下载",
        placeholder="粘贴小黑盒帖子分享链接…",
        nav_label="小黑盒图片",
        body=[
            (
                "网页图是缩略图，这里取原图",
                "小黑盒网页会把图片缩小后显示，这里下载平台保存的原图，GIF 保留动画。发帖时已经被压缩的图片不会变得更清晰。",
            ),
            (
                "只支持网页公开正文的帖子",
                "小黑盒只在网页上公开了一部分帖子的正文，其余帖子要在 App 里看或通过验证。遇到这类帖子会直接说明取不到，不会绕过验证。",
            ),
            (
                "只取正文图片",
                "结果不包含评论区图片、作者头像和推荐帖。视频帖、个人主页和游戏页暂不支持。",
            ),
        ],
        faq=[
            (
                "帖子在 App 里能看，为什么这里取不到？",
                "这类帖子没有在网页上公开正文。帖子较新时可以过一段时间再试，但不保证之后一定会公开。",
            ),
            ("能下载小黑盒的视频吗？", "暂时不能。网页公开的正文里没有视频地址，目前只支持图片和 GIF。"),
        ],
        guides=["social-post-download", "share-link-download"],
        common=["ratelimit", "free"],
        updated="2026-12-24",
    ),
    Page(
        slug="instagram",
        domains=("instagram.com",),
        title="Instagram图片视频下载_Reels与混合轮播公开帖提取 - 求原图",
        description="粘贴 Instagram 公开帖子、Reels 或轮播链接，保存可读取的图片和视频。混合轮播按顺序展示，视频可转 GIF 与实况照片。",
        h1="Instagram 原图，<br>视频也能直接保存。",
        lead="粘贴 Instagram 帖子或 Reels 链接。App 复制的 /share/ 短链也可以用，跳到公开帖子后可按顺序查看轮播图片和视频。",
        keywords="Instagram图片下载,Instagram视频下载,Reels下载,Instagram轮播下载",
        placeholder="粘贴 Instagram 帖子、Reels 或轮播链接…",
        nav_label="Instagram 图片视频",
        body=[
            (
                "单图、视频和混合轮播",
                "图片与视频混排时逐项展示，保留帖子顺序。图片取公开数据中可用的大图，视频列出实际可读取的文件或档位。",
            ),
            (
                "Reels 下载与转换",
                "可读取的 Reels 或帖子视频可以下载，也能选择短片段转 GIF、实况包或安卓动态照片。转换不会提高原视频清晰度。",
            ),
            (
                "公开链接也可能受限",
                "Instagram 可能对地区、年龄或服务器访问作限制。工具不批量抓取账号，也不承诺读取私密帖、Stories 或登录后才可见的内容。",
            ),
        ],
        faq=[
            (
                "为什么公开帖子仍提示需要登录？",
                "平台可以限制匿名访问。请先确认帖子在普通浏览器可公开查看；即使如此，服务器也可能暂时受限。",
            ),
            (
                "轮播可以一次看到全部图片和视频吗？",
                "公开数据完整时会按原顺序展示；隐藏或未公开返回的项目无法补取，不能把首个视频当作整个轮播。",
            ),
        ],
        guides=["social-post-download", "video-to-gif"],
        common=["ratelimit", "free"],
        updated="2026-12-19",
    ),
    Page(
        slug="tiktok",
        domains=("tiktok.com", "tt.site"),
        title="TikTok视频与图文下载_公开分享链接转GIF和实况 - 求原图",
        description="粘贴 TikTok 视频、图文或分享短链，读取公开图片与可用视频档位。下载后可截取片段转 GIF、iPhone 实况或安卓动态照片。",
        h1="TikTok 图片视频，<br>分享链接直接保存。",
        lead="复制 TikTok 作品分享链接。视频按平台可用档位下载，图文保留公开图片；是否可读取取决于地区和平台访问限制。",
        keywords="TikTok视频下载,TikTok图文下载,TikTok分享链接解析,TikTok转GIF",
        placeholder="粘贴 TikTok 作品链接或分享短链…",
        nav_label="TikTok 视频图文",
        body=[
            (
                "视频和图文分别处理",
                "视频显示实际可读取的播放文件，图文帖展示公开图片。分享短链先定位到作品，不把个人主页当作一个视频。",
            ),
            (
                "选好片段再转换",
                "下载视频后可继续转 GIF 或实况照片，按片段长度、尺寸和帧率控制体积。静态图片不会被伪造成原作没有的动画。",
            ),
            (
                "地区与访问限制",
                "平台的地区、年龄和访问策略可能导致失败。工具不绕过账号权限，不承诺每条公开链接都能解析，也不批量下载账号。",
            ),
        ],
        faq=[
            (
                "TikTok 和抖音使用同一个入口吗？",
                "都可以在首页粘贴，但两者是不同平台。TikTok 使用此页，抖音使用抖音工具，各自按作品公开数据解析。",
            ),
            (
                "图文里的音乐会一起下载吗？",
                "以解析结果实际提供的媒体为准。图片下载不等于已经获取配乐，也不合成并不存在的图文视频。",
            ),
        ],
        guides=["social-post-download", "video-to-live-photo"],
        common=["ratelimit", "free"],
        updated="2026-11-14",
    ),
    Page(
        slug="ai-video-download",
        sources=("jimeng", "doubao"),
        title="即梦与豆包视频下载_AI 视频分享链接提取与转换 - 求原图",
        description="粘贴即梦或豆包单条视频的公开分享链接，预览并保存平台提供的视频和封面。选取喜欢的片段转成 GIF、iPhone 实况照片或安卓动态照片。",
        h1="AI 视频，<br>从分享链接保存。",
        lead="在即梦或豆包里打开一条视频，点「分享」复制链接。粘贴后核对画面，保存视频或截取片段做成动图。",
        keywords="即梦视频下载,豆包视频下载,即梦分享链接提取,豆包AI视频保存,AI视频转GIF",
        placeholder="粘贴即梦或豆包的单条视频分享链接…",
        nav_label="即梦与豆包视频",
        body=[
            (
                "即梦作品怎么分享",
                "打开想保存的作品，复制分享链接。即梦短链接和单条视频的分享详情页都能用，只会提取这条作品，页面下方的推荐视频不会一起下载。",
            ),
            (
                "豆包里复制哪条链接",
                "点开生成的视频，再点视频上的分享按钮。请保留链接里的分享参数。聊天会话和作品合集无法直接解析。",
            ),
            (
                "把视频片段做成动图",
                "预览后选择转 GIF，拖动时间轴截取想要的片段。也可以选择实况照片或动态照片，保存到手机相册。",
            ),
        ],
        faq=[
            (
                "下载的视频会保留水印吗？",
                "会保留平台提供的画面和标识。清晰度取决于分享页提供的文件，转换格式无法恢复更高分辨率。",
            ),
            (
                "为什么自己能看，分享链接却无法解析？",
                "请在未登录的浏览器里打开链接，确认视频可以公开播放。如果分享已经失效，请回到原作品重新分享。",
            ),
        ],
        guides=["share-link-download", "video-to-gif", "video-to-live-photo"],
        common=["free", "ratelimit"],
        updated="2026-12-19",
    ),
    Page(
        slug="short-video-download",
        sources=(
            "acfun",
            "xigua",
            "weishi",
            "haokan",
            "pipixia",
            "pipigaoxiao",
            "zuiyou",
            "quanmin",
            "doupai",
            "meipai",
            "quanminkge",
            "sixroom",
            "huya",
            "lishipin",
            "xinpianchang",
        ),
        title="西瓜微视AcFun等分享视频下载_国内短视频与图集解析 - 求原图",
        description="汇集西瓜、微视、好看、AcFun、皮皮虾、最右等平台的单条分享解析入口，另兼容梨视频、新片场、虎牙视频与全民K歌等公开作品。",
        h1="分享视频与图集，<br>链接直接下载。",
        lead="粘贴单条作品的分享文字即可识别链接。先检查平台、标题和预览，再保存返回的图片、视频或转换片段。",
        keywords="西瓜视频下载,微视视频下载,AcFun下载,好看视频下载,皮皮虾图集,最右视频保存,梨视频下载,新片场视频提取",
        placeholder="粘贴西瓜、微视、好看、AcFun 等单条作品分享链接…",
        nav_label="国内短视频与图集",
        body=[
            (
                "短视频与社区图集",
                "西瓜、微视、好看视频、AcFun、皮皮虾、皮皮搞笑、最右使用同一输入框；不同平台提供的视频、图集或实况类型并不相同，以结果为准。",
            ),
            (
                "其他公开作品链接",
                "也可尝试梨视频、新片场、虎牙视频、全民K歌、六间房、逗拍和美拍的单条作品。虎牙只处理视频作品，不提供直播录制；需登录或失效的作品可能无法读取。",
            ),
            (
                "旧链接与实际清晰度",
                "度小视（原全民小视频）支持 quanmin.baidu.com/v/ 旧链接及跳转后的百度视频分享页。各平台只列实际返回的规格，不保证所有作品无水印、4K 或原始上传文件。",
            ),
        ],
        faq=[
            (
                "这里支持整个平台批量下载吗？",
                "不支持。请复制具体视频或图文作品，不使用主页、搜索页、账号合集或直播间代替单条作品链接。",
            ),
            (
                "为什么不同平台显示的按钮不一样？",
                "结果只展示来源实际提供的媒体。只有视频就提供视频操作；图集按图片显示，缺少实况文件时不会补造实况。",
            ),
        ],
        guides=["share-link-download", "video-to-gif", "video-to-live-photo"],
        common=["ratelimit", "free"],
        updated="2026-12-19",
    ),
    Page(
        slug="public-video-download",
        sources=("cctv", "qqvideo", "sohu"),
        title="央视网腾讯搜狐公开网页视频下载_实际清晰度解析 - 求原图",
        description="粘贴央视网、腾讯视频或搜狐视频的公开作品页，读取实际可用档位。央视完整 MP4 分段可合并，付费、加密及账号受限内容不保证可用。",
        h1="公开视频，<br>下载后也能转 GIF。",
        lead="输入单条公开作品页链接，检查平台实际返回的清晰度。需要合并的档位由服务器处理，不把播放清单当作完整视频保存。",
        keywords="央视网视频下载,腾讯公开视频下载,搜狐视频下载,央视MP4分段合并",
        placeholder="粘贴央视网、腾讯视频或搜狐公开作品页链接…",
        nav_label="央视腾讯搜狐视频",
        body=[
            (
                "央视网完整分段",
                "央视网有完整 MP4 分段时，可选择实际验证的档位并合并成一个视频。缺少尾段、编码不一致或高档未公开时，不能把部分片段冒充完整节目。",
            ),
            (
                "腾讯与搜狐作品页",
                "支持解析器能识别的公开作品页。清晰度按来源返回的地址或档位展示，不把高清标签等同于作者上传原文件。",
            ),
            (
                "加密与账号权限",
                "需要购买、账号授权或加密播放的内容不保证可用，不提供权限解锁。只有可读取的视频才可以下载并继续做 GIF、实况包或动态照片。",
            ),
        ],
        faq=[
            (
                "能下载全部付费电影和电视剧吗？",
                "不能。公开作品页不等于媒体文件可公开下载，付费、加密和账号限制不能靠粘贴链接解除。",
            ),
            (
                "为什么最高档有时不可用？",
                "平台可能只公开部分档位，也可能让高档文件加密或暂时失效。工具只展示可读取结果，不猜测或伪造更高清地址。",
            ),
        ],
        guides=["share-link-download", "video-to-gif"],
        common=["ratelimit", "free"],
        updated="2026-11-14",
    ),
    Page(
        slug="more-video-sites",
        sources=("ytdlp",),
        domains=("vimeo.com", "facebook.com", "fb.watch", "twitch.tv", "reddit.com", "dailymotion.com"),
        title="FacebookVimeo等公开视频下载_多站点分享链接解析 - 求原图",
        description="尝试解析 Facebook、Vimeo、Twitch、Reddit、Dailymotion 的公开单条视频链接，下载可用格式或转 GIF 与实况；具体支持取决于来源访问限制。",
        h1="更多公开视频，<br>一条链接直接解析。",
        lead="这里汇集通过 yt-dlp 读取的公开视频入口。粘贴具体作品链接，成功后再选择实际格式；不承诺每个站点和每条链接始终可用。",
        keywords="Facebook视频下载,Vimeo视频下载,Twitch视频下载,Reddit视频下载,Dailymotion下载",
        placeholder="粘贴 Facebook、Vimeo、Twitch、Reddit 或 Dailymotion 单条视频链接…",
        nav_label="更多海外视频站",
        body=[
            (
                "公开作品与分享短链",
                "可以尝试 Facebook 或 fb.watch、Vimeo、Twitch、Reddit 和 Dailymotion 的具体视频或作品页。不是为账号主页、搜索结果或整站抓取设计的入口。",
            ),
            (
                "播放预览与下载格式",
                "浏览器预览可能使用兼容版本；需要合并的高清档位通过后台下载任务生成。结果只列来源实际返回的规格，不统一承诺 4K、无水印或原始上传文件。",
            ),
            (
                "权限和临时访问限制",
                "公开视频仍可能有地区、年龄、登录或服务器访问限制。Twitch 直播录制不在此工具提供的范围内；付费、私密或未公开内容不会被解锁。",
            ),
        ],
        faq=[
            (
                "列在这里就保证能下载吗？",
                "不保证。这里表示可以按已接入的解析路径尝试，最终是否可读取取决于平台当时返回的数据与访问规则。",
            ),
            (
                "解析失败会要求我提供密码吗？",
                "不会要求你把账号密码粘贴到这里。若来源需要登录或拒绝服务器访问，结果会说明失败原因。",
            ),
        ],
        guides=["share-link-download", "video-to-gif"],
        common=["ratelimit", "free"],
        updated="2026-11-14",
    ),
    Page(
        slug="pinterest-download",
        guides=["share-link-download", "video-to-gif"],
        domains=("pinterest.com", "pin.it"),
        sources=("pinterest",),
        title="Pinterest原图与轮播视频下载_支持GIF与实况转换 - 求原图",
        description="粘贴 Pinterest 单条 Pin 或 pin.it 分享链接，保存公开图片、轮播与视频；视频可转 GIF、实况照片和安卓动态照片。",
        h1="Pinterest 原图，<br>视频也能带走。",
        lead="粘贴单条 Pin 的链接。图片按平台提供的最大规格保存，混合轮播保留顺序，视频下载后可继续转换。",
        keywords="Pinterest原图下载,Pinterest视频下载,Pinterest轮播下载,pin.it,Pin downloader",
        placeholder="粘贴 pinterest.com/pin/ 或 pin.it 分享链接…",
        nav_label="Pinterest 原图",
        common=["ratelimit", "free"],
        faq=[
            ("能下载整个画板吗？", "目前支持公开单条 Pin，不批量抓取画板、搜索结果或账号收藏。"),
            (
                "一定是 4K 或 8K 原图吗？",
                "保存平台实际提供的图片规格，不放大图片，也不保证平台保留了作者上传前的原文件。",
            ),
        ],
        body=[
            ("图片与轮播", "优先保存平台提供的原始规格，保留轮播里的图片和视频顺序。"),
            ("视频继续转换", "MP4 可直接下载；只有分段流的视频先在服务器合并，再转 GIF、实况照片或动态照片。"),
        ],
        updated="2026-11-14",
    ),
    Page(
        slug="wallpaper-engine",
        title="Wallpaper Engine壁纸素材提取_PKG与TEX转PNG - 求原图",
        description="上传本地 Wallpaper Engine PKG 或 TEX 文件，预览和提取包内图片与 MP4，支持静态纹理转 PNG、逐项下载和 ZIP 打包。",
        h1="壁纸里的原图，<br>也能直接带走。",
        lead="上传本地 PKG 或 TEX，提取图片和视频。静态纹理转 PNG，独立 MP4 可继续转 GIF 或实况照片。",
        keywords="Wallpaper Engine原图,PKG在线解包,TEX转PNG,RePKG,壁纸素材提取",
        nav_label="Wallpaper Engine",
        common=["ratelimit", "free"],
        faq=[
            (
                "能直接下载创意工坊完整壁纸吗？",
                "这里提取你上传的本地文件。创意工坊链接仍由 Steam 工具读取公开预览，不等于下载完整壁纸包。",
            ),
            (
                "能把所有场景壁纸转成视频吗？",
                "不能。这里只提取包内图片与独立视频，不执行场景、脚本或应用，也不重建粒子与交互效果。",
            ),
        ],
        body=[
            ("上传本地文件", "支持最多 128 MB 的 PKG 或 TEX，提取最多 100 个素材。受当前实例上传与磁盘配额限制。"),
            (
                "静态纹理转 PNG",
                "支持 TEXV0005 中的 RGBA8888、R8 和 DXT1、DXT3、DXT5 静态纹理。动画图集和未知格式会说明原因。",
            ),
            ("选择素材下载", "保留包内独立图片和 MP4；可逐项下载或打包 ZIP，视频也可继续使用现有转换工具。"),
        ],
        updated="2026-11-12",
    ),
    Page(
        slug="stream-emotes",
        sources=("7tv", "bttv", "ffz"),
        title="7TV、BTTV、FFZ表情下载_透明GIF转换 - 求原图",
        description="粘贴 7TV、BetterTTV 或 FrankerFaceZ 公开表情链接，保存原格式，动态表情可转透明 GIF、iPhone 实况包和安卓动态照片。",
        h1="直播表情，<br>保存后接着动。",
        lead="7TV、BTTV、FFZ 的公开表情放在一个入口。粘贴单个表情链接，保留原文件，或把动态素材转成透明 GIF。",
        keywords="7TV emote downloader,7TV to GIF,BTTV表情下载,FFZ表情下载,直播表情包下载",
        placeholder="粘贴 7tv.app、betterttv.com 或 frankerfacez.com 表情链接…",
        nav_label="直播表情下载",
        body=[
            (
                "三站公开表情",
                "7TV 保存 WebP；BTTV 按真实类型保存 GIF 或静态图；FFZ 读取公开图片。支持有限的公开集合，超过 200 项时请改用单个表情链接。",
            ),
            (
                "透明动画转 GIF",
                "动态素材先按真实帧读取，再转换。GIF 保留透明背景；实况与动态照片使用普通视频画面。静态表情直接下载，不会补出动画。",
            ),
        ],
        faq=[
            (
                "需要 Twitch 账号吗？",
                "不需要。这里只读取三个表情平台的公开素材，不访问 Twitch 账号接口。部分 BTTV 链接可能只能从公开全局目录中匹配。",
            ),
            (
                "为什么 WebP 在相册里不动？",
                "一些相册只显示预览帧。选择动态表情的「转 GIF」，再下载转换结果；原始 WebP 也会保留。",
            ),
        ],
        guides=["stream-emotes-to-gif"],
    ),
    Page(
        slug="line-stickers",
        sources=("line",),
        title="LINE动态贴图下载_APNG转透明GIF与实况 - 求原图",
        description="读取 LINE 商店公开贴图预览，保存 PNG、APNG，动态贴图可转透明 GIF、实况包和安卓动态照片。无需登录。",
        h1="LINE 动态贴图，<br>换个地方接着动。",
        lead="粘贴 LINE 商店贴图包链接，选择公开展示的贴图。保留 PNG／APNG 原文件，也能把动态预览转成 GIF。",
        keywords="LINE動態貼圖下載,LINE sticker downloader,LINE sticker to GIF,APNG转GIF",
        placeholder="粘贴 store.line.me/stickershop/product/… 贴图包链接…",
        nav_label="LINE 贴图",
        body=[
            (
                "只读取商店公开预览",
                "封面与正文贴图分开，只列出商店页面已经展示的素材。不包含购买后专属内容、声音或自定义文字；emoji 商品另属范围。",
            ),
            (
                "APNG 也是会动的 PNG",
                "文件后缀虽然是 .png，内部可能有多帧。原文件保留透明边缘；转换成 GIF 后可在更多应用中播放，但 GIF 只有 256 色。",
            ),
        ],
        faq=[
            (
                "整个包都能下载吗？",
                "只能逐张保存商店公开的预览。如果商店只展示贴图包封面，核对图片可用后会单独标明。下架或失效的图片无法下载。",
            ),
            (
                "弹出贴图和有声贴图怎么办？",
                "只处理页面提供的图片或动画预览，不合成弹出效果和声音。没有可用预览时会提示无法读取。",
            ),
        ],
        guides=["line-signal-stickers"],
        updated="2026-12-19",
    ),
    Page(
        slug="signal-stickers",
        sources=("signal",),
        title="Signal贴纸包下载_公开链接保存原图与动图 - 求原图",
        description="粘贴完整 Signal 公开贴纸包分享链接，选择贴纸并保存图片。动态贴纸可转换，无需 Signal 账号或 Bot。",
        h1="Signal 贴纸，<br>从分享链接保存。",
        lead="使用包含完整包参数的 signal.art 分享链接，读取公开贴纸清单。选择图片下载；动态贴纸可以继续转换。",
        keywords="Signal sticker downloader,Signal贴纸下载,Signal stickers to PNG,Signal贴纸转GIF",
        placeholder="粘贴完整的 https://signal.art/addstickers/#… 分享链接…",
        nav_label="Signal 贴纸",
        body=[
            (
                "保留完整分享链接",
                "请保留 # 后面的全部包参数。这些参数属于分享链接，缺失后无法读取素材；不用提供账号密码。",
            ),
            (
                "静态与动态分别处理",
                "清单不会保证每张都有动画。静态贴纸直接下载；转换时会检查实际帧数，静态图片不会被当成动态素材。",
            ),
        ],
        faq=[
            (
                "链接完整还是读不到？",
                "文件可能已经失效，或当前网络无法连接平台。可以重新复制公开分享链接再试；仅有包编号不够。",
            ),
            (
                "临时素材过期怎么办？",
                "重新粘贴原始完整分享链接解析即可。下载与转换链接会过期，不适合作为永久图床地址。",
            ),
        ],
        guides=["line-signal-stickers"],
    ),
    Page(
        slug="animated-emoji",
        sources=("noto-emoji",),
        title="Noto动态Emoji下载_WebP与GIF转换 - 求原图",
        description="保存 Google Noto 官方动态 emoji 的 WebP、GIF 和 Lottie 原文件，WebP 动画可转透明 GIF、实况包与动态照片。保留 CC BY 4.0 署名。",
        h1="动态 Emoji，<br>找到喜欢的那个。",
        lead="从 Google Noto 官方动画图库复制素材链接，保留官方 WebP、GIF 或 Lottie 文件，再按需要转换。",
        keywords="animated emoji download,Noto emoji GIF,动态emoji下载,透明emoji动画",
        placeholder="粘贴 fonts.gstatic.com 的 Noto 动态 emoji 素材链接…",
        nav_label="动态 Emoji",
        body=[
            (
                "官方素材与署名",
                "素材来自 Google Noto Animated Emoji，采用 CC BY 4.0。下载和转换后仍需保留作者、许可与来源说明。",
            ),
            (
                "原文件与转换结果",
                "WebP 和 GIF 可以继续转换。Lottie 作为原文件下载，不承诺所有尺寸都能渲染；不同格式的帧数和时长可能不同。",
            ),
        ],
        faq=[
            (
                "可以直接输入一个 Emoji 吗？",
                "当前使用官方素材链接，先在官方动画图库选择 emoji，再复制 WebP、GIF 或 Lottie 地址。",
            )
        ],
        guides=["stream-emotes-to-gif"],
    ),
    Page(
        slug="svga-to-gif",
        sources=("animation", "bilibili-assets"),
        title="SVGA转GIF与MP4_B站装扮动画下载与转换 - 求原图",
        description="上传 SVGA 或粘贴公开文件、B站装扮链接，逐帧还原动画，转透明 GIF、MP4、实况包与动态照片。支持有界的无声 SVGA 1.x 和 2.x。",
        h1="SVGA 动画，<br>转成能保存的格式。",
        lead="上传 SVGA 文件，或粘贴公开素材、B站装扮详情链接。还原动画后预览，保存透明 GIF、MP4 或实况照片。",
        keywords="SVGA转GIF,SVGA转MP4,B站点赞动画下载,B站装扮动画导出,SVGA converter",
        placeholder="粘贴公开 .svga 文件或 B站装扮详情链接…",
        nav_label="SVGA 转 GIF",
        body=[
            (
                "还原动画，不只取图片",
                "读取逐帧变换、透明度、裁切、遮罩和矢量形状，再生成动画。原文件下载与转换结果分开；不把包里的某张图片冒充完整动画。",
            ),
            (
                "转换范围",
                "无声动画支持 SVGA 1.x ZIP 与 2.x 二进制。文件不超过 8 MiB，画布不超过 1024×1024、600 帧或 30 秒，另有总像素限制；含音轨的文件保留原文件下载。",
            ),
        ],
        faq=[
            (
                "B站的 .bin 是什么？",
                "部分装扮的公开动画使用 .bin 后缀保存 SVGA。使用装扮详情链接可识别对应素材，转换时仍会检查文件内容。",
            ),
            (
                "GIF 和实况都透明吗？",
                "GIF 保留透明背景；MP4、实况和安卓动态照片使用普通视频画面。转换失败时仍可下载平台公开的原始文件。",
            ),
        ],
        guides=["special-animation-to-gif"],
    ),
    Page(
        slug="animation-converter",
        sources=("animation",),
        title="PAG、VAP、Spine动画转GIF与视频 - 求原图",
        description="上传 PAG、VAP 或 Spine JSON图集ZIP，预览并转换为透明 GIF、MP4、实况与动态照片。Spine 可选择动画，复杂类型明确提示。",
        h1="特殊动画，<br>预览后再保存。",
        lead="上传 PAG、包含透明区域配置的 VAP，或带骨骼 JSON、atlas 和图片的 Spine ZIP。选择动画后，复用 GIF 与实况转换。",
        keywords="PAG转GIF,VAP转GIF,Spine转GIF,Spine动画导出,PAG converter,VAP animation export",
        placeholder="粘贴公开 .pag、.vap 或 .spine.zip 文件链接，或选择本地文件…",
        nav_label="特殊动画转换",
        body=[
            (
                "PAG 与 VAP",
                "PAG 支持不含字体图层的有界动画。VAP 从文件内配置还原颜色与透明区域；需要额外图片或文字融合的文件不支持，不会猜测缺失配置。",
            ),
            (
                "Spine 先选动画",
                "ZIP 内放一份骨骼 JSON、一份 atlas 和对应 PNG／JPEG。支持 3.5–3.8、4.0–4.2 的区域附件与普通骨骼动画；网格、IK、路径、物理约束和特殊混合模式暂不支持。",
            ),
        ],
        faq=[
            (
                "为什么只有 .skel 不能转换？",
                "这个入口读取 JSON 骨骼与图集，不解析二进制 .skel。请从你有权使用的项目导出 JSON，并把对应图集与图片一起打包。",
            ),
            (
                "文件过大或类型不支持怎么办？",
                "可以缩短动画、降低画布尺寸，或在原制作工具中导出通用视频。工具会说明不支持的类型，不会忽略关键图层后显示成功。",
            ),
        ],
        guides=["special-animation-to-gif"],
    ),
    Page(
        slug="pixiv-download",
        sources=("pixiv",),
        title="Pixiv原图下载_漫画、小说与动图在线解析 - 求原图",
        description="解析 Pixiv 公开插画、漫画、小说和 Ugoira。保存原图、TXT 与帧包，作者、系列、标签、榜单和集合按页选择作品，无需账号。",
        h1="Pixiv 的作品，<br>原图与动画一起保存。",
        lead="粘贴公开作品或目录链接。图片按原格式下载，小说另存 TXT；作者、系列和集合先选作品，Ugoira 还能转 GIF 与实况。",
        keywords="Pixiv原图下载,Pixiv漫画下载,Pixiv小说TXT,Pixiv链接解析",
        placeholder="粘贴 Pixiv 作品、作者、系列或集合链接…",
        nav_label="Pixiv 原图与小说",
        body=[
            (
                "单篇作品与目录",
                "插画和漫画保留正文页序；作者、系列、标签、排行榜与 Collections 按页列出作品，点选后继续解析。目录不会自动整批下载。",
            ),
            (
                "小说与插图分别保存",
                "小说提供纯文本 TXT，保留 Pixiv 原文标记；封面、上传插图和引用作品分别列出。集合里的外部链接只提供原页面入口。",
            ),
            (
                "公开访问的范围",
                "只处理平台匿名提供的内容。私密、年龄受限、已删除、收藏夹和关注动态可能无法读取；URL 限定作品需要完整链接。",
            ),
        ],
        faq=[
            (
                "支持所有 Pixiv 链接吗？",
                "支持主站主要公开作品和目录，以及常见短链、旧作品链接；不保证账号或权限受限内容，也不包含 FANBOX、BOOTH 等独立服务。",
            )
        ],
        guides=["pixiv-original-images", "pixiv-ugoira-to-gif"],
        common=["free", "ratelimit"],
    ),
    Page(
        slug="pixiv-ugoira",
        sources=("pixiv",),
        title="Pixiv动图下载_Ugoira转GIF与实况照片 - 求原图",
        description="下载 Pixiv Ugoira 帧包与逐帧时序 JSON，转为 MP4、GIF、iPhone 实况包或安卓动态照片。保留播放节奏，无需登录。",
        h1="Pixiv 动图，<br>把帧包变成 <em>GIF</em>。",
        lead="Ugoira 不是普通 GIF。下载帧包与时序文件，或直接交给转换器，制作 GIF、实况照片和安卓动态照片。",
        keywords="Pixiv动图下载,Ugoira转GIF,Pixiv转实况,Ugoira MP4",
        placeholder="粘贴 Pixiv Ugoira 作品链接…",
        nav_label="Pixiv 动图转 GIF",
        body=[
            (
                "帧包需要配合时序",
                "ZIP 保存每一帧，JSON 保存每帧停留时长。两份文件一起保留才能还原动画；转换器按实际时序准备视频。",
            ),
            (
                "帧包尺寸与原图尺寸",
                "平台播放帧包可能小于作者的独立原始帧。这里下载平台返回的帧包，不按文件名推断原始画质。当前转换上限为 600 帧、30 秒，并受文件和像素限制。",
            ),
        ],
        faq=[("静态插画可以转动图吗？", "静态作品直接保存原图；只有平台提供逐帧动画的 Ugoira 才显示动画转换入口。")],
        guides=["pixiv-ugoira-to-gif", "pixiv-original-images"],
        common=["free", "ratelimit"],
    ),
    Page(
        slug="pixiv-sketch",
        sources=("pixiv-sketch",),
        title="Pixiv Sketch原图下载_公开帖子图片提取 - 求原图",
        description="粘贴 Pixiv Sketch 公开帖子或作者链接，按页选择帖子，保存平台提供的原始图片。不需要 Pixiv 账号。",
        h1="Sketch 里的画，<br>按原始格式保存。",
        lead="复制 Sketch 公开帖子或作者主页链接。目录按页展示，点选帖子后保存原始图片。",
        keywords="Pixiv Sketch下载,Sketch原图,Pixiv Sketch图片保存",
        placeholder="粘贴 sketch.pixiv.net 帖子或作者链接…",
        nav_label="Pixiv Sketch 原图",
        body=[
            (
                "公开图片与作者目录",
                "只提取公开帖子的图片，不包含直播、私密或年龄受限内容。作者目录可以翻页，图片逐张保存。",
            )
        ],
        faq=[
            (
                "Sketch 和 Pixiv 主站是同一个入口吗？",
                "两者使用各自的公开接口。这个页面用于 sketch.pixiv.net；主站插画、漫画、小说和动图请使用 Pixiv 工具。",
            )
        ],
        guides=["pixiv-original-images"],
        common=["free", "ratelimit"],
    ),
    Page(
        slug="discord-stickers",
        sources=("discord",),
        title="Discord动态贴纸下载_APNG与Lottie转透明GIF - 求原图",
        description="粘贴 Discord 公开贴纸包或贴纸素材链接，下载 APNG、Lottie JSON 原文件，转透明 GIF、iPhone 实况包和安卓动态照片。匿名读取官方公开目录，无需 Token。",
        h1="Discord 贴纸，<br>换个地方接着动。",
        lead="从官方公开目录提取贴纸，下载 APNG 与 Lottie 原文件，或转成透明 GIF、实况与动态照片。不需要 Discord 账号或 Bot Token。",
        keywords="Discord贴纸下载,Discord动态贴纸,APNG转GIF,Lottie转GIF,Discord sticker downloader",
        placeholder="粘贴 Discord 贴纸包商店链接或 stickers 素材链接…",
        nav_label="Discord 贴纸",
        body=[
            (
                "公开贴纸包与单个贴纸",
                "支持官方公开目录中的贴纸包商店链接、贴纸包编号链接，以及对应的 stickers 素材链接。按目录中的真实格式下载，不读取聊天记录或私人服务器。",
            ),
            (
                "APNG 与 Lottie 转 GIF",
                'APNG 是会动的 PNG，下载后相册可能只显示首帧；Lottie 是 JSON 动画，点「转 GIF」后可预览。透明 GIF 保留背景透明，实况与动态照片使用普通视频画面。<a href="/guide/discord-stickers-to-gif">查看保存与转换教程</a>。',
            ),
        ],
        faq=[
            (
                "为什么有些 Discord 贴纸无法解析？",
                "这个入口只匹配 Discord 官方当前公开目录中的素材。私人服务器、聊天消息、表情符号和目录外的贴纸暂不支持；不需要为此上传账号 Token。",
            ),
            (
                "保存贴纸后能在 Discord 中发送吗？",
                "这里只下载和转换公开素材。Discord 内的贴纸发送权限仍由账号、服务器和订阅规则决定。",
            ),
        ],
        guides=["discord-stickers-to-gif", "telegram-tgs-to-gif"],
        common=["free", "ratelimit"],
    ),
    Page(
        slug="telegram-stickers",
        sources=("telegram",),
        title="Telegram贴纸下载_TGS转GIF与实况照片 - 求原图",
        description="粘贴 Telegram 贴纸包链接，提取公开目录已收录的 TGS 与 WebP 素材。TGS 可转透明 GIF、iPhone 实况包和安卓动态照片，无需账号或 Bot Token。",
        h1="Telegram 贴纸，<br>保存后接着动。",
        lead="粘贴 addstickers 贴纸包链接，读取公开目录已收录的素材。下载 TGS 原文件，或选一个表情转成透明 GIF、实况与动态照片。",
        keywords="Telegram贴纸下载,TGS转GIF,Telegram动态贴纸,透明GIF,Telegram sticker downloader",
        placeholder="粘贴 Telegram 贴纸包链接，如 https://t.me/addstickers/HotCherry",
        nav_label="Telegram 贴纸",
        body=[
            (
                "公开收录的贴纸包",
                "素材来自 Stickers.wiki 公开目录，不需要在本站登录 Telegram。目录未收录、已经下架或版本不同的贴纸包可能无法取得；结果会标明来源。",
            ),
            (
                "TGS 转透明 GIF",
                "每个动态贴纸可单独下载 TGS，或点「转 GIF」。GIF 保留透明背景；实况与动态照片使用普通视频画面。<a "
                'href="/guide/telegram-tgs-to-gif">查看贴纸保存与转换教程</a>。',
            ),
        ],
        faq=[
            (
                "为什么有些贴纸包没有结果？",
                "匿名读取依赖公开目录已经收录的版本，无法覆盖全部 Telegram 贴纸包。请核对 addstickers 链接；这个入口目前不提供聊天记录、自定义表情包或私人素材下载。",
            )
        ],
        guides=["telegram-tgs-to-gif", "wechat-gif-1mb"],
        common=["free", "ratelimit"],
    ),
    Page(
        slug="wechat-channels",
        sources=("wechat-channels",),
        title="微信视频号视频下载_匿名解析分享链接与封面图片 - 求原图",
        description="粘贴视频号 sph 分享链接，匿名解析视频与封面，支持下载、转 GIF、实况与动态照片。官方预览核对作品，Aiys 或 BugPk 公益接口补充视频，无需微信或元宝凭证。",
        h1="视频号的片段，<br>下载或做成实况。",
        lead="复制视频号的 sph 分享链接，下载公开视频与封面。选一小段转 GIF、iPhone 实况包或安卓动态照片，不需要账号凭证。",
        keywords="微信视频号视频下载,视频号封面下载,视频号转GIF,视频号实况照片,视频号分享链接解析",
        placeholder="粘贴视频号分享链接，如 https://weixin.qq.com/sph/…",
        nav_label="微信视频号",
        body=[
            (
                "视频与封面分别保存",
                "标题、作者与封面来自视频号官方公开预览。视频由 Aiys 或 BugPk 公益接口匿名补充，核对标题与作者一致后才展示，不要求微信或元宝 Cookie。",
            ),
            (
                "下载后也能转换",
                '有可用视频时，可直接下载或截取片段转换。公益接口不可用或作品核对失败时保留官方封面，并明确提示。<a href="/guide/wechat-channels-download">查看视频下载与转换教程</a>。',
            ),
        ],
        faq=[
            (
                "为什么能显示封面，却没有视频下载？",
                "官方匿名预览可能只开放封面，视频另依赖公益接口当前可用性。失效、受限或无法核对的作品可能只有封面；不保证私人内容、付费内容与直播回放，也不承诺固定清晰度。",
            )
        ],
        guides=["wechat-channels-download", "video-to-live-photo"],
        common=["free", "ratelimit"],
    ),
    Page(
        slug="wuthering-waves-wallpaper",
        sources=("wutheringwaves",),
        title="鸣潮国际服启动器壁纸下载_动态背景转GIF与实况 - 求原图",
        description="下载鸣潮国际服当前启动器的公开壁纸与背景视频。静态首帧按原图保存，动态背景可截取片段，转 GIF、iPhone 实况包或安卓动态照片。",
        h1="鸣潮启动器的风景，<br>也能随身收藏。",
        lead="选择鸣潮国际服，读取当前启动器公开背景。下载原图或视频，也可以选一小段做成 GIF 与实况照片。",
        keywords="鸣潮壁纸下载,鸣潮启动器动态背景,Wuthering Waves wallpaper,鸣潮动态壁纸转GIF",
        nav_label="鸣潮壁纸",
        body=[
            (
                "当前国际服背景",
                "工具跟随启动器当前配置，展示实际提供的图片与视频。版本更新后素材可能变化；不提供国服或历史版本壁纸档案。",
            ),
            (
                "选一段，做成动态照片",
                "动态背景点「转 GIF」或「做成实况照片」，准备完成后选择片段。安卓用户可切换动态照片；<a "
                'href="/guide/wuthering-waves-wallpaper-download">查看保存与导入步骤</a>。',
            ),
        ],
        faq=[
            (
                "每个版本都有动态壁纸吗？",
                "取决于启动器当前提供的素材。只有图片时只显示原图下载，视频存在时才提供动态转换。",
            )
        ],
        guides=["wuthering-waves-wallpaper-download", "video-to-live-photo"],
        common=["free", "ratelimit"],
    ),
    Page(
        slug="miyoushe-images",
        sources=("miyoushe",),
        title="米游社帖子原图下载_高清图集与动态GIF保存 - 求原图",
        description="粘贴米游社单篇帖子链接，提取正文图片并按原始格式逐张保存。支持原神、星穹铁道、绝区零等社区帖子，GIF 保留动效，也能继续转换。",
        h1="米游社里的好图，<br>按原格式保存。",
        lead="复制单篇帖子的完整分享链接。提取正文图集，逐张下载原图；帖子里的 GIF 还能转成实况或安卓动态照片。",
        keywords="米游社原图下载,米游社图集保存,原神壁纸原图,星穹铁道壁纸下载,米游社GIF保存",
        placeholder="粘贴米游社帖子链接，如 https://www.miyoushe.com/ys/article/…",
        nav_label="米游社原图",
        body=[
            (
                "提取正文，不混入头像与推荐图",
                "按当前帖子的正文图片列表保留顺序与原始地址，不把作者头像、单独的封面或推荐帖图片混进图集。图片尺寸以平台提供的文件为准。",
            ),
            (
                "下载后保留真实图片格式",
                'PNG、JPEG、GIF 按文件实际类型保存。动态 GIF 可以继续转换，静态图直接下载；<a href="/guide/miyoushe-original-images">查看米游社原图保存教程</a>。',
            ),
        ],
        faq=[
            (
                "支持作者主页、评论区或 HoYoLAB 吗？",
                "目前支持米游社单篇公开帖子的正文图集，不批量抓取作者主页、评论区，也不把 HoYoLAB 当作已支持的平台。纯视频帖没有正文图片时会提示无图。",
            )
        ],
        guides=["miyoushe-original-images", "hoyoplay-wallpaper-download"],
        common=["free", "ratelimit"],
    ),
    Page(
        slug="bilibili-assets",
        sources=("bilibili-assets",),
        title="B站装扮与收藏集公开素材下载_动态卡片转GIF - 求原图",
        description="粘贴 B 站装扮或收藏集详情链接，下载公开展示的背景、卡片图片与动态视频。每份素材独立预览、下载，动态素材可转 GIF、实况与动态照片。",
        h1="B站的动态卡片，<br>下载后继续创作。",
        lead="粘贴装扮或收藏集详情页的完整链接，读取当前公开素材。选中喜欢的图片或视频，单独下载，也能把动态视频做成 GIF。",
        keywords="B站装扮下载,B站收藏集动态卡片下载,B站背景视频,Bilibili动态卡片转GIF",
        placeholder="粘贴 B 站装扮或收藏集详情页完整链接…",
        nav_label="B站装扮与收藏集",
        body=[
            (
                "图片和视频分别展示",
                "同一套装里的背景、卡片和表情是不同素材，每份都可单独下载。动态视频旁可直接打开转换器，不需要把整个套装先下载到电脑。",
            ),
            (
                "以公开展示的素材为准",
                '只读取平台公开返回的图片与视频，不解锁账号权益，也不提供客户端私有缓存中的素材。<a href="/guide/bilibili-collection-assets">查看链接格式与转换教程</a>。',
            ),
        ],
        faq=[
            (
                "为什么收藏集链接缺少参数会失败？",
                "收藏集详情链接需要同时保留 act_id 与 lottery_id，装扮链接需要 id。请打开详情页复制完整网址；首页、搜索页和缩短后的不完整链接不对应具体素材。",
            ),
            (
                "所有装扮动画都能下载吗？",
                "不能。只显示当前公开接口提供的图片与视频；专用动画包和账号内素材不在范围内。视频链接可能过期，下载失败时可重新解析。",
            ),
        ],
        guides=["bilibili-collection-assets", "wechat-gif-1mb"],
        common=["free", "ratelimit"],
    ),
    Page(
        slug="steam-assets",
        sources=("steam",),
        title="Steam动态头像与头像框下载_APNG转GIF - 求原图",
        description="粘贴 Steam 点数商店物品链接，或翻页浏览动态头像和头像框。保存 GIF、APNG、贴纸和背景视频，动态图片还可转 GIF 与实况照片。",
        h1="Steam 动态素材，<br>原样保存。",
        lead="粘贴点数商店的物品链接，或从头像分类页挑选动态头像和头像框。动态 PNG 可以原样保存，也能转成 GIF。",
        keywords="Steam动态头像下载,Steam头像框下载,Steam点数商店素材,APNG转GIF,Steam透明头像框,Steam背景视频下载",
        placeholder="粘贴 Steam 点数商店物品或头像分类链接…",
        nav_label="Steam 动态素材",
        body=[
            (
                "能下载哪些 Steam 素材",
                "动态头像通常是 GIF，头像框和贴纸可能是扩展名为 .png 的 APNG；背景视频按平台提供的 MP4 或 WebM 保存。只读取公开素材，不需要登录 Steam。",
            ),
            (
                "PNG 不动时怎么办",
                "部分相册不播放 APNG，但文件本身仍含多帧。下载原图保留原格式，或点「转 GIF」提高兼容性。GIF 支持透明背景；实况照片使用普通视频画面。<a "
                'href="/guide/steam-animated-assets">查看 Steam 动态素材保存教程</a>。',
            ),
        ],
        faq=[
            (
                "需要购买物品才能下载吗？",
                "提取的是点数商店公开展示的素材，不校验购买状态。保存文件不会解锁 Steam 账号里的头像、头像框或背景。",
            ),
            (
                "可以按分类浏览头像和头像框吗？",
                "可以。粘贴点数商店的 /c/avatar 分类页或其中的动态头像、头像框子分类链接，翻页选中物品后再下载。其他分类请复制带 /reward/ 的单个物品链接。",
            ),
        ],
        guides=["steam-animated-assets", "wechat-gif-1mb"],
        updated="2026-12-19",
        common=["free", "ratelimit"],
    ),
    Page(
        slug="hoyoplay-wallpaper",
        sources=("hoyoplay",),
        title="HoYoPlay壁纸下载_原神星穹铁道绝区零动态背景 - 求原图",
        description="选择原神、崩坏星穹铁道、绝区零或崩坏3，提取当前国服 HoYoPlay 启动器公开壁纸。静态原图直接保存，动态背景可下载视频、转 GIF 或实况照片。",
        h1="启动器里的风景，<br>留在你的相册。",
        lead="选择游戏，提取当前国服 HoYoPlay 启动器的公开背景。静态壁纸直接下载，有动态视频时也能继续转 GIF 与实况照片。",
        keywords="HoYoPlay壁纸下载,原神启动器壁纸,星穹铁道动态壁纸,绝区零启动器背景,崩坏3壁纸,米哈游启动器壁纸",
        nav_label="HoYoPlay 壁纸",
        body=[
            (
                "当前版本的公开壁纸",
                "支持原神、崩坏：星穹铁道、绝区零与崩坏 3 的国服启动器背景。页面每次解析当前公开数据；同一游戏可能有多张图片，动态视频是否提供取决于当前版本。",
            ),
            (
                "从壁纸到 GIF 与实况",
                "原图保留平台实际格式；动态背景可下载 WebM，也可选一小段转换成 GIF、iPhone 实况包或安卓动态照片。<a "
                'href="/guide/hoyoplay-wallpaper-download">查看下载与导入教程</a>。',
            ),
        ],
        faq=[
            (
                "可以下载历史版本的启动器壁纸吗？",
                "这里提取当前公开接口返回的素材，不提供历史壁纸档案。版本更新后，结果可能变化。",
            ),
            (
                "为什么有些游戏只显示图片？",
                "不是每个版本都提供动态背景。平台没有返回视频时，只提供原图下载，不会把静态图伪装成动态壁纸。",
            ),
        ],
        guides=["hoyoplay-wallpaper-download", "video-to-live-photo"],
        common=["free", "ratelimit"],
    ),
    Page(
        slug="apple-music-cover",
        sources=("applemusic",),
        title="Apple Music封面下载_动态专辑封面转GIF - 求原图",
        description="粘贴 Apple Music 歌曲、专辑或歌单链接，下载高清封面。作品提供公开动态封面时，可下载 MP4，或转换为 GIF、实况照片与安卓动态照片。",
        h1="Apple Music 封面，<br>静态与动态都能留。",
        lead="复制歌曲、专辑或歌单的网页链接，下载封面图片；作品有公开动态封面时，另提供视频下载和 GIF、实况转换。",
        keywords="Apple Music封面下载,Apple Music动态封面,苹果音乐专辑封面原图,Apple Music artwork downloader,动态专辑封面转GIF",
        placeholder="粘贴 music.apple.com 歌曲、专辑或歌单链接…",
        nav_label="Apple Music 封面",
        body=[
            (
                "封面图片与动态视频分开保存",
                "「下载封面」保存静态图片；有公开动态版本时，「下载动态封面」提供方形或竖版 MP4。没有动态版本的作品只显示图片下载，不需要 Apple Music 订阅或在本站登录。",
            ),
            (
                "动态封面继续转 GIF",
                '点「转 GIF」或「做成实况照片」，等待视频准备完成后选择片段。只提取网页公开封面，不下载歌曲音频。QQ 音乐与网易云的封面可从<a href="/qq-music-cover">QQ 音乐</a>、<a '
                'href="/netease-music-cover">网易云音乐</a>工具进入。',
            ),
        ],
        faq=[
            (
                "每张专辑都有动态封面吗？",
                "不是。是否提供、方形或竖版有哪些版本，由作品当前的公开网页决定；不同地区或时间可能不同。",
            ),
            (
                "歌曲链接会提取什么？",
                "通常是歌曲所属专辑的封面。歌单链接提取歌单本身的封面，不会逐首下载歌单内的歌曲图片。",
            ),
        ],
        guides=["music-cover-download", "video-to-live-photo"],
        common=["free", "ratelimit"],
    ),
    Page(
        slug="",
        title="求原图 - 抖音小红书原图和无水印视频提取，视频转 GIF 和实况照片",
        description="粘贴分享链接，提取抖音、小红书等平台的无水印视频与原图，下载 QQ 音乐、网易云歌单和专辑封面。动态封面与视频可转 GIF、实况照片，免费不用登录。",
        h1="把视频定格成 <em>GIF</em>、<br>实况与原图。",
        lead="粘贴抖音、小红书、即梦、豆包、YouTube 或 X 的分享文字。核对预览后，保存图片、下载视频，或选一段做成动图。",
        keywords="求原图,原图下载,视频提取,图片提取,去水印,视频转GIF,视频转实况照片,视频定格,定格,抖音,小红书,快手,YouTube,推特",
        nav_label="首页",
        common=ALL_COMMON,  # 首页承载完整问答，落地页各挑最相关的 3 条
        guides=["xiaohongshu-live-photo-iphone", "video-to-gif", "video-to-live-photo"],
        updated="2026-12-19",
    ),
    Page(
        slug="netease-music-cover",
        sources=("netease",),
        title="网易云音乐封面提取_歌单专辑原图下载_动态封面转GIF - 求原图",
        description="在线提取网易云音乐歌曲、专辑和歌单的封面原图，也支持下载公开动态的正文图片。动态 WebP 封面可保留原格式，或转 GIF、iPhone 实况照片。免费不用登录。",
        h1="网易云音乐封面，<br>会动的也能带走。",
        lead="把歌曲、专辑或歌单链接贴进来，拿到对应的封面图片。歌单取歌单自己的封面；动态封面可直接下载，也能继续转 GIF 与实况照片。",
        keywords="网易云音乐封面提取,网易云歌单封面下载,网易云专辑封面原图,网易云动态封面下载,网易云动态图片下载,动态WebP转GIF,歌单封面转实况",
        placeholder="粘贴网易云歌曲、专辑、歌单或动态分享链接…",
        nav_label="网易云封面下载",
        body=[
            (
                "歌单封面，不是第一首歌",
                "歌曲链接提取歌曲对应的专辑封面，专辑链接取专辑封面，歌单链接取歌单本身的封面。无需逐首解析，也不会把歌单里的第一首歌曲当成歌单封面。",
            ),
            (
                "下载动态封面，保留原格式",
                "封面可能是 JPEG、PNG、GIF 或 WebP，以平台返回的实际文件为准。地址以 .jpg 结尾也可能是动态 WebP，下载时按真实格式保存，不把动图变成静态截图。原图尺寸取决于平台提供的资源，不承诺固定高清尺寸。",
            ),
            (
                "把喜欢的动态封面做成 GIF",
                '解析后点「转 GIF」，可调整片段、帧率和大小；也可点「做成实况照片」，或在转换器切换安卓动态照片。<a href="/guide/music-cover-download">查看封面下载与转换教程</a>。',
            ),
        ],
        faq=[
            (
                "怎么保存网易云音乐动态里的原图？",
                "打开单条公开动态并复制分享链接，粘贴后可以下载动态正文里的原图。支持 163cn.tv 短链接。",
            ),
            (
                "网易云动态封面为什么下载成 WebP？",
                "WebP 可以包含多帧动画。平台返回动态 WebP 时，下载会保留原文件和动效；如果接收应用不支持 WebP，可在这里转成 GIF。修改扩展名并不会转换文件格式。",
            ),
            (
                "能下载歌单里的全部歌曲封面或音乐吗？",
                "这里提取分享链接对应的一张封面，不批量下载歌单内每首歌曲的封面，也不下载歌曲音频。私密、已删除或不可公开访问的内容可能无法提取。",
            ),
        ],
        common=["iphone", "free"],
        guides=["music-cover-download", "wechat-gif-1mb", "video-to-live-photo"],
    ),
    Page(
        slug="qq-music-cover",
        sources=("qqmusic",),
        title="QQ音乐动态封面下载_歌曲专辑歌单原图与MP4提取 - 求原图",
        description="提取 QQ 音乐歌曲、专辑、歌单和 MV 封面，优先验证公开原图。歌曲和专辑的动态封面可下载方形版或完整原版 MP4，也能转 GIF 或实况照片。",
        h1="QQ 音乐封面，<br>贴链接，取原图。",
        lead="粘贴 QQ 音乐歌曲、专辑、歌单或 MV 链接。MV 只提取静态封面。歌曲或专辑有公开动态封面时，可选方形版或完整原版。",
        keywords="QQ音乐封面提取,QQ音乐封面下载,QQ音乐歌单封面,QQ音乐专辑封面原图,QQ音乐高清封面,QQ音乐歌曲封面保存",
        placeholder="粘贴 QQ 音乐歌曲、专辑、歌单或 MV 分享链接…",
        nav_label="QQ 音乐封面下载",
        body=[
            (
                "歌曲、专辑和歌单都支持",
                "从 QQ 音乐 App 的分享菜单复制链接，或者使用网页版作品地址。歌曲取其专辑封面；歌单取自己的封面，不会改为列表里第一首歌的图片。",
            ),
            (
                "封面能有多清晰",
                "歌曲与专辑封面优先验证源文件地址，实测样本可取 2048×2048；没有源文件时提供可用的高清版本。歌单目前请求 1000×1000，下载尺寸以平台实际文件为准。",
            ),
            (
                "下载后还能做什么",
                '静态封面按真实格式保存。动态视频可下载方形版或完整原版；方形版优先使用平台方形素材，没有时中心裁切，转换默认用方形版。另有<a href="/huawei-music-cover">华为音乐动态封面</a>与<a href="/netease-music-cover">网易云封面</a>入口。',
            ),
        ],
        faq=[
            (
                "QQ 音乐封面提取需要登录或安装插件吗？",
                "公开的歌曲、专辑和歌单封面无需在本站登录，也不用安装浏览器插件；复制分享链接即可。作品下架、设为私密或平台限制访问时可能不可用。",
            ),
            (
                "QQ 音乐封面支持转 GIF 或实况吗？",
                "平台公开动态素材时，可以下载视频并转 GIF、实况包或动态照片。静态封面只保存原图，不会伪造动态效果；不是每张专辑都有公开动画。",
            ),
        ],
        common=["ratelimit", "free"],
        guides=["music-cover-download", "video-to-gif"],
        updated="2026-12-19",
    ),
    Page(
        slug="douyin",
        sources=("douyin",),
        title="抖音去水印下载_无水印视频_图集原图_实况图提取 - 求原图",
        description="在线解析抖音分享链接：无水印视频（含 H.265 高清档）、图集无水印原图、实况图打包成 iPhone 实况或安卓动态照片、背景音乐。免费不用登录。",
        h1="抖音去水印，<br>图集与实况一键拿走。",
        lead="打开抖音，点分享 → 复制链接，把整段文字贴进来。视频无水印，图集是无水印原图，实况图可以直接打包成 iPhone 实况。",
        keywords="抖音去水印,抖音视频下载,抖音图集下载,抖音实况图保存,抖音背景音乐提取,抖音无水印解析",
        placeholder="粘贴抖音分享链接，如 https://v.douyin.com/xxxx/",
        nav_label="抖音去水印",
        faq=[
            (
                "抖音实况图能保存吗？",
                '能。图集里带实况的图片会标出来，点"iPhone 实况"打包成配对好的 JPG + MOV，点"安卓动态照片"得到内嵌视频的 JPG，多张实况一次打包。',
            ),
            (
                "为什么有的抖音视频只有 720p？",
                '抖音网页端只对部分视频提供 1080p。有更高清晰度或 H.265 版本时，"其他清晰度"菜单里会列出来。',
            ),
        ],
        body=[
            (
                "抖音链接能拿到什么",
                "视频帖子：无水印 MP4（H.264，浏览器可直接播放），有更高档位时列出 H.265 版本和文件大小，另有背景音乐 MP3。图集帖子：每张图的无水印原始尺寸 JPEG，不是 App 里带用户名水印的那份；带实况的图片连同 2–3 秒的短视频一起，可打包成 iPhone 实况照片或安卓动态照片。",
            ),
            (
                "三步操作",
                "在抖音 App 里点分享 → 复制链接；把整段文字贴进上面的输入框（网址会自动识别）；点解析，选择要保存的内容。整个过程不需要登录抖音，也不需要安装任何软件。",
            ),
            (
                "哪些链接不行",
                '私密作品、仅好友可见的作品，平台不会返回数据，会提示"已删除或设为私密"。个人主页链接不支持，只解析单个作品。直播不提供下载，正在直播的直播间可以<a href="/douyin-live-stream">解析出各清晰度的直播流地址</a>。',
            ),
        ],
        common=["watermark", "iphone", "free"],
        guides=["douyin-no-watermark", "douyin-image-post-original", "douyin-live-photo", "douyin-long-video-h265"],
        updated="2026-11-11",
    ),
    Page(
        slug="douyin-live-stream",
        sources=("douyin",),
        title="抖音直播流地址解析_直播源 FLV / M3U8 在线提取 - 求原图",
        description="粘贴抖音直播间链接，在线取出各清晰度的直播流地址（FLV / M3U8）和原始推流，复制到 VLC、PotPlayer 或 OBS 里观看、录制。免费不用登录。",
        h1="抖音直播流地址，<br>复制就能播。",
        lead="打开正在直播的房间，复制直播间链接或搜索结果中已打开房间的地址。解析后可把各档 FLV 和 HLS 地址复制到 VLC、PotPlayer、IINA 或 OBS。",
        keywords="抖音直播源,抖音直播流地址,抖音直播间地址解析,抖音直播 m3u8,抖音直播 flv,抖音直播源提取",
        placeholder="粘贴抖音直播间链接，如 https://live.douyin.com/xxxx",
        nav_label="抖音直播流地址",
        faq=[
            (
                "这里能下载或录制直播吗？",
                "不能。这里只给出直播流地址，不代为下载，也不录制。想留存的话，把地址贴进 OBS、VLC 或 ffmpeg，由你自己的设备来录。",
            ),
            (
                "FLV 和 HLS 选哪个？",
                "FLV 延迟低，VLC、PotPlayer 和 OBS 都能直接打开，电脑上优先用它。HLS（m3u8）兼容面更广，苹果设备自带的播放器也认，延迟会多几秒。",
            ),
            (
                "原始推流是什么？",
                "主播端上传、平台没有再转码的那一路，码率通常最高，多为 H.265。播放器打不开时换用蓝光或超清；不是每个直播间都能拿到。",
            ),
            (
                "直播流地址能用多久？",
                "只在这场直播期间有效。主播下播或重新开播后地址会变，回来重新解析一次即可。",
            ),
        ],
        body=[
            (
                "直播间链接能拿到什么",
                "正在直播的直播间：平台提供的各档清晰度（常见蓝光、超清、高清、标清），每档给出 FLV 和 HLS（m3u8）两个地址，并标出分辨率、编码、码率和帧率；另有仅音频的一路，部分直播间还能拿到主播端的原始推流。流里只有直播画面和声音，弹幕和礼物特效是 App 另外叠加的，不在流里。",
            ),
            (
                "怎么用",
                "电脑浏览器打开直播间，复制地址栏里 live.douyin.com 开头的链接；或者在抖音 App 的直播间点分享 → 复制链接。贴进上面的输入框点解析，再点对应清晰度的「复制 FLV」或「复制 HLS」。VLC 里选「媒体 → 打开网络串流」，OBS 里添加「媒体源」并取消「本地文件」，把地址贴进去。",
            ),
            (
                "哪些情况拿不到",
                "没开播的直播间没有流，会提示现在没有在直播，等开播后再解析。付费直播、仅限 App 观看的直播间，平台不向访客提供画面。直播回放不在范围内。live.douyin.com 首页这类频道页不是直播间，进入具体直播间后再复制链接。",
            ),
        ],
        common=["ratelimit", "free"],
        guides=["douyin-no-watermark"],
        updated="2026-12-19",
    ),
    Page(
        slug="xiaohongshu",
        sources=("redbook",),
        title="小红书图片原图下载_视频去水印_实况图保存到相册 - 求原图",
        description="粘贴小红书分享链接，取出笔记原图（原始分辨率）、无水印视频和实况图。实况图可打包成 iPhone 实况照片或安卓动态照片。免费不用登录。",
        h1="小红书原图、视频与实况，<br>整篇取出来。",
        lead="小红书 App 里点分享 → 复制链接，贴进来就行。图片是原始分辨率，视频无水印，实况图直接打包。",
        keywords="小红书图片下载,小红书原图,小红书视频去水印,小红书实况图保存,小红书合集解析,小红书笔记图片提取,xhslink 解析",
        placeholder="粘贴小红书分享链接，如 http://xhslink.com/xxxx",
        nav_label="小红书图片下载",
        faq=[
            (
                "小红书链接提示已过期？",
                "小红书分享链接里带一个有时效的 token，过期后平台会拒绝访问。回到 App 重新复制一次链接即可。",
            ),
            (
                "小红书合集怎么解析？",
                "粘贴合集分享链接，选择网页公开列出的笔记逐篇解析。单篇笔记若需要分享凭证，请在小红书 App 里复制该篇的分享链接。",
            ),
            (
                "小红书原图是什么格式？",
                "小红书存的原始文件是 HEIC，浏览器打不开，所以这里给的是原始分辨率的 JPEG（质量 90），比 App 里长按保存的更清晰。",
            ),
        ],
        body=[
            (
                "小红书笔记能拿到什么",
                "图文笔记：每张图按原始分辨率取（常见 1920×2560），比 App 长按保存的 1080 宽版本更清晰；带实况的图片会标出来，可以整篇打包成 iPhone 实况或安卓动态照片。视频笔记：无水印 MP4，多档清晰度时选最高的。",
            ),
            (
                "链接必须是新鲜的",
                "小红书的分享链接带一个 xsec_token，缺了或者过期就打不开。几天内复制的链接实测多半还能用，失败了就回 App 重新复制一次，整段文字贴进来。xhslink.com 短链和网页版分享出来的长链接都可以。",
            ),
            (
                "和 App 内保存的区别",
                "App 内长按保存的是压缩后的 1080 宽图片，实况图只剩静态一帧。通过链接解析拿到的是平台存储的原始尺寸，实况图连视频一起。",
            ),
        ],
        common=["watermark", "iphone", "links"],
        guides=["xiaohongshu-live-photo-iphone", "xiaohongshu-link-expired", "video-to-live-photo"],
        updated="2026-11-29",
    ),
    Page(
        slug="kuaishou",
        sources=("kuaishou",),
        title="快手视频去水印下载_图集原图提取_转 GIF 和实况 - 求原图",
        description="粘贴快手分享链接，在线下载无水印视频和图集原图，可截一段转 GIF 或实况照片。免费不用登录。",
        h1="快手去水印，<br>视频图集直接存。",
        lead="快手 App 里点分享 → 复制链接，把整段文字贴进来。",
        keywords="快手去水印,快手视频下载,快手图集下载,快手无水印解析",
        placeholder="粘贴快手分享链接，如 https://v.kuaishou.com/xxxx",
        nav_label="快手去水印",
        faq=[
            (
                "快手长视频能解析吗？",
                "能。快手的短视频、长视频和图集用的是同一套分享链接，贴进来都能认，不用区分类型。",
            ),
            (
                "为什么有的快手作品打不开？",
                "私密作品、已删除的作品和直播回放拿不到数据。另外快手的分享链接有时效，隔太久再用可能已经失效，回 App 重新复制一次就好。",
            ),
        ],
        body=[
            (
                "快手链接能拿到什么",
                "视频作品：无水印 MP4，不带右下角的用户号水印。图集作品：每张图按原始尺寸列出来，可以逐张保存。解析完还能直接截一段做 GIF 或实况照片。",
            ),
            (
                "怎么复制链接",
                "在快手 App 里点右侧的分享按钮 → 复制链接，会得到 v.kuaishou.com 开头的短链，整段文字贴进输入框即可，不用手动摘出网址。网页版 kuaishou.com 的长链接同样支持。",
            ),
            (
                "和 App 内保存的区别",
                "快手 App 里保存的视频右下角带用户号水印，图集只能一张张长按。通过链接解析拿到的是无水印的原始文件，图集一次列全，逐张保存。",
            ),
        ],
        common=["watermark", "links", "free"],
        guides=["kuaishou-download", "video-to-gif", "video-to-live-photo"],
    ),
    Page(
        slug="youtube",
        domains=("youtube.com", "youtu.be"),
        title="YouTube 视频下载_1080p 4K_仅音频 - 求原图",
        description="粘贴 YouTube 链接，在线下载 1080p、1440p、4K 视频或仅音频 m4a，还能截一段做 GIF 或实况照片。免费不用登录。",
        h1="<em>YouTube</em> 下载，<br>1080p 到 4K 都能选。",
        lead="把 YouTube 视频链接贴进来，清晰度列表里选一个，服务器合并音视频后给你一个完整的 MP4。",
        keywords="YouTube视频下载,油管下载,YouTube转MP4,YouTube转MP3,YouTube 1080p下载",
        placeholder="粘贴 YouTube 链接，如 https://youtu.be/xxxx",
        nav_label="YouTube 下载",
        faq=[
            (
                "YouTube 高清下载为什么要等一会儿？",
                "1080p 以上 YouTube 把画面和声音分开存，服务器要分别下载再合并，视频越长等得越久。360p / 720p 的合一版本可以直接播放和保存。",
            ),
        ],
        body=[
            (
                "YouTube 链接能拿到什么",
                "360p 的合一版本可以直接播放和保存；720p、1080p、1440p、4K 由服务器下载并合并音视频后提供完整 MP4；「仅音频」给原始 m4a 音轨。清晰度菜单里会显示每档的预估大小。",
            ),
            (
                "等待时间",
                "高清档位需要服务器先下载再合并，10 分钟的 1080p 视频通常在一分钟内完成，4K 长视频可能要几分钟。页面上有进度条，完成后点保存即可。",
            ),
        ],
        common=["free", "ratelimit", "gifsize"],
        guides=["youtube-1080p-download", "video-to-gif"],
    ),
    Page(
        slug="x",
        sources=("twitter",),
        title="X (Twitter) 视频下载_推文图片原图 - 求原图",
        description="粘贴 X / Twitter 推文链接，在线下载推文里的视频（最高码率）和图片原图，可转 GIF 或实况照片。免费不用登录。",
        h1="<em>X</em> 推文里的视频与图片，<br>直接保存。",
        lead="复制推文链接（x.com 或 twitter.com 都行）贴进来。视频取最高码率的 MP4，图片是原图。",
        keywords="推特视频下载,Twitter视频下载,X视频下载,推特图片原图,twitter gif 下载",
        placeholder="粘贴推文链接，如 https://x.com/user/status/xxxx",
        nav_label="X 视频下载",
        faq=[
            (
                "推文里的 GIF 下载下来为什么是 MP4？",
                'X 在上传时就把 GIF 转成了循环播放的 MP4，平台本身不再保存 GIF 原文件，所以这里拿到的也是 MP4。确实需要 GIF 的话，解析后点"转 GIF"再转一次即可。',
            ),
            (
                "需要登录才能看的推文能解析吗？",
                "有些推文在浏览器里提示登录，但仍有公开预览，可以尝试解析。仅关注者可见、账号停用或已经删除的内容可能无法读取。",
            ),
        ],
        body=[
            (
                "推文能拿到什么",
                "视频：从所有码率版本里挑最高的那个 MP4。图片：多图推文把每张都列出来，按原图尺寸保存，不是时间线上压缩过的缩略图。GIF：以 MP4 形式给出，可以再转成真正的 GIF 文件。",
            ),
            (
                "x.com 和 twitter.com 都认",
                "支持 x.com 和 twitter.com 的单条推文链接。网址里只要有 /status/ 和推文编号，即使省略用户名也可以解析。",
            ),
            (
                "常见用法",
                '把推文里的短视频做成表情包：解析后点"转 GIF"，拖出想要的几秒。保存多图推文的全部原图：解析后逐张保存。把一段视频做成 iPhone 实况照片：点"做成实况照片"，自己选段和封面帧。',
            ),
        ],
        common=["watermark", "links", "free"],
        guides=["video-to-gif"],
        updated="2026-12-19",
    ),
    Page(
        slug="bilibili",
        sources=("bilibili",),
        title="B站视频下载_1080p 高清_仅音频提取_b23 短链解析 - 求原图",
        description="粘贴 B站 BV 链接、b23.tv 或 bili2233.cn 短链，按分 P 选择可用清晰度，下载视频或音频，也可以截取片段做 GIF 或实况照片。",
        h1="B站视频下载，<br>1080p 高清直接选。",
        lead="把 B站 链接（bilibili.com、b23.tv 或 bili2233.cn）贴进来，清晰度列表里选一档。",
        keywords="B站视频下载,bilibili下载,哔哩哔哩视频保存,B站1080p下载,B站音频提取",
        placeholder="粘贴 B站 链接，如 https://b23.tv/xxxx",
        nav_label="B站下载",
        faq=[
            (
                "预览和下载的清晰度一样吗？",
                "不一定。预览使用可直接播放的合一版本，「下载视频」选择本次解析到的最高画质档位。若画面与声音分开存储，服务器会先合并，再提供完整 MP4；也可在「其他清晰度」里手动选档。",
            ),
            (
                "多 P 视频会解析哪一集？",
                "b23.tv 和 bili2233.cn 短链会先展开，再按链接里的 p= 参数选择分 P，例如 ?p=3 对应第 3 P；没有参数时默认第 1 P。想下载其他分 P，先在 B站 切到目标分 P，再复制含该参数的完整链接。",
            ),
        ],
        body=[
            (
                "B站链接能拿到什么",
                "预览与下载分开选择：预览优先使用可直接播放的版本，下载优先选择本次可用的最高画质。分离的音视频由服务器合并，也能单独下载原始音轨。支持 BV 号完整链接、b23.tv 和 bili2233.cn 分享短链。",
            ),
            (
                "支持哪些链接",
                "支持 /video/BV… 普通投稿及带 ?p= 的分 P 链接；/opus/ 动态链接可提取图片和实况。番剧、影视、课堂等付费或受限内容不在支持范围内。",
            ),
            (
                "清晰度说明",
                "清晰度以本次解析结果为准，受原投稿和平台访问限制影响。需要登录或大会员权限的档位，只有部署者配置了相应有效凭证才可能提供；仅音频档保留原始音轨。",
            ),
        ],
        common=["free", "ratelimit", "links"],
        updated="2026-12-19",
        guides=["bilibili-video-download", "video-to-gif", "video-to-live-photo"],
    ),
    Page(
        slug="gif",
        title="视频转 GIF 在线工具_抖音小红书链接直接转 - 求原图",
        description="在线把视频转成 GIF：粘贴抖音、小红书、YouTube 链接或上传本地视频，拖缩略图条选段，可调帧率、宽度、速度和抖动。免费不用登录。",
        h1="视频转 <em>GIF</em>，<br>选一段就好。",
        lead="贴一个视频链接，或者上传本地视频。在缩略图条上拖出要的那几秒，帧率、宽度、速度都能调。",
        keywords="视频转GIF,在线GIF制作,抖音视频转GIF,MP4转GIF,GIF压缩,GIF制作工具",
        nav_label="视频转 GIF",
        faq=[
            ("GIF 最长能做多长？", "30 秒。GIF 超过 10 秒体积会很大，一般 3–8 秒最好用。"),
            (
                "怎么让 GIF 更清晰或更小？",
                '清晰：把宽度拉大、抖动选"误差扩散"。小：降帧率到 8–10、宽度 320–360、时长缩短。',
            ),
        ],
        body=[
            (
                "怎么用",
                "贴链接解析后点「转 GIF」，或者点右上角「本地视频」上传手机里的视频。30 秒以内的视频直接按默认参数生成，几秒后就能预览；要剪片段或调帧率、宽度、速度，展开「剪片段、调参数」改完重新生成。手机上长按结果图就能存进相册。",
            ),
            (
                "推荐参数",
                "微信表情包：240–320 px、8–10 fps、2–3 秒，体积 1 MB 以内。群聊里看字幕：360–480 px、12 fps。想保留细节：640 px 以上，但体积会很大。",
            ),
        ],
        common=["gifsize", "ratelimit", "free"],
        guides=["video-to-gif", "wechat-gif-1mb", "douyin-no-watermark"],
    ),
    Page(
        slug="live-photo",
        title="视频转实况照片_Live Photo 动态照片在线制作 - 求原图",
        description="在线把视频片段做成 iPhone 实况照片（配对好的 JPG + MOV）或安卓动态照片（内嵌视频的 JPG），支持抖音、小红书链接和本地视频，可选封面帧。",
        h1="视频做成 <em>Live Photo</em>，<br>iPhone 与安卓都行。",
        lead="贴链接或上传视频，选最多 10 秒，挑一帧做封面。iPhone 得到配对好的 JPG + MOV，安卓得到一张会动的 JPG。",
        keywords="视频转实况照片,视频转Live Photo,实况照片制作,动态照片制作,Motion Photo,小红书实况图,抖音实况图",
        nav_label="视频转实况",
        faq=[
            ("实况照片的封面能自己选吗？", '能。转换面板里拖"封面帧"，或者把预览播到想要的画面点"用当前画面做封面"。'),
            (
                "为什么 iPhone 不能直接保存实况？",
                'iOS 只允许 App 往相册写实况，网页、小程序、分享面板存进去都是一张图加一段视频。iPhone 上把生成的视频存相册后用剪映或视频转实况 App 转；有 Mac 就把 zip 里的 JPG 和 MOV 拖进"照片"App。',
            ),
        ],
        body=[
            (
                "两种输出",
                "iPhone 实况照片：一对 JPG + MOV，写入相同的 Apple 内容标识，打包成 zip；拖进 Mac 的「照片」App 就是实况，同步到 iPhone 后长按会动，可设为锁屏动态壁纸。iPhone 上也可以只存视频，再用剪映或视频转实况 App 转。安卓动态照片：一张内嵌 MP4 的 JPG（MVIMG_ 开头），存到相册即可，Google 相册、三星、小米、OPPO、vivo 都识别。",
            ),
            (
                "从哪里来的视频都行",
                "抖音、小红书、YouTube 等链接解析后点「做成实况照片」；本地视频点右上角上传。小红书和抖音图集里自带的实况图不用裁剪，解析后在「保存实况」里直接存。",
            ),
        ],
        common=["iphone", "android", "free"],
        guides=["video-to-live-photo", "android-motion-photo", "xiaohongshu-live-photo-iphone", "douyin-live-photo"],
    ),
]

PAGE_BY_SLUG = {p.slug: p for p in PAGES}


def absolute(base: str, path: str) -> str:
    return (SITE_URL or base).rstrip("/") + path


def _dump(data) -> str:
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")


def _faq_ld(faq: list[tuple[str, str]]) -> dict:
    return {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in faq
        ],
    }


def _crumbs(base: str, *items: tuple[str, str]) -> dict:
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": i + 1, "name": name, "item": absolute(base, path)}
            for i, (name, path) in enumerate(items)
        ],
    }


def json_ld(page: Page, base: str) -> str:
    url = absolute(base, page.path)
    data = [
        {
            "@context": "https://schema.org",
            "@type": "WebApplication",
            "name": SITE_NAME,
            "url": url,
            "description": page.description,
            "applicationCategory": "MultimediaApplication",
            "operatingSystem": "Any",
            "browserRequirements": "Requires JavaScript",
            "inLanguage": "zh-CN",
            "isAccessibleForFree": True,
            "offers": {"@type": "Offer", "price": "0", "priceCurrency": "CNY"},
            "featureList": [
                "无水印视频提取",
                "原图提取",
                "QQ 音乐与网易云封面提取",
                "Steam 动态素材与 HoYoPlay 壁纸提取",
                "Apple Music 静态与动态封面提取",
                "华为音乐静态与动态封面、WebP 转 MP4",
                "Threads 引用帖、微博与 Instagram 图片视频",
                "公众号文章媒体与闲鱼公开商品图片",
                "动态封面转 GIF 与实况",
                "视频转 GIF",
                "视频转实况照片",
                "动态照片",
            ],
        },
        _faq_ld(page.all_faq),
    ]
    if not page.slug:
        data.append(
            {
                "@context": "https://schema.org",
                "@type": "WebSite",
                "name": SITE_NAME,
                "url": absolute(base, "/"),
                "inLanguage": "zh-CN",
            }
        )
    else:
        data.append(_crumbs(base, (SITE_NAME, "/"), (page.nav_label, page.path)))
    return _dump(data)


def guide_json_ld(guide: Guide, base: str) -> str:
    url = absolute(base, guide.path)
    data = [
        {
            "@context": "https://schema.org",
            "@type": "HowTo",
            "name": guide.h1,
            "description": guide.description,
            "inLanguage": "zh-CN",
            "totalTime": "PT3M",
            "tool": [{"@type": "HowToTool", "name": SITE_NAME}],
            "step": [
                {"@type": "HowToStep", "position": i + 1, "name": name, "text": text, "url": f"{url}#step-{i + 1}"}
                for i, (name, text) in enumerate(guide.steps)
            ],
        },
        {
            "@context": "https://schema.org",
            "@type": "Article",
            "headline": guide.title,
            "description": guide.description,
            "inLanguage": "zh-CN",
            "datePublished": guide.published,
            "dateModified": guide.updated,
            "author": {"@type": "Organization", "name": SITE_NAME, "url": absolute(base, "/")},
            "publisher": {"@type": "Organization", "name": SITE_NAME},
            "mainEntityOfPage": url,
        },
        _faq_ld(guide.faq),
        _crumbs(base, (SITE_NAME, "/"), ("教程", "/guides"), (guide.h1, guide.path)),
    ]
    return _dump(data)


def status_json_ld(base: str, faq: list[tuple[str, str]]) -> str:
    return _dump([_faq_ld(faq), _crumbs(base, (SITE_NAME, "/"), ("解析状态", "/status"))])


def guides_index_json_ld(base: str) -> str:
    return _dump([_crumbs(base, (SITE_NAME, "/"), ("教程", "/guides"))])


def sitemap_xml(base: str) -> str:
    def url(path: str, priority: str, freq: str = "weekly", lastmod: str = UPDATED) -> str:
        return (
            f"<url><loc>{absolute(base, path)}</loc><lastmod>{lastmod}</lastmod>"
            f"<changefreq>{freq}</changefreq><priority>{priority}</priority></url>"
        )

    items = [url(p.path, "1.0" if not p.slug else "0.8", lastmod=p.updated) for p in PAGES]
    items.append(url("/guides", "0.7"))
    items += [url(g.path, "0.7", "monthly", g.updated) for g in GUIDES]
    # 状态页每小时自检一次，lastmod 写今天（北京时间）
    items.append(url("/status", "0.6", "hourly", time.strftime("%Y-%m-%d", time.gmtime(time.time() + 8 * 3600))))
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + "".join(items) + "</urlset>"
    )


def all_paths() -> list[str]:
    """给主动推送脚本用。"""
    return [p.path for p in PAGES] + ["/guides"] + [g.path for g in GUIDES] + ["/status"]
