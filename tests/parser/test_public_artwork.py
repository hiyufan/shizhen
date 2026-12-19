"""公开素材接口离线回放：精确匹配目标，保留真实媒体格式，不请求账号或音频。"""

import json

import httpx
import pytest

from qiuyuantu import parser
from qiuyuantu.parser import base, image_probe
from qiuyuantu.parser.applemusic import AppleMusic, page_url
from qiuyuantu.parser.base import VideoSource
from qiuyuantu.parser.errors import ParseError
from qiuyuantu.parser.hoyoplay import API, GAMES, HoYoPlay, game_from_url, game_url
from qiuyuantu.parser.steam import CDN, Steam, asset_url, reward_id, shared_file_id
from qiuyuantu.parser.steam_links import classify_link
from qiuyuantu.parser.ytdlp import YtDlp

STEAM_PAGE = "https://store.steampowered.com/points/shop/app/42/reward/100"
STEAM_API = "https://api.steampowered.com/ILoyaltyRewardsService/QueryRewardItems/v1/"
APPLE_PAGE = "https://music.apple.com/us/album/example/100"
APPLE_IMAGE = "https://is1-ssl.mzstatic.com/image/thumb/art/{w}x{h}.{f}"
APPLE_VIDEO = "https://mvod.itunes.apple.com/example/master.m3u8"
HOYO_IMAGE = "https://launcher-webstatic.mihoyo.com/background.webp"
HOYO_VIDEO = "https://launcher-webstatic.mihoyo.com/background.webm"


@pytest.fixture
def public_http(monkeypatch):
    routes, calls = {}, []

    def handle(request):
        calls.append(request)
        reply = routes[str(request.url).split("?")[0]]
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(200, json=reply) if isinstance(reply, dict) else httpx.Response(200, text=reply)

    def client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(base, "create_async_client", client)

    async def unverified(*_args):
        return None

    monkeypatch.setattr(image_probe, "probe", unverified)
    return routes, calls


async def test_jimeng_selects_only_the_shared_creation(public_http):
    routes, calls = public_http
    short = "https://jimeng.jianying.com/s/abc"
    routes[short] = httpx.Response(302, headers={"location": "/activities/reflux/mproject?id=123&share_token=test"})
    metadata = {
        "video_id": "123",
        "download_info": {"url": "https://v.jimeng.com/download.mp4"},
        "video_url": "https://v.jimeng.com/preview.mp4",
        "cover_url": "https://p.byteimg.com/cover.jpg",
    }
    page = {"creation": {"metadata": metadata}, "recommend_list": [{"metadata": {"video_id": "123"}}]}
    routes["https://jimeng.jianying.com/luckycat/cn/jianying/campaign/v1/dreamina/share/landing_page"] = {
        "err_no": 0,
        "data": {"page_info": page},
    }
    info = await parser.parse_video_share_url(short)
    assert (info.source, info.video_url, info.cover_url) == (
        "jimeng",
        "https://v.jimeng.com/download.mp4",
        metadata["cover_url"],
    )
    assert json.loads(calls[1].content) == {"item_id": "123", "query_params": {"id": "123", "share_token": "test"}}
    metadata["video_id"] = "456"
    with pytest.raises(ParseError, match="未公开"):
        await parser.parse_video_share_url(short)


async def test_doubao_uses_video_share_only(public_http):
    routes, calls = public_http
    vid = "a" * 32
    link = f"https://www.doubao.com/video-sharing?share_id=123&video_id={vid}&creation_id=456"
    play = {"main": "https://v9-videoweb.doubao.com/movie.mp4", "width": 720, "height": 1280}
    routes["https://www.doubao.com/creativity/share/get_video_share_info"] = {"code": 0, "data": {"play_info": play}}
    info = await parser.parse_video_share_url(link)
    assert (info.source, info.video_url, info.width, info.height) == ("doubao", play["main"], 720, 1280)
    assert calls[0].url.params["device_platform"] == "web"
    assert json.loads(calls[0].content) == {"share_id": "123", "vid": vid, "creation_id": "456"}
    with pytest.raises(ParseError, match="聊天链接"):
        await parser.parse_video_share_url("https://www.doubao.com/chat/123")
    assert len(calls) == 1
    play["main"] = "https://doubao.com.invalid/video.mp4"
    with pytest.raises(ParseError, match="媒体地址无效"):
        await parser.parse_video_share_url(link)


def steam_item(*, animated=True, kind=14):
    return {
        "appid": 42,
        "defid": 100,
        "community_item_class": kind,
        "community_item_data": {
            "item_title": "Example",
            "animated": animated,
            "item_image_small": "animation.png",
            "item_image_large": "still.jpg",
            "item_movie_mp4": "",
            "item_movie_webm": "",
        },
    }


@pytest.mark.parametrize("kind", [12, 14, 15])
async def test_steam_uses_animation_instead_of_large_still(public_http, kind):
    routes, calls = public_http
    item = steam_item(kind=kind)
    if kind == 15:
        item["community_item_data"]["item_image_small"] = "avatar.gif"
    routes[STEAM_API] = {"response": {"definitions": [item]}}
    info = await Steam().parse_share_url(STEAM_PAGE)
    assert info.cover_url == f"{CDN}/42/" + ("avatar.gif" if kind == 15 else "animation.png")
    assert info.images[0].url == info.cover_url and not info.video_url
    assert json.loads(calls[0].url.params["input_json"])["definitionids"] == [100]
    assert len(calls) == 1 and "cookie" not in calls[0].headers
    assert parser.detect_source(STEAM_PAGE) == VideoSource.Steam


async def test_steam_preserves_static_art_and_both_video_containers(public_http):
    routes, _ = public_http
    item = steam_item(animated=False)
    item["community_item_data"].update(item_movie_mp4="46/movie/asset.mp4", item_movie_webm="46/movie/asset.webm")
    routes[STEAM_API] = {"response": {"definitions": [item]}}
    info = await Steam().parse_share_url(STEAM_PAGE)
    assert info.cover_url.endswith("/still.jpg") and info.video_url.endswith("/46/movie/asset.mp4")
    assert info.formats[0].url.endswith(".webm") and info.formats[0].ext == "webm"


@pytest.mark.parametrize("field", ["defid", "appid"])
async def test_steam_does_not_return_a_different_item(public_http, field):
    routes, _ = public_http
    item = steam_item()
    item[field] = 999
    routes[STEAM_API] = {"response": {"definitions": [item]}}
    with pytest.raises(ParseError, match="这个物品"):
        await Steam().parse_share_url(STEAM_PAGE)


@pytest.mark.parametrize(
    "url",
    [
        "https://store.steampowered.com/points/shop/",
        "https://store.steampowered.com/app/42",
        "https://store.steampowered.com.evil.test/points/shop/reward/100",
        "file:///points/shop/reward/100",
    ],
)
def test_steam_requires_an_individual_reward(url):
    with pytest.raises(ParseError):
        reward_id(url)


@pytest.mark.parametrize(
    ("url", "defid", "app"),
    [
        ("https://store.steampowered.com/points/shop/reward/100", "100", ""),
        ("https://store.steampowered.com/points/shop//reward/100", "100", ""),
        ("https://store.steampowered.com/points/shop/app/42/reward/100", "100", "42"),
        ("https://store.steampowered.com/points/shop/c/summer-sale/reward/100", "100", ""),
        ("https://store.steampowered.com/points/shop/c/avatar/cluster/0/reward/100", "100", ""),
        # 个人点数页进入某个奖励：路径里是 steamid64，不是 appid
        ("https://store.steampowered.com/points/profile/76561199629689243/reward/100", "100", ""),
    ],
)
def test_steam_accepts_shop_and_profile_reward_links(url, defid, app):
    assert reward_id(url) == (defid, app)


async def test_steam_parses_a_profile_reward_link(public_http):
    routes, _ = public_http
    routes[STEAM_API] = {"response": {"definitions": [steam_item()]}}
    url = "https://store.steampowered.com/points/profile/76561199629689243/reward/100"
    info = await Steam().parse_share_url(url)
    assert info.cover_url == f"{CDN}/42/animation.png"


STEAM_SHARED = "https://steamcommunity.com/sharedfiles/filedetails/"
STEAM_FILE_API = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"
UGC = "https://images.steamusercontent.com/ugc/2038476557504705225/EC7AF268A714656525D17A4469D0199FD22713D8/"
UGC_2 = "https://images.steamusercontent.com/ugc/2038476557504705226/AC7AF268A714656525D17A4469D0199FD22713D8/"
STEAM_ARTWORK = f"""
<div class="workshopItemTitle"> \t\u3164</div>
<div class="friendBlockContent">
\t\t\t\tHakuna &amp; Matata<br>
<img id="ActualMedia" src="{UGC}?imw=5000&imh=5000&ima=fit&impolicy=Letterbox">
<a href="{UGC}?imw=637&amp;imh=358"></a><img src="{UGC_2}?imw=512">
"""


@pytest.mark.parametrize(
    ("url", "ident"),
    [
        ("https://steamcommunity.com/sharedfiles/filedetails/?id=2924226192", "2924226192"),
        ("https://steamcommunity.com/workshop/filedetails/?id=42&searchtext=", "42"),
        ("https://steamcommunity.com/sharedfiles/filedetails/?id=abc", ""),
        ("https://steamcommunity.com/app/42/videos/", ""),
        ("https://steamcommunity.com.evil.test/sharedfiles/filedetails/?id=42", ""),
    ],
)
def test_steam_recognizes_community_item_pages(url, ident):
    assert shared_file_id(url) == ident


async def test_steam_artwork_returns_original_images_without_resize_parameters(public_http):
    routes, calls = public_http
    routes[STEAM_SHARED] = STEAM_ARTWORK
    url = "https://steamcommunity.com/sharedfiles/filedetails/?id=2924226192"
    assert parser.detect_source(url) == VideoSource.Steam
    info = await Steam().parse_share_url(url)
    assert [image.url for image in info.images] == [UGC, UGC_2]
    assert info.cover_url == UGC and info.video_url == ""
    assert info.title == "Steam" and info.author.name == "Hakuna & Matata"
    assert calls[-1].headers["Accept-Language"]


async def test_steam_missing_community_item_is_reported_as_deleted(public_http):
    routes, _ = public_http
    routes[STEAM_SHARED] = httpx.Response(500, text="error")
    with pytest.raises(ParseError) as caught:
        await Steam().parse_share_url("https://steamcommunity.com/sharedfiles/filedetails/?id=1")
    assert caught.value.reason == "deleted"


async def test_steam_rate_limited_workshop_item_uses_public_file_api(public_http):
    routes, calls = public_http
    routes[STEAM_SHARED] = httpx.Response(429)
    detail = {"publishedfileid": "7", "result": 1, "title": "3.1", "preview_url": UGC}
    routes[STEAM_FILE_API] = {"response": {"publishedfiledetails": [detail]}}
    info = await Steam().parse_share_url("https://steamcommunity.com/sharedfiles/filedetails/?id=7")
    assert [image.url for image in info.images] == [UGC] and info.title == "3.1"
    assert calls[-1].method == "POST" and b"publishedfileids%5B0%5D=7" in calls[-1].content


@pytest.mark.parametrize("detail", [{"publishedfileid": "7", "result": 9}, {"publishedfileid": "8", "result": 1}])
async def test_steam_rate_limited_artwork_is_reported_as_blocked(public_http, detail):
    routes, _ = public_http
    routes[STEAM_SHARED] = httpx.Response(429)
    routes[STEAM_FILE_API] = {"response": {"publishedfiledetails": [detail | {"preview_url": UGC}]}}
    with pytest.raises(ParseError) as caught:
        await Steam().parse_share_url("https://steamcommunity.com/sharedfiles/filedetails/?id=7")
    assert caught.value.reason == "blocked"


@pytest.mark.parametrize(
    ("url", "handed"),
    [
        # 视频类作品是 YouTube 外链
        (
            "https://steamcommunity.com/sharedfiles/filedetails/?id=7",
            "https://steamcommunity.com/sharedfiles/filedetails/?id=7",
        ),
        ("https://steamcommunity.com/broadcast/watch/1", "https://steamcommunity.com/broadcast/watch/1"),
    ],
)
async def test_steam_community_videos_still_use_ytdlp(public_http, monkeypatch, url, handed):
    routes, _ = public_http
    routes[STEAM_SHARED] = "<div>no images</div>"
    seen = []

    async def ytdlp(self, share_url):
        seen.append(share_url)
        return base.VideoInfo("https://cdn.test/video.mp4", "")

    monkeypatch.setattr(YtDlp, "parse_share_url", ytdlp)
    info = await Steam().parse_share_url(url)
    assert seen == [handed] and info.video_url == "https://cdn.test/video.mp4"


@pytest.mark.parametrize("name", ["../private", "https://evil.test/a", "/x.png", "a//b", "x?query", "a/./b"])
def test_steam_rejects_untrusted_asset_paths(name):
    with pytest.raises(ParseError):
        asset_url(42, name)


@pytest.mark.parametrize(
    ("url", "kind", "ident"),
    [
        ("https://store.steampowered.com/app/730/CounterStrike_2/", "app", "730"),
        ("https://store.steampowered.com/app/1245620/ELDEN_RING/?snr=1_7_15__13", "app", "1245620"),
        ("https://store.steampowered.com/agecheck/app/292030/", "app", "292030"),
        ("http://store.steampowered.com/app/730", "app", "730"),
        ("https://store.steampowered.com/points/shop/app/3339420", "points_app", "3339420"),
        ("https://store.steampowered.com/points/shop/app/42/reward/100", "reward", "100"),
        ("https://store.steampowered.com/points/profile/76561199629689243", "profile", "profiles/76561199629689243"),
        ("https://steamcommunity.com/id/gabelogannewell/", "profile", "id/gabelogannewell"),
        ("https://steamcommunity.com/profiles/76561199629689243", "profile", "profiles/76561199629689243"),
        ("https://www.steamcommunity.com/sharedfiles/filedetails/?id=42", "shared", "42"),
        ("https://steamcommunity.com/app/730/videos/", "community", ""),
        ("https://steamcommunity.com/broadcast/watch/1", "community", ""),
        ("https://s.team/a/730", "short", ""),
    ],
)
def test_steam_classifies_store_points_and_community_links(url, kind, ident):
    link = classify_link(url)
    assert (link.kind, link.ident) == (kind, ident)
    assert parser.detect_source(url) == VideoSource.Steam


@pytest.mark.parametrize(
    ("url", "hint"),
    [
        ("https://store.steampowered.com/points/shop/", "点数商店"),
        ("https://store.steampowered.com/points/shop/c/avatar/cluster/7", "点数商店"),
        ("https://store.steampowered.com/bundle/232/", "游戏商店页"),
        ("https://store.steampowered.com/search/?term=x", "游戏商店页"),
        ("https://steamcommunity.com/id/someone/inventory/", "库存"),
        ("https://steamcommunity.com/market/listings/730/AK-47", "市场"),
        ("https://store.steampowered.com.evil.test/app/730", "游戏商店页"),
        ("https://store.steampowered.com:8443/app/730", "完整"),
        ("ftp://store.steampowered.com/app/730", "完整"),
    ],
)
def test_steam_explains_pages_without_downloadable_media(url, hint):
    with pytest.raises(ParseError, match=hint) as caught:
        classify_link(url)
    assert caught.value.reason == "unsupported"


STORE_API = "https://store.steampowered.com/api/appdetails"
SHOT = "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/730/ss_" + "a" * 40
TRAILER = "https://video.fastly.steamstatic.com/store_trailers/730/1/abc/hls_264_master.m3u8"
TRAILER_MASTER = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080,FRAME-RATE=30,CODECS="avc1.640028"
1080/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720,FRAME-RATE=30,CODECS="avc1.64001f"
720/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2100000,RESOLUTION=1280x720,FRAME-RATE=30,CODECS="avc1.64001f"
720b/index.m3u8
"""


def store_app(**data):
    return {"730": {"success": True, "data": {"name": "Counter-Strike 2", "developers": ["Valve"]} | data}}


async def test_steam_store_page_returns_original_screenshots_and_main_trailer(public_http):
    routes, calls = public_http
    routes[STORE_API] = store_app(
        header_image="https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/730/header.jpg?t=1",
        screenshots=[
            {"path_full": SHOT + ".1920x1080.jpg?t=1"},
            {"path_full": "https://evil.test/ss_" + "b" * 40 + ".jpg"},
        ],
        movies=[{"hls_h264": TRAILER.replace("/1/", "/2/")}, {"highlight": True, "hls_h264": TRAILER + "?t=1"}],
    )
    routes[TRAILER] = TRAILER_MASTER
    info = await Steam().parse_share_url("https://store.steampowered.com/app/730/CounterStrike_2/")
    assert [image.url for image in info.images] == [SHOT + ".jpg"]
    assert info.cover_url.endswith("/730/header.jpg") and info.author.name == "Valve"
    # 只给主预告片；整页交给 yt-dlp 会把全部预告片都下载
    assert info.page_url == TRAILER + "?t=1" and info.notice
    assert [fmt.height for fmt in info.formats] == [1080, 720]
    assert all(not fmt.url and "[height=" in fmt.format_spec for fmt in info.formats)
    assert calls[0].url.params["appids"] == "730" and "cookie" not in calls[0].headers


async def test_steam_store_page_without_trailer_keeps_store_url(public_http):
    routes, _ = public_http
    routes[STORE_API] = store_app(screenshots=[{"path_full": SHOT + ".600x338.jpg"}])
    info = await Steam().parse_share_url("https://store.steampowered.com/agecheck/app/730/")
    assert info.formats == [] and not info.notice
    assert info.page_url == "https://store.steampowered.com/app/730/" and info.cover_url == SHOT + ".jpg"


@pytest.mark.parametrize(
    ("reply", "reason"),
    [({"730": {"success": False}}, "deleted"), (store_app(screenshots=[], movies=[]), "empty")],
)
async def test_steam_store_page_reports_missing_games(public_http, reply, reason):
    routes, _ = public_http
    routes[STORE_API] = reply
    with pytest.raises(ParseError) as caught:
        await Steam().parse_share_url("https://store.steampowered.com/app/730/")
    assert caught.value.reason == reason


@pytest.mark.parametrize(("path", "classes"), [("", [15, 14]), ("/cluster/0", [15]), ("/cluster/1", [14])])
async def test_steam_avatar_directory_keeps_category_when_paging(public_http, path, classes):
    routes, calls = public_http
    url = "https://store.steampowered.com/points/shop/c/avatar" + path
    rows = [steam_item(kind=14), steam_item(kind=15) | {"defid": 101, "appid": 7}]
    data = {"total_count": 205, "next_cursor": "A+/==", "definitions": rows}
    routes[STEAM_API] = {"response": data}
    page = await Steam().parse_share_url(url)
    assert page.content_kind == "directory" and page.entry_total == 205
    assert [entry.url for entry in page.entries] == [
        f"https://store.steampowered.com/points/shop/app/{row['appid']}/reward/{row['defid']}"
        for row in rows
        if row["community_item_class"] in classes
    ]
    assert page.next_page_url == url + "?cursor=A%2B%2F%3D%3D"
    data["next_cursor"] = "*"
    last = await Steam().parse_share_url(page.next_page_url)
    query = json.loads(calls[1].url.params["input_json"])
    assert query["community_item_classes"] == classes and query["cursor"] == "A+/=="
    assert not last.next_page_url


async def test_steam_points_app_lists_rewards_as_a_directory(public_http):
    routes, calls = public_http
    other = steam_item() | {"appid": 7, "defid": 101}
    routes[STEAM_API] = {"response": {"total_count": 12, "definitions": [steam_item(), other]}}
    info = await Steam().parse_share_url("https://store.steampowered.com/points/shop/app/42/")
    assert info.content_kind == "directory" and info.entry_total == 12
    assert [(entry.url, entry.kind) for entry in info.entries] == [
        ("https://store.steampowered.com/points/shop/app/42/reward/100", "reward")
    ]
    assert info.cover_url == f"{CDN}/42/animation.png"
    assert json.loads(calls[0].url.params["input_json"])["appids"] == [42]


PROFILE_XML = """<?xml version="1.0"?><profile><steamID64>76561199629689243</steamID64>
<steamID><![CDATA[Example &amp; Co]]></steamID>
<avatarFull><![CDATA[https://avatars.fastly.steamstatic.com/{sha}_full.jpg]]></avatarFull></profile>""".replace(
    "{sha}", "c" * 40
)
EQUIPPED_API = "https://api.steampowered.com/IPlayerService/GetProfileItemsEquipped/v1/"
ITEM = "items/42/" + "d" * 40


async def test_steam_profile_returns_avatar_and_equipped_items(public_http):
    routes, calls = public_http
    routes["https://steamcommunity.com/id/example/"] = PROFILE_XML
    routes[EQUIPPED_API] = {
        "response": {
            "animated_avatar": {"image_small": ITEM + ".gif", "image_large": ITEM + ".png"},
            "avatar_frame": {"image_small": "../evil.png"},
            "profile_background": {"image_large": ITEM + ".jpg", "movie_webm": ITEM + ".webm"},
            "mini_profile_background": {"image_large": ITEM + ".png"},
        }
    }
    info = await Steam().parse_share_url("https://steamcommunity.com/id/example")
    images = "https://shared.fastly.steamstatic.com/community_assets/images/"
    assert [(asset.label, asset.kind, asset.url) for asset in info.assets] == [
        ("头像", "image", f"https://avatars.fastly.steamstatic.com/{'c' * 40}_full.jpg"),
        ("动态头像", "animation", images + ITEM + ".gif"),
        ("个人资料背景", "video", images + ITEM + ".webm"),
        ("迷你资料背景", "image", images + ITEM + ".png"),
    ]
    assert info.assets[2].cover_url == images + ITEM + ".jpg" and info.assets[2].ext == "webm"
    assert info.title == "Example & Co" and info.page_url == "https://steamcommunity.com/profiles/76561199629689243/"
    assert calls[0].url.params["xml"] == "1" and calls[0].headers["Accept-Language"]
    assert calls[1].url.params["steamid"] == "76561199629689243"


async def test_steam_profile_keeps_avatar_when_item_api_fails(public_http):
    routes, _ = public_http
    routes["https://steamcommunity.com/profiles/76561199629689243/"] = PROFILE_XML
    routes[EQUIPPED_API] = httpx.Response(503)
    info = await Steam().parse_share_url("https://store.steampowered.com/points/profile/76561199629689243/")
    assert [asset.label for asset in info.assets] == ["头像"]


async def test_steam_missing_profile_is_reported_as_deleted(public_http):
    routes, _ = public_http
    routes["https://steamcommunity.com/id/nobody/"] = (
        "<response><error>The specified profile could not be found.</error>"
    )
    with pytest.raises(ParseError) as caught:
        await Steam().parse_share_url("https://steamcommunity.com/id/nobody/")
    assert caught.value.reason == "deleted"


async def test_steam_short_link_follows_redirect_before_classifying(public_http, monkeypatch):
    routes, _ = public_http
    routes[STORE_API] = store_app(screenshots=[{"path_full": SHOT + ".jpg"}])

    async def redirect(self, url, headers=None):
        return "https://store.steampowered.com/app/730/"

    monkeypatch.setattr(Steam, "redirect_target", redirect)
    info = await Steam().parse_share_url("https://s.team/a/730")
    assert info.cover_url == SHOT + ".jpg"


async def test_steam_unknown_community_pages_get_a_hint(public_http, monkeypatch):
    async def ytdlp(self, share_url):
        raise ParseError("unsupported", "Unsupported URL")

    monkeypatch.setattr(YtDlp, "parse_share_url", ytdlp)
    with pytest.raises(ParseError, match="Steam 社区里的单个作品") as caught:
        await Steam().parse_share_url("https://steamcommunity.com/discussions/")
    assert caught.value.reason == "unsupported"


def hoyo_response(*, video=True):
    return {
        "retcode": 0,
        "data": {
            "game_info_list": [
                {
                    "game": {"biz": "wrong_game"},
                    "backgrounds": [{"background": {"url": "https://evil.test/other.webp"}}],
                },
                {
                    "game": {"biz": "hkrpg_cn"},
                    "backgrounds": [
                        {
                            "background": {"url": HOYO_IMAGE},
                            "theme": {"url": HOYO_IMAGE},
                            "video": {"url": HOYO_VIDEO if video else ""},
                        },
                    ],
                },
            ]
        },
    }


@pytest.mark.parametrize("video", [False, True])
async def test_hoyoplay_selects_game_and_deduplicates_images(public_http, video):
    routes, calls = public_http
    routes[API] = hoyo_response(video=video)
    info = await HoYoPlay().parse_share_url(game_url("star-rail"))
    assert info.title == "崩坏：星穹铁道 · HoYoPlay"
    assert [i.url for i in info.images] == [HOYO_IMAGE]
    assert info.video_url == (HOYO_VIDEO if video else "")
    assert not info.formats and not info.images[0].live_photo_url
    assert calls[0].url.params["game_id"] == GAMES["star-rail"][1]
    assert "cookie" not in calls[0].headers
    assert parser.detect_source(game_url("star-rail")) == VideoSource.HoYoPlay


@pytest.mark.parametrize("url", [API, API + "?game_id=arbitrary", "https://evil.test" + API[API.index("/hyp/") :]])
def test_hoyoplay_only_accepts_known_games(url):
    with pytest.raises(ParseError):
        game_from_url(url)


async def test_hoyoplay_rejects_non_official_assets(public_http):
    routes, _ = public_http
    data = hoyo_response()
    data["data"]["game_info_list"][1]["backgrounds"][0]["video"]["url"] = "https://evil.test/video.webm"
    routes[API] = data
    with pytest.raises(ParseError, match="壁纸地址"):
        await HoYoPlay().parse_video_id("star-rail")


def apple_html(*, animated=True, tall=False, kind="containerDetailHeaderLockup", image=APPLE_IMAGE):
    item = {
        "title": "Selected work",
        "artwork": {"dictionary": {"url": image, "width": 3000, "height": 3000}},
        "subtitleLinks": [{"title": "Artist"}],
        "videoArtwork": {"dictionary": {"motionDetailSquare": {"video": APPLE_VIDEO}} if animated else {}},
        "tallVideoArtwork": {"dictionary": {"motionDetailTall": {"video": APPLE_VIDEO + "?tall=1"}} if tall else {}},
    }
    sections = [
        {"itemKind": "trackLockup", "items": [{"title": "Wrong track", "artwork": {"url": image}}]},
        {"itemKind": kind, "items": [item]},
    ]
    return (
        '<script id="serialized-server-data" type="application/json">'
        + json.dumps({"data": [{"data": {"sections": sections}}]})
        + "</script>"
    )


@pytest.mark.parametrize(
    ("canonical", "query", "kind", "animated"),
    [
        (APPLE_PAGE, "?i=200", "containerDetailHeaderLockup", True),
        ("https://music.apple.com/us/song/100", "", "songDetailHeader", False),
        ("https://music.apple.com/us/playlist/example/pl.abcdef", "", "containerDetailHeaderLockup", True),
    ],
)
async def test_apple_reads_work_header_not_first_track(public_http, canonical, query, kind, animated):
    routes, calls = public_http
    url = canonical + query
    routes[canonical] = apple_html(kind=kind, animated=animated)
    info = await AppleMusic().parse_share_url(url)
    assert info.title == "Selected work" and info.cover_url.endswith("/3000x3000.jpg")
    assert not info.video_url and not info.music_url
    assert info.page_url == canonical
    assert [str(request.url) for request in calls] == [canonical]
    assert bool(info.formats) is animated
    if animated:
        assert info.formats[0].format_spec == "apple-artwork:motionDetailSquare"
        assert info.formats[0].ext == "mp4" and not info.formats[0].url
    assert parser.detect_source(url) == VideoSource.AppleMusic


async def test_apple_missing_header_never_falls_back_to_track(public_http):
    routes, _ = public_http
    routes[APPLE_PAGE] = apple_html(kind="trackLockup")
    with pytest.raises(ParseError, match="公开封面"):
        await AppleMusic().parse_share_url(APPLE_PAGE)


async def test_apple_rejects_untrusted_artwork(public_http):
    routes, _ = public_http
    routes[APPLE_PAGE] = apple_html(image="https://127.0.0.1/private")
    with pytest.raises(ParseError, match="封面地址"):
        await AppleMusic().parse_share_url(APPLE_PAGE)


@pytest.mark.parametrize("square", [True, False])
async def test_apple_keeps_tall_artwork_from_its_separate_header_field(public_http, square):
    routes, _ = public_http
    routes[APPLE_PAGE] = apple_html(animated=square, tall=True)
    info = await AppleMusic().parse_share_url(APPLE_PAGE)
    assert [f.format_spec for f in info.formats] == (
        (["apple-artwork:motionDetailSquare"] if square else []) + ["apple-artwork:motionDetailTall"]
    )


async def test_apple_prefers_verified_lossless_pixels_and_uses_measured_size(public_http, monkeypatch):
    routes, _ = public_http
    routes[APPLE_PAGE] = apple_html()

    async def dimensions(url, headers):
        assert headers == {"Referer": "https://music.apple.com/"}
        return (2500, 2500)

    monkeypatch.setattr(image_probe, "probe", dimensions)
    info = await AppleMusic().parse_share_url(APPLE_PAGE)
    assert info.images[0].url.endswith("/3000x3000.png") and info.cover_url == info.images[0].url
    assert (info.width, info.height) == (2500, 2500)


@pytest.mark.parametrize("png_size", [None, (120, 120)])
async def test_apple_does_not_replace_a_large_jpeg_with_a_missing_or_placeholder_png(
    public_http, monkeypatch, png_size
):
    routes, _ = public_http
    routes[APPLE_PAGE] = apple_html()

    async def dimensions(url, _headers):
        return png_size if url.endswith(".png") else (3000, 3000)

    monkeypatch.setattr(image_probe, "probe", dimensions)
    info = await AppleMusic().parse_share_url(APPLE_PAGE)
    assert info.images[0].url.endswith("/3000x3000.jpg") and (info.width, info.height) == (3000, 3000)


async def test_apple_size_template_with_literal_jpeg_can_use_verified_png(public_http, monkeypatch):
    routes, _ = public_http
    routes[APPLE_PAGE] = apple_html(image=APPLE_IMAGE.replace("{f}", "jpg"))

    async def dimensions(_url, _headers):
        return (3000, 3000)

    monkeypatch.setattr(image_probe, "probe", dimensions)
    assert (await AppleMusic().parse_share_url(APPLE_PAGE)).cover_url.endswith("/3000x3000.png")


async def test_apple_independent_file_is_not_replaced_with_a_different_filename(public_http, monkeypatch):
    routes, _ = public_http
    image = "https://is1-ssl.mzstatic.com/image/source.jpg"
    routes[APPLE_PAGE] = apple_html(image=image)

    async def unexpected(*_args):
        raise AssertionError("独立文件不改写格式")

    monkeypatch.setattr(image_probe, "probe", unexpected)
    assert (await AppleMusic().parse_share_url(APPLE_PAGE)).cover_url == image


@pytest.mark.parametrize(
    "url",
    [
        "https://music.apple.com/us/artist/example/100",
        "https://music.apple.com.evil.test/us/album/100",
        "file:///us/album/100",
        "https://music.apple.com/us/album/../100",
    ],
)
def test_apple_requires_a_work_link(url):
    with pytest.raises(ParseError):
        page_url(url)
