#!/usr/bin/env python3
"""逐项校验 FucSuperX 模块包：入口、核心 Hook 类与系统界面识别逻辑。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _common as common  # noqa: E402

common.verify_package(
    "fucsuperx",
    "io.github.luze0y.fucsuperx.Entry",
    [
        b"Lio/github/luze0y/fucsuperx/Entry;",
        b"Lio/github/luze0y/fucsuperx/IslandNoticePoster;",
        b"Lio/github/luze0y/fucsuperx/IslandNoticeRenderer;",
        b"Lio/github/luze0y/fucsuperx/IslandWhitelist;",
        b"Lio/github/luze0y/fucsuperx/NcHeader;",
        b"Lio/github/luze0y/fucsuperx/SystemUiDex;",
        b"fucsuperx_scan_systemui.properties",
        b"BG_CALLER_DEOPT",
        b"deoptimize unavailable",
        b"io.github.luoxiaohei_520.chatnotify.MODULE_EVENT",
        b"host_enabled",
        b"conf receiver ready",
    ],
)

import publish_module as pub  # noqa: E402

_meta, _dex = pub.load_package(Path(os.environ["OUTPUT_ZIP"]).read_bytes())
if _meta.get("hotToggle") is not True:
    raise RuntimeError("FucSuperX 支持热切换，模块包 module.json 必须声明 hotToggle=true")
