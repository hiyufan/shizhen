"""小红书解析：笔记数据、接口重试、链接签名与笔记删除判定。"""

import asyncio
import json
import logging
from types import SimpleNamespace

import httpx
import pytest

from qiuyuantu.parser import deferred, redbook
from qiuyuantu.parser.base import FormatInfo
from qiuyuantu.parser.errors import ParseError, classify
from qiuyuantu.parser.quality import best_video_format
from qiuyuantu.parser.redbook import RedBook


def _h264(w, h, url, **kw):
    return {"width": w, "height": h, "masterUrl": url, **kw}


VIDEO_NOTE = {
    "title": "",
    "desc": "视频笔记" * 20,
    "user": {"userId": "u1", "nickname": "作者", "avatar": "a.jpg"},
    "imageList": [{"urlDefault": "http://sns-webpic-qc.xhscdn.com/2024/abc/cover!nd_dft"}],
    "video": {
        "capa": {"duration": 33},
        "media": {
            "stream": {
                "h264": [
                    _h264(720, 1280, "v720", size=10, videoBitrate=1),
                    _h264(1080, 1920, "v1080a", duration=12000, videoBitrate=1),
                    _h264(1080, 1920, "v1080b", duration=12000, videoBitrate=9),
                    _h264(720, 1280, "v720dup"),
                    {"width": 1, "height": 1},
                ],
                "h265": [{"width": 1080, "height": 1920}, _h264(1080, 1920, "v265", size=7)],
            }
        },
    },
}

IMAGE_NOTE = {
    "title": "图文",
    "user": {"userId": "u2", "nickName": "昵称"},
    "imageList": [
        {"urlDefault": "http://sns-webpic-qc.xhscdn.com/2024/abc/notes_pre_post/tok1!nd_dft_wlteh_jpg_3"},
        {
            "fileId": "fid2",
            "urlDefault": "http://x/y/z",
            "livePhoto": True,
            "stream": {"h264": [{"masterUrl": "live2"}]},
        },
        {"urlDefault": "http://a/b"},
        {"livePhoto": True},
    ],
}


def _build(data, key="urlDefault", nick="nickname"):
    return asyncio.run(RedBook()._build(data, image_url_key=key, nick_key=nick))


def test_video_note_picks_largest_h264_and_lists_other_tracks():
    info = _build(VIDEO_NOTE)
    assert info.video_url == "v1080b"
    assert (info.width, info.height, info.duration) == (1080, 1920, 12.0)
    assert [(f.label, f.url, f.codec) for f in info.formats] == [("720p", "v720", ""), ("1080p H.265", "v265", "H.265")]
    assert info.images == []
    assert info.cover_url == "https://ci.xiaohongshu.com/cover?imageMogr2/format/jpg"
    assert info.title == ("视频笔记" * 20)[:60]
    assert (info.author.uid, info.author.name, info.author.avatar) == ("u1", "作者", "a.jpg")


def test_image_note_uses_original_images_and_live_photos():
    info = _build(IMAGE_NOTE, key="url", nick="nickName")
    assert info.video_url == "" and info.formats == []
    assert [(i.url, i.live_photo_url) for i in info.images] == [
        ("https://ci.xiaohongshu.com/notes_pre_post/tok1", ""),
        ("https://ci.xiaohongshu.com/fid2", "live2"),
        ("http://a/b", ""),
    ]
    assert [i.preview_url for i in info.images] == [
        "https://ci.xiaohongshu.com/notes_pre_post/tok1?imageMogr2/format/jpg",
        "https://ci.xiaohongshu.com/fid2?imageMogr2/format/jpg",
        "",
    ]
    assert info.cover_url == info.images[0].preview_url
    assert info.author.name == "昵称"


def test_video_duration_falls_back_to_capa():
    data = {**VIDEO_NOTE, "video": {"capa": {"duration": 33}, "media": {"stream": {"h264": [_h264(1, 2, "v")]}}}}
    assert _build(data).duration == 33.0


def _video_with_original():
    streams = {
        "h264": [_h264(1080, 1920, "https://sns-video-v4.xhscdn.com/a.mp4", streamType=114)],
        "h265": [_h264(1080, 1920, "https://sns-video-v4.xhscdn.com/b.mp4", streamType=115)],
    }
    return {"consumer": {"originVideoKey": "pre_post/1040video"}, "media": {"stream": streams}}


async def test_web_stream_shows_clean_note_video_before_original_check(monkeypatch):
    release = asyncio.Event()
    origin_url = "https://sns-video-bd.xhscdn.com/pre_post/1040video"

    async def probe(url, headers, *, via_relay):
        await release.wait()
        return FormatInfo(url=url, width=2160, height=3840, codec="H.264")

    async def build():
        note = VIDEO_NOTE | {"video": _video_with_original()}
        return await RedBook()._build(note, image_url_key="url", nick_key="nickname")

    monkeypatch.setattr(redbook.mp4_probe, "probe", probe)
    with deferred.collect() as pending:
        info = await asyncio.wait_for(build(), 1)
    assert info.video_url.endswith("/a.mp4") and [f.codec for f in info.formats] == ["H.265"]
    release.set()
    await deferred.finish(pending, 1)
    assert [f.url for f in info.formats] == [origin_url, "https://sns-video-v4.xhscdn.com/b.mp4"]
    assert best_video_format(info).url == origin_url
    # JSON 接口、命令行没有登记收集：当场等完，结果一样
    assert (await build()).formats == info.formats


async def test_clean_note_video_survives_failed_original_check(monkeypatch):
    async def probe(url, headers, *, via_relay):
        return None

    monkeypatch.setattr(redbook.mp4_probe, "probe", probe)
    note = VIDEO_NOTE | {"video": _video_with_original()}
    info = await RedBook()._build(note, image_url_key="url", nick_key="nickname")
    assert info.video_url.endswith("/a.mp4") and [f.codec for f in info.formats] == ["H.265"]


@pytest.mark.parametrize("available", ["original", "web", "backup", "watermark"])
async def test_note_prefers_verified_original_or_web_stream_over_watermarked_app_stream(monkeypatch, available):
    origin_url = "https://sns-video-bd.xhscdn.com/pre_post/1040video"
    original = FormatInfo(url=origin_url, width=1116, height=1152, fps=30, codec="H.264")
    app = "https://sns-video-v4.xhscdn.com/stream/1/110/259/clip_259.mp4"
    web = "https://sns-video-v4.xhscdn.com/stream/1/110/114/clip_114.mp4"
    backup = "https://sns-video-qc.xhscdn.com/stream/1/110/114/clip_114.mp4"
    app_hevc = "https://sns-video-v4.xhscdn.com/stream/1/110/259/app_hevc.mp4"
    video = {
        "consumer": {"originVideoKey": "pre_post/1040video"},
        "capa": {"duration": 29},
        "media": {
            "stream": {
                "h264": [_h264(720, 744, app, streamType=259)],
                "h265": [
                    _h264(720, 744, web, streamType=114, backupUrls=[backup]),
                    _h264(480, 496, app_hevc, streamDesc="MINI_APP_259"),
                ],
            }
        },
    }

    calls = []

    async def probe(url, headers, *, via_relay):
        calls.append(url)
        assert via_relay
        assert headers == {"Referer": "https://www.xiaohongshu.com/"}
        if available == "original" and url == origin_url:
            return original
        if (available, url) in {("web", web), ("backup", backup)}:
            return FormatInfo(url=url, width=720, height=744)
        return None

    monkeypatch.setattr(redbook.mp4_probe, "probe", probe)
    info = await RedBook()._build(VIDEO_NOTE | {"video": video}, image_url_key="url", nick_key="nickname")
    assert info.video_url == {"original": origin_url, "web": web, "backup": backup, "watermark": app}[available]
    assert best_video_format(info).url == info.video_url
    assert [f.url for f in info.formats] == {"original": [web], "web": [], "backup": [], "watermark": [app_hevc]}[
        available
    ]
    assert (
        calls
        == {
            "original": [origin_url],
            "web": [origin_url, web],
            "backup": [origin_url, web, backup],
            "watermark": [origin_url, web, backup],
        }[available]
    )
    assert info.notice == ("这条笔记目前只取得带水印的播放版本。" if available == "watermark" else "")


# ---------------------------------------------------------------- 换路 / 重试
SHARE = "https://xhslink.cn/o/abc"
NOTE_PAGE = (
    "https://www.xiaohongshu.com/discovery/item/n1?xsec_token=t&xsec_source=app_share",
    "<title>笔记 - 小红书</title><script>window.__INITIAL_STATE__="
    + json.dumps({"noteData": {"data": {"noteData": IMAGE_NOTE}}})
    + "</script>",
)
# 分享链接跳过去的地址里本来就有 xsec_token, 不能因为它就当成 404
EMPTY_PAGE = (NOTE_PAGE[0], '<title>小红书</title><script>window.__INITIAL_STATE__={"noteData":{}}</script>')
SECURITY_PAGE = ("https://www.xiaohongshu.com/404/sec_Ab12?source=xhs_sec_server", "<title>小红书</title>")
GONE_PAGE = ("https://www.xiaohongshu.com/404", "<title>小红书</title>")
LOGIN_PAGE = ("https://www.xiaohongshu.com/login?redirectPath=x", "<title>登录</title>")


class _Pages:
    """按 UA 区分手机 / 桌面, 依次返回事先排好的页面。"""

    def __init__(self, mobile=(), desktop=()):
        self.pages = {"mobile": list(mobile), "desktop": list(desktop)}
        self.calls = []

    def client(self, **kw):
        pages = self

        class _Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def get(self, url, headers):
                mode = "mobile" if "iPhone" in headers["User-Agent"] else "desktop"
                pages.calls.append(mode)
                final_url, text = pages.pages[mode].pop(0)
                return SimpleNamespace(url=final_url, text=text, raise_for_status=lambda: None)

        return _Client()


def _parse(monkeypatch, pages, *, mobile_first):
    monkeypatch.setattr(redbook, "create_async_client", pages.client)
    monkeypatch.setattr(RedBook, "_prefer_mobile", False)
    monkeypatch.setattr(RedBook, "_mobile_first", staticmethod(lambda: mobile_first))
    return asyncio.run(RedBook().parse_share_url(SHARE))


@pytest.mark.parametrize(
    ("desktop_result", "mobile_retry"),
    [("readable", False), ("unreadable", False), ("limited", False), ("wrong_note", False), ("readable", True)],
)
def test_watermarked_mobile_stream_waits_for_other_public_page(monkeypatch, desktop_result, mobile_retry):
    ident = "6aa38313000000002802c16f"
    uri = f"https://www.xiaohongshu.com/discovery/item/{ident}"
    app = "https://sns-video-qc.xhscdn.com/app.mp4"
    web = "https://sns-video-qc.xhscdn.com/web.mp4"
    mobile_note = {"noteId": ident, "video": {"media": {"stream": {"h264": [_h264(720, 900, app, streamType=259)]}}}}
    desktop_note = {"video": {"media": {"stream": {"h264": [_h264(720, 900, web, streamType=258)]}}}}
    desktop_id = "6aa38313000000002802c16e" if desktop_result == "wrong_note" else ident
    mobile = {"noteData": {"data": {"noteData": mobile_note}}}
    desktop = {"note": {"currentNoteId": desktop_id, "noteDetailMap": {desktop_id: {"note": desktop_note}}}}
    desktop_page = (uri, "<script>window.__INITIAL_STATE__=" + json.dumps(desktop) + "</script>")
    if desktop_result == "limited":
        desktop_page = (uri, "<title>安全限制</title><p>300013</p>")
    mobile_page = (uri, "<script>window.__INITIAL_STATE__=" + json.dumps(mobile) + "</script>")
    pages = _Pages(mobile=[GONE_PAGE, mobile_page] if mobile_retry else [mobile_page], desktop=[desktop_page])

    async def probe(url, headers, *, via_relay):
        assert url == web
        return FormatInfo(url=web, width=720, height=900) if desktop_result == "readable" else None

    monkeypatch.setattr(redbook.mp4_probe, "probe", probe)
    info = _parse(monkeypatch, pages, mobile_first=True)
    assert pages.calls == (["mobile", "mobile", "desktop"] if mobile_retry else ["mobile", "desktop"])
    assert info.video_url == (web if desktop_result == "readable" else app)
    assert info.notice == ("" if desktop_result == "readable" else "这条笔记目前只取得带水印的播放版本。")


def test_logged_page_keeps_the_block_reason_but_not_the_token():
    url = "https://www.xiaohongshu.com/404/sec_Ab12?source=xhs_sec_server&error_code=300012&xsec_token=private&shareRedId=me"
    assert redbook._log_url(url) == ("https://www.xiaohongshu.com/404/sec_Ab12?source=xhs_sec_server&error_code=300012")
    assert redbook._log_url("") == ""


def test_transient_404_is_retried_on_mobile_when_desktop_is_a_login_wall(monkeypatch, caplog):
    pages = _Pages(mobile=[SECURITY_PAGE, NOTE_PAGE])
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        info = _parse(monkeypatch, pages, mobile_first=True)
    assert info.title == "图文"
    assert pages.calls == ["mobile", "mobile"]  # 桌面页在这个出口上只会是登录墙, 不去白跑
    assert "跳到 https://www.xiaohongshu.com/404/sec_Ab12?source=xhs_sec_server 标题 '小红书'" in caplog.text
    assert "小红书手机页重试后解析成功" in caplog.text


def test_404_twice_is_reported_as_deleted(monkeypatch):
    pages = _Pages(mobile=[GONE_PAGE, GONE_PAGE])
    with pytest.raises(ValueError) as e:
        _parse(monkeypatch, pages, mobile_first=True)
    assert classify(e.value).reason == "deleted"
    assert pages.calls == ["mobile", "mobile"]


def test_share_link_token_is_not_mistaken_for_404(monkeypatch):
    pages = _Pages(mobile=[EMPTY_PAGE, EMPTY_PAGE])
    with pytest.raises(ValueError) as e:
        _parse(monkeypatch, pages, mobile_first=True)
    assert classify(e.value).reason != "deleted"
    assert "意外页面" in str(e.value)


def test_desktop_404_is_confirmed_on_mobile(monkeypatch):
    pages = _Pages(mobile=[NOTE_PAGE], desktop=[GONE_PAGE])
    assert _parse(monkeypatch, pages, mobile_first=False).title == "图文"
    assert pages.calls == ["desktop", "mobile"]


def test_mobile_error_wins_over_desktop_login_wall(monkeypatch):
    # 桌面页先撞登录墙、手机页拿到验证页: 报验证页, 登录墙是意料之中的
    pages = _Pages(mobile=[(NOTE_PAGE[0], "<title>安全验证</title>")], desktop=[LOGIN_PAGE])
    with pytest.raises(ValueError, match="验证页"):
        _parse(monkeypatch, pages, mobile_first=False)
    assert pages.calls == ["desktop", "mobile"]
    assert RedBook._prefer_mobile is True


def test_page_gone_title_is_reported_as_deleted(monkeypatch):
    gone = ("https://www.xiaohongshu.com/search_result/n1?xsec_token=t", "<title>你访问的页面不见了</title>")
    with pytest.raises(ValueError) as e:
        _parse(monkeypatch, _Pages(mobile=[gone, gone]), mobile_first=True)
    assert classify(e.value).reason == "deleted"


def test_security_redirect_remains_unknown_instead_of_claiming_deleted(monkeypatch):
    pages = _Pages(mobile=[SECURITY_PAGE, SECURITY_PAGE])
    with pytest.raises(ParseError) as exc:
        _parse(monkeypatch, pages, mobile_first=True)
    assert exc.value.reason == "restricted" and "隔一段时间再试" in exc.value.detail
    assert pages.calls == ["mobile", "mobile"]


@pytest.mark.parametrize(
    ("share", "hint"),
    [
        # 没有 xsec_token 的长链接：提示重新复制分享链接
        ("https://www.xiaohongshu.com/explore/6a43eefe0000000011019a27", "xsec_token"),
        # 带 xsec_token 的链接：多半是临时拦截，提示稍后再试
        (
            "https://www.xiaohongshu.com/explore/6a43eefe0000000011019a27?xsec_token=AB1&xsec_source=pc_user",
            "隔一段时间",
        ),
    ],
)
def test_security_redirect_hint_depends_on_the_token(monkeypatch, share, hint):
    pages = _Pages(mobile=[SECURITY_PAGE, SECURITY_PAGE])
    monkeypatch.setattr(redbook, "create_async_client", pages.client)
    monkeypatch.setattr(RedBook, "_prefer_mobile", False)
    monkeypatch.setattr(RedBook, "_mobile_first", staticmethod(lambda: True))
    with pytest.raises(ParseError) as exc:
        asyncio.run(RedBook().parse_share_url(share))
    assert exc.value.reason == "restricted" and hint in exc.value.detail


def test_security_redirect_takes_priority_over_another_route_404(monkeypatch):
    pages = _Pages(desktop=[GONE_PAGE], mobile=[SECURITY_PAGE])
    with pytest.raises(ParseError) as exc:
        _parse(monkeypatch, pages, mobile_first=False)
    assert exc.value.reason == "restricted"
    assert pages.calls == ["desktop", "mobile"]


@pytest.mark.parametrize("mobile_first", [True, False])
@pytest.mark.parametrize(
    "page",
    [
        (SECURITY_PAGE[0] + "&code=300013", "<title>小红书</title>"),
        ("https://www.xiaohongshu.com/website-login/error?error_code=300013", "<title>小红书</title>"),
        (SECURITY_PAGE[0], "<h1>安全限制</h1><p>访问频繁，请稍后再试</p><span>300013</span>"),
        (SECURITY_PAGE[0], '<script>window.__INITIAL_STATE__={"noteData":{"data":{}}}</script><p>安全限制 300013</p>'),
        (
            "https://www.xiaohongshu.com/explore/n1",
            '<script>window.__INITIAL_STATE__={"note":{'
            '"currentNoteId":undefined,"noteDetailMap":{}}}</script><p>访问频繁 300013</p>',
        ),
    ],
)
def test_explicit_frequency_limit_is_blocked_and_never_retried(monkeypatch, mobile_first, page):
    mode = "mobile" if mobile_first else "desktop"
    pages = _Pages(**{mode: [page]})
    with pytest.raises(ParseError) as exc:
        _parse(monkeypatch, pages, mobile_first=mobile_first)
    assert exc.value.reason == "blocked" and "300013" in exc.value.detail
    assert pages.calls == [mode]


def test_normal_note_mentioning_security_error_is_still_parsed(monkeypatch):
    page = (NOTE_PAGE[0], NOTE_PAGE[1] + "<p>安全限制 300013 解决方法</p>")
    assert _parse(monkeypatch, _Pages(mobile=[page]), mobile_first=True).title == "图文"


def test_login_error_route_falls_back_to_mobile(monkeypatch):
    login = ("https://www.xiaohongshu.com/website-login/error", "<title>小红书</title>")
    pages = _Pages(desktop=[login], mobile=[NOTE_PAGE])
    assert _parse(monkeypatch, pages, mobile_first=False).title == "图文"
    assert pages.calls == ["desktop", "mobile"]
    assert RedBook._prefer_mobile is True


def test_note_or_token_numbers_are_not_error_codes():
    assert not redbook._security_limit("https://www.xiaohongshu.com/explore/300013?xsec_token=300013", "")
    assert not redbook._security_limit("https://www.xiaohongshu.com/404?originalUrl=https://x.test/?code=300013", "")
    assert not redbook._security_limit("https://www.xiaohongshu.com/404", "<p>安全限制 13000130</p>")


NOTE_ID = "650ef945000000001f005918"
OLD_URL = f"https://www.xiaohongshu.com/explore/{NOTE_ID}?xsec_token=AB_test%2B%3D&xsec_source=pc_user"
INTERNATIONAL_URL = OLD_URL.replace("www.xiaohongshu.com", "www.rednote.com")


def _international_page(note_id=NOTE_ID, **changes):
    note = {**IMAGE_NOTE, "noteId": note_id, **changes}
    return "<script>window.__INITIAL_STATE__=" + json.dumps({"noteData": {"data": {"noteData": note}}}) + "</script>"


async def _request_parse(monkeypatch, url, handler, *, cookie="", mobile_first=False, instance=None):
    monkeypatch.setenv("PARSE_VIDEO_XHS_COOKIE", cookie)
    monkeypatch.setattr(RedBook, "_prefer_mobile", False)
    monkeypatch.setattr(RedBook, "_mobile_first", staticmethod(lambda: mobile_first))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:

        class _Client:
            async def __aenter__(self):
                return client

            async def __aexit__(self, *args):
                return False

        monkeypatch.setattr(redbook, "create_async_client", lambda **kwargs: _Client())
        return await (instance or RedBook()).parse_share_url(url)


COMMENT_ID = "6ad4318c00000000110302db"
COMMENT_URL = OLD_URL + f"&anchorCommentId={COMMENT_ID}&anchorCardType=2"
COMMENT_SHARE = "https://xhslink.com/o/comment"
COMMENT = {
    "id": COMMENT_ID,
    "noteId": NOTE_ID,
    "content": "评论配图",
    "commentType": 3,
    "pictures": [
        {
            "originUrl": "http://sns-img-qc.xhscdn.com/comment/original",
            "url": "http://sns-na-i1.xhscdn.com/comment/thumb",
        }
    ],
    "user": {"nickname": "评论者", "userId": "commenter"},
}


def _comment_page(comments):
    data = {"noteData": {**IMAGE_NOTE, "noteId": NOTE_ID}, "commentData": {"comments": comments}}
    return "<script>window.__INITIAL_STATE__=" + json.dumps({"noteData": {"data": data}}) + "</script>"


@pytest.mark.parametrize(
    ("share", "mobile_first", "as_reply"),
    [(COMMENT_SHARE, True, False), (COMMENT_SHARE, False, False), (COMMENT_URL, False, True)],
)
async def test_comment_share_selects_matching_comment_images(monkeypatch, share, mobile_first, as_reply):
    requests = []
    other = {"id": "other", "noteId": NOTE_ID, "pictures": [{"url": "https://cdn.example/comment/other"}]}
    comments = [other | {"subComments": [COMMENT]}] if as_reply else [other, COMMENT]

    def handler(request):
        requests.append(request)
        if str(request.url) == COMMENT_SHARE:
            return httpx.Response(302, headers={"Location": COMMENT_URL})
        assert str(request.url) == COMMENT_URL
        return httpx.Response(200, text=_comment_page(comments))

    info = await _request_parse(monkeypatch, share, handler, mobile_first=mobile_first)
    assert "iPhone" in requests[-1].headers["user-agent"]
    assert info.title == "评论配图"
    assert info.author.name == "评论者"
    assert info.page_url == COMMENT_URL
    assert [(img.url, img.live_photo_url) for img in info.images] == [
        ("https://sns-img-qc.xhscdn.com/comment/original", "")
    ]
    assert info.video_url == ""
    assert info.notice == "小红书网页只提供了这条评论的图片，没有返回实况视频。"


@pytest.mark.parametrize(
    ("comments", "reason", "message"),
    [
        ([COMMENT | {"noteId": "different"}], "restricted", "小红书网页没有返回这条评论"),
        ([COMMENT | {"pictures": []}], "empty", "小红书网页没有返回这条评论的图片"),
    ],
)
async def test_comment_share_does_not_return_post_media(monkeypatch, comments, reason, message):
    def handler(request):
        assert str(request.url) == COMMENT_URL
        return httpx.Response(200, text=_comment_page(comments))

    with pytest.raises(ParseError, match=message) as error:
        await _request_parse(monkeypatch, COMMENT_URL, handler)
    assert error.value.reason == reason


COLLECTION_ID = "69c5eae70073000000000001"
COLLECTION_URL = f"https://www.xiaohongshu.com/collection/item/{COLLECTION_ID}"
COLLECTION_NOTES = [
    {"id": "69c5eb8d000000002301e94e", "title": "从马丘比丘到加拉帕戈斯", "type": "video"},
    {"id": "6923f0af000000001b030f2b", "title": "两年旅行素材混剪", "type": "video"},
]


def _collection_page(ident=COLLECTION_ID):
    data = {
        "id": ident,
        "name": "VLOG",
        "noteNum": 3,
        "noteList": COLLECTION_NOTES,
        "userInfo": {"nickName": "flaxmoksin"},
    }
    state = {"noteData": {"data": {}, "collectionData": data}}
    return "<script>window.__INITIAL_STATE__=" + json.dumps(state) + "</script>"


@pytest.mark.parametrize("short", [False, True])
async def test_collection_lists_the_web_entries_without_fetching_individual_notes(monkeypatch, short):
    shared = COLLECTION_URL + "?xhsshare=CopyLink&share_id=collection-share"
    landing = shared.replace("www.xiaohongshu.com", "www.rednote.com")
    calls = []

    def handler(request):
        url = str(request.url)
        calls.append(url)
        if url == SHARE:
            return httpx.Response(302, headers={"Location": shared})
        if url == shared:
            return httpx.Response(302, headers={"Location": landing})
        assert url == landing
        return httpx.Response(200, text=_collection_page())

    info = await _request_parse(monkeypatch, SHARE if short else shared, handler)
    assert calls == ([SHARE] if short else []) + [shared, landing]
    assert info.title == "VLOG" and info.content_kind == "directory"
    assert info.author.name == "flaxmoksin"
    assert info.entry_total == 3 and info.notice == "网页只显示了合集的部分笔记。"
    assert not info.video_url and not info.assets and not info.next_page_url
    assert [(item.url, item.title) for item in info.entries] == [
        (f"https://www.rednote.com/discovery/item/{note['id']}", note["title"]) for note in COLLECTION_NOTES
    ]


@pytest.mark.parametrize("mismatch", ["payload", "redirect"])
async def test_collection_rejects_another_collection_or_a_note_landing(monkeypatch, mismatch):
    def handler(request):
        if mismatch == "payload":
            return httpx.Response(200, text=_collection_page(NOTE_ID))
        if request.url.path.startswith("/collection/"):
            return httpx.Response(302, headers={"Location": OLD_URL})
        return httpx.Response(200, text=_international_page())

    with pytest.raises(ParseError, match="合集与请求不一致"):
        await _request_parse(monkeypatch, COLLECTION_URL, handler)


async def test_old_long_link_uses_official_mobile_entry_and_preserves_token(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, text=_international_page())

    info = await _request_parse(monkeypatch, OLD_URL, handler)
    assert len(calls) == 1
    assert str(calls[0].url) == INTERNATIONAL_URL
    assert "iPhone" in calls[0].headers["user-agent"]
    assert "cookie" not in calls[0].headers
    assert info.page_url == INTERNATIONAL_URL
    assert info.title == IMAGE_NOTE["title"] and len(info.images) == 3
    assert info.images[1].live_photo_url == "live2"


async def test_short_link_can_recover_from_long_link_in_redirect_history(monkeypatch):
    calls = []

    def handler(request):
        calls.append(str(request.url))
        if request.url.host == "xhslink.cn":
            return httpx.Response(302, headers={"Location": OLD_URL})
        if request.url.host == "www.rednote.com":
            return httpx.Response(200, text=_international_page())
        if request.url.path.startswith("/explore/"):
            return httpx.Response(302, headers={"Location": SECURITY_PAGE[0]})
        return httpx.Response(200, text=SECURITY_PAGE[1])

    info = await _request_parse(monkeypatch, SHARE, handler, mobile_first=True)
    assert info.title == IMAGE_NOTE["title"]
    assert calls == [SHARE, OLD_URL, SECURITY_PAGE[0], INTERNATIONAL_URL]


async def test_short_link_cannot_replace_requested_note_with_redirected_recommendation(monkeypatch):
    another = "688758420000000025019653"

    def handler(request):
        if request.url.host == "xhslink.cn":
            return httpx.Response(302, headers={"Location": OLD_URL})
        if request.url.path.endswith(NOTE_ID):
            return httpx.Response(302, headers={"Location": OLD_URL.replace(NOTE_ID, another)})
        return httpx.Response(200, text=_international_page(another))

    with pytest.raises(ParseError, match="笔记与请求不一致"):
        await _request_parse(monkeypatch, SHARE, handler, mobile_first=True)


@pytest.mark.parametrize("returned_id", ["688758420000000025019653", None])
async def test_international_entry_rejects_other_or_missing_note_id(monkeypatch, returned_id):
    calls = []

    def handler(request):
        calls.append(str(request.url))
        if request.url.host == "www.rednote.com":
            return httpx.Response(200, text=_international_page(returned_id))
        return httpx.Response(200, text=SECURITY_PAGE[1], headers={})

    with pytest.raises(ParseError, match="笔记与请求不一致"):
        await _request_parse(monkeypatch, OLD_URL, handler)
    assert calls == [INTERNATIONAL_URL]


async def test_international_video_keeps_direct_formats(monkeypatch):
    def handler(request):
        return httpx.Response(200, text=_international_page(**VIDEO_NOTE))

    info = await _request_parse(monkeypatch, OLD_URL, handler)
    assert info.video_url == "v1080b" and info.duration == 12
    assert [f.url for f in info.formats] == ["v720", "v265"]


async def test_reusing_parser_does_not_reuse_previous_note_or_route(monkeypatch):
    calls = []
    instance = RedBook()
    another = "688758420000000025019653"

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, text=_international_page(request.url.path.rsplit("/", 1)[-1]))

    await _request_parse(monkeypatch, OLD_URL, handler, instance=instance)
    await _request_parse(monkeypatch, OLD_URL.replace(NOTE_ID, another), handler, instance=instance)
    assert calls == [INTERNATIONAL_URL, INTERNATIONAL_URL.replace(NOTE_ID, another)]


async def test_international_request_never_receives_configured_xhs_cookie(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, text=_international_page())

    await _request_parse(monkeypatch, INTERNATIONAL_URL, handler, cookie="web_session=private")
    assert len(calls) == 1 and "cookie" not in calls[0].headers


async def test_configured_xhs_cookie_keeps_original_desktop_entry(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        state = {"note": {"currentNoteId": NOTE_ID, "noteDetailMap": {NOTE_ID: {"note": IMAGE_NOTE}}}}
        return httpx.Response(200, text="<script>window.__INITIAL_STATE__=" + json.dumps(state) + "</script>")

    await _request_parse(monkeypatch, OLD_URL, handler, cookie="web_session=private")
    assert len(calls) == 1 and str(calls[0].url) == OLD_URL
    assert calls[0].headers["cookie"] == "web_session=private"
    assert "iPhone" not in calls[0].headers["user-agent"]


async def test_international_failure_can_use_original_mobile_entry_once(monkeypatch):
    calls = []

    def handler(request):
        calls.append(str(request.url))
        if request.url.host == "www.rednote.com":
            return httpx.Response(200, text=EMPTY_PAGE[1])
        return httpx.Response(200, text=_international_page())

    assert (await _request_parse(monkeypatch, OLD_URL, handler)).title == IMAGE_NOTE["title"]
    assert calls == [INTERNATIONAL_URL, OLD_URL]


@pytest.mark.parametrize("error", [503, 504, "transport"])
async def test_temporary_network_failure_retries_same_international_entry(monkeypatch, error):
    calls = []

    def handler(request):
        calls.append(str(request.url))
        if len(calls) == 1:
            if error == "transport":
                raise httpx.TransportError("temporary relay failure", request=request)
            return httpx.Response(error)
        return httpx.Response(200, text=_international_page())

    info = await _request_parse(monkeypatch, OLD_URL, handler)
    assert info.title == IMAGE_NOTE["title"]
    assert calls == [INTERNATIONAL_URL, INTERNATIONAL_URL]


@pytest.mark.parametrize("code", ["300012", "300013"])
async def test_international_security_limit_is_not_retried(monkeypatch, code):
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, text=f"<title>安全限制</title><p>{code}</p>")

    with pytest.raises(ParseError) as exc:
        await _request_parse(monkeypatch, OLD_URL, handler)
    assert exc.value.reason == "blocked" and code in exc.value.detail
    assert calls == [INTERNATIONAL_URL]


@pytest.mark.parametrize(
    "url",
    [
        f"https://www.xiaohongshu.com.evil.test/explore/{NOTE_ID}",
        f"https://www.xiaohongshu.com@evil.test/explore/{NOTE_ID}",
        f"https://private@www.xiaohongshu.com/explore/{NOTE_ID}",
        f"https://www.xiaohongshu.com:22/explore/{NOTE_ID}",
        f"https://www.xiaohongshu.com/user/profile/{NOTE_ID}",
    ],
)
def test_international_entry_only_rewrites_official_note_urls(monkeypatch, url):
    monkeypatch.delenv("PARSE_VIDEO_XHS_COOKIE", raising=False)
    assert not redbook._international_note_url(url)


def test_rednote_links_use_the_xiaohongshu_parser():
    from qiuyuantu.parser import VideoSource, detect_source

    assert detect_source(INTERNATIONAL_URL) == VideoSource.RedBook
    assert detect_source(INTERNATIONAL_URL.replace("www.rednote.com", "rednote.com")) == VideoSource.RedBook
    assert detect_source(INTERNATIONAL_URL.replace("www.rednote.com", "rednote.com.evil.test")) != VideoSource.RedBook
