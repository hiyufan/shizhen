"""诚品商品相册、详情和内嵌视频。"""

import httpx
import pytest

from qiuyuantu import parser
from qiuyuantu.parser import base, eslite
from qiuyuantu.parser.errors import ParseError

GUID = "10042234912683269014001"
PAGE = f"https://www.eslite.com/product/{GUID}"
CDN = "https://s.eslite.com/b2b/"


async def test_product_originals_in_order_and_distinct_description_media(monkeypatch):
    product = {
        "product_guid": GUID,
        "name": "2027朱朱臺灣媽祖曆",
        "photos": [
            {"position": 2, "large_path": CDN + "second.jpg", "small_path": CDN + "thumb.jpg"},
            {"position": 1, "original_path": CDN + "cover.jpg", "large_path": CDN + "900.jpg"},
            {"position": 3, "original_path": CDN + "hidden.jpg", "is_active": False},
        ],
        "descriptions": [
            {
                "description": f'<img src="{CDN}copy.jpg"><img src="{CDN}extra.jpg"><img src="https://example.org/pixel">'
                '<iframe src="https://www.youtube.com/embed/rxzII9-NC8Q?si=one"></iframe>'
                '<iframe src="https://www.youtube.com/embed/rxzII9-NC8Q?si=two"></iframe>'
            }
        ],
    }
    probed = []

    def reply(request):
        if request.method == "GET":
            assert str(request.url) == f"https://athena.eslite.com/api/v1/products/{GUID}"
            return httpx.Response(200, json=product)
        assert request.method == "HEAD" and request.url.host == "s.eslite.com"
        name = request.url.path.split("/")[-1]
        probed.append(name)
        if name == "extra.jpg":
            raise httpx.ReadTimeout("slow")
        return httpx.Response(200, headers={"etag": '"cover"' if name in ("cover.jpg", "copy.jpg") else '"second"'})

    def client(**kw):
        return httpx.AsyncClient(transport=httpx.MockTransport(reply), **kw)

    monkeypatch.setattr(base, "create_async_client", client)
    monkeypatch.setattr(eslite, "create_async_client", client)
    info = await parser.parse_video_share_url(PAGE + "/?utm_source=share")
    assert (info.source, info.page_url, info.title) == ("eslite", PAGE, product["name"])
    assert info.cover_url == CDN + "cover.jpg"
    assert [img.url for img in info.images] == [CDN + name for name in ("cover.jpg", "second.jpg", "extra.jpg")]
    assert sorted(probed) == ["copy.jpg", "cover.jpg", "extra.jpg", "second.jpg"]
    assert [entry.url for entry in info.entries] == ["https://www.youtube.com/watch?v=rxzII9-NC8Q"]
    assert not info.video_url


@pytest.mark.parametrize("count", [1, 2])
async def test_direct_product_videos(monkeypatch, count):
    urls = [f"{CDN}{n}.mp4" for n in range(count)]

    async def product(*args, **kwargs):
        html = "".join(f'<video src="{url}"></video>' for url in urls)
        return {"product_guid": GUID, "descriptions": [{"description": html}]}

    monkeypatch.setattr(eslite.Eslite, "get_json", product)
    info = await eslite.Eslite().parse_share_url(PAGE)
    assert ([info.video_url] if count == 1 else [asset.url for asset in info.assets]) == urls


@pytest.mark.parametrize(
    "url", ["https://www.eslite.com/category/123", PAGE + "/extra", "https://other.eslite.com/product/123"]
)
async def test_only_single_product_urls(url):
    with pytest.raises(ParseError) as caught:
        await eslite.Eslite().parse_share_url(url)
    assert caught.value.reason == "unsupported"
