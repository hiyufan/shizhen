# Usage and supported platforms

[Back to README](../README.en.md) · [简体中文](usage.md)

[Features](#features) · [Supported platforms](#supported-platforms) · [Music covers](#qq-music-and-netease-cloud-music-cover-downloader) · [Other assets](#steam-assets-hoyoplay-wallpapers-and-apple-music-artwork)

## Features

### Extraction

- Original watermark-free video streams
- Original Xiaohongshu images, commonly 1920×2560
- Douyin HD H.265 video and separate background music
- Douyin live room stream addresses (FLV / HLS) for each quality plus the original push stream, for your own player
- Server-side merging for the HD formats actually supplied by YouTube and Bilibili
- Video results lead with one download button; quality, GIF, Live Photo and image options sit in a row of tabs that open one at a time. The image tab saves the cover or a screenshot of the current frame, re-captured from the highest directly playable quality as PNG in the browser
- Live Photo detection and packaging for an entire post
- QQ Music / NetEase Cloud Music song, album and playlist cover extraction
- Media proxy for browser playback when direct requests return 403
- Errors classified as deleted content, login required, rate limited, and more

### Conversion

- **GIF**: up to 30 seconds, 5–30 fps, 160–960 px wide, 0.5–3× speed, two-pass palette encoding
- **iPhone Live Photo**: up to 10 seconds, paired JPG + MOV, with `ContentIdentifier` written to both files and verified by reading it back
- **Android Motion Photo**: JPG with an embedded MP4, Motion Photo + MicroVideo XMP metadata
- **Original packaging**: remux platform Live Photos without re-encoding
- **Local videos**: upload and convert files up to 300 MB
- **Animated music covers**: decode the actual image format and convert to GIF, Live Photo or Android Motion Photo

### Website

- Minimal editorial design with full mobile support
- Self-hosted fonts; no external requests for page assets
- Tool pages and tutorials with JSON-LD structured data
- Public deployment protections: rate limits, quotas, signatures, SSRF prevention, CSP
- Docker runs as a non-root user
- Automatic yt-dlp updates to keep up with platform changes
- Admin statistics at `/stats`: hourly / daily usage, platform success rates, and failure reasons

## Supported platforms

| Platform | Video | Image galleries | Live Photos | Quality | Notes |
|---|:-:|:-:|:-:|---|---|
| Douyin | ✅ | ✅ | ✅ | 720p–1080p, H.265 | Background music can be downloaded separately; [live stream tool](https://ynvan.com/douyin-live-stream): a room that is currently live returns FLV / HLS stream addresses for each quality, without downloading or recording |
| Xiaohongshu (RedNote) | ✅ | ✅ | ✅ | Highest available | Links need a valid `xsec_token`; copy a fresh share link before use |
| Kuaishou | ✅ | ✅ | – | Platform default | |
| YouTube | ✅ | – | – | Readable direct URLs; merges the HD formats actually returned | Docker includes a native session / SABR fallback |
| X (Twitter) | ✅ | ✅ | – | Highest bitrate | fxtwitter fallback for sensitive posts |
| Bilibili | ✅ | ✅ | ✅ | 480p direct URLs; server-side merging at 720p / 1080p | Supports b23.tv and bili2233.cn short links, images and Live Photos in dynamic posts; anime series and movies are not supported |
| Instagram | ✅ | ✅ | – | Platform default | [Tool](https://ynvan.com/instagram); original images from carousel posts, including posts mixing images and videos |
| Threads | ✅ | ✅ | – | Platform default | [Tool](https://ynvan.com/threads); post links and `/share/` short links; the largest image of each carousel item; text-only quote posts can provide public quoted media with the original author credited |
| Bluesky | ✅ | ✅ | – | Files as uploaded | [Tool](https://ynvan.com/bluesky); single post links, up to 10 images; text-only quote posts use the quoted post with the original author credited; self-hosted accounts work; accounts limited to signed-in users are not parsed |
| Pinterest | ✅ | ✅ | – | Largest size actually supplied | [Tool](https://ynvan.com/pinterest-download); public individual Pins, pin.it short links and ordered mixed carousels; no bulk boards or account collections, no fixed 4K / 8K promise |
| Wallpaper Engine | Embedded MP4 | Embedded images, TEX to PNG | – | Actual local assets | [Tool](https://ynvan.com/wallpaper-engine); local PKG / TEX upload, individual downloads or ZIP; no full Workshop downloads or scene rendering; up to 128 MB / 100 assets, subject to instance quotas |
| QQ Music | Animated artwork | Song, album, playlist and music video covers | – | Album source file when verified; 1000px for playlists | [Tool](https://ynvan.com/qq-music-cover); square and full-original MP4 when available; GIF / Live Photo conversion; no song audio |
| NetEase Cloud Music | – | Cover art and public post images | – | Original dimensions supplied by the platform | Song, album, playlist and individual post share links; download animated covers in their original format or convert to GIF / Live Photo / Motion Photo |
| Huawei Music | Animated WebP / converted MP4 | Cover art | – | Original public assets; tested animations are 1000×1000 | [Tool](https://ynvan.com/huawei-music-cover); song and album shares; playlists show a paginated song directory; keep the WebP, download a converted silent MP4, or convert to GIF / Live Photo / Motion Photo; [verified scope](huawei-music-cover.md) |
| Jimeng, Doubao | ✅ | Video cover | – | Shared file | [AI videos](https://ynvan.com/ai-video-download) for individual public video links. Platform labels are preserved. Chats and collections are excluded. |
| Steam | ✅ | Original screenshots, GIF / APNG assets | – | Original assets supplied by Steam | Store game pages (screenshots and main trailer), Points Shop items, per-game pages and paginated avatar and frame lists, Community items, profiles (avatar, frame, backgrounds); animated avatars, transparent frames, stickers and MP4 / WebM backgrounds; animations can be converted |
| HoYoPlay | ✅ | Current launcher wallpapers | – | Original assets supplied by the platform | Choose one of four games for current China-launcher backgrounds; available videos can be converted; no historical archive |
| Wuthering Waves | Current background video | First frame or still | – | Current international launcher assets | [Tool](https://ynvan.com/wuthering-waves-wallpaper); no historical archive; video converts to all three formats |
| MiYouShe | – | Body images and GIFs | – | Platform-provided original files | [Tool](https://ynvan.com/miyoushe-images); single posts, excluding profiles, comments and HoYoLAB; GIF conversion available |
| Bilibili themes & collections | Public videos | Public images | – | Current public assets | [Tool](https://ynvan.com/bilibili-assets); individual downloads and conversion; no account unlocks; SVGA from public animation fields can be rendered |
| 7TV / BetterTTV / FrankerFaceZ | – | Public emotes | – | Official CDN files | [Tool](https://ynvan.com/stream-emotes); individual emotes and bounded public sets, with animation conversion |
| LINE Store | – | Public sticker previews | – | Original PNG / APNG | [Tool](https://ynvan.com/line-stickers); public previews only, with a notice when only the cover is available, no purchased content, audio or custom text generation |
| Signal | – | Public share packs | – | Actual WebP / PNG / GIF | [Tool](https://ynvan.com/signal-stickers); complete public share URL required; no account credentials, authenticated decryption and temporary asset references |
| Noto Animated Emoji | – | Official emoji animations | – | WebP / GIF / Lottie | [Tool](https://ynvan.com/animated-emoji); WebP conversion, Google attribution under CC BY 4.0; Lottie files above existing bounds are download-only |
| SVGA / PAG / VAP / Spine | Rendered MP4 | Transparent frames | – | Bounded rendering | [SVGA](https://ynvan.com/svga-to-gif), [other formats](https://ynvan.com/animation-converter); public file URLs or uploads; Spine region attachments only, complex constraints / meshes rejected |
| Telegram stickers | – | TGS / WebP | – | Publicly cataloged files | [Tool](https://ynvan.com/telegram-stickers); no credentials; TGS converts to transparent GIF / Live Photo / Motion Photo; excludes private assets and complete live coverage |
| WeChat Channels | Public videos | Public preview covers | – | Actual file quality; provider quality labels are not trusted | [Tool](https://ynvan.com/wechat-channels); official sph links; official preview identifies the post, Aiys or BugPk supplies video; anonymous downloads and conversion; falls back to covers when unavailable |
| Discord | – | Public catalog stickers | – | Actual APNG / Lottie JSON catalog format | [Tool](https://ynvan.com/discord-stickers); public pack store or ID links and matching sticker asset URLs; individual downloads, transparent GIF / Live Photo / Motion Photo conversion; no private server or chat access |
| Apple Music | Animated artwork | Cover art | – | Images at source-reported dimensions; highest available video variant | Public song, album and playlist artwork; animations shown when available; no song audio |
| Pixiv | MP4 composed from Ugoira | Illustration / manga originals and frame ZIPs | – | Platform-provided images and playback frames | [Images and novels](https://ynvan.com/pixiv-download), [animation](https://ynvan.com/pixiv-ugoira); novel TXT, covers and inserted images are separate. Artist, series, tag, ranking and Collections directories are paged. Conversion ≤600 frames / 30 seconds, with size and pixel limits; no account credentials |
| Pixiv Sketch | – | Public post originals | – | Returned original images | [Tool](https://ynvan.com/pixiv-sketch); post links and paged artist directories; no live streams, private or age-restricted content |
| Weibo | ✅ | ✅ | ✅ | All playback tiers supplied by the platform | Single posts, video pages and app share links; original gallery images; Live Photos packaged without re-encoding; live streams and replays are not supported |
| Toutiao | ✅ | Micro-post images | – | Largest size the page provides | App share links, video pages and micro-posts; videos are extracted by yt-dlp; articles are not supported yet |
| Baidu Tieba | ✅ | ✅ | – | Originals stored by the platform | [Tool](https://ynvan.com/tieba); single thread links, author's own images and videos from their first 90 posts; excludes replies, forum pages and profiles |
| Xiaoheihe (HeyBox) | – | ✅ | – | Originals stored by the platform | [Tool](https://ynvan.com/xiaoheihe); image posts whose text is public on the web only, GIFs stay animated; other posts are reported as unavailable, no videos |
| TikTok | Public videos | Public photo posts | – | Actual supplied formats | [Tool](https://ynvan.com/tiktok); access restrictions may apply |
| WeChat article media | Public videos | Article images | – | Available source files | [Tool](https://ynvan.com/wechat-article); extracts media, not full article text or embedded Channels posts |
| Eslite | Direct MP4, embedded YouTube videos on demand | Gallery and product description | – | Originals or the largest available size | [Tool](https://ynvan.com/eslite-images) for a single product |
| Xianyu | Available item video | Public item images | – | Platform files, including existing watermarks | [Tool](https://ynvan.com/xianyu-images); individual public items; excludes Taobao and Tmall |
| Telegram public posts | Available web video | Web preview images | – | Images up to 800px on the long edge | [Tool](https://ynvan.com/telegram-post-download); individual public posts; private or protected media and oversized web video are unavailable |
| Xigua, Pipixia, AcFun, TikTok, … | ✅ | Partial | – | | [Chinese short videos](https://ynvan.com/short-video-download), [CCTV / Tencent / Sohu](https://ynvan.com/public-video-download), [more international sites](https://ynvan.com/more-video-sites); see the [coverage inventory](seo-coverage.md) |

> Extraction depends on each platform's web structure and may temporarily break when it changes. Upstream parse-video-py is updated frequently. Port relevant fixes into `parser/` by comparing changes; do not overwrite local parsers wholesale. See [Contributing](development.en.md#contributing).

## QQ Music and NetEase Cloud Music cover downloader

Paste a song, album or playlist share link to extract its artwork. **A playlist link returns the playlist’s own cover, not the album cover of its first track.** No browser extension or sign-in to this app is needed.

| What you need | Tool and result |
|---|---|
| QQ Music song / album / playlist cover | [QQ Music cover downloader](https://ynvan.com/qq-music-cover): verifies album source files first; a tested source was 2048px. Falls back to available HD variants; playlists currently request 1000px |
| NetEase Cloud Music original cover | [NetEase cover downloader](https://ynvan.com/netease-music-cover): save the dimensions actually supplied by the platform |
| Animated playlist cover | Keep the original animated WebP / GIF, identifying the actual format even when its URL ends in `.jpg` |
| Animated artwork to GIF / Live Photo | Convert directly after extraction to GIF, an iPhone Live Photo bundle or Android Motion Photo; see the [guide](https://ynvan.com/guide/music-cover-download) |

For example, paste `https://music.163.com/playlist?id=14005122656` to extract that playlist’s animated cover and make a GIF. Still covers remain still images. This feature does not download song audio or batch-download artwork for every playlist track.

An iPhone webpage cannot write a Live Photo directly into Photos. Import paired JPG + MOV files on a Mac, or save the video and convert it with a phone app. Android Motion Photos require a compatible gallery.

## Steam assets, HoYoPlay wallpapers and Apple Music artwork

| Need | Online tool and output |
|---|---|
| Steam animated avatars, transparent frames and stickers | [Steam assets](https://ynvan.com/steam-assets): paste an individual `/reward/` item link, keep GIF / APNG or convert to transparent GIF; [guide](https://ynvan.com/guide/steam-animated-assets) |
| Steam background videos | Download the supplied MP4 / WebM, or trim it into a GIF or Live Photo |
| Genshin, Star Rail, ZZZ and Honkai Impact 3rd launcher backgrounds | [HoYoPlay wallpapers](https://ynvan.com/hoyoplay-wallpaper): choose a game and save current public China-launcher stills and available videos; [guide](https://ynvan.com/guide/hoyoplay-wallpaper-download) |
| Apple Music still and animated artwork | [Apple Music artwork](https://ynvan.com/apple-music-cover): song, album or playlist links; save public animations as MP4 or convert to GIF / Live Photo |

Steam’s large preview may be still; this tool selects its public animation file, including APNGs named `.png`. Saving media does not unlock items in a Steam account. HoYoPlay reads current assets without a historical archive. Apple Music extracts public artwork only, without song audio. Animated asset availability depends on the current platform response.

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="screenshot-convert.png" alt="Conversion panel: select a clip on the thumbnail strip and create a Live Photo"></td>
    <td width="50%"><img src="screenshot-guide.png" alt="Tutorial page"></td>
  </tr>
  <tr>
    <td align="center"><sub>Turn a clip from any video into a Live Photo and choose its cover frame</sub></td>
    <td align="center"><sub>Each tutorial answers a specific question</sub></td>
  </tr>
</table>

## Special animation files

Upload SVGA, PAG, VAP or a Spine ZIP containing JSON, atlas and all images. Choose an animation after a Spine upload. Rendered animations can be downloaded as MP4 or converted into transparent GIF, Live Photo or Motion Photo. Transparency is preserved in GIF; photos use ordinary video frames. Ordinary MP4 uploads also detect VAP metadata.

Self-hosted rendering requires `python -m pip install -e ".[web,cli,animations]"` and `playwright install --with-deps chromium`; the Web image includes these dependencies. SVGA / PAG input is limited to 8 MiB, VAP / Spine to 32 MiB; rendering also has frame, duration, pixel, memory and timeout limits. SVGA audio, PAG fonts, VAP external fusion resources and complex Spine features are explicitly rejected. See [implementation and verified scope](media-assets.md#本轮实现与验证).
