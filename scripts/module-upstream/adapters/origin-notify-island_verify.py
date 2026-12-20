#!/usr/bin/env python3
"""逐项校验 OriginOS-Notify-Island 模块包：入口、核心类、设置与新增小窗开关。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _common as common  # noqa: E402

common.verify_package(
    "origin-notify-island",
    "com.joelau.notifyisland.NotifyIslandPlugin",
    [
        b"Lcom/joelau/notifyisland/NotifyIslandPlugin;",
        b"Lcom/joelau/notifyisland/SourceBridge;",
        b"Lcom/joelau/notifyisland/IslandHost;",
        b"Lcom/joelau/notifyisland/NativeHeadsUpGuard;",
        b"notify island source ready",
        b"notify island host hook ready",
        b"continuing without final guard",
        b"attached using raw context",
        b"Card height adaptive enabled",
        b"Notification newest message selected",
        b"Notification body fallback used",
        b"Landroid/text/StaticLayout$Builder;",
        b"io.github.luoxiaohei_520.chatnotify.MODULE_EVENT",
        b"host_enabled",
    ],
    ["notify_enabled", "notify_resident", "notify_click_small_window"],
)

import publish_module as pub  # noqa: E402

_meta, _dex = pub.load_package(Path(os.environ["OUTPUT_ZIP"]).read_bytes())
if b"aborting SystemUI bridge" in _dex:
    raise RuntimeError("原生弹窗最终防线失败仍会中止 SystemUI 桥接")
if str(_meta.get("version") or "") not in str(_meta.get("description") or ""):
    raise RuntimeError("模块简介未同步到当前上游版本")
if not str(_meta.get("updateLog") or "").strip():
    raise RuntimeError("缺少更新日志")

if b"listener.getApplicationContext" in _dex:
    raise RuntimeError("通知回调仍在使用可能为空的 listener.getApplicationContext()")
