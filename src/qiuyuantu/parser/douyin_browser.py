"""抖音匿名图文专用的 Chromium 进程与 CDP 连接。每个页面独立接收主文档和渲染事件。"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import signal
import sys
import tempfile
from pathlib import Path

# 作品地址来自 HTML 和播放器属性。保留页面脚本、样式和数据请求，跳过媒体下载、字体与推荐流。
_BLOCKED = [
    "*.woff*",
    "*.ttf*",
    "*.mp4*",
    "*.m4s*",
    "*.mp3*",
    "*.m3u8*",
    "*://*.douyinvod.com/*",
    "*://*.douyinpic.com/*",
    "*://*.byteimg.com/*",
    "*://*.douyinstatic.com/*/image/*",
    "*://mcs.zijieapi.com/*",
    "*://mon.zijieapi.com/*",
    "*://www.douyin.com/aweme/v1/web/tab/feed/*",
]


def _browser_root(package: Path) -> Path:
    root = os.getenv("PLAYWRIGHT_BROWSERS_PATH")
    if root == "0":
        return package / ".local-browsers"
    if root:
        return Path(root)
    if sys.platform == "darwin":
        cache = Path.home() / "Library/Caches"
    elif os.name == "nt":
        cache = Path(os.environ["LOCALAPPDATA"])
    else:
        cache = Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache")
    return cache / "ms-playwright"


def _executable() -> Path:
    import playwright

    # Web 镜像还有 YouTube 的另一版 Chromium，只使用当前解释器安装的版本。
    package = Path(playwright.__file__).parent / "driver/package"
    browsers = json.loads((package / "browsers.json").read_text(encoding="utf-8"))["browsers"]
    revision = next(b["revision"] for b in browsers if b["name"] == "chromium-headless-shell")
    directory = _browser_root(package) / f"chromium_headless_shell-{revision}"
    name = "chrome-headless-shell.exe" if os.name == "nt" else "chrome-headless-shell"
    binary = next(directory.glob(f"chrome-headless-shell-*/{name}"), None)
    if not binary:
        raise FileNotFoundError("请运行 python -m playwright install --only-shell chromium")
    return binary


# 主进程被强制结束时来不及清理。守护进程读到标准输入关闭，就收掉浏览器和临时目录。
# exec 之后 $$ 是浏览器的进程号，守护进程与它同组，正常关闭时由 _stop 一并结束。
_GUARD = """
exec 3<&0
( read -r _ <&3; kill -9 $$; sleep 1; rm -rf -- "$0"; kill -9 0 ) >/dev/null 2>&1 &
exec 3<&-
exec "$@" </dev/null
"""


def _command(executable: Path, profile: str) -> list[str]:
    command = [
        str(executable),
        "--headless",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--disable-background-networking",
        "--disable-background-timer-throttling",
        "--disable-blink-features=AutomationControlled",
        "--mute-audio",
        "--no-startup-window",
        "--remote-debugging-address=127.0.0.1",
        "--remote-debugging-port=0",
        f"--user-data-dir={profile}",
    ]
    return ["/bin/sh", "-c", _GUARD, profile, *command] if os.name == "posix" else command


async def _endpoint(stderr: asyncio.StreamReader) -> str:
    while line := await stderr.readline():
        if line.startswith(b"DevTools listening on ws://127.0.0.1:"):
            return line.split()[-1].decode()
    raise ConnectionError("Chromium 启动失败")


async def _drain(stderr: asyncio.StreamReader) -> None:
    while await stderr.read(65536):
        pass


class Browser:
    """一条浏览器连接复用多个页面，命令按 id 配对，事件按 sessionId 分发。"""

    def __init__(self, process, profile, socket, drain):
        self.process = process
        self._profile = profile
        self._socket = socket
        self._drain = drain
        self._connected = True
        self._serial = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._pages: dict[str, Page] = {}
        self._reader = asyncio.create_task(self._receive())

    @classmethod
    async def launch(cls) -> Browser:
        from websockets.asyncio.client import connect

        executable = await asyncio.to_thread(_executable)
        profile = tempfile.TemporaryDirectory(prefix="douyin-")
        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                *_command(executable, profile.name),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=os.name == "posix",
            )
            endpoint = await asyncio.wait_for(_endpoint(process.stderr), 10)
            drain = asyncio.create_task(_drain(process.stderr))
            socket = await connect(
                endpoint, proxy=None, compression=None, max_size=16 << 20, open_timeout=5, close_timeout=1
            )
            return cls(process, profile, socket, drain)
        except BaseException:
            if process is not None:
                await _stop(process)
            await asyncio.to_thread(profile.cleanup)
            raise

    def is_connected(self) -> bool:
        return self._connected and self.process.returncode is None

    async def call(self, method: str, *, session: str = "", **params) -> dict:
        if not self.is_connected():
            raise ConnectionError("Chromium 已断开")
        self._serial += 1
        key = self._serial
        message = {"id": key, "method": method, "params": params}
        if session:
            message["sessionId"] = session
        reply = self._pending[key] = asyncio.get_running_loop().create_future()
        try:
            await self._socket.send(json.dumps(message))
            # 导航已有分轮时限，第二轮允许等到 25 秒。
            result = await reply if method == "Page.navigate" else await asyncio.wait_for(reply, 15)
        finally:
            self._pending.pop(key, None)
        if result is None:
            raise ConnectionError("Chromium 已断开")
        if "error" in result:
            raise RuntimeError(result["error"]["message"])
        return result["result"]

    async def _receive(self) -> None:
        from websockets.exceptions import ConnectionClosed

        try:
            async for raw in self._socket:
                self._dispatch(json.loads(raw))
        except ConnectionClosed:
            pass
        finally:
            self._connected = False
            for future in self._pending.values():
                if not future.done():
                    future.set_result(None)
            for page in self._pages.values():
                page.disconnected()
            self._pages.clear()
            # 命令行和库调用可能直接结束事件循环；断开连接时也必须收掉整个浏览器。
            await _stop(self.process)
            await asyncio.gather(self._drain, return_exceptions=True)
            await asyncio.to_thread(self._profile.cleanup)

    def _dispatch(self, message: dict) -> None:
        if "id" in message:
            future = self._pending.get(message["id"])
            if future is not None and not future.done():
                future.set_result(message)
            return
        method = message["method"]
        data = message.get("params", {})
        if method == "Target.detachedFromTarget":
            if page := self._pages.pop(data["sessionId"], None):
                page.disconnected()
        elif page := self._pages.get(message.get("sessionId")):
            page.event(method, data)

    async def new_context(self, ua: str) -> Context:
        data = await self.call("Target.createBrowserContext", disposeOnDetach=True)
        return Context(self, data["browserContextId"], ua)

    async def close(self) -> None:
        # 上一个 asyncio.run 退出时，读取任务可能已经取消并回收完进程。
        if self._reader.cancelled():
            return
        try:
            if self.is_connected():
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self.call("Browser.close"), 2)
        finally:
            await self._socket.close()
            await asyncio.shield(self._reader)


async def _stop(process: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError):
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        elif process.returncode is None:
            process.kill()
    await process.wait()


class Context:
    def __init__(self, browser: Browser, context_id: str, ua: str):
        self.browser = browser
        self.context_id = context_id
        self.ua = ua

    async def new_page(self) -> Page:
        # 接口先返回时解析任务会被取消。取到已分配的 targetId 才能把刚开的页面关掉。
        create = asyncio.create_task(
            self.browser.call("Target.createTarget", url="about:blank", browserContextId=self.context_id)
        )
        try:
            target = (await asyncio.shield(create))["targetId"]
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await self.browser.call("Target.closeTarget", targetId=(await create)["targetId"])
            raise
        page = Page(self.browser, target)
        try:
            await page.attach(self.ua)
        except BaseException:
            await page.close()
            raise
        return page

    async def close(self) -> None:
        await self.browser.call("Target.disposeBrowserContext", browserContextId=self.context_id)


class Document:
    """响应头先于响应体到达。只有 loadingFinished 之后才能取正文。"""

    def __init__(self, page: Page, request_id: str):
        self.page = page
        self.request_id = request_id
        self.finished = asyncio.Event()
        self.failed = False

    async def text(self) -> str:
        await self.finished.wait()
        if self.failed:
            return ""
        data = await self.page.send("Network.getResponseBody", requestId=self.request_id)
        if data["base64Encoded"]:
            return base64.b64decode(data["body"]).decode()
        return data["body"]


class Page:
    def __init__(self, browser: Browser, target: str):
        self.browser = browser
        self.target = target
        self.session = ""
        self.url = "about:blank"
        self._main_frame = ""
        self._navigating = False
        self._loaded = asyncio.Event()
        self._closed = asyncio.Event()
        self._documents: asyncio.Queue[Document | None] = asyncio.Queue()
        self._loading: Document | None = None

    async def attach(self, ua: str) -> None:
        result = await self.browser.call("Target.attachToTarget", targetId=self.target, flatten=True)
        self.session = result["sessionId"]
        self.browser._pages[self.session] = self
        await self.send("Page.enable")
        self._main_frame = (await self.send("Page.getFrameTree"))["frameTree"]["frame"]["id"]
        # 抖音的 Service Worker 会在最后一个页面关闭后继续持有整个渲染进程。
        # 与 Playwright 的 service_workers="block" 一样，只在这份匿名页面里禁止注册。
        await self.send(
            "Page.addScriptToEvaluateOnNewDocument",
            source="if (self.ServiceWorkerContainer) ServiceWorkerContainer.prototype.register = async () => {};",
        )
        await self.send("Network.enable")
        await self.send("Network.setBlockedURLs", urls=_BLOCKED)
        await self.send("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        await self.send("Emulation.setUserAgentOverride", userAgent=ua, acceptLanguage="zh-CN")
        await self.send("Emulation.setLocaleOverride", locale="zh-CN")

    async def send(self, method: str, **params) -> dict:
        return await self.browser.call(method, session=self.session, **params)

    def event(self, method: str, data: dict) -> None:
        if method == "Network.responseReceived":
            self._response(data)
        elif method in ("Network.loadingFinished", "Network.loadingFailed"):
            if self._loading and self._loading.request_id == data["requestId"]:
                self._finish_document(failed=method == "Network.loadingFailed")
        elif method in ("Page.frameStartedLoading", "Page.frameStoppedLoading") and data["frameId"] == self._main_frame:
            self._navigating = method == "Page.frameStartedLoading"
        elif method == "Page.frameNavigated" and data["frame"]["id"] == self._main_frame:
            self.url = data["frame"]["url"]
        elif method == "Page.domContentEventFired":
            self._loaded.set()
        elif method == "Inspector.targetCrashed":
            self.disconnected()

    def _response(self, data: dict) -> None:
        if data["type"] != "Document" or data.get("frameId") != self._main_frame:
            return
        if 300 <= data["response"]["status"] < 400:
            return
        self.url = data["response"]["url"]
        self._navigating = False
        self._loaded.clear()
        # 只跟踪主框架。重载可能打断上一份正文，不能继续等旧请求的 loadingFinished。
        self._finish_document(failed=True)
        self._loading = Document(self, data["requestId"])
        self._documents.put_nowait(self._loading)

    def _finish_document(self, *, failed: bool) -> None:
        if self._loading:
            self._loading.failed = failed
            self._loading.finished.set()
            self._loading = None

    @property
    def reloading(self) -> bool:
        return self._navigating or not self._documents.empty()

    def disconnected(self) -> None:
        self._closed.set()
        self._loaded.set()
        self._documents.put_nowait(None)
        self._finish_document(failed=True)

    async def navigate(self, url: str) -> Document:
        result = await self.send("Page.navigate", url=url)
        if "errorText" in result:
            raise ConnectionError(result["errorText"])
        return await self.next_document()

    async def next_document(self) -> Document:
        doc = await self._documents.get()
        if doc is None:
            raise ConnectionError("图文页面已关闭")
        return doc

    async def wait_dom(self) -> None:
        await self._loaded.wait()
        if self._closed.is_set():
            raise ConnectionError("图文页面已关闭")

    async def evaluate(self, expression: str) -> dict:
        result = await self.send("Runtime.evaluate", expression=f"({expression})()", returnByValue=True)
        if "exceptionDetails" in result:
            raise RuntimeError(result["exceptionDetails"]["text"])
        return result["result"]["value"]

    async def close(self) -> None:
        try:
            if self.browser.is_connected():
                await self.browser.call("Target.closeTarget", targetId=self.target)
                # closeTarget 仅确认收到请求，收到 detached 事件后再把并发名额交给下一页。
                if self.session:
                    await asyncio.wait_for(self._closed.wait(), 2)
        finally:
            self.browser._pages.pop(self.session, None)
