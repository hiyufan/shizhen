<div align="center">

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/logo.svg">
  <source type="image/svg+xml" srcset="docs/logo-animated.svg">
  <img src="docs/logo-animated.gif" width="72" height="72" alt="求原图">
</picture>

# 求原图

粘贴分享链接，下载原图和视频。也可以截一段视频，做成 GIF、iPhone 实况照片或安卓动态照片。

[![CI](https://github.com/hiyufan/shizhen/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/hiyufan/shizhen/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%2B-6BAFDF.svg)](pyproject.toml)
[![License](https://img.shields.io/badge/license-MIT-1a1815.svg)](LICENSE)

**[在线使用](https://ynvan.com/?utm_source=github&utm_medium=referral&utm_campaign=readme)** · [本地运行](#快速开始) · [使用教程](https://ynvan.com/guides?utm_source=github&utm_medium=referral&utm_campaign=readme) · [反馈问题](https://github.com/hiyufan/shizhen/issues) · [English](README.en.md)

</div>

<p align="center">
  <img src="docs/demo.webp" width="100%" alt="演示：粘贴 YouTube 链接解析，再截 4 秒做成 GIF">
</p>

## 支持的平台

- **视频和图集**　支持抖音、小红书、快手、B 站、微博、视频号、YouTube、X、Instagram 等。遇到实况图，可以一起下载原图和配套视频。
- **商品图片**　支持闲鱼和诚品线上。粘贴诚品商品链接，可下载书封、相册原图和详情图。
- **音乐封面**　可以下载 QQ 音乐、网易云音乐、Apple Music 和华为音乐的静态或动态封面，不含歌曲音频。
- **其他素材**　保存 Pixiv 插画、Telegram 和 Discord 公开贴纸、Steam 动态头像，也能从本地 Wallpaper Engine 壁纸包里提取图片和视频。

[查看各平台支持的格式和清晰度](docs/usage.md#支持的平台) · [查看平台状态](https://ynvan.com/status?utm_source=github&utm_medium=referral&utm_campaign=readme)

## 快速开始

网页版无需注册。除了粘贴链接，还可以上传本地视频，默认上限 300 MB。

本地运行需要 Git 和 Python 3.10 或更高版本。Windows 用户在 PowerShell 里把最后一行换成 `.\start.ps1`。

```bash
git clone https://github.com/hiyufan/shizhen.git
cd shizhen
bash start.sh
```

首次运行会创建虚拟环境并安装依赖。启动后打开 <http://127.0.0.1:8000>。解析 YouTube 视频还需[安装额外依赖](docs/self-hosting.md#生产部署)。

<details>
<summary>手动安装或用 Docker 运行</summary>

在仓库目录下执行以下命令。Windows 用户将 `.venv/bin/python` 换成 `.venv\Scripts\python.exe`。

```bash
python -m venv .venv
.venv/bin/python -m pip install -e ".[web,cli]"
.venv/bin/python main.py
```

也可以直接构建并启动 Docker 容器。

```bash
docker build -t shizhen .
docker run -d -p 8000:8000 -v ./data:/app/data shizhen
```

</details>

## 生产部署

先把域名指向服务器。将 `your.domain` 换成自己的域名，在仓库目录下启动服务。Caddy 会自动申请 HTTPS 证书。

```bash
DOMAIN=your.domain docker compose up -d
```

[自部署与配置](docs/self-hosting.md) · [自动部署](docs/deploy.md) · [ESA 中继](docs/esa-relay.md) · [YouTube 排障](docs/youtube.md)

## 常见问题

**为什么 iPhone 下载后只有一张照片和一段视频？**

网页无法直接把实况照片写入 iPhone 相册，所以会导出配对的 JPG 和 MOV。把两个文件一起导入 Mac 的「照片」，就能看到实况效果。只有 iPhone 时，可以先保存视频，再用手机上的实况转换工具导入相册。

**链接解析失败怎么办？**

先在原平台打开作品，重新复制分享链接。如果仍然失败，请[提交 Issue](https://github.com/hiyufan/shizhen/issues/new)，附上公开链接、报错信息和预期结果，并注明用的是官网还是自部署版本。

## 开发与贡献

[HTTP API](docs/development.md#api) · [MCP 配置](docs/self-hosting.md#mcp) · [贡献指南](CONTRIBUTING.md) · [从旧版「拾帧」升级](docs/development.md#包名与旧版升级)

[抖音账号助手](apps/douyin-inbox/README.md) 单独运行，可以在私信里接收作品链接并回传图片或视频。

<!-- BEGIN DOUYIN-INBOX README -->
<details>
<summary><b>查看账号助手的安装、使用与运维说明</b></summary>

### 抖音普通账号助手

用户把作品、评论图片或表情包转发给一个普通抖音账号，助手解析后在同一私信中回传。
视频和完整实况先询问格式，用户选择原格式、GIF 或两者；实况原格式保存到 iPhone 后为 LIVE。

这是 [shizhen / 求原图](README.md) 仓库中的独立应用，包名为 `qiuyuantu-inbox`，
Python 模块为 `qiuyuantu_inbox`。源码、测试、部署模板和操作文档都在本目录管理。
它复用主项目的解析器、安全下载和媒体转换，单独安装、单独运行；主项目 Web 镜像不包含此应用。

#### 能力与边界

| 输入 | 回传与交互 |
| --- | --- |
| 作品图片 / 图集 | 原图逐项回传 |
| 普通短视频作品 | 回复 `1` 取视频、`2` 取 GIF、`3` 两者都要 |
| 完整实况作品 | 回复 `1` 取 LIVE、`2` 取 GIF、`3` 两者都要；照片和视频逐项配对 |
| 评论静态图 / GIF | 提取评论自身素材；GIF 保留动画 |
| 私信相册实况 | 原格式分享保留 LIVE，选择 GIF 后才提取配套视频 |
| 新粉丝接入（可选） | 发现启用后新增的粉丝，排队回关并查询互关结果，再使用现有转发入口 |

多条待选择时按提示回复 `3 编号`，编号可用前 4 位，重号时补全；若先回复了 `GIF` 等格式，
再单独补编号即可，提示会列出各编号对应的作品标题。也可发送 `进度 完整编号`、`取消 完整编号`。
GIF 默认转换每段视频的前 6 秒，最长边 480 像素、12 帧/秒，并限制文件体积。

图片、GIF、普通视频及实况已做真实账号验证，接收方确认 LIVE 可保存、播放。
部分评论卡片只有静态预览，取不到原始视频时会说明原因，不能静默返回静态图冒充 LIVE。
陌生人消息请求入口、普通长视频和推广后的持续高峰容量仍需验证。

#### 安装与启动

以下命令均从 **shizhen 仓库根目录** 执行。使用独立虚拟环境，不复用 Web 服务或开发测试环境：

```bash
python -m venv apps/douyin-inbox/.venv
source apps/douyin-inbox/.venv/bin/activate
python -m pip install -e '.[cli]' -e ./apps/douyin-inbox
python -m playwright install chromium

export PARSE_VIDEO_ACCOUNT_DIR="$HOME/.local/share/qiuyuantu-inbox"
qiuyuantu-account doctor
qiuyuantu-account login --headed --timeout 0
```

扫码、验证码由账号持有人在浏览器完成；无桌面服务器的远程窗口配置见[操作手册](apps/douyin-inbox/docs/operations.md)。
另开终端激活同一个环境，并设置同一个账号目录，先只收件观察，再明确启用回传：

```bash
# 当前会话试运行，不回传
qiuyuantu-inbox run --pilot-current

# 所有可发现的一对一会话，从各自收件基线接收新请求并自动回传
qiuyuantu-inbox run --all --send
```

上述命令须分别运行，不要同时启动两个账号进程。也可使用
`python -m qiuyuantu_inbox` 和 `python -m qiuyuantu_inbox.account`。
不传 `--send` 只收件；开放所有会话需要显式 `--all --send`，无需手动维护用户名单。

#### 运行与配置

```bash
qiuyuantu-inbox status
qiuyuantu-inbox jobs --state waiting
qiuyuantu-inbox jobs --state uncertain
qiuyuantu-inbox pause
qiuyuantu-inbox resolve <任务编号> delivered
qiuyuantu-inbox resume
```

`delivered` 仅用于已经核实送达的消息；放弃未知结果用 `abandon`。未知结果会暂停，不会自动重发。
账号数据由 `PARSE_VIDEO_ACCOUNT_DIR` 指定，包含登录 profile、SQLite 队列、媒体缓存与截图，不能提交或公开托管。
未配置时使用 `$XDG_DATA_HOME/qiuyuantu-inbox`（默认 `~/.local/share/qiuyuantu-inbox`）；
兼容旧的 `PARSE_VIDEO_DATA_DIR/accounts/douyin`，迁移时应明确指定原账号目录，保留去重基线和待选任务。
浏览器调试和远程桌面只监听本机，账号 Cookie 不与匿名解析器共享。

队列使用 SQLite WAL，包含事件落盘与补扫、按用户公平调度、共享素材和有界反压，当前无需 Redis / RabbitMQ。
默认两路准备、一条 GIF 编码、每用户最多 3 条待办、每小时 30 条请求、全局 300 条待办。

自动回关默认关闭，只能与 `--all --send` 一起启用：

```bash
export PARSE_VIDEO_INBOX_AUTO_FOLLOW=true
qiuyuantu-inbox run --all --send
```

首次扫描仅建立现有粉丝基线，完整扫描后才接收新增粉丝，不批量回关历史账号。
默认扫描间隔 30 秒、每轮最多 3 页，单路回关至少间隔 30 秒、每小时 20 次、滚动 24 小时 100 次。
回关队列上限 100；这些是可调的应用预算。`status` 的 `follows` 展示基线、积压、暂停与扫描错误。
`follow-pause` / `follow-resume` 仅控制回关；未知提交始终只查关系、不重发，平台拒绝不会暂停媒体队列。
私密账号的关注申请不等于已互关，需等待对方批准；取关后重关注不会重置已经记录的用户去重状态。
已用未记录过的新号验证自动发现、回关、互关后转发视频、格式选择及视频回传的完整流程。

可选原生流水线通过以下环境变量启用：

```bash
export PARSE_VIDEO_INBOX_NATIVE_PIPELINE=true
export PARSE_VIDEO_INBOX_UPLOAD_WORKERS=2
export PARSE_VIDEO_INBOX_UPLOAD_STREAMS=2
export PARSE_VIDEO_INBOX_ACK_WINDOW=1
```

它把预上传、串行提交和回执观察拆开，复用页面内资源缓存；最多两路文件上传、100 MiB 在途源文件，
发送默认至少间隔 5 秒。单用户按顺序回传，SDK 额外逻辑重试被阻止，未知送达仍要求核对。
等待选择期间可空闲预热原格式；预热与正式上传共用并发和字节预算，正式请求优先。
客户端事件主动唤醒收件，落盘及阶段完成后通知下一阶段，同时保留定时补查与会话补扫。
作品识别优先复用本地素材和客户端已加载详情，命中时无需切换聊天；补扫在会话之间释放界面，减少对提示回传的阻塞。
主进程只保存不含凭证的页面句柄，原生相册分享保留已验证的串行回退路径。
这些是应用预算，不能当作平台频率承诺或多用户容量已通过验收的证明。
全部参数、实现设计及真实验证记录见[操作手册](apps/douyin-inbox/docs/operations.md)。

#### 开发与部署

```text
apps/douyin-inbox/
├── pyproject.toml           独立安装包与两个命令入口
├── src/qiuyuantu_inbox/     浏览器适配、队列、调度与回传
├── tests/                  离线替身、队列和 JS 契约测试
├── deploy/                 systemd 服务与范围 / 流水线覆盖配置
├── docs/operations.md      环境、操作、设计和验收记录
└── scripts/sync_readme.py   同步主 README 的嵌入区块
```

开发测试环境安装主项目后，以 `--no-deps` 安装子项目即可运行离线测试；浏览器依赖保留在账号运行环境：

```bash
.venv/bin/python -m pip install -e '.[web,cli,dev]'
.venv/bin/python -m pip install --no-deps -e ./apps/douyin-inbox
.venv/bin/python -m pytest -q apps/douyin-inbox/tests
.venv/bin/python -m ruff format --check .
.venv/bin/python -m ruff check .
python apps/douyin-inbox/scripts/sync_readme.py --check
```

离线测试不连接真实账号；平台验证需另行报告。CI 分别检查主项目和账号助手。
部署模板见 [deploy/](apps/douyin-inbox/deploy)，安装前核对解释器与账号目录；代码提交不会自动替你启用 `--send`。
修改本 README 后运行 `python apps/douyin-inbox/scripts/sync_readme.py`，同步主 README 的可折叠内嵌内容。

</details>
<!-- END DOUYIN-INBOX README -->

<details>
<summary>致谢</summary>

- [parse-video-py](https://github.com/wujunwei928/parse-video-py)：求原图最初基于该项目开发，部分解析器仍沿用上游实现
- [yt-dlp](https://github.com/yt-dlp/yt-dlp)：YouTube 与兜底解析
- [FFmpeg](https://ffmpeg.org/) / [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg)：所有转换
- [FastAPI](https://fastapi.tiangolo.com/) · [httpx](https://www.python-httpx.org/) · [piexif](https://github.com/hMatoba/Piexif)
- [bgutil-ytdlp-pot-provider](https://github.com/Brainicism/bgutil-ytdlp-pot-provider) · [fxtwitter](https://github.com/FixTweet/FxTwitter)
- 字体：[Noto Serif SC](https://fonts.google.com/noto/specimen/Noto+Serif+SC)、[Inter](https://rsms.me/inter/)、[Playfair Display](https://github.com/clauseggers/Playfair)、[JetBrains Mono](https://www.jetbrains.com/lp/mono/)
- 开头演示动画里的视频：[Big Buck Bunny](https://peach.blender.org/) © Blender Foundation，[CC BY 3.0](https://creativecommons.org/licenses/by/3.0/)

</details>

## 许可

[MIT License](LICENSE) © 2026 hiyufan，保留上游 parse-video-py 的版权声明。

本项目仅供个人学习与研究。请尊重创作者版权，部署者对自己提供的服务负责。
