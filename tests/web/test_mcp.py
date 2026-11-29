from importlib import import_module
from time import monotonic, sleep
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from qiuyuantu.convert import config, store, tasks
from qiuyuantu.parser.base import FormatInfo, ImgInfo, VideoInfo
from qiuyuantu.web import parse

PAGE = "https://example.com/mcp-sample"
VIDEO = "https://example.com/mcp-sample.mp4"
IMAGE = "https://example.com/mcp-sample.jpg"
SHARE = f"这是一段分享文字 {PAGE}"
HEADERS = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}


@pytest.fixture
def client(monkeypatch, tmp_path):
    async def extract(url):
        assert url == PAGE
        return VideoInfo(
            title="样片",
            video_url=VIDEO,
            cover_url=IMAGE,
            images=[ImgInfo(url=IMAGE)],
            page_url=PAGE,
            formats=[FormatInfo(label="1080p", format_spec="137+140", height=1080)],
        )

    async def safe(_url):
        return True

    web_app = import_module("qiuyuantu.web.app")
    monkeypatch.setenv("PARSE_VIDEO_MCP", "1")
    monkeypatch.setattr(web_app, "_background_jobs", lambda: [])
    monkeypatch.setattr(parse, "cache", parse.ParseCache())
    monkeypatch.setattr(parse, "parse_video_share_url", extract)
    monkeypatch.setattr(parse, "is_safe_url_async", safe)
    monkeypatch.setattr(web_app.media, "is_safe_url_async", safe)
    monkeypatch.setattr(config, "SOURCES_DIR", tmp_path / "sources")
    monkeypatch.setattr(config, "OUTPUTS_DIR", tmp_path / "outputs")
    monkeypatch.setattr(store, "_sources", {})
    with TestClient(web_app.create_app(), base_url="http://127.0.0.1:8000") as client:
        yield client


def rpc(client, method, **params):
    response = client.post(
        "/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    )
    assert response.status_code == 200, response.text
    return response.json()["result"]


def call(client, name, **arguments):
    result = rpc(client, "tools/call", name=name, arguments=arguments)
    assert not result["isError"], result
    return result["structuredContent"]


def wait_for_job(client, job):
    deadline = monotonic() + 3
    while job["status"] != "done" and monotonic() < deadline:
        sleep(0.01)
        job = call(client, "get_media_job", job_ref=job["job_ref"])
    assert job["status"] == "done", job
    assert job["progress"] == 1
    return job


def test_mcp_parse_and_download_selected_format(client, monkeypatch):
    async def download(job, *, page_url, format_spec, title, ext):
        assert (page_url, format_spec, title, ext) == (PAGE, "137+140", "样片", "mp4")
        file = config.OUTPUTS_DIR / "merged.mp4"
        file.write_bytes(b"merged media file")
        job.result_path = str(file)
        job.filename = "merged.mp4"

    monkeypatch.setattr(tasks, "download_for_user", download)
    tools = rpc(client, "tools/list")["tools"]
    assert {tool["name"] for tool in tools} == {
        "parse_share_link",
        "download_format",
        "prepare_video",
        "create_gif",
        "get_media_job",
    }
    error = rpc(client, "tools/call", name="parse_share_link", arguments={"share_text": "没有链接"})
    assert error["isError"]
    assert error["structuredContent"] == {
        "code": 400,
        "reason": "unsupported",
        "message": "没有找到链接，请粘贴完整的分享内容",
    }
    parsed = call(client, "parse_share_link", share_text=SHARE)
    assert parsed["title"] == "样片"
    assert parse_qs(urlsplit(parsed["images"][0]).query)["url"] == [IMAGE]
    merged, direct = parsed["formats"]
    assert merged["requires_server_download"] and merged["label"] == "1080p"
    assert parse_qs(urlsplit(direct["download_url"]).query)["url"] == [VIDEO]
    completed = wait_for_job(client, call(client, "download_format", share_text=SHARE, format_number=merged["number"]))
    assert client.get(completed["download_url"]).content == b"merged media file"


def test_mcp_gif_uses_prepared_video_and_returns_a_file(client, monkeypatch):
    async def prepare(job, *, source_id, **kwargs):
        assert kwargs["page_url"] == PAGE
        file = config.SOURCES_DIR / "prepared.mp4"
        file.write_bytes(b"prepared video")
        source = store.put(store.Source(source_id, str(file), duration=8))
        job.extra = source.view()

    async def convert(job, *, src, fmt, opts):
        assert (src.duration, fmt, opts.start, opts.end) == (8, "gif", 2, 5)
        file = config.OUTPUTS_DIR / "clip.gif"
        file.write_bytes(b"GIF89a")
        job.result_path = str(file)
        job.filename = "clip.gif"

    monkeypatch.setattr(tasks, "fetch_source", prepare)
    monkeypatch.setattr(tasks, "convert", convert)
    prepared = wait_for_job(client, call(client, "prepare_video", share_text=SHARE))
    assert prepared["duration_seconds"] == 8
    options = {"source_ref": prepared["source_ref"], "start_seconds": 2, "end_seconds": 5}
    error = rpc(client, "tools/call", name="create_gif", arguments={**options, "end_seconds": 9})
    assert error["isError"] and "超过视频时长" in error["structuredContent"]["message"]
    clip = wait_for_job(client, call(client, "create_gif", **options))
    response = client.get(clip["download_url"])
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "image/gif"
    assert response.headers["Content-Disposition"] == 'attachment; filename="clip.gif"'
    assert response.content == b"GIF89a"
