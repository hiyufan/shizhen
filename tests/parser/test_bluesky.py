"""Bluesky：公开接口读帖子，按原文件编号从作者的数据服务器取图和视频。不碰网络。"""

import asyncio

import httpx
import pytest

from qiuyuantu.parser import VideoSource, bluesky, detect_source, parse_video_share_url
from qiuyuantu.parser import base as parser_base
from qiuyuantu.parser.base import FormatInfo
from qiuyuantu.parser.errors import ParseError
from qiuyuantu.web.limits import looks_like_image

DID = "did:plc:" + "a" * 24
OTHER = "did:plc:" + "b" * 24
WEB = "did:web:example.com"
KEY = "3n4xmoj7k2c26"
PAGE = f"https://bsky.app/profile/alice.example/post/{KEY}"
PDS = "https://pds.example"


def cid(name):
    return "bafkrei" + name * 20


def blob(name):
    return {"$type": "blob", "ref": {"$link": cid(name)}, "mimeType": "image/jpeg", "size": 9}


def file_url(name, did=DID, pds=PDS):
    return f"{pds}/xrpc/com.atproto.sync.getBlob?did={did.replace(':', '%3A')}&cid={cid(name)}"


def image_url(*args, **kw):
    return file_url(*args, **kw) + "#image"


def images(*names):
    return {"$type": "app.bsky.embed.images", "images": [{"alt": "", "image": blob(n)} for n in names]}


def video(name="v", **ratio):
    return {"$type": "app.bsky.embed.video", "video": blob(name), "aspectRatio": ratio}


def author(did=DID, name="Alice", labels=()):
    return {"did": did, "handle": "alice.example", "displayName": name, "labels": [{"val": v} for v in labels]}


def post(embed=None, *, view=None, by=None, text="第一行\n第二行"):
    return {"author": by or author(), "record": {"text": text, "embed": embed}, "embed": view}


def quote(embed, by=None):
    return {"record": {"author": by or author(OTHER, "Bob"), "value": {"text": "原帖", "embed": embed}}}


def identity_doc(endpoint, *, kind="AtprotoPersonalDataServer", ident="#atproto_pds"):
    return httpx.Response(200, json={"service": [{"id": ident, "type": kind, "serviceEndpoint": endpoint}]})


def answer(url, item, identity):
    if "resolveHandle" in url:
        return httpx.Response(200, json={"did": DID})
    if "getPosts" in url:
        return httpx.Response(200, json={"posts": [item] if item else []})
    if identity is not None:
        return identity
    return identity_doc(PDS + "/")


@pytest.fixture
def api(monkeypatch):
    calls = []
    probed = {"value": None}

    def install(item, *, probe=None, identity=None):
        probed["value"] = probe

        class Client:
            def __init__(self, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return None

            async def request(self, method, url, *, headers, params=None, **kw):
                calls.append((url, params))
                response = answer(url, item, identity)
                response.request = httpx.Request(method, url)
                return response

        monkeypatch.setattr(parser_base, "create_async_client", Client)
        return calls

    async def probe(url, headers=None):
        return probed["value"]

    monkeypatch.setattr(bluesky.mp4_probe, "probe", probe)
    return install


def parse(url=PAGE):
    return asyncio.run(parse_video_share_url(url))


def failure(url=PAGE):
    with pytest.raises(ParseError) as caught:
        parse(url)
    return caught.value


@pytest.mark.parametrize(
    ("url", "ref"),
    [
        (PAGE, ("alice.example", KEY)),
        (PAGE + "/?ref_src=embed", ("alice.example", KEY)),
        (f"https://bsky.app/profile/{DID}/post/{KEY}", (DID, KEY)),
        (f"https://bsky.app/profile/{DID.replace(':', '%3A')}/post/{KEY}", (DID, KEY)),
        ("https://bsky.app/profile/alice.example", None),
        ("https://bsky.app/profile/alice.example/feed/abc", None),
    ],
)
def test_post_links(url, ref):
    assert detect_source(url) == VideoSource.Bluesky
    assert bluesky.post_ref(url) == ref


def test_images_use_the_uploaded_files(api):
    calls = api(post(images("a", "b")))
    info = parse()
    assert [i.url for i in info.images] == [image_url("a"), image_url("b")]
    assert info.images[0].preview_url == f"https://cdn.bsky.app/img/feed_thumbnail/plain/{DID}/{cid('a')}"
    assert (info.source, info.title, info.author.name, info.notice) == ("bluesky", "第一行 第二行", "Alice", "")
    assert info.page_url == f"https://bsky.app/profile/{DID}/post/{KEY}" and not info.video_url
    assert calls[1][1] == {"uris": f"at://{DID}/app.bsky.feed.post/{KEY}"}
    assert calls[2][0] == f"https://plc.directory/{DID}"


def test_images_do_not_use_the_video_stream_quota(api):
    api(post(images("a")))
    image = parse().images[0]
    assert looks_like_image(image.url) and looks_like_image(image.preview_url)
    assert not looks_like_image(file_url("v"))
    assert not looks_like_image("https://example.com/movie.mp4?part=1#image")


def test_pds_with_explicit_port_keeps_blob_sandbox_path(api):
    endpoint = PDS + ":8443"
    api(post(images("a")), identity=identity_doc(endpoint, ident=DID + "#atproto_pds"))
    url = parse().images[0].url
    assert url == image_url("a", pds=endpoint)
    assert bluesky.is_blob_url(url)


def test_gallery_and_legacy_images(api):
    gallery = {"$type": "app.bsky.embed.gallery", "items": [{"image": blob("a")}, {"image": {"cid": cid("c")}}]}
    api(post(gallery))
    assert [i.url for i in parse().images] == [image_url("a"), image_url("c")]


def test_did_links_skip_the_handle_lookup(api):
    calls = api(post(images("a")))
    parse(f"https://bsky.app/profile/{DID}/post/{KEY}")
    assert not any("resolveHandle" in url for url, _ in calls)


def test_video_size_comes_from_the_file(api):
    api(post(video(width=16, height=9)), probe=FormatInfo(width=1920, height=1080, fps=30, codec="H.264"))
    info = parse()
    assert info.video_url == file_url("v") and not info.images
    assert (info.width, info.height, info.video_fps, info.video_codec) == (1920, 1080, 30, "H.264")
    assert info.cover_url == f"https://video.bsky.app/watch/{DID}/{cid('v')}/thumbnail.jpg"


@pytest.mark.parametrize(("ratio", "size"), [((1080, 1620), (1080, 1620)), ((16, 9), (0, 0))])
def test_video_without_metadata_only_trusts_real_sizes(api, ratio, size):
    api(post(video(width=ratio[0], height=ratio[1])))
    info = parse()
    assert (info.width, info.height) == size


def test_own_media_wins_over_the_quoted_post(api):
    own = {"$type": "app.bsky.embed.recordWithMedia", "media": images("a"), "record": {}}
    api(post(own, view={"record": quote(images("q"))}))
    info = parse()
    assert [i.url for i in info.images] == [image_url("a")] and info.author.name == "Alice" and not info.notice


@pytest.mark.parametrize("wrapped", [False, True])
def test_text_only_quote_uses_the_quoted_post(api, wrapped):
    view = {"record": quote(images("q"))} if wrapped else quote(images("q"))
    api(post(view=view))
    info = parse()
    assert [i.url for i in info.images] == [image_url("q", OTHER)]
    assert info.author.name == "Bob" and info.title == "原帖" and info.notice == bluesky.QUOTED
    assert info.page_url == f"https://bsky.app/profile/{DID}/post/{KEY}"


@pytest.mark.parametrize(
    "identity",
    [
        httpx.Response(500),
        httpx.Response(200, text="<html>"),
        identity_doc("http://pds.example"),
        identity_doc(PDS, kind="OtherService"),
        identity_doc(PDS + "/files"),
        identity_doc(PDS + "?mode=proxy"),
        identity_doc(PDS + "#files"),
        identity_doc("https://user@pds.example"),
        identity_doc(PDS + ":65536"),
    ],
)
def test_unknown_server_falls_back_to_the_official_entry(api, identity):
    api(post(images("a")), identity=identity)
    assert parse().images[0].url == image_url("a", pds="https://bsky.social")


def test_did_web_accounts_read_their_own_document(api):
    calls = api(post(images("a"), by=author(WEB)))
    assert parse().images[0].url == image_url("a", WEB)
    assert calls[-1][0] == "https://example.com/.well-known/did.json"


@pytest.mark.parametrize(
    ("item", "reason"),
    [
        (None, "deleted"),
        (post(), "empty"),
        (post({"$type": "app.bsky.embed.external", "external": {"uri": "https://example.com"}}), "empty"),
        (post(images("a"), by=author(labels=["!no-unauthenticated"])), "restricted"),
        (post(view=quote(images("q"), author(OTHER, labels=["!no-unauthenticated"]))), "restricted"),
        (post(view={"record": {"$type": "app.bsky.embed.record#viewNotFound", "notFound": True}}), "empty"),
    ],
)
def test_unavailable_posts_explain_why(api, item, reason):
    api(item)
    assert failure().reason == reason


def test_profiles_are_rejected_without_a_request(api):
    calls = api(post(images("a")))
    assert failure("https://bsky.app/profile/alice.example").reason == "unsupported" and not calls
