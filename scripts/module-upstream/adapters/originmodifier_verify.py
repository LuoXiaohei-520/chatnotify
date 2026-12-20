#!/usr/bin/env python3
"""逐项校验 OriginModifier 模块包：入口、核心 Hook 类与资源组件。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _common as common  # noqa: E402

common.verify_package(
    "originmodifier",
    "com.aritxonly.myhypermodifier.OriginHooks",
    [
        b"Lcom/aritxonly/myhypermodifier/OriginHooks;",
        b"Lcom/aritxonly/myhypermodifier/ColorBatteryFrame;",
        b"Lcom/aritxonly/myhypermodifier/DesktopCorners;",
        b"Lcom/aritxonly/myhypermodifier/ResData;",
        b"Lcom/aritxonly/myhypermodifier/StatusIconConfig;",
        b"io.github.luoxiaohei_520.chatnotify.MODULE_EVENT",
        b"host_enabled",
    ],
)

import publish_module as pub  # noqa: E402

_meta, _dex = pub.load_package(Path(os.environ["OUTPUT_ZIP"]).read_bytes())
if _meta.get("hotToggle") is not True:
    raise RuntimeError("OriginModifier 支持热切换，模块包 module.json 必须声明 hotToggle=true")
