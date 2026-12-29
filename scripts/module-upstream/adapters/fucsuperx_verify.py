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
        b"Lio/github/luze0y/fucsuperx/LauncherRecents;",
        b"Lio/github/luze0y/fucsuperx/RecentsConfig;",
        b"Lio/github/luze0y/fucsuperx/IosLayout;",
        b"Lio/github/luze0y/fucsuperx/SbWifiGeometry;",
        b"Lio/github/luze0y/fucsuperx/SbBurnIn;",
        b"FucSbBurnIn",
        b"sb_burn_in",
        b"native burn-in movement unavailable",
        b"Unexpected status bar movement fields",
        b"status_bar_contents",
        b"Lio/github/luze0y/fucsuperx/StatusBarPreviewBridge;",
        b"Lio/github/luze0y/fucsuperx/SystemUiDex;",
        b"fucsuperx_scan_systemui.properties",
        b"BG_CALLER_DEOPT",
        b"deoptimize unavailable",
        b"io.github.luoxiaohei_520.chatnotify.MODULE_EVENT",
        b"host_enabled",
        b"conf receiver ready",
        b"launcher recents: installed",
    ],
    required_settings=[
        "recents_corner",
        "recents_corner_radius",
        "recents_hide_clear",
        "sb_capsule_ios_type",
        "sb_capsule_ios_battery_style",
        "sb_capsule_ios_clock_size",
        "sb_capsule_wifi_style",
        "sb_capsule_gap",
        "sb_burn_in",
        "sb_burn_in_mode",
        "sb_burn_in_pkgs",
    ],
)

import publish_module as pub  # noqa: E402

_meta, _dex = pub.load_package(Path(os.environ["OUTPUT_ZIP"]).read_bytes())
if _meta.get("hotToggle") is not True:
    raise RuntimeError("FucSuperX 支持热切换，模块包 module.json 必须声明 hotToggle=true")
if _meta.get("summary") != "OriginOS 7 液态玻璃与界面定制模块":
    raise RuntimeError("FucSuperX 模块简介被改动")
_style = next((item for item in _meta.get("settings") or [] if item.get("key") == "sb_capsule_style"), None)
if not _style or "5" not in [str(opt.get("value")) for opt in _style.get("options") or []]:
    raise RuntimeError("FucSuperX 4.4.1 状态栏设置缺少 iOS 样式选项")
_preview = str(_style.get("previewPanel") or "")
if "io.github.luze0y.fucsuperx.StatusBarPreviewBridge" not in _preview or "圆角信号格" not in _preview:
    raise RuntimeError("FucSuperX 状态栏预览必须由模块包 previewPanel 提供，且包含 iOS 样式说明")
if "recents" not in [str(page.get("key")) for page in _meta.get("pages") or []]:
    raise RuntimeError("FucSuperX 4.4.1 缺少多任务设置页")

_burn = next((item for item in _meta.get("settings") or [] if item.get("key") == "sb_burn_in"), None)
_burn_mode = next((item for item in _meta.get("settings") or [] if item.get("key") == "sb_burn_in_mode"), None)
_burn_pkgs = next((item for item in _meta.get("settings") or [] if item.get("key") == "sb_burn_in_pkgs"), None)
if not _burn or _burn.get("default") is not True:
    raise RuntimeError("FucSuperX 4.5.0 缺少默认开启的状态栏防烧屏开关")
if not _burn_mode or sorted(str(opt.get("value")) for opt in _burn_mode.get("options") or []) != ["all", "custom"]:
    raise RuntimeError("FucSuperX 4.5.0 防烧屏生效应用缺少 all/custom 选项")
if not _burn_pkgs or _burn_pkgs.get("type") != "apps" or _burn_pkgs.get("default") != []:
    raise RuntimeError("FucSuperX 4.5.0 防烧屏指定应用设置缺失")
_sb_page = next((page for page in _meta.get("pages") or [] if page.get("key") == "sb"), None)
if not _sb_page or "防烧屏" not in str(_sb_page.get("summary") or ""):
    raise RuntimeError("FucSuperX 4.5.0 状态栏页面摘要缺少防烧屏说明")
_recents = {item.get("key"): item.get("default") for item in _meta.get("settings") or [] if item.get("key") in ("recents_corner", "recents_hide_clear")}
if _recents.get("recents_corner") is not False or _recents.get("recents_hide_clear") is not False:
    raise RuntimeError("FucSuperX 4.5.0 多任务自定义圆角/隐藏清除栏应默认关闭")
