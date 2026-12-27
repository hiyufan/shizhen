"""把远端的视频 / 图片拉到本地：直链流式下载（大小上限、进度）、国内 CDN 直连不通时改走中继、
yt-dlp 下载并合并音视频。不关心任务队列，进度和取消都通过回调传进来。"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx

from ..utils import fallback_proxy, is_cn_url, is_youtube_url, proxy_for, wants_fallback
from . import config, ffmpeg, relay, signal, store, youtube_info
from .net import headers_for, proxy_for_url, safe_client

# (已下载字节, 总字节；不知道总大小时为 0)
ByteProgress = Callable[[int, int], None]
# (0~1 的进度, 给用户看的说明)
StepProgress = Callable[[float, str], None]

log = logging.getLogger("uvicorn.error")

_CHUNK = 1 << 16
_TIMEOUT = httpx.Timeout(30, read=120)


class TooLarge(RuntimeError):
    pass


def too_large_message(size: float, limit: int, fit: bool) -> str:
    """下载前就知道放不下时给用户看的话。fit=True 是已经降到最低一档还超。"""
    if fit:
        return f"视频太长：最低清晰度也约 {size / 1e6:.0f} MB，超过了服务器 {limit >> 20} MB 的上限"
    return f"这个清晰度的文件约 {size / 1e6:.0f} MB，超过了服务器 {limit >> 20} MB 的上限，换低一档清晰度试试"


async def _stream_to_file(
    client: httpx.AsyncClient,
    url: str,
    dest: Path,
    *,
    headers: dict[str, str] | None,
    limit: int,
    too_large: str,
    on_bytes: ByteProgress | None = None,
) -> None:
    """边下边写，超过 limit 就停；不管什么原因中断，半截文件都删掉。"""
    async with client.stream("GET", url, headers=headers_for(url, headers)) as resp:
        resp.raise_for_status()
        total = _complete_body_size(resp)
        if total > limit:
            raise TooLarge(too_large)
        done = 0
        try:
            with open(dest, "wb") as f:
                async for chunk in resp.aiter_bytes(_CHUNK):
                    done += len(chunk)
                    if done > limit:
                        raise TooLarge(too_large)
                    f.write(chunk)
                    if on_bytes:
                        on_bytes(done, total)
                if resp.status_code == 206 and done != total:
                    raise ValueError("源站返回的文件不完整，请重新解析再试")
        except BaseException:
            dest.unlink(missing_ok=True)
            raise


def _complete_body_size(response: httpx.Response) -> int:
    length = int(response.headers.get("content-length") or 0)
    if response.status_code != 206:
        return length
    match = re.fullmatch(r"bytes 0-(\d+)/(\d+)", response.headers.get("content-range", ""))
    if not match:
        raise ValueError("源站只返回了部分文件，请重新解析再试")
    end, total = map(int, match.groups())
    if total <= 0 or end + 1 != total or (length and length != total):
        raise ValueError("源站只返回了部分文件，请重新解析再试")
    return total


async def download_source(url: str, dest: Path, headers: dict[str, str], on_bytes: ByteProgress) -> None:
    """用户要转换的原视频：按平台自动选代理，超过 MAX_SOURCE_BYTES 不收。"""
    if signal.is_asset_url(url):
        sticker = await signal.read_asset(url)
        dest.write_bytes(sticker.content)
        on_bytes(len(sticker.content), len(sticker.content))
        return
    from ..parser.animation import file_kind

    kind = file_kind(url)
    animation_limit = {"svga": 8 << 20, "pag": 8 << 20, "vap": 32 << 20, "spine": 32 << 20}.get(kind)
    limit = min(config.MAX_SOURCE_BYTES, animation_limit) if animation_limit else config.MAX_SOURCE_BYTES
    async with safe_client(for_url=url, follow_redirects=True, timeout=_TIMEOUT) as client:
        await _stream_to_file(
            client,
            url,
            dest,
            headers=headers,
            limit=limit,
            too_large=f"原视频超过 {limit >> 20} MB，不支持转换",
            on_bytes=on_bytes,
        )


# 海外服务器到国内媒体 CDN 的 TLS 握手经常整段超时（2026-10 实测 douyinpic 的图、
# 365yg / zjcdn 的实况视频都会握不上，同一 IP 的 TCP 是通的）。浏览器看图走边缘 /img
# 碰不到，实况打包要服务器自己拉原图和实况视频就挂了。这些直连失败就改走中继（实况
# 视频几百 KB，中继扛得住）；失败过的 CDN 10 分钟内直接走中继，免得每个文件都先白等
# 一轮超时。按 CDN 主域名记：同一条作品的图分在 p5-ex-… / p95-zjwztc-… 不同子域名上，
# 坏的是整条跨境链路
_RELAY_FIRST: dict[str, float] = {}
_RELAY_FIRST_SECONDS = 600


async def _fetch_once(
    url: str,
    dest: Path,
    headers: dict[str, str] | None,
    limit: int,
    *,
    via_relay: bool = False,
    connect_timeout: float = 30,
) -> None:
    route = {"transport": relay.shared_transport()} if via_relay else {"for_url": url}
    timeout = httpx.Timeout(30, connect=connect_timeout, read=120)
    async with safe_client(follow_redirects=True, timeout=timeout, **route) as client:
        await _stream_to_file(client, url, dest, headers=headers, limit=limit, too_large="文件太大")


async def fetch_bytes(
    url: str,
    dest: Path,
    headers: dict[str, str] | None = None,
    limit: int = 100 << 20,
    *,
    connect_timeout: float = 30,
) -> None:
    """实况打包要的原图和短视频。国内 CDN 直连 10 秒连不上就改走中继，并记住这个 CDN 一阵子。"""
    cdn = relay.cn_media_cdn(url) if relay.enabled() else ""
    if not cdn:
        await _fetch_once(url, dest, headers, limit, connect_timeout=connect_timeout)
        return
    if _RELAY_FIRST.get(cdn, 0) > time.time():
        await _fetch_once(url, dest, headers, limit, via_relay=True, connect_timeout=connect_timeout)
        return
    try:
        await _fetch_once(url, dest, headers, limit, connect_timeout=min(10, connect_timeout))
    except httpx.TransportError:
        _RELAY_FIRST[cdn] = time.time() + _RELAY_FIRST_SECONDS
        await _fetch_once(url, dest, headers, limit, via_relay=True, connect_timeout=connect_timeout)


# --------------------------------------------------------------------------- yt-dlp

MERGE_FORMAT = "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"
# fit=True 时给定的格式放不下，依次退到这几档
_FIT_HEIGHTS = (720, 480, 360, 240, 144)


def _height_format(height: int) -> str:
    return f"bv*[height<={height}][ext=mp4]+ba[ext=m4a]/b[height<={height}]"


def _approx_size(fmt: dict) -> int:
    # 合并格式的 filesize_approx 是 yt-dlp 把各分轨大小加起来的；不知道大小就是 0（放行）
    return int(fmt.get("filesize") or fmt.get("filesize_approx") or 0)


def _sized_format(format_spec: str, limit: int, fit: bool) -> Callable[[dict], Iterator[dict]]:
    """yt-dlp 的 format 回调：下载前就按 yt-dlp 给的大小挑一个放得进 limit 的格式。

    光靠 max_filesize 不够：YouTube 分段下载，要下到超了才停，而且只停掉超的那条分轨，
    剩下的音轨被当成成品（2026-10-08 一个 68 分钟的视频，1080p 画面 1 GB，白下 300 MB
    后报「不是可用的视频」）。fit=True 时依次降清晰度，否则直接报错让用户换一档。
    """
    import yt_dlp

    specs = [format_spec, *(_height_format(h) for h in _FIT_HEIGHTS)] if fit else [format_spec]
    builder = yt_dlp.YoutubeDL({"quiet": True, "merge_output_format": "mp4"})
    selectors = [builder.build_format_selector(spec) for spec in specs]

    def select(ctx: dict) -> Iterator[dict]:
        smallest = 0
        for selector in selectors:
            for fmt in selector(ctx):
                size = _approx_size(fmt)
                if size <= limit:
                    yield fmt
                    return
                smallest = min(smallest or size, size)
        if smallest:
            raise TooLarge(too_large_message(smallest, limit, fit))

    return select


def _ytdlp_opts(page_url: str, format_spec: str, out_dir: Path, stem: str, *, fit: bool) -> dict:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "socket_timeout": 30,
        "retries": 3,
        "ffmpeg_location": ffmpeg.ffmpeg_dir(),
        "merge_output_format": "mp4",
        "max_filesize": config.MAX_SOURCE_BYTES,
        "format": _sized_format(format_spec, config.MAX_SOURCE_BYTES, fit),
        "outtmpl": str(out_dir / f"{stem}.%(ext)s"),
        **config.ytdlp_cookie_opts(),
        **config.ytdlp_runtime_opts(),
    }
    proxy = proxy_for("bilibili" if is_cn_url(page_url) else "ytdlp")
    if is_youtube_url(page_url):
        proxy = proxy_for_url(page_url) or proxy
    if proxy:
        opts["proxy"] = proxy
    return _fallback_clients(opts, page_url)


def _fallback_clients(opts: dict, page_url: str) -> dict:
    if is_youtube_url(page_url) and opts.get("proxy") and opts["proxy"] == fallback_proxy():
        return config.with_fallback_clients(opts)
    return opts


class _YtdlpHooks:
    """yt-dlp 的进度回调：报进度、记下合并后的文件路径，任务取消了就让它停下来。"""

    def __init__(self, report: StepProgress, cancelled: Callable[[], bool]) -> None:
        self._report = report
        self._cancelled = cancelled
        self.path: str | None = None

    def progress(self, d: dict) -> None:
        import yt_dlp

        if self._cancelled():
            raise yt_dlp.utils.DownloadCancelled("任务已取消")
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if total:
                done = d.get("downloaded_bytes") or 0
                self._report(min(0.95, done / total) * 0.9, "原视频搬运中")
        elif d.get("status") == "finished":
            self._report(0.92, "把声音和画面缝到一起")

    def postprocessor(self, d: dict) -> None:
        if d.get("status") == "finished" and d.get("postprocessor") in ("MoveFiles", "Merger"):
            info = d.get("info_dict") or {}
            self.path = info.get("filepath") or info.get("_filename")


def _downloaded_file(hooks: _YtdlpHooks, info: dict, out_dir: Path, stem: str) -> Path:
    path = hooks.path or (info.get("requested_downloads") or [{}])[0].get("filepath")
    if path and Path(path).exists():
        return Path(path)
    # 各版本 yt-dlp 报路径的地方不一样，都没报就找刚下好的那个。没合并的分轨（stem.f140.m4a）
    # 和半截的 .part 不算：那是某条分轨撞上 max_filesize 停了，拿去当成品只会是没画面的音轨
    leftovers = list(out_dir.glob(f"{stem}.*"))
    split = re.compile(rf"{re.escape(stem)}\.f[\w-]+\.|\.(part|ytdl)$")
    candidates = sorted(
        (p for p in leftovers if not split.search(p.name)), key=lambda p: p.stat().st_mtime, reverse=True
    )
    if not candidates:
        for p in leftovers:
            p.unlink(missing_ok=True)
        raise TooLarge(f"视频没下完整，多半是超过了服务器 {config.MAX_SOURCE_BYTES >> 20} MB 的上限")
    return candidates[0]


def ytdlp_download(
    page_url: str,
    format_spec: str,
    out_dir: Path,
    stem: str,
    *,
    report: StepProgress,
    cancelled: Callable[[], bool],
    fit: bool = False,
    http_headers: dict[str, str] | None = None,
) -> Path:
    """阻塞式 yt-dlp 下载，放到线程里跑。返回最终文件路径。fit 见 _sized_format。

    任务超时 / 被取消时 asyncio 只是不再等这个线程，yt-dlp 本身还会继续下；
    所以在进度回调里看 cancelled()，是真就抛 DownloadCancelled 让它停下来。
    """
    hooks = _YtdlpHooks(report, cancelled)
    opts = _ytdlp_opts(page_url, format_spec, out_dir, stem, fit=fit)
    if http_headers:
        opts["http_headers"] = headers_for(page_url, http_headers)
    opts.update(progress_hooks=[hooks.progress], postprocessor_hooks=[hooks.postprocessor])
    info = _reuse_parsed(opts, page_url, out_dir, stem, cancelled)
    if not info:
        try:
            info = _ytdlp_run(opts, page_url, out_dir, stem)
        except Exception as err:
            if cancelled() or not wants_fallback(err, page_url) or opts.get("proxy") == fallback_proxy():
                raise
            # YouTube 抽查「确认不是机器人」：换备用出口重下（见 utils.wants_fallback）
            info = _ytdlp_run(_fallback_clients(opts | {"proxy": fallback_proxy()}, page_url), page_url, out_dir, stem)
    # 合并期间可能没有进度回调。线程比任务晚结束时，清掉它最后写出的文件。
    if cancelled():
        import yt_dlp

        store.discard_files(out_dir, stem)
        raise yt_dlp.utils.DownloadCancelled("任务已取消")
    return _downloaded_file(hooks, info, out_dir, stem)


def _reuse_parsed(opts: dict, page_url: str, out_dir: Path, stem: str, cancelled: Callable[[], bool]) -> dict | None:
    """刚解析过的 YouTube 视频直接按当时的格式下载。用不了（地址失效、没有这一档）返回 None，由调用方重新提取。"""
    parsed = youtube_info.recall(page_url, opts.get("proxy")) if is_youtube_url(page_url) else None
    if not parsed:
        return None
    try:
        return _ytdlp_run(opts, page_url, out_dir, stem, parsed=parsed)
    except TooLarge:
        raise
    except Exception as err:
        if cancelled():
            raise
        youtube_info.forget(page_url)
        log.info("YouTube 复用解析结果没下成，重新提取：%s", type(err).__name__)
        return None


def _ytdlp_run(opts: dict, page_url: str, out_dir: Path, stem: str, *, parsed: dict | None = None) -> dict:
    """parsed：已经提取好的信息，做法同 yt-dlp 的 --load-info-json，不再请求页面。"""
    import yt_dlp

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            if parsed:
                return ydl.process_ie_result(parsed, download=True)
            return ydl.extract_info(page_url, download=True)
    except Exception:
        # 半截的 .part / .ytdl 别留着占磁盘
        store.discard_files(out_dir, stem)
        raise
