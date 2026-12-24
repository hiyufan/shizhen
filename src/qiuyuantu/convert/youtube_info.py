"""YouTube 解析结果的短期复用：下载时直接用刚解析出的格式，不再向 YouTube 重新提取一遍。

媒体地址绑定出口 IP，换了出口就不能用，所以连同解析时的出口一起记。内容含签名地址，只放内存、不写日志。
"""

import copy
import threading
import time
from typing import Any

from .youtube_native import video_id

# 直链约 6 小时过期；用户多半解析完几分钟内就下载，留短一点，少占内存
_TTL = 3600
_LIMIT = 32
# 下载用不到、体积却很大的字段（自动字幕有上百种语言的地址）
_UNUSED = ("automatic_captions", "subtitles", "heatmap", "requested_formats", "requested_downloads")

_items: dict[str, tuple[float, str, dict[str, Any]]] = {}
# 解析在事件循环里写，下载在线程里读
_lock = threading.Lock()


def remember(url: str, info: dict[str, Any], proxy: str | None) -> None:
    if not (vid := video_id(url)) or info.get("id") != vid:
        return
    slim = {key: value for key, value in info.items() if key not in _UNUSED}
    now = time.monotonic()
    with _lock:
        _items.pop(vid, None)
        for key in [k for k, (at, _, _) in _items.items() if now - at >= _TTL]:
            del _items[key]
        while len(_items) >= _LIMIT:
            del _items[next(iter(_items))]
        _items[vid] = (now, proxy or "", slim)


def recall(url: str, proxy: str | None) -> dict[str, Any] | None:
    """同一出口下还没过期的解析结果；yt-dlp 处理时会改动字典，给的是副本。"""
    with _lock:
        hit = _items.get(video_id(url) or "")
    if not hit or time.monotonic() - hit[0] >= _TTL or hit[1] != (proxy or ""):
        return None
    return copy.deepcopy(hit[2])


def forget(url: str) -> None:
    with _lock:
        _items.pop(video_id(url) or "", None)


def clear() -> None:
    with _lock:
        _items.clear()
