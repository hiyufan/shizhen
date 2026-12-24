"""解析接口：/api/parse 把分享文本变成可下载的地址（带签名），失败的可以 /api/feedback 反馈。"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import time
from collections.abc import Callable
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .. import failures, feedback, progress, stages, stats
from ..convert import config, net, relay, signal, youtube_native
from ..convert.net import is_safe_url_async
from ..parser import deferred, detect_source, parse_video_share_url, threads
from ..parser.base import VideoInfo
from ..parser.cooldown import CoolingDown
from ..parser.errors import ParseError, classify
from ..parser.quality import best_video_format
from ..utils import CN_SOURCES, extract_url, is_youtube_url, redact_urls
from . import limits
from .auth import SITE_AUTH

router = APIRouter()
log = logging.getLogger("uvicorn.error")

PARSE_TIMEOUT = 90
# 画质补充只在页面已拿到基础结果后进行；超时就保留基础结果，不让连接一直挂着。
DEFERRED_TIMEOUT = 15
EarlyResult = Callable[[dict], None]


class ParseCache:
    """同一个分享链接复用结果。YouTube 受限时暂停重复解析，临时网络故障则更快允许重试。"""

    FAILURE_TTL = 60
    YOUTUBE_FAILURE_TTL = {"blocked": 180, "restricted": 300, "login": 300, "network": 20, "timeout": 20}

    def __init__(self) -> None:
        self._items: dict[str, tuple[float, dict]] = {}

    def __len__(self) -> int:
        return len(self._items)

    def clear(self) -> None:
        self._items.clear()

    def get(self, key: str) -> dict | None:
        hit = self._items.get(key)
        if not hit:
            return None
        expires, value = hit
        if time.time() >= expires:
            self._items.pop(key, None)
            return None
        data = value.get("data") or {}
        media = data.get("video_url", "")
        if youtube_native.is_asset_url(media) and not youtube_native.source_for_asset(media):
            self._items.pop(key, None)
            return None
        if data.get("source") == "signal" and any(
            not signal.available(asset["url"]) for asset in data.get("assets", [])
        ):
            self._items.pop(key, None)
            return None
        return value

    def put(self, key: str, value: dict) -> None:
        if config.PARSE_CACHE_SECONDS <= 0:
            return
        self._items.pop(key, None)
        if len(self._items) >= config.PARSE_CACHE_SIZE:
            self._items.pop(next(iter(self._items)))
        self._items[key] = (time.time() + self._ttl(key, value), value)

    def _ttl(self, key: str, value: dict) -> int:
        if value.get("code") == 200:
            return self.FAILURE_TTL if (value.get("data") or {}).get("incomplete") else config.PARSE_CACHE_SECONDS
        if is_youtube_url(key):
            return self.YOUTUBE_FAILURE_TTL.get(value.get("reason"), self.FAILURE_TTL)
        # 冷却提示不能比冷却本身活得久，否则恢复后这条链接还会看到旧提示
        return min(self.FAILURE_TTL, value.get("retry_after", self.FAILURE_TTL))


cache = ParseCache()


@dataclasses.dataclass
class _ParseFlight:
    task: asyncio.Task
    progress: progress.Progress
    # 有可延后补充时先放基础结果；JSON 请求仍等 task 的完整结果。
    early: asyncio.Future
    waiters: int = 0


_pending: dict[str, _ParseFlight] = {}


def _start_flight(share_url: str) -> _ParseFlight:
    limits.parse_upstream_global.hit(limits.GLOBAL, "现在解析的人太多了，{wait} 秒后再试")
    shared_progress = progress.Progress()
    early = asyncio.get_running_loop().create_future()

    def publish(result: dict) -> None:
        # 基础结果不进缓存：同一链接的新请求加入这次抓取，拿到的是补充后的完整结果。
        if not early.done():
            early.set_result(result)

    async def fetch() -> dict:
        with progress.track(shared_progress):
            result = await _parse(share_url, publish)
        cache.put(share_url, result)
        return result

    return _ParseFlight(asyncio.create_task(fetch()), shared_progress, early)


async def _shared_parse(share_url: str, on_early: EarlyResult | None = None) -> dict:
    """同一链接共用一次抓取；单个请求取消不影响仍在等待的请求。"""
    flight = _pending.get(share_url)
    if flight is None:
        flight = _pending[share_url] = _start_flight(share_url)
    observer = progress.current()
    unsubscribe = flight.progress.subscribe(observer.receive) if observer else lambda: None
    flight.waiters += 1
    try:
        if on_early is not None:
            await asyncio.wait((flight.early, flight.task), return_when=asyncio.FIRST_COMPLETED)
            if flight.early.done() and not flight.task.done():
                on_early(flight.early.result())
        return await asyncio.shield(flight.task)
    finally:
        unsubscribe()
        flight.waiters -= 1
        if flight.waiters == 0:
            flight.progress.closed = True
            if _pending.get(share_url) is flight:
                _pending.pop(share_url)
            if not flight.task.done():
                flight.task.cancel()
                await asyncio.gather(flight.task, return_exceptions=True)


# --------------------------------------------------------------------------- 结果组装


def _failure(code: int, msg: str, reason: str) -> dict:
    return {"code": code, "msg": msg, "reason": reason}


def _media_urls(data: dict) -> set[str]:
    """结果里所有前端可能拿去 /api/proxy、/api/prepare 的地址。"""
    urls = {data.get(key) for key in ("video_url", "cover_url", "music_url", "page_url", "share_url")}
    for img in data["images"]:
        urls |= {img.get("url"), img.get("live_photo_url"), img.get("preview_url")}
    urls |= {f.get("url") for f in data["formats"]}
    for asset in data.get("assets", []):
        urls |= {asset.get("url"), asset.get("cover_url")}
    urls |= {entry.get("cover_url") for entry in data.get("entries", [])}
    return {u for u in urls if u}


def _edge_urls(data: dict) -> dict[str, str]:
    """国内平台的图片 / 视频 / 音频让浏览器直接从国内边缘节点拿，不绕海外服务器（跨两次太平洋）。"""
    # 结果会被缓存 PARSE_CACHE_SECONDS，边缘签名要比缓存活得久
    ttl = config.PARSE_CACHE_SECONDS + 3600
    edges = {}
    if relay.edge_img_enabled():
        images = {data.get("cover_url")} | {img.get(key) for img in data["images"] for key in ("url", "preview_url")}
        images |= {asset.get("cover_url") for asset in data.get("assets", [])}
        images |= {asset.get("url") for asset in data.get("assets", []) if asset.get("kind") != "video"}
        edges |= {u: edge for u in images if u and (edge := relay.edge_img_url(u, ttl))}
    if relay.edge_media_enabled():
        media = {data.get("video_url"), data.get("music_url")} | {f.get("url") for f in data["formats"]}
        media |= {img.get("live_photo_url") for img in data["images"]}
        media |= {asset.get("url") for asset in data.get("assets", []) if asset.get("kind") == "video"}
        edges |= {u: edge for u in media if u and (edge := relay.edge_media_url(u, ttl))}
    return edges


def _remember_headers(info: VideoInfo, data: dict, share_url: str) -> None:
    """代理 / 下载这些地址时要带的请求头记在服务器上（见 net.remember_headers）：
    yt-dlp 给的整套（含 cookie），名单里没有的域名补平台自己的 Referer。"""
    ttl = config.PARSE_CACHE_SECONDS + 3600  # 结果会被缓存，要比缓存活得久
    page = urlparse(info.page_url or share_url)
    origin = {"Referer": f"{page.scheme}://{page.netloc}/"} if page.netloc else {}
    for url in _media_urls(data) - {data.get("page_url"), share_url}:
        if url == info.video_url and info.video_headers:
            net.remember_headers(url, info.video_headers, ttl)
        elif origin and not net.referer_for(url):
            net.remember_headers(url, origin, ttl)


def _client_data(info: VideoInfo, share_url: str) -> dict:
    data = dataclasses.asdict(info)
    for img in data["images"]:
        if not img["preview_url"]:
            del img["preview_url"]
    if not info.incomplete:
        data.pop("incomplete")
    best = best_video_format(info)
    data["download_format"] = dataclasses.asdict(best) if best else None
    data["share_url"] = signal.public_url(share_url)
    _remember_headers(info, data, share_url)
    # cookie 只留在服务器上；页面拿这些头去 /api/prepare 时 cookie 本来也会被去掉
    data["video_headers"] = {k: v for k, v in info.video_headers.items() if k.lower() != "cookie"}
    # 代理和转换只认这里签过名的地址，不做开放代理
    data["sig"] = {u: net.sign(u) for u in _media_urls(data)}
    if relay.edge_img_enabled() or relay.edge_media_enabled():
        data["edge"] = _edge_urls(data)
    return data


def _log_stage(share_url: str, reason: str, err: BaseException) -> None:
    """失败在短链、中继、接口还是浏览器：只进日志，不放进返回给页面的结果。"""
    log.warning("解析失败阶段 url=%s reason=%s %s", _log_url(share_url), reason, stages.describe(err))


def _log_url(share_url: str) -> str:
    return redact_urls(signal.public_url(share_url))


async def _extract(share_url: str) -> VideoInfo | dict:
    try:
        return await asyncio.wait_for(parse_video_share_url(share_url), PARSE_TIMEOUT)
    except asyncio.TimeoutError as err:
        _log_stage(share_url, "timeout", err)
        return _failure(504, "解析超时，请稍后再试", "timeout")
    except Exception as err:  # noqa: BLE001 - 统一归类后告诉用户
        perr = err if isinstance(err, ParseError) else classify(err)
        _log_stage(share_url, perr.reason, err)
        failure = _failure(500, str(perr), perr.reason)
        return failure | {"retry_after": perr.retry_after} if isinstance(perr, CoolingDown) else failure


def _success(info: VideoInfo, share_url: str) -> dict:
    return {"code": 200, "msg": "解析成功", "data": _client_data(info, share_url)}


async def _parse(share_url: str, on_early: EarlyResult | None = None) -> dict:
    progress.emit("extracting")
    with deferred.collect() as pending:
        try:
            info = await _extract(share_url)
        except BaseException:
            deferred.cancel(pending)
            raise
    if isinstance(info, dict):
        deferred.cancel(pending)
        return info
    if not pending:
        return _success(info, share_url)
    if on_early is not None:
        on_early(_success(info, share_url))
    await deferred.finish(pending, DEFERRED_TIMEOUT)
    return _success(info, share_url)


async def _handle_failure(result: dict, share_url: str, platform: str, ip: str) -> None:
    share_url = signal.public_url(share_url)
    # 修得好的失败才有反馈凭证：页面据此显示「反馈这个问题」
    if ticket := feedback.make_ticket(share_url, result["reason"], platform, result["msg"]):
        result["feedback"] = ticket
    msg = redact_urls(result["msg"])[:160]
    log.warning("解析失败 url=%s reason=%s msg=%s", _log_url(share_url), result["reason"], msg)
    # 日志里的链接去掉了参数，一部署也就没了：真实用户的完整失败链接另存 7 天，/stats 上看
    if stats.counted(ip):
        await asyncio.to_thread(failures.record, share_url, platform, result["reason"], result["msg"])


def _result_source(result: dict, platform: str) -> str:
    return (result.get("data") or {}).get("source") or platform


# --------------------------------------------------------------------------- 接口


@router.get("/api/parse", dependencies=SITE_AUTH)
async def api_parse(url: str, ip: str = Depends(limits.parse_limit)):
    """解析分享文本 / 链接，返回可下载的视频、图片和清晰度选项。"""
    return await _parse_request(url, ip)


def _record_parse(ip: str, result: dict, platform: str, started: float) -> None:
    stats.record(
        "parse",
        ip,
        source=_result_source(result, platform),
        ok=result["code"] == 200,
        reason=result.get("reason", ""),
        ms=(time.monotonic() - started) * 1000,
    )


async def _parse_request(url: str, ip: str, on_early: EarlyResult | None = None) -> dict:
    share_url = extract_url(url)
    if share_url is None:
        stats.record("parse", ip, ok=False, reason="unsupported")
        return _failure(400, "没有找到链接，请粘贴完整的分享内容", "unsupported")

    # 失败时没有 VideoInfo.source，不能把 YouTube 的风控全记成通用的 ytdlp。
    platform = "youtube" if is_youtube_url(share_url) else detect_source(share_url).value
    link = share_url
    if platform == "youtube":
        link = youtube_native.canonical_share(share_url)
    elif platform == "threads":
        link = threads.canonical_share(share_url)
    result = await _parse_link(link, platform, ip, on_early)
    if link != share_url and result["code"] == 200:
        # 同一视频共用抓取和缓存，分享地址与签名只回给提交它的请求。
        data = result["data"]
        return result | {"data": data | {"share_url": share_url, "sig": data["sig"] | {share_url: net.sign(share_url)}}}
    return result


async def _parse_link(share_url: str, platform: str, ip: str, on_early: EarlyResult | None) -> dict:
    if cached := cache.get(share_url):
        progress.emit("cached")
        stats.record("parse", ip, source=_result_source(cached, platform), ok=cached["code"] == 200, reason="cache")
        return cached
    # 国内平台走中继时是边缘节点去连，本机查 DNS 白花时间（见 net.is_safe_url_relayed）
    relayed = relay.enabled() and platform in CN_SOURCES
    if not (net.is_safe_url_relayed(share_url) if relayed else await is_safe_url_async(share_url)):
        stats.record("parse", ip, source=platform, ok=False, reason="unsupported")
        return _failure(400, "不支持这个地址", "unsupported")

    # 到这儿才真去平台抓：全站总量在这里扣，缓存命中和不支持的链接不占
    started = time.monotonic()
    shown = False

    def early(result: dict) -> None:
        # 耗时按用户实际等到结果计算；后台补充画质不再记一次解析。
        nonlocal shown
        shown = True
        _record_parse(ip, result, platform, started)
        on_early(result)

    result = await _shared_parse(share_url, early if on_early else None)
    if result["code"] != 200:
        await _handle_failure(result, share_url, platform, ip)
    if not shown:
        _record_parse(ip, result, platform, started)
    return result


def _stream_event(event: dict) -> str:
    return "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"


async def _stream_run(url: str, ip: str, state: progress.Progress, send) -> None:
    shown: list[dict] = []

    def early(result: dict) -> None:
        state.closed = True
        shown.append(result)
        send({"type": "result", "result": result, "pending": True})

    try:
        with progress.track(state):
            result = await _parse_request(url, ip, early)
    except HTTPException as err:
        result = _failure(err.status_code, str(err.detail), "")
    except Exception:  # noqa: BLE001 - 已开始的流不能再发送 HTTP 错误响应
        log.exception("解析状态流失败")
        result = _failure(500, "解析暂时出了点状况，请稍后再试", "parse")
    state.closed = True
    if not shown:
        send({"type": "result", "result": result})
    elif result["code"] == 200 and result["data"]["formats"] != shown[0]["data"]["formats"]:
        # 只推送真正多出来的画质；补充失败时页面保留已经展示的结果。
        send({"type": "update", "result": result})
    else:
        send({"type": "done"})


def _final_event(event: dict) -> bool:
    return event["type"] in ("update", "done") or (event["type"] == "result" and not event.get("pending"))


async def _parse_events(url: str, ip: str):
    state = progress.Progress()
    queue: asyncio.Queue = asyncio.Queue(maxsize=16)

    def send(event: dict) -> None:
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(event)

    state.subscribe(lambda event: send({"type": "progress", **event}))
    task = asyncio.create_task(_stream_run(url, ip, state, send))
    try:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), 10)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
                continue
            yield _stream_event(event)
            if _final_event(event):
                return
    finally:
        state.closed = True
        state.listeners.clear()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@router.get("/api/parse/stream", dependencies=SITE_AUTH)
async def api_parse_stream(url: str, ip: str = Depends(limits.parse_limit)):
    """阶段通知与最终结果共用一条连接；原 JSON 接口继续可用。"""
    return StreamingResponse(
        _parse_events(url, ip),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Content-Encoding": "identity",
            "X-Accel-Buffering": "no",
        },
    )


class FeedbackRequest(BaseModel):
    ticket: str = Field(max_length=4000)
    email: str = Field(default="", max_length=254)


@router.post("/api/feedback", dependencies=SITE_AUTH)
async def api_feedback(req: FeedbackRequest, ip: str = Depends(limits.feedback_limit)):
    """解析失败后用户点「反馈这个问题」：凭证证明这条链接确实在我们这儿失败过；邮箱选填，加密存本机。"""
    if not feedback.enabled():
        raise HTTPException(404, "Not Found")
    ticket = feedback.read_ticket(req.ticket)
    if ticket is None:
        raise HTTPException(400, "反馈凭证无效或已过期，重新解析一次再反馈")
    email = req.email.strip()
    if email and not feedback.valid_email(email):
        raise HTTPException(400, "邮箱格式不对")
    duplicate = await asyncio.to_thread(feedback.add_report, ticket, email, stats.hash_ip(ip))
    return {"ok": True, "duplicate": duplicate, "email": bool(email)}


class ParseRequest(BaseModel):
    url: str = Field(max_length=8000)


@router.post("/api/parse", dependencies=SITE_AUTH)
async def api_parse_post(req: ParseRequest, ip: str = Depends(limits.parse_limit)):
    return await api_parse(req.url, ip)


@router.post("/api/parse/stream", dependencies=SITE_AUTH)
async def api_parse_stream_post(req: ParseRequest, ip: str = Depends(limits.parse_limit)):
    return await api_parse_stream(req.url, ip)
