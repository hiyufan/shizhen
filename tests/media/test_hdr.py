"""HDR（HLG / PQ）视频转 GIF、实况和封面时换算成普通亮度；用真 ffmpeg 现做小片段验证颜色。"""

import asyncio

import pytest
from PIL import Image

from qiuyuantu.convert import ffmpeg

needs_zscale = pytest.mark.skipif(not ffmpeg._can_tone_map(), reason="ffmpeg 没有 zscale")
BT709 = "color_primaries=bt709:color_trc=bt709:colorspace=bt709"


def _clip(path, transfer: str):
    """左半黑、右半是 HLG 参考白（75% 信号）的一秒片段；transfer 只改标记，像素不变。"""
    tags = BT709 if transfer == "bt709" else f"color_primaries=bt2020:color_trc={transfer}:colorspace=bt2020nc"
    white = "drawbox=x=80:w=80:h=120:t=fill:color=0xBFBFBF"
    # 编码参数也写一遍：有的 ffmpeg 版本不把滤镜设的颜色标记带给编码器
    flags = [part for tag in tags.split(":") for part in ("-" + tag.split("=")[0], tag.split("=")[1])]
    asyncio.run(
        ffmpeg.run(
            ["-f", "lavfi", "-i", f"color=black:s=160x120:r=10:d=1,{white},format=yuv420p,setparams={tags}:range=tv"]
            + ["-c:v", "libx264", *flags, str(path)]
        )
    )
    return str(path)


@pytest.fixture
def lavfi(monkeypatch):
    # 正式代码只许读本机文件；测试素材由 lavfi 生成，要放开
    monkeypatch.setattr(ffmpeg, "_local_inputs", lambda args: args)


def _levels(path) -> tuple[int, int]:
    with Image.open(path) as image:
        gray = image.convert("L").resize((160, 120))
        return gray.getpixel((30, 60)), gray.getpixel((130, 60))


@pytest.mark.parametrize("transfer", ["arib-std-b67", "smpte2084"])
def test_probe_reports_hdr(lavfi, tmp_path, transfer):
    assert asyncio.run(ffmpeg.probe(_clip(tmp_path / "a.mp4", transfer))).hdr == transfer


def test_sdr_is_left_alone(lavfi, tmp_path):
    clip = _clip(tmp_path / "a.mp4", "bt709")
    assert asyncio.run(ffmpeg.probe(clip)).hdr == ""
    assert asyncio.run(ffmpeg._tone_map(clip)) == ""


@needs_zscale
def test_hlg_white_is_bright_in_every_output(lavfi, tmp_path):
    clip = _clip(tmp_path / "a.mp4", "arib-std-b67")
    gif, mov, jpg, frame, strip = (str(tmp_path / n) for n in ("o.gif", "o.mov", "o.jpg", "mov.jpg", "s.jpg"))

    async def convert():
        await ffmpeg.make_gif(clip, gif, start=0, duration=1, fps=5, width=160)
        await ffmpeg.encode_segment(clip, mov, start=0, duration=1)
        await ffmpeg.extract_frame(clip, jpg, at=0.2)
        await ffmpeg.filmstrip(clip, strip, duration=1, frames=2)
        assert (await ffmpeg.probe(mov)).hdr == ""  # 成品标成 BT.709，播放器不会再当 HDR 处理
        await ffmpeg.extract_frame(mov, frame, at=0.2)

    asyncio.run(convert())
    for out in (gif, jpg, frame):
        black, white = _levels(out)
        # 不换算时停在 190 左右
        assert black < 12 and 205 <= white <= 235, (out, black, white)


def test_missing_filter_falls_back_to_plain_conversion(monkeypatch):
    async def probe(_src):
        return ffmpeg.ProbeInfo(hdr="arib-std-b67")

    monkeypatch.setattr(ffmpeg, "probe", probe)
    monkeypatch.setattr(ffmpeg, "_can_tone_map", lambda: False)
    assert asyncio.run(ffmpeg._tone_map("a.mp4")) == ""
