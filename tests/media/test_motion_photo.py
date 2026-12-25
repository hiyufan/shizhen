"""安卓动态照片的文件结构：按各家相册的读法找得到视频和标记，视频数据没被改坏。"""

import io
import json
import re
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

import piexif
import pytest
from PIL import Image

from qiuyuantu.convert import gallery_marks, livephoto, tasks
from qiuyuantu.convert.jobs import Job

XMP_NS = b"http://ns.adobe.com/xap/1.0/\x00"
CHUNKS = [b"first chunk", b"second"]
FTYP = gallery_marks._box(b"ftyp", b"isom\x00\x00\x02\x00isommp41")


def _tkhd(matrix=(1, 0, 0, 1)) -> bytes:
    a, b, c, d = (v << 16 for v in matrix)
    return gallery_marks._box(
        b"tkhd", bytes(40) + struct.pack(">9i2I", a, b, 0, c, d, 0, 0, 0, 1 << 30, 64 << 16, 48 << 16)
    )


def _mp4(*, moov_first=True, table=b"stco", open_ended=False, matrix=(1, 0, 0, 1)) -> bytes:
    """最小的 MP4：一条视频轨，两个数据块，stco / co64 里是它们在文件里的绝对位置。"""
    box = gallery_marks._box

    def moov(offsets):
        entries = struct.pack(f">II{len(offsets)}{'I' if table == b'stco' else 'Q'}", 0, len(offsets), *offsets)
        return box(b"moov", box(b"trak", _tkhd(matrix) + box(b"mdia", box(b"minf", box(b"stbl", box(table, entries))))))

    start = len(FTYP) + 8 + (len(moov([0, 0])) if moov_first else 0)
    index = moov([start, start + len(CHUNKS[0])])
    mdat = box(b"mdat", b"".join(CHUNKS))
    if open_ended:
        mdat = bytes(4) + mdat[4:]
    return FTYP + (index + mdat if moov_first else mdat + index)


def _find(data: bytes, *path: bytes) -> bytes:
    for kind in path:
        data = next(data[body:end] for k, _, body, end in gallery_marks._boxes(data, 0, len(data)) if k == kind)
    return data


def _chunks(video: bytes, table=b"stco") -> list[bytes]:
    """播放器的读法：按偏移表去取数据块。"""
    entries = _find(video, b"moov", b"trak", b"mdia", b"minf", b"stbl", table)
    offsets = struct.unpack(f">{len(CHUNKS)}{'I' if table == b'stco' else 'Q'}", entries[8:])
    return [video[o : o + len(c)] for o, c in zip(offsets, CHUNKS, strict=True)]


def _photo(path, *, xmp: bytes | None = None):
    buf = io.BytesIO()
    Image.new("RGB", (120, 90), "white").save(buf, "JPEG")
    data = buf.getvalue()
    if xmp:
        body = XMP_NS + xmp
        data = data[:2] + b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body + data[2:]
    path.write_bytes(data)
    return path


def _write(tmp_path, video: bytes, *, photo=None, **kwargs) -> bytes:
    clip, out = tmp_path / "clip.mp4", tmp_path / "out.jpg"
    clip.write_bytes(video)
    livephoto.write_motion_photo(photo or _photo(tmp_path / "p.jpg"), clip, out, **kwargs)
    with Image.open(out) as im:
        im.load()
        assert im.size == (120, 90)
    return out.read_bytes()


def _split(data: bytes) -> tuple[str, bytes]:
    """像相册那样读：第一段 XMP，再按它声明的长度从文件末尾往回取视频。"""
    start = data.index(XMP_NS) + len(XMP_NS)
    length = struct.unpack(">H", data[start - len(XMP_NS) - 2 : start - len(XMP_NS)])[0]
    xmp = data[start : start + length - 2 - len(XMP_NS)].decode()
    ET.fromstring(xmp)
    # vivo、OPPO 相册要求第一个节点就是它
    assert xmp.startswith("<x:xmpmeta")
    declared = {int(n) for n in re.findall(r'(?:MicroVideoOffset|Item:Length)="(\d+)"', xmp)} - {0}
    assert len(declared) == 1
    return xmp, data[-declared.pop() :]


@pytest.mark.parametrize("moov_first", [True, False])
@pytest.mark.parametrize("table", [b"stco", b"co64"])
def test_vivo_and_oppo_marks_leave_the_video_readable(moov_first, table, tmp_path):
    data = _write(tmp_path, _mp4(moov_first=moov_first, table=table), presentation_us=500_000)
    xmp, video = _split(data)
    assert video.startswith(FTYP)
    assert _chunks(video, table) == CHUNKS

    extension = json.loads(_find(video, b"moov", b"lpex").removeprefix(b"LivePhotoExtension"))
    assert extension["coverFramePts"] == 500_000
    assert (extension["videoSize"], extension["originPhotoSize"]) == ([64, 48], [120, 90])

    # vivo：从文件末尾往回解析
    at = data.rindex(b"cameralbum!")
    size = struct.unpack(">I", data[at - 4 : at])[0]
    footer = json.loads(data[at - 4 - size : at - 4])
    assert data[: at - 4 - size].endswith(b"uuidvivoMediaExtInfovivo")
    assert footer["com.android.camera.imageTime"] == 15
    assert struct.unpack(">I", data[at + 11 : at + 15])[0] == len(data) - at - 11
    assert data.endswith(b"motionphoto" + b"0" * 17 + b"\xff" * 4 + bytes.fromhex("1b2a39485766758493a2b3"))

    # OPPO：VideoLength 只算视频，不算后面的尾部
    trailer = 8 + len(_find(video, b"uuid"))
    assert f'OpCamera:VideoLength="{len(video) - trailer}"' in xmp
    assert 'OpCamera:MotionPhotoOwner="oplus"' in xmp


def test_samsung_index_points_at_the_video(tmp_path):
    data = _write(tmp_path, _mp4(), samsung=True)
    xmp, video = _split(data)

    # 三星相册从末尾的 SEFT 找到索引，再按索引找到视频
    assert data.endswith(b"SEFT")
    index = len(data) - 8 - struct.unpack("<I", data[-8:-4])[0]
    magic, version, count = struct.unpack("<4sII", data[index : index + 12])
    assert (magic, version, count) == (b"SEFH", 107, 2)
    blocks = {}
    for i in range(count):
        kind, back, size = struct.unpack("<III", data[index + 12 + i * 12 : index + 24 + i * 12])
        block = data[index - back : index - back + size]
        name_len = struct.unpack("<I", block[4:8])[0]
        assert struct.unpack("<I", block[:4])[0] == kind
        blocks[block[8 : 8 + name_len]] = block[8 + name_len :]
    assert blocks[b"MotionPhoto_Version"] == b"mpv3"
    clip = blocks[b"MotionPhoto_Data"]
    assert _chunks(clip) == CHUNKS

    # Google 的读法指向同一段视频，中间隔的块头声明成 Padding
    assert video.startswith(clip)
    padding = int(re.search(r'Semantic="Primary" Item:Length="0" Item:Padding="(\d+)"', xmp)[1])
    assert data[: -len(video) - padding].endswith(b"\xff\xd9")


def test_existing_xmp_does_not_hide_the_motion_photo(tmp_path):
    photo = _photo(tmp_path / "p.jpg", xmp=b'<x:xmpmeta xmlns:x="adobe:ns:meta/">original</x:xmpmeta>')
    data = _write(tmp_path, _mp4(), photo=photo)
    assert data.count(XMP_NS) == 1
    assert 'GCamera:MotionPhoto="1"' in _split(data)[0]


def test_open_ended_last_box_does_not_swallow_the_trailer(tmp_path):
    video = _split(_write(tmp_path, _mp4(open_ended=True)))[1]
    assert [k for k, *_ in gallery_marks._boxes(video, 0, len(video))] == [b"ftyp", b"moov", b"mdat", b"uuid"]


def test_rotation_is_read_from_the_video_track(tmp_path):
    _, tagged = _split(_write(tmp_path, _mp4(matrix=(0, 1, -1, 0))))
    assert b'"videoOrientation":90' in tagged


@pytest.mark.parametrize("video", [b"not a video", FTYP, gallery_marks._box(b"moov", b"")])
def test_unsupported_video_is_still_packaged(video, tmp_path):
    assert _split(_write(tmp_path, video))[1].startswith(video)


@pytest.mark.parametrize("samsung", [False, True])
async def test_platform_live_photo_carries_android_marks_only(samsung, tmp_path, monkeypatch):
    photo = _photo(tmp_path / "p.jpg")

    async def fetch(url, dest):
        dest.write_bytes(photo.read_bytes() if url == "img" else _mp4())

    monkeypatch.setattr(tasks, "fetch_bytes", fetch)
    job = Job(id="marks", type="live")
    items = [{"image_url": "img", "video_url": "vid"}]
    await tasks.pair_live(job, items=items, fmt="motionphoto", title="t", samsung=samsung)
    assert job.filename == "MVIMG_t.MP.jpg"
    with open(job.result_path, "rb") as f:
        assert f.read().endswith(b"SEFT") == samsung

    exif = piexif.load(job.result_path)
    assert piexif.ImageIFD.Make not in exif["0th"]
    assert piexif.ExifIFD.MakerNote not in exif["Exif"]
    assert exif["Exif"][piexif.ExifIFD.DateTimeOriginal]
    assert exif["Exif"][piexif.ExifIFD.UserComment].startswith(b"oplus_")
    assert exif["Exif"][0x8897] == 1


async def test_fragmented_live_video_is_remuxed_before_tagging(tmp_path, monkeypatch):
    photo = _photo(tmp_path / "cover.jpg")
    fragmented = _mp4() + gallery_marks._box(b"moof", b"")

    async def fetch(url, dest):
        dest.write_bytes(photo.read_bytes() if url == "img" else fragmented)

    async def remux(src, dst):
        assert Path(src).read_bytes() == fragmented
        Path(dst).write_bytes(_mp4())

    monkeypatch.setattr(tasks, "fetch_bytes", fetch)
    monkeypatch.setattr(tasks.ffmpeg, "remux_motion_photo", remux)
    job = Job(id="fragments", type="live")
    await tasks.pair_live(job, items=[{"image_url": "img", "video_url": "vid"}], fmt="motionphoto", title="t")
    _, video = _split(Path(job.result_path).read_bytes())
    assert _chunks(video) == CHUNKS
    assert _find(video, b"moov", b"lpex").startswith(b"LivePhotoExtension")
