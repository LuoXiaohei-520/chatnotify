#!/usr/bin/env python3
"""FucSuperX 适配器：从已适配源码快照编译扩展模块；新上游版本若未同步快照则报错通知。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _common as common  # noqa: E402
import _snapshot  # noqa: E402

SNAPSHOT_SUMMARY = "OriginOS 7 液态玻璃与界面定制模块"
SNAPSHOT_META_FIELDS = (
    "name", "summary", "description", "author", "scope", "scopeNames",
    "systems", "minHost", "authorLinks", "openSource", "settings", "pages",
)


def apply_snapshot_meta(meta: dict, snapshot_meta: dict) -> dict:
    """快照里的页面/设置/简介是适配后的权威清单，避免沿用旧索引丢失新功能设置。"""
    if snapshot_meta.get("id") != "fucsuperx":
        raise RuntimeError("FucSuperX 适配快照 id 不是 fucsuperx")
    if snapshot_meta.get("entry") != "io.github.luze0y.fucsuperx.Entry":
        raise RuntimeError("FucSuperX 适配快照入口类不符")
    if snapshot_meta.get("summary") != SNAPSHOT_SUMMARY:
        raise RuntimeError("FucSuperX 适配快照简介被改动，简介固定为：" + SNAPSHOT_SUMMARY)
    merged = dict(meta)
    for key in SNAPSHOT_META_FIELDS:
        if key in snapshot_meta:
            merged[key] = snapshot_meta[key]
    return merged


def main() -> int:
    tag = os.environ.get("UPSTREAM_TAG", "").strip()
    version = common.clean_version(tag)
    if not version:
        raise RuntimeError("缺少 UPSTREAM_TAG")
    with tempfile.TemporaryDirectory(prefix="fucsuperx-adapter-") as temp:
        work = Path(temp)
        snapshot, _info = _snapshot.fetch_snapshot("fucsuperx", work, tag)
        api = snapshot / "api"
        preview_api = api / "com/liquidglass/chatnotify/plugin/ModulePreviewRenderer.java"
        if not api.is_dir() or not preview_api.is_file() or "interface ModulePreviewRenderer" not in preview_api.read_text(encoding="utf-8"):
            common.copy_plugin_api(api)
        api_context = api / "com/liquidglass/chatnotify/plugin/PluginContext.java"
        if not api_context.is_file() or "boolean deoptimize(" not in api_context.read_text(encoding="utf-8"):
            raise RuntimeError("FucSuperX 适配接口缺少 PluginContext.deoptimize，需同步宿主接口与快照 api/")
        if not preview_api.is_file() or "interface ModulePreviewRenderer" not in preview_api.read_text(encoding="utf-8"):
            raise RuntimeError("FucSuperX 适配接口缺少 ModulePreviewRenderer，需同步宿主接口与快照 api/")
        bridge = snapshot / "src/io/github/luze0y/fucsuperx/xp/XposedModule.java"
        bridge_text = bridge.read_text(encoding="utf-8") if bridge.is_file() else ""
        if "ctx.deoptimize(" not in bridge_text:
            raise RuntimeError("FucSuperX 适配桥接仍是空 deoptimize 实现，必须转发到 PluginContext.deoptimize")
        snapshot_meta_path = snapshot / "module.json"
        if not snapshot_meta_path.is_file():
            raise RuntimeError("FucSuperX 适配快照缺少 module.json，无法确认热切换声明")
        snapshot_meta = json.loads(snapshot_meta_path.read_text(encoding="utf-8"))
        if snapshot_meta.get("hotToggle") is not True:
            raise RuntimeError("FucSuperX 适配快照未声明 hotToggle=true，开关/删除会触发宿主重启系统界面")
        style_option = next(
            (item for item in snapshot_meta.get("settings") or [] if item.get("key") == "sb_capsule_style"),
            None,
        )
        if not style_option or "io.github.luze0y.fucsuperx.StatusBarPreviewBridge" not in str(style_option.get("previewPanel") or ""):
            raise RuntimeError("FucSuperX 状态栏预览必须由模块包 previewPanel/StatusBarPreviewBridge 提供，不能回落到宿主内置预览")
        base_meta = apply_snapshot_meta(common.base_meta(), snapshot_meta)
        meta = common.write_meta(base_meta, version, f"1. 同步上游 FucSuperX {version}。")
        meta = common.preserve_hot_toggle(meta, snapshot_meta)
        sources = [snapshot / "src"]
        if (snapshot / "stubs").is_dir():
            sources.append(snapshot / "stubs")
        common.build_java_module(sources, api, meta, os.environ["OUTPUT_ZIP"])
    print(f"[fucsuperx] {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
