<div align="center">

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/logo.svg">
  <source type="image/svg+xml" srcset="docs/logo-animated.svg">
  <img src="docs/logo-animated.gif" width="72" height="72" alt="Qiuyuantu">
</picture>

# Qiuyuantu · 求原图

Paste a share link to download images and videos, or turn a clip into a GIF, an iPhone Live Photo or an Android Motion Photo.

[![CI](https://github.com/hiyufan/shizhen/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/hiyufan/shizhen/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%2B-6BAFDF.svg)](pyproject.toml)
[![License](https://img.shields.io/badge/license-MIT-1a1815.svg)](LICENSE)

**[Try it online](https://ynvan.com/?utm_source=github&utm_medium=referral&utm_campaign=readme)** · [Run locally](#quick-start) · [Guides](https://ynvan.com/guides?utm_source=github&utm_medium=referral&utm_campaign=readme) · [Report a bug](https://github.com/hiyufan/shizhen/issues) · [简体中文](README.md)

</div>

<p align="center">
  <img src="docs/demo.webp" width="100%" alt="Demo: extract a YouTube video, then turn a four-second clip into a GIF">
</p>

## Supported platforms

- **Videos and galleries** from Douyin, Xiaohongshu, Kuaishou, Bilibili, Weibo, WeChat Channels, YouTube, X, Instagram and more. For Live Photos, you can download the original image and video together.
- **Product images** from Xianyu and Eslite. Paste an Eslite product link to save book covers, gallery originals and images from the description.
- **Cover art** from QQ Music, NetEase Cloud Music, Apple Music and Huawei Music. This includes animated artwork where available, but no audio.
- **Other media** includes Pixiv illustrations, public Telegram and Discord stickers, and animated Steam avatars. You can also extract images and videos from local Wallpaper Engine packages.

[Formats and quality by platform](docs/usage.en.md#supported-platforms) · [Platform status](https://ynvan.com/status?utm_source=github&utm_medium=referral&utm_campaign=readme)

## Quick start

Use the site without an account. You can also upload a local video, up to 300 MB by default.

To run locally, install Git and Python 3.10 or later. On Windows, run the commands in PowerShell and replace the last line with `.\start.ps1`.

```bash
git clone https://github.com/hiyufan/shizhen.git
cd shizhen
bash start.sh
```

The first run creates a virtual environment and installs dependencies. Open <http://127.0.0.1:8000> once the server starts. YouTube requires [additional dependencies](docs/self-hosting.en.md#production-deployment).

<details>
<summary>Manual installation or Docker</summary>

Run these commands from the repository directory. On Windows, use `.venv\Scripts\python.exe` in place of `.venv/bin/python`.

```bash
python -m venv .venv
.venv/bin/python -m pip install -e ".[web,cli]"
.venv/bin/python main.py
```

You can also build and run a single Docker container.

```bash
docker build -t shizhen .
docker run -d -p 8000:8000 -v ./data:/app/data shizhen
```

</details>

## Production deployment

Point your domain at the server. From the repository directory, run the following command with your domain in place of `your.domain`. Caddy handles HTTPS automatically.

```bash
DOMAIN=your.domain docker compose up -d
```

[Self-hosting](docs/self-hosting.en.md) · [Automated deployment](docs/deploy.md) · [ESA relay](docs/esa-relay.md) · [YouTube troubleshooting](docs/youtube.md)

## FAQ

**Why did my iPhone download a photo and a video separately?**

A browser can’t save a Live Photo directly to your iPhone library, so the site exports a paired JPG and MOV. Import both files together into Photos on a Mac to see the Live Photo. If you only have an iPhone, save the video and use a Live Photo converter on your phone.

**What if a link fails?**

Check that the original post still opens and copy a fresh share link. If it still fails, [open an issue](https://github.com/hiyufan/shizhen/issues/new) with the public link, the error and what you expected. Mention whether you used the website or your own server.

## Development and contributions

[HTTP API](docs/development.en.md#api) · [MCP setup](docs/self-hosting.en.md#mcp) · [Contributing](CONTRIBUTING.md#english) · [Upgrading from Shizhen](docs/development.en.md#package-names-and-upgrades)

The [Douyin account assistant](apps/douyin-inbox/README.md) runs separately. It receives shared posts by direct message and replies with images or videos.

<details>
<summary>Acknowledgments</summary>

- [parse-video-py](https://github.com/wujunwei928/parse-video-py): the original project that Qiuyuantu and several of its parsers build on
- [yt-dlp](https://github.com/yt-dlp/yt-dlp): YouTube and fallback extraction
- [FFmpeg](https://ffmpeg.org/) / [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg): media conversion
- [FastAPI](https://fastapi.tiangolo.com/) · [httpx](https://www.python-httpx.org/) · [piexif](https://github.com/hMatoba/Piexif)
- [bgutil-ytdlp-pot-provider](https://github.com/Brainicism/bgutil-ytdlp-pot-provider) · [fxtwitter](https://github.com/FixTweet/FxTwitter)
- Fonts: [Noto Serif SC](https://fonts.google.com/noto/specimen/Noto+Serif+SC), [Inter](https://rsms.me/inter/), [Playfair Display](https://github.com/clauseggers/Playfair), [JetBrains Mono](https://www.jetbrains.com/lp/mono/)
- Video in the opening demo: [Big Buck Bunny](https://peach.blender.org/) © Blender Foundation, [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/)

</details>

## License

[MIT License](LICENSE) © 2026 hiyufan. Includes the upstream parse-video-py copyright notice.

This project is for personal study and research. Respect creators’ rights. Operators are responsible for the services they deploy.
