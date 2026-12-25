"""Thin async wrapper around the ffmpeg binary.

We prefer an ffmpeg on PATH; otherwise the one bundled with imageio-ffmpeg is
copied into data/bin so yt-dlp can find it under its normal name too.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from . import config

log = logging.getLogger("uvicorn.error")

ProgressCb = Callable[[float], Awaitable[None] | None]


@functools.cache
def ffmpeg_path() -> str:
    if found := shutil.which("ffmpeg"):
        return found
    local = config.BIN_DIR / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
    if not local.exists():
        import imageio_ffmpeg  # bundled binary, ~80MB, no ffprobe

        config.BIN_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(imageio_ffmpeg.get_ffmpeg_exe(), local)
    return str(local)


def ffmpeg_dir() -> str:
    return str(Path(ffmpeg_path()).parent)


def _local_inputs(args: list[str]) -> list[str]:
    """每个 -i 前面加 -protocol_whitelist file：输入只能是本机文件。

    处理的都是用户上传 / 平台给的不可信媒体，文件里引用的 http / tcp / rtmp 地址一律不让 ffmpeg 去连。
    ffmpeg 的 HLS 等解复用器默认也有限制，这里写死成我们自己的规则，不靠它的实现细节。
    """
    out: list[str] = []
    for arg in args:
        if arg == "-i":
            out += ["-protocol_whitelist", "file"]
        out.append(arg)
    return out


@dataclass
class ProbeInfo:
    duration: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    has_audio: bool = False
    rotation: int = 0
    hdr: str = ""  # HDR 传递函数（arib-std-b67 = HLG，smpte2084 = PQ）；普通视频是空串


_DUR_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VID_RE = re.compile(r"Video:.*?\s(\d{2,5})x(\d{2,5})")
_HDR_RE = re.compile(r"Video:.*?\b(arib-std-b67|smpte2084)\b")
_FPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*fps")
_ROT_RE = re.compile(r"rotate\s*:\s*(-?\d+)|rotation of (-?\d+(?:\.\d+)?) degrees")


async def probe(path: str | os.PathLike) -> ProbeInfo:
    """Parse `ffmpeg -i` stderr — we don't ship ffprobe."""
    proc = await asyncio.create_subprocess_exec(
        ffmpeg_path(),
        "-hide_banner",
        *_local_inputs(["-i", str(path)]),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, err = await proc.communicate()
    text = err.decode("utf-8", "replace")
    info = ProbeInfo()
    if m := _DUR_RE.search(text):
        h, mnt, s = m.groups()
        info.duration = int(h) * 3600 + int(mnt) * 60 + float(s)
    if m := _VID_RE.search(text):
        info.width, info.height = int(m.group(1)), int(m.group(2))
    if m := _FPS_RE.search(text):
        info.fps = float(m.group(1))
    if m := _ROT_RE.search(text):
        info.rotation = int(float(m.group(1) or m.group(2)))
        if info.rotation % 180 != 0:
            info.width, info.height = info.height, info.width
    if m := _HDR_RE.search(text):
        info.hdr = m.group(1)
    info.has_audio = "Audio:" in text
    return info


def threads_per_job() -> int:
    """几个任务并行时把核心分摊开，免得互相抢到都很慢。"""
    if config.FFMPEG_THREADS > 0:
        return config.FFMPEG_THREADS
    return max(1, (os.cpu_count() or 2) // max(1, config.MAX_CONCURRENT_JOBS))


def _progress_fraction(line: bytes, total: float | None) -> float | None:
    """`-progress` 输出里的 out_time_us= / out_time_ms= 行换算成 0~0.99；别的行返回 None。"""
    text = line.decode("utf-8", "replace").strip()
    if not total or not text.startswith(("out_time_us=", "out_time_ms=")):
        return None
    try:
        us = int(text.split("=", 1)[1])  # ffmpeg labels both keys in microseconds
    except ValueError:
        return None
    return max(0.0, min(0.99, us / 1_000_000 / total))


async def run(args: list[str], total: float | None = None, on_progress: ProgressCb | None = None) -> None:
    """Run ffmpeg, streaming `-progress` output into on_progress(0..1).

    任务被取消（超时 / 用户取消）时会把 ffmpeg 一起杀掉，不留孤儿进程。
    """
    cmd = [
        ffmpeg_path(),
        "-hide_banner",
        "-y",
        "-nostats",
        "-loglevel",
        "error",
        "-threads",
        str(threads_per_job()),
        "-progress",
        "pipe:1",
        *_local_inputs(args),
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    assert proc.stdout is not None
    last = -1.0
    try:
        while line := await proc.stdout.readline():
            frac = _progress_fraction(line, total) if on_progress else None
            if frac is None or frac - last < 0.01:
                continue
            last = frac
            r = on_progress(frac)
            if asyncio.iscoroutine(r):
                await r
        _, err = await proc.communicate()
    except asyncio.CancelledError:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
    if proc.returncode != 0:
        msg = err.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError("ffmpeg 失败: " + (msg[-1] if msg else f"exit {proc.returncode}"))


def _even_scale(width: int | None, max_height: int | None = None) -> str:
    """Scale expression keeping aspect ratio and even dimensions (required by yuv420p)."""
    if width:
        return f"scale={width}:-2:flags=lanczos"
    if max_height:
        return f"scale=-2:'min({max_height},ih)':flags=lanczos"
    return "scale=trunc(iw/2)*2:trunc(ih/2)*2"


@functools.cache
def _can_tone_map() -> bool:
    """zscale 是编译选项，个别精简版 ffmpeg 没有；没有就按原来的方式转，颜色偏灰但不失败。"""
    listed = subprocess.run(
        [ffmpeg_path(), "-hide_banner", "-filters"], capture_output=True, text=True, timeout=15, check=False
    ).stdout
    found = {parts[1] for line in listed.splitlines() if len(parts := line.split()) > 1}
    if {"zscale", "tonemap"} <= found:
        return True
    log.warning("ffmpeg 没有 zscale / tonemap 滤镜，HDR 视频转换后颜色会偏灰")
    return False


# HDR 参考白 203 尼特（BT.2408）对应 SDR 的白，高光按 1000 尼特封顶压进来
_HDR_WHITE = 203
_HDR_PEAK = 1000 / _HDR_WHITE


async def _tone_map(src: str) -> str:
    """HDR（HLG / PQ）转普通亮度和 BT.709 的滤镜，带前导逗号；普通视频返回空串，处理方式不变。

    GIF、JPG 和 8 位 H.264 都按普通亮度显示，不换算画面会发灰、褪色。放在缩放和降帧之后，浮点运算的像素少。
    """
    hdr = (await probe(src)).hdr
    if not hdr or not await asyncio.to_thread(_can_tone_map):
        return ""
    return (
        f",zscale=pin=bt2020:tin={hdr}:min=bt2020nc:p=bt709:t=linear:m=gbr:r=pc:npl={_HDR_WHITE},format=gbrpf32le"
        f",tonemap=mobius:desat=0:peak={_HDR_PEAK:.3f}"
        ",zscale=p=bt709:t=bt709:m=bt709:r=tv,format=yuv420p"
    )


async def make_gif(
    src: str,
    dst: str,
    *,
    start: float,
    duration: float,
    fps: int,
    width: int,
    dither: str = "bayer",
    speed: float = 1.0,
    colors: int = 256,
    max_height: int | None = None,
    max_bytes: int | None = None,
    on_progress: ProgressCb | None = None,
) -> None:
    dither_opt = {
        "bayer": "dither=bayer:bayer_scale=4",
        "sierra2_4a": "dither=sierra2_4a",
        "none": "dither=none",
    }.get(dither, "dither=bayer:bayer_scale=4")
    speed = max(0.25, min(4.0, speed))
    pts = "" if abs(speed - 1.0) < 1e-3 else f"setpts=PTS/{speed},"
    scale = _even_scale(width)
    if max_height:
        scale = (
            f"scale=w='min({width},iw)':h='min({max_height},ih)':"
            "force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos"
        )
    vf = (
        f"[0:v]{pts}fps={fps},{scale}{await _tone_map(src)},split[a][b];"
        f"[a]palettegen=max_colors={colors}:stats_mode=diff[p];"
        f"[b][p]paletteuse={dither_opt}:diff_mode=rectangle"
    )
    out_dur = duration / speed
    await run(
        [
            "-ss",
            f"{start:.3f}",
            "-t",
            f"{duration:.3f}",
            "-i",
            src,
            "-filter_complex",
            vf,
            "-loop",
            "0",
            "-an",
            *(["-fs", str(max_bytes)] if max_bytes else []),
            dst,
        ],
        total=out_dur,
        on_progress=on_progress,
    )


# 实况 / 动态照片的帧率；动态照片用它把封面时间换算成帧序号
LIVE_FPS = 30


async def encode_segment(
    src: str,
    dst: str,
    *,
    start: float,
    duration: float,
    max_height: int = 1080,
    fps: int = LIVE_FPS,
    container: str = "mov",
    extra_metadata: dict[str, str] | None = None,
    on_progress: ProgressCb | None = None,
) -> None:
    """H.264 + AAC clip, the building block for live / motion photos."""
    tone_map = await _tone_map(src)
    args = [
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{duration:.3f}",
        "-i",
        src,
        "-vf",
        f"{_even_scale(None, max_height)},fps={fps}{tone_map}",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "21",
        "-profile:v",
        "high",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart+use_metadata_tags",
        "-map_metadata",
        "-1",
    ]
    if tone_map:
        args += ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
    for k, v in (extra_metadata or {}).items():
        args += ["-metadata", f"{k}={v}"]
    args += ["-f", container, dst]
    await run(args, total=duration, on_progress=on_progress)


async def remux_motion_photo(src: str, dst: str) -> None:
    """合并分片 MP4 的样本表，保留原始音视频，供相册读取 moov 内的 lpex。"""
    await run(["-i", src, "-map", "0:v:0", "-map", "0:a?", "-c", "copy", "-movflags", "+faststart", "-f", "mp4", dst])


async def remux_live(src: str, dst: str, *, identifier: str) -> None:
    """平台自带的实况视频 (H.264 小片段) 不重编码, 直接换成 MOV 并写入 Apple 配对标识。"""
    await run(
        [
            "-i",
            src,
            "-c",
            "copy",
            "-map_metadata",
            "-1",
            "-movflags",
            "+faststart+use_metadata_tags",
            "-metadata",
            f"com.apple.quicktime.content.identifier={identifier}",
            "-f",
            "mov",
            dst,
        ]
    )


async def extract_frame(src: str, dst: str, *, at: float, max_height: int = 1080) -> None:
    await run(
        [
            "-ss",
            f"{at:.3f}",
            "-i",
            src,
            "-frames:v",
            "1",
            "-vf",
            _even_scale(None, max_height) + await _tone_map(src),
            "-q:v",
            "2",
            "-f",
            "image2",
            dst,
        ]
    )


# 缩略图条每格间隔不小于这么多秒时只解关键帧（见 filmstrip）
_KEYFRAME_STRIP_STEP = 8.0


async def filmstrip(src: str, dst: str, *, duration: float, frames: int = 16, height: int = 72) -> None:
    """One JPEG with `frames` thumbnails side by side — the trimmer's backdrop."""
    frames = max(2, min(40, frames))
    step = max(duration / frames, 0.04)
    # fps 滤镜要把整段视频每一帧都解出来：720p 3.5 分钟实测 5.9 秒，转换器打开后用户就干等这张图。
    # 格子隔得远（长视频）就只解关键帧，同一条 0.4 秒；平台视频的关键帧一般 2~5 秒一个，每格还能落在不同画面上。
    # 短视频不行：49 秒的抖音只有 11 个关键帧，切 16 格会出现连续几格一样、最后一格是黑的（2026-10 实测），
    # 好在短视频完整解码本来就快（同一条 1.2 秒）
    keyframes_only = ["-skip_frame", "nokey"] if step >= _KEYFRAME_STRIP_STEP else []
    await run(
        [
            *keyframes_only,
            "-i",
            src,
            "-vf",
            f"fps=1/{step:.4f},scale=-2:{height}{await _tone_map(src)},tile={frames}x1",
            "-frames:v",
            "1",
            "-q:v",
            "5",
            "-f",
            "image2",
            dst,
        ]
    )
