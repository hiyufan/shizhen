import functools
import json
import logging
import os
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from ..progress import emit
from ..utils import create_async_client, gather_or_cancel, redact_urls
from . import cooldown, deferred, mp4_probe
from .base import BaseParser, ContentEntry, FormatInfo, ImgInfo, VideoAuthor, VideoInfo
from .errors import ParseError, PlatformBlocked, is_verification_page
from .quality import number

# 按 key 读取未加工文件，不额外转码。原尺寸 JPEG 仍会重新压缩；实测原文件与 PNG
# 解码像素一致，而 q90 / q100 JPEG 都有额外损失。页面预览通常还缩到了 1080 宽。
_ORIGINAL_IMAGE = "https://ci.xiaohongshu.com/{key}"
_ORIGINAL_VIDEO = "https://sns-video-bd.xhscdn.com/{key}"
_ORIGINAL_VIDEO_KEY = re.compile(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+")
_WATERMARKED_STREAM = 259  # MINI_APP_259，在实际 MP4 里压有小红书和作者角标。
_WATERMARK_NOTICE = "这条笔记目前只取得带水印的播放版本。"
_MEDIA_HEADERS = {"Referer": "https://www.xiaohongshu.com/"}

_DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36"
)
_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
)
_STATE_RE = re.compile(r"window\.__INITIAL_STATE__\s*=\s*(.*?)</script>", re.DOTALL)
_NOTE_PATH_RE = re.compile(r"/(?:explore|discovery/item|search_result)/([a-f0-9]{24})/?$", re.I)
_COLLECTION_PATH_RE = re.compile(r"/collection/item/([a-f0-9]{24})/?$", re.I)
_ID_RE = re.compile(r"[a-f0-9]{24}", re.I)
_NOTE_HOSTS = {"xiaohongshu.com", "www.xiaohongshu.com", "rednote.com", "www.rednote.com"}

log = logging.getLogger("uvicorn.error")


class RedBook(BaseParser):
    """
    小红书

    桌面页提供较全的视频档位，手机分享页提供 noteData.data.noteData。
    匿名笔记长链优先使用官方 rednote 手机页；部分 pc_user 链接在国内域名
    返回安全跳转，在该入口仍可读取。保留原始参数，并核对返回的笔记 ID。
    """

    _prefer_mobile = False  # 桌面页撞过一次登录墙后就先走手机页

    def __init__(self) -> None:
        self._last_page = ("", "")  # 最近一次请求跳到的地址和页面标题, 失败时写进日志
        self._resolved_page_url = ""
        self._international_attempted = False
        self._comment_anchor = ""

    @staticmethod
    def _mobile_first() -> bool:
        """中继匿名访问优先手机页，避免先请求通常需要登录的桌面入口。"""
        from ..convert import relay

        return relay.enabled() and not os.getenv("PARSE_VIDEO_XHS_COOKIE")

    async def parse_share_url(self, share_url: str) -> VideoInfo:
        self._last_page = ("", "")
        self._resolved_page_url = ""
        self._international_attempted = False
        self._comment_anchor = _comment_id(share_url)
        mobile_first = (
            bool(self._comment_anchor or _collection_id(share_url) or _international_note_url(share_url))
            or RedBook._prefer_mobile
            or self._mobile_first()
        )
        queue = ["mobile", "desktop"] if mobile_first else ["desktop", "mobile"]
        untried = set(queue)
        expired: _Expired | None = None
        last_error: Exception | None = None
        while queue:
            mode = queue.pop(0)
            untried.discard(mode)
            if expired or last_error:
                emit("fallback", fallback=True)
            try:
                info = await (self._parse_mobile if mode == "mobile" else self._parse_desktop)(share_url)
            except (_SecurityLimit, _WrongNote, _CommentMediaUnavailable) as e:
                self._log_failure(mode, e)
                raise  # 明确受限或返回其他笔记时立即停止，避免继续请求或误取推荐内容。
            except _LoginWall as e:
                RedBook._prefer_mobile = True
                last_error = last_error or e  # 手机页先失败时, 它的原因比登录墙有用
            except _Expired as e:
                self._log_failure(mode, e)
                # 404 也可能是暂时返回，队列最多换路确认一次。
                expired = expired or e
            except Exception as e:  # noqa: BLE001 - 换一条路再试
                self._log_failure(mode, e)
                last_error = e
            else:
                if expired or last_error:
                    log.info("小红书%s页重试后解析成功 url=%s", _MODE_NAME[mode], redact_urls(share_url))
                return await self._try_unwatermarked_page(share_url, untried, info)
            if mode == "mobile" and queue == ["desktop"] and (RedBook._prefer_mobile or mobile_first):
                # 这个出口上桌面页只会是登录墙, 白跑一趟不如把手机页再请求一次
                queue = ["mobile"]
        raise self._final_error(share_url, expired, last_error)

    async def _try_unwatermarked_page(self, share_url: str, remaining: set[str], fallback: VideoInfo) -> VideoInfo:
        """第一条公开入口只有带水印的视频时，再检查另一条现有入口。"""
        if fallback.notice != _WATERMARK_NOTICE or not remaining:
            return fallback
        mode = next(iter(remaining))
        parse = self._parse_mobile if mode == "mobile" else self._parse_desktop
        emit("fallback", fallback=True)
        try:
            candidate = await parse(share_url, verify_playback=True)
        except (httpx.HTTPError, ValueError, ParseError) as err:
            self._log_failure(mode, err)
            return fallback
        return candidate if candidate.video_url and candidate.notice != _WATERMARK_NOTICE else fallback

    def _final_error(self, share_url: str, expired: Exception | None, last_error: Exception | None) -> Exception:
        err = (last_error if isinstance(last_error, ParseError) else expired or last_error) or ValueError(
            "小红书解析失败"
        )
        note_url = self._resolved_page_url or share_url
        if isinstance(err, _SecRedirect) and _note_id(note_url) and not _has_token(note_url):
            # 没有 xsec_token 的长链接匿名打开基本都是安全跳转，重新复制分享链接才有用
            return ParseError("restricted", NO_TOKEN)
        return err

    def _log_failure(self, mode: str, err: Exception) -> None:
        final_url, title = self._last_page
        log.warning(
            "小红书%s页没拿到笔记 %s: %s 跳到 %s 标题 %r",
            _MODE_NAME[mode],
            type(err).__name__,
            redact_urls(str(err))[:80],
            _log_url(final_url)[:200] or "-",
            title,
        )

    # ------------------------------------------------------------------ 桌面页
    async def _parse_desktop(self, share_url: str, *, verify_playback: bool = False) -> VideoInfo:
        headers = {
            "User-Agent": _DESKTOP_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        # 保留配置过的国内桌面会话，不向国际域名发送它的 Cookie。
        if (cookie := os.getenv("PARSE_VIDEO_XHS_COOKIE")) and not _is_rednote(share_url):
            headers["Cookie"] = cookie
        final_url, html = await self._get(share_url, headers)
        if self._comment_anchor:
            return await self._parse_mobile(share_url)
        json_data = self._state(final_url, html)
        if collection := self._collection_response(json_data, share_url, final_url):
            return collection
        if "note" not in json_data:
            raise self._block_error(final_url, html)
        note = json_data["note"]
        note_id = note.get("currentNoteId")
        data = ((note.get("noteDetailMap") or {}).get(note_id) or {}).get("note")
        if not data and (code := _security_limit(final_url, html)):
            raise _SecurityLimit(code)
        # 验证返回：小红书的分享链接有有效期，过期后会返回 undefined
        if not note_id or note_id == "undefined":
            raise _Expired("parse fail: note id in response is undefined")
        if not data:
            raise _Expired("parse fail: note detail is empty (链接可能过期或需要 xsec_token)")
        expected = _note_id(share_url) or _note_id(self._resolved_page_url)
        if expected and note_id != expected:
            raise _WrongNote()
        return await self._build(data, image_url_key="urlDefault", nick_key="nickname", verify_playback=verify_playback)

    # ------------------------------------------------------------------ 手机分享页
    async def _parse_mobile(self, share_url: str, *, verify_playback: bool = False) -> VideoInfo:
        target = self._mobile_target(share_url)
        headers = {
            "User-Agent": _MOBILE_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        if (cookie := os.getenv("PARSE_VIDEO_XHS_COOKIE")) and not _is_rednote(target):
            headers["Cookie"] = cookie
        final_url, html = await self._get_mobile_page(target, headers)
        json_data = self._state(final_url, html)
        if collection := self._collection_response(json_data, share_url, final_url):
            return collection
        mobile_data = (json_data.get("noteData") or {}).get("data") or {}
        data = mobile_data.get("noteData")
        if not data:
            raise self._block_error(final_url, html)
        expected = _note_id(target) or _note_id(self._resolved_page_url)
        if expected and data.get("noteId") != expected:
            raise _WrongNote()
        if self._comment_anchor:
            comments = (mobile_data.get("commentData") or {}).get("comments") or []
            return _comment_media(comments, expected, self._comment_anchor, final_url)
        info = await self._build(data, image_url_key="url", nick_key="nickName", verify_playback=verify_playback)
        info.page_url = final_url
        return info

    def _mobile_target(self, share_url: str) -> str:
        resolved = self._resolved_page_url or share_url
        if self._comment_anchor:
            # 国内分享页会把指定评论排到首屏。国际分享页只返回普通评论列表。
            return resolved
        if not self._international_attempted and (alternate := _international_note_url(resolved)):
            self._international_attempted = True
            return alternate
        return share_url

    async def _get_mobile_page(self, url: str, headers: dict) -> tuple[str, str]:
        try:
            return await self._get(url, headers)
        except (httpx.TransportError, httpx.HTTPStatusError) as err:
            if isinstance(err, httpx.TransportError) or err.response.status_code >= 500:
                # 中继冷连接偶发超时，应重试同一入口，不立即回退到已受限的国内域名。
                self._international_attempted = False
            raise

    # ------------------------------------------------------------------ 公共
    async def _get(self, url: str, headers: dict) -> tuple[str, str]:
        async with create_async_client(follow_redirects=True) as client:
            response = await client.get(url, headers=headers)
            pages = [*getattr(response, "history", ()), response]
            # 被拦时可能停在验证页或 429，跳转途中经过的笔记地址仍说明是哪一篇
            for ident in (_page_identity(str(page.url)) for page in pages):
                cooldown.identify(ident[1] if ident else "")
            response.raise_for_status()
        final_url = str(response.url)
        for page in pages:
            page_url = str(page.url)
            target = _page_identity(page_url)
            expected = _page_identity(self._resolved_page_url)
            if target and target == (expected or target):
                self._resolved_page_url = page_url
                self._comment_anchor = self._comment_anchor or _comment_id(page_url)
        self._last_page = (final_url, _title(response.text))
        return final_url, response.text

    def _state(self, final_url: str, html: str) -> dict:
        m = _STATE_RE.search(html)
        if not m or not m.group(1):
            raise self._block_error(final_url, html)
        # 页面里的 JSON 混着 JS 的 undefined, 换成 null 再用 json 解析 (比 yaml 快一个量级)
        return json.loads(re.sub(r"\bundefined\b", "null", m.group(1).strip()))

    def _collection_response(self, state: dict, share_url: str, final_url: str) -> VideoInfo | None:
        expected = _page_identity(share_url) or _page_identity(self._resolved_page_url)
        current = _page_identity(final_url)
        if not any(target and target[0] == "collection" for target in (expected, current)):
            return None
        if not current or current != (expected or current):
            raise _WrongNote("小红书返回的合集与请求不一致")
        data = (state.get("noteData") or {}).get("collectionData") or {}
        if not data.get("id"):
            raise ParseError("empty", "小红书网页没有返回这个合集的笔记列表")
        if data.get("id") != current[1]:
            raise _WrongNote("小红书返回的合集与请求不一致")
        return _collection_directory(data, final_url)

    @staticmethod
    def _image_key(page_url: str) -> str:
        """从页面图片地址取出存储 key，可能带 notes_pre_post/ 或 spectrum/ 前缀。

        http://sns-webpic-qc.xhscdn.com/<日期>/<hash>/notes_pre_post/<token>!h5_1080jpg -> notes_pre_post/<token>
        http://sns-webpic-qc.xhscdn.com/<日期>/<hash>/<token>!nd_dft_wlteh_jpg_3        -> <token>
        """
        parts = [p for p in urlparse(page_url).path.split("/") if p]
        if len(parts) < 3:
            return ""
        return "/".join(parts[2:]).split("!")[0]

    async def _build(
        self, data: dict, *, image_url_key: str, nick_key: str, verify_playback: bool = False
    ) -> VideoInfo:
        """桌面页和手机页的笔记数据结构一样，只有图片地址和昵称的字段名不同。"""
        note_video = data.get("video") or {}
        # 已有不带水印、浏览器能播的档位时，原文件只是多一个下载选项：网页先显示结果，核对完再补上。
        # 要靠原文件避开水印、或要逐个核对候选时，仍等它的结果再决定用哪个
        can_wait = not verify_playback and _clean_playback(note_video)
        original = None if can_wait else await _original_video(note_video)
        video = await _video_tracks(note_video, original, verify_playback=verify_playback)
        image_list = data.get("imageList") or []
        images = [] if video.url else [img for item in image_list if (img := self._image(item, image_url_key))]
        cover = self._image(image_list[0], image_url_key) if image_list else None
        user = data.get("user") or {}
        info = VideoInfo(
            video_url=video.url,
            cover_url=(cover.preview_url or cover.url) if cover else "",
            title=data.get("title") or (data.get("desc") or "")[:60],
            images=images,
            duration=video.duration,
            width=video.width,
            height=video.height,
            formats=video.formats,
            video_fps=video.fps,
            video_bitrate=video.bitrate,
            video_codec=video.codec,
            notice=_WATERMARK_NOTICE if video.watermarked else "",
            author=VideoAuthor(
                uid=user.get("userId", ""),
                name=user.get(nick_key) or user.get("nickname") or user.get("nickName") or "",
                avatar=user.get("avatar", ""),
            ),
        )
        if can_wait:
            await deferred.later(_original_video(note_video), functools.partial(_add_original, info))
        return info

    def _image(self, item: dict, image_url_key: str) -> ImgInfo | None:
        """图集里的一张：换成原图分辨率的地址；实况图带上那段短视频。"""
        page_img = _page_image(item, image_url_key)
        if not page_img:
            return None
        key = item.get("fileId") or self._image_key(page_img)
        original = _ORIGINAL_IMAGE.format(key=key) if key else page_img
        # 分享页的 JPEG 可能带水印。兼容预览由原件转换，尤其是浏览器打不开的 HEIC。
        img = ImgInfo(url=original, preview_url=original + "?imageMogr2/format/jpg" if key else "")
        live = _with_url((item.get("stream") or {}).get("h264"))
        if item.get("livePhoto") and live:
            img.live_photo_url = live[0]["masterUrl"]
        return img

    @staticmethod
    def _block_error(final_url: str, html: str) -> Exception:
        """页面不是笔记时, 说清楚小红书到底返回了什么, 站长才知道该配 cookie 还是代理。"""
        title_text = _title(html)
        path = urlparse(final_url).path
        if code := _security_limit(final_url, html):
            return _SecurityLimit(code)
        if path.startswith("/404/sec_"):
            # 相同跳转既可能是无效链接，也可能是临时的安全拦截，不能据此断言作品已删除。
            # 实测同一批链接几小时后再解析全部成功，所以提示可以稍后重试。
            return _SecRedirect()
        if _is_404(final_url) or "页面不见了" in title_text:
            return _Expired("链接过期或笔记不存在 (小红书跳到了 404)")
        if path == "/login" or path.startswith(("/login/", "/website-login/")):
            return _LoginWall("小红书要求这个出口登录")
        markers = ("验证", "captcha", "verify", "安全", "网络连接异常", "海外")
        verification = is_verification_page(final_url, title_text)
        if verification or any(m in html[:20000] or m in title_text for m in markers):
            error = _VerifyPage if verification else ValueError
            return error(
                "小红书对服务器所在网络返回了验证页 (被限流)，海外服务器请配置 "
                "PARSE_VIDEO_PROXY_CN / PARSE_VIDEO_RELAY_CN 或 PARSE_VIDEO_XHS_COOKIE"
            )
        return ValueError(f"小红书返回了意外页面 (标题: {title_text or '无'}，地址: {final_url[:80]})")

    async def parse_video_id(self, video_id: str) -> VideoInfo:
        raise NotImplementedError("小红书暂不支持直接解析视频ID")


_MODE_NAME = {"mobile": "手机", "desktop": "桌面"}


def _note_id(url: str) -> str:
    return _path_id(url, _NOTE_PATH_RE)


def _comment_id(url: str) -> str:
    if not _note_id(url):
        return ""
    anchors = parse_qs(urlparse(url).query).get("anchorCommentId", [])
    return anchors[0].lower() if len(anchors) == 1 and _ID_RE.fullmatch(anchors[0]) else ""


def _collection_id(url: str) -> str:
    return _path_id(url, _COLLECTION_PATH_RE)


def _path_id(url: str, pattern: re.Pattern) -> str:
    parsed = urlparse(url)
    if parsed.hostname not in _NOTE_HOSTS or parsed.username or parsed.password:
        return ""
    match = pattern.fullmatch(parsed.path)
    return match[1].lower() if match else ""


def _page_identity(url: str) -> tuple[str, str] | None:
    if ident := _collection_id(url):
        return "collection", ident
    if ident := _note_id(url):
        return "note", ident
    return None


def _comment_media(comments: list[dict], note_id: str, comment_id: str, page_url: str) -> VideoInfo:
    comment = next(
        (
            row
            for parent in comments
            for row in (parent, *(parent.get("subComments") or []))
            if row.get("id") == comment_id and row.get("noteId") == note_id
        ),
        None,
    )
    if comment is None:
        raise _CommentMediaUnavailable("restricted", "小红书网页没有返回这条评论")
    urls = [url for picture in comment.get("pictures") or [] if (url := picture.get("originUrl") or picture.get("url"))]
    if not urls:
        raise _CommentMediaUnavailable("empty", "小红书网页没有返回这条评论的图片")
    images = [
        ImgInfo(url=f"https://{url.removeprefix('http://')}" if url.startswith("http://") else url) for url in urls
    ]
    user = comment.get("user") or {}
    return VideoInfo(
        video_url="",
        cover_url=images[0].url,
        title=comment.get("content") or "小红书评论",
        images=images,
        author=VideoAuthor(uid=user.get("userId", ""), name=user.get("nickname", ""), avatar=user.get("image", "")),
        page_url=page_url,
        notice="小红书网页只提供了这条评论的图片，没有返回实况视频。",
    )


def _collection_directory(data: dict, final_url: str) -> VideoInfo:
    # H5 用列表里的笔记 ID 生成同站 /discovery/item 链接；合集分享参数不属于单篇笔记。
    parsed = urlparse(final_url)
    root = f"https://{parsed.hostname}"
    entries = []
    for row in data.get("noteList") or []:
        ident = row.get("id", "")
        if isinstance(ident, str) and _ID_RE.fullmatch(ident):
            cover = (row.get("cover") or {}).get("url") or ""
            entries.append(
                ContentEntry(
                    url=f"{root}/discovery/item/{ident}",
                    title=row.get("title") or ident,
                    cover_url=f"https://{cover.removeprefix('http://')}" if cover.startswith("http://") else cover,
                    kind="video" if row.get("type") == "video" else "artwork",
                )
            )
    total = int(number(data.get("noteNum"))) or len(entries)
    return VideoInfo(
        video_url="",
        cover_url="",
        title=data.get("name") or "小红书合集",
        author=VideoAuthor(name=(data.get("userInfo") or {}).get("nickName") or ""),
        page_url=f"{root}{parsed.path}",
        content_kind="directory",
        entries=entries,
        entry_total=total,
        notice="网页只显示了合集的部分笔记。" if total > len(entries) else "",
    )


def _is_rednote(url: str) -> bool:
    return urlparse(url).hostname in {"rednote.com", "www.rednote.com"}


def _international_note_url(url: str) -> str:
    if not _note_id(url) or (os.getenv("PARSE_VIDEO_XHS_COOKIE") and not _is_rednote(url)):
        return ""
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc.lower() not in _NOTE_HOSTS:
        return ""
    # 只替换官方域名，不重新编码 xsec_token，也不携带国内域名的登录 Cookie。
    return parsed._replace(netloc="www.rednote.com").geturl()


def _log_url(url: str) -> str:
    """写日志用：只留判断拦截原因要看的参数，访问令牌和分享者标识不写。"""
    query = parse_qs(urlparse(url).query)
    kept = {key: query[key][0] for key in ("source", "code", "error_code", "errorCode") if key in query}
    return redact_urls(url) + ("?" + urlencode(kept) if kept else "")


def _security_limit(final_url: str, html: str) -> str:
    query = parse_qs(urlparse(final_url).query)
    for code in ("300012", "300013"):
        if any(query.get(key) == [code] for key in ("code", "error_code", "errorCode")):
            return code
    if any(marker in html for marker in ("访问频繁", "安全限制", "IP存在风险")) and (
        match := re.search(r"(?<!\d)(300012|300013)(?!\d)", html)
    ):
        return match[1]
    return ""


def _is_404(final_url: str) -> bool:
    """是否为 404 路由；调用方需先区分 sec 安全跳转，参数中含 token 不代表 404。"""
    path = urlparse(final_url).path
    return path == "/404" or path.startswith("/404/")


def _title(html: str) -> str:
    m = re.search(r"<title>(.*?)</title>", html, re.S)
    return (m.group(1).strip() if m else "")[:40]


def _with_url(streams: list | None) -> list[dict]:
    return [s for s in streams or [] if s.get("masterUrl")]


def _page_image(item: dict, key: str) -> str:
    return item.get(key) or item.get("urlDefault") or item.get("url") or ""


def _short_side(stream: dict) -> int:
    return min(stream.get("width") or 0, stream.get("height") or 0)


async def _original_video(video: dict) -> FormatInfo | None:
    key = (video.get("consumer") or {}).get("originVideoKey")
    if isinstance(key, str) and _ORIGINAL_VIDEO_KEY.fullmatch(key):
        url = _ORIGINAL_VIDEO.format(key=key)
        return await mp4_probe.probe(url, _MEDIA_HEADERS, via_relay=True)
    return None


def _add_original(info: VideoInfo, original: FormatInfo | None) -> None:
    """原文件排在 H.264 各档之后、H.265 之前，和一次取齐时的顺序一致。"""
    if original:
        at = next((i for i, fmt in enumerate(info.formats) if fmt.codec == "H.265"), len(info.formats))
        info.formats.insert(at, original)


@dataclass
class _VideoTracks:
    url: str = ""
    width: int = 0
    height: int = 0
    duration: float = 0.0
    formats: list[FormatInfo] = field(default_factory=list)
    fps: float = 0
    bitrate: int = 0
    codec: str = ""
    watermarked: bool = False


def _watermarked(stream: dict) -> bool:
    return number(stream.get("streamType")) == _WATERMARKED_STREAM or stream.get("streamDesc") == "MINI_APP_259"


def _clean_playback(video: dict) -> bool:
    """有 H.264 播放档，而且没有任何一档带水印。"""
    stream = (video.get("media") or {}).get("stream") or {}
    h264 = _with_url(stream.get("h264"))
    return bool(h264) and not any(_watermarked(s) for s in [*h264, *_with_url(stream.get("h265"))])


async def _readable_stream(stream: dict) -> dict | None:
    for url in dict.fromkeys([stream["masterUrl"], *(stream.get("backupUrls") or [])]):
        if await mp4_probe.probe(url, _MEDIA_HEADERS, via_relay=True):
            return stream | {"masterUrl": url}
    return None


async def _readable_streams(streams: list[dict]) -> list[dict]:
    return [stream for stream in await gather_or_cancel(*(_readable_stream(s) for s in streams)) if stream]


async def _video_tracks(
    video: dict, original: FormatInfo | None = None, *, verify_playback: bool = False
) -> _VideoTracks:
    """有带水印的候选时，优先确认原文件或能读取的其他播放档。"""
    stream = (video.get("media") or {}).get("stream") or {}
    h264 = _with_url(stream.get("h264"))
    h265 = _with_url(stream.get("h265"))
    marked_h264 = [s for s in h264 if _watermarked(s)]
    marked_h265 = [s for s in h265 if _watermarked(s)]
    compatible = [s for s in h264 if not _watermarked(s)]
    hevc = [s for s in h265 if not _watermarked(s)]
    if not original and (verify_playback or marked_h264 or marked_h265):
        compatible, hevc = await gather_or_cancel(_readable_streams(compatible), _readable_streams(hevc))
    watermarked = bool((marked_h264 or marked_h265) and not (original or compatible or hevc))
    duration = float((video.get("capa") or {}).get("duration") or 0)
    tracks = _h264_tracks(marked_h264 if watermarked else compatible, duration)
    tracks.watermarked = watermarked
    if original:
        tracks.formats.append(original)
    hevc = marked_h265 if watermarked else hevc
    if hevc:
        tracks.formats.append(_h265_format(hevc))
    if not tracks.url and tracks.formats:
        fmt = tracks.formats.pop(0)
        tracks.url, tracks.width, tracks.height = fmt.url, fmt.width, fmt.height
        tracks.fps, tracks.bitrate, tracks.codec = fmt.fps, fmt.bitrate, fmt.codec
    return tracks


def _h264_tracks(streams: list[dict], duration: float) -> _VideoTracks:
    h264 = sorted(
        streams,
        key=lambda s: (
            (s.get("width") or 0) * (s.get("height") or 0),
            number(s.get("fps") or s.get("frameRate")),
            s.get("videoBitrate") or s.get("avgBitrate") or 0,
        ),
        reverse=True,
    )
    tracks = _VideoTracks(duration=duration)
    if not h264:
        return tracks
    best = h264[0]
    tracks.url = best["masterUrl"]
    tracks.width, tracks.height = best.get("width") or 0, best.get("height") or 0
    tracks.fps = number(best.get("fps") or best.get("frameRate"))
    tracks.bitrate = int(number(best.get("videoBitrate") or best.get("avgBitrate")))
    tracks.duration = float(best.get("duration") or 0) / 1000 or tracks.duration

    seen = {(tracks.width, tracks.height, number(best.get("fps") or best.get("frameRate")))}
    for s in h264[1:]:
        size = (s.get("width") or 0, s.get("height") or 0)
        key = (*size, number(s.get("fps") or s.get("frameRate")))
        if key not in seen:
            seen.add(key)
            tracks.formats.append(
                FormatInfo(
                    label=f"{min(size)}p",
                    url=s["masterUrl"],
                    height=min(size),
                    width=size[0],
                    filesize=int(s.get("size") or 0),
                    fps=key[2],
                    bitrate=int(number(s.get("videoBitrate") or s.get("avgBitrate"))),
                )
            )
    return tracks


def _h265_format(streams: list[dict]) -> FormatInfo:
    best = max(
        streams,
        key=lambda s: (
            _short_side(s),
            number(s.get("fps") or s.get("frameRate")),
            number(s.get("videoBitrate") or s.get("avgBitrate")),
        ),
    )
    return FormatInfo(
        label=f"{_short_side(best)}p H.265",
        url=best["masterUrl"],
        height=best.get("height") or 0,
        filesize=int(best.get("size") or 0),
        codec="H.265",
        width=int(best.get("width") or 0),
        fps=number(best.get("fps") or best.get("frameRate")),
        bitrate=int(number(best.get("videoBitrate") or best.get("avgBitrate"))),
    )


class _LoginWall(ValueError):
    """机房 / 边缘 IP 打开桌面页被要求登录; 归类成 login 让前端提示站长, 但先换手机页再说"""


class _VerifyPage(ValueError):
    """返回的就是验证页，不是页面里零星出现了相关字样；计入受限冷却"""

    platform_blocked = True


class _SecurityLimit(PlatformBlocked):
    def __init__(self, code: str = "300013") -> None:
        cause = "IP 存在风险" if code == "300012" else "访问频繁"
        super().__init__(f"小红书安全限制：{cause}，错误码 {code}")


SEC_REDIRECT = (
    "小红书暂时拦下了这次访问，也可能是笔记已删除或设为私密；笔记还在的话，隔一段时间再试一般能打开。"
    "短时间内连续打开同一作者的很多篇笔记时更容易遇到"
)
NO_TOKEN = "链接里没有 xsec_token，小红书通常不让未登录打开；请在 App 里点「分享」→「复制链接」，粘贴完整的分享文字"


class _SecRedirect(ParseError):
    def __init__(self) -> None:
        super().__init__("restricted", SEC_REDIRECT)


def _has_token(url: str) -> bool:
    return bool((parse_qs(urlparse(url).query).get("xsec_token") or [""])[0])


class _WrongNote(ParseError):
    def __init__(self, detail: str = "小红书返回的笔记与请求不一致") -> None:
        super().__init__("restricted", detail)


class _CommentMediaUnavailable(ParseError):
    """网页没有给到目标评论素材，不能拿正文图集替代。"""


class _Expired(ValueError):
    """链接过期或笔记不存在, 换路也没用"""
