import asyncio
import contextlib
import functools
import importlib.util
import itertools
import json
import logging
import os
import re
import time
from urllib.parse import parse_qs, urlparse

import httpx

from .. import progress, stages
from ..utils import create_async_client, gather_or_cancel
from . import cooldown, deferred, douyin_live, mp4_probe
from .base import BaseParser, FormatInfo, ImgInfo, VideoAuthor, VideoInfo, _random_ua
from .errors import ParseError, PlatformBlocked, classify, platform_blocked, refuse_blocked
from .quality import number, rank, short_side

log = logging.getLogger("uvicorn.error")

# slidesinfo 的两个入口主机，按优先级排。同一个接口两个域名都挂着，走的是不同的
# CDN 边缘。热连接实测（各 15 次）：www.douyin.com p50 ~200ms / p90 ~220ms，
# www.iesdouyin.com p50 226~266ms / p90 273~349ms——前者不仅快，尾部也稳得多。
# 后者留作退路：某个域名被风控或出口不通时，换一个往往就过了。
_SLIDES_HOSTS = ("www.douyin.com", "www.iesdouyin.com")

# 接口和短链的单次请求上限。正常几百毫秒，中继冷连接 1.3 秒左右，到 8 秒还没回多半是卡死了，换入口更快
_REQUEST_TIMEOUT = 8.0
# 首选入口还有备用入口可换，等得短一些：平时 200 毫秒左右就回，中继冷连接 1.3 秒左右，
# 3 秒没回就去问备用入口，不让用户等满上面的 8 秒。备用入口仍用完整时限
_FIRST_HOST_TIMEOUT = 3.0
# slidesinfo 几次尝试合计的上限：够两个入口各等满一次，再留一点给第二种 query
_SLIDES_BUDGET = 20.0
# 一次抖音解析（短链、接口、浏览器兜底、核对画质）的总时限。要短于网页接口的 90 秒总上限，
# 命令行和账号助手没有那道上限，也靠它收住。浏览器兜底开两次页面最慢要五十多秒，不能再压得太低
_PARSE_BUDGET = 75.0

# 图文兜底浏览器同时开几个页面：几个人同时贴图文时不用排队（每个 3~4 秒）。
# 页面共用一个 context，cookie 和过掉的人机验证都是共享的
_BROWSER_PAGES = max(1, int(os.environ.get("PARSE_VIDEO_DOUYIN_PAGES", "2") or 2))


class _WarmBrowser:
    """进程内常驻的无痕 Chromium。

    抖音对全新浏览器环境会随机弹人机验证，同一 context 过一次后后续加载稳定
    放行（实测连续 4 次加载全过、图集 7 张图一张不少），所以浏览器和 context
    起了就不关。只有图文兜底解析用它。全程无账号。

    页面每次现开、用完就关：停在抖音页面上自动播放的推荐流 / 实况会让渲染进程
    和软件合成的 GPU 进程一直转（实测停首页 83%、实况图文 106% CPU）；切到
    about:blank 虽然不转了，渲染进程攒下的内存却不还（7 次解析后单页 1GB）。
    关掉页面两样都还干净，cookie 在 context 里不受影响，新开页面只多几十毫秒。
    单页出错只关闭该页。不同图文连续读空时，等没有其他页面在用再回收浏览器。
    """

    # 换会话和回收浏览器共用冷却时间，避免平台持续异常时反复冷启动。
    RENEW_COOLDOWN = 600

    def __init__(self, size: int) -> None:
        self._sem = asyncio.Semaphore(size)
        self._lock = asyncio.Lock()
        self._pw = None
        self._browser = None
        self._context = None
        self._renewed_at = float("-inf")
        self._active = 0
        self._empty_note: tuple[str, float] | None = None

    async def _ensure_context(self):
        from playwright.async_api import async_playwright

        async with self._lock:
            if self._browser is not None and self._browser.is_connected():
                return self._context
            await self._close_all()
            self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(
                headless=True,
                chromium_sandbox=False,
                args=["--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
            )
            self._context = await self._new_context()
            return self._context

    async def _new_context(self):
        # UA 在 context 创建时定死：cookie 和 TLS 会话都绑着它，中途换 UA
        # 等于自曝。playwright 的 headless 会被识破，webdriver 标志要藏掉。
        context = await self._browser.new_context(
            locale="zh-CN",
            user_agent=_random_ua("Windows"),
            viewport={"width": 1280, "height": 900},
        )
        await context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
        return context

    async def renew_context(self) -> bool:
        """换一个新会话（新 cookie）并预热。冷却期内不换，返回 False。

        抖音按会话随机分桶：约三分之一的会话图文的图被缩到 1440 宽（模板 aweme-images-v2:1440:...），
        原图 2160 宽。会话常驻，分到缩小版就一直是缩小版，所以发现了就换一个重抽。"""
        async with self._lock:
            if self._browser is None or time.monotonic() - self._renewed_at < self.RENEW_COOLDOWN:
                return False
            self._renewed_at = time.monotonic()
            old, self._context = self._context, await self._new_context()
            self._empty_note = None
        # 旧会话上可能还有别的解析在跑，过一会儿再关
        asyncio.get_running_loop().call_later(60, lambda: asyncio.ensure_future(_close_quietly(old)))
        await warmup_browser()
        return True

    @contextlib.asynccontextmanager
    async def page(self):
        """开一个页面用，同时最多 size 个，用完（不管成败）关掉。"""
        async with self._sem:
            self._active += 1
            try:
                context = await self._ensure_context()
                page = await context.new_page()
                try:
                    yield page
                finally:
                    with contextlib.suppress(Exception):
                        await page.close()
            finally:
                self._active -= 1

    async def observe_note(self, video_id: str, dom: dict) -> None:
        """不同图文接连没有详情、张数和图片时，回收空闲浏览器，下一次正常打开时重建。"""
        if dom.get("detail") is not False or dom.get("total") is not None or _page_images(dom):
            self._empty_note = None
            return
        now = time.monotonic()
        previous = self._empty_note
        if not previous or previous[0] == video_id or now - previous[1] > self.RENEW_COOLDOWN:
            self._empty_note = (video_id, now)
            return
        async with self._lock:
            if self._active or now - self._renewed_at < self.RENEW_COOLDOWN:
                return
            log.warning("抖音不同图文连续读不到详情，回收空闲浏览器")
            self._renewed_at = now
            await self._close_all()

    async def _close_all(self) -> None:
        self._empty_note = None
        for closer in (self._context, self._browser):
            if closer is not None:
                with contextlib.suppress(Exception):
                    await closer.close()
        self._context = self._browser = None
        if self._pw is not None:
            with contextlib.suppress(Exception):
                await self._pw.stop()
            self._pw = None

    async def reset(self) -> None:
        """进程退出时整个收掉。"""
        async with self._lock:
            await self._close_all()


async def _close_quietly(closer) -> None:
    if closer is not None:
        with contextlib.suppress(Exception):
            await closer.close()


_warm_browser = _WarmBrowser(_BROWSER_PAGES)


async def warmup_browser() -> None:
    """启动时后台预热兜底浏览器：起进程 + 首次导航过掉人机验证，别让第一个
    解析图文的用户垫这十几秒。playwright 没装或起不来就静默放弃。"""
    with contextlib.suppress(Exception):
        async with _warm_browser.page() as page:
            await page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(3000)


async def aclose_browser() -> None:
    """进程退出时把常驻浏览器收掉。"""
    await _warm_browser.reset()


# 接口给了图文时，再等页面那边补实况最多这么久（读 HTML 中位 ~1.8 秒，碰上人机验证要 6 秒就不等了）
_LIVE_FILL_WAIT = 3.0


def _dropped_lives(aweme: dict) -> bool:
    """接口丢了实况的图：resolution_log_param 里记着视频尺寸（video_publish_width 之类），
    却没给 video.play_addr。普通图没有 video_ 这些键；接口给全了的实况有 play_addr。"""
    return any(
        "video_" in str(img.get("resolution_log_param") or "") and not (img.get("video") or {}).get("play_addr")
        for img in aweme.get("images") or []
    )


def _image_key(url: str) -> str:
    """图片地址里那段 id（路径最后一段 ~ 或扩展名之前），接口和页面给的同一张图签名、模板不同，id 一样。"""
    return re.split(r"[~.]", urlparse(url).path.rsplit("/", 1)[-1], maxsplit=1)[0]


def _merge_lives(images: list[ImgInfo], page_images: list[ImgInfo]) -> int:
    """接口那份缺的实况从页面那份补上，返回补了几个。"""
    lives = {_image_key(i.url): i.live_photo_url for i in page_images if i.live_photo_url}
    filled = 0
    for img in images:
        if not img.live_photo_url and (live := lives.get(_image_key(img.url))):
            img.live_photo_url = live
            filled += 1
    return filled


# 放到后台跑完的浏览器任务（见 _detach），留个引用免得半路被回收
_background: set[asyncio.Task] = set()


def _detach(task: asyncio.Task) -> None:
    _background.add(task)
    task.add_done_callback(_finish_background)


def _finish_background(task: asyncio.Task) -> None:
    _background.discard(task)
    if not task.cancelled():
        task.exception()  # 取走，免得报「Task exception was never retrieved」


def _discard(task: asyncio.Task | None) -> None:
    """提前开的浏览器任务用不上了：还在跑就取消（页面会被关掉）；已经结束的把异常取走，免得报
    「Task exception was never retrieved」。放到后台跑完的不动。"""
    if task is None or task in _background:
        return
    if not task.done():
        task.cancel()
    elif not task.cancelled():
        task.exception()


def _page_images(dom: dict) -> list[str]:
    """图集的地址列表：awemeInfo 里按顺序凑齐了就用它（早、已是 JPEG），否则用 DOM 里渲染出来的图。"""
    total, ordered = dom.get("total"), dom.get("ordered") or []
    if total and len(ordered) >= total:
        return ordered[:total]
    return dom.get("images") or []


def _downscaled(dom: dict) -> bool:
    """这个会话被分到了缩小版（见 _WarmBrowser.renew_context）。"""
    return any("aweme-images-v2:" in u.split("?")[0] for u in _page_images(dom))


def _note_images(dom: dict) -> list[ImgInfo]:
    """浏览器兜底取到的图换成 JPEG、配上实况。

    图的张数和顺序以 DOM 为准（稳定）；网页显示的是 q75 webp，awemeInfo 里有同一张图
    原尺寸、无水印的 JPEG（2026-10-04 实测同为 2160×2884，webp 229KB / JPEG 564KB），
    按 id 换过去，没有就用 webp。q75 是抖音能给的上限：地址带签名，改质量参数就 403。

    lives 是页面 awemeInfo 里 {图片 uri 末段: 实况地址}，按 id 出现在图片地址里来配；
    awemeInfo 说没有实况就是没有。lives 为 None（没找到 awemeInfo）时退回 DOM：
    只有一张图时播放器里那段视频必定是它的；多张时页面只留前后几页的 <video>，
    硬配会张冠李戴，宁可不给。"""
    lives = dom.get("lives")
    jpegs = dom.get("jpegs") or {}
    images = []
    for u in _page_images(dom):
        path = u.split("?")[0]
        live = next((src for img_id, src in (lives or {}).items() if img_id in path), "")
        jpeg = next((src for img_id, src in jpegs.items() if img_id in path), "")
        images.append(ImgInfo(url=jpeg or u, live_photo_url=live))
    if lives is None and len(images) == 1 and dom.get("live"):
        images[0].live_photo_url = dom["live"]
    return images


def _dom_summary(dom: dict | None) -> str:
    """日志里的一次打开结果。"""
    if dom is None:
        return "浏览器不可用"
    if dom.get("video"):
        return "跳到视频页"
    if dom.get("gone"):
        return "图文不存在"
    if not dom:
        return "页面出错"
    via = "，直接读 HTML" if dom.get("from_html") else ""
    return f"{len(_page_images(dom))}/{dom.get('total') if dom.get('total') is not None else '?'} 张{via}"


# 图文页的 HTML 里就有整条作品的数据（React 的 RSC 载荷，self.__pace_f.push 的一串字符串），
# 和页面渲染后播放器组件里的 awemeInfo 是同一份，签名过的图片 / 实况地址都能直接下载。
# 2026-10-14 实测：HTML 1 秒左右就到了，等页面 JS 把 awemeInfo 渲染出来还要再 2 秒多（美国、杭州
# 都是 ~3.1 秒，慢在页面自己，不在网络）。抖音的人机验证页只有 2KB，验证完页面才刷新成真的，
# 那时接着读刷新后的 HTML（_note_from_documents）；HTML 里没找到数据的情况照旧等渲染（_extract_note_dom）
_PACE_PUSH = re.compile(r'self\.__pace_f\.push\(\[1,\s*("(?:[^"\\]|\\.)*")\]\)')
_MIN_NOTE_HTML = 50_000


def _https(url: str) -> str:
    return "https:" + url if url.startswith("//") else url


def _aweme_in_html(html: str, video_id: str) -> dict | None:
    """RSC 载荷里 awemeId 是这条、带 images 的那个对象。"""
    try:
        text = "".join(json.loads(chunk) for chunk in _PACE_PUSH.findall(html))
    except ValueError:
        return None
    decoder = json.JSONDecoder()
    key = f'"awemeId":"{video_id}"'
    pos = 0
    while (found := text.find(key, pos)) >= 0:
        pos = start = found + 1
        # 键在对象中间：从它前面最近的 { 往回一个个试，直到解析出包住它的那个对象
        for _ in range(400):
            start = text.rfind("{", 0, start)
            if start < 0:
                break
            try:
                obj, _end = decoder.raw_decode(text, start)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("awemeId") == video_id and obj.get("images"):
                return obj
    return None


def _dom_from_aweme(aweme: dict) -> dict:
    """换成和 _NOTE_DOM_EXTRACT 一样的结构，后面的 _note_images / _downscaled 照用。"""
    ordered, lives, jpegs = [], {}, {}
    for img in aweme.get("images") or []:
        img_id = (img.get("uri") or "").split("/")[-1]
        urls = [_https(u) for u in img.get("urlList") or [] if u]
        jpeg = next((u for u in urls if re.search(r"\.jpe?g$", u.split("?")[0])), "")
        live = _https((((img.get("video") or {}).get("playAddr") or [{}])[0] or {}).get("src") or "")
        if img_id and jpeg:
            jpegs[img_id] = jpeg
        if img_id and live:
            lives[img_id] = live
        if first := jpeg or (urls[0] if urls else ""):
            ordered.append(first)
    author = aweme.get("authorInfo") or {}
    return {
        "images": ordered,
        "ordered": ordered,
        "total": len(aweme.get("images") or []),
        "lives": lives,
        "jpegs": jpegs,
        "live": "",
        "music": _first(((aweme.get("music") or {}).get("playUrl") or {}).get("urlList")),
        "detail": True,
        "desc": aweme.get("desc") or "",
        "author": author.get("nickname") or "",
        "uid": author.get("secUid") or "",
        "from_html": True,
    }


def note_from_html(html: str, video_id: str) -> dict | None:
    if len(html) < _MIN_NOTE_HTML:
        return None
    aweme = _aweme_in_html(html, video_id)
    return _dom_from_aweme(aweme) if aweme else None


async def _response_html(resp) -> str:
    """导航响应的 HTML；页面已经跳走、响应体拿不到、超时都返回空串。"""
    if resp is None:
        return ""
    try:
        # 跨境下载偶尔卡住：卡太久就当没读到，交给等页面那条路
        return await asyncio.wait_for(resp.text(), 10)
    except Exception:  # noqa: BLE001 - 页面已经跳走 / 响应体拿不到 / 超时
        return ""


# 验证页自己验证完、重载出真页面的响应头，实测在它之后 0.5~0.7 秒到；等不到就照旧等页面渲染。
_CHALLENGE_RELOAD_WAIT = 3.0


def _watch_documents(page) -> asyncio.Queue:
    """主框架每次导航拿到的文档响应（不含跳转的中间几跳），按到达顺序排队。"""
    documents: asyncio.Queue = asyncio.Queue()

    def on_response(response) -> None:
        with contextlib.suppress(Exception):  # Service Worker 发出的响应没有所属框架
            navigated = response.request.is_navigation_request() and response.frame == page.main_frame
            if navigated and not 300 <= response.status < 400:
                documents.put_nowait(response)

    page.on("response", on_response)
    return documents


async def _note_from_documents(first, later: asyncio.Queue, video_id: str) -> dict | None:
    """从导航响应的 HTML 里直接读；读不到、解析不出返回 None。1MB 的 HTML 解析要 ~60ms，放线程里。

    验证通过的标记只管几分钟，过期后先到的是 2KB 的验证页，它验证完会自己重载。重载回来的那份
    HTML 同样带整条数据，接着读它，不必等页面渲染完再去 DOM 里轮询（2026-11 实测 3.3 秒降到 2 秒左右）。
    """
    html = await _response_html(first)
    if dom := await asyncio.to_thread(note_from_html, html, video_id):
        return dom
    if not 0 < len(html) < _MIN_NOTE_HTML:
        return None  # 完整页面里没有数据（图文不存在、其实是视频）：等重载也不会有
    try:
        reloaded = await asyncio.wait_for(later.get(), _CHALLENGE_RELOAD_WAIT)
    except asyncio.TimeoutError:
        return None
    return await asyncio.to_thread(note_from_html, await _response_html(reloaded), video_id)


# 浏览器兜底给出定论后的提示：说清楚内容没有公开，不再暗示站长配置登录信息能解决。
_LOGIN_ONLY_VIDEO = "这条抖音只给登录用户看，服务器拿不到，重试也一样"
_NOTE_NOT_PUBLIC = "这条抖音没有公开给未登录用户，可能是私密、仅好友可见或审核中，服务器拿不到，重试也一样"


def _browser_available() -> bool:
    return importlib.util.find_spec("playwright") is not None


def _looks_like_note(url: str) -> bool:
    """地址是不是图文作品。

    /note/{id}、/share/note/{id}/、/share/slides/{id}/ 能从路径看出来；但图集的
    短链常被 302 成 /share/video/{id}（路径完全一样），只能靠跳转参数：
    is_slides=1 或 schema_type=37（两条已知图集分享都是 37）。
    """
    try:
        parsed = urlparse(url)
        parts = parsed.path.split("/")
        query = parse_qs(parsed.query)
    except Exception:  # noqa: BLE001
        return False
    if "note" in parts or "slides" in parts:
        return True
    if query.get("is_slides", [""])[0] == "1":
        return True
    return query.get("schema_type", [""])[0] == "37"


def _configured_cookie() -> str:
    """站长配的登录 cookie（PARSE_VIDEO_DOUYIN_COOKIE），没配返回空串。"""
    return os.getenv("PARSE_VIDEO_DOUYIN_COOKIE", "")


# 图文兜底：从渲染好的 PC 版页面 DOM 里取图集数据。图集图是 /tos-cn-i- 开头的
# 大图（naturalWidth >= 300），推荐流缩略图和头像都被这条滤掉；同一张图会在
# 主图 + 封面 + 缩略条出现多次，去掉 ~tplv-... 模板后按路径查重。
_NOTE_DOM_EXTRACT = """
() => {
  // 只在播放器里找：右侧相关推荐的缩略图原图也有 330~1440 宽，混进来会在图集末尾
  // 多出一张（第一项就是本条「播放中」，表现为重复图）。推荐列表有时也挂在
  // note-detail 底下，所以要收窄到 player-container，轮播的每一页都在它里面
  const detail = document.querySelector('[data-e2e="note-detail"]');
  const root = (detail || document).querySelector('[data-e2e="player-container"]') || detail || document;
  const seen = {};
  for (const img of root.querySelectorAll('img')) {
    const src = img.currentSrc || img.src || '';
    try {
      const u = new URL(src);
      if (!/(^|\\.)douyinpic\\.com$/.test(u.hostname)) continue;
      if (!u.pathname.startsWith('/tos-cn-i-')) continue;
      if (img.naturalWidth > 0 && img.naturalWidth < 300) continue;
      const key = u.pathname.replace(/~[^/]*$/, '');
      if (!seen[key]) seen[key] = src;   // 浏览器实际用过的地址才有效
    } catch {}
  }
  const music = [...document.querySelectorAll('video')]
    .map(v => v.currentSrc || v.src || '')
    .find(s => s.includes('ies-music/') || s.endsWith('.mp3')) || '';
  // 实况：播放器的 React 组件 props 里有整条作品的数据（往上第 4 层左右的 awemeInfo），
  // images[i].video.playAddr 就是每张图的实况，按图片 uri 末段和 DOM 里的图对上。
  // 多张实况的轮播 DOM 只留前后三页的 <video>，靠 DOM 配不全，只能走这里
  // total 是 awemeInfo 里的总张数，轮询时据此判断图齐了没有（见 _extract_note_dom）
  // jpegs：{图片 uri 末段: 同尺寸的 JPEG}。网页 <img> 显示的是 q75 的 webp，awemeInfo 的 urlList
  // 里同一张图还有 JPEG（同样原尺寸、无水印），给用户这个（见 _note_images）
  // ordered：awemeInfo 里按顺序每张图的地址（JPEG 优先）。它比 DOM 里的图早 0.5~0.8 秒齐（实测打开后
  // ~2.6 秒 vs ~3.2 秒），而且地址已经能下载，凑齐了就不必再等 DOM（见 _extract_note_dom）
  let lives = null, total = null, jpegs = {}, ordered = [];   // lives：null = 没找到 awemeInfo；{} = 找到了但没有实况
  try {
    const fk = Object.keys(root).find(k => k.startsWith('__reactFiber$'));
    for (let f = fk && root[fk], up = 0; f && up < 30; f = f.return, up++) {
      const imgs = f.memoizedProps && f.memoizedProps.awemeInfo && f.memoizedProps.awemeInfo.images;
      if (!Array.isArray(imgs)) continue;
      lives = {};
      total = imgs.length;
      for (const im of imgs) {
        let src = (((im && im.video && im.video.playAddr) || [])[0] || {}).src || '';
        if (src.startsWith('//')) src = 'https:' + src;
        const id = ((im && im.uri) || '').split('/').pop();
        if (src && id) lives[id] = src;
        let jpeg = ((im && im.urlList) || []).find(u => /\\.jpe?g$/.test((u || '').split('?')[0])) || '';
        if (jpeg.startsWith('//')) jpeg = 'https:' + jpeg;
        if (jpeg && id) jpegs[id] = jpeg;
        let any = jpeg || ((im && im.urlList) || []).find(Boolean) || '';
        if (any.startsWith('//')) any = 'https:' + any;
        if (any) ordered.push(any);
      }
      break;
    }
  } catch {}
  // 拿不到 awemeInfo（页面改版）时的退路：单张实况的页面直接用播放器放那段 2~5 秒的
  // 视频，地址是 .../video/tos/... 或 /aweme/v1/play/?file_id=（备用 <source>）。
  // 背景音乐（ies-music、/obj/tos-cn-ve-）和 H.265 探测片 uuu_265.mp4 不是这个路径
  const players = [...root.querySelectorAll('video')].map(v => {
    const src = [v.currentSrc || v.src, ...[...v.querySelectorAll('source')].map(s => s.src)]
      .find(s => /\\/video\\/tos\\/|\\/aweme\\/v1\\/play\\//.test(s || ''));
    return src ? { src, playing: !v.paused } : null;
  }).filter(Boolean);
  const live = ((players.find(l => l.playing) || players[0]) || {}).src || '';
  const metadesc = document.querySelector('meta[name="description"]')?.content || '';
  const desc = (document.querySelector('[data-e2e="note-desc"]')?.innerText
      || metadesc || document.title).trim().replace(/\\s*-\\s*抖音\\s*$/, '');
  // 作者：从头像图往上找最近的用户链接（querySelector 不含自身，链接本身是
  // 上一层的 A 也要认）。昵称经常是空文本，再从 meta 的「XX于YYYYMMDD发布在抖音」里兜底
  let author = '', uid = '';
  const avatar = document.querySelector('img[src*="aweme-avatar"]');
  if (avatar) {
    let node = avatar.parentElement;
    for (let i = 0; i < 5 && node && !uid; i++, node = node.parentElement) {
      const a = (node.matches && node.matches('a[href*="/user/"]')) ? node
          : (node.querySelector && node.querySelector('a[href*="/user/"]'));
      if (a) uid = (a.getAttribute('href') || '').split('/').pop().split('?')[0];
      const text = a && a.innerText && a.innerText.trim();
      if (text && text.length <= 30) author = text;
    }
  }
  if (!author) {
    const m = metadesc.match(/([^\\s，。]{1,30})于\\d{8}发布在抖音/);
    if (m) author = m[1];
  }
  // 视频走 /note/ 地址、匿名又被要求登录时不会跳 /video/，页面只写「你要观看的图文不存在」
  const gone = !detail && (document.body && document.body.innerText || '').includes('图文不存在');
  return {
    images: Object.values(seen), ordered, music, lives, jpegs, live, total,
    detail: !!detail, desc, author, uid, gone,
  };
}
"""


_PC_HOSTS = ("www.iesdouyin.com", "www.douyin.com", "douyin.com", "m.douyin.com", "so.douyin.com")
# 同属 douyin.com、但不是作品的子域名：直接说清楚，免得用户以为作品被删了
_OTHER_HOSTS = {
    "live.douyin.com": "这是直播频道页，不是某个直播间；进入直播间后再复制链接",
    "qishui.douyin.com": "汽水音乐的链接还不支持",
}
# 页面上取不到正文时用的是 <meta name="description">，抖音在后面拼了一段 SEO 文字：
# 「不好 是台风 - 今日有雪223于20260711发布在抖音，已经收获了2281.9万个喜欢，来抖音，记录美好生活！」
_META_DESC_TAIL = re.compile(r"\s+-\s+[^\n]*?于\d{8}发布在抖音[\s\S]*$")


def _note_title(desc: str) -> str:
    return _META_DESC_TAIL.sub("", desc).strip()


def _first(urls: list | None) -> str:
    return (urls or [""])[0] or ""


def _prefer_non_webp(urls: list | None) -> str:
    """优先非 .webp 的地址（地址带签名参数，要看 ? 前面的路径）；都是 webp 就用第一个。"""
    urls = urls or []
    return next((u for u in urls if u and not u.split("?", 1)[0].endswith(".webp")), _first(urls))


def _video_cover(video: dict) -> str:
    """作者选的封面：cover 是 300×400 的居中裁切小图，cover_original_scale 是同一张图按原比例缩放、不裁切，优先用它。
    origin_cover 多是视频首帧而不是作者选的封面，不用。地址都带签名，不能改尺寸参数换大图。"""
    for key in ("cover_original_scale", "cover"):
        if url := _prefer_non_webp((video.get(key) or {}).get("url_list")):
            return url
    return ""


def _aweme_images(aweme: dict) -> list[ImgInfo]:
    """图集的每张图（不要 webp），实况图带上那段短视频。
    注意 download_url_list 是带用户名水印的（tplv-dy-water-v2），不能用。"""
    images = []
    for img in aweme.get("images") or []:
        if url := _prefer_non_webp(img.get("url_list")):
            live = _first(((img.get("video") or {}).get("play_addr") or {}).get("url_list"))
            images.append(ImgInfo(url=url, live_photo_url=live))
    return images


def _aweme_author(aweme: dict) -> VideoAuthor:
    author = aweme.get("author") or {}
    return VideoAuthor(
        uid=author.get("sec_uid", ""),
        name=author.get("nickname", ""),
        avatar=_first((author.get("avatar_thumb") or {}).get("url_list")),
    )


def _video_music(aweme: dict) -> str:
    """视频的背景音乐在 music.play_url 里（图集不一样，见 _build）。"""
    music = (aweme.get("music") or {}).get("play_url") or {}
    return _first(music.get("url_list")) or music.get("uri", "")


def _primary_variant(video: dict, primary: dict) -> dict:
    key = primary.get("url_key")
    return next(
        (br for br in video.get("bit_rate") or [] if key and (br.get("play_addr") or {}).get("url_key") == key),
        {},
    )


def _collect_formats(video_data: dict, primary: dict) -> list[FormatInfo]:
    """从 bit_rate 档位里挑出和默认直链不同的清晰度 / 编码，每个 (高度, 编码) 只留码率最高的一档"""
    best: dict = {}
    for br in video_data.get("bit_rate") or []:
        pa = br.get("play_addr") or {}
        urls = pa.get("url_list") or []
        if not urls or (pa.get("url_key") and pa.get("url_key") == primary.get("url_key")):
            continue
        h = pa.get("height") or 0
        w = pa.get("width") or 0
        # 竖屏视频 height 才是长边，统一用短边当「清晰度」
        short = min(w, h) if w and h else h
        codec = "H.265" if br.get("is_h265") else ""
        fps = number(br.get("FPS") or br.get("fps"))
        bitrate = int(number(br.get("bit_rate")))
        key = (short, codec, fps)
        if key in best and (best[key].bitrate, best[key].filesize) >= (bitrate, pa.get("data_size") or 0):
            continue
        best[key] = FormatInfo(
            label=f"{short}p" + (str(round(fps)) if fps > 45 else "") + (f" {codec}" if codec else ""),
            url=urls[0].replace("playwm", "play"),
            ext="mp4",
            height=short,
            filesize=int(pa.get("data_size") or 0),
            codec=codec,
            width=w,
            fps=fps,
            bitrate=bitrate,
        )
    primary_short = min(primary.get("width") or 0, primary.get("height") or 0)
    # 同分辨率也可能有更高帧率或码率，不能只保留更大的分辨率。
    keep = [f for f in best.values() if f.height >= primary_short]
    return sorted(keep, key=lambda f: (-f.height, -f.fps, f.codec, -f.bitrate))


def _ranked_formats(formats: list[FormatInfo], video_url: str) -> list[FormatInfo]:
    return sorted({f.url: f for f in formats if f.url != video_url}.values(), key=rank, reverse=True)


def _add_formats(info: VideoInfo, extra: list[FormatInfo]) -> None:
    info.formats = _ranked_formats([*info.formats, *extra], info.video_url)


def _is_timeout(err: Exception | None) -> bool:
    return isinstance(err, (httpx.TimeoutException, asyncio.TimeoutError))


async def _slides_json(client: httpx.AsyncClient, url: str, headers: dict[str, str]) -> dict:
    response = await client.get(url, headers=headers)
    response.raise_for_status()
    try:
        return response.json() or {}
    except ValueError as err:
        if response.content.strip():
            raise
        raise PlatformBlocked("抖音返回了空正文") from err


def _slides_failure(errors: list[Exception], refused: list[bool]) -> ParseError:
    """两个入口都没给数据时报什么：有明确的拒绝 / 连接错误就报它，否则是超时，都不是才算结构变了。"""
    if refused and all(refused):
        return PlatformBlocked("抖音拒绝了服务器的访问")
    if err := next((e for e in errors if not _is_timeout(e)), None):
        if isinstance(err, httpx.HTTPStatusError):
            # 不交给 classify：它按文字匹配，报错里带着作品 ID，碰巧含 404 就会说成「已删除」
            status = err.response.status_code
            return ParseError("blocked" if status in (403, 412, 429) else "network", f"HTTP {status}")
        if isinstance(err, PlatformBlocked):
            return ParseError("blocked")
        return classify(err)
    return ParseError("timeout") if errors else ParseError("parse", "slidesinfo 无数据")


class DouYin(BaseParser):
    """
    抖音 / 抖音火山版
    """

    _note = False  # 地址上看出来是图文（/note/、/slides/）
    _live: douyin_live.LiveRef | None = None  # 分享短链跳到的是直播间

    async def parse_share_url(self, share_url: str) -> VideoInfo:
        try:
            return await asyncio.wait_for(self._parse_share_url(share_url), _PARSE_BUDGET)
        except asyncio.TimeoutError as err:
            raise ParseError("timeout") from err

    async def _parse_share_url(self, share_url: str) -> VideoInfo:
        # 直播间先认：网页地址里的房间号也是一串数字，落到下面会被当成作品 ID 去查
        self._live = douyin_live.live_ref(share_url)
        video_id = "" if self._live else await self._resolve_video_id(share_url)
        if self._live:
            return await douyin_live.parse(self, self._live)
        cooldown.identify(video_id)
        # 2026-09 起匿名请求 slidesinfo 拿不到图文（一律 filter），白等它两个 query 要 ~0.8 秒。
        # 跳转地址认得出是图文、又没配登录 cookie，就让浏览器同时开始；接口万一给了数据照样用接口的
        early = None
        if self._note and not _configured_cookie():
            early = asyncio.create_task(self._note_via_browser(video_id))
        try:
            return await self._parse_aweme_or_note(video_id, early)
        finally:
            _discard(early)

    async def _parse_aweme_or_note(self, video_id: str, early: asyncio.Task | None) -> VideoInfo:
        try:
            # 分享页（SSR）2026-09 起只剩骨架，对所有作品都拿不到数据，接口失败后不再去请求它
            aweme = (await self._get_slides_info(video_id))["aweme_details"][0]
        except ParseError as err:
            # 接口超时、而浏览器已经同时开跑：它多半早有结果了，别跟着接口一起丢掉
            if err.reason not in ("restricted", "login") and not (err.reason == "timeout" and early):
                raise
            # 图文被平台 filter：API 的匿名通路已经全被堵死（slidesinfo 服务端
            # filter、feed 接口拿推荐流凑数、detail 接口要 a_bogus+UIFID 签名），
            # 用常驻无痕浏览器渲染 PC 版页面兜底，纯匿名、不碰任何登录态。
            # 不看 _note 就直接试：图集短链会被 302 成 /share/video/{id}，路径
            # 判定不可靠；真视频进来也会被浏览器里 /note/{id}→/video/{id} 的
            # 归一跳转识别出来交回原错。浏览器这条路也没有（没装 playwright /
            # 页面拿不到数据）才把 slidesinfo 的错误抛出去。
            from ..progress import emit

            emit("fallback", fallback=True)
            if _browser_available():
                stages.note_browser()
            info = await (early or self._note_via_browser(video_id))
            if info is None:
                if not _browser_available():
                    raise
                if err.reason == "login":
                    # 浏览器这次没得出定论（打不开 / 等不到图），多半是一时的，提示稍后再试
                    raise stages.mark(ParseError("blocked"), stages.BROWSER) from err
                stages.mark(err, stages.BROWSER)
                raise
            return info
        info = await self._build(aweme)
        # 接口丢实况有两种：记录里有视频尺寸却没给地址（_dropped_lives 认得出），和一点线索都不留的
        # （2026-10-16 一条单张实况的图文，重启后浏览器还冷着，接口那次给了数据、实况没了）。后一种认不出来，
        # 就在「链接本身是图文、浏览器已经同时开跑了、接口一个实况都没给」时等页面核对：浏览器有先发优势，
        # 多等 ~1 秒；接口直接给图文的只占 ~6%（最近 3 天 169 次里 10 次），给了实况的照旧直接返回
        if not aweme.get("images") or _configured_cookie():
            return info
        no_lives = early is not None and not any(img.live_photo_url for img in info.images)
        if _dropped_lives(aweme) or no_lives:
            await self._fill_missing_lives(info, video_id, early)
        return info

    async def _fill_missing_lives(self, info: VideoInfo, video_id: str, early: asyncio.Task | None) -> None:
        """匿名接口偶尔肯给图文，但会丢掉一种实况（页面上是 livePhotoType 2 / clipType 5，像安卓拍的
        动态照片）：2026-10-14 一条 11 张图的图文，页面上 1 张实况，接口给的 0 张；另一条 4 张实况的
        接口倒是给全了。图文页 HTML 里是全的（见 note_from_html），等页面那边最多几秒，按图片 id 补上。
        只有 _dropped_lives 认出确实丢了才等，其它图文不多花时间。等不到 / 页面失败就用接口给的。"""
        task = early or asyncio.create_task(self._note_via_browser(video_id))
        if _browser_available():
            stages.note_browser()
        try:
            page = await asyncio.wait_for(asyncio.shield(task), _LIVE_FILL_WAIT)
        except TimeoutError:
            # 不取消：冷浏览器多半正卡在人机验证上（部署后头几次要十几秒），取消了下次还得从头过；
            # 让它在后台跑完把会话热起来，这次就用接口给的
            _detach(task)
            page = None
        except Exception:  # noqa: BLE001 - 页面那边失败了照旧用接口的
            page = None
        if page and (filled := _merge_lives(info.images, page.images)):
            log.info("抖音图文接口缺了 %d 个实况，从页面补上 id=%s", filled, video_id)

    async def parse_video_id(self, video_id: str) -> VideoInfo:
        return await self.parse_share_url(self._get_request_url_by_video_id(video_id))

    async def _resolve_video_id(self, share_url: str) -> str:
        """电脑网页端链接从路径里取；App 分享短链 https://v.douyin.com/xxxxxx 要跟一次跳转。"""
        host = urlparse(share_url).netloc
        if host in _PC_HOSTS:
            self._note = _looks_like_note(share_url)
            if video_id := self._parse_video_id_from_path(share_url):
                return video_id
            # 主页 / 搜索页 / 推荐页的地址里没有作品 ID，以前被归成「已删除」，用户以为作品没了
            raise ParseError("unsupported", "这不是单条作品的链接（像是主页、搜索页），打开作品后再复制分享链接")
        if host == "v.douyin.com":
            if (video_id := await self._parse_app_share_url(share_url)) or self._live:
                return video_id
            raise ValueError("Failed to parse video ID from app share URL")
        raise ParseError("unsupported", _OTHER_HOSTS.get(host, "这不是抖音作品的链接，打开作品后再复制分享链接"))

    async def _build(self, aweme: dict) -> VideoInfo:
        video = aweme.get("video") or {}
        # H.264 保留为兼容预览，网页档位之外再验证官方播放入口的真实最高文件。
        primary = video.get("play_addr_h264") or video.get("play_addr") or {}
        primary_variant = _primary_variant(video, primary)
        has_primary = bool(primary.get("url_list"))
        images = _aweme_images(aweme)
        if images:
            # 图集：没有视频，video 里的地址打不开；video.play_addr.uri 才是背景音乐
            video_url, formats = "", []
            music_url = primary.get("uri", "") if has_primary else ""
        else:
            video_url = await self._playable_url(_first(primary.get("url_list")).replace("playwm", "play"))
            formats = _ranked_formats(_collect_formats(video, primary), video_url)
            music_url = _video_music(aweme)
        info = VideoInfo(
            video_url=video_url,
            cover_url=_video_cover(video),
            music_url=music_url,
            title=aweme.get("desc", ""),
            images=images,
            duration=float(video.get("duration") or 0) / 1000,
            width=(primary.get("width") or 0) if has_primary else 0,
            height=(primary.get("height") or 0) if has_primary else 0,
            formats=formats,
            video_fps=number(primary_variant.get("FPS") or primary_variant.get("fps")),
            video_bitrate=int(number(primary_variant.get("bit_rate"))),
            video_codec="H.265" if primary_variant.get("is_h265") else "H.264",
            author=_aweme_author(aweme),
        )
        if not images:
            # 官方入口的真实最高档要多两次跨境往返，约占解析时长的三分之二；
            # 网页流式解析先返回接口档位，核对完成后再补充，其余调用方仍当场等待。
            await deferred.later(self._original_formats(video), functools.partial(_add_formats, info))
        return info

    async def _original_formats(self, video: dict) -> list[FormatInfo]:
        uri = (video.get("play_addr") or {}).get("uri") or ""
        if not re.fullmatch(r"v[A-Za-z0-9]{10,127}", uri):
            return []
        progress.emit("checking")
        short = short_side(int(number(video.get("width"))), int(number(video.get("height"))))
        highest = "2160p" if short > 1080 else "1080p"
        candidates = await gather_or_cancel(
            self._original_candidate(uri, highest), self._original_candidate(uri, "origin")
        )
        return [candidate for candidate in candidates if candidate]

    async def _original_candidate(self, uri: str, ratio: str) -> FormatInfo | None:
        headers = {"User-Agent": self.ua("android"), "Referer": "https://www.douyin.com/"}
        try:
            async with (
                create_async_client(follow_redirects=False, timeout=5) as client,
                client.stream(
                    "HEAD",
                    "https://aweme.snssdk.com/aweme/v1/play/",
                    params={"video_id": uri, "ratio": ratio, "line": "0"},
                    headers=headers,
                ) as response,
            ):
                url = response.headers.get("location", "") if response.has_redirect_location else ""
            if not url:
                return None
            # ratio=2160p 实际也可能返回 1080p；不能用请求参数给文件标画质。
            return await mp4_probe.probe(url, headers, via_relay=True)
        except (httpx.HTTPError, asyncio.TimeoutError):
            return None

    async def _playable_url(self, video_url: str) -> str:
        """aweme.snssdk.com/aweme/v1/play/ 这种跳转地址要跟一次 302；
        slidesinfo 接口平时给的已经是 CDN 直链，不必再多发一次请求。"""
        if "/aweme/v1/play" in video_url:
            return await self.get_video_redirect_url(video_url)
        return video_url

    async def get_video_redirect_url(self, video_url: str) -> str:
        async with create_async_client(follow_redirects=False, timeout=_REQUEST_TIMEOUT) as client:
            response = await client.get(video_url, headers=self.get_default_headers())
        # 返回重定向后的地址，如果没有重定向则返回原地址（抖音中的西瓜视频，重定向地址为空）
        return response.headers.get("location") or video_url

    def _get_request_url_by_video_id(self, video_id) -> str:
        return f"https://www.iesdouyin.com/share/video/{video_id}/"

    async def _parse_app_share_url(self, share_url: str) -> str:
        """解析app分享链接 https://v.douyin.com/xxxxxx"""
        async with create_async_client(follow_redirects=False, timeout=_REQUEST_TIMEOUT) as client:
            response = await client.get(share_url, headers=self.get_default_headers())
        refuse_blocked(response, "抖音")

        location = response.headers.get("location")
        if not location:
            return ""

        # 抖音的分享链接有时会跳到西瓜视频。西瓜已并入抖音，作品 ID 就是 aweme_id，
        # 路径里的数字照取、照常走 slidesinfo 即可（见 xigua.py）。取不到数字时
        # 要自己说清楚原因：返回空的话上层统一抛 "Failed to parse video ID"，
        # 会被 classify 的 deleted 规则收走，对用户谎称"内容已被删除"。
        self._live = douyin_live.live_ref(location)
        if self._live:
            return ""
        self._note = _looks_like_note(location)
        video_id = self._parse_video_id_from_path(location)
        if not video_id and "ixigua.com" in location:
            raise ParseError("unsupported", "这条分享链接跳转到了西瓜视频的非作品页")
        return video_id

    @staticmethod
    def _parse_video_id_from_path(url: str) -> str:
        """从地址里取作品 ID：精选页的 modal_id、搜索结果页的 aweme_id，或者路径里最靠后的一段纯数字。

        https://www.douyin.com/jingxuan?modal_id=7555093909760789812
        https://so.douyin.com/video/detail?aweme_id=7139338537526136100&awemeType=0
        https://www.iesdouyin.com/share/video/7424432820954598707/?region=CN&mid=7424432976273869622
        https://www.douyin.com/video/xxxxxx  /  https://www.douyin.com/note/xxxxxx

        aweme_id 是一串纯数字。以前无脑取路径最后一段，短链跳到个人主页、
        活动页这类不带作品 ID 的地址时，会把 "user" 之类当 ID 拿去查接口，
        最后报出来的原因驴唇不对马嘴。
        """
        if not url:
            return ""
        try:
            parsed = urlparse(url)
        except ValueError:
            return ""
        query = parse_qs(parsed.query)
        if found := query.get("modal_id") or query.get("aweme_id"):
            return found[0] if found[0].isdigit() else ""
        return next((part for part in reversed(parsed.path.split("/")) if part.isdigit()), "")

    async def _get_slides_info(self, video_id: str) -> dict:
        """获取抖音视频或图集的详细信息，包括 Live Photo"""
        # 普通视频不带 request_source 可以拿到数据；图文（note）需要带
        # request_source=200。跳转地址里已经看出是图文，就先发后者，省掉先撞一次
        # filter 的往返。
        plain = f"aweme_ids=%5B{video_id}%5D"
        queries = [plain, f"{plain}&request_source=200"]
        if self._note:
            queries.reverse()

        # 抖音对某些作品会返回 status_code=0 + aweme_details=null + filter_list，
        # 表示"接口正常，但这条不对外给数据"（作者限制分享 / 要登录 / 被限流）。
        # 只有两个入口都没拿到数据才算数：正常视频带 request_source=200 也会被 filter。
        filtered: dict[str, dict] = {}  # query -> filter_list 的第一项

        # 2026-09 起抖音对匿名请求收紧图文（note/slides）数据：同一条图文前一晚
        # 还能解析，第二天起 filter reason=4/8；实测 ttwid / Referer / msToken /
        # 换主机都无效，feed 接口对被 filter 的 ID 直接返回推荐流凑数，分享页 SSR
        # 只剩骨架。普通视频不受影响。剩下的通路只有带登录 cookie 请求本接口
        # （PARSE_VIDEO_DOUYIN_COOKIE，和 redbook 的 XHS_COOKIE 同一个玩法）。
        cookie = _configured_cookie()
        headers = self.get_default_headers()
        if cookie:
            headers["Cookie"] = cookie

        refused = []
        failures: dict[str, Exception] = {}  # 主机 -> 最近一次失败
        deadline = time.monotonic() + _SLIDES_BUDGET
        async with create_async_client(timeout=_REQUEST_TIMEOUT) as client:
            for query, host in itertools.product(queries, _SLIDES_HOSTS):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if query in filtered or _is_timeout(failures.get(host)):
                    continue  # 平台明确说了"这条不给"，换主机也一样；刚超时过的主机换个 query 也不必再等
                url = f"https://{host}/web/api/v2/aweme/slidesinfo/?{query}"
                limit = _FIRST_HOST_TIMEOUT if host == _SLIDES_HOSTS[0] else _REQUEST_TIMEOUT
                try:
                    # httpx 的超时按阶段算，慢慢吐数据的连接不会触发，所以整次请求再限一道
                    data = await asyncio.wait_for(_slides_json(client, url, headers), min(limit, remaining))
                except Exception as err:  # noqa: BLE001 - 这个主机没拿到, 换一个
                    refused.append(platform_blocked(err))
                    failures[host] = err
                    continue
                refused.append(False)
                if data.get("aweme_details"):
                    return data
                if data.get("filter_list"):
                    filtered[query] = data["filter_list"][0]

        if filtered:
            raise self._filtered_error(video_id, list(filtered.values())[-1], cookie)
        errors = list(failures.values())
        # 带上原来的异常：日志要靠它分清是中继还是平台接口
        raise _slides_failure(errors, refused) from next(
            (e for e in errors if not _is_timeout(e)), errors[-1] if errors else None
        )

    def _filtered_error(self, video_id: str, filtered: dict, cookie: str) -> ParseError:
        """slidesinfo 的 filter_list -> 给用户看的错误。"""
        # filter_list 一般只给个 reason 码，没有 detail_msg；有就带上
        detail = filtered.get("detail_msg") or filtered.get("notice") or ""
        if not cookie and self._note:
            # 图文被 filter 是平台不给匿名数据：报 login 交给浏览器兜底（见 _parse_aweme_or_note），
            # 浏览器给出定论或一时没打开时会换成对应的提示；没装浏览器的自部署才需要站长配 cookie。
            log.info("抖音图文匿名被 filter id=%s reason=%s", video_id, filtered.get("reason"))
            return ParseError("login", detail or f"抖音 filter reason={filtered.get('reason')}")
        if not cookie and not detail:
            # 匿名的视频被 filter（多是 reason=8）：网页、App feed、分享页、浏览器全试过，
            # 都要登录才给（2026-10）。原来只报个 reason 码，有人对同一条连点了 9 次
            log.info("抖音视频匿名被 filter id=%s reason=%s", video_id, filtered.get("reason"))
            return ParseError("restricted", _LOGIN_ONLY_VIDEO)
        return ParseError("restricted", detail or f"抖音 filter reason={filtered.get('reason')}")

    async def _note_via_browser(self, video_id: str) -> VideoInfo | None:
        with stages.stage(stages.BROWSER):
            return await self._render_note(video_id)

    async def _render_note(self, video_id: str) -> VideoInfo | None:
        """slidesinfo 被平台 filter 后的图文兜底：用常驻无痕 Chromium 渲染 PC 版
        图文页，从渲染结果里取数据。

        实测（2026-09）真浏览器匿名也能打开这些图文页，而 curl/httpx 无论带什么
        cookie 都过不去——字节 WAF 校验 TLS 指纹，还要 JS 算出来的短时效 cookie
        （_waftokenid 约 5 分钟一换），这些只有真浏览器能搞定。PC 版页面已是
        React RSC 结构，数据在渲染时才补齐签名图片 URL，所以直接从 DOM 取，
        不去解析页内载荷。全新浏览器环境会被随机弹人机验证，同一 context 过一次
        之后稳定放行，所以浏览器常驻复用（见 _WarmBrowser），全程无账号。

        playwright 没装或浏览器起不来时返回 None，上层维持 slidesinfo 的报错。
        实况：从播放器 React 组件的 awemeInfo.images[].video.playAddr 取，多张实况
        也能逐张配上；拿不到 awemeInfo 时只给单张图配播放器里那段 <video>。
        """
        from ..progress import emit

        emit("browser")
        page_url = f"https://www.douyin.com/note/{video_id}"
        dom = downscaled = None
        # 每一步花了多久记进日志：图文的长尾（真实用户 6~24 秒，自检只要 4 秒）到底卡在打开页面、
        # 重试还是换会话，看日志才知道该改哪儿
        steps: list[str] = []
        started = mark = time.monotonic()

        def step(name: str) -> None:
            nonlocal mark
            now = time.monotonic()
            steps.append(f"{name} {now - mark:.1f}s")
            mark = now

        try:
            dom, downscaled = await self._note_attempts(video_id, page_url, step)
        finally:
            took = time.monotonic() - started
            log.info("抖音图文兜底 id=%s 用时 %.1fs：%s", video_id, took, "，".join(steps) or "无")
        if dom and (dom.get("video") or (dom.get("gone") and not self._note)):
            # 视频走 /note/ 地址也会显示「图文不存在」；接口已经说明是登录才给看的视频
            raise ParseError("restricted", _LOGIN_ONLY_VIDEO)
        if dom and dom.get("gone"):
            raise ParseError("restricted", _NOTE_NOT_PUBLIC)
        dom = dom if dom and _page_images(dom) else downscaled
        if not dom:
            return None

        images = _note_images(dom)
        return VideoInfo(
            video_url="",
            cover_url="",
            title=_note_title(dom.get("desc") or ""),
            music_url=dom.get("music") or "",
            images=images,
            author=VideoAuthor(uid=dom.get("uid") or "", name=dom.get("author") or ""),
            page_url=page_url,
        )

    async def _note_attempts(self, video_id: str, page_url: str, step) -> tuple[dict | None, dict | None]:
        """最多开两次页面；返回 (最后一次的结果, 换会话前那份缩小版)。"""
        dom = downscaled = None
        for attempt in range(2):
            dom = await self._open_note(video_id, page_url, attempt)
            step(f"第{attempt + 1}次打开（{_dom_summary(dom)}）")
            if dom is None or dom.get("video") or dom.get("gone") or (dom.get("total") == 0 and not _page_images(dom)):
                break  # 浏览器不可用 / 页面给出定论 / awemeInfo 里没有图：重开一次也一样
            if self._note:
                await _warm_browser.observe_note(video_id, dom)
            if not _page_images(dom):
                # 一张图都没等到：多半是撞上人机验证的变体页，或者这条其实是视频（视频走
                # /note/ 地址不会跳 /video/，页面上没有图文区块）。再试一次，还不行才算失败
                continue
            # 会话分到了缩小版（1440 宽）：换个会话重抽一次，不行就用这一份
            if attempt == 0 and _downscaled(dom):
                renewed = await _warm_browser.renew_context()
                step("换会话" if renewed else "缩小版，冷却中不换")
                if renewed:
                    downscaled = dom
                    continue
            break
        return dom, downscaled

    async def _open_note(self, video_id: str, page_url: str, attempt: int) -> dict | None:
        """打开一次图文页取数据。页面出错返回 {}（换个页面再来）；playwright 没装返回 None
        （交回上层报原错）；跳到视频页返回 {"video": True}，页面写着图文不存在时 gone 为真；
        跳去首页（作品没了）抛 ParseError。"""
        try:
            async with _warm_browser.page() as page:
                # 第一次 12 秒还没到 DOMContentLoaded 多半是跨境连接卡死了（正常
                # 1~1.5 秒，统计里有 25~40 秒的长尾），换个页面重来比干等划算；第二次
                # 放宽到 25 秒，网络只是慢的时候别两次都掐掉
                timeout = 12000 if attempt == 0 else 25000
                # HTML 一下载完就读（见 note_from_html），不等页面脚本跑完到 DOMContentLoaded：
                # 2026-10-14 实测中位 1.59 秒降到 1.29 秒。服务器端的跳转在这之前已经跟完了
                documents = _watch_documents(page)
                resp = await page.goto(page_url, wait_until="commit", timeout=timeout)
                while not documents.empty():
                    documents.get_nowait()  # 这次导航自己的响应；之后再来的才是页面重载
                if f"/note/{video_id}" in page.url and (dom := await _note_from_documents(resp, documents, video_id)):
                    return dom
                # 验证后没有重载 / 读不出数据 / 跳走了：照旧等页面加载
                await page.wait_for_load_state("domcontentloaded", timeout=timeout)
                if f"/note/{video_id}" not in page.url:
                    if f"/video/{video_id}" in page.url:
                        # 抖音把 /note/{id} 归一成 /video/{id}：这是条视频，播放地址走 blob/HLS，
                        # DOM 里拿不到直链；走到兜底说明接口也不给，只能是登录才给看
                        return {"video": True}
                    # 跳去首页/推荐流说明这条作品没了
                    raise ParseError("deleted", f"抖音图文页跳转到了 {page.url[:60]}")
                # 页面明说「图文不存在」：私密、仅好友可见、审核中或要登录才给看，
                # 重开一次也一样，以前要白等两轮 15~18 秒
                return await self._extract_note_dom(page)
        except ImportError:
            return None
        except ParseError:
            raise
        except Exception:  # noqa: BLE001
            # 页面超时 / 崩了 / 浏览器起不来：出错的页面已经关掉，换一个再来
            return {}

    @staticmethod
    async def _extract_note_dom(page) -> dict:
        """轮询到图集齐了就返回。

        awemeInfo 里有总张数和每张图的地址，地址凑够总数就返回（实测打开后 ~2.6 秒），
        不等 DOM 里的图渲染完（~3.2 秒）；DOM 先够数也一样返回。以前固定等 1 秒再等
        图数连续两轮（隔 1.5 秒）不变，要 4~5 秒。读不到 awemeInfo（页面改版）时退回
        老规则：图数 1.5 秒不再变。
        推荐流 / 合集的图不在 player-container 里，见 _NOTE_DOM_EXTRACT。

        页面中途自己重载（视频走 /note/ 地址、WAF 验证后刷新）会让 evaluate 抛
        「Execution context was destroyed」，接着轮询就行——以前这会被当成浏览器
        坏了，整个重起。一直没有图文区块（视频页 / 验证页）6 秒就放弃。
        """
        loop = asyncio.get_running_loop()
        start = loop.time()
        dom: dict = {"images": []}
        prev, changed_at = -1, start
        while True:
            now = loop.time()
            if now - start >= 15:
                return dom
            try:
                dom = await page.evaluate(_NOTE_DOM_EXTRACT)
            except Exception as err:  # noqa: BLE001
                if "context was destroyed" not in str(err) and "navigat" not in str(err):
                    raise
                await page.wait_for_timeout(200)
                continue
            if dom.get("gone"):
                return dom
            n = len(dom.get("images") or [])
            total = dom.get("total")
            if total == 0 or (total and max(n, len(dom.get("ordered") or [])) >= total):
                return dom
            if n != prev:
                prev, changed_at = n, now
            elif n and now - changed_at >= (3 if total else 1.5):
                return dom  # 知道总数却一直凑不齐（轮播没全渲染）就别等满 15 秒了
            if not dom.get("detail") and now - start >= 6:
                return dom
            await page.wait_for_timeout(200)
