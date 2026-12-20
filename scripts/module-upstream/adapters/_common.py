#!/usr/bin/env python3
"""上游适配器公用构建工具：javac + d8 生成固定 module.json + classes.dex 的模块包。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "module-upload"))
import publish_module as pub  # noqa: E402
import compatibility_meta as compat  # noqa: E402


def base_meta() -> dict[str, Any]:
    path = os.environ.get("STABLE_META_JSON", "").strip()
    if not path or not Path(path).is_file():
        raise RuntimeError("缺少 STABLE_META_JSON")
    meta = json.loads(Path(path).read_text(encoding="utf-8"))
    meta.pop("_channel", None)
    return meta


def clean_version(text: str) -> str:
    match = re.search(r"\d+(?:\.\d+)+", str(text or ""))
    return match.group(0) if match else str(text or "").strip().lstrip("v")


def semver_code(version: str) -> int:
    numbers = [int(item) for item in re.findall(r"\d+", version)[:3]]
    while len(numbers) < 3:
        numbers.append(0)
    return numbers[0] * 10000 + numbers[1] * 100 + numbers[2]


def next_version_code(meta: dict[str, Any], version: str) -> int:
    return max(int(meta.get("versionCode") or 0) + 1, semver_code(version))


def run(args: list[str], what: str) -> None:
    result = subprocess.run(args, capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        detail = re.sub(r"\s+", " ", (result.stderr or result.stdout).strip())[:1200]
        raise RuntimeError(f"{what}失败：{detail}")


def build_java_module(source_dirs: list[Path], api_dir: Path, meta: dict[str, Any],
                      output_zip: str, extra_classpath: list[Path] | None = None) -> None:
    android_jar = pub.find_android_jar()
    javac = pub.find_build_tool("javac", "编译模块")
    d8 = pub.find_build_tool("d8", "转换 DEX")
    sources = [path for path in source_dirs if path.is_dir()]
    if not sources:
        raise RuntimeError("没有可编译的源码目录")
    with tempfile.TemporaryDirectory(prefix="module-adapter-") as temp:
        work = Path(temp)
        api_classes = work / "api"
        classes = work / "classes"
        dex_dir = work / "dex"
        api_classes.mkdir()
        classes.mkdir()
        dex_dir.mkdir()
        api_files = sorted(str(path) for path in api_dir.rglob("*.java"))
        if api_files:
            run([javac, "--release", "17", "-encoding", "UTF-8", "-classpath", android_jar,
                 "-d", str(api_classes), *api_files], "编译宿主接口")
        java_files = []
        for source_dir in sources:
            java_files.extend(str(path) for path in sorted(source_dir.rglob("*.java")))
        if not java_files:
            raise RuntimeError("源码目录里没有 Java 文件")
        classpath = [android_jar, str(api_classes)]
        for item in extra_classpath or []:
            if item.is_file():
                classpath.append(str(item))
        run([javac, "--release", "17", "-encoding", "UTF-8", "-classpath", os.pathsep.join(classpath),
             "-d", str(classes), *java_files], "编译模块源码")
        class_files = [str(path) for path in sorted(classes.rglob("*.class"))]
        run([d8, "--release", "--min-api", "31", "--lib", android_jar, "--classpath", str(api_classes),
             "--output", str(dex_dir), *class_files], "转换 DEX")
        dex_path = dex_dir / "classes.dex"
        if not dex_path.is_file():
            raise RuntimeError("没有生成 classes.dex")
        dex = dex_path.read_bytes()
    meta = pub.public_meta(meta)
    meta.pop("size", None)
    meta.pop("md5", None)
    meta.pop("downloadUrl", None)
    pub.validate_meta(meta)
    output = Path(output_zip)
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("module.json", json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
        archive.writestr("classes.dex", dex)


def upstream_update_log(default: str) -> str:
    """优先使用上游 Release 的更新说明，没有内容或读取失败时退回默认文案。"""
    body = os.environ.get("UPSTREAM_RELEASE_BODY", "").strip()
    if not body:
        repo = os.environ.get("UPSTREAM_REPO", "").strip()
        tag = os.environ.get("UPSTREAM_TAG", "").strip()
        if repo and tag:
            headers = {"Accept": "application/vnd.github+json", "User-Agent": "ChatNotify-Upstream-Sync"}
            token = os.environ.get("GITHUB_TOKEN", "").strip()
            if token:
                headers["Authorization"] = f"Bearer {token}"
            try:
                response = requests.get(
                    f"https://api.github.com/repos/{repo}/releases/tags/{quote(tag, safe='')}",
                    headers=headers,
                    timeout=30,
                )
                if response.status_code == 200:
                    data = response.json()
                    if isinstance(data, dict):
                        body = str(data.get("body") or "").strip()
            except (requests.RequestException, ValueError):
                body = ""
    lines: list[str] = []
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith("<!--") or line.startswith(">"):
            continue
        line = re.sub(r"^#+\s*", "", line)
        line = re.sub(r"^(?:[-*•]+|\d+[.、)])\s*", "", line).strip()
        if line and line not in lines:
            lines.append(line)
    if not lines:
        return default
    return "\n".join(f"{index}. {line}" for index, line in enumerate(lines, 1))


def write_meta(meta: dict[str, Any], version: str, update_log: str) -> dict[str, Any]:
    meta = dict(meta)
    meta["version"] = version
    meta["versionCode"] = next_version_code(meta, version)
    compat.fill_compatibility(meta)
    meta["updateLog"] = upstream_update_log(update_log)
    return meta


def preserve_hot_toggle(meta: dict[str, Any], snapshot_meta: dict[str, Any]) -> dict[str, Any]:
    """快照声明热切换时必须把 hotToggle/hotOff 带进发布包，避免宿主回退到重启作用域进程。"""
    meta = dict(meta)
    meta.pop("hotToggle", None)
    meta.pop("hotOff", None)
    if snapshot_meta.get("hotToggle") is True:
        meta["hotToggle"] = True
        hot_off = snapshot_meta.get("hotOff")
        if isinstance(hot_off, dict):
            clean = {
                str(key): value for key, value in hot_off.items()
                if isinstance(value, (bool, int, float, str))
            }
            if clean:
                meta["hotOff"] = clean
    return meta


def copy_plugin_api(target: Path) -> None:
    # 复用发布脚本里维护的宿主接口源码，避免适配器树里重复维护一份定义。
    for name, code in pub.PLUGIN_API_SOURCES.items():
        if name == "PluginContext.java" and "boolean deoptimize(java.lang.reflect.Executable" not in code:
            marker = "    Map<String, Object> settings();"
            if marker not in code:
                raise RuntimeError("PluginContext 模板结构已变化，无法注入 deoptimize 接口")
            code = code.replace(
                marker,
                "    boolean deoptimize(java.lang.reflect.Executable method);\n" + marker,
                1,
            )
        path = target / "com/liquidglass/chatnotify/plugin" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code, encoding="utf-8")


def verify_package(expected_id: str, entry: str, required_strings: list[bytes],
                   required_settings: list[str] | None = None) -> None:
    output = Path(os.environ["OUTPUT_ZIP"])
    meta, dex = pub.load_package(output.read_bytes())
    pub.validate_meta(meta)
    if meta.get("id") != expected_id:
        raise RuntimeError(f"模块 id 不符：{meta.get('id')}")
    if meta.get("entry") != entry:
        raise RuntimeError(f"入口类不符：{meta.get('entry')}")
    base = base_meta()
    if int(meta.get("versionCode") or 0) <= int(base.get("versionCode") or 0):
        raise RuntimeError("versionCode 未递增")
    for text in required_strings:
        if text not in dex:
            raise RuntimeError(f"DEX 缺少关键代码标记：{text!r}")
    keys = {str(item.get("key")) for item in (meta.get("settings") or []) if isinstance(item, dict)}
    for key in required_settings or []:
        if key not in keys:
            raise RuntimeError(f"缺少设置项：{key}")
    entries = pub.detect_plugin_entries(dex)
    if entry not in entries:
        raise RuntimeError(f"入口类未实现 ChatNotifyPlugin：{entry}")
    print(f"[verify] {expected_id} {meta.get('version')} ({meta.get('versionCode')}) OK")
