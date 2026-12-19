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
    description = ""
    desc_res_id = ""
    queries_indent: int | None = None
    app_indent: int | None = None
    pending_package = False
    for line in tree.splitlines():
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())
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
    return meta, dex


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
        if any(
            name.endswith((".java", ".kt", ".gradle", ".gradle.kts", "AndroidManifest.xml"))
            or name.rsplit("/", 1)[-1] in ("gradlew", "gradlew.bat", "build.sh")
            for name in names
        ):
            raise PublishError("上传的是源码包，不能直接发布。请上传编译好的模块 APK，或把 APK 打进 zip 上传")
        raise PublishError("上传的 zip 里没有 APK，也没有 module.json + classes.dex")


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


def build_canonical_package(meta: dict[str, Any], dex: bytes) -> bytes:
    buf = io.BytesIO()
    meta_bytes = (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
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

    entry = {k: v for k, v in meta.items() if k not in ("size", "md5", "downloadUrl", "updateLog")}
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
    put_file(f"source/{module_id}/module.json", (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), message)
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


def github_comment_and_close(ok: bool, result: dict[str, Any] | None, error: str | None) -> None:
    token = os.environ.get("GITHUB_TOKEN", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    issue = os.environ.get("ISSUE_NUMBER", "")
    if not token or not repo or not issue:
        return
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if ok and result:
        body = (
            "## 模块发布成功\n\n"
            f"- 模块：{result['name']}（`{result['id']}`）\n"
            f"- 版本：{result['version']}（{result['versionCode']}）\n"
            f"- 大小：{result['size']} 字节\n"
            f"- MD5：`{result['md5']}`\n"
            f"- 测试版包：{result['downloadUrl']}\n\n"
            "已回读线上索引和模块包并校验通过。回到「对话通知 → 扩展模块 → 测试版」下拉刷新即可看到。"
        )
    else:
        body = (
            "## 模块发布失败\n\n"
            f"{error or '未知错误'}\n\n"
            "修正模块包或表单内容后，可编辑本 Issue 重新触发；也可以新建上传 Issue。"
        )
    response = requests.post(
        f"https://api.github.com/repos/{repo}/issues/{issue}/comments",
        headers=headers,
        json={"body": body},
        timeout=30,
    )
    if response.status_code not in (200, 201):
        print(f"GitHub comment failed: HTTP {response.status_code}", file=sys.stderr)
        return
    if ok:
        requests.patch(
            f"https://api.github.com/repos/{repo}/issues/{issue}",
            headers=headers,
            json={"state": "closed", "state_reason": "completed"},
            timeout=30,
        )


def main() -> int:
    issue_body = os.environ.get("ISSUE_BODY", "")
    package_path = os.environ.get("MODULE_PACKAGE_PATH", "")
    changelog = issue_section(issue_body, "更新日志") if issue_body else os.environ.get("MODULE_CHANGELOG", "")
    try:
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
                    meta, dex = parse_upload(candidate)
                    break
                except PublishError as exc:
                    last_error = str(exc)
            if meta is None:
                raise PublishError(last_error)
        apply_form_metadata(meta, issue_body)
        validate_meta(meta)
        if os.environ.get("DRY_RUN", "") == "1":
            canonical = build_canonical_package(meta, dex)
            print(json.dumps({
                "dryRun": True,
                "id": meta["id"],
                "name": meta["name"],
                "version": meta["version"],
                "versionCode": meta["versionCode"],
                "size": len(canonical),
                "md5": hashlib.md5(canonical).hexdigest(),
                "author": meta.get("author"),
                "authorLinks": meta.get("authorLinks"),
                "systems": meta.get("systems"),
                "devices": meta.get("devices"),
                "scopeVersions": meta.get("scopeVersions"),
                "uploader": meta.get("uploader", ""),
            }, ensure_ascii=False))
            return 0
        result = publish(meta, dex, changelog)
        github_comment_and_close(True, result, None)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except PublishError as exc:
        github_comment_and_close(False, None, str(exc))
        print(f"publish failed: {exc}", file=sys.stderr)
        return 1
    except requests.RequestException as exc:
        message = f"网络请求失败：{exc}"
        github_comment_and_close(False, None, message)
        print(message, file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - workflow must report a clean status to the issue
        message = f"处理模块包时出现异常：{exc}"
        github_comment_and_close(False, None, message)
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
