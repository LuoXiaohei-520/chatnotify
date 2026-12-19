#!/usr/bin/env python3
"""Validate an uploaded ChatNotify extension module and publish it to the beta repository."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import requests

GITEE_API = os.environ.get("GITEE_API", "https://gitee.com/api/v5").rstrip("/")
GITEE_REPO = os.environ.get("GITEE_REPO", "LuoXiaohei520/chatnotify-modules-beta")
GITEE_BRANCH = os.environ.get("GITEE_BRANCH", "master")
GITEE_TOKEN = os.environ.get("GITEE_TOKEN", "")
RAW_BASE = os.environ.get(
    "GITEE_RAW_BASE",
    "https://gitee.com/LuoXiaohei520/chatnotify-modules-beta/raw/master",
).rstrip("/")
DOWNLOAD_BASE = os.environ.get(
    "GITEE_DOWNLOAD_BASE",
    "https://gitee.com/LuoXiaohei520/chatnotify-modules-beta/raw/master/modules",
).rstrip("/")
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")
ENTRY_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$.]*$")
URL_RE = re.compile(r"https?://[^\s<>\"'\)]+")
MAX_UPLOAD_BYTES = 80 * 1024 * 1024
MAX_MODULE_BYTES = 20 * 1024 * 1024
MAX_DEX_BYTES = 20 * 1024 * 1024
CHATNOTIFY_PLUGIN_DESC = "Lcom/liquidglass/chatnotify/plugin/ChatNotifyPlugin;"


class PublishError(Exception):
    pass


def issue_section(body: str, heading: str) -> str:
    pattern = re.compile(r"^###\s*" + re.escape(heading) + r"\s*$(.*?)(?=^###\s|\Z)", re.M | re.S)
    match = pattern.search(body)
    return match.group(1).strip() if match else ""


def normalize_changelog(text: str) -> str:
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("_No response_"):
            continue
        line = re.sub(r"^\s*(?:[-*•]|\d+[.、)])\s*", "", line).strip()
        if line:
            lines.append(line)
    return "\n".join(f"{index}. {line}" for index, line in enumerate(lines, 1))


def parse_list(text: str) -> list[str]:
    values: list[str] = []
    for part in re.split(r"[,，、;；\n]+", text):
        value = part.strip()
        if not value or value.startswith("_No response_"):
            continue
        if value not in values:
            values.append(value)
    return values


PLATFORM_BY_HOST = (
    ("github.com", "GitHub"),
    ("gitee.com", "Gitee"),
    ("coolapk.com", "酷安"),
    ("bilibili.com", "哔哩哔哩"),
    ("b23.tv", "哔哩哔哩"),
    ("weibo.com", "微博"),
    ("weibo.cn", "微博"),
    ("xiaohongshu.com", "小红书"),
    ("xhslink.com", "小红书"),
    ("douyin.com", "抖音"),
    ("tiktok.com", "TikTok"),
    ("t.me", "Telegram"),
    ("telegram.me", "Telegram"),
)


def clean_issue_text(text: str) -> str:
    value = text.strip()
    return "" if value.startswith("_No response_") else value


def platform_for_url(host: str) -> str:
    for suffix, label in PLATFORM_BY_HOST:
        if host == suffix or host.endswith("." + suffix):
            return label
    return "主页"


def normalize_author_links(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    links: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        platform = str(item.get("platform") or "").strip()
        url = str(item.get("url") or "").strip()
        if not platform or not url.lower().startswith(("http://", "https://")):
            continue
        link = {
            "platform": platform,
            "handle": str(item.get("handle") or item.get("name") or "").strip().removeprefix("@"),
            "url": url,
        }
        avatar = str(item.get("avatar") or "").strip()
        if avatar:
            link["avatar"] = avatar
        links.append(link)
    return links


def parse_author_links(text: str, author: str, existing: list[dict[str, str]]) -> list[dict[str, str]]:
    text = clean_issue_text(text)
    if not text:
        return existing
    urls = [url.rstrip(".,;!?，。；！？、") for url in URL_RE.findall(text)]
    urls = [url for url in urls if url]
    if not urls:
        raise PublishError("「开发者关注链接」需要填完整链接，并以 https:// 开头")
    existing_by_url = {item["url"]: item for item in existing}
    links: list[dict[str, str]] = []
    for url in urls:
        old = existing_by_url.get(url)
        if old:
            links.append(dict(old))
            continue
        parsed = urlparse(url)
        if not parsed.netloc:
            raise PublishError("「开发者关注链接」不是有效的链接，请检查后再填")
        host = parsed.netloc.lower()
        platform = platform_for_url(host)
        path_parts = [part for part in parsed.path.split("/") if part]
        if platform in ("GitHub", "Gitee") and path_parts:
            handle = path_parts[0].removeprefix("@")
        elif platform == "酷安":
            match = re.search(r"/u/([^/?#]+)", parsed.path)
            handle = author or (match.group(1) if match else "")
        else:
            handle = author or (path_parts[0].removeprefix("@") if path_parts else "")
        links.append({"platform": platform, "handle": handle, "url": url})
    return links


def existing_list(meta: dict[str, Any], key: str, legacy_key: str | None = None) -> list[str]:
    values = meta.get(key)
    if isinstance(values, list):
        cleaned = [item.strip() for item in values if isinstance(item, str) and item.strip()]
        if cleaned:
            return cleaned
    single = meta.get(legacy_key) if legacy_key else None
    return [single.strip()] if isinstance(single, str) and single.strip() else []


def apply_form_metadata(meta: dict[str, Any], issue_body: str) -> None:
    name = clean_issue_text(issue_section(issue_body, "模块名称"))
    if name:
        if len(name) > 100:
            raise PublishError("「模块名称」最多填 100 个字")
        meta["name"] = name
    intro = clean_issue_text(issue_section(issue_body, "模块介绍"))
    if intro:
        if len(intro) > 2000:
            raise PublishError("「模块介绍」最多填 2000 个字")
        meta["summary"] = intro
        meta["description"] = intro
    author = clean_issue_text(issue_section(issue_body, "开发者"))
    if author:
        if len(author) > 100:
            raise PublishError("「开发者」最多填 100 个字")
        meta["author"] = author
    else:
        meta["author"] = str(meta.get("author") or "").strip()

    existing_links = normalize_author_links(meta.get("authorLinks"))
    meta["authorLinks"] = parse_author_links(issue_section(issue_body, "开发者关注链接"), meta["author"], existing_links)
    for heading, key, legacy_key in (
        ("支持的系统版本", "systems", "system"),
        ("支持的机型", "devices", None),
        ("支持的作用域版本", "scopeVersions", None),
    ):
        parsed = parse_list(clean_issue_text(issue_section(issue_body, heading)))
        meta[key] = parsed or existing_list(meta, key, legacy_key)
    uploader = clean_issue_text(os.environ.get("ISSUE_AUTHOR", ""))
    if uploader:
        meta["uploader"] = uploader
    elif isinstance(meta.get("uploader"), str):
        meta["uploader"] = meta["uploader"].strip()


def extract_attachment_urls(body: str) -> list[str]:
    package_text = issue_section(body, "模块包")
    urls = URL_RE.findall(package_text)
    filtered = []
    for url in urls:
        url = url.rstrip(".,;")
        if any(host in url for host in (
            "github.com/user-attachments/",
            "user-images.githubusercontent.com/",
            "private-user-images.githubusercontent.com/",
            "github.com/",  # release/raw fallback links
            "gitee.com/LuoXiaohei520/chatnotify-modules-beta/raw/",  # 仓库内测试样例
        )):
            filtered.append(url)
    return list(dict.fromkeys(filtered))


def download_attachment(url: str, gh_token: str) -> bytes:
    headers = {"User-Agent": "ChatNotify-Module-Intake"}
    if gh_token:
        headers["Authorization"] = f"Bearer {gh_token}"
    response = requests.get(url, headers=headers, timeout=90, allow_redirects=True)
    if response.status_code != 200:
        raise PublishError(f"模块包下载失败（HTTP {response.status_code}）")
    if len(response.content) > MAX_UPLOAD_BYTES:
        raise PublishError("上传文件超过 80MB 上限")
    return response.content


def parse_module_files(meta_bytes: bytes, dex: bytes) -> tuple[dict[str, Any], bytes]:
    if len(meta_bytes) > 2 * 1024 * 1024:
        raise PublishError("module.json 超过 2MB 上限")
    if len(dex) > MAX_DEX_BYTES:
        raise PublishError("classes.dex 超过 20MB 上限")
    if not dex.startswith(b"dex\n"):
        raise PublishError("classes.dex 不是有效的 dex 文件")
    try:
        meta = json.loads(meta_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PublishError(f"module.json 解析失败：{exc}") from exc
    if not isinstance(meta, dict):
        raise PublishError("module.json 顶层必须是对象")
    validate_meta(meta)
    return meta, dex


def load_package(raw_zip: bytes) -> tuple[dict[str, Any], bytes]:
    if not raw_zip or len(raw_zip) > MAX_MODULE_BYTES:
        raise PublishError("模块包为空或超过 20MB 上限")
    try:
        with zipfile.ZipFile(io.BytesIO(raw_zip)) as archive:
            infos = {info.filename: info for info in archive.infolist() if not info.is_dir()}
            if "module.json" not in infos or "classes.dex" not in infos:
                raise PublishError("模块包根目录必须同时包含 module.json 和 classes.dex")
            if infos["module.json"].file_size > 2 * 1024 * 1024:
                raise PublishError("module.json 超过 2MB 上限")
            if infos["classes.dex"].file_size > MAX_DEX_BYTES:
                raise PublishError("classes.dex 超过 20MB 上限")
            meta_bytes = archive.read("module.json")
            dex = archive.read("classes.dex")
    except zipfile.BadZipFile:
        raise PublishError("模块包不是有效的 zip 文件")
    return parse_module_files(meta_bytes, dex)


def find_aapt2() -> str:
    override = os.environ.get("AAPT2", "").strip()
    if override and Path(override).is_file():
        return override
    candidates: list[Path] = []
    for env_key in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        base = os.environ.get(env_key)
        if base:
            candidates.extend(sorted(Path(base).glob("build-tools/*/aapt2"), reverse=True))
    candidates.extend(sorted(Path("/usr/local/lib/android/sdk/build-tools").glob("*/aapt2"), reverse=True))
    which = shutil.which("aapt2")
    if which:
        candidates.append(Path(which))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    raise PublishError("服务器缺少 aapt2，无法读取 APK 信息")


def run_aapt2(args: list[str]) -> str:
    try:
        result = subprocess.run([find_aapt2(), *args], capture_output=True, text=True, timeout=45)
    except subprocess.TimeoutExpired as exc:
        raise PublishError("读取 APK 信息超时") from exc
    if result.returncode != 0:
        detail = result.stderr.strip()[:200] or f"退出码 {result.returncode}"
        raise PublishError(f"读取 APK 信息失败：{detail}")
    return result.stdout


def resolve_resource_string(resources_dump: str, res_id: str) -> str:
    match = re.search(
        r"^\s*resource\s+" + re.escape(res_id) + r"\b[^\n]*\n\s*\(\)\s+(\"(?:\\.|[^\"\\])*\")",
        resources_dump,
        re.M,
    )
    if not match:
        return ""
    try:
        value = json.loads(match.group(1))
    except ValueError:
        value = match.group(1).strip('"')
    return value if isinstance(value, str) else ""


def _read_apk_info_file(apk_path: str) -> dict[str, Any]:
    badging = run_aapt2(["dump", "badging", apk_path])
    package = version_code = version_name = label = ""
    for line in badging.splitlines():
        if line.startswith("package:"):
            match = re.search(r"name='([^']*)'", line)
            if match:
                package = match.group(1)
            vc = re.search(r"versionCode='([^']*)'", line)
            if vc:
                version_code = vc.group(1)
            vn = re.search(r"versionName='([^']*)'", line)
            if vn:
                version_name = vn.group(1)
        elif line.startswith("application-label:"):
            label = line.split(":", 1)[1].strip().strip("'")

    tree = run_aapt2(["dump", "xmltree", "--file", "AndroidManifest.xml", apk_path])
    scope: list[str] = []
    permissions: list[str] = []
    description = ""
    desc_res_id = ""
    queries_indent: int | None = None
    app_indent: int | None = None
    pending_package = False
    permission_indent: int | None = None
    for line in tree.splitlines():
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())
        if stripped.startswith(("E: uses-permission ", "E: uses-permission-sdk-23 ")) or stripped in ("E: uses-permission", "E: uses-permission-sdk-23"):
            permission_indent = indent
            continue
        if permission_indent is not None:
            if stripped.startswith("E: ") and indent <= permission_indent:
                permission_indent = None
            else:
                match = re.search(r':name\([^)]*\)="([^"]+)"', stripped)
                if match and match.group(1) not in permissions:
                    permissions.append(match.group(1))
                continue
        if stripped.startswith("E: queries"):
            queries_indent = indent
            continue
        if queries_indent is not None:
            if stripped.startswith("E: ") and indent <= queries_indent:
                queries_indent = None
            else:
                if stripped.startswith("E: package"):
                    pending_package = True
                elif pending_package and "android:name" in stripped:
                    match = re.search(r':name\([^)]*\)="([^"]+)"', stripped)
                    if match and match.group(1) not in scope:
                        scope.append(match.group(1))
                    pending_package = False
        if stripped.startswith("E: application"):
            app_indent = indent
            continue
        if app_indent is not None:
            if stripped.startswith("E: ") and indent <= app_indent:
                app_indent = None
            elif "android:description" in stripped:
                match = re.search(r':description\([^)]*\)=@?(0x[0-9a-fA-F]+|"[^"]*")', stripped)
                if match:
                    value = match.group(1)
                    if value.startswith("0x"):
                        desc_res_id = value
                    else:
                        description = value.strip('"')
    if not package:
        match = re.search(r'^\s*A:\s+package="([^"]+)"', tree, re.M)
        if match:
            package = match.group(1)
    if not version_name:
        match = re.search(r':versionName\([^)]*\)="([^"]*)"', tree)
        if match:
            version_name = match.group(1)
    if not version_code:
        match = re.search(r':versionCode\([^)]*\)=(\d+)', tree)
        if match:
            version_code = match.group(1)
    if desc_res_id:
        try:
            resolved = resolve_resource_string(run_aapt2(["dump", "resources", apk_path]), desc_res_id)
        except PublishError:
            resolved = ""
        if resolved:
            description = resolved
    return {
        "package": package,
        "versionCode": version_code,
        "versionName": version_name,
        "label": label,
        "description": description,
        "scope": scope,
        "permissions": permissions,
    }


def read_apk_info(apk_bytes: bytes) -> dict[str, Any]:
    with tempfile.NamedTemporaryFile(prefix="chatnotify-", suffix=".apk") as temp:
        temp.write(apk_bytes)
        temp.flush()
        return _read_apk_info_file(temp.name)


def dex_class_descriptor(data: bytes, string_ids_off: int, type_ids_off: int, type_idx: int) -> str:
    string_idx = struct.unpack_from("<I", data, type_ids_off + type_idx * 4)[0]
    string_off = struct.unpack_from("<I", data, string_ids_off + string_idx * 4)[0]
    offset = string_off
    while data[offset] & 0x80:
        offset += 1
    offset += 1
    end = data.find(b"\x00", offset)
    if end < 0:
        return ""
    return data[offset:end].decode("utf-8", "replace")


def detect_plugin_entries(dex: bytes) -> list[str]:
    try:
        if len(dex) < 112 or not dex.startswith(b"dex\n"):
            return []
        _, string_ids_off = struct.unpack_from("<II", dex, 56)
        _, type_ids_off = struct.unpack_from("<II", dex, 64)
        class_defs_size, class_defs_off = struct.unpack_from("<II", dex, 96)
        entries: set[str] = set()
        for index in range(class_defs_size):
            offset = class_defs_off + 32 * index
            if offset + 32 > len(dex):
                break
            class_idx = struct.unpack_from("<I", dex, offset)[0]
            interfaces_off = struct.unpack_from("<I", dex, offset + 12)[0]
            if not interfaces_off:
                continue
            count = struct.unpack_from("<I", dex, interfaces_off)[0]
            for item in range(min(count, 64)):
                type_idx = struct.unpack_from("<H", dex, interfaces_off + 4 + 2 * item)[0]
                if dex_class_descriptor(dex, string_ids_off, type_ids_off, type_idx) != CHATNOTIFY_PLUGIN_DESC:
                    continue
                descriptor = dex_class_descriptor(dex, string_ids_off, type_ids_off, class_idx)
                if descriptor.startswith("L") and descriptor.endswith(";"):
                    entries.add(descriptor[1:-1].replace("/", "."))
                break
        return sorted(entries)
    except (struct.error, IndexError):
        return []


def choose_plugin_entry(entries: list[str]) -> str:
    candidates = [item for item in entries if "$" not in item] or entries
    if not candidates:
        return ""
    preferred = [
        item for item in candidates
        if item.rsplit(".", 1)[-1] in ("Entry", "HookEntry", "PluginEntry", "Plugin")
        or item.rsplit(".", 1)[-1].endswith("Entry")
    ]
    return (preferred or candidates)[0]


def sanitize_module_id(package: str) -> str:
    value = re.sub(r"[^A-Za-z0-9_-]+", "-", package).strip("-")[:48].rstrip("-")
    return value or "module"


def apk_to_package(apk_bytes: bytes) -> tuple[dict[str, Any], bytes]:
    if not apk_bytes or len(apk_bytes) > MAX_UPLOAD_BYTES:
        raise PublishError("APK 为空或超过 80MB 上限")
    try:
        archive = zipfile.ZipFile(io.BytesIO(apk_bytes))
    except zipfile.BadZipFile:
        raise PublishError("不是有效的 APK 文件")
    with archive:
        infos = {info.filename: info for info in archive.infolist() if not info.is_dir()}
        if "AndroidManifest.xml" not in infos:
            raise PublishError("不是有效的 APK：缺少 AndroidManifest.xml")
        if "classes.dex" not in infos:
            raise PublishError("APK 里没有 classes.dex")
        extra_dex = sorted(name for name in infos if re.fullmatch(r"classes\d*\.dex", name) and name != "classes.dex")
        if extra_dex:
            raise PublishError("APK 里有多个 dex（classes.dex、classes2.dex…），扩展模块目前只支持单个 classes.dex")
        if infos["classes.dex"].file_size > MAX_DEX_BYTES:
            raise PublishError("classes.dex 超过 20MB 上限")
        dex = archive.read("classes.dex")
        base: dict[str, Any] = {}
        if "assets/module.json" in infos:
            try:
                parsed = json.loads(archive.read("assets/module.json").decode("utf-8-sig"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise PublishError(f"APK 里的 assets/module.json 解析失败：{exc}") from exc
            if not isinstance(parsed, dict):
                raise PublishError("APK 里的 assets/module.json 顶层必须是对象")
            base = parsed
        xposed_entry = ""
        if "META-INF/xposed/java_init.list" in infos:
            for line in archive.read("META-INF/xposed/java_init.list").decode("utf-8", "replace").splitlines():
                value = line.strip()
                if value and not value.startswith("#"):
                    xposed_entry = value
                    break
        xposed_scope: list[str] = []
        if "META-INF/xposed/scope.list" in infos:
            for line in archive.read("META-INF/xposed/scope.list").decode("utf-8", "replace").splitlines():
                value = line.strip()
                if re.fullmatch(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+", value) and value not in xposed_scope:
                    xposed_scope.append(value)

    info = read_apk_info(apk_bytes)
    package = str(info.get("package") or "").strip()
    entry = str(base.get("entry") or "").strip()
    if not entry:
        entry = choose_plugin_entry(detect_plugin_entries(dex)) or xposed_entry
    if not entry:
        raise PublishError("APK 里没有找到扩展模块入口：入口类需要实现 ChatNotifyPlugin")
    base_id = str(base.get("id") or "").strip()
    module_id = base_id or sanitize_module_id(package)
    name = str(base.get("name") or "").strip() or str(info.get("label") or "").strip() or package or module_id
    version = str(base.get("version") or "").strip() or str(info.get("versionName") or "").strip() or "1.0.0"
    version_code = base.get("versionCode")
    if isinstance(version_code, bool) or not isinstance(version_code, int) or version_code < 1:
        try:
            version_code = int(str(info.get("versionCode") or "").strip() or "1")
        except ValueError:
            version_code = 1
    description = str(base.get("description") or "").strip() or str(info.get("description") or "").strip()
    summary = str(base.get("summary") or "").strip() or description or name
    description = description or summary
    base_scope = base.get("scope") if isinstance(base.get("scope"), list) else []
    scope = base_scope or info.get("scope") or xposed_scope or []
    meta = dict(base)
    meta.update({
        "id": module_id,
        "name": name[:100],
        "version": version[:64],
        "versionCode": version_code,
        "entry": entry,
        "summary": summary[:2000],
        "description": description[:20000],
        "scope": scope,
    })
    meta.setdefault("author", "")
    meta.setdefault("authorLinks", [])
    meta.setdefault("systems", [])
    meta.setdefault("devices", [])
    meta.setdefault("scopeVersions", [])
    validate_meta(meta)
    meta["_permissions"] = info.get("permissions") or []
    return meta, dex


def android_sdk_roots() -> list[Path]:
    roots: list[Path] = []
    for env_key in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        base = os.environ.get(env_key, "").strip()
        if base:
            path = Path(base)
            if path.is_dir() and path not in roots:
                roots.append(path)
    for value in ("/usr/local/lib/android/sdk", "/opt/android-sdk", "/home/runner/android-sdk"):
        path = Path(value)
        if path.is_dir() and path not in roots:
            roots.append(path)
    return roots


def version_key(path: Path) -> tuple[int, ...]:
    return tuple(int(item) for item in re.findall(r"\d+", path.parent.name)) or (-1,)


def find_build_tool(name: str, purpose: str) -> str:
    override = os.environ.get(name.upper(), "").strip()
    if override and Path(override).is_file():
        return override
    candidates: list[Path] = []
    if name == "javac":
        java_home = os.environ.get("JAVA_HOME", "").strip()
        if java_home:
            candidates.append(Path(java_home) / "bin" / "javac")
    for root in android_sdk_roots():
        candidates.extend(sorted(root.glob(f"build-tools/*/{name}"), key=version_key, reverse=True))
    which = shutil.which(name)
    if which:
        candidates.append(Path(which))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    raise PublishError(f"服务器缺少 {name}，无法{purpose}")


def find_android_jar() -> str:
    override = os.environ.get("ANDROID_JAR", "").strip()
    if override and Path(override).is_file():
        return override
    jars: list[Path] = []
    for root in android_sdk_roots():
        jars.extend(root.glob("platforms/android-*/android.jar"))
    jars = [item for item in jars if item.is_file()]
    if jars:
        jars.sort(key=lambda item: tuple(int(x) for x in re.findall(r"\d+", item.parent.name)))
        return str(jars[-1])
    raise PublishError("服务器缺少 Android SDK 平台（android.jar），无法构建源码包")


def run_build_command(args: list[str], what: str, *, timeout: int = 180) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except TimeoutExpired as exc:
        raise PublishError(f"{what}超时") from exc
    except OSError as exc:
        raise PublishError(f"{what}失败：{exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        detail = re.sub(r"\s+", " ", detail)[:700]
        raise PublishError(f"{what}失败{f'：{detail}' if detail else ''}")
    return result


def xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def read_resource_values(archive: zipfile.ZipFile, names: list[str]) -> tuple[dict[str, str], dict[str, list[str]]]:
    strings: dict[str, str] = {}
    arrays: dict[str, list[str]] = {}
    for name in names:
        if not re.search(r"(?:^|/)res/values[^/]*/[^/]+\.xml$", name):
            continue
        try:
            root = ET.fromstring(archive.read(name))
        except (ET.ParseError, KeyError):
            continue
        for element in root:
            item_name = element.attrib.get("name", "").strip()
            if not item_name:
                continue
            kind = xml_local_name(element.tag)
            if kind == "string":
                strings[item_name] = "".join(element.itertext()).strip()
            elif kind == "string-array":
                values = []
                for item in element:
                    if xml_local_name(item.tag) != "item":
                        continue
                    text = "".join(item.itertext()).strip()
                    if text:
                        values.append(text)
                arrays[item_name] = values
    return strings, arrays


def read_source_metadata(archive: zipfile.ZipFile, names: list[str], java_sources: dict[str, str]) -> dict[str, Any]:
    manifests = [name for name in names if name == "AndroidManifest.xml" or name.endswith("/AndroidManifest.xml")]
    if not manifests:
        raise PublishError("源码包里缺少 AndroidManifest.xml")
    manifest_name = min(manifests, key=lambda name: name.count("/"))
    try:
        root = ET.fromstring(archive.read(manifest_name))
    except ET.ParseError as exc:
        raise PublishError(f"源码包的 AndroidManifest.xml 解析失败：{exc}") from exc
    strings, arrays = read_resource_values(archive, names)
    android_ns = "{http://schemas.android.com/apk/res/android}"

    def attr(element: ET.Element, key: str) -> str:
        return (element.attrib.get(android_ns + key) or element.attrib.get(key) or "").strip()

    def resolve(value: str) -> str:
        if value.startswith("@string/"):
            return strings.get(value[len("@string/"):], "")
        if value.startswith("@array/"):
            return "、".join(arrays.get(value[len("@array/"):], []))
        return value

    package = root.attrib.get("package", "").strip()
    version_code_text = attr(root, "versionCode")
    version_name = attr(root, "versionName") or "1.0.0"
    permissions: list[str] = []
    for child in root:
        if xml_local_name(child.tag) in ("uses-permission", "uses-permission-sdk-23"):
            name = attr(child, "name")
            if name and name not in permissions:
                permissions.append(name)
    application = next((child for child in root if xml_local_name(child.tag) == "application"), None)
    label = description = ""
    scope: list[str] = []
    meta_values: dict[str, tuple[str, str]] = {}
    if application is not None:
        label = resolve(attr(application, "label"))
        description = resolve(attr(application, "description"))
        for child in application:
            if xml_local_name(child.tag) != "meta-data":
                continue
            meta_name = attr(child, "name")
            if meta_name:
                meta_values[meta_name] = (attr(child, "value"), attr(child, "resource"))
    if not label and "xposeddescription" in meta_values:
        label = resolve(meta_values["xposeddescription"][0])
    if "xposeddescription" in meta_values:
        value, resource = meta_values["xposeddescription"]
        description = resolve(value) or resolve(resource) or description
    if "xposedscope" in meta_values:
        value, resource = meta_values["xposedscope"]
        raw_scope = resolve(value) or resolve(resource)
        if raw_scope:
            scope = [part.strip() for part in re.split(r"[,，、;；\n]+", raw_scope) if part.strip()]
    if not scope:
        for name in names:
            if name.endswith(("assets/scope.list", "META-INF/xposed/scope.list")):
                for line in archive.read(name).decode("utf-8", "replace").splitlines():
                    value = line.strip()
                    if value and not value.startswith("#"):
                        scope.append(value)
    first_asset = next((name for name in names if name.endswith("assets/xposed_init")), "")
    xposed_entry = ""
    if first_asset:
        for line in archive.read(first_asset).decode("utf-8", "replace").splitlines():
            value = line.strip()
            if value and not value.startswith("#"):
                xposed_entry = value
                break
    if not xposed_entry:
        for text in java_sources.values():
            match = re.search(r"\bclass\s+(\w+)[^{]*\bimplements\b[^{]*\bIXposedHookLoadPackage\b", text)
            if not match:
                continue
            pkg = re.search(r"^\s*package\s+([\w.]+)\s*;", text, re.M)
            xposed_entry = (pkg.group(1) + "." if pkg else "") + match.group(1)
            break
    try:
        version_code = int(version_code_text or "1")
    except ValueError:
        version_code = 1
    return {
        "package": package,
        "version": version_name,
        "versionCode": max(version_code, 1),
        "label": label,
        "description": description,
        "scope": scope,
        "permissions": permissions,
        "xposedEntry": xposed_entry,
    }


PLUGIN_API_SOURCES = {
    "ChatNotifyPlugin.java": r'''package com.liquidglass.chatnotify.plugin;

public interface ChatNotifyPlugin {
    void onPackageReady(PluginContext context);
}
''',
    "PluginHook.java": r'''package com.liquidglass.chatnotify.plugin;

public interface PluginHook {
    Object intercept(PluginChain chain) throws Throwable;
}
''',
    "PluginChain.java": r'''package com.liquidglass.chatnotify.plugin;

import java.util.List;

public interface PluginChain {
    Object proceed() throws Throwable;
    Object proceed(Object[] args) throws Throwable;
    Object getThisObject();
    List<Object> getArgs();
}
''',
    "PluginContext.java": r'''package com.liquidglass.chatnotify.plugin;

import android.content.Context;
import android.os.ParcelFileDescriptor;
import java.lang.reflect.Constructor;
import java.lang.reflect.Method;
import java.util.Map;

public interface PluginContext {
    String moduleId();
    String packageName();
    Context appContext();
    ClassLoader targetClassLoader();
    ClassLoader hostClassLoader();
    void hook(Method method, PluginHook hook);
    void hook(Constructor<?> constructor, PluginHook hook);
    Map<String, Object> settings();
    ParcelFileDescriptor openRemoteFile(String name);
}
''',
}

COMPAT_RUNTIME_JAVA = r'''package com.chatnotify.compat;

import com.liquidglass.chatnotify.plugin.PluginChain;
import com.liquidglass.chatnotify.plugin.PluginContext;
import com.liquidglass.chatnotify.plugin.PluginHook;
import de.robv.android.xposed.XC_MethodHook;
import java.lang.reflect.Constructor;
import java.lang.reflect.Member;
import java.lang.reflect.Method;

public final class CompatRuntime {
    private static volatile PluginContext context;

    public static void install(PluginContext value) {
        context = value;
    }

    public static void hook(Member member, XC_MethodHook callback) {
        final PluginContext value = context;
        if (value == null || member == null) return;
        PluginHook hook = new PluginHook() {
            @Override
            public Object intercept(PluginChain chain) throws Throwable {
                XC_MethodHook.MethodHookParam param = new XC_MethodHook.MethodHookParam();
                param.thisObject = chain.getThisObject();
                param.args = chain.getArgs().toArray();
                param.method = member;
                try {
                    callback.invokeBefore(param);
                    if (param.hasThrowable()) throw param.getThrowable();
                    if (param.isReturnEarly()) return param.getResult();
                    Object result = chain.proceed(param.args);
                    param.setResult(result);
                    callback.invokeAfter(param);
                    if (param.hasThrowable()) throw param.getThrowable();
                    return param.getResult();
                } catch (Throwable error) {
                    param.setThrowable(error);
                    throw error;
                }
            }
        };
        if (member instanceof Method) {
            value.hook((Method) member, hook);
        } else if (member instanceof Constructor) {
            value.hook((Constructor<?>) member, hook);
        }
    }

    private CompatRuntime() {}
}
'''

XPOSED_HOOK_JAVA = r'''package de.robv.android.xposed;

import java.lang.reflect.Member;
import java.util.HashMap;
import java.util.Map;

public abstract class XC_MethodHook {
    protected void beforeHookedMethod(MethodHookParam param) throws Throwable {}
    protected void afterHookedMethod(MethodHookParam param) throws Throwable {}

    public final void invokeBefore(MethodHookParam param) throws Throwable {
        beforeHookedMethod(param);
    }

    public final void invokeAfter(MethodHookParam param) throws Throwable {
        afterHookedMethod(param);
    }

    public static final class MethodHookParam {
        public Object thisObject;
        public Object[] args;
        public Member method;
        private Object result;
        private Throwable throwable;
        private boolean returnEarly;
        private final Map<String, Object> extras = new HashMap<>();

        public Object getResult() { return result; }
        public void setResult(Object value) { result = value; returnEarly = true; }
        public Throwable getThrowable() { return throwable; }
        public void setThrowable(Throwable value) { throwable = value; }
        public boolean hasThrowable() { return throwable != null; }
        public boolean isReturnEarly() { return returnEarly; }
        public void setObjectExtra(String key, Object value) {
            if (value == null) extras.remove(key); else extras.put(key, value);
        }
        public Object getObjectExtra(String key) { return extras.get(key); }
    }
}
'''

XPOSED_REPLACEMENT_JAVA = r'''package de.robv.android.xposed;

public abstract class XC_MethodReplacement extends XC_MethodHook {
    protected abstract Object replaceHookedMethod(MethodHookParam param) throws Throwable;

    @Override
    protected final void beforeHookedMethod(MethodHookParam param) throws Throwable {
        param.setResult(replaceHookedMethod(param));
    }

    @Override
    protected final void afterHookedMethod(MethodHookParam param) {}
}
'''

XPOSED_ENTRY_JAVA = r'''package de.robv.android.xposed;

import de.robv.android.xposed.callbacks.XC_LoadPackage;

public interface IXposedHookLoadPackage {
    void handleLoadPackage(XC_LoadPackage.LoadPackageParam lpparam) throws Throwable;
}
'''

XPOSED_LOAD_JAVA = r'''package de.robv.android.xposed.callbacks;

public final class XC_LoadPackage {
    public static final class LoadPackageParam {
        public String packageName;
        public String processName;
        public ClassLoader classLoader;
        public boolean isFirstApplication;
    }

    private XC_LoadPackage() {}
}
'''

XPOSED_BRIDGE_JAVA = r'''package de.robv.android.xposed;

import android.util.Log;

public final class XposedBridge {
    private static final String TAG = "ChatNotifyXposedCompat";

    public static void log(String text) {
        Log.i(TAG, text == null ? "null" : text);
    }

    public static void log(Throwable throwable) {
        Log.e(TAG, "hook error", throwable);
    }

    private XposedBridge() {}
}
'''

XPOSED_HELPERS_JAVA = r'''package de.robv.android.xposed;

import com.chatnotify.compat.CompatRuntime;
import java.lang.reflect.Constructor;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Set;

public final class XposedHelpers {
    public static Class<?> findClass(String className, ClassLoader loader) {
        try {
            return Class.forName(className, false, loader);
        } catch (Throwable ignored) {
            try {
                return Class.forName(className);
            } catch (Throwable missing) {
                throw new NoClassDefFoundError(className);
            }
        }
    }

    public static Set<Object> findAndHookMethod(
            String className, ClassLoader loader, String methodName, Object... parameterTypesAndCallback) {
        return findAndHookMethod(findClass(className, loader), methodName, parameterTypesAndCallback);
    }

    public static Set<Object> findAndHookMethod(
            Class<?> clazz, String methodName, Object... parameterTypesAndCallback) {
        XC_MethodHook callback = callback(parameterTypesAndCallback);
        Class<?>[] types = parameterTypes(parameterTypesAndCallback);
        Method method = findMethod(clazz, methodName, types);
        if (method == null) throw new NoSuchMethodError(clazz.getName() + "#" + methodName);
        CompatRuntime.hook(method, callback);
        return Collections.emptySet();
    }

    public static Set<Object> findAndHookConstructor(
            Class<?> clazz, Object... parameterTypesAndCallback) {
        XC_MethodHook callback = callback(parameterTypesAndCallback);
        Class<?>[] types = parameterTypes(parameterTypesAndCallback);
        try {
            Constructor<?> constructor = clazz.getDeclaredConstructor(types);
            constructor.setAccessible(true);
            CompatRuntime.hook(constructor, callback);
        } catch (NoSuchMethodException error) {
            throw new NoSuchMethodError(clazz.getName() + ".<init>");
        }
        return Collections.emptySet();
    }

    private static Method findMethod(Class<?> clazz, String name, Class<?>[] types) {
        List<Class<?>> hierarchy = new ArrayList<>();
        Class<?> current = clazz;
        while (current != null) {
            hierarchy.add(current);
            current = current.getSuperclass();
        }
        for (Class<?> type : hierarchy) {
            for (Method method : type.getDeclaredMethods()) {
                if (method.getName().equals(name) && Arrays.equals(method.getParameterTypes(), types)) {
                    method.setAccessible(true);
                    return method;
                }
            }
        }
        return null;
    }

    private static XC_MethodHook callback(Object[] values) {
        if (values.length == 0 || !(values[values.length - 1] instanceof XC_MethodHook)) {
            throw new IllegalArgumentException("missing XC_MethodHook");
        }
        return (XC_MethodHook) values[values.length - 1];
    }

    private static Class<?>[] parameterTypes(Object[] values) {
        Class<?>[] types = new Class<?>[values.length - 1];
        for (int i = 0; i < types.length; i++) {
            if (!(values[i] instanceof Class)) {
                throw new IllegalArgumentException("parameter type must be Class");
            }
            types[i] = (Class<?>) values[i];
        }
        return types;
    }

    private XposedHelpers() {}
}
'''

XPOSED_ADAPTER_JAVA = r'''package com.chatnotify.compat;

import com.liquidglass.chatnotify.plugin.ChatNotifyPlugin;
import com.liquidglass.chatnotify.plugin.PluginContext;
import de.robv.android.xposed.IXposedHookLoadPackage;
import de.robv.android.xposed.callbacks.XC_LoadPackage;
import de.robv.android.xposed.XposedBridge;

public final class XposedPluginAdapter implements ChatNotifyPlugin {
    @Override
    public void onPackageReady(PluginContext context) {
        CompatRuntime.install(context);
        try {
            Class<?> type = Class.forName("__HOOK_CLASS__", true, getClass().getClassLoader());
            Object instance = type.getDeclaredConstructor().newInstance();
            if (instance instanceof IXposedHookLoadPackage) {
                XC_LoadPackage.LoadPackageParam param = new XC_LoadPackage.LoadPackageParam();
                param.packageName = context.packageName();
                param.processName = processName(context.packageName());
                param.classLoader = context.targetClassLoader();
                param.isFirstApplication = true;
                ((IXposedHookLoadPackage) instance).handleLoadPackage(param);
            }
        } catch (Throwable error) {
            XposedBridge.log(error);
        }
    }

    private static String processName(String fallback) {
        try {
            Object name = Class.forName("android.app.Application").getMethod("getProcessName").invoke(null);
            if (name != null && name.toString().length() > 0) return name.toString();
        } catch (Throwable ignored) {
        }
        return fallback;
    }
}
'''


def build_source_package(raw_bytes: bytes) -> tuple[dict[str, Any], bytes]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile as exc:
        raise PublishError("上传内容不是有效的源码 zip") from exc
    with archive:
        names = [
            name for name in archive.namelist()
            if name and not name.endswith("/") and not name.startswith("__MACOSX/")
        ]
        if not any(name.lower().endswith(".java") for name in names):
            if any(name.lower().endswith(".kt") for name in names):
                raise PublishError("源码包目前只支持 Java 源码；Kotlin 项目请先构建成 APK 再上传")
            raise PublishError("源码包里没有找到 Java 源码文件")
        java_bytes = {
            name: archive.read(name)
            for name in names
            if name.lower().endswith(".java")
            and not name.startswith(("build/", "app/build/"))
            and "/de/robv/android/xposed/" not in "/" + name
            and "/com/chatnotify/compat/" not in "/" + name
        }
        if not java_bytes:
            raise PublishError("源码包里没有可用于构建的 Java 源码文件")
        meta_info = read_source_metadata(archive, names, {
            name: data.decode("utf-8", "replace") for name, data in java_bytes.items()
        })
    native_plugin = any("ChatNotifyPlugin" in data.decode("utf-8", "replace") for data in java_bytes.values())
    xposed_entry = str(meta_info.get("xposedEntry") or "").strip()
    if not native_plugin and not xposed_entry:
        raise PublishError("源码里没有找到 ChatNotifyPlugin 或 IXposedHookLoadPackage 入口，无法构建模块")

    android_jar = find_android_jar()
    javac = find_build_tool("javac", "构建源码包")
    d8 = find_build_tool("d8", "构建源码包")
    with tempfile.TemporaryDirectory(prefix="chatnotify-src-") as temp:
        root = Path(temp)
        api_source = root / "api-source"
        api_classes = root / "api-classes"
        api_source.mkdir()
        api_classes.mkdir()
        api_files = []
        for name, content in PLUGIN_API_SOURCES.items():
            path = api_source / "com/liquidglass/chatnotify/plugin" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            api_files.append(str(path))
        run_build_command([
            javac, "-encoding", "UTF-8", "-source", "8", "-target", "8",
            "-bootclasspath", android_jar, "-classpath", android_jar,
            "-d", str(api_classes), *api_files,
        ], "编译宿主接口定义")
        api_jar = root / "chatnotify-api.jar"
        with zipfile.ZipFile(api_jar, "w") as jar:
            for path in sorted(api_classes.rglob("*.class")):
                jar.write(path, path.relative_to(api_classes).as_posix())

        sources = root / "sources"
        for name, data in java_bytes.items():
            rel = Path(name)
            target = sources.joinpath(*[part for part in rel.parts if part not in ("", ".", "..")])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        if not native_plugin:
            compat_files = {
                "com/chatnotify/compat/CompatRuntime.java": COMPAT_RUNTIME_JAVA,
                "com/chatnotify/compat/XposedPluginAdapter.java": XPOSED_ADAPTER_JAVA.replace("__HOOK_CLASS__", xposed_entry),
                "de/robv/android/xposed/XC_MethodHook.java": XPOSED_HOOK_JAVA,
                "de/robv/android/xposed/XC_MethodReplacement.java": XPOSED_REPLACEMENT_JAVA,
                "de/robv/android/xposed/IXposedHookLoadPackage.java": XPOSED_ENTRY_JAVA,
                "de/robv/android/xposed/callbacks/XC_LoadPackage.java": XPOSED_LOAD_JAVA,
                "de/robv/android/xposed/XposedBridge.java": XPOSED_BRIDGE_JAVA,
                "de/robv/android/xposed/XposedHelpers.java": XPOSED_HELPERS_JAVA,
            }
            for relative, content in compat_files.items():
                path = sources / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")

        classes_dir = root / "classes"
        classes_dir.mkdir()
        java_files = sorted(str(path) for path in sources.rglob("*.java"))
        run_build_command([
            javac, "-encoding", "UTF-8", "-source", "8", "-target", "8",
            "-bootclasspath", android_jar, "-classpath", f"{android_jar}:{api_jar}",
            "-d", str(classes_dir), *java_files,
        ], "编译源码包")
        classes_jar = root / "classes.jar"
        with zipfile.ZipFile(classes_jar, "w") as jar:
            for path in sorted(classes_dir.rglob("*.class")):
                jar.write(path, path.relative_to(classes_dir).as_posix())
        dex_dir = root / "dex"
        dex_dir.mkdir()
        run_build_command([
            d8, "--min-api", "29", "--lib", android_jar, "--lib", str(api_jar),
            "--output", str(dex_dir), str(classes_jar),
        ], "转换 DEX")
        dex_path = dex_dir / "classes.dex"
        if not dex_path.is_file():
            raise PublishError("源码构建没有生成 classes.dex")
        dex = dex_path.read_bytes()

    if native_plugin:
        entry = choose_plugin_entry(detect_plugin_entries(dex))
        if not entry:
            raise PublishError("源码编译成功，但没有找到实现 ChatNotifyPlugin 的入口类")
    else:
        entry = "com.chatnotify.compat.XposedPluginAdapter"
    package = str(meta_info.get("package") or "").strip()
    module_id = sanitize_module_id(package)
    name = str(meta_info.get("label") or "").strip() or package or module_id
    description = str(meta_info.get("description") or "").strip()
    meta = {
        "id": module_id,
        "name": name[:100],
        "version": str(meta_info.get("version") or "1.0.0")[:64],
        "versionCode": int(meta_info.get("versionCode") or 1),
        "entry": entry,
        "summary": (description or name)[:2000],
        "description": (description or name)[:20000],
        "scope": meta_info.get("scope") or [],
        "author": "",
        "authorLinks": [],
        "systems": [],
        "devices": [],
        "scopeVersions": [],
    }
    meta_bytes = (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    parsed_meta, parsed_dex = parse_module_files(meta_bytes, dex)
    parsed_meta["_permissions"] = meta_info.get("permissions") or []
    parsed_meta["_source_text"] = "\n".join(
        data.decode("utf-8", "replace") for data in java_bytes.values()
    )[:4_000_000]
    return parsed_meta, parsed_dex

def parse_upload(raw_bytes: bytes) -> tuple[dict[str, Any], bytes]:
    if not raw_bytes or len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise PublishError("上传文件为空或超过 80MB 上限")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile:
        raise PublishError("上传内容不是有效的 APK 或 zip 文件")
    with archive:
        names = [
            info.filename for info in archive.infolist()
            if not info.is_dir() and not info.filename.startswith("__MACOSX/")
        ]
        if "AndroidManifest.xml" in names:
            return apk_to_package(raw_bytes)
        if "module.json" in names and "classes.dex" in names:
            return load_package(raw_bytes)
        nested = []
        for name in names:
            if name == "module.json" or name.endswith("/module.json"):
                prefix = name[:-len("module.json")]
                dex_name = prefix + "classes.dex"
                if dex_name in names:
                    nested.append((name, dex_name))
        if len(nested) == 1:
            meta_bytes = archive.read(nested[0][0])
            dex = archive.read(nested[0][1])
            return parse_module_files(meta_bytes, dex)
        if len(nested) > 1:
            raise PublishError("zip 里有多个模块包，请只保留一个")
        apks = [name for name in names if name.lower().endswith(".apk")]
        if len(apks) == 1:
            return apk_to_package(archive.read(apks[0]))
        if len(apks) > 1:
            raise PublishError("zip 里有多个 APK，请只保留一个")
        if any(name.lower().endswith((".java", ".kt")) for name in names) and any(
            name == "AndroidManifest.xml" or name.endswith("/AndroidManifest.xml")
            for name in names
        ):
            return build_source_package(raw_bytes)
        raise PublishError("上传的 zip 里没有 APK、module.json + classes.dex，也没有可构建的 Android 源码工程")


def validate_meta(meta: dict[str, Any]) -> None:
    module_id = meta.get("id")
    if not isinstance(module_id, str) or not ID_RE.fullmatch(module_id):
        raise PublishError("module.json 的 id 只能包含字母、数字、下划线和短横线，且长度不超过 48")
    for key, limit in (("name", 100), ("summary", 2000), ("description", 20000), ("author", 100), ("version", 64)):
        value = meta.get(key, "")
        if value is not None and not isinstance(value, str):
            raise PublishError(f"module.json 的 {key} 必须是字符串")
        if isinstance(value, str) and len(value) > limit:
            raise PublishError(f"module.json 的 {key} 超过 {limit} 字符上限")
    if not str(meta.get("name") or "").strip():
        raise PublishError("module.json 缺少模块名称 name")
    if not str(meta.get("version") or "").strip():
        raise PublishError("module.json 缺少版本号 version")
    version_code = meta.get("versionCode")
    if isinstance(version_code, bool) or not isinstance(version_code, int) or not (1 <= version_code <= 2_000_000_000):
        raise PublishError("module.json 的 versionCode 必须是正整数")
    entry = meta.get("entry")
    if not isinstance(entry, str) or not ENTRY_RE.fullmatch(entry):
        raise PublishError("module.json 的 entry 入口类名不合法")
    scope = meta.get("scope", [])
    if not isinstance(scope, list) or any(not isinstance(item, str) or not item.strip() for item in scope):
        raise PublishError("module.json 的 scope 必须是字符串数组")
    if "scopeNames" in meta and not isinstance(meta["scopeNames"], dict):
        raise PublishError("module.json 的 scopeNames 必须是对象")
    if "settings" in meta and not isinstance(meta["settings"], list):
        raise PublishError("module.json 的 settings 必须是数组")
    if "pages" in meta and not isinstance(meta["pages"], list):
        raise PublishError("module.json 的 pages 必须是数组")
    for key in ("systems", "devices", "scopeVersions"):
        if key in meta:
            values = meta.get(key)
            if not isinstance(values, list) or any(not isinstance(item, str) or not item.strip() for item in values):
                raise PublishError(f"module.json 的 {key} 必须是字符串数组")
    if "authorLinks" in meta:
        links = meta.get("authorLinks")
        if not isinstance(links, list) or any(
            not isinstance(item, dict)
            or not str(item.get("platform") or "").strip()
            or not str(item.get("url") or "").strip().lower().startswith(("http://", "https://"))
            for item in links
        ):
            raise PublishError("module.json 的 authorLinks 格式不正确")
    if "uploader" in meta:
        uploader = meta.get("uploader")
        if not isinstance(uploader, str) or len(uploader) > 100:
            raise PublishError("module.json 的 uploader 必须是不超过 100 字的字符串")


def public_meta(meta: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in meta.items() if not str(key).startswith("_")}


def build_canonical_package(meta: dict[str, Any], dex: bytes) -> bytes:
    buf = io.BytesIO()
    meta_bytes = (json.dumps(public_meta(meta), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("module.json", meta_bytes)
        archive.writestr("classes.dex", dex)
    return buf.getvalue()


def fetch_index() -> dict[str, Any]:
    response = requests.get(
        f"{RAW_BASE}/modules.json",
        params={"t": int(time.time() * 1000)},
        headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
        timeout=45,
    )
    if response.status_code != 200:
        raise PublishError(f"读取测试版模块索引失败（HTTP {response.status_code}）")
    try:
        index = response.json()
    except ValueError as exc:
        raise PublishError("线上模块索引不是有效 JSON") from exc
    if not isinstance(index, dict) or not isinstance(index.get("modules"), list):
        raise PublishError("线上模块索引结构无效")
    return index


def gitee_request(method: str, path: str, *, params: dict[str, Any] | None = None, payload: dict[str, Any] | None = None) -> requests.Response:
    if not GITEE_TOKEN:
        raise PublishError("服务端未配置 GITEE_TOKEN，无法发布到模块仓库")
    request_params = {"access_token": GITEE_TOKEN}
    if params:
        request_params.update(params)
    response = requests.request(
        method,
        f"{GITEE_API}/repos/{GITEE_REPO}/{path.lstrip('/')}",
        params=request_params,
        json=payload,
        timeout=60,
    )
    return response


def get_file_sha(path: str) -> str | None:
    response = gitee_request("GET", f"contents/{quote(path, safe='')}", params={"ref": GITEE_BRANCH})
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise publish_api_error("读取仓库文件", response)
    data = response.json()
    if isinstance(data, list):
        if not data:
            return None
        raise PublishError(f"仓库路径不是文件：{path}")
    return data.get("sha")


def publish_api_error(action: str, response: requests.Response) -> PublishError:
    message = ""
    try:
        data = response.json()
        if isinstance(data, dict):
            message = data.get("message") or data.get("error") or ""
    except ValueError:
        message = response.text[:200]
    return PublishError(f"{action}失败（HTTP {response.status_code}）{': ' + str(message) if message else ''}")


def put_file(path: str, content: bytes, message: str) -> None:
    sha = get_file_sha(path)
    payload: dict[str, Any] = {
        "content": base64.b64encode(content).decode("ascii"),
        "message": message,
        "branch": GITEE_BRANCH,
    }
    if sha:
        payload["sha"] = sha
        response = gitee_request("PUT", f"contents/{quote(path, safe='')}", payload=payload)
    else:
        response = gitee_request("POST", f"contents/{quote(path, safe='')}", payload=payload)
    if response.status_code not in (200, 201):
        raise publish_api_error(f"写入 {path} ", response)


def verify_online(module_id: str, version_code: int, zip_bytes: bytes) -> None:
    expected_md5 = hashlib.md5(zip_bytes).hexdigest()
    last_error = "线上文件尚未刷新"
    for attempt in range(8):
        try:
            index_response = requests.get(
                f"{RAW_BASE}/modules.json",
                params={"t": int(time.time() * 1000) + attempt},
                headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
                timeout=45,
            )
            if index_response.status_code == 200:
                items = index_response.json().get("modules", [])
                found = next((item for item in items if item.get("id") == module_id), None)
                if found and found.get("versionCode") == version_code and found.get("md5") == expected_md5:
                    zip_response = requests.get(
                        f"{DOWNLOAD_BASE}/{module_id}.zip",
                        params={"t": int(time.time() * 1000) + attempt},
                        timeout=60,
                    )
                    if zip_response.status_code == 200 and hashlib.md5(zip_response.content).hexdigest() == expected_md5:
                        return
                    last_error = f"模块包回读校验失败（HTTP {zip_response.status_code}）"
                else:
                    last_error = "线上索引尚未更新到新版本"
            else:
                last_error = f"线上索引回读失败（HTTP {index_response.status_code}）"
        except (requests.RequestException, ValueError) as exc:
            last_error = f"线上回读异常：{exc}"
        time.sleep(min(5 * (attempt + 1), 20))
    raise PublishError(last_error)


def publish(meta: dict[str, Any], dex: bytes, changelog: str) -> dict[str, Any]:
    canonical = build_canonical_package(meta, dex)
    if len(canonical) > MAX_MODULE_BYTES:
        raise PublishError("生成的模块包超过 20MB 上限")
    file_md5 = hashlib.md5(canonical).hexdigest()
    module_id = meta["id"]
    version_code = meta["versionCode"]
    version = meta["version"].strip()
    index = fetch_index()
    modules = index["modules"]
    existing = next((item for item in modules if isinstance(item, dict) and item.get("id") == module_id), None)
    if existing:
        old_code = existing.get("versionCode")
        if isinstance(old_code, int) and version_code <= old_code:
            raise PublishError(
                f"版本号必须高于测试库当前版本（当前 versionCode={old_code}，上传的是 {version_code}）"
            )
    normalized_log = normalize_changelog(changelog)
    if not normalized_log:
        normalized_log = normalize_changelog(str(meta.get("updateLog") or ""))
    if not normalized_log:
        normalized_log = f"1. 发布 {version}"

    clean_meta = public_meta(meta)
    entry = {k: v for k, v in clean_meta.items() if k not in ("size", "md5", "downloadUrl", "updateLog")}
    entry["scope"] = entry.get("scope", [])
    entry["updateLog"] = normalized_log
    entry["size"] = len(canonical)
    entry["md5"] = file_md5
    entry["downloadUrl"] = f"{DOWNLOAD_BASE}/{module_id}.zip"
    if existing:
        entry_index = modules.index(existing)
        modules[entry_index] = entry
    else:
        modules.append(entry)
    index["updatedAt"] = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")

    message = f"自动发布扩展模块 {module_id} {version} ({version_code})"
    put_file(f"source/{module_id}/module.json", (json.dumps(clean_meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), message)
    put_file(f"source/{module_id}/classes.dex", dex, message)
    put_file(f"modules/{module_id}.zip", canonical, message)
    put_file("modules.json", (json.dumps(index, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), message)
    verify_online(module_id, version_code, canonical)
    return {
        "id": module_id,
        "name": meta["name"],
        "version": version,
        "versionCode": version_code,
        "size": len(canonical),
        "md5": file_md5,
        "downloadUrl": entry["downloadUrl"],
    }


SENSITIVE_PERMISSIONS: dict[str, tuple[str, str]] = {
    "READ_SMS": ("高", "读取短信"),
    "RECEIVE_SMS": ("高", "接收短信"),
    "SEND_SMS": ("高", "发送短信"),
    "READ_CALL_LOG": ("高", "读取通话记录"),
    "WRITE_CALL_LOG": ("高", "写入通话记录"),
    "PROCESS_OUTGOING_CALLS": ("高", "监听呼出电话"),
    "READ_CONTACTS": ("高", "读取联系人"),
    "WRITE_CONTACTS": ("高", "修改联系人"),
    "CAMERA": ("高", "使用相机"),
    "RECORD_AUDIO": ("高", "录音"),
    "ACCESS_FINE_LOCATION": ("高", "精确定位"),
    "ACCESS_BACKGROUND_LOCATION": ("高", "后台定位"),
    "ACCESS_COARSE_LOCATION": ("中", "粗略定位"),
    "READ_PHONE_STATE": ("高", "读取手机状态和设备标识"),
    "READ_PHONE_NUMBERS": ("高", "读取本机号码"),
    "BIND_ACCESSIBILITY_SERVICE": ("高", "无障碍服务"),
    "BIND_DEVICE_ADMIN": ("高", "设备管理器"),
    "MANAGE_EXTERNAL_STORAGE": ("高", "管理所有文件"),
    "REQUEST_INSTALL_PACKAGES": ("高", "安装应用"),
    "SYSTEM_ALERT_WINDOW": ("中", "悬浮窗"),
    "QUERY_ALL_PACKAGES": ("中", "查询所有应用"),
    "INTERNET": ("中", "网络访问"),
    "WRITE_EXTERNAL_STORAGE": ("中", "写入外部存储"),
    "READ_EXTERNAL_STORAGE": ("中", "读取外部存储"),
    "READ_MEDIA_IMAGES": ("中", "读取图片"),
    "READ_MEDIA_VIDEO": ("中", "读取视频"),
    "READ_MEDIA_AUDIO": ("中", "读取音频"),
    "POST_NOTIFICATIONS": ("低", "发送通知"),
    "ACCESS_NETWORK_STATE": ("低", "读取网络状态"),
}

SECURITY_PATTERN_GROUPS: list[tuple[str, str, list[tuple[str, str]]]] = [
    ("高", "动态加载代码", [
        (r"DexClassLoader", "DexClassLoader"),
        (r"InMemoryDexClassLoader", "InMemoryDexClassLoader"),
        (r"BaseDexClassLoader", "BaseDexClassLoader"),
        (r"dalvik/system/DexFile", "DexFile"),
        (r"loadDex", "loadDex"),
    ]),
    ("高", "执行系统命令", [
        (r"ProcessBuilder", "ProcessBuilder"),
        (r"Runtime\.getRuntime", "Runtime.getRuntime"),
        (r"getRuntime\s*\(\s*\)\s*\.\s*exec", "Runtime.exec"),
        (r"Runtime\.exec", "Runtime.exec"),
        (r"Ljava/lang/Runtime;", "Runtime"),
    ]),
    ("高", "短信或设备标识操作", [
        (r"SmsManager", "SmsManager"),
        (r"sendTextMessage", "sendTextMessage"),
        (r"TelephonyManager", "TelephonyManager"),
        (r"getDeviceId", "getDeviceId"),
        (r"getImei", "getImei"),
        (r"getSubscriberId", "getSubscriberId"),
    ]),
    ("高", "无障碍或设备管理", [
        (r"AccessibilityService", "AccessibilityService"),
        (r"DevicePolicyManager", "DevicePolicyManager"),
        (r"BIND_ACCESSIBILITY_SERVICE", "BIND_ACCESSIBILITY_SERVICE"),
        (r"BIND_DEVICE_ADMIN", "BIND_DEVICE_ADMIN"),
    ]),
    ("中", "网络请求", [
        (r"HttpURLConnection", "HttpURLConnection"),
        (r"URLConnection", "URLConnection"),
        (r"openConnection\s*\(", "openConnection"),
        (r"java\.net\.Socket", "java.net.Socket"),
        (r"java/net/Socket", "java.net.Socket"),
        (r"okhttp", "OkHttp"),
        (r"Retrofit", "Retrofit"),
        (r"WebSocket", "WebSocket"),
        (r"https?://", "URL"),
    ]),
    ("中", "文件读写", [
        (r"FileInputStream", "FileInputStream"),
        (r"FileOutputStream", "FileOutputStream"),
        (r"RandomAccessFile", "RandomAccessFile"),
        (r"openFileOutput", "openFileOutput"),
        (r"openFileInput", "openFileInput"),
        (r"getExternalStorageDirectory", "getExternalStorageDirectory"),
        (r"java/io/FileInputStream", "FileInputStream"),
        (r"java/io/FileOutputStream", "FileOutputStream"),
    ]),
    ("中", "剪贴板、定位、相机或录音", [
        (r"ClipboardManager", "ClipboardManager"),
        (r"getPrimaryClip", "getPrimaryClip"),
        (r"LocationManager", "LocationManager"),
        (r"getLastKnownLocation", "getLastKnownLocation"),
        (r"MediaRecorder", "MediaRecorder"),
        (r"Camera\.open", "Camera.open"),
        (r"AudioRecord", "AudioRecord"),
    ]),
    ("低", "反射调用（Xposed 模块常见）", [
        (r"Class\.forName", "Class.forName"),
        (r"getDeclaredMethod", "getDeclaredMethod"),
        (r"getDeclaredField", "getDeclaredField"),
        (r"setAccessible", "setAccessible"),
        (r"java/lang/reflect/Method", "reflect.Method"),
        (r"java/lang/reflect/Field", "reflect.Field"),
        (r"java/lang/reflect/Constructor", "reflect.Constructor"),
    ]),
    ("低", "加载本地库", [
        (r"System\.loadLibrary", "System.loadLibrary"),
        (r"loadLibrary\s*\(", "loadLibrary"),
        (r"System\.load\s*\(", "System.load"),
    ]),
    ("低", "编码或动态代理", [
        (r"Base64\.decode", "Base64.decode"),
        (r"Base64\.encode", "Base64.encode"),
        (r"java/lang/reflect/Proxy", "Proxy"),
    ]),
]

URL_PATTERN = re.compile(r"https?://[^\s\"'<>)]+", re.I)
IGNORED_URL_HOSTS = ("schemas.android.com", "www.w3.org", "w3.org", "apache.org", "java.sun.com")

VIRUSTOTAL_API = "https://www.virustotal.com/api/v3"
APPROVAL_LABEL = "通过"
REVIEW_MARKER = "<!-- chatnotify-review -->"


def dex_string_pool(data: bytes) -> list[str]:
    try:
        if len(data) < 112 or not data.startswith(b"dex\n"):
            return []
        string_ids_size, string_ids_off = struct.unpack_from("<II", data, 56)
        values: list[str] = []
        for index in range(min(string_ids_size, 300_000)):
            entry_off = string_ids_off + index * 4
            if entry_off + 4 > len(data):
                break
            string_off = struct.unpack_from("<I", data, entry_off)[0]
            if string_off >= len(data):
                continue
            cursor = string_off
            while cursor < len(data) and data[cursor] & 0x80:
                cursor += 1
            cursor += 1
            end = data.find(b"\x00", cursor)
            if end < 0:
                end = min(len(data), cursor + 256)
            if end - cursor > 2000:
                continue
            values.append(data[cursor:end].decode("utf-8", "replace"))
        return values
    except (struct.error, IndexError):
        return []


def permission_findings_for(permissions: list[str]) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    seen: set[str] = set()
    for permission in permissions:
        name = str(permission).strip()
        if not name or name in seen:
            continue
        seen.add(name)
        short = name.rsplit(".", 1)[-1]
        info = SENSITIVE_PERMISSIONS.get(short)
        if info:
            findings.append({"permission": name, "short": short, "level": info[0], "reason": info[1]})
    return findings


def scan_security(meta: dict[str, Any], dex: bytes) -> dict[str, Any]:
    raw_permissions = [str(item) for item in (meta.get("_permissions") or []) if isinstance(item, str) and item.strip()]
    source_text = str(meta.get("_source_text") or "")
    permissions = list(dict.fromkeys(raw_permissions))
    if source_text.strip():
        scan_text = source_text
        scanned_from = "Java 源码"
    else:
        strings = dex_string_pool(dex)
        scan_text = "\n".join(strings)
        scanned_from = "DEX 字符串"
        for value in strings:
            if value.startswith("android.permission.") and value not in permissions:
                permissions.append(value)
    findings: list[dict[str, Any]] = []
    for level, category, patterns in SECURITY_PATTERN_GROUPS:
        total = 0
        examples: list[str] = []
        for pattern, label in patterns:
            count = len(re.findall(pattern, scan_text, re.I))
            if count:
                total += count
                if label not in examples:
                    examples.append(label)
        if total:
            findings.append({
                "level": level,
                "category": category,
                "count": total,
                "examples": examples[:5],
            })
    permission_findings = permission_findings_for(permissions)
    urls: list[str] = []
    for line in scan_text.splitlines() if "\n" in scan_text and len(scan_text) < 200_000 else [scan_text]:
        for match in URL_PATTERN.finditer(line):
            url = match.group(0).rstrip(".,;，。；")
            if any(host in url.lower() for host in IGNORED_URL_HOSTS):
                continue
            if url not in urls:
                urls.append(url[:300])
            if len(urls) >= 10:
                break
        if len(urls) >= 10:
            break
    levels = [item["level"] for item in findings] + [item["level"] for item in permission_findings]
    if "高" in levels:
        risk_level = "高"
    elif "中" in levels:
        risk_level = "中"
    elif "低" in levels:
        risk_level = "低"
    else:
        risk_level = "未发现明显可疑项"
    return {
        "riskLevel": risk_level,
        "scannedFrom": scanned_from,
        "findings": findings,
        "permissions": permission_findings,
        "urls": urls,
    }


def format_security_report(report: dict[str, Any]) -> str:
    lines = [f"- 风险等级：**{report.get('riskLevel', '未知')}**（扫描来源：{report.get('scannedFrom', '未知')}）"]
    findings = report.get("findings") or []
    if findings:
        for item in findings:
            examples = "、".join(str(value) for value in (item.get("examples") or [])[:4])
            lines.append(f"- 【{item.get('level')}】{item.get('category')}：命中 {item.get('count')} 次（{examples}）")
    else:
        lines.append("- 危险 API 关键词：未命中")
    permissions = report.get("permissions") or []
    if permissions:
        lines.append("- 敏感权限：")
        for item in permissions[:15]:
            lines.append(f"  - 【{item.get('level')}】{item.get('short')}：{item.get('reason')}")
    else:
        lines.append("- 敏感权限：未声明")
    urls = report.get("urls") or []
    if urls:
        lines.append("- 代码中出现的链接：")
        for url in urls[:8]:
            lines.append(f"  - `{url}`")
    lines.append("- 说明：静态检测基于源码/DEX 字符串关键词与 Manifest 权限，不能替代完整安全审计。")
    return "\n".join(lines)


def vt_error_message(response: requests.Response) -> str:
    try:
        data = response.json()
        error = data.get("error") if isinstance(data, dict) else None
        if isinstance(error, dict):
            return str(error.get("message") or error.get("code") or "")
        if isinstance(error, str):
            return error
    except ValueError:
        pass
    return response.text[:160]


def _vt_request(method: str, url: str, api_key: str, *, timeout: int = 60, **kwargs: Any) -> requests.Response:
    headers = {"x-apikey": api_key, "User-Agent": "ChatNotify-Module-Intake"}
    for _ in range(4):
        try:
            response = requests.request(method, url, headers=headers, timeout=timeout, **kwargs)
        except requests.RequestException as exc:
            raise PublishError(f"VirusTotal 请求失败：{exc}") from exc
        if response.status_code == 429:
            try:
                wait = int(response.headers.get("Retry-After", "60"))
            except ValueError:
                wait = 60
            time.sleep(min(max(wait, 5), 90))
            continue
        return response
    raise PublishError("VirusTotal 请求过于频繁，请稍后重试")


def _vt_summarize(sha256: str, stats: Any, results: Any) -> dict[str, Any]:
    clean_stats: dict[str, int] = {}
    if isinstance(stats, dict):
        for key, value in stats.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                clean_stats[str(key)] = int(value)
    malicious_engines: list[str] = []
    suspicious_engines: list[str] = []
    if isinstance(results, dict):
        for engine, info in results.items():
            if not isinstance(info, dict):
                continue
            category = str(info.get("category") or "")
            result = str(info.get("result") or "")
            if category == "malicious":
                malicious_engines.append(f"{engine}: {result or 'malicious'}")
            elif category == "suspicious":
                suspicious_engines.append(f"{engine}: {result or 'suspicious'}")
    return {
        "sha256": sha256,
        "stats": clean_stats,
        "total": sum(clean_stats.values()),
        "malicious": clean_stats.get("malicious", 0),
        "suspicious": clean_stats.get("suspicious", 0),
        "maliciousEngines": malicious_engines[:10],
        "suspiciousEngines": suspicious_engines[:10],
        "link": f"https://www.virustotal.com/gui/file/{sha256}",
    }


def _vt_lookup(sha256: str, api_key: str) -> dict[str, Any] | None:
    response = _vt_request("GET", f"{VIRUSTOTAL_API}/files/{sha256}", api_key)
    if response.status_code in (401, 403):
        raise PublishError("VirusTotal API Key 无效或没有权限，请检查 VIRUSTOTAL_API_KEY")
    if response.status_code == 200:
        try:
            data = response.json().get("data", {})
        except ValueError:
            data = {}
        attrs = data.get("attributes", {}) if isinstance(data, dict) else {}
        if isinstance(attrs, dict) and isinstance(attrs.get("last_analysis_stats"), dict):
            return _vt_summarize(sha256, attrs.get("last_analysis_stats"), attrs.get("last_analysis_results"))
    return None


def virustotal_scan(payload: bytes, filename: str) -> dict[str, Any]:
    api_key = os.environ.get("VIRUSTOTAL_API_KEY", "").strip()
    if not api_key:
        raise PublishError("服务端未配置 VIRUSTOTAL_API_KEY，无法进行病毒扫描，已拒绝发布")
    if len(payload) > 32 * 1024 * 1024:
        raise PublishError("模块包超过 VirusTotal 直接上传的 32MB 上限，无法扫描")
    sha256 = hashlib.sha256(payload).hexdigest()
    cached = _vt_lookup(sha256, api_key)
    if cached is not None:
        cached["cached"] = True
        return cached
    response = _vt_request(
        "POST",
        f"{VIRUSTOTAL_API}/files",
        api_key,
        files={"file": (filename, payload)},
        timeout=180,
    )
    if response.status_code in (401, 403):
        raise PublishError("VirusTotal API Key 无效或没有权限，请检查 VIRUSTOTAL_API_KEY")
    if response.status_code >= 400:
        retry = _vt_lookup(sha256, api_key)
        if retry is not None:
            retry["cached"] = True
            return retry
        raise PublishError(f"VirusTotal 上传失败（HTTP {response.status_code}）：{vt_error_message(response)}")
    try:
        analysis_id = str(response.json().get("data", {}).get("id") or "")
    except ValueError:
        analysis_id = ""
    if not analysis_id:
        raise PublishError("VirusTotal 上传后没有返回分析 ID")
    deadline = time.monotonic() + 360
    wait = 15
    while time.monotonic() < deadline:
        time.sleep(min(wait, max(1.0, deadline - time.monotonic())))
        wait = 20
        poll = _vt_request("GET", f"{VIRUSTOTAL_API}/analyses/{quote(analysis_id, safe='')}", api_key)
        if poll.status_code in (401, 403):
            raise PublishError("VirusTotal API Key 无效或没有权限，请检查 VIRUSTOTAL_API_KEY")
        if poll.status_code != 200:
            continue
        try:
            attrs = poll.json().get("data", {}).get("attributes", {})
        except ValueError:
            continue
        status = str(attrs.get("status") or "")
        if status == "completed":
            summary = _vt_summarize(sha256, attrs.get("stats"), attrs.get("results"))
            summary["cached"] = False
            return summary
        if status in ("error", "failed"):
            raise PublishError("VirusTotal 分析失败，请稍后重试")
    fallback = _vt_lookup(sha256, api_key)
    if fallback is not None:
        fallback["cached"] = True
        return fallback
    raise PublishError("VirusTotal 扫描超时，请稍后重新触发")


def format_vt_report(vt: dict[str, Any]) -> str:
    stats = vt.get("stats") or {}
    total = vt.get("total", 0)
    lines = [
        f"- 结果：**{vt.get('malicious', 0)} / {total} 个引擎报毒**，{vt.get('suspicious', 0)} 个可疑",
        f"- SHA-256：`{vt.get('sha256', '')}`",
        f"- 查看详情：{vt.get('link', '')}",
    ]
    if vt.get("maliciousEngines"):
        lines.append("- 报毒引擎：")
        for engine in vt["maliciousEngines"][:8]:
            lines.append(f"  - {engine}")
    if vt.get("suspiciousEngines"):
        lines.append("- 可疑引擎：")
        for engine in vt["suspiciousEngines"][:8]:
            lines.append(f"  - {engine}")
    return "\n".join(lines)


def github_api(
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> requests.Response | None:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not token or not repo:
        return None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        return requests.request(
            method,
            f"https://api.github.com/repos/{repo}/{path.lstrip('/')}",
            headers=headers,
            json=json_body,
            params=params,
            timeout=30,
        )
    except requests.RequestException as exc:
        print(f"GitHub API request failed: {exc}", file=sys.stderr)
        return None


def load_issue_context() -> dict[str, Any]:
    issue_number = os.environ.get("ISSUE_NUMBER", "").strip()
    if issue_number and os.environ.get("GITHUB_TOKEN", "").strip() and os.environ.get("GITHUB_REPOSITORY", "").strip():
        response = github_api("GET", f"issues/{issue_number}")
        if response is not None and response.status_code == 200:
            data = response.json()
            if isinstance(data, dict):
                return data
        if response is not None:
            raise PublishError(f"读取 GitHub Issue 失败（HTTP {response.status_code}）")
    return {
        "body": os.environ.get("ISSUE_BODY", ""),
        "user": {"login": os.environ.get("ISSUE_AUTHOR", "")},
        "labels": [],
    }


def github_comment_approved(issue: dict[str, Any]) -> bool:
    labels = issue.get("labels") or []
    for label in labels:
        if isinstance(label, dict) and str(label.get("name") or "").strip() == APPROVAL_LABEL:
            return True
    if os.environ.get("GITHUB_EVENT_NAME") != "issue_comment":
        return False
    comment_id = os.environ.get("GITHUB_COMMENT_ID", "").strip()
    if not comment_id:
        return False
    response = github_api("GET", f"issues/comments/{comment_id}")
    if response is None or response.status_code != 200:
        return False
    data = response.json()
    if not isinstance(data, dict):
        return False
    association = str(data.get("author_association") or "")
    body = str(data.get("body") or "")
    return association in ("OWNER", "COLLABORATOR", "MEMBER") and bool(
        re.search(r"(?:^|\s)/(?:通过|approve)(?=\s|$)", body)
    )


def ensure_approval_label() -> None:
    encoded = quote(APPROVAL_LABEL, safe="")
    response = github_api("GET", f"labels/{encoded}")
    if response is not None and response.status_code == 404:
        github_api(
            "POST",
            "labels",
            json_body={"name": APPROVAL_LABEL, "color": "0E8A16", "description": "审核通过后发布扩展模块"},
        )


def remove_approval_label() -> None:
    issue = os.environ.get("ISSUE_NUMBER", "").strip()
    if not issue:
        return
    github_api("DELETE", f"issues/{issue}/labels/{quote(APPROVAL_LABEL, safe='')}")


def github_post_review(body: str) -> None:
    issue = os.environ.get("ISSUE_NUMBER", "").strip()
    if not issue or not os.environ.get("GITHUB_TOKEN", "").strip() or not os.environ.get("GITHUB_REPOSITORY", "").strip():
        return
    full_body = f"{REVIEW_MARKER}\n{body}"
    existing_id: Any = None
    for page in range(1, 6):
        response = github_api("GET", f"issues/{issue}/comments", params={"per_page": 100, "page": page})
        if response is None or response.status_code != 200:
            break
        items = response.json()
        if not isinstance(items, list):
            break
        for item in items:
            if not isinstance(item, dict):
                continue
            user = item.get("user") if isinstance(item.get("user"), dict) else {}
            if user.get("login") == "github-actions[bot]" and REVIEW_MARKER in str(item.get("body") or ""):
                existing_id = item.get("id")
                break
        if existing_id is not None or len(items) < 100:
            break
    if existing_id is not None:
        response = github_api("PATCH", f"issues/comments/{existing_id}", json_body={"body": full_body})
        if response is not None and response.status_code == 200:
            return
    response = github_api("POST", f"issues/{issue}/comments", json_body={"body": full_body})
    if response is None or response.status_code not in (200, 201):
        print("GitHub review comment failed", file=sys.stderr)


def github_close_issue() -> None:
    issue = os.environ.get("ISSUE_NUMBER", "").strip()
    if not issue:
        return
    github_api(
        "PATCH",
        f"issues/{issue}",
        json_body={"state": "closed", "state_reason": "completed"},
    )


def format_pending_review(meta: dict[str, Any], security: dict[str, Any], vt: dict[str, Any], uploader: str) -> str:
    scope = "、".join(str(item) for item in (meta.get("scope") or [])) or "未填写"
    return (
        "## 模块待审核\n\n"
        f"- 模块：{meta.get('name')}（`{meta.get('id')}`）\n"
        f"- 版本：{meta.get('version')}（{meta.get('versionCode')}）\n"
        f"- 入口：`{meta.get('entry')}`\n"
        f"- 作用域：{scope}\n"
        f"- 上传者：{uploader or '未知'}\n\n"
        "### 病毒扫描（VirusTotal）\n\n"
        f"{format_vt_report(vt)}\n\n"
        "### 危险代码静态检测\n\n"
        f"{format_security_report(security)}\n\n"
        "### 审核发布\n\n"
        f"当前未发布。请仓库管理员确认上面的检测结果后，在本 Issue 回复 `/通过`（或 `/approve`），"
        f"或给本 Issue 添加 `{APPROVAL_LABEL}` 标签，机器人会重新校验并发布到测试版。"
    )


def format_final_success(result: dict[str, Any], security: dict[str, Any], vt: dict[str, Any]) -> str:
    return (
        "## 模块发布成功\n\n"
        f"- 模块：{result['name']}（`{result['id']}`）\n"
        f"- 版本：{result['version']}（{result['versionCode']}）\n"
        f"- 大小：{result['size']} 字节\n"
        f"- MD5：`{result['md5']}`\n"
        f"- 测试版包：{result['downloadUrl']}\n\n"
        "### 安全检测\n\n"
        f"- VirusTotal：{vt.get('malicious', 0)} / {vt.get('total', 0)} 个引擎报毒，{vt.get('suspicious', 0)} 个可疑\n"
        f"- 静态检测风险等级：**{security.get('riskLevel', '未知')}**\n\n"
        "已通过人工审核并回读线上索引和模块包校验通过。回到「对话通知 → 扩展模块 → 测试版」下拉刷新即可看到。"
    )


def github_comment_failure(error: str) -> None:
    body = (
        "## 模块发布失败\n\n"
        f"{error or '未知错误'}\n\n"
        "修正源码、模块包或表单内容后，可编辑本 Issue 重新触发；也可以新建上传 Issue。"
    )
    github_post_review(body)


def main() -> int:
    package_path = os.environ.get("MODULE_PACKAGE_PATH", "")
    try:
        issue_context = load_issue_context()
        issue_body = str(issue_context.get("body") or os.environ.get("ISSUE_BODY", ""))
        author = str((issue_context.get("user") or {}).get("login") or os.environ.get("ISSUE_AUTHOR", ""))
        if author:
            os.environ["ISSUE_AUTHOR"] = author
        changelog = issue_section(issue_body, "更新日志") if issue_body else os.environ.get("MODULE_CHANGELOG", "")
        if package_path:
            meta, dex = parse_upload(Path(package_path).read_bytes())
        else:
            urls = extract_attachment_urls(issue_body)
            if not urls:
                raise PublishError("没有在「模块包」栏找到 GitHub 附件链接，请上传编译好的模块 APK 或 zip 后再提交")
            meta = None
            dex = b""
            last_error = "上传内容不是有效的 APK 或模块包"
            for url in urls:
                try:
                    candidate = download_attachment(url, os.environ.get("GITHUB_TOKEN", ""))
                    candidate_meta, candidate_dex = parse_upload(candidate)
                    meta, dex = candidate_meta, candidate_dex
                    break
                except PublishError as exc:
                    last_error = str(exc)
            if meta is None:
                raise PublishError(last_error)
        apply_form_metadata(meta, issue_body)
        validate_meta(meta)
        security = scan_security(meta, dex)
        canonical = build_canonical_package(meta, dex)
        if os.environ.get("DRY_RUN", "") == "1":
            print(json.dumps({
                "dryRun": True,
                "id": meta["id"],
                "name": meta["name"],
                "version": meta["version"],
                "versionCode": meta["versionCode"],
                "summary": meta.get("summary"),
                "description": meta.get("description"),
                "size": len(canonical),
                "md5": hashlib.md5(canonical).hexdigest(),
                "author": meta.get("author"),
                "authorLinks": meta.get("authorLinks"),
                "systems": meta.get("systems"),
                "devices": meta.get("devices"),
                "scopeVersions": meta.get("scopeVersions"),
                "uploader": meta.get("uploader", ""),
                "security": security,
            }, ensure_ascii=False))
            return 0
        ensure_approval_label()
        vt = virustotal_scan(canonical, f"{meta['id']}.zip")
        if vt.get("malicious", 0) > 0:
            remove_approval_label()
            engines = "、".join(vt.get("maliciousEngines") or [])
            raise PublishError(
                f"VirusTotal 检测到 {vt.get('malicious')} 个引擎报毒，已阻止发布"
                + (f"：{engines}" if engines else "")
            )
        if not github_comment_approved(issue_context):
            github_post_review(format_pending_review(meta, security, vt, author))
            print(json.dumps({
                "pendingReview": True,
                "id": meta["id"],
                "name": meta["name"],
                "version": meta["version"],
                "versionCode": meta["versionCode"],
                "security": security,
                "virustotal": vt,
            }, ensure_ascii=False))
            return 0
        approved = True
        try:
            result = publish(meta, dex, changelog)
        finally:
            if approved:
                remove_approval_label()
        github_post_review(format_final_success(result, security, vt))
        github_close_issue()
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except PublishError as exc:
        github_comment_failure(str(exc))
        print(f"publish failed: {exc}", file=sys.stderr)
        return 1
    except requests.RequestException as exc:
        message = f"网络请求失败：{exc}"
        github_comment_failure(message)
        print(message, file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - workflow must report a clean status to the issue
        message = f"处理模块包时出现异常：{exc}"
        github_comment_failure(message)
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
