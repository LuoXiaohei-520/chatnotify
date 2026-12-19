#!/usr/bin/env python3
"""iqoo-fan-rpm 适配器：把经典 Xposed 源码交给发布脚本的兼容构建器生成扩展模块。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _common as common  # noqa: E402

pub = common.pub

REFLECT_HELPER = r'''package com.littlesauce.fanrpm;

import java.lang.reflect.Method;

/** 补齐兼容层缺少的反射调用入口，供上游经典 Xposed 代码调用。 */
final class Reflect {
    static Object callMethod(Object target, String name, Object... args) {
        if (target == null) throw new IllegalArgumentException("target is null");
        Class<?> type = target instanceof Class ? (Class<?>) target : target.getClass();
        for (Class<?> current = type; current != null; current = current.getSuperclass()) {
            for (Method method : current.getDeclaredMethods()) {
                if (!method.getName().equals(name) || method.getParameterCount() != args.length) continue;
                try {
                    method.setAccessible(true);
                    return method.invoke(target instanceof Class ? null : target, args);
                } catch (java.lang.reflect.InvocationTargetException error) {
                    Throwable cause = error.getCause();
                    if (cause instanceof RuntimeException) throw (RuntimeException) cause;
                    throw new RuntimeException(cause);
                } catch (ReflectiveOperationException error) {
                    throw new RuntimeException(error);
                }
            }
        }
        throw new NoSuchMethodError(type.getName() + "#" + name);
    }

    private Reflect() {}
}
'''


def find_source_root(root: Path) -> Path | None:
    for manifest in root.rglob("AndroidManifest.xml"):
        for path in manifest.parent.rglob("*.java"):
            text = path.read_text(encoding="utf-8", errors="ignore")
            if "IXposedHookLoadPackage" in text:
                return manifest.parent
    return None


def main() -> int:
    tag = os.environ.get("UPSTREAM_TAG", "").strip()
    version = common.clean_version(tag)
    if not version:
        raise RuntimeError("缺少 UPSTREAM_TAG")
    source_root = find_source_root(Path(os.environ["UPSTREAM_DIR"]))
    if source_root is None:
        raise RuntimeError("上游源码里没有找到经典 Xposed 入口（IXposedHookLoadPackage）")
    with tempfile.TemporaryDirectory(prefix="fanrpm-adapter-") as temp:
        work = Path(temp)
        staged = work / "src"
        shutil.copytree(source_root, staged)
        java_dir = staged / "java/com/littlesauce/fanrpm"
        for path in java_dir.glob("*.java"):
            if path.name == "MainActivity.java":
                path.unlink()
                continue
            text = path.read_text(encoding="utf-8")
            text = text.replace(
                "XposedHelpers.findAndHookConstructor(CLS_FAN_ABS, lp.classLoader,",
                "XposedHelpers.findAndHookConstructor(XposedHelpers.findClass(CLS_FAN_ABS, lp.classLoader),",
            )
            text = text.replace("XposedHelpers.callMethod(", "Reflect.callMethod(")
            path.write_text(text, encoding="utf-8")
        (java_dir / "Reflect.java").write_text(REFLECT_HELPER, encoding="utf-8")
        archive_path = work / "upstream.zip"
        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(staged.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(staged).as_posix())
        meta_base, dex = pub.build_source_package(archive_path.read_bytes())
        meta = common.base_meta()
        meta["scope"] = meta.get("scope") or meta_base.get("scope") or []
        meta["entry"] = meta_base.get("entry") or "com.chatnotify.compat.XposedPluginAdapter"
        meta = common.write_meta(meta, version, f"1. 同步上游 iqoo-fan-rpm {version}。")
        output = Path(os.environ["OUTPUT_ZIP"])
        output.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("module.json", json.dumps(pub.public_meta(meta), ensure_ascii=False, indent=2) + "\n")
            archive.writestr("classes.dex", dex)
    print(f"[iqoo-fan-rpm] {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
