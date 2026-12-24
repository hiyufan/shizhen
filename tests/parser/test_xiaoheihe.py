"""小黑盒：读网页静态正文里的图片并还原成原图地址，没有静态正文时说明取不到。不碰网络。"""

import asyncio

import httpx
import pytest

from qiuyuantu.parser import VideoSource, detect_source, parse_video_share_url, xiaoheihe
from qiuyuantu.parser import base as parser_base
from qiuyuantu.parser.errors import ParseError

POST = "596c71f845b6"
PAGE = f"https://www.xiaoheihe.cn/app/bbs/link/{POST}"
CDN = "https://imgheybox1.max-c.com/bbs/2026/06/02"
RESIZE = "?imageMogr2/auto-orient/ignore-error/1/format/jpg/thumbnail/850x1450%3E"


def article(body, title="<h1>好帅的画面 &amp; 截图</h1>"):
    return (
        '<html><img src="https://imgheybox1.max-c.com/logo.png"><article id="post-static" data-post-id="1">'
        f'{title}<p>某&amp;作者</p><time datetime="2026-06-02T15:43:44Z">2026-06-02</time>{body}</article>'
        '<div id="app"></div></html>'
    )


def img(src):
    return f'<p>说明</p><img src="{src}" alt="a.png" loading="lazy">'


@pytest.fixture
def page(monkeypatch):
    calls = []

    def install(text):
        class Client:
            def __init__(self, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return None

            async def request(self, method, url, *, headers):
                calls.append((url, headers))
                return httpx.Response(200, text=text, request=httpx.Request(method, url))

        monkeypatch.setattr(parser_base, "create_async_client", Client)
        return calls

    return install


def parse(url=PAGE):
    return asyncio.run(parse_video_share_url(url))


@pytest.mark.parametrize(
    ("url", "ident"),
    [
        (PAGE, POST),
        (PAGE + "/?h_src=secret", POST),
        ("https://www.xiaoheihe.cn/app/bbs/link/182620889", "182620889"),
        (f"https://api.xiaoheihe.cn/v3/bbs/app/api/web/share?h_camp=link&link_id={POST}", POST),
        (f"https://www.xiaoheihe.cn/bbs/post_share?link_id={POST}", POST),
        ("https://www.xiaoheihe.cn/bbs/post_share?link_id=../x", ""),
        ("https://www.xiaoheihe.cn/app/bbs/home", ""),
        ("https://www.xiaoheihe.cn/app/topic/game/pc/730", ""),
    ],
)
def test_post_links(url, ident):
    assert detect_source(url) == VideoSource.XiaoHeiHe
    assert xiaoheihe.post_id(url) == ident


def test_images_become_originals_in_post_order(page):
    calls = page(
        article(
            img(f"{CDN}/aa/thumb.png{RESIZE}")
            + img(f"{CDN}/bb.gif?imageMogr2/thumbnail/850x1450%3E")
            + img(f"{CDN}/aa/thumb.png{RESIZE}")
            + img("https://other.example/x.png")
        )
    )
    info = parse(f"https://api.xiaoheihe.cn/v3/bbs/app/api/web/share?link_id={POST}&h_src=secret")
    assert [i.url for i in info.images] == [f"{CDN}/aa.png", f"{CDN}/bb.gif"]
    assert info.images[0].preview_url == f"{CDN}/aa/thumb.png{RESIZE}" and info.cover_url == f"{CDN}/aa.png"
    assert (info.source, info.title, info.author.name) == ("xiaoheihe", "好帅的画面 & 截图", "某&作者")
    # 直接请求电脑版帖子页，不带分享参数；手机 UA 会被带到没有正文的页面
    url, headers = calls[0]
    assert len(calls) == 1 and url == info.page_url == PAGE
    assert "Windows" in headers["User-Agent"] and set(headers) == {"User-Agent"}


def test_post_without_a_title_still_works(page):
    page(article(img(f"{CDN}/aa/thumb.jpeg{RESIZE}"), title=""))
    info = parse()
    assert info.title == "" and info.author.name == "某&作者" and info.images[0].url == f"{CDN}/aa.jpeg"


@pytest.mark.parametrize(
    ("text", "reason", "words"),
    [
        ('<html><title>小黑盒</title><div id="app"></div></html>', "restricted", "没有公开这个帖子"),
        (article("<p>纯文字</p>"), "empty", "没有图片"),
    ],
)
def test_unavailable_posts_explain_why(page, text, reason, words):
    page(text)
    with pytest.raises(ParseError) as caught:
        parse()
    assert caught.value.reason == reason and words in str(caught.value)


def test_other_pages_are_rejected_without_a_request(page):
    calls = page("")
    with pytest.raises(ParseError) as caught:
        parse("https://www.xiaoheihe.cn/app/bbs/home")
    assert caught.value.reason == "unsupported" and not calls
