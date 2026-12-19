"""普通微博视频与 H5 多档视频的选择，不请求真实网络。"""

import json

import httpx
import pytest

from qiuyuantu.parser import base, detect_source, weibo
from qiuyuantu.parser.base import FormatInfo, VideoSource
from qiuyuantu.parser.errors import ParseError
from qiuyuantu.parser.quality import best_video_format


@pytest.fixture
def responses(monkeypatch):
    replies = {}

    def response(request):
        key = str(request.url)
        assert key in replies, "未配置的请求：" + key
        reply = replies[key]
        if callable(reply):
            return reply(request)
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    monkeypatch.setattr(
        base, "create_async_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(response), **kw)
    )
    return replies


async def test_h5_uses_actual_probed_resolution_instead_of_dictionary_order(responses, monkeypatch):
    replies = responses
    replies["https://weibo.com/tv/api/component?page=%2Ftv%2Fshow%2F1034%3A99"] = {}
    replies["https://h5.video.weibo.com/api/component?page=/show/1034:99"] = {
        "data": {
            "Component_Play_Playinfo": {
                "urls": {"标清 360P": "//cdn.test/low.mp4", "4K": "//cdn.test/high.mp4"},
                "cover_image": "https://cdn.test/cover.jpg",
                "title": "video",
                "user": {"id": 1},
                "author": "author",
                "avatar": "https://cdn.test/avatar.jpg",
            }
        }
    }

    async def probe(url, _headers):
        height = 360 if "low" in url else 1080
        return FormatInfo(url=url, width=height * 16 // 9, height=height, label=f"{height}p")

    monkeypatch.setattr(weibo.mp4_probe, "probe", probe)
    info = await weibo.WeiBo().parse_video_id("1034:99")
    assert info.video_url == "https://cdn.test/high.mp4" and info.height == 1080
    assert best_video_format(info).label == "1080p"
    assert info.cover_url == "https://cdn.test/cover.jpg"


async def test_normal_post_reads_video_playback_list_and_preserves_image_gallery(responses):
    responses["https://weibo.com/ajax/statuses/show?id=post"] = {}
    responses["https://m.weibo.cn/statuses/show?id=post"] = {
        "data": {
            "text": "video and images",
            "pics": [{"original": {"url": "https://cdn.test/original.jpg"}}],
            "page_info": {
                "page_pic": "https://cdn.test/cover.jpg",
                "media_info": {
                    "duration": 5,
                    "playback_list": [
                        {"play_info": {"url": "https://cdn.test/720.mp4", "width": 1280, "height": 720}},
                        {
                            "play_info": {
                                "url": "https://cdn.test/1080.mp4",
                                "width": 1920,
                                "height": 1080,
                                "fps": 60,
                                "bitrate": 8000000,
                                "video_codecs": "avc1",
                            }
                        },
                    ],
                },
            },
        }
    }
    info = await weibo.WeiBo().parse_share_url("https://weibo.com/123/post")
    assert info.video_url == "https://cdn.test/1080.mp4" and info.video_fps == 60
    assert info.duration == 5 and info.images[0].url.endswith("original.jpg")
    assert len(info.formats) == 1 and info.formats[0].height == 720


async def test_desktop_status_keeps_full_playback_tiers_and_original_pictures(responses):
    responses["https://weibo.com/ajax/statuses/show?id=post"] = {
        "page_info": {
            "media_info": {
                "playback_list": [
                    {"play_info": {"url": "https://cdn.test/high.mp4", "width": 3840, "height": 2160}},
                    {
                        "play_info": {
                            "url": "https://cdn.test/scrubber.jpg",
                            "width": 8192,
                            "height": 8192,
                            "mime": "image/jpeg",
                        }
                    },
                ]
            }
        },
        "pic_ids": ["b", "a"],
        "pic_infos": {
            "a": {"original": {"url": "https://cdn.test/a.jpg"}},
            "b": {"original": {"url": "https://cdn.test/b.jpg"}},
        },
    }
    info = await weibo.WeiBo().parse_share_url("https://weibo.com/123/post")
    assert info.height == 2160
    assert [pic.url for pic in info.images] == ["https://cdn.test/b.jpg", "https://cdn.test/a.jpg"]
    assert info.video_headers["Referer"] == "https://weibo.com/"


async def test_live_photos_keep_their_video_from_desktop_and_mobile_apis(responses):
    live = "https://video.weibo.com/media/play?livephoto=https%3A%2F%2Flivephoto.us.sinaimg.cn%2Fx.mov"
    responses["https://weibo.com/ajax/statuses/show?id=live"] = {
        "pic_ids": ["a", "b"],
        "pic_infos": {
            "a": {
                "type": "livephoto",
                "original": {"url": "https://cdn.test/a.jpg"},
                "video": live,
                "video_hd": "https://video.weibo.com/media/play?livephoto=https%3A%2F%2Fus.sinaimg.cn%2F.mov",
            },
            "b": {"type": "pic", "original": {"url": "https://cdn.test/b.jpg"}},
        },
    }
    info = await weibo.WeiBo().parse_share_url("https://weibo.com/123/live")
    assert [(pic.url, pic.live_photo_url) for pic in info.images] == [
        ("https://cdn.test/a.jpg", live),
        ("https://cdn.test/b.jpg", ""),
    ]

    responses["https://weibo.com/ajax/statuses/show?id=mlive"] = {}
    responses["https://m.weibo.cn/statuses/show?id=mlive"] = {
        "data": {"pics": [{"type": "livephoto", "large": {"url": "https://cdn.test/m.jpg"}, "videoSrc": live}]}
    }
    info = await weibo.WeiBo().parse_share_url("https://weibo.com/123/mlive")
    assert [(pic.url, pic.live_photo_url) for pic in info.images] == [("https://cdn.test/m.jpg", live)]


@pytest.mark.parametrize(
    "url",
    [
        "https://weibo.com/tv/show/1034:99",
        "https://h5.video.weibo.com/show/1034:99",
        "https://video.weibo.com/show?mark_id=test&fid=1034%3A99",
        "https://passport.weibo.com/visitor/visitor?url=https%3A%2F%2Fweibo.com%2Ftv%2Fshow%2F1034%3A99",
    ],
)
async def test_tv_link_uses_post_playback_list_instead_of_only_legacy_urls(responses, url):
    responses["https://weibo.com/tv/api/component?page=%2Ftv%2Fshow%2F1034%3A99"] = {
        "data": {"Component_Play_Playinfo": {"mid": "123", "urls": {"low": "https://cdn.test/low.mp4"}}}
    }
    responses["https://weibo.com/ajax/statuses/show?id=123"] = {
        "page_info": {
            "media_info": {
                "playback_list": [{"play_info": {"url": "https://cdn.test/high.mp4", "width": 1920, "height": 1080}}]
            }
        }
    }
    info = await weibo.WeiBo().parse_share_url(url)
    assert info.video_url == "https://cdn.test/high.mp4" and info.height == 1080


@pytest.mark.parametrize("own_photo", [False, True])
async def test_repost_uses_original_media_and_credit_only_without_own_media(responses, own_photo):
    original = {"pics": [{"url": "https://cdn.test/source.jpg"}], "user": {"screen_name": "original"}}
    status = {"user": {"screen_name": "poster"}, "retweeted_status": original}
    if own_photo:
        status["pics"] = [{"url": "https://cdn.test/post.jpg"}]
    responses["https://weibo.com/ajax/statuses/show?id=123"] = status
    info = await weibo.WeiBo().parse_share_url("https://m.weibo.cn/detail/123")
    expected = ("https://cdn.test/post.jpg", "poster") if own_photo else ("https://cdn.test/source.jpg", "original")
    assert (info.images[0].url, info.author.name) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://passport.weibo.com/visitor/visitor?url=https://other.test/tv/show/1034:99",
        "https://h5.video.weibo.com/show/1034",
        "https://video.weibo.com/show?fid=1034",
        "https://weibo.com/u/favorites",
        "https://m.weibo.cn/u/123",
    ],
)
async def test_non_post_links_do_not_request_a_status(responses, url):
    with pytest.raises(ParseError) as caught:
        await weibo.WeiBo().parse_share_url(url)
    assert caught.value.reason == "unsupported"


async def test_guest_session_is_scoped_to_each_parse_and_not_sent_to_passport(responses):
    counts = {"guest": 0, "status": 0}

    def status(request):
        if request.headers.get("cookie") == "SUB=anonymous-test":
            counts["status"] += 1
            return httpx.Response(200, json={"pics": [{"original": {"url": "https://cdn.test/raw.jpg"}}]})
        return httpx.Response(302, headers={"Location": "https://passport.weibo.com/visitor/visitor?entry=miniblog"})

    def generation(request):
        assert request.method == "POST" and "cookie" not in request.headers
        counts["guest"] += 1
        return httpx.Response(
            200, text='window.gen_callback && gen_callback({"data":{"tid":"tid","new_tid":true,"confidence":100}});'
        )

    def callback(request):
        assert "cookie" not in request.headers
        return httpx.Response(200, headers={"set-cookie": "SUB=anonymous-test; Domain=.weibo.com; Path=/"})

    responses.update(
        {
            "https://weibo.com/ajax/statuses/show?id=post": status,
            "https://passport.weibo.com/visitor/visitor?entry=miniblog": httpx.Response(200, text="visitor page"),
            "https://passport.weibo.com/visitor/genvisitor": generation,
            (
                "https://passport.weibo.com/visitor/visitor?a=incarnate&t=tid&w=3&c=100"
                "&gc=&cb=cross_domain&from=weibo&_rand=0.5"
            ): callback,
        }
    )
    for _ in range(2):
        info = await weibo.WeiBo().parse_post("post", "https://weibo.com/123/post")
        assert info.images[0].url == "https://cdn.test/raw.jpg"
    assert counts == {"guest": 2, "status": 2}


def test_html_post_does_not_drop_its_video_as_if_it_were_a_photo_only_post():
    status = {
        "page_info": {
            "media_info": {
                "playback_list": [{"play_info": {"url": "https://cdn.test/video.mp4", "width": 720, "height": 1280}}]
            }
        }
    }
    html = "var $render_data = " + json.dumps([{"status": status}]) + "[0]"
    info = weibo.WeiBo._from_page(html)
    assert info.video_url == "https://cdn.test/video.mp4" and info.images == []


async def test_post_link_ignores_characters_pasted_after_the_id(monkeypatch):
    seen = []

    async def parse_post(self, post_id, page_url):
        seen.append(post_id)
        return base.VideoInfo("", "")

    monkeypatch.setattr(weibo.WeiBo, "parse_post", parse_post)
    await weibo.WeiBo().parse_share_url("https://weibo.com/8016048326/5361270354346625=1.495177038e-06")
    await weibo.WeiBo().parse_share_url("https://weibo.com/8016048326/Pxyz12345")
    # t.cn 短链落到的卡片页：230444 后面是微博 mid
    await weibo.WeiBo().parse_share_url("http://weibo.com/p/2304445075180649906180")
    assert seen == ["5361270354346625", "Pxyz12345", "5075180649906180"]


async def test_app_share_link_follows_redirect_to_the_post(monkeypatch):
    seen = []

    async def redirect(self, url, headers=None):
        return "https://m.weibo.cn/status/5361595238580907"

    async def parse_post(self, post_id, page_url):
        seen.append(post_id)
        return base.VideoInfo("", "")

    monkeypatch.setattr(weibo.WeiBo, "redirect_target", redirect)
    monkeypatch.setattr(weibo.WeiBo, "parse_post", parse_post)
    url = "https://mapp.api.weibo.cn/fx/d9bee5964c58c2e307da2feaec849357.html"
    await weibo.WeiBo().parse_share_url(url)
    assert seen == ["5361595238580907"] and detect_source(url) == VideoSource.WeiBo


@pytest.mark.parametrize(("code", "reason"), [(20101, "deleted"), (20112, "restricted")])
async def test_unavailable_post_reports_weibo_reason(responses, code, reason):
    responses["https://weibo.com/ajax/statuses/show?id=post"] = {
        "ok": 0,
        "error_code": code,
    }
    with pytest.raises(ParseError) as caught:
        await weibo.WeiBo().parse_post("post", "https://weibo.com/123/post")
    assert caught.value.reason == reason


async def test_live_links_and_live_cards_say_live_is_unsupported(responses):
    with pytest.raises(ParseError, match="直播"):
        await weibo.WeiBo().parse_share_url("https://weibo.com/l/wblive/p/show/1022:2321324872324947247537")
    # 直播卡片里的 stream_url 是播放页，不能当成视频文件返回
    responses["https://weibo.com/ajax/statuses/show?id=post"] = {
        "page_info": {
            "object_type": "live",
            "media_info": {"stream_url": "https://wblive-out.api.weibo.com/2/wblive/room/play?id=1022:1"},
        }
    }
    with pytest.raises(ParseError, match="直播"):
        await weibo.WeiBo().parse_post("post", "https://weibo.com/123/post")
