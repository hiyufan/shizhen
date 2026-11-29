"""供 MCP 客户端使用的媒体解析、下载与 GIF 工具。"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Annotated
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent
from pydantic import Field
from starlette.types import Receive, Scope, Send

from .. import seo
from ..convert import config, net
from ..parser.quality import short_side
from . import download_host, limits, media, parse
from .auth import SITE_AUTH

ShareText = Annotated[str, Field(max_length=8000, description="原始分享文字或 URL")]
Seconds = Annotated[float, Field(ge=0, allow_inf_nan=False)]


def _result(data: dict, *, error: bool = False) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(data, ensure_ascii=False))],
        structuredContent=data,
        isError=error,
    )


def _error(message: str, reason: str, code: int) -> CallToolResult:
    return _result({"message": message, "reason": reason, "code": code}, error=True)


def _http_error(exc: HTTPException) -> CallToolResult:
    return _error(exc.detail, "request_failed", exc.status_code)


async def _parse(text: str, ip: str) -> dict:
    limits.parse_limit.hit(ip)
    return await parse.api_parse_post(parse.ParseRequest(url=text), ip)


def _parse_error(parsed: dict) -> CallToolResult:
    return _error(parsed["msg"], parsed["reason"], parsed["code"])


def _download_url(request: Request, path: str) -> str:
    return download_host.ORIGIN + path if download_host.ORIGIN else seo.absolute(str(request.base_url), path)


def _media_url(request: Request, data: dict, url: str) -> str:
    query = urlencode({"url": url, "sig": data["sig"][url], "download": 1})
    return _download_url(request, "/api/proxy?" + query)


def _formats(data: dict) -> list[dict]:
    formats = [*data["formats"]]
    if data["download_format"]:
        formats.insert(0, data["download_format"])
    if data["video_url"] and data["video_ext"] != "m3u8":
        width, height = data["width"], data["height"]
        size = short_side(width, height)
        formats.append(
            {
                "url": data["video_url"],
                "ext": data["video_ext"],
                "label": f"{size}p" if size else "视频",
                "width": width,
                "height": height,
                "format_spec": "",
            }
        )
    unique = {}
    for fmt in formats:
        if key := fmt["url"] or fmt["format_spec"]:
            unique.setdefault(key, fmt)
    return list(unique.values())


def _format_view(request: Request, data: dict, fmt: dict, number: int) -> dict:
    return {
        "number": number,
        "label": fmt["label"] or fmt["ext"],
        "ext": fmt["ext"],
        "width": fmt["width"],
        "height": fmt["height"],
        "download_url": _media_url(request, data, fmt["url"]) if fmt["url"] else None,
        "requires_server_download": not fmt["url"],
    }


def _parse_view(request: Request, data: dict) -> dict:
    cover = data["cover_url"]
    return {
        "title": data["title"],
        "platform": data["source"],
        "content_kind": data["content_kind"],
        "duration_seconds": data["duration"] or None,
        "cover_download_url": _media_url(request, data, cover) if cover else None,
        "images": [_media_url(request, data, img["url"]) for img in data["images"] if img["url"]],
        "formats": [_format_view(request, data, fmt, n) for n, fmt in enumerate(_formats(data), 1)],
        "audio_download_url": _media_url(request, data, data["music_url"]) if data["music_url"] else None,
        "assets": [
            {
                "label": item["label"],
                "kind": item["kind"],
                "ext": item["ext"],
                "download_url": _media_url(request, data, item["url"]),
            }
            for item in data["assets"]
            if item["url"]
        ],
        "notice": data["notice"],
    }


def _prepare_request(data: dict) -> media.PrepareRequest:
    best = data["download_format"] or {}
    video = best.get("url") or data["video_url"]
    if data["content_kind"] != "media" or not (video or best.get("format_spec")):
        raise HTTPException(400, "这个分享链接里没有可转换的视频")
    if best.get("format_spec") or (not best and data["video_ext"] == "m3u8") or data["source"] == "hoyoplay":
        page = data["page_url"] or data["share_url"]
        return media.PrepareRequest(
            page_url=page, format_spec=best.get("format_spec", ""), title=data["title"], sig=data["sig"][page]
        )
    return media.PrepareRequest(url=video, title=data["title"], sig=data["sig"][video])


def _reference(kind: str, ident: str) -> str:
    return f"{ident}.{net.sign(f'mcp:{kind}:{ident}')}"


def _read_reference(kind: str, reference: str) -> str:
    ident, _, signature = reference.partition(".")
    if not net.verify(f"mcp:{kind}:{ident}", signature):
        raise HTTPException(404, "编号无效，请使用工具返回的完整编号")
    return ident


def _source_view(source: dict) -> dict:
    return {"source_ref": _reference("source", source["id"]), "duration_seconds": source["duration"]}


def _job_view(request: Request, job: dict) -> dict:
    status = job["status"]
    result = {
        "job_ref": _reference("job", job["id"]),
        "status": status,
        "progress": job["progress"],
        "message": job["error"] or job["message"],
    }
    if status == "done":
        if job["type"] == "prepare":
            result.update(_source_view(job["extra"]))
        elif job["filesize"] is not None:
            result.update(
                filename=job["filename"],
                filesize=job["filesize"],
                download_url=_download_url(request, f"/api/jobs/{job['id']}/file"),
            )
        else:
            raise HTTPException(404, "任务文件已过期，请重新提交")
    return result


def _gif_request(source_ref: str, start_seconds: float, end_seconds: float) -> media.ConvertRequest:
    source_id = _read_reference("source", source_ref)
    duration = media._source_or_404(source_id).duration
    if end_seconds > round(duration, 3):
        raise HTTPException(400, f"结束时间超过视频时长（{duration:.3f} 秒）")
    if not 0.1 <= round(end_seconds - start_seconds, 9) <= config.GIF_MAX_SECONDS:
        raise HTTPException(400, f"GIF 片段时长须在 0.1 至 {config.GIF_MAX_SECONDS:g} 秒之间")
    return media.ConvertRequest(source_id=source_id, format="gif", start=start_seconds, end=end_seconds)


async def parse_share_link(share_text: ShareText, ctx: Context) -> CallToolResult:
    """解析分享文字或链接，返回标题、原图下载链接、素材与可选清晰度。"""
    request = ctx.request_context.request
    try:
        parsed = await _parse(share_text, limits.client_ip(request))
    except HTTPException as exc:
        return _http_error(exc)
    return _result(_parse_view(request, parsed["data"])) if parsed["code"] == 200 else _parse_error(parsed)


async def download_format(
    share_text: ShareText, format_number: Annotated[int, Field(ge=1)], ctx: Context
) -> CallToolResult:
    """下载 parse_share_link 返回的编号对应的格式。需要服务端下载时，使用 get_media_job 获取下载链接。"""
    request = ctx.request_context.request
    ip = limits.client_ip(request)
    try:
        parsed = await _parse(share_text, ip)
        if parsed["code"] != 200:
            return _parse_error(parsed)
        data = parsed["data"]
        formats = _formats(data)
        if format_number > len(formats):
            return _error("找不到这个格式编号，请重新解析并选择", "format_not_found", 404)
        fmt = formats[format_number - 1]
        if fmt["url"]:
            return _result(_format_view(request, data, fmt, format_number))
        limits.job_limit.hit(ip)
        page = data["page_url"] or data["share_url"]
        job = await media.api_download(
            media.DownloadRequest(
                page_url=page,
                format_spec=fmt["format_spec"],
                title=data["title"],
                ext=fmt["ext"],
                sig=data["sig"][page],
            ),
            ip,
        )
    except HTTPException as exc:
        return _http_error(exc)
    return _result(_job_view(request, job))


async def prepare_video(share_text: ShareText, ctx: Context) -> CallToolResult:
    """为 GIF 转换准备分享链接中的视频。若返回 job_ref，用 get_media_job 等待 source_ref 与视频时长。"""
    request = ctx.request_context.request
    ip = limits.client_ip(request)
    try:
        parsed = await _parse(share_text, ip)
        if parsed["code"] != 200:
            return _parse_error(parsed)
        limits.job_limit.hit(ip)
        prepared = await media.api_prepare(_prepare_request(parsed["data"]), ip)
    except HTTPException as exc:
        return _http_error(exc)
    if prepared["ready"]:
        return _result({"status": "done", **_source_view(prepared["source"])})
    return _result(_job_view(request, prepared["job"]))


async def create_gif(source_ref: str, start_seconds: Seconds, end_seconds: Seconds, ctx: Context) -> CallToolResult:
    """用 prepare_video 拿到的 source_ref 将指定秒数区间转成 GIF。提交后每隔几秒用 get_media_job 查进度。"""
    request = ctx.request_context.request
    ip = limits.client_ip(request)
    try:
        req = _gif_request(source_ref, start_seconds, end_seconds)
        limits.job_limit.hit(ip)
        job = await media.api_convert(req, ip)
    except HTTPException as exc:
        return _http_error(exc)
    return _result(_job_view(request, job))


async def get_media_job(job_ref: str, ctx: Context) -> CallToolResult:
    """查准备、下载或 GIF 任务的状态与进度（0 到 1）。完成后拿 source_ref 或 download_url，失败时停止查询。"""
    request = ctx.request_context.request
    try:
        limits.proxy_limit.hit(limits.client_ip(request))
        job = await media.api_job(_read_reference("job", job_ref))
        return _result(_job_view(request, job), error=job["status"] == "error")
    except HTTPException as exc:
        return _http_error(exc)


@asynccontextmanager
async def _lifespan(_: FastAPI):
    security = (
        TransportSecuritySettings(allowed_hosts=[urlsplit(seo.SITE_URL).netloc], allowed_origins=[seo.SITE_URL])
        if seo.SITE_URL
        else None
    )
    server = FastMCP(
        "求原图",
        instructions="解析分享链接、下载媒体、截取视频转 GIF。用 get_media_job 查询任务，完成后把下载链接交给用户。",
        log_level="WARNING",  # SDK 会配置 root logger；保留默认级别，避免 httpx 记录带参数的上游 URL。
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=security,
    )
    for tool in (parse_share_link, download_format, prepare_video, create_gif, get_media_job):
        server.add_tool(tool)
    asgi_app = server.streamable_http_app()
    async with server.session_manager.run():
        yield {"mcp_http_app": asgi_app}


router = APIRouter(dependencies=SITE_AUTH, lifespan=_lifespan)


class MCPResponse(Response):
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await scope["state"]["mcp_http_app"](scope, receive, send)


@router.api_route("/mcp", methods=["GET", "POST", "DELETE"], include_in_schema=False)
async def handle_mcp() -> Response:
    return MCPResponse()
