# 自部署与配置

[返回 README](../README.md) · [English](self-hosting.en.md)

[生产部署](#生产部署) · [配置](#配置) · [安全](#安全) · [性能](#性能)

## 生产部署

一台 **4 核 / 8 GB / 100 Mbps** 的 VPS 就能跑。`docker-compose.yml` 带了四个服务：应用、[Caddy](https://caddyserver.com/)（自动 HTTPS 反代）、[bgutil-ytdlp-pot-provider](https://github.com/Brainicism/bgutil-ytdlp-pot-provider)（YouTube PO Token）和 WARP 备用出口。

```bash
# 域名先解析到这台机器
DOMAIN=your.domain docker compose up -d
```

不用 Docker 的话，自己起 Nginx / Caddy 反代到 `127.0.0.1:8000`，并设置 `PARSE_VIDEO_TRUST_PROXY=1` 让限流拿到真实客户端 IP。

排查问题：`docker compose exec app python -m qiuyuantu.diag "<分享链接>"`，会打印出口 IP、解析结果和平台返回的原始状态。

push 到 main 且涉及核心 / Web 运行文件时，测试通过后自动上线，自检不过自动回滚；仅改文档或账号助手只执行检查：配置方法见 [docs/deploy.md](deploy.md)。

### 海外出口受限时：小红书 / B站

B站旧作品详情接口可能返回 412，而分 P 和播放接口仍可用。解析器会尝试身份匹配的新版详情；详情仍被拦时，仅在分 P 与播放数据同时有效的情况下继续解析。下载使用播放器式 Range 请求，并核对完整文件范围。整条链路都受限时再配置下列出口；小红书也可能返回验证页。

**1. 给国内平台单独配一个国内出口**（推荐）

```bash
PARSE_VIDEO_PROXY_CN=http://user:pass@host:port
```

YouTube 等仍然直连。只有解析请求（流量很小）走它，视频本体默认由服务器直连 CDN，需要时再开 `PARSE_VIDEO_PROXY_CN_MEDIA=1`。出口可以是：

| 出口 | 成本 | 说明 |
|---|---|---|
| 家里电脑 / NAS / 树莓派 + Tailscale | 免费 | 住宅 IP 对平台最友好。两端装 Tailscale，家里跑 `gost -L "http://user:pass@:8888"` |
| 国内轻量 VPS | 几十元/月 | 跑同样的 gost，安全组只放行你服务器的 IP |
| 住宅代理服务商 | 按流量 | |
| ~~Cloudflare Worker / Pages~~ | – | **不行**，出口是 CF 的海外机房 IP，B站 直接 412 |

**2. 边缘函数中继**（没有国内机器时）

把 [`esa-relay` 分支](https://github.com/hiyufan/shizhen/tree/esa-relay)的 `relay.js` 部署到阿里云 ESA（口令放在 ESA 项目变量 `RELAY_TOKEN` 里），国内平台的解析请求就从国内边缘节点发出：

```bash
PARSE_VIDEO_RELAY_CN=https://<函数域名>/relay
PARSE_VIDEO_RELAY_TOKEN=<同一个 TOKEN>
```

可以再开 `PARSE_VIDEO_EDGE_IMG=1` / `PARSE_VIDEO_EDGE_MEDIA=1`，让国内用户直接从边缘节点取图片和视频，不用绕海外服务器。yt-dlp 走不了中继；B站高清合并使用核心原生 API 下载器，任务会恢复平台上下文以复用中继。最终清晰度和可用性仍以平台及媒体出口为准。部署、探测出口和口令的注意事项见 [docs/esa-relay.md](esa-relay.md)。

**3. 贴登录 Cookie**

```bash
PARSE_VIDEO_XHS_COOKIE="a1=...; web_session=..."
PARSE_VIDEO_BILI_COOKIE="SESSDATA=...; buvid3=..."
```

F12 → Network → 请求头里的 Cookie。B 站不登录也会自动领一份 buvid 设备指纹，多数情况已够。

抖音公开图文和实况照片可匿名解析。接口信息不全时，Python 通过本机 CDP 连接直接控制 Chromium Headless Shell，读取网页和播放器数据。浏览器复用无痕会话，每次解析单独开页，用完即关。网页没有提供完整实况信息时，仍会保留已取得的图片。可选的 `PARSE_VIDEO_DOUYIN_COOKIE` 仅用于接口，不传给浏览器。

Docker 已包含所需依赖。手动安装运行 `python -m pip install -e ".[web,cli,douyin]"` 和 `python -m playwright install --with-deps --only-shell chromium`。升级 Playwright 后重跑浏览器安装命令。调试端口仅监听本机随机端口，无需对外开放。

**4. 部署在国内**，再用 `PARSE_VIDEO_PROXY` 给 YouTube 配海外出口。

### Pixiv 登录可见的作品

默认只读 Pixiv 向未登录访客公开的作品。R-18、敏感和仅登录可见的作品会提示原因，不提供下载。

自用部署可以设置以下三个变量。使用 Docker Compose 时，把它们写入 `docker-compose.yml` 同目录的 `.env`，再运行 `docker compose up -d app`。前两项是自建网站的登录凭据，请与 Pixiv 账号密码分开。

```bash
PARSE_VIDEO_USERNAME="..."
PARSE_VIDEO_PASSWORD="..."
PARSE_VIDEO_PIXIV_COOKIE="PHPSESSID=..."
```

- 没开整站登录时 Cookie 不生效，日志会有一条提醒。不要用它对外提供 R-18 内容，也不要把访问口令给未成年人。
- 先匿名读取，只有登录才可见的作品才用账号请求；下载图片时不带 Cookie。作者限定部分用户可见的作品仍然不读。
- 账号要先在 Pixiv 的设置里开启对应的浏览范围。提示登录已失效时，重新登录并更换 Cookie。
- Pixiv [禁止把账号借给他人，也禁止用程序收集作品](https://policies.pixiv.net/index.html)，请求过多可能导致账号停用。建议用备用账号，不要批量解析。
- Cookie 等同于登录凭据，只放在服务器配置里。

### 风控：YouTube 提示「确认不是机器人」

完整的 YouTube 支持需要 EJS 脚本、JS 运行时和可用出口。Docker 已装 Deno；手动安装用 `pip install -e ".[web,cli,youtube]"`。`/api/health` 的 `js_runtime` 应为 `deno` 或受支持的 `node`，不能是 `null`。

compose 已配好 `PARSE_VIDEO_POT_URL=http://bgutil:4416`，插件与服务端固定为相同版本。升级时要一起更新，不要只拉一个 `latest`。

Docker 还包含独立解释器中的原生 Chromium 会话 / SABR 兜底。普通解析失败，或返回的媒体地址不可读时，会用同一浏览器会话生成内容绑定 Token，通过现有 WARP 完整下载、校验并缓存视频，随后复用预览、下载和转换。已在两个此前触发机器人验证的公开视频上验证完整下载，不需要账号 Cookie。高分辨率和音频下载失败时也可调用这条路径。

同一链接的并发解析会合并为一次抓取；已验证的 YouTube 视频按视频 ID 复用缓存，长链接、短链接和时间戳分享都能命中，缓存读取无需等待其它视频的浏览器任务。默认路径失败后，备用解析和原生兜底并行恢复，接受先完成且通过媒体验证的结果。

PO Token 不保证解除 IP 风控。其它部署可配置 `PARSE_VIDEO_PROXY_YOUTUBE`，只让 YouTube 的解析和媒体走这个出口；需要登录的内容仍需有效的 `cookies.txt`。自检轮流检查两条视频并读取媒体片段，单条解析成功不会把整个平台报成正常。

实测结果、限制与排查方法见 [YouTube 排障](youtube.md)。

Docker Compose 默认设置 `PARSE_VIDEO_YTDLP_AUTOUPDATE_DAYS=1`，每天检查 yt-dlp 的稳定版，升级成功后等空闲再重启。

## 匿名贴纸与视频号

Telegram 贴纸使用 Stickers.wiki 已公开收录素材，无需 Bot Token。本地 TGS 转换需安装 `pip install -e ".[web,cli,stickers]"`，Web 镜像已包含渲染依赖。原生 TGS 渲染在限时子进程中完成，保留依赖自身的许可证；公开目录不保证与 Telegram 当前包一致。

Discord 贴纸只读取官方匿名 `/api/v10/sticker-packs` 目录，再匹配包 ID、商店 SKU 或贴纸 ID。单包 / 单贴纸 API 当前需认证，因此不调用，也不要求用户提供 Token。APNG 使用已有图片解码器；Lottie JSON 使用上述 `stickers` 依赖和同一隔离渲染子进程，原 JSON 上限 1 MB，沿用尺寸、帧数、时长、总像素及外部资源限制。私人服务器和目录外贴纸不在支持范围内。

视频号先调用官方匿名 `shortUri` 预览；未提供视频时，默认通过 [Aiys](https://api.aiys.net/) 补充视频，失败时再用 [BugPk](https://api.bugpk.com/)，仅接受标题与作者均匹配的结果。不发送账号 Cookie、Token 或 API Key。真实公开样例已完整下载并转换；接口的画质标签与实际尺寸可能不符，因此不据此标注分辨率。

`PARSE_VIDEO_CHANNELS_PUBLIC_FALLBACK=1` 为默认值；设为 `0` 可关闭第三方备用，只请求官方预览。备用接口按进程串行且间隔至少 1.05 秒，拥堵、限流、身份不匹配或接口失败时保留官方封面。仅有封面的结果缓存 60 秒。多进程或多实例部署需在出口统一限流，遵守运营方公布的 QPS=1；公益服务没有可用性保证。

`PARSE_VIDEO_CHANNELS_RESOLVERS` 可配置备用解析服务地址，多个用逗号分隔（仅接受 `https://`，最多 4 个），按顺序试到第一个身份校验通过的为止；未设置时依次使用上述两个服务。每个服务返回的结果仍需标题与作者匹配官方预览、且直链落在 `video.qq.com` / `qpic.cn`，换服务不会被塞入错误视频。接口响应需与内置服务同结构（`code` / `data.url` / `data.video_backup`）。

## 配置

网站不包含第三方广告代码，不提供广告卖方授权文件 `/ads.txt`。

全部通过环境变量，都可不填。

### 基础

| 变量 | 默认 | 说明 |
|---|---|---|
| `PARSE_VIDEO_HOST` / `PARSE_VIDEO_PORT` | `0.0.0.0` / `8000` | 监听地址 / 端口 |
| `PARSE_VIDEO_DATA_DIR` | `./data` | 缓存、结果、密钥目录 |
| `PARSE_VIDEO_SITE_URL` | 按请求 | 正式域名，用于 canonical / sitemap / OG 图，以及反馈和告警邮件里的链接 |
| `PARSE_VIDEO_DOWNLOAD_ORIGIN` | – | 独立下载域名，如 `https://download.example.com`；设了以后下载链接走它，见[独立下载域名](#独立下载域名) |
| `PARSE_VIDEO_TRUST_PROXY` | `0` | 反代后面设 `1`，信任 `X-Forwarded-For` |
| `PARSE_VIDEO_USERNAME` + `PARSE_VIDEO_PASSWORD` | – | 同时设置则开启 Basic Auth |
| `PARSE_VIDEO_MCP` | 源码运行 `1`、Docker `0` | 设 `1` 启用 [MCP 工具](#mcp) |

### MCP

用 Docker Compose 时，在 `.env` 中加入以下两项，把域名改成你的站点，再运行 `docker compose up -d --build app`。

```dotenv
PARSE_VIDEO_MCP=1
PARSE_VIDEO_SITE_URL=https://example.com
```

在支持远程 MCP 的客户端添加 Streamable HTTP 服务器，地址填 `https://example.com/mcp`。本地源码运行时可填 `http://127.0.0.1:8000/mcp`。如果站点配置了 Basic Auth，客户端连接和浏览器下载时都需要站点凭证。

- 粘贴完整分享文字，说「帮我找原图和最高画质」。`parse_share_link` 会给出标题、原图、独立素材及清晰度。需要服务端合并的格式可以用 `download_format` 提交下载任务。
- 贴视频链接，说「把这个视频第 2～5 秒转成 GIF」。客户端用 `prepare_video` 获取素材，以 `create_gif` 提交时间区间，用 `get_media_job` 查询进度并拿到下载链接。后台结果默认保留约一小时。

之前由 OpenAPI 自动生成的 MCP 工具名已换成上述工具名。

### 解析

| 变量 | 默认 | 说明 |
|---|---|---|
| `PARSE_VIDEO_PROXY` | – | 解析时使用的 HTTP 代理（所有平台） |
| `PARSE_VIDEO_PROXY_YOUTUBE` | – | YouTube 页面、视频和图片的专用 HTTP 代理；优先于通用代理，PO Token 插件会使用同一个出口 |
| `PARSE_VIDEO_PROXY_CN` | – | 只给国内平台（抖音 / 小红书 / 快手 / B站 / 微博…）的解析用的代理，海外服务器必备 |
| `PARSE_VIDEO_PROXY_CN_MEDIA` | `0` | 设 `1` 时视频 / 图片本体的转发也走 `PROXY_CN`（CDN 被 403 时才需要，会吃代理带宽） |
| `PARSE_VIDEO_RELAY_CN` + `PARSE_VIDEO_RELAY_TOKEN` | – | 边缘函数中继地址与口令（`esa-relay` 分支的 `relay.js`） |
| `PARSE_VIDEO_EDGE_IMG` | `0` | 设 `1` 时国内平台的图片由浏览器直接从中继边缘节点取（需部署带 `/img` 的中继脚本） |
| `PARSE_VIDEO_EDGE_MEDIA` | `0` | 设 `1` 时国内平台的视频 / 音频由浏览器直接从中继边缘节点取（需部署带 `/media` 的中继脚本；流量算在 ESA 上） |
| `PARSE_VIDEO_XHS_COOKIE` / `PARSE_VIDEO_BILI_COOKIE` / `PARSE_VIDEO_DOUYIN_COOKIE` | – | 小红书 / B 站 / 抖音的登录 Cookie 字符串。抖音匿名图文浏览器不使用账号 Cookie |
| `PARSE_VIDEO_DOUYIN_PAGES` | `2` | 抖音图文同时打开的页面上限，每个进程独立计数 |
| `PARSE_VIDEO_PIXIV_COOKIE` | – | Pixiv 登录 Cookie，用于自己看 R-18 和仅登录可见的作品；必须同时设置 `PARSE_VIDEO_USERNAME` 和 `PARSE_VIDEO_PASSWORD`，否则不生效，见 [Pixiv 登录可见的作品](#pixiv-登录可见的作品) |
| `PARSE_VIDEO_COOKIES_FILE` | `./cookies.txt` | yt-dlp 用的 Netscape 格式 cookies |
| `PARSE_VIDEO_COOKIES_BROWSER` | – | 直接从浏览器读 cookies：`firefox` / `edge` / `chrome` |
| `PARSE_VIDEO_POT_URL` | – | YouTube PO Token 服务地址，如 `http://bgutil:4416` |
| `PARSE_VIDEO_YOUTUBE_NATIVE` | `1` | Docker 原生会话 / SABR 兜底；设 `0` 关闭，手动安装还须配置隔离解释器 |
| `PARSE_VIDEO_YOUTUBE_NATIVE_PROXY` | – | 兜底专用的无认证 HTTP 代理；默认依次使用 YouTube 专用出口、WARP、通用出口 |
| `PARSE_VIDEO_YOUTUBE_NATIVE_TIMEOUT` | `75` | 单次原生会话下载与完整校验的秒数上限；还受接口 / 任务总超时约束 |
| `PARSE_VIDEO_YOUTUBE_FALLBACK_CLIENTS` | `tv_simply` | 经备用出口（WARP）解析 / 下载 YouTube 时用的 yt-dlp 播放器客户端，逗号分隔；留空用 yt-dlp 默认 |
| `PARSE_VIDEO_YOUTUBE_HLS` | `1` | 兜底时先经同一出口下 HLS（不开浏览器，约 10 秒），没走通再开浏览器；设 `0` 只走浏览器 |
| `PARSE_VIDEO_YTDLP_AUTOUPDATE_DAYS` | `0` | 每隔几天自动升级 yt-dlp 并在空闲时重启 |
| `PARSE_VIDEO_PARSE_CACHE` | `600` | 解析结果缓存秒数 |
| `PARSE_VIDEO_DNS_TTL` | `300` | SSRF 检查的域名解析缓存秒数 |

### 配额与限流

| 变量 | 默认 | 说明 |
|---|---|---|
| `PARSE_VIDEO_MAX_JOBS` | CPU 核数 − 1 | 同时进行的转换任务数（GIF、实况、动画渲染） |
| `PARSE_VIDEO_MAX_DOWNLOADS` | 同上一项 | 同时进行的下载任务数（服务端下载、准备原视频、实况打包），单独计数，不占转换的名额 |
| `PARSE_VIDEO_MAX_QUEUE` / `PARSE_VIDEO_JOB_TIMEOUT` | `50` / `300` | 排队和执行中的任务总上限 / 单任务超时秒数。为转换预留与转换并发数相同的名额，最多预留总上限的一半（向下取整）。例如上限 50、转换并发 3 时，下载类任务最多占 47 个名额。 |
| `PARSE_VIDEO_MAX_JOBS_PER_IP` / `PARSE_VIDEO_MAX_STREAMS_PER_IP` | `2` / `4` | 单 IP 同时任务数 / 同时下载流数 |
| `PARSE_VIDEO_RL_PARSE` / `_RL_JOB` / `_RL_UPLOAD` / `_RL_PROXY` | `10` / `20` / `10` / `240` | 单 IP：每分钟解析数 / 每 10 分钟任务数 / 每小时上传数 / 每分钟代理请求数 |
| `PARSE_VIDEO_PROXY_GB_PER_DAY` | `10` | 单 IP（IPv6 按 /64）每天经 `/api/proxy` 转发的下载量上限，北京时间零点清零；`0` 不限 |
| `PARSE_VIDEO_MAX_UPLOAD` / `PARSE_VIDEO_MAX_SOURCE` | 300 MB | 上传 / 原视频大小上限（字节） |
| `PARSE_VIDEO_DISK_QUOTA` | 8 GB | `data/` 目录配额，超了删最旧的 |
| `PARSE_VIDEO_SOURCE_TTL` / `PARSE_VIDEO_JOB_TTL` | 2 h / 1 h | 原视频缓存 / 转换结果保留时间 |
| `PARSE_VIDEO_FFMPEG_THREADS` | 自动 | 每个 ffmpeg 的线程数，默认按并发数分摊 |

### 安全与 SEO

| 变量 | 默认 | 说明 |
|---|---|---|
| `PARSE_VIDEO_SECRET` | 自动生成到 `data/secret.key` | 代理链接签名密钥，多实例必须统一 |
| `PARSE_VIDEO_SSRF_DNS` | `1` | 设 `0` 关闭域名解析检查（仅本机开着 fake-ip 代理调试时） |
| `PARSE_VIDEO_SITE_VERIFICATION` | – | 站长平台验证 `<meta>` 片段，原样输出到 `<head>` |
| `PARSE_VIDEO_ANALYTICS` | – | 统计代码片段（百度统计 / Umami / GA），输出到页面底部 |

### 全站公告

公告显示在所有页面的导航上方，随页面滚走。访客关闭后由 `qyt_notice` Cookie 记住，改了文案或链接就算新公告，会重新显示。

| 变量 | 默认 | 说明 |
|---|---|---|
| `PARSE_VIDEO_NOTICE` | – | 中文公告正文，按纯文本输出；不填则不显示 |
| `PARSE_VIDEO_NOTICE_EN` | – | 英文页面的公告正文；不填时英文页面不显示公告 |
| `PARSE_VIDEO_NOTICE_LINK` | – | 可选的「了解详情」链接，只接受站内路径（`/` 开头）或 `https://` 地址 |
| `PARSE_VIDEO_NOTICE_LEVEL` | `info` | `info` 为蓝色提示，`warn` 为橙色警示 |
| `PARSE_VIDEO_NOTICE_UNTIL` | – | 到这个时间后自动隐藏，ISO 格式，例如 `2026-12-01T00:00`；不带时区按北京时间 |

### 使用统计

| 变量 | 默认 | 说明 |
|---|---|---|
| `PARSE_VIDEO_STATS_TOKEN` | – | 设了才开始记录；打开 `/stats?token=<它>` 看每小时 / 每天有多少人在用、各平台成功率、失败原因、任务耗时 |
| `PARSE_VIDEO_WINDSOR_API_KEY` | – | 站长报表只读同步凭证，仅放服务端；须同时配置统计口令和至少一个站点，见[绑定报表](analytics.md#绑定-google--bing-报表) |
| `PARSE_VIDEO_SEARCH_GOOGLE_SITE` | – | Windsor 已授权的 Google Search Console 站点，例如 `sc-domain:example.com` |
| `PARSE_VIDEO_SEARCH_BING_SITE` | – | Windsor 已授权的 Bing Webmaster 站点，例如 `https://example.com`；不是 Microsoft Ads 账号 |
| `PARSE_VIDEO_STATS_IGNORE_IPS` | – | 不计入统计的 IP（逗号分隔），填服务器自己的公网地址；本机 / 内网地址本来就不计。站长自己的设备打开 `/test` 用统计口令开一次测试模式 |
| `PARSE_VIDEO_FEEDBACK_REPO` / `_GH_TOKEN` / `_KEY` | – | 解析失败反馈：建 issue 的私有仓库、只给它 Issues 读写的 fine-grained token、加密反馈邮箱的 32 字节密钥（base64）。和下面的 SMTP 四样、`PARSE_VIDEO_SITE_URL` 都填了才显示「反馈这个问题」 |
| `PARSE_VIDEO_SMTP_USER` / `_PASS` / `_HOST` / `_PORT` | – / – / `smtp.qq.com` / `465` | 反馈修好后发通知邮件的发件邮箱和 SMTP 授权码 |
| `PARSE_VIDEO_ALERT_TO` | – | 站长收告警的邮箱（用上面的 SMTP 发）。每小时自检后判断：一半以上平台连续两轮超时 / 连不上（多半是服务器自己断网了），或某个平台连续三轮解析失败（多半改版了），就发一封；恢复了再发一封，同一个问题不重复发。同时开了统计（`PARSE_VIDEO_STATS_TOKEN`）的话，用量大的平台短时间内多位真实用户解析失败也会发，不等自检 |
| `PARSE_VIDEO_FEEDBACK_NOTIFY` | 同 `PARSE_VIDEO_ALERT_TO` | 页脚「意见反馈」表单的通知收件人。和 `PARSE_VIDEO_FEEDBACK_KEY`、SMTP 都配好才显示入口；反馈存在 `data/feedback.db` 的 messages 表，不建公开 issue；访客留的邮箱加密暂存，作为通知邮件的 Reply-To，通知发出后即删除。每 IP 每小时 5 条（`PARSE_VIDEO_RL_MESSAGE`） |
| `PARSE_VIDEO_STATS_DAYS` | `90` | 明细保留天数 |

数据在 `data/stats.db`（SQLite）。只记事件：成功的解析不记链接，IP 经密钥 HMAC 后只留 12 位，能数出人数还原不出是谁。解析失败的链接另存在 `data/failures.db`，只留 7 天，统计页上列出来方便排查（站长测试设备和服务器自己的请求不记）。`/api/stats?range=7d&token=…` 直接拿 JSON。

### 状态自检与失败日志

`/status` 页的数据来自后台自检：每小时把各平台的固定公开链接实际解析一遍。

| 变量 | 默认 | 说明 |
|---|---|---|
| `PARSE_VIDEO_STATUS_PROBE` | `1` | 设成 `0` 关掉自检 |
| `PARSE_VIDEO_STATUS_INTERVAL` | `3600` | 两轮之间的秒数，低于 `600` 按 `600` 算；每轮再随机多等 0–10% |
| `PARSE_VIDEO_STATUS_PROBES` | – | 自检样本，JSON，格式见下。填了某个平台就替换它的内置样本，每个平台最多用前 3 条 |

抖音、B站、YouTube、Threads、Pixiv、公众号有内置样本。**小红书和快手没有，要在服务器的 `.env` 里配**，没配的平台不检测，状态页显示「还没检测」：

```bash
PARSE_VIDEO_STATUS_PROBES='{"redbook":["小红书分享链接"],"kuaishou":["快手分享链接"]}'
```

- 可用的键：`douyin`、`douyin-note`、`redbook`、`kuaishou`、`bilibili`、`youtube`、`threads`、`pixiv`、`wechat-mp`。改完用 `docker compose up -d` 让容器读到新值。另外两个变量直接写在 `docker-compose.yml` 的 `environment` 里。
- 选自己发的，或官方账号长期公开的作品，不要拿用户反馈的链接。内置的 Threads 样本是完整地址，想连短链一起测，就换成 App 里复制的 `/share/…` 链接。
- 建议每个平台配两条：第一条作品被删时会换下一条。全部失效时日志提示更换，不算平台故障。Threads 例外：帖子删掉和仅部分人可见分不出来，都显示「平台限制」，看到它先打开样本确认还在不在。
- 链接只在服务器上，状态页和日志都不显示，日志只写第几条。样本不需要 cookie 或账号。

请求量：平台之间依次检测，每个平台每轮只解析一条有效样本（YouTube 几条样本轮着查，失败的那条连着查到恢复）。半个间隔内查过的跳过，频繁部署不会重复检测；连续两轮被限流的平台改为每 3 轮查一次。

自检和用户解析失败时，日志会写明失败在哪一步：

```text
状态自检：threads 失败 sample=1 reason=timeout ms=60000 stage=shortlink error=TimeoutError
解析失败阶段 url=https://v.douyin.com/xxxx/ reason=timeout stage=api via=relay error=ReadTimeout
```

| 字段 | 含义 |
|---|---|
| `stage=shortlink` | 分享短链没有跳转出来 |
| `stage=relay` | 中继本身的问题。`detail=connect` 连不上中继，`http_502` 等是中继返回的状态码，`target` 是中继连不上平台，`broken` 是回传中断 |
| `stage=api` | 平台的接口或网页：超时、拒绝，或者返回的内容里没有作品数据 |
| `stage=browser` | 服务器上的浏览器打不开页面，或没取到内容 |
| `stage=media` | 只有 YouTube 自检会出现：解析成功，但读不到媒体 |
| `stage=none` | 没发请求就失败了，例如链接格式不支持 |
| `via=relay` | 这个请求经过中继。读超时分不出是中继慢还是平台慢，保留原阶段并加上这一项 |
| `error` / `http` | 异常类名和平台返回的状态码 |

用 `docker compose logs app | grep "stage="` 查看。这些日志不含 cookie、令牌、IP 和请求头，链接去掉了 `?` 和 `#` 后面的参数。

## 安全

这是一个会替用户抓任意链接、再把文件转发回去的服务，公开部署时主要防两件事：被当成开放代理 / SSRF 跳板，以及被恶意媒体文件打崩。

| 措施 | 做法 |
| --- | --- |
| 链接签名 | 代理、准备、下载、实况打包只接受 `/api/parse` 签过名的地址（HMAC），别人不能拿你的服务器代理任意网址 |
| SSRF 防护 | 字面内网 IP、localhost、`.internal`、云元数据地址一律拒绝；域名先解析再放行；302 跳转每一跳都检查，上游解析器同样覆盖 |
| 连接隔离 | 出站连接池复用连接但不共享 Cookie jar，不同请求之间不会串会话 |
| 响应头 | CSP、`X-Frame-Options: DENY`、`nosniff`、`Referrer-Policy`；`/docs` `/openapi.json` 关闭 |
| 进程 | 容器以非 root 运行；ffmpeg / yt-dlp 走参数列表不经 shell；任务超时或取消会杀掉子进程；错误信息不带服务器路径 |
| 配额 | 按 IP 限流、并发任务数、上传与原视频上限、磁盘配额 |

仍需注意：ffmpeg 和 yt-dlp 处理的是不可信媒体，应保持更新（yt-dlp 可自动升级，ffmpeg 通过重建镜像更新）；`cookies.txt` 属于账号凭证，只应存放在服务器上；服务本身没有登录机制，限流针对的是脚本滥用，带宽成本需要部署者自行评估。

## 独立下载域名

桌面浏览器点同源的下载链接，复用的是打开页面的那条 HTTP/2 连接。这条连接加载页面时被客户端的接收窗口顶住过，拥塞控制已经退出启动阶段，在往返延迟高的线路上（国内直连海外服务器）要几十秒才爬到满速。实测同一条线路：全新连接 181 MB 用 17 秒；复用被顶住过的连接，30 秒只下了 54 MB。给下载单独一个域名，浏览器就会另开一条连接。

1. 把 `download.example.com` 解析到同一台服务器，反代到同一个应用。
2. **证书要单独签，不能和主站共用一张**（也不要用通配符证书）。证书同时包含两个域名、又解析到同一个地址时，浏览器会把它们合并到同一条连接上，等于没换。Caddy 每个站点各签一张，默认就满足；Nginx 要给下载域名单独申请。
3. 设置 `PARSE_VIDEO_DOWNLOAD_ORIGIN=https://download.example.com` 并重建应用容器。

Caddy 加一段即可：

```caddyfile
download.example.com {
	reverse_proxy app:8000 {
		transport http {
			read_timeout 10m
			write_timeout 10m
		}
		flush_interval -1
	}
}
```

这个域名上只放行 `/api/proxy`、`/api/jobs/<id>/file`、`/api/source/<id>` 三类下载请求，其它地址跳回主站（需要设置 `PARSE_VIDEO_SITE_URL`，否则回 404）。它收不到主站的 Cookie，所以不记使用统计，由页面在主站另报一次下载。只有交给浏览器下载管理器的链接走它；页面内的预览、iPhone「存到相册」仍走主站。开了整站 Basic Auth 时这项设置不生效。

## 性能

出站连接全程复用（解析、中继、CDN 下载共用连接池），省掉重复的 DNS + TCP + TLS 握手。同一台机器上实测的前后对比：

| | 优化前 | 优化后 | |
|---|---:|---:|:-:|
| B站 解析（5 个视频中位数） | 2039 ms | **699 ms** | −66% |
| 单次中继调用 | 1098 ms | **268 ms** | −76% |
| 256 KB Range 请求（播放器拖动） | 1457 ms | **449 ms** | −69% |
| 代理下载吞吐 | 1.5 MB/s | **1.9 MB/s** | +27% |

当前表现：

| 场景 | 结果 |
|---|---|
| 页面渲染 | p50 **1.8 ms**，并发 50 时 p95 49 ms，单 worker 约 **730 QPS** |
| GIF 转换（20s / 640px / 15fps） | **1.9 s**，转换期间页面 p50 仅从 1.8 ms 升到 3.1 ms |
| 109 MB 上传 | 0.64 s，期间页面延迟最大抖动 37 ms |
| 空闲占用 | CPU 0.13%，内存 57 MB |

<details>
<summary>测试环境与注意事项</summary>

<br>

4 核 VPS、Docker 部署、海外出口经阿里云 ESA 边缘函数中继访问国内平台。压测走 loopback，未经反代。

这些数字偏乐观，实际部署要打折看：

- 转换用的是 `testsrc` 合成视频，压缩起来比真实素材轻松，真实内容的 GIF 转换预计慢 2–5 倍
- 未计入真实网络的 RTT 和反代开销
- **解析耗时的大头是等平台响应，与服务器性能无关**。上面 699 ms 里绝大部分是中继到国内平台的往返

容量瓶颈按顺序：带宽（视频经服务器转发，100 Mbps 约支持 10 个并发下载）→ ffmpeg 的 CPU（每个 GIF 占一个核数秒）→ 平台风控（对单个出口 IP 限流）。配额与限流内置，默认值按 4 核、几百日活设定，均可用环境变量调整。

**扩容**：任务状态在进程内存里。横向扩容需要多起几个容器 + 负载均衡开会话保持（Cookie 或 IP hash）+ 统一 `PARSE_VIDEO_SECRET`。注意任务产物是本机磁盘文件，真正的无状态扩容除了共享任务状态，还需要共享存储或实例间转发。

</details>
