"""Pairing metadata for Live Photos (iOS) and Motion Photos (Android).

iOS pairs a JPEG and a MOV through one UUID: the MOV carries it in the
`com.apple.quicktime.content.identifier` mdta key (ffmpeg writes that for us
with `-movflags use_metadata_tags`), the JPEG carries it in the Apple
MakerNote, tag 0x0011. Android's Motion Photo is a single JPEG with the MP4
appended and an XMP block that says where the video starts, plus the private
markers each phone maker's gallery looks for (see `gallery_marks.py`).
"""

from __future__ import annotations

import logging
import shutil
import struct
import uuid
from pathlib import Path
from typing import BinaryIO

import piexif
from PIL import Image

from . import ffmpeg, gallery_marks

logger = logging.getLogger(__name__)

APPLE_CONTENT_IDENTIFIER = 0x0011
APPLE_MAKERNOTE_HEADER = b"Apple iOS\x00" + b"\x00\x01" + b"MM"  # 14 bytes, big endian


def new_identifier() -> str:
    return str(uuid.uuid4()).upper()


def build_apple_makernote(identifier: str) -> bytes:
    """Minimal Apple MakerNote: one IFD holding ContentIdentifier as ASCII.

    Offsets inside an Apple MakerNote are relative to its own first byte.
    """
    value = identifier.encode("ascii") + b"\x00"
    entries = [(APPLE_CONTENT_IDENTIFIER, 2, len(value))]  # (tag, ASCII, count)
    ifd_offset = len(APPLE_MAKERNOTE_HEADER)
    data_offset = ifd_offset + 2 + 12 * len(entries) + 4
    ifd = struct.pack(">H", len(entries))
    ifd += struct.pack(">HHII", APPLE_CONTENT_IDENTIFIER, 2, len(value), data_offset)
    ifd += struct.pack(">I", 0)
    return APPLE_MAKERNOTE_HEADER + ifd + value


def write_jpeg_identifier(jpeg_path: str | Path, identifier: str | None, *, date: str | None = None) -> None:
    """写拍摄时间和 Apple 配对标识。安卓动态照片传 identifier=None，改写安卓相册的标记。"""
    jpeg_path = str(jpeg_path)
    try:
        exif = piexif.load(jpeg_path)
    except Exception:
        exif = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None}
    exif.setdefault("0th", {})
    exif.setdefault("Exif", {})
    if identifier:
        exif["0th"][piexif.ImageIFD.Make] = b"Apple"
        exif["Exif"][piexif.ExifIFD.MakerNote] = build_apple_makernote(identifier)
    else:
        exif["Exif"].update(gallery_marks.EXIF_MARKS)
    exif["0th"][piexif.ImageIFD.Software] = b"QiuYuanTu"
    if date:
        exif["Exif"][piexif.ExifIFD.DateTimeOriginal] = date.encode()
        exif["0th"][piexif.ImageIFD.DateTime] = date.encode()
    piexif.insert(piexif.dump(exif), jpeg_path)


def read_jpeg_identifier(jpeg_path: str | Path) -> str | None:
    """Used by tests / self-check: pull the identifier back out."""
    try:
        note = piexif.load(str(jpeg_path))["Exif"].get(piexif.ExifIFD.MakerNote)
    except Exception:
        return None
    if not note or not note.startswith(b"Apple iOS\x00"):
        return None
    count = struct.unpack(">H", note[14:16])[0]
    for i in range(count):
        tag, typ, n, off = struct.unpack(">HHII", note[16 + 12 * i : 28 + 12 * i])
        if tag == APPLE_CONTENT_IDENTIFIER and typ == 2:
            return note[off : off + n].rstrip(b"\x00").decode("ascii", "replace")
    return None


# ---------------------------------------------------------------- Motion Photo

_XMP_NS = b"http://ns.adobe.com/xap/1.0/\x00"
_XMP_EXTENSION_NS = b"http://ns.adobe.com/xmp/extension/\x00"


def _motion_photo_xmp(video_len: int, presentation_us: int, *, clip_len: int, padding: int) -> bytes:
    """video_len 从视频开头算到文件末尾；clip_len 只算视频本身；padding 是图片和视频之间隔的字节数。"""
    # 开头不能有 <?xpacket?>：vivo、OPPO 的相册要求第一个 XML 节点就是 x:xmpmeta，不是就当静态图
    xml = f"""<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="QiuYuanTu">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:GCamera="http://ns.google.com/photos/1.0/camera/"
    xmlns:Container="http://ns.google.com/photos/1.0/container/"
    xmlns:Item="http://ns.google.com/photos/1.0/container/item/"
    xmlns:OpCamera="http://ns.oplus.com/photos/1.0/camera/"
    xmlns:VCamera="http://ns.vivo.com/photos/1.0/camera/"
    GCamera:MotionPhoto="1"
    GCamera:MotionPhotoVersion="1"
    GCamera:MotionPhotoPresentationTimestampUs="{presentation_us}"
    GCamera:MicroVideo="1"
    GCamera:MicroVideoVersion="1"
    GCamera:MicroVideoOffset="{video_len}"
    GCamera:MicroVideoPresentationTimestampUs="{presentation_us}"
    OpCamera:MotionPhotoPrimaryPresentationTimestampUs="{presentation_us}"
    OpCamera:MotionPhotoOwner="oplus"
    OpCamera:OLivePhotoVersion="2"
    OpCamera:VideoLength="{clip_len}"
    VCamera:VMotionPhotoVersion="1"
    VCamera:VMediaKitVersion="1.0.0.9">
   <Container:Directory>
    <rdf:Seq>
     <rdf:li rdf:parseType="Resource">
      <Container:Item Item:Mime="image/jpeg" Item:Semantic="Primary" Item:Length="0" Item:Padding="{padding}"/>
     </rdf:li>
     <rdf:li rdf:parseType="Resource">
      <Container:Item Item:Mime="video/mp4" Item:Semantic="MotionPhoto" Item:Length="{video_len}" Item:Padding="0"/>
     </rdf:li>
    </rdf:Seq>
   </Container:Directory>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>"""
    return xml.encode("utf-8")


def _write_cover(source: BinaryIO, out: BinaryIO, xmp: bytes) -> None:
    """保留原图的 EXIF 等元数据，只替换旧 XMP。遇到 SOS 后直接复制压缩图像。"""
    if source.read(2) != b"\xff\xd8":
        raise ValueError("not a JPEG")
    out.write(b"\xff\xd8")
    while True:
        marker = source.read(2)
        if marker in (b"\xff\xda", b"\xff\xd9"):
            break
        size = source.read(2)
        length = struct.unpack(">H", size)[0]
        if length < 2:
            raise ValueError("invalid JPEG segment")
        payload = source.read(length - 2)
        if marker == b"\xff\xe1" and payload.startswith((_XMP_NS, _XMP_EXTENSION_NS)):
            continue
        if xmp and marker not in (b"\xff\xe0", b"\xff\xe1"):
            out.write(xmp)
            xmp = b""
        out.write(marker + size + payload)
    out.write(xmp)
    out.write(marker)
    shutil.copyfileobj(source, out)


def _write_video(source: BinaryIO, out: BinaryIO, patches: list[gallery_marks.Patch]) -> None:
    for patch in patches:
        remaining = patch.start - source.tell()
        while remaining:
            chunk = source.read(min(remaining, 1 << 20))
            if not chunk:
                raise ValueError("truncated MP4")
            out.write(chunk)
            remaining -= len(chunk)
        out.write(patch.data)
        source.seek(patch.end)
    shutil.copyfileobj(source, out, length=1 << 20)


def write_motion_photo(
    jpeg_path: str | Path,
    mp4_path: str | Path,
    out_path: str | Path,
    presentation_us: int = 0,
    *,
    samsung: bool = False,
) -> None:
    with Image.open(jpeg_path) as im:
        photo_size = im.size
    with Path(mp4_path).open("rb") as video:
        try:
            patches = gallery_marks.video_patches(video, photo_size=photo_size, cover_us=presentation_us)
        except (ValueError, struct.error) as e:
            # 其它容器仍可供只读 XMP 的相册使用。分片 MP4 由打包任务另行封装。
            logger.warning("动态照片的视频没写成厂商标记：%s", e)
            patches = []
        clip_len = Path(mp4_path).stat().st_size + sum(len(p.data) - (p.end - p.start) for p in patches)
        if samsung:
            head, tail = gallery_marks.SAMSUNG_HEAD, gallery_marks.samsung_trailer(clip_len)
        else:
            head, tail = b"", gallery_marks.vivo_trailer(round(presentation_us * ffmpeg.LIVE_FPS / 1_000_000))
        # 相册从文件末尾倒推视频起点，长度包含厂商尾部，不包含三星的块头。
        xmp = _XMP_NS + _motion_photo_xmp(clip_len + len(tail), presentation_us, clip_len=clip_len, padding=len(head))
        segment = b"\xff\xe1" + struct.pack(">H", len(xmp) + 2) + xmp
        with Path(jpeg_path).open("rb") as cover, Path(out_path).open("wb") as out:
            _write_cover(cover, out, segment)
            out.write(head)
            _write_video(video, out, patches)
            out.write(tail)


def mov_has_identifier(mov_path: str | Path, identifier: str) -> bool:
    data = Path(mov_path).read_bytes()
    return b"com.apple.quicktime.content.identifier" in data and identifier.encode() in data
