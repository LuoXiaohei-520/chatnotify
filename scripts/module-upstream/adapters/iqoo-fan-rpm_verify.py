#!/usr/bin/env python3
"""逐项校验 iqoo-fan-rpm 模块包：入口、经典 Xposed 兼容层与原模块 Hook 类。"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _common as common  # noqa: E402

common.verify_package(
    "iqoo-fan-rpm",
    "com.chatnotify.compat.XposedPluginAdapter",
    [
        b"Lcom/chatnotify/compat/XposedPluginAdapter;",
        b"Lcom/littlesauce/fanrpm/MainHook;",
        b"Lcom/littlesauce/fanrpm/FanService;",
        b"com.vivo.vivoconsole",
        b"fan_rpm_cache",
    ],
)
