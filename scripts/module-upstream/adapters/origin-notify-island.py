#!/usr/bin/env python3
"""OriginOS-Notify-Island 适配器：取上游源码，替换为宿主 ChatNotifyPlugin 入口并编译。"""

from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _common as common  # noqa: E402

EXCLUDE = {"App.java", "MainActivity.java", "ModuleMain.java", "CoffeeQrSaver.java"}


def find_java_root(root: Path) -> Path | None:
    direct = root / "notify-island/app/src/main/java/com/joelau/notifyisland"
    if direct.is_dir():
        return direct
    for candidate in root.rglob("com/joelau/notifyisland"):
        if candidate.is_dir() and any(candidate.glob("*.java")):
            return candidate
    return None


def fetch_release_source(root: Path) -> Path | None:
    if find_java_root(root):
        return root
    try:
        assets = json.loads(os.environ.get("UPSTREAM_ASSETS_JSON", "[]") or "[]")
    except ValueError:
        assets = []
    for asset in assets:
        name = str(asset.get("name") or "")
        url = str(asset.get("url") or "")
        if not name.lower().endswith(".zip") or not url:
            continue
        response = requests.get(url, timeout=120, headers={"User-Agent": "ChatNotify-Upstream-Sync"})
        if response.status_code != 200:
            continue
        target = root / "_release_asset"
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            archive.extractall(target)
        if find_java_root(target):
            return target
    return None



FATAL_GUARD = (
    '        try{NativeHeadsUpGuard.install(module,cl,this::suppressNativeHeadsUp);}\n'
    '        catch(Throwable t){module.error("Native heads-up final guard unavailable; aborting SystemUI bridge",t);throw new IllegalStateException("Native heads-up final guard unavailable",t);}\n'
)
SAFE_GUARD = (
    '        // ChatNotify adapter: optional final guard must never abort the SystemUI notification bridge.\n'
    '        try{NativeHeadsUpGuard.install(module,cl,this::suppressNativeHeadsUp);}\n'
    '        catch(Throwable t){module.error("Native heads-up final guard unavailable; continuing without final guard",t);}\n'
)


def patch_fatal_guard(text: str) -> str:
    """上游可选最终防线安装失败不能中止 SystemUI 桥接，否则整个通知上岛会完全失效。"""
    if SAFE_GUARD in text or "continuing without final guard" in text:
        return text
    if FATAL_GUARD in text:
        return text.replace(FATAL_GUARD, SAFE_GUARD, 1)
    raise RuntimeError("上游 SourceBridge 的原生弹窗最终防线逻辑已变化，请先核对并保留非致命降级")


ATTACH_OLD = '        if(context!=null)return;context=c.getApplicationContext();\n'
ATTACH_NEW = (
    '        if(context!=null||c==null)return;\n'
    '        // ChatNotify adapter: SystemUI system/listener context may return null from getApplicationContext().\n'
    '        Context app=c.getApplicationContext();\n'
    '        if(app==null)module.info("SystemUI bridge attached using raw context");\n'
    '        context=app!=null?app:c;\n'
)
HOOK_OLD = 'if(context==null)attach(listener.getApplicationContext());'
HOOK_NEW = 'if(context==null)attach(listener);'
GUARD_OLD = '        return s!=null&&prefs.getBoolean("enabled",true)\n'
GUARD_NEW = '        return s!=null&&context!=null&&prefs.getBoolean("enabled",true)\n'


def patch_attach_context(text: str) -> str:
    """SystemUI 的 Context#getApplicationContext() 可能为 null，attach 不能把 context 置空。"""
    if 'attached using raw context' in text:
        return text
    if ATTACH_OLD not in text:
        raise RuntimeError("上游 SourceBridge.attach 的上下文处理逻辑已变化，请先核对空 Context 修复")
    text = text.replace(ATTACH_OLD, ATTACH_NEW, 1)
    if HOOK_OLD not in text or GUARD_OLD not in text:
        raise RuntimeError("上游 SourceBridge 的通知回调/原生弹窗抑制逻辑已变化，请先核对空 Context 修复")
    text = text.replace(HOOK_OLD, HOOK_NEW, 1)
    return text.replace(GUARD_OLD, GUARD_NEW, 1)


def main() -> int:
    tag = os.environ.get("UPSTREAM_TAG", "").strip()
    version = common.clean_version(tag)
    if not version:
        raise RuntimeError("缺少 UPSTREAM_TAG")
    root = Path(os.environ["UPSTREAM_DIR"])
    source_root = fetch_release_source(root)
    if source_root is None:
        raise RuntimeError("上游 tag 源码包只有说明文件，且 Release 资产里没有可用源码 zip")
    java_root = find_java_root(source_root)
    assert java_root is not None
    with tempfile.TemporaryDirectory(prefix="notify-island-adapter-") as temp:
        work = Path(temp)
        src = work / "src/com/joelau/notifyisland"
        src.mkdir(parents=True)
        for path in sorted(java_root.glob("*.java")):
            if path.name in EXCLUDE:
                continue
            text = path.read_text(encoding="utf-8")
            text = re.sub(r"\bModuleMain\b", "HostModule", text)
            if path.name == "SourceBridge.java":
                text = patch_fatal_guard(text)
                text = patch_attach_context(text)
            (src / path.name).write_text(text, encoding="utf-8")
        helpers = work / "helpers"
        helpers.mkdir(parents=True)
        base = os.environ.get(
            "ADAPTER_SNAPSHOT_BASE",
            "https://gitee.com/LuoXiaohei520/chatnotify-modules-beta/raw/master/adapters-src",
        ).rstrip("/")
        helper_zip = requests.get(f"{base}/notify-island-helpers.zip", timeout=60,
                                  params={"t": int(time.time() * 1000)})
        if helper_zip.status_code != 200:
            raise RuntimeError(f"读取宿主别名适配模板失败：HTTP {helper_zip.status_code}")
        with zipfile.ZipFile(io.BytesIO(helper_zip.content)) as archive:
            archive.extractall(helpers)
        for name in ("HostModule.java", "Prefs.java", "NotifyIslandPlugin.java"):
            (src / name).write_text((helpers / name).read_text(encoding="utf-8"), encoding="utf-8")
        api = work / "api"
        common.copy_plugin_api(api)
        meta = common.base_meta()
        meta = common.write_meta(meta, version, f"1. 同步上游 OriginOS-Notify-Island {version}。")
        desc = str(meta.get("description") or "")
        desc = re.sub(r"(OriginOS-Notify-Island\s+)[0-9]+(?:\.[0-9]+)+", r"\g<1>" + version, desc)
        if "点击消息岛直接打开小窗" not in desc:
            desc = desc + " 新增点击消息岛直接打开小窗开关。"
        if version not in desc:
            desc = f"基于 joelau0503/OriginOS-Notify-Island {version} 适配。" + desc
        meta["description"] = desc
        settings = meta.get("settings") if isinstance(meta.get("settings"), list) else []
        if not any(isinstance(item, dict) and item.get("key") == "notify_click_small_window" for item in settings):
            entry = {
                "key": "notify_click_small_window", "type": "switch", "section": "消息岛样式",
                "title": "点击打开小窗",
                "summary": "开启后点击消息岛直接以小窗打开应用；关闭后按原逻辑进入应用。",
                "default": False,
            }
            index = next((i for i, item in enumerate(settings)
                          if isinstance(item, dict) and item.get("section") == "消息岛样式"), len(settings))
            settings.insert(index, entry)
            meta["settings"] = settings
        common.build_java_module([work / "src"], api, meta, os.environ["OUTPUT_ZIP"])
    print(f"[origin-notify-island] {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
