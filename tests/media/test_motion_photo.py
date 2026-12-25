"""安卓动态照片的文件结构：Google 的 XMP 定位得到视频，vivo 相册要的标记齐全，视频本身没被改坏。"""

import io
import json
import re
import struct
import subprocess
import xml.etree.ElementTree as ET

import piexif
import pytest
from PIL import Image

from qiuyuantu.convert import livephoto, tasks, vivo
from qiuyuantu.convert.jobs import Job

XMP_NS = b"http://ns.adobe.com/xap/1.0/\x00"


def _ffmpeg(*args) -> bytes:
    return subprocess.run(["ffmpeg", "-v", "error", *map(str, args)], check=True, capture_output=True).stdout


def _frames(path) -> bytes:
    """每一帧画面和声音的校验值：封装改动前后必须一致。"""
    return _ffmpeg("-i", path, "-f", "framemd5", "-")


@pytest.fixture(params=["+faststart", "0"], ids=["moov-first", "moov-last"])
def clip(request, tmp_path):
    path = tmp_path / "clip.mp4"
    _ffmpeg(
        *("-f", "lavfi", "-i", "testsrc=size=64x48:rate=30:duration=1", "-f", "lavfi", "-i", "sine=duration=1"),
        *("-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", request.param, path),
    )
    return path


def _photo(path, *, xmp: bytes | None = None):
    buf = io.BytesIO()
    Image.new("RGB", (120, 90), "white").save(buf, "JPEG")
    data = buf.getvalue()
    if xmp:
        body = XMP_NS + xmp
        data = data[:2] + b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body + data[2:]
    path.write_bytes(data)
    return path


def _split(data: bytes) -> tuple[str, bytes]:
    """像相册那样读：第一段 XMP，再按它声明的长度从文件末尾往回取视频。"""
    start = data.index(XMP_NS) + len(XMP_NS)
    length = struct.unpack(">H", data[start - len(XMP_NS) - 2 : start - len(XMP_NS)])[0]
    xmp = data[start : start + length - 2 - len(XMP_NS)].decode()
    declared = {int(n) for n in re.findall(r'(?:MicroVideoOffset|Item:Length)="(\d+)"', xmp)} - {0}
    assert len(declared) == 1
    return xmp, data[-declared.pop() :]


def test_motion_photo_has_vivo_markers_and_an_intact_video(clip, tmp_path):
    out, embedded = tmp_path / "out.jpg", tmp_path / "embedded.mp4"
    livephoto.write_motion_photo(_photo(tmp_path / "p.jpg"), clip, out, presentation_us=500_000)
    data = out.read_bytes()
    xmp, video = _split(data)

    # vivo 相册只看第一个节点
    assert xmp.startswith("<x:xmpmeta")
    ET.fromstring(xmp)
    assert 'GCamera:MotionPhoto="1"' in xmp and 'VCamera:VMotionPhotoVersion="1"' in xmp
    assert video[4:8] == b"ftyp"

    # 尾部按 vivo 的读法从文件末尾往回解析
    at = data.rindex(b"cameralbum!")
    size = struct.unpack(">I", data[at - 4 : at])[0]
    footer = json.loads(data[at - 4 - size : at - 4])
    assert data[: at - 4 - size].endswith(b"uuidvivoMediaExtInfovivo")
    assert footer["com.android.camera.imageTime"] == 15
    assert struct.unpack(">I", data[at + 11 : at + 15])[0] == len(data) - at - 11
    assert data.endswith(b"motionphoto" + b"0" * 17 + b"\xff" * 4 + bytes.fromhex("1b2a39485766758493a2b3"))

    kinds = {kind: (body, end) for kind, _, body, end in vivo._boxes(video, 0, len(video))}
    assert list(kinds)[-1] == b"uuid"
    lpex = next(video[b:e] for k, _, b, e in vivo._boxes(video, *kinds[b"moov"]) if k == b"lpex")
    extension = json.loads(lpex.removeprefix(b"LivePhotoExtension"))
    assert (extension["coverFramePts"], extension["videoSize"], extension["originPhotoSize"]) == (
        500_000,
        [64, 48],
        [120, 90],
    )

    embedded.write_bytes(video)
    assert _frames(embedded) == _frames(clip)
    with Image.open(out) as im:
        im.load()
        assert im.size == (120, 90)


def test_existing_xmp_does_not_hide_the_motion_photo(clip, tmp_path):
    photo = _photo(tmp_path / "p.jpg", xmp=b'<x:xmpmeta xmlns:x="adobe:ns:meta/">original</x:xmpmeta>')
    out = tmp_path / "out.jpg"
    livephoto.write_motion_photo(photo, clip, out)
    data = out.read_bytes()
    assert data.count(XMP_NS) == 1
    assert 'GCamera:MotionPhoto="1"' in _split(data)[0]


def test_open_ended_last_box_does_not_swallow_the_trailer(tmp_path):
    clip = tmp_path / "clip.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x48:rate=30:duration=1", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", clip)  # fmt: skip
    data = bytearray(clip.read_bytes())
    kind, start, *_ = list(vivo._boxes(data, 0, len(data)))[-1]
    assert kind == b"mdat"
    data[start : start + 4] = bytes(4)
    video = vivo.tag_video(bytes(data), photo_size=(1, 1), cover_us=0) + vivo.trailer(0)
    assert [k for k, *_ in vivo._boxes(video, 0, len(video))][-2:] == [b"mdat", b"uuid"]


def test_rotation_is_read_from_the_video_track(tmp_path):
    clip, turned = tmp_path / "clip.mp4", tmp_path / "turned.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x48:rate=30:duration=1", "-pix_fmt", "yuv420p", clip)
    _ffmpeg("-display_rotation", "-90", "-i", clip, "-c", "copy", turned)
    tagged = vivo.tag_video(turned.read_bytes(), photo_size=(48, 64), cover_us=0)
    assert b'"videoOrientation":90' in tagged


@pytest.mark.parametrize("video", [b"not a video", vivo._box(b"ftyp", b"isom"), vivo._box(b"moov", b"")])
def test_unsupported_video_is_still_packaged(video, tmp_path):
    (tmp_path / "v.mp4").write_bytes(video)
    out = tmp_path / "out.jpg"
    livephoto.write_motion_photo(_photo(tmp_path / "p.jpg"), tmp_path / "v.mp4", out)
    assert _split(out.read_bytes())[1].startswith(video)


async def test_platform_live_photo_is_not_labelled_as_apple(clip, tmp_path, monkeypatch):
    photo = _photo(tmp_path / "p.jpg")

    async def fetch(url, dest):
        dest.write_bytes((photo if url == "img" else clip).read_bytes())

    monkeypatch.setattr(tasks, "fetch_bytes", fetch)
    job = Job(id="vivo", type="live")
    await tasks.pair_live(job, items=[{"image_url": "img", "video_url": "vid"}], fmt="motionphoto", title="t")
    exif = piexif.load(job.result_path)
    assert piexif.ImageIFD.Make not in exif["0th"]
    assert piexif.ExifIFD.MakerNote not in exif["Exif"]
    assert exif["Exif"][piexif.ExifIFD.DateTimeOriginal]
