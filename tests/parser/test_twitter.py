"""X / Twitter：syndication 和 fxtwitter 两种返回 -> VideoInfo。"""

import httpx
import pytest

from qiuyuantu.parser import twitter
from qiuyuantu.parser.errors import ParseError
from qiuyuantu.parser.twitter import Twitter, _from_fxtwitter, _from_syndication


def _variants(*pairs):
    return [{"content_type": ct, "url": url, "bitrate": br} for ct, url, br in pairs]


def test_syndication_video_takes_highest_bitrate_mp4():
    tweet = {
        "text": "hi",
        "user": {"id_str": "1", "name": "", "screen_name": "jack", "profile_image_url_https": "a.jpg"},
        "mediaDetails": [
            {"type": "photo", "media_url_https": "p.jpg"},
            {
                "type": "video",
                "media_url_https": "cover.jpg",
                "original_info": {"width": 1280, "height": 720},
                "video_info": {
                    "duration_millis": 4500,
                    "variants": _variants(
                        ("application/x-mpegURL", "m.m3u8", 0), ("video/mp4", "low.mp4", 1), ("video/mp4", "hi.mp4", 9)
                    ),
                },
            },
        ],
    }
    info = _from_syndication(tweet)
    assert (info.video_url, info.cover_url, info.assets) == ("hi.mp4", "cover.jpg", [])
    assert [image.url for image in info.images] == ["p.jpg"]
    assert (info.duration, info.width, info.height) == (4.5, 1280, 720)
    assert info.author.name == "jack"  # 没有显示名就用 screen_name


def test_syndication_top_level_video_and_photos():
    top = {"video": {"poster": "poster.jpg", "variants": _variants(("video/mp4", "top.mp4", 1))}, "mediaDetails": []}
    assert (_from_syndication(top).video_url, _from_syndication(top).cover_url) == ("top.mp4", "poster.jpg")

    photos = {
        "mediaDetails": [{"type": "photo", "media_url_https": "1.jpg"}, {"type": "photo", "media_url_https": "2.jpg"}]
    }
    info = _from_syndication(photos)
    assert [i.url for i in info.images] == ["1.jpg", "2.jpg"] and info.cover_url == "1.jpg"

    with pytest.raises(Exception, match="没有找到视频或图片"):
        _from_syndication({"mediaDetails": [{"type": "photo"}]})


def test_fxtwitter():
    video = {
        "media": {
            "all": [
                {"type": "photo", "url": "p.jpg"},
                {
                    "type": "gif",
                    "thumbnail_url": "t.jpg",
                    "formats": [
                        {"container": "mp4", "url": "low.mp4", "bitrate": 1},
                        {"container": "m3u8", "url": "stream.m3u8"},
                        {"container": "mp4", "url": "g.mp4", "bitrate": 2},
                    ],
                    "duration": 2,
                    "width": 10,
                    "height": 20,
                },
            ]
        }
    }
    info = _from_fxtwitter(video)
    assert (info.video_url, info.cover_url, info.assets, info.duration) == ("g.mp4", "t.jpg", [], 2.0)
    assert [image.url for image in info.images] == ["p.jpg"]

    photos = _from_fxtwitter({"media": {"all": [{"type": "photo", "url": "p.jpg"}]}, "author": {"screen_name": "x"}})
    assert photos.cover_url == "p.jpg" and photos.author.name == "x"
    assert _from_fxtwitter({"media": {"all": []}}) is None


@pytest.mark.parametrize("source", ["syndication", "fxtwitter"])
async def test_video_link_lists_every_clip_once_in_post_order(monkeypatch, source):
    media = []
    for i in range(1, 5):
        variants = _variants(("video/mp4", f"low{i}.mp4", 1), ("video/mp4", f"{i}.mp4", 9))
        if source == "syndication":
            media.append(
                {
                    "type": "animated_gif" if i == 4 else "video",
                    "media_url_https": f"{i}.jpg",
                    "video_info": {"variants": variants, "duration_millis": 2000},
                }
            )
        else:
            media.append(
                {
                    "type": "gif",
                    "thumbnail_url": f"{i}.jpg",
                    "formats": [{"container": "mp4", "url": f"{i}.mp4", "bitrate": 0}],
                }
            )

    def reply(request):
        if request.url.host == "cdn.syndication.twimg.com":
            if source == "fxtwitter":
                return httpx.Response(403)
            return httpx.Response(200, json={"mediaDetails": media, "video": media[0]["video_info"]})
        return httpx.Response(200, json={"status": {"media": {"all": media}}})

    monkeypatch.setattr(
        twitter, "create_async_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(reply), **kw)
    )
    info = await Twitter().parse_share_url("https://x.com/user/status/123/video/4?s=46")
    assert not info.video_url and not info.formats and not info.duration
    assert [(a.kind, a.ext, a.url, a.cover_url) for a in info.assets] == [
        ("video", "mp4", f"{i}.mp4", f"{i}.jpg") for i in range(1, 5)
    ]


@pytest.mark.parametrize(
    ("reason", "expected"),
    [("unavailable", "restricted"), ("suspended", "restricted"), ("private", "restricted"), ("deleted", "deleted")],
)
async def test_fx_404_uses_post_reason_when_embed_is_blocked(monkeypatch, reason, expected):
    def reply(request):
        if request.url.host == "cdn.syndication.twimg.com":
            return httpx.Response(403)
        assert request.url.path == "/2/status/123"
        return httpx.Response(404, json={"status": {"type": "tombstone", "reason": reason}})

    monkeypatch.setattr(
        twitter, "create_async_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(reply), **kw)
    )
    with pytest.raises(ParseError) as caught:
        await Twitter().parse_video_id("123")
    assert caught.value.reason == expected


def test_tweet_id_and_token():
    assert Twitter._extract_tweet_id("https://x.com/jack/status/20?s=1") == "20"
    assert Twitter._extract_tweet_id("https://x.com/status/123") == "123"
    assert Twitter._extract_tweet_id("https://x.com/i/web/status/123") == "123"
    assert Twitter._extract_tweet_id("https://mobile.twitter.com/a/statuses/123") == "123"
    with pytest.raises(ValueError):
        Twitter._extract_tweet_id("https://x.com/jack")
    assert Twitter._get_token("1234567890123456789") == "387859413969726"  # 和 X 前端同一个算法
