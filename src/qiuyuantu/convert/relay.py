"""通过边缘函数中继请求（阿里云 ESA / 腾讯 EdgeOne 等）——给没有国内 HTTP 代理的海外服务器用。

协议（和 esa-relay 分支的 relay.js 对应，两边先后上线，新旧版本要能混着跑）：
    POST {RELAY}?url=<目标地址>
    x-relay-token / x-relay-method / x-relay-headers(base64 JSON)   body = 原请求体
    x-relay-accept: gzip   回程可以压缩
    x-relay-max: <字节数>  正文最多读这么多就回（按范围取媒体片段时用，老版本中继会忽略）
  ← 200, body = 目标响应体, x-relay-status = 目标状态码, x-relay-headers = base64 JSON [[k, v], ...]
    x-relay-encoding: gzip   body 是 gzip 过的（只对网页 / JSON 这类文本，老版本中继不会压）

做成 httpx 的 transport，解析器代码一行不用改；跳转由 httpx 在本地处理，每一跳都过 SSRF 检查。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import functools
import gzip
import hashlib
import hmac
import json
import os
import time
import zlib
from collections.abc import Iterator

import httpx

from .. import stages

RELAY_URL = os.environ.get("PARSE_VIDEO_RELAY_CN", "").strip()
RELAY_TOKEN = os.environ.get("PARSE_VIDEO_RELAY_TOKEN", "").strip()

_DROP = {"host", "content-length", "connection", "accept-encoding"}

# 请求 extensions 里的键：这次请求最多要多少字节正文。中继要把正文收完才回，
# 源站不理会 Range 时靠它让边缘节点及时停手，不把整个文件缓冲下来。
MAX_BYTES = "relay_max_bytes"

# 经中继的一次请求，每个阶段（连接 / 读 / 写 / 等连接池）最多等这么久。调用方给了更短的超时就按它的来，
# 更长的仍以此为限。
DEFAULT_TIMEOUT = 40.0


def enabled() -> bool:
    return bool(RELAY_URL and RELAY_TOKEN)


# ------------------------------------------------------------------ 边缘取图: 浏览器直接找国内边缘节点要图

# 服务器在海外时, 图片走 /api/proxy 要 国内 CDN -> 海外 -> 国内 跨两次太平洋。
# 中继的边缘节点本来就在国内, 让它给浏览器直接送图, 两段都在国内。
# 默认关: 中继脚本（esa-relay 分支）要先部署带 /img 的新版, 否则只会白白多一次失败再回退
EDGE_IMG = os.environ.get("PARSE_VIDEO_EDGE_IMG", "0") == "1"

# 和中继脚本的 IMG_REFERERS 保持一致
_EDGE_IMG_HOSTS = ("xhscdn.com", "xiaohongshu.com", "douyinpic.com", "yximgs.com", "hdslb.com", "sinaimg.cn")


def edge_img_enabled() -> bool:
    return EDGE_IMG and enabled() and RELAY_URL.endswith("/relay")


# 视频 / 音频也让浏览器直接找国内边缘节点（/media）：以前经服务器转发，国内 CDN -> 海外 -> 国内跨两次太平洋，
# 是全站流量的六成。同样默认关：中继脚本要先部署带 /media 的新版
EDGE_MEDIA = os.environ.get("PARSE_VIDEO_EDGE_MEDIA", "0") == "1"

# 和中继脚本的 MEDIA_REFERERS 保持一致
_EDGE_MEDIA_HOSTS = (
    "douyinvod.com",
    "365yg.com",
    "zjcdn.com",
    "douyinstatic.com",
    "xhscdn.com",
    "xiaohongshu.com",
    "kwimgs.com",
    "kwaicdn.com",
    "ndcimgs.com",
    "yximgs.com",
    "bilivideo.com",
    "bilivideo.cn",
    "weibocdn.com",
)


def edge_media_enabled() -> bool:
    return EDGE_MEDIA and enabled() and RELAY_URL.endswith("/relay")


def edge_origin() -> str:
    """给 CSP img-src 用。"""
    u = httpx.URL(RELAY_URL)
    return f"{u.scheme}://{u.netloc.decode()}"


# 实况打包时服务器自己拉的国内媒体 CDN：上面的图片 CDN，加上抖音实况视频的几家
_RELAY_MEDIA_HOSTS = _EDGE_IMG_HOSTS + ("douyinvod.com", "zjcdn.com", "365yg.com")


def _cdn_of(url: str, hosts: tuple[str, ...]) -> str:
    host = (httpx.URL(url).host or "").lower()
    return next((s for s in hosts if host == s or host.endswith("." + s)), "")


def is_cn_image(url: str) -> bool:
    """国内平台的图片 CDN（白名单同 _EDGE_IMG_HOSTS）。"""
    return bool(_cdn_of(url, _EDGE_IMG_HOSTS))


def cn_media_cdn(url: str) -> str:
    """能走中继兜底的国内媒体 CDN 主域名，不是返回空串。"""
    return _cdn_of(url, _RELAY_MEDIA_HOSTS)


def _edge_url(kind: str, url: str, ttl: int) -> str:
    """签名带过期时间, 过期后边缘节点拒绝。kind 是边缘的路径（img / media），也写进签名里，图片的签名拿不去取视频。

    过期时间取到整点再加 ttl（至少还有 ttl 秒）：同一个文件一小时内地址不变, 浏览器缓存才用得上。
    以前按秒算, 每次解析出来的地址都不一样, 重新解析同一条作品图片要全部重新下载。
    """
    exp = (int(time.time()) // 3600 + 1) * 3600 + ttl
    sig = hmac.new(RELAY_TOKEN.encode(), f"{kind}\n{exp}\n{url}".encode(), hashlib.sha256).hexdigest()[:32]
    return str(httpx.URL(f"{RELAY_URL[: -len('/relay')]}/{kind}", params={"url": url, "e": exp, "s": sig}))


def edge_img_url(url: str, ttl: int) -> str | None:
    """白名单里的图片 CDN 才给边缘地址。"""
    return _edge_url("img", url, ttl) if is_cn_image(url) else None


def edge_media_url(url: str, ttl: int) -> str | None:
    """白名单里的音视频 CDN 才给边缘地址。下载时页面在后面加 &dl=1&name=<文件名>（不在签名里，边缘会清洗）。"""
    return _edge_url("media", url, ttl) if _cdn_of(url, _EDGE_MEDIA_HOSTS) else None


class RelayTransport(httpx.AsyncBaseTransport):
    def __init__(self, relay_url: str = RELAY_URL, token: str = RELAY_TOKEN, timeout: float = DEFAULT_TIMEOUT):
        self.relay_url = relay_url
        self.token = token
        self._timeout = timeout
        # 中继地址是固定的一个域名, 连接留着重复用。httpx 默认 keepalive 只保 5 秒,
        # 解析请求零零散散地来, 5 秒一过连接就没了, 每次都要重做 DNS+TCP+TLS(实测 642ms)
        # HTTP/2：一次解析里并发的几个请求（B站 一次 2 个）共用这一条连接。HTTP/1.1 时第二个请求只能
        # 另开一条，保活只焐着第一条，第二条每次都是冷的：跨洋 TCP+TLS 握手，B站 解析多 1~2 秒（2026-10 实测）
        self._client = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            http2=True,
            limits=httpx.Limits(max_keepalive_connections=20, keepalive_expiry=300.0),
        )

    def _timeout_for(self, request: httpx.Request) -> httpx.Timeout:
        """外层客户端的超时在 extensions 里，发往中继的是另一个请求，不带过去就不生效。"""
        asked = request.extensions.get("timeout") or {}
        limits = {phase: asked.get(phase) for phase in ("connect", "read", "write", "pool")}
        return httpx.Timeout(**{k: self._timeout if v is None else min(v, self._timeout) for k, v in limits.items()})

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        headers = {k: v for k, v in request.headers.items() if k.lower() not in _DROP}
        relay_headers = {
            "x-relay-token": self.token,
            "x-relay-method": request.method,
            "x-relay-headers": base64.b64encode(json.dumps(headers, ensure_ascii=False).encode("utf-8")).decode(),
            "x-relay-accept": "gzip",
            "content-type": "application/octet-stream",
        }
        if limit := request.extensions.get(MAX_BYTES):
            relay_headers["x-relay-max"] = str(int(limit))
        relay_request = self._client.build_request(
            "POST",
            self.relay_url,
            params={"url": str(request.url)},
            headers=relay_headers,
            content=body,
            timeout=self._timeout_for(request),
        )
        with _relay_errors():
            resp = await self._client.send(relay_request, stream=True)
            try:
                complete = await _read(resp)
            finally:
                await resp.aclose()
        if resp.status_code != 200:
            err = httpx.TransportError(f"中继返回 {resp.status_code}: {resp.text[:120]}", request=request)
            raise stages.mark(err, stages.RELAY, detail=f"http_{resp.status_code}")
        status = int(resp.headers.get("x-relay-status", "599"))
        if status == 599:
            err = httpx.ConnectError(f"中继访问目标失败: {resp.headers.get('x-relay-error', '')}", request=request)
            raise stages.mark(err, stages.RELAY, detail="target")
        try:
            pairs = json.loads(base64.b64decode(resp.headers.get("x-relay-headers", "e30=")).decode("utf-8"))
        except Exception:  # noqa: BLE001
            pairs = []
        content = _body(resp, request) if complete else b""
        return httpx.Response(status, headers=[(k, v) for k, v in pairs], content=content, request=request)

    async def ping(self) -> None:
        """戳一下中继本身，不产生任何出站请求。

        带 token 但不带 url 的请求会被中继直接 400 回来（见中继脚本的
        relay()），只走一个到边缘节点的往返，是最省的保活方式。
        """
        await self._client.post(
            self.relay_url,
            params={"url": ""},
            headers={"x-relay-token": self.token, "x-relay-method": "GET"},
            content=b"",
        )

    async def aclose(self) -> None:
        await self._client.aclose()


@contextlib.contextmanager
def _relay_errors() -> Iterator[None]:
    """连不上中继、连接断在半路算中继的问题。读超时不算：中继要等目标站回完才回，
    多半是目标站慢，仍记在原来那一步，日志里带 via=relay。"""
    try:
        yield
    except httpx.ReadTimeout:
        raise
    except httpx.TransportError as err:
        connecting = isinstance(err, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
        stages.mark(err, stages.RELAY, detail="connect" if connecting else "broken")
        raise


async def _read(resp: httpx.Response) -> bool:
    """收中继回来的正文。正文断了、但目标回的是跳转时返回 False，由调用方按空正文处理。

    有的源站给跳转配一个声明了 gzip 的 0 字节正文（QQ 音乐短链），边缘运行时去解压它会出错，
    响应头到了之后流被重置。跳转要的 Location 已经在头里，不该为此判整次请求失败。
    """
    try:
        await resp.aread()
    except httpx.TransportError:
        if resp.status_code == 200 and resp.headers.get("x-relay-status", "").startswith("3"):
            return False
        raise
    return True


def _body(resp: httpx.Response, request: httpx.Request) -> bytes:
    """中继回程压过的（x-relay-encoding: gzip）在这里解开。中继是边收边压边发的，上游断在半路时 gzip 不完整。"""
    if resp.headers.get("x-relay-encoding") != "gzip":
        return resp.content
    try:
        return gzip.decompress(resp.content)
    except (OSError, EOFError, zlib.error) as err:  # 截断 / 头坏了 / 压缩数据中间坏了
        broken = httpx.ReadError(f"中继返回的数据不完整: {err}", request=request)
        raise stages.mark(broken, stages.RELAY, detail="broken") from err


@functools.cache
def shared_transport() -> RelayTransport:
    """全局共用一个中继 transport。

    以前每次 create_async_client() 都 new 一个 RelayTransport, 每个都自带一个
    AsyncClient, 于是每次解析调用都要重新对中继握手。单例之后一次 B站 解析
    实测从 1098ms/次降到 268ms/次。
    """
    return RelayTransport()


async def keepalive(interval: float = 60.0) -> None:
    """定期戳中继，把那条跨洋连接焐着。

    实测（美国机房 -> 阿里云 ESA）：冷连接 1305ms，热连接 184ms，差的是一次
    跨太平洋的 TCP+TLS 握手。空闲 70 秒连接还在，130 秒就凉了，中继那端的
    idle timeout 在两者之间。

    解析请求零零散散地来，不保活的话大部分用户都正好撞在冷连接上，平白多等
    1.3 秒——站点流量越小，撞中的比例越高。每分钟一个 400 空响应换掉这 1.3 秒，
    很划算。
    """
    tr = shared_transport()
    while True:
        with contextlib.suppress(Exception):  # 保活失败就等下一轮, 别影响主服务
            await tr.ping()
        await asyncio.sleep(interval)


async def aclose_shared() -> None:
    if shared_transport.cache_info().currsize:
        await shared_transport().aclose()
        shared_transport.cache_clear()
