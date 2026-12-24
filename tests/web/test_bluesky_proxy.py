"""Bluesky 作者可以自建数据服务器：转发它的文件时只让图片和视频在页面里显示。"""

import httpx
import pytest
from fastapi.testclient import TestClient

from qiuyuantu import web
from qiuyuantu.convert import net
from qiuyuantu.web import proxy

URL = "https://pds.example/xrpc/com.atproto.sync.getBlob?did=did%3Aweb%3Aevil.example&cid=bafkreiaaaaaaaaaaaaaaaaaaaa"


class Body(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"data"


@pytest.mark.parametrize(
    ("sent", "received"),
    [
        ("image/png", "image/png"),
        ("video/mp4", "video/mp4"),
        ("text/html; charset=utf-8", "application/octet-stream"),
        ("image/svg+xml", "application/octet-stream"),
        ("", "application/octet-stream"),
    ],
)
def test_untrusted_blob_types_never_become_pages(monkeypatch, sent, received):
    async def safe(url):
        return True

    async def upstream(url, headers):
        return httpx.Response(200, headers={"content-type": sent} if sent else {}, stream=Body())

    monkeypatch.setattr(proxy, "is_safe_url_async", safe)
    monkeypatch.setattr(proxy, "_open_upstream", upstream)
    reply = TestClient(web.app).get("/api/proxy", params={"url": URL, "sig": net.sign(URL)})
    assert reply.status_code == 200 and reply.headers["content-type"] == received
    assert reply.headers["content-security-policy"].startswith("sandbox;")
    assert reply.headers["x-content-type-options"] == "nosniff"
    assert ("content-disposition" in reply.headers) == (received == "application/octet-stream")
