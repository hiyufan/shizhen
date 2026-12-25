"""各家安卓相册认动态照片要的私有标记。

只写 Google 的 Motion Photo XMP 时，Google 相册、较新的小米和荣耀能认，其余几家当静态图。它们各自还要：
- vivo / iQOO：视频后面的 `uuid` box（usertype 是 `vivoMediaExtInfo`），相册从文件末尾往回找里面的
  `cameralbum!`；视频 moov 里的 `lpex` box，记封面帧时间和画面尺寸；
- OPPO / 一加 / 真我：同一个 `lpex` box、XMP 的 OpCamera 字段、EXIF UserComment 以 `oplus_` 开头；
- 小米（MIUI）：EXIF 里的厂商标签 0x8897 = 1；
- 三星：文件末尾的 SEF 索引（`SEFH` … `SEFT`）。

前三家互不冲突，写在同一份文件里。三星和 vivo 都要占文件末尾，只能二选一，所以三星手机单独出一份。

格式没有公开文档，依据是几个开源工具对真机样本的分析，字段名和固定值不要随意改动：
- vivo：https://github.com/yuting-ou/VivoLivePhoto （X200 系列真机）、
  https://github.com/Jadis038/galins-live-workshop （原厂样本里的 uuid box）
- OPPO：https://github.com/Zhaoyiteng364/nowatermark （一加 Ace 2V 真机逐项试过）、
  https://github.com/Young-Spark/oppo-live-photo-maker （Find X7 Ultra 真机）
- 小米：https://github.com/youyang12138/douyin-live-photo
- 三星：https://github.com/PetrVys/MotionPhoto2
"""

from __future__ import annotations

import json
import mmap
import struct
from collections.abc import Iterator
from typing import BinaryIO, NamedTuple

import piexif

_LIVE_ID = b"motionphoto".ljust(28, b"0")
_TAIL_MAGIC = bytes.fromhex("1b2a39485766758493a2b3")

# EXIF 标记。小米的标签不在 piexif 的表里，登记了才能写
XIAOMI_MOTION_PHOTO = 0x8897
piexif.TAGS["Exif"].setdefault(XIAOMI_MOTION_PHOTO, {"name": "XiaomiMotionPhoto", "type": piexif.TYPES.Byte})
EXIF_MARKS = {XIAOMI_MOTION_PHOTO: 1, piexif.ExifIFD.UserComment: b"oplus_8388608"}

_SEF_DATA, _SEF_VERSION = 0x0A30, 0x0A31
_SEFH_VERSION = 107
# 从 moov 走到分块偏移表要经过的容器
_OFFSET_PARENTS = {b"trak", b"mdia", b"minf", b"stbl"}


def _compact(payload: dict) -> bytes:
    return json.dumps(payload, separators=(",", ":")).encode("ascii")


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload) + 8) + kind + payload


def vivo_trailer(cover_frame: int) -> bytes:
    """接在视频后面的 uuid box。cover_frame 是封面在视频里的帧序号。"""
    fields = _compact(
        {
            "com.vivo.gallery.livePhoto.otherPhone.MotionRotationOffset": 0,
            "com.android.camera.imageTime": cover_frame,
            "com.vivo.gallery.file.convert": 10004,
            "com.vivo.gallery.livePhoto.otherPhone.MotionRotationCheck": 1,
            "com.android.camera.livephoto": _LIVE_ID.decode("ascii"),
            "version": 2200,
        }
    )
    ident = _LIVE_ID + b"\xff" * 4 + _TAIL_MAGIC
    footer = (
        b"vivo" + fields + struct.pack(">I", len(fields)) + b"cameralbum!" + struct.pack(">I", len(ident) + 4) + ident
    )
    return _box(b"uuid", b"vivoMediaExtInfo" + footer)


def _sef_head(kind: int, name: bytes) -> bytes:
    return struct.pack("<HHI", 0, kind, len(name)) + name


# 三星的视频数据块头，放在图片和视频之间；XMP 里要声明成主图的 Padding
SAMSUNG_HEAD = _sef_head(_SEF_DATA, b"MotionPhoto_Data")


def samsung_trailer(video_len: int) -> bytes:
    """接在视频后面的版本块和 SEF 索引。索引里记的是每块离 SEFH 多远、有多长。"""
    version = _sef_head(_SEF_VERSION, b"MotionPhoto_Version") + b"mpv3"
    data_len = len(SAMSUNG_HEAD) + video_len
    index = b"SEFH" + struct.pack("<II", _SEFH_VERSION, 2)
    index += struct.pack("<HHII", 0, _SEF_DATA, data_len + len(version), data_len)
    index += struct.pack("<HHII", 0, _SEF_VERSION, len(version), len(version))
    return version + index + struct.pack("<I", len(index)) + b"SEFT"


def _boxes(data: bytes | bytearray | mmap.mmap, start: int, end: int) -> Iterator[tuple[bytes, int, int, int]]:
    """逐个给出 (类型, 起点, 内容起点, 终点)；结构不对抛 ValueError。"""
    pos = start
    while pos < end:
        if end - pos < 8:
            raise ValueError("truncated MP4 box")
        size, kind = struct.unpack_from(">I4s", data, pos)
        header = 8
        if size == 1 and end - pos >= 16:
            size, header = struct.unpack_from(">Q", data, pos + 8)[0], 16
        elif size == 0:  # 一直到文件末尾
            size = end - pos
        if size < header or pos + size > end:
            raise ValueError("bad MP4 box size")
        yield bytes(kind), pos, pos + header, pos + size
        pos += size


def _shift_offsets(data: bytearray, start: int, end: int, inserted_at: int, delta: int) -> None:
    """moov 变长后，排在它后面的音视频数据整体后移，stco / co64 里的绝对偏移要跟着改。"""
    for kind, _, body, stop in _boxes(data, start, end):
        if kind in _OFFSET_PARENTS:
            _shift_offsets(data, body, stop, inserted_at, delta)
        elif kind in (b"stco", b"co64"):
            count = struct.unpack_from(">I", data, body + 4)[0]
            table = f">{count}{'I' if kind == b'stco' else 'Q'}"
            offsets = struct.unpack_from(table, data, body + 8)
            struct.pack_into(table, data, body + 8, *(o + delta if o >= inserted_at else o for o in offsets))


def _video_geometry(data: bytes | bytearray, moov_body: int, moov_end: int) -> tuple[int, int, int]:
    """(宽, 高, 旋转角度)，取第一条有画面尺寸的轨道。"""
    for kind, _, body, stop in _boxes(data, moov_body, moov_end):
        if kind != b"trak":
            continue
        for child, _, _, child_end in _boxes(data, body, stop):
            if child != b"tkhd":
                continue
            # tkhd 末尾固定是 3×3 矩阵（36 字节）+ 宽 + 高，都是定点数
            a, b = struct.unpack_from(">ii", data, child_end - 44)
            width, height = (v >> 16 for v in struct.unpack_from(">II", data, child_end - 8))
            if width and height:
                rotation = {(0, 1): 90, (-1, 0): 180, (0, -1): 270}.get((a >> 16, b >> 16), 0)
                return width, height, rotation
    raise ValueError("no video track")


def _extension(photo: tuple[int, int], video: tuple[int, int, int], cover_us: int) -> bytes:
    identity = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
    width, height, rotation = video
    fields = {
        "coverFramePts": cover_us,
        "cropRect": [0, 0, width, height],
        "desc": "OppoMotionVideoExt",
        "matrixCount": 0,
        "originPhotoSize": list(photo),
        "photoCropFactor": 1.0,
        "photoCropMatrix": identity,
        "photoCropRect": [0, 0, *photo],
        "photoEisCropFactor": [1.0, 1.0],
        "photoEisMatrix": identity,
        "subVideoScaleFactor": 0.5,
        "version": 1,
        "videoOrientation": rotation,
        "videoSize": [width, height],
    }
    return _box(b"lpex", b"LivePhotoExtension" + _compact(fields))


class FragmentedMP4(Exception):
    """分片视频需要先无损封装成普通 MP4，不能直接移动分片偏移。"""


class Patch(NamedTuple):
    """替换原视频 [start, end) 的内容，按文件偏移顺序应用。"""

    start: int
    end: int
    data: bytes | bytearray


def video_patches(source: BinaryIO, *, photo_size: tuple[int, int], cover_us: int) -> list[Patch]:
    """只读取顶层 box 头和 moov。mdat 留在磁盘，由调用者分块复制。"""
    with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as video:
        moov = None
        for kind, start, body, end in _boxes(video, 0, len(video)):
            if kind == b"moof":
                raise FragmentedMP4
            if kind == b"moov":
                moov = (start, body, end)
        if moov is None:
            raise ValueError("missing moov")
        first, content, stop = moov
        if content - first != 8:
            raise ValueError("moov too large")
        header = bytearray(memoryview(video)[first:stop])
        # 最后一个 box 若延伸至文件末尾，会吞掉后面附加的厂商标记。
        open_ended = start > first and struct.unpack_from(">I", video, start)[0] == 0

    extension = _extension(photo_size, _video_geometry(header, 8, len(header)), cover_us)
    _shift_offsets(header, 8, len(header), stop, len(extension))
    header.extend(extension)
    struct.pack_into(">I", header, 0, len(header))
    patches = [Patch(first, stop, header)]
    if open_ended:
        patches.append(Patch(start, start + 4, struct.pack(">I", end - start)))
    return patches
