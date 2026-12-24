"""百度贴吧：App 帖子接口的 protobuf 请求与响应，只取楼主的图片和视频。不碰网络。"""

import asyncio

import httpx
import pytest

from qiuyuantu.parser import VideoSource, detect_source, parse_video_share_url, tieba
from qiuyuantu.parser import base as parser_base
from qiuyuantu.parser.base import FormatInfo
from qiuyuantu.parser.errors import ParseError
from qiuyuantu.protobuf import encode, fields

THREAD = "9691419037"
PIC = "https://tiebapic.baidu.com/forum/{0}/{1}.jpg?tbpicau=2027-01-04-05_{0}"


def text(value):
    return encode([(2, value)])  # type 为 0 时响应里不带该字段


def image(name, *, kind=3, origin=True):
    items = [(1, kind), (8, PIC.format("w720", name)), (9, PIC.format("w1920", name))]
    return encode(items + ([(25, PIC.format("item", name))] if origin else []))


def video(name):
    return encode(
        [
            (1, 5),
            (3, f"http://tb-video.bdstatic.com/{name}.mp4?tbau=1"),
            (4, PIC.format("cover", name)),
            (13, 170),
            (18, 1920),
            (19, 1080),
        ]
    )


def reply(*floors, total=1, title="壁纸分享"):
    author = encode([(2, 42), (3, "login_name"), (4, "楼主昵称")])
    posts = [(6, encode([(3, n), *((5, content) for content in floor)])) for n, floor in enumerate(floors, 1)]
    data = encode([(3, encode([(5, total)])), *posts, (8, encode([(3, title), (18, author)]))])
    return encode([(1, encode([(1, 0)])), (2, data)])


@pytest.fixture
def api(monkeypatch):
    """pages：页码 -> 响应正文；返回每次请求解出来的 (参数, 请求头)。"""
    calls = []

    def install(pages):
        class Client:
            def __init__(self, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return None

            async def request(self, method, url, *, headers, files):
                assert (method, url) == ("POST", tieba.API)
                params = dict(fields(dict(fields(files["data"][1]))[1]))
                calls.append((params, headers))
                return httpx.Response(200, content=pages[params[18]], request=httpx.Request(method, url))

        monkeypatch.setattr(parser_base, "create_async_client", Client)
        return calls

    return install


def parse(url=f"https://tieba.baidu.com/p/{THREAD}"):
    return asyncio.run(parse_video_share_url(url))


@pytest.mark.parametrize(
    ("url", "ident"),
    [
        (f"https://tieba.baidu.com/p/{THREAD}", THREAD),
        (f"https://tieba.baidu.com/p/{THREAD}?share=9105&fr=share&pid=1", THREAD),
        (f"http://c.tieba.baidu.com/p/{THREAD}/", THREAD),
        (f"https://tieba.baidu.com/f?kz={THREAD}", THREAD),
        ("https://tieba.baidu.com/f?kw=steam", ""),
        ("https://tieba.baidu.com/home/main?un=x", ""),
        ("https://tieba.baidu.com/p/12a", ""),
    ],
)
def test_thread_links(url, ident):
    assert detect_source(url) == VideoSource.TieBa
    assert tieba.thread_id(url) == ident


def test_images_keep_floor_order_and_prefer_the_original(api):
    calls = api(
        {1: reply([text("说明"), image("a"), encode([(1, 2), (2, "表情")])], [image("b", kind=20), image("a")])}
    )
    info = parse(f"https://tieba.baidu.com/p/{THREAD}?fr=share")
    assert [i.url for i in info.images] == [PIC.format("item", "a"), PIC.format("item", "b")]
    assert info.images[0].preview_url == PIC.format("w720", "a") and info.cover_url == info.images[0].url
    assert (info.source, info.title, info.author.name, info.author.uid) == ("tieba", "壁纸分享", "楼主昵称", "42")
    assert info.page_url == f"https://tieba.baidu.com/p/{THREAD}" and not info.notice and not info.video_url
    params, headers = calls[0]
    # 只看楼主、第一页；不带任何账号字段
    assert (params[4], params[5], params[18]) == (int(THREAD), 1, 1) and set(params) == {4, 5, 13, 18, 25}
    assert set(dict(fields(params[25]))) == {1, 2} and headers["x_bd_data_type"] == "protobuf"
    assert not {"cookie", "authorization"} & {key.lower() for key in headers}


def test_image_without_an_original_falls_back_to_the_large_one(api):
    api({1: reply([image("a", origin=False)])})
    assert [i.url for i in parse().images] == [PIC.format("w1920", "a")]


@pytest.mark.parametrize("probed", [True, False])
def test_single_video_uses_https_and_reports_the_real_size(api, monkeypatch, probed):
    async def probe(url, *args, **kw):
        assert url.startswith("https://tb-video.bdstatic.com/v1.mp4")
        return FormatInfo(width=854, height=426, fps=25, codec="H.264") if probed else None

    monkeypatch.setattr(tieba.mp4_probe, "probe", probe)
    api({1: reply([video("v1"), image("a")])})
    info = parse()
    assert info.video_url == "https://tb-video.bdstatic.com/v1.mp4?tbau=1" and info.cover_url == PIC.format(
        "cover", "v1"
    )
    # 接口标的 1920×1080 是上传时的尺寸，读不到文件就不标清晰度
    assert (info.duration, info.width, info.height) == ((170, 854, 426) if probed else (170, 0, 0))
    assert len(info.images) == 1 and not info.assets


def test_several_videos_are_listed_separately(api):
    api({1: reply([video("v1")], [video("v2")])})
    info = parse()
    assert not info.video_url and [(a.kind, a.url.split("/")[-1]) for a in info.assets] == [
        ("video", "v1.mp4?tbau=1"),
        ("video", "v2.mp4?tbau=1"),
    ]


@pytest.mark.parametrize(("total", "requested", "limited"), [(2, [1, 2], False), (9, [1, 2, 3], True)])
def test_long_threads_read_a_bounded_number_of_pages(api, total, requested, limited):
    calls = api({n: reply([image(f"p{n}")], total=total) for n in range(1, 10)})
    info = parse()
    assert sorted(params[18] for params, _ in calls) == requested
    assert [i.url for i in info.images] == [PIC.format("item", f"p{n}") for n in requested]
    assert (info.notice == tieba.LONG_THREAD) is limited
    assert str(tieba.PAGE_SIZE * tieba.MAX_PAGES) in tieba.LONG_THREAD


@pytest.mark.parametrize(
    ("body", "reason", "words"),
    [
        (encode([(1, encode([(1, 4), (2, "贴子可能已被删除")]))]), "deleted", "已被删除"),
        (encode([(1, encode([(1, 110), (2, "未知")]))]), "parse", "110 未知"),
        (reply([text("纯文字")]), "empty", "没有在这个帖子里发图片"),
        (b"<html>", "parse", "读不出来"),
    ],
)
def test_failures_explain_why(api, body, reason, words):
    api({1: body})
    with pytest.raises(ParseError) as caught:
        parse()
    assert caught.value.reason == reason and words in str(caught.value)


def test_forum_pages_are_rejected_without_a_request(api):
    calls = api({})
    with pytest.raises(ParseError) as caught:
        parse("https://tieba.baidu.com/f?kw=steam")
    assert caught.value.reason == "unsupported" and "单个帖子" in str(caught.value) and not calls


def test_slow_probe_does_not_hold_back_the_video(api, monkeypatch):
    async def probe(url):
        await asyncio.sleep(5)

    monkeypatch.setattr(tieba.mp4_probe, "probe", probe)
    monkeypatch.setattr(tieba, "PROBE_SECONDS", 0.01)
    api({1: reply([video("v1")])})
    info = parse()
    assert info.video_url and not info.height
