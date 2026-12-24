"""测试隔离：配置在 import 时就读环境变量，必须赶在被测模块加载前改好。

data/ 是挂进线上容器的目录，里面有真正的 secret.key，测试绝不能碰它。
"""

import os
import tempfile

import pytest

os.environ["PARSE_VIDEO_DATA_DIR"] = tempfile.mkdtemp(prefix="shizhen-test-")
os.environ["PARSE_VIDEO_SECRET"] = "test-secret"
for _name in (
    "PARSE_VIDEO_STATS_TOKEN",
    "PARSE_VIDEO_RELAY_CN",
    "PARSE_VIDEO_RELAY_TOKEN",
    "PARSE_VIDEO_EDGE_IMG",
    "PARSE_VIDEO_USERNAME",
    "PARSE_VIDEO_PASSWORD",
    "PARSE_VIDEO_PIXIV_COOKIE",
    "PARSE_VIDEO_TRUST_PROXY",
    "PARSE_VIDEO_PROXY",
    "PARSE_VIDEO_PROXY_CN",
    "PARSE_VIDEO_WINDSOR_API_KEY",
    "PARSE_VIDEO_SEARCH_GOOGLE_SITE",
    "PARSE_VIDEO_SEARCH_BING_SITE",
):
    os.environ.pop(_name, None)


@pytest.fixture(autouse=True)
def _platform_breakers():
    # 直连熔断和受限冷却是进程级状态；每个用例都从正常状态开始，前一个用例的拦截不能改变后面的路径。
    from qiuyuantu import status
    from qiuyuantu.convert import youtube_info
    from qiuyuantu.parser import cooldown, ytdlp

    def reset():
        ytdlp._direct.reset()
        cooldown.reset()
        youtube_info.clear()
        status._turn.clear()

    reset()
    yield
    reset()
