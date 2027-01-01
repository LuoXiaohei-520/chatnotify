#!/usr/bin/env python3
"""Validate an uploaded ChatNotify extension module and publish it to the beta repository."""

from __future__ import annotations

import base64
import copy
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
from urllib.parse import quote, unquote, urljoin, urlparse

import requests

import release_signing
import security_utils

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
MODULE_UPDATE_PREFIX = "[模块更新]"
ENTRY_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$.]*$")
SCOPE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+$")
URL_RE = re.compile(r"https?://[^\s<>\"'\)]+")
# 宿主内置的纯按钮工具模块不加载 classes.dex，包内代码字段是加密占位数据，允许非 dex 内容。
UTILITY_TOOL_MODULE_IDS = frozenset({"com-vivo-superx-unlock"})
RETRYABLE_GITEE_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_GITEE_ATTEMPTS = 4
GITEE_WRITE_TIMEOUT = 300
# Gitee contents API 写大文件很慢，超过该大小改走 Git 推送，避免单次写入超时。
GIT_PUSH_THRESHOLD = 64 * 1024
API_FALLBACK_MAX_BYTES = 512 * 1024
GIT_PUSH_ATTEMPTS = 5
GIT_PUSH_TIMEOUT = 180
MAX_UPLOAD_BYTES = 80 * 1024 * 1024
MAX_MODULE_BYTES = 16 * 1024 * 1024
MAX_DEX_BYTES = 12 * 1024 * 1024
MAX_MODULE_JSON_BYTES = 256 * 1024
MAX_META_BYTES = MAX_MODULE_JSON_BYTES
MAX_INDEX_BYTES = 2 * 1024 * 1024
MAX_INDEX_ENTRY_BYTES = 256 * 1024
MAX_SOURCE_ARCHIVE_ENTRIES = 5000
MAX_SOURCE_ENTRY_BYTES = 8 * 1024 * 1024
MAX_SOURCE_TOTAL_BYTES = 64 * 1024 * 1024
RESERVED_SETTING_KEYS = frozenset({"host_enabled"})
SETTING_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
SETTING_TYPES = frozenset({
    "switch", "slider", "choice", "style", "font", "color", "apps", "image", "action", "order",
})
MAX_SETTINGS = 512
MAX_HOT_OFF_KEYS = 32
MAX_HOT_OFF_STRING = 2048


class ZipReadBudget:
    """按单个条目和累计解压量双重限额读取 zip，防止压缩炸弹打满内存/磁盘。"""

    def __init__(self, total_bytes: int = MAX_SOURCE_TOTAL_BYTES, name_map: dict[str, str] | None = None):
        self.remaining = total_bytes
        self.name_map = dict(name_map or {})

    def read(
        self,
        archive: zipfile.ZipFile,
        name: str,
        *,
        max_bytes: int = MAX_SOURCE_ENTRY_BYTES,
        label: str = "源码包文件",
    ) -> bytes:
        info = archive.getinfo(self.name_map.get(name, name))
        if info.is_dir():
            raise PublishError(f"{label}不是文件：{name}")
        declared = info.file_size
        if declared < 0 or declared > max_bytes:
            raise PublishError(f"{label}超过单文件上限：{name}")
        if declared > self.remaining:
            raise PublishError("源码包解压总大小超过上限")
        limit = min(max_bytes, self.remaining)
        chunks: list[bytes] = []
        total = 0
        try:
            with archive.open(info) as stream:
                while True:
                    chunk = stream.read(min(65536, limit - total + 1))
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > limit:
                        if limit < max_bytes:
                            raise PublishError("源码包解压总大小超过上限")
                        raise PublishError(f"{label}超过单文件上限：{name}")
                    chunks.append(chunk)
        except PublishError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise PublishError(f"读取{label}失败：{security_utils.safe_exception_text(exc)}") from exc
        self.remaining -= total
        return b"".join(chunks)
JAVA_PACKAGE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
ALLOWED_META_FIELDS = frozenset({
    "applyHint", "author", "authorLinks", "description", "developers", "devices",
    "entry", "hotOff", "hotToggle", "id", "maintainers", "minHost", "name",
    "openSource", "pages", "permissions", "preview", "scope", "scopeNames",
    "scopeVersions", "settings", "summary", "systems", "updateLog", "uploader",
    "uploaderId", "upstreamUrl", "version", "versionCode",
})
CHATNOTIFY_PLUGIN_DESC = "Lcom/liquidglass/chatnotify/plugin/ChatNotifyPlugin;"
OWNER_LOGIN = "LuoXiaohei-520"
OWNER_ID = "364814996"
MAX_MAINTAINERS = 20
MAX_DEVELOPERS = 10
IDENTITY_KEYS = ("uploader", "uploaderId", "maintainers", "developers")
GITHUB_LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
ATTACHMENT_HOSTS = {
    "user-images.githubusercontent.com",
    "private-user-images.githubusercontent.com",
    "objects.githubusercontent.com",
}
ATTACHMENT_REDIRECT_HOSTS = ATTACHMENT_HOSTS | {
    "raw.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
}
GITEE_SAMPLE_PREFIX = "/LuoXiaohei520/chatnotify-modules-beta/raw/"
GITHUB_REPO_PATH_RE = re.compile(
    r"^/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(?:assets|releases|raw|archive)(?:/|$)"
)


class PublishError(Exception):
    pass


def norm_user_id(value: Any) -> str:
    text = str(value or "").strip()
    return text if text.isdigit() and 0 < len(text) <= 20 else ""


def is_admin_user_id(value: Any) -> bool:
    return norm_user_id(value) == OWNER_ID


def is_utility_tool_module(module_id: Any) -> bool:
    return str(module_id or "").strip() in UTILITY_TOOL_MODULE_IDS


def is_retryable_gitee_status(status_code: int) -> bool:
    return status_code in RETRYABLE_GITEE_STATUSES


def current_actor_id() -> str:
    return norm_user_id(os.environ.get("ACTOR_ID", ""))


def normalize_maintainers(value: Any) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    items = value if isinstance(value, list) else []
    for raw in items:
        if isinstance(raw, dict):
            uid = norm_user_id(raw.get("id"))
            login = str(raw.get("login") or "").strip().lstrip("@")
        else:
            uid = norm_user_id(raw)
            login = ""
        if not uid or uid in seen:
            continue
        seen.add(uid)
        entries.append({"id": uid, "login": login} if login else {"id": uid})
        if len(entries) >= MAX_MAINTAINERS:
            break
    return entries


def normalize_developers(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in value:
        if isinstance(raw, dict):
            uid = norm_user_id(raw.get("id"))
            login = str(raw.get("login") or "").strip().lstrip("@")
        else:
            uid = norm_user_id(raw)
            login = ""
        if not uid or uid in seen:
            continue
        seen.add(uid)
        entries.append({"id": uid, "login": login} if login else {"id": uid})
        if len(entries) >= MAX_DEVELOPERS:
            break
    return entries


def maintainer_ids(item: dict[str, Any]) -> set[str]:
    ids: set[str] = set()
    uploader_id = norm_user_id(item.get("uploaderId"))
    if uploader_id:
        ids.add(uploader_id)
    for raw in normalize_maintainers(item.get("maintainers")):
        ids.add(norm_user_id(raw.get("id")))
    return ids


def developer_ids(item: dict[str, Any]) -> set[str]:
    return {norm_user_id(raw.get("id")) for raw in normalize_developers(item.get("developers"))} - {""}


def update_authorized_ids(item: dict[str, Any]) -> set[str]:
    return maintainer_ids(item) | developer_ids(item)


def github_repo_owner(value: Any) -> str:
    try:
        parsed = urlparse(str(value or "").strip())
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https") or parsed.netloc.lower() not in ("github.com", "www.github.com"):
        return ""
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2:
        return ""
    owner = parts[0]
    repo = parts[1][:-4] if parts[1].endswith(".git") else parts[1]
    return owner if GITHUB_LOGIN_RE.fullmatch(owner) and repo else ""


def github_user_identity(login: str) -> dict[str, str]:
    response = requests.get(
        f"https://api.github.com/users/{quote(login, safe='')}",
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "ChatNotify-Developer-Identity",
            "X-GitHub-Api-Version": "2022-11-28",
            **({"Authorization": f"Bearer {os.environ.get('GITHUB_TOKEN', '').strip()}"} if os.environ.get("GITHUB_TOKEN", "").strip() else {}),
        },
        timeout=30,
    )
    if response.status_code != 200:
        raise PublishError(f"无法解析 GitHub 开发者 @{login} 的身份（HTTP {response.status_code}），请稍后重试")
    data = response.json()
    uid = norm_user_id(data.get("id") if isinstance(data, dict) else "")
    actual_login = str(data.get("login") or login).strip().lstrip("@") if isinstance(data, dict) else login
    if not uid:
        raise PublishError(f"GitHub 开发者 @{login} 缺少有效数字 ID，无法绑定更新权限")
    return {"id": uid, "login": actual_login}


def resolve_github_repo_developers(urls: list[Any]) -> list[dict[str, str]]:
    owners: list[str] = []
    for url in urls:
        owner = github_repo_owner(url)
        if owner and owner.lower() not in {item.lower() for item in owners}:
            owners.append(owner)
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for owner in owners[:MAX_DEVELOPERS]:
        entry = github_user_identity(owner)
        if entry["id"] in seen:
            continue
        seen.add(entry["id"])
        entries.append(entry)
    return entries


def resolve_upstream_developers(upstream_url: Any) -> list[dict[str, str]]:
    return resolve_github_repo_developers([upstream_url]) if upstream_url else []


def identity_from_entry(entry: dict[str, Any]) -> dict[str, Any]:
    identity: dict[str, Any] = {}
    uploader = str(entry.get("uploader") or "").strip()
    if uploader:
        identity["uploader"] = uploader
    uploader_id = norm_user_id(entry.get("uploaderId"))
    if uploader_id:
        identity["uploaderId"] = uploader_id
    maintainers = normalize_maintainers(entry.get("maintainers"))
    if maintainers:
        identity["maintainers"] = maintainers
    developers = normalize_developers(entry.get("developers"))
    if developers:
        identity["developers"] = developers
    return identity


def apply_identity_to_meta(meta: dict[str, Any], entry: dict[str, Any]) -> None:
    for key in IDENTITY_KEYS:
        meta.pop(key, None)
    meta.update(identity_from_entry(entry))


def merge_identity_entries(entries: list[dict[str, Any]], *, resolve_developers: bool = False) -> dict[str, Any]:
    """合并多个已验签索引条目的不可变身份；只信任索引里的 uploaderId 与 developers[].id。"""
    uploader = ""
    uploader_id = ""
    maintainers: list[dict[str, str]] = []
    seen_maintainer_ids: set[str] = set()
    developers: list[dict[str, str]] = []
    seen_developer_ids: set[str] = set()
    sources = [item for item in entries if isinstance(item, dict)]
    for item in sources:
        login = str(item.get("uploader") or "").strip()
        if login and not uploader:
            uploader = login
        uid = norm_user_id(item.get("uploaderId"))
        if uid and not uploader_id:
            uploader_id = uid
        for entry in normalize_maintainers(item.get("maintainers")):
            entry_id = norm_user_id(entry.get("id"))
            if entry_id and entry_id not in seen_maintainer_ids:
                seen_maintainer_ids.add(entry_id)
                maintainers.append(entry)
        for entry in normalize_developers(item.get("developers")):
            entry_id = norm_user_id(entry.get("id"))
            if entry_id and entry_id not in seen_developer_ids:
                seen_developer_ids.add(entry_id)
                developers.append(entry)
    if resolve_developers and not developers:
        urls: list[str] = []
        for item in sources:
            url = str(item.get("upstreamUrl") or "").strip()
            if url and url not in urls:
                urls.append(url)
        for url in urls:
            try:
                resolved = resolve_upstream_developers(url)
            except PublishError:
                continue
            for entry in normalize_developers(resolved):
                entry_id = norm_user_id(entry.get("id"))
                if entry_id and entry_id not in seen_developer_ids:
                    seen_developer_ids.add(entry_id)
                    developers.append(entry)
    identity: dict[str, Any] = {}
    if uploader:
        identity["uploader"] = uploader
    if uploader_id:
        identity["uploaderId"] = uploader_id
    if maintainers:
        identity["maintainers"] = maintainers
    if developers:
        identity["developers"] = developers
    return identity


def is_allowed_attachment_url(value: Any, redirect: bool = False) -> bool:
    try:
        parsed = urlparse(str(value or "").strip())
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.fragment:
        return False
    path = unquote(parsed.path)
    if "\\" in path or ".." in path.split("/") or any(ord(ch) < 32 for ch in path):
        return False
    if host == "github.com":
        return path.startswith("/user-attachments/") or bool(GITHUB_REPO_PATH_RE.match(path))
    if host == "gitee.com":
        return path.startswith(GITEE_SAMPLE_PREFIX)
    if host in ATTACHMENT_HOSTS:
        return True
    return redirect and host in ATTACHMENT_REDIRECT_HOSTS


def download_safe_url(
    url: str,
    validator: Any,
    *,
    label: str = "模块包",
    timeout: int = 90,
    max_bytes: int = MAX_UPLOAD_BYTES,
) -> bytes:
    current = str(url or "").strip()
    for hop in range(7):
        if hop >= 6:
            raise PublishError(f"{label}下载重定向次数过多")
        if not validator(current, hop > 0):
            raise PublishError(f"{label}链接不是受信任的地址，已驳回")
        try:
            response = requests.get(
                current,
                headers={"User-Agent": "ChatNotify-Module-Intake"},
                timeout=timeout,
                allow_redirects=False,
                stream=True,
            )
        except requests.RequestException as exc:
            raise PublishError(f"{label}下载失败：{exc}") from exc
        try:
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("Location")
                if not location:
                    raise PublishError(f"{label}下载重定向缺少目标地址")
                current = urljoin(current, location)
                continue
            if response.status_code != 200:
                raise PublishError(f"{label}下载失败（HTTP {response.status_code}）")
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_content(64 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise PublishError(f"{label}超过 80MB 上限")
                chunks.append(chunk)
            data = b"".join(chunks)
            if not data:
                raise PublishError(f"{label}为空")
            return data
        finally:
            response.close()
    raise PublishError(f"{label}下载重定向次数过多")


class ModuleRejected(PublishError):
    """检测到高风险内容或管理员驳回时使用，触发统一清理后关闭 Issue。"""

    def __init__(self, module_id: str, channel: str, reason: str):
        super().__init__(reason)
        self.module_id = module_id
        self.channel = channel
        self.reason = reason


def issue_section(body: str, heading: str) -> str:
    pattern = re.compile(r"^###\s*" + re.escape(heading) + r"\s*$(.*?)(?=^###\s|\Z)", re.M | re.S)
    match = pattern.search(body)
    return match.group(1).strip() if match else ""


def update_target_from_title(title: str) -> str:
    """从「[模块更新] 模块编号」标题中取出目标模块编号；普通上传返回空字符串。"""
    text = str(title or "").strip()
    if not text.startswith(MODULE_UPDATE_PREFIX):
        return ""
    target = text[len(MODULE_UPDATE_PREFIX):].strip()
    if not ID_RE.fullmatch(target):
        raise PublishError("「模块更新」标题格式必须是「[模块更新] 模块编号」，模块编号只能包含字母、数字、下划线和短横线")
    return target


def normalize_changelog(text: str) -> str:
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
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


def normalize_scope_value(value: str) -> str:
    value = value.strip()
    return "system" if value.lower() in ("android", "system") else value


def normalize_scope_meta(meta: dict[str, Any]) -> None:
    """仓库规范用 system 代表系统框架；Xposed 清单里的 android 是同一进程，不能原样入库。"""
    scope = meta.get("scope")
    if isinstance(scope, list):
        normalized: list[str] = []
        for item in scope:
            if not isinstance(item, str):
                continue
            value = normalize_scope_value(item)
            if value and value not in normalized:
                normalized.append(value)
        meta["scope"] = normalized
    names = meta.get("scopeNames")
    if isinstance(names, dict):
        normalized_names: dict[str, Any] = {}
        for key, value in names.items():
            if not isinstance(key, str):
                continue
            normalized_key = normalize_scope_value(key)
            if normalized_key and normalized_key not in normalized_names:
                normalized_names[normalized_key] = value
        meta["scopeNames"] = normalized_names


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


UPDATE_METADATA_KEYS = (
    "name", "summary", "description", "author", "authorLinks",
    "systems", "devices", "scopeVersions", "upstreamUrl", "openSource",
)
STABLE_UPDATE_REPO = os.environ.get("DUP_STABLE_REPO", "LuoXiaohei520/chatnotify-modules").strip()
BETA_UPDATE_REPO = os.environ.get("DUP_BETA_REPO", "LuoXiaohei520/chatnotify-modules-beta").strip()


def read_repo_modules(repo: str, branch: str = "master") -> list[dict[str, Any]]:
    token = os.environ.get("GITEE_TOKEN", "").strip()
    index: Any = None
    if token:
        try:
            response = requests.get(
                f"{GITEE_API}/repos/{repo}/contents/modules.json",
                params={"ref": branch},
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=45,
            )
            if response.status_code == 200:
                content = (response.json() or {}).get("content") or ""
                if content:
                    index = json.loads(base64.b64decode(content).decode("utf-8"))
        except Exception:  # noqa: BLE001 - 回退到 raw 读取
            index = None
    if index is None:
        response = requests.get(
            f"https://gitee.com/{repo}/raw/{branch}/modules.json",
            params={"t": int(time.time() * 1000)},
            headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
            timeout=45,
        )
        if response.status_code != 200:
            raise PublishError(f"读取已有模块索引失败：{repo}（HTTP {response.status_code}）")
        try:
            index = response.json()
        except ValueError as exc:
            raise PublishError(f"已有模块索引不是有效 JSON：{repo}") from exc
    if not isinstance(index, dict) or not isinstance(index.get("modules"), list):
        raise PublishError(f"已有模块索引结构无效：{repo}")
    if not release_signing.verify_index(index):
        raise PublishError(f"已有模块索引签名校验失败，已拒绝继续更新：{repo}")
    return [item for item in index["modules"] if isinstance(item, dict)]


def inherit_existing_module_meta(meta: dict[str, Any], entries: list[dict[str, Any]]) -> None:
    """更新已有模块时，未在更新表单填写的信息沿用线上原值，包内新值不覆盖展示信息。"""
    for key in UPDATE_METADATA_KEYS:
        for entry in entries:
            if key in ("summary", "description"):
                summary = str(entry.get("summary") or "").strip()
                description = str(entry.get("description") or "").strip()
                if summary or description:
                    meta["summary"] = summary or description
                    meta["description"] = description or summary
                    break
                continue
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                meta[key] = value.strip()
                break
            if isinstance(value, (list, dict)) and value:
                meta[key] = copy.deepcopy(value)
                break


APK_UPDATE_INHERIT_KEYS = (
    "settings", "scopeNames", "preview", "hotToggle", "pages",
    "minHost", "permissions", "applyHint",
)
_EXISTING_MODULE_META_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


def load_existing_module_meta(repo: str, module_id: str, entry: dict[str, Any]) -> dict[str, Any]:
    """读取线上已有模块包内的完整 module.json，供无元数据的 APK/源码更新继承设置与热切换信息。"""
    cache_key = (repo, module_id)
    cached = _EXISTING_MODULE_META_CACHE.get(cache_key)
    if cached is not None:
        return copy.deepcopy(cached)
    url = str(entry.get("downloadUrl") or "").strip()
    if not url:
        url = f"https://gitee.com/{repo}/raw/master/modules/{module_id}.zip"
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise PublishError("已有模块下载地址不合法，无法继承设置信息")
    last_error = "无响应"
    for attempt in range(3):
        try:
            response = requests.get(
                url,
                params={"t": int(time.time() * 1000) + attempt},
                headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
                timeout=60,
            )
            if response.status_code == 200:
                if len(response.content) > MAX_MODULE_BYTES:
                    raise PublishError("已有模块包超过大小限制")
                existing_meta, _ = load_package(response.content)
                _EXISTING_MODULE_META_CACHE[cache_key] = copy.deepcopy(existing_meta)
                return existing_meta
            last_error = f"HTTP {response.status_code}"
        except PublishError:
            raise
        except requests.RequestException as exc:
            last_error = str(exc)
    raise PublishError(f"读取原模块设置信息失败：{last_error}，请稍后重试")


def inherit_derived_update_metadata(meta: dict[str, Any], existing_meta: dict[str, Any]) -> None:
    """无 module.json 的 APK/源码更新沿用原模块设置、热切换与作用域说明，并按当前规则清理旧 hotOff。"""
    for key in APK_UPDATE_INHERIT_KEYS:
        current = meta.get(key)
        if current not in (None, "", [], {}):
            continue
        value = existing_meta.get(key)
        if value not in (None, "", [], {}):
            meta[key] = copy.deepcopy(value)
    existing_scope = existing_meta.get("scope") if isinstance(existing_meta.get("scope"), list) else []
    if existing_scope:
        merged_scope: list[Any] = []
        candidate_scope = meta.get("scope") if isinstance(meta.get("scope"), list) else []
        for item in [*existing_scope, *candidate_scope]:
            if isinstance(item, str) and item.strip() and item not in merged_scope:
                merged_scope.append(item)
        if merged_scope:
            meta["scope"] = merged_scope
    settings = meta.get("settings") if isinstance(meta.get("settings"), list) else []
    setting_keys = {
        str(item.get("key") or "").strip()
        for item in settings
        if isinstance(item, dict) and str(item.get("key") or "").strip()
    }
    if meta.get("hotToggle") is True:
        raw_hot_off = existing_meta.get("hotOff")
        if isinstance(raw_hot_off, dict):
            filtered_hot_off = {
                key: copy.deepcopy(value)
                for key, value in raw_hot_off.items()
                if isinstance(key, str) and key in setting_keys and key not in RESERVED_SETTING_KEYS
            }
            if filtered_hot_off:
                meta["hotOff"] = filtered_hot_off
            else:
                meta.pop("hotOff", None)
        elif "hotOff" in meta and not isinstance(meta.get("hotOff"), dict):
            meta.pop("hotOff", None)
    else:
        meta.pop("hotOff", None)


def advance_derived_update_version_code(meta: dict[str, Any], entries: list[dict[str, Any]]) -> None:
    """APK/源码更新版本名已变但版本号没递增时，自动接续线上最大 versionCode。"""
    version = str(meta.get("version") or "").strip()
    if not version:
        return
    existing_versions = {str(entry.get("version") or "").strip() for entry in entries}
    if version in existing_versions:
        return
    codes = [
        entry.get("versionCode") for entry in entries
        if isinstance(entry.get("versionCode"), int) and not isinstance(entry.get("versionCode"), bool)
    ]
    code = meta.get("versionCode")
    if isinstance(code, bool) or not isinstance(code, int) or not codes:
        return
    old_code = max(codes)
    if code <= old_code:
        meta["versionCode"] = old_code + 1


def apply_existing_update_metadata(meta: dict[str, Any], title: str) -> None:
    target = update_target_from_title(title)
    if not target:
        return
    matches: list[tuple[str, dict[str, Any]]] = []
    for repo in (BETA_UPDATE_REPO, STABLE_UPDATE_REPO):
        match = next(
            (item for item in read_repo_modules(repo) if str(item.get("id") or "").strip() == target),
            None,
        )
        if match:
            matches.append((repo, match))
    entries = [item for _repo, item in matches]
    if not entries:
        return
    candidate_id = str(meta.get("id") or "").strip()
    derived_id = bool(meta.get("_idDerived"))
    if candidate_id != target:
        if not derived_id:
            return
        meta["id"] = target
        meta["_reboundTargetId"] = True
    inherit_existing_module_meta(meta, entries)
    if meta.get("_apkWithoutModuleJson") or meta.get("_sourceWithoutModuleJson"):
        existing_meta: dict[str, Any] | None = None
        last_error: Exception | None = None
        for repo, item in matches:
            try:
                existing_meta = load_existing_module_meta(repo, target, item)
                break
            except Exception as exc:  # noqa: BLE001 - 尝试另一个仓库的线上模块包
                last_error = exc
        if existing_meta is None:
            raise PublishError(f"读取原模块设置信息失败：{last_error or '未知错误'}")
        inherit_derived_update_metadata(meta, existing_meta)
        advance_derived_update_version_code(meta, entries)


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
    source_text = clean_issue_text(issue_section(issue_body, "原始开源链接"))
    if source_text:
        urls = [url.rstrip(".,;!?，。；！？、") for url in URL_RE.findall(source_text)]
        if not urls:
            raise PublishError("「原始开源链接」需要填写完整链接，并以 https:// 开头")
        existing_sources = meta.get("openSource") if isinstance(meta.get("openSource"), list) else []
        notes = {
            str(item.get("url") or "").strip(): str(item.get("note") or "").strip()
            for item in existing_sources
            if isinstance(item, dict)
        }
        sources = []
        for url in dict.fromkeys(urls):
            parsed = urlparse(url)
            name = parsed.path.strip("/").split("/")[-1] if parsed.path.strip("/") else parsed.netloc
            item = {"name": name or url, "url": url}
            if notes.get(url):
                item["note"] = notes[url]
            sources.append(item)
        meta["openSource"] = sources
    uploader = clean_issue_text(os.environ.get("ISSUE_AUTHOR", ""))
    if uploader:
        meta["uploader"] = uploader
    elif isinstance(meta.get("uploader"), str):
        meta["uploader"] = meta["uploader"].strip()
    uploader_id = norm_user_id(os.environ.get("ISSUE_AUTHOR_ID"))
    if uploader_id:
        meta["uploaderId"] = uploader_id
    else:
        meta.pop("uploaderId", None)
    meta.pop("maintainers", None)
    meta.pop("developers", None)


def extract_attachment_urls(body: str) -> list[str]:
    package_text = issue_section(body, "模块包")
    urls = URL_RE.findall(package_text)
    filtered = []
    for url in urls:
        url = url.rstrip(".,;")
        if is_allowed_attachment_url(url):
            filtered.append(url)
    return list(dict.fromkeys(filtered))


def download_attachment(url: str, gh_token: str = "") -> bytes:
    del gh_token  # 附件下载绝不携带 GitHub token
    return download_safe_url(
        url,
        lambda current, redirect: is_allowed_attachment_url(current, redirect=redirect),
        label="模块包",
        timeout=90,
        max_bytes=MAX_UPLOAD_BYTES,
    )


def parse_module_files(
    meta_bytes: bytes,
    dex: bytes,
    *,
    allow_non_dex: bool = False,
) -> tuple[dict[str, Any], bytes]:
    if len(meta_bytes) > MAX_MODULE_JSON_BYTES:
        raise PublishError("module.json 超过 256KB 上限")
    if len(dex) > MAX_DEX_BYTES:
        raise PublishError("classes.dex 超过 12MB 上限")
    if not allow_non_dex and not dex.startswith(b"dex\n"):
        raise PublishError("classes.dex 不是有效的 dex 文件")
    if allow_non_dex and not dex:
        raise PublishError("classes.dex 为空")
    try:
        meta = json.loads(meta_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PublishError(f"module.json 解析失败：{exc}") from exc
    if not isinstance(meta, dict):
        raise PublishError("module.json 顶层必须是对象")
    validate_meta(meta)
    normalize_scope_meta(meta)
    return meta, dex


def load_package(raw_zip: bytes, *, allow_non_dex: bool = False) -> tuple[dict[str, Any], bytes]:
    if not raw_zip or len(raw_zip) > MAX_MODULE_BYTES:
        raise PublishError("模块包为空或超过 16MB 上限")
    try:
        with zipfile.ZipFile(io.BytesIO(raw_zip)) as archive:
            infos = {info.filename: info for info in archive.infolist() if not info.is_dir()}
            if "module.json" not in infos or "classes.dex" not in infos:
                raise PublishError("模块包根目录必须同时包含 module.json 和 classes.dex")
            if infos["module.json"].file_size > MAX_MODULE_JSON_BYTES:
                raise PublishError("module.json 超过 256KB 上限")
            if infos["classes.dex"].file_size > MAX_DEX_BYTES:
                raise PublishError("classes.dex 超过 12MB 上限")
            meta_bytes = archive.read("module.json")
            dex = archive.read("classes.dex")
    except zipfile.BadZipFile:
        raise PublishError("模块包不是有效的 zip 文件")
    return parse_module_files(meta_bytes, dex, allow_non_dex=allow_non_dex)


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
        result = subprocess.run(
            [find_aapt2(), *args], capture_output=True, text=True, timeout=45,
            env=build_subprocess_env(),
        )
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


def resolve_resource_values(resources_dump: str, res_id: str) -> list[str]:
    lines = resources_dump.splitlines()
    start = None
    base_indent = 0
    for index, line in enumerate(lines):
        if re.match(r"^\s*resource\s+" + re.escape(res_id) + r"\b", line):
            start = index
            base_indent = len(line) - len(line.lstrip())
            break
    if start is None:
        return []
    values: list[str] = []
    for line in lines[start + 1:]:
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())
        if stripped.startswith(("resource ", "type ")) and indent <= base_indent:
            break
        for token in re.findall(r'"(?:\\.|[^"\\])*"', stripped):
            try:
                value = json.loads(token)
            except ValueError:
                continue
            if isinstance(value, str) and value:
                values.append(value)
    return values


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
    resources_dump: str | None = None

    def dump_resources() -> str:
        nonlocal resources_dump
        if resources_dump is None:
            resources_dump = run_aapt2(["dump", "resources", apk_path])
        return resources_dump

    xposed_description = ""
    xposed_scope: list[str] = []
    meta_blocks: list[dict[str, str]] = []
    current_meta: dict[str, str] | None = None
    for line in tree.splitlines():
        stripped = line.strip()
        if stripped.startswith("E: "):
            if stripped.startswith("E: meta-data"):
                current_meta = {}
                meta_blocks.append(current_meta)
            else:
                current_meta = None
            continue
        if current_meta is None:
            continue
        name_match = re.search(r':name\([^)]*\)="([^"]+)"', stripped)
        if name_match:
            current_meta["name"] = name_match.group(1)
            continue
        value_match = re.search(r':value\([^)]*\)=("(?:\\.|[^"\\])*"|[^\s]+)', stripped)
        if value_match:
            raw_value = value_match.group(1)
            if raw_value.startswith("@"):
                if re.fullmatch(r"@0x[0-9a-fA-F]+", raw_value):
                    current_meta["resource"] = raw_value[1:]
                continue
            if raw_value.startswith('"'):
                try:
                    raw_value = json.loads(raw_value)
                except ValueError:
                    raw_value = raw_value.strip('"')
            current_meta["value"] = raw_value
            continue
        res_match = re.search(r':resource\([^)]*\)=@?(0x[0-9a-fA-F]+)', stripped)
        if res_match:
            current_meta["resource"] = res_match.group(1)
    for block in meta_blocks:
        meta_name = block.get("name", "")
        if meta_name == "xposeddescription":
            value = block.get("value", "")
            if value in ("", "false", "true"):
                value = ""
            if not value and block.get("resource"):
                try:
                    value = resolve_resource_string(dump_resources(), block["resource"])
                except PublishError:
                    value = ""
            if value:
                xposed_description = value
        elif meta_name == "xposedscope":
            if block.get("resource"):
                try:
                    xposed_scope.extend(resolve_resource_values(dump_resources(), block["resource"]))
                except PublishError:
                    pass
            value = block.get("value", "")
            if value and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+", value):
                xposed_scope.append(value)
    if not description and xposed_description:
        description = xposed_description
    for scope_pkg in xposed_scope:
        if scope_pkg not in scope:
            scope.append(scope_pkg)
    if desc_res_id:
        try:
            resolved = resolve_resource_string(dump_resources(), desc_res_id)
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


def dex_has_class(dex: bytes, class_name: str) -> bool:
    try:
        if len(dex) < 112 or not dex.startswith(b"dex\n"):
            return False
        _, string_ids_off = struct.unpack_from("<II", dex, 56)
        _, type_ids_off = struct.unpack_from("<II", dex, 64)
        class_defs_size, class_defs_off = struct.unpack_from("<II", dex, 96)
        target = "L" + class_name.replace(".", "/") + ";"
        for index in range(class_defs_size):
            offset = class_defs_off + 32 * index
            if offset + 32 > len(dex):
                break
            class_idx = struct.unpack_from("<I", dex, offset)[0]
            if dex_class_descriptor(dex, string_ids_off, type_ids_off, class_idx) == target:
                return True
        return False
    except (struct.error, IndexError):
        return False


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
            raise PublishError("classes.dex 超过 12MB 上限")
        dex = archive.read("classes.dex")
        base: dict[str, Any] = {}
        if "assets/module.json" in infos:
            if infos["assets/module.json"].file_size > MAX_MODULE_JSON_BYTES:
                raise PublishError("APK 里的 assets/module.json 超过 256KB 上限")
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
        legacy_entry = ""
        if "assets/xposed_init" in infos:
            for line in archive.read("assets/xposed_init").decode("utf-8", "replace").splitlines():
                value = line.strip()
                if value and not value.startswith("#") and LEGACY_XPOSED_CLASS_RE.fullmatch(value):
                    legacy_entry = value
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
    if not entry and legacy_entry:
        if not dex_has_class(dex, legacy_entry):
            raise PublishError(f"assets/xposed_init 指向的入口类不在 APK 里：{legacy_entry}")
        dex = build_legacy_apk_dex(dex, legacy_entry)
        entry = LEGACY_XPOSED_ENTRY
    if not entry:
        raise PublishError("APK 里没有找到扩展模块入口：需要实现 ChatNotifyPlugin，或带 assets/xposed_init 的旧版 Xposed 模块")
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
    base_permissions = base.get("permissions") if isinstance(base.get("permissions"), list) else []
    permissions = base_permissions or info.get("permissions") or []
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
    meta["_idDerived"] = not bool(base_id)
    meta["_apkWithoutModuleJson"] = not bool(base)
    if permissions:
        meta["permissions"] = permissions
    meta.setdefault("author", "")
    meta.setdefault("authorLinks", [])
    meta.setdefault("systems", [])
    meta.setdefault("devices", [])
    meta.setdefault("scopeVersions", [])
    validate_meta(meta)
    normalize_scope_meta(meta)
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
    elif name == "kotlinc":
        kotlin_home = os.environ.get("KOTLIN_HOME", "").strip()
        if kotlin_home:
            candidates.append(Path(kotlin_home) / "bin" / "kotlinc")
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


BUILD_ENV_KEYS = (
    "PATH", "HOME", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE",
    "JAVA_HOME", "KOTLIN_HOME", "KOTLIN_STDLIB", "ANDROID_HOME", "ANDROID_SDK_ROOT",
    "ANDROID_JAR", "AAPT2", "GRADLE_USER_HOME", "USER", "LOGNAME",
)


def build_subprocess_env() -> dict[str, str]:
    """构建/解析子进程只继承工具链所需变量，绝不透传 Token、签名密钥等凭据。"""
    return {key: os.environ[key] for key in BUILD_ENV_KEYS if key in os.environ}


def run_build_command(args: list[str], what: str, *, timeout: int = 180) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, env=build_subprocess_env()
        )
    except subprocess.TimeoutExpired as exc:
        raise PublishError(f"{what}超时") from exc
    except OSError as exc:
        raise PublishError(f"{what}失败：{security_utils.safe_exception_text(exc)}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        detail = re.sub(r"\s+", " ", security_utils.redact_secrets(detail))[:700]
        raise PublishError(f"{what}失败{f'：{detail}' if detail else ''}")
    return result


def xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def read_resource_values(
    archive: zipfile.ZipFile,
    names: list[str],
    budget: ZipReadBudget | None = None,
) -> tuple[dict[str, str], dict[str, list[str]]]:
    budget = budget or ZipReadBudget()
    strings: dict[str, str] = {}
    arrays: dict[str, list[str]] = {}
    for name in names:
        if not re.search(r"(?:^|/)res/values[^/]*/[^/]+\.xml$", name):
            continue
        try:
            root = ET.fromstring(budget.read(archive, name, label="资源 XML"))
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


def read_gradle_module_metadata(
    archive: zipfile.ZipFile,
    names: list[str],
    budget: ZipReadBudget | None = None,
) -> dict[str, Any]:
    budget = budget or ZipReadBudget()
    metadata: dict[str, Any] = {}
    files = sorted(
        (name for name in names if name.endswith(("build.gradle.kts", "build.gradle"))),
        key=lambda name: (name.count("/"), name),
    )
    for name in files:
        try:
            text = budget.read(archive, name, label="Gradle 配置").decode("utf-8", "replace")
        except KeyError:
            continue
        patterns = {
            "namespace": r"\bnamespace\s*(?:=|\s)\s*[\"']([A-Za-z0-9_.]+)[\"']",
            "applicationId": r"\bapplicationId\s*(?:=|\s)\s*[\"']([A-Za-z0-9_.]+)[\"']",
            "versionName": r"\bversionName\s*(?:=|\s)\s*[\"']([^\"']+)[\"']",
            "versionCode": r"\bversionCode\s*(?:=|\s)\s*(\d+)",
        }
        for key, pattern in patterns.items():
            if metadata.get(key):
                continue
            match = re.search(pattern, text)
            if match:
                metadata[key] = match.group(1)
    return metadata


def read_source_metadata(
    archive: zipfile.ZipFile,
    names: list[str],
    sources: dict[str, str],
    budget: ZipReadBudget | None = None,
) -> dict[str, Any]:
    budget = budget or ZipReadBudget()
    manifests = [name for name in names if name == "AndroidManifest.xml" or name.endswith("/AndroidManifest.xml")]
    if not manifests:
        raise PublishError("源码包里缺少 AndroidManifest.xml")
    manifest_name = min(manifests, key=lambda name: name.count("/"))
    try:
        root = ET.fromstring(budget.read(archive, manifest_name, label="AndroidManifest.xml"))
    except ET.ParseError as exc:
        raise PublishError(f"源码包的 AndroidManifest.xml 解析失败：{exc}") from exc
    strings, arrays = read_resource_values(archive, names, budget)
    gradle_meta = read_gradle_module_metadata(archive, names, budget)
    android_ns = "{http://schemas.android.com/apk/res/android}"

    def attr(element: ET.Element, key: str) -> str:
        return (element.attrib.get(android_ns + key) or element.attrib.get(key) or "").strip()

    def resolve(value: str) -> str:
        if value.startswith("@string/"):
            return strings.get(value[len("@string/"):], "")
        if value.startswith("@array/"):
            return "、".join(arrays.get(value[len("@array/"):], []))
        return value

    package = (
        root.attrib.get("package", "").strip()
        or str(gradle_meta.get("namespace") or "").strip()
        or str(gradle_meta.get("applicationId") or "").strip()
    )
    version_code_text = attr(root, "versionCode") or str(gradle_meta.get("versionCode") or "")
    version_name = attr(root, "versionName") or str(gradle_meta.get("versionName") or "1.0.0")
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
    if not label:
        label = strings.get("app_name", "")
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
                for line in budget.read(archive, name, max_bytes=MAX_MODULE_JSON_BYTES, label="scope.list").decode("utf-8", "replace").splitlines():
                    value = line.strip()
                    if value and not value.startswith("#"):
                        scope.append(value)
    first_asset = next((name for name in names if name.endswith("assets/xposed_init")), "")
    xposed_entry = ""
    if first_asset:
        for line in budget.read(archive, first_asset, max_bytes=MAX_MODULE_JSON_BYTES, label="xposed_init").decode("utf-8", "replace").splitlines():
            value = line.strip()
            if value and not value.startswith("#"):
                xposed_entry = value
                break
    if not xposed_entry:
        for text in sources.values():
            match = re.search(
                r"\b(?:class|object)\s+(\w+)[^{;]*?(?:\bimplements\b|:)[^{]*?\bIXposedHookLoadPackage\b",
                text,
                re.S,
            )
            if not match:
                continue
            pkg = re.search(r"^\s*package\s+([\w.]+)\s*;?", text, re.M)
            xposed_entry = (pkg.group(1) + "." if pkg else "") + match.group(1)
            break
    try:
        version_code = int(version_code_text or "1")
    except ValueError:
        version_code = 1
    module_meta: dict[str, Any] = {}
    meta_candidates = [
        name for name in names
        if name == "module.json" or name.endswith("/module.json")
        or name == "assets/module.json" or name.endswith("/assets/module.json")
    ]
    if meta_candidates:
        meta_name = min(meta_candidates, key=lambda name: (name.count("/"), len(name)))
        meta_raw = budget.read(archive, meta_name, max_bytes=MAX_MODULE_JSON_BYTES, label="module.json")
        if len(meta_raw) > MAX_MODULE_JSON_BYTES:
            raise PublishError(f"源码包里的 {meta_name} 超过 256KB 上限")
        try:
            parsed_meta = json.loads(meta_raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PublishError(f"源码包里的 {meta_name} 解析失败：{exc}") from exc
        if not isinstance(parsed_meta, dict):
            raise PublishError(f"源码包里的 {meta_name} 顶层必须是对象")
        module_meta = parsed_meta
    return {
        "package": package,
        "namespace": str(gradle_meta.get("namespace") or package).strip(),
        "version": version_name,
        "versionCode": max(version_code, 1),
        "label": label,
        "description": description,
        "scope": scope,
        "permissions": permissions,
        "xposedEntry": xposed_entry,
        "moduleMeta": module_meta,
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
    void log(String message);
    boolean deoptimize(java.lang.reflect.Executable method);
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
import java.lang.reflect.Executable;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Member;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

public final class CompatRuntime {
    private static volatile PluginContext context;
    private static final List<HookRegistration> REGISTRATIONS = new ArrayList<>();
    private static final ThreadLocal<ActiveChain> ACTIVE_CHAIN = new ThreadLocal<>();

    private static final class HookRegistration {
        final Member member;
        final XC_MethodHook callback;
        volatile boolean active = true;

        HookRegistration(Member member, XC_MethodHook callback) {
            this.member = member;
            this.callback = callback;
        }
    }

    private static final class ActiveChain {
        final Member member;
        final PluginChain chain;

        ActiveChain(Member member, PluginChain chain) {
            this.member = member;
            this.chain = chain;
        }
    }

    public static void install(PluginContext value) {
        context = value;
    }

    /** 让经典 Xposed 模块可以读取宿主实时设置（含 host_enabled 与模块开关）。 */
    public static Map<String, Object> settings() {
        final PluginContext value = context;
        if (value == null) return java.util.Collections.emptyMap();
        try {
            Map<String, Object> current = value.settings();
            if (current == null || current.isEmpty()) return java.util.Collections.emptyMap();
            return new java.util.HashMap<String, Object>(current);
        } catch (Throwable error) {
            log("读取模块设置失败 " + error);
            return java.util.Collections.emptyMap();
        }
    }

    public static void log(String message) {
        final PluginContext value = context;
        if (value == null || message == null) return;
        try {
            value.log(message);
        } catch (Throwable ignored) {
        }
    }

    public static void hook(Member member, XC_MethodHook callback) {
        final PluginContext value = context;
        if (value == null || member == null || callback == null) return;
        if (member instanceof Executable) {
            deoptimize(value, (Executable) member);
            if (member.getDeclaringClass() != null) {
                for (Method method : member.getDeclaringClass().getDeclaredMethods()) {
                    deoptimize(value, method);
                }
            }
        }
        final HookRegistration registration = new HookRegistration(member, callback);
        synchronized (REGISTRATIONS) {
            REGISTRATIONS.add(registration);
        }
        PluginHook hook = new PluginHook() {
            @Override
            public Object intercept(PluginChain chain) throws Throwable {
                if (!registration.active) return chain.proceed();
                XC_MethodHook.MethodHookParam param = new XC_MethodHook.MethodHookParam();
                param.thisObject = chain.getThisObject();
                param.args = chain.getArgs().toArray();
                param.method = member;
                ActiveChain previous = ACTIVE_CHAIN.get();
                ACTIVE_CHAIN.set(new ActiveChain(member, chain));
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
                } finally {
                    if (previous == null) ACTIVE_CHAIN.remove(); else ACTIVE_CHAIN.set(previous);
                }
            }
        };
        try {
            if (member instanceof Method) {
                value.hook((Method) member, hook);
            } else if (member instanceof Constructor) {
                value.hook((Constructor<?>) member, hook);
            }
        } catch (Throwable error) {
            log("挂钩失败 " + member.getDeclaringClass().getName() + "#" + member.getName() + " " + error);
            if (error instanceof RuntimeException) throw (RuntimeException) error;
            if (error instanceof Error) throw (Error) error;
            throw new RuntimeException(error);
        }
    }

    public static void unhook(Member member, XC_MethodHook callback) {
        if (member == null) return;
        synchronized (REGISTRATIONS) {
            for (HookRegistration registration : REGISTRATIONS) {
                if (registration.active && registration.member.equals(member)
                        && (callback == null || registration.callback == callback)) {
                    registration.active = false;
                }
            }
        }
    }

    public static Object invokeOriginal(Member member, Object thisObject, Object[] args) throws Throwable {
        if (member == null) throw new NullPointerException("member is null");
        ActiveChain active = ACTIVE_CHAIN.get();
        if (active != null && active.member.equals(member)) {
            return args == null ? active.chain.proceed() : active.chain.proceed(args);
        }
        if (member instanceof Method) {
            Method method = (Method) member;
            method.setAccessible(true);
            try {
                return method.invoke(thisObject, args == null ? new Object[0] : args);
            } catch (InvocationTargetException error) {
                throw error.getCause();
            }
        }
        if (member instanceof Constructor) {
            Constructor<?> constructor = (Constructor<?>) member;
            constructor.setAccessible(true);
            try {
                return constructor.newInstance(args == null ? new Object[0] : args);
            } catch (InvocationTargetException error) {
                throw error.getCause();
            }
        }
        throw new IllegalArgumentException("member must be a Method or Constructor");
    }

    private static void deoptimize(PluginContext value, Executable method) {
        try {
            value.deoptimize(method);
        } catch (Throwable ignored) {
        }
    }

    private CompatRuntime() {}
}
'''

XPOSED_CALLBACK_JAVA = r'''package de.robv.android.xposed.callbacks;

public abstract class XCallback {
    public static final int PRIORITY_DEFAULT = 50;
    public static final int PRIORITY_HIGHEST = 10000;
    public static final int PRIORITY_LOWEST = -10000;

    public final int priority;

    public XCallback() {
        this(PRIORITY_DEFAULT);
    }

    public XCallback(int priority) {
        this.priority = priority;
    }

    public static abstract class Param {
        private final java.util.Map<String, Object> extras = new java.util.HashMap<>();
        private android.os.Bundle bundle;

        public synchronized android.os.Bundle getExtra() {
            if (bundle == null) bundle = new android.os.Bundle();
            return bundle;
        }

        public synchronized Object getObjectExtra(String key) {
            return extras.get(key);
        }

        public synchronized void setObjectExtra(String key, Object value) {
            if (value == null) extras.remove(key); else extras.put(key, value);
        }
    }
}
'''

XPOSED_HOOK_JAVA = r'''package de.robv.android.xposed;

import de.robv.android.xposed.callbacks.XCallback;
import java.lang.reflect.Member;

public abstract class XC_MethodHook extends XCallback {
    public XC_MethodHook() {
        super();
    }

    public XC_MethodHook(int priority) {
        super(priority);
    }

    protected void beforeHookedMethod(MethodHookParam param) throws Throwable {}
    protected void afterHookedMethod(MethodHookParam param) throws Throwable {}

    public final void invokeBefore(MethodHookParam param) throws Throwable {
        beforeHookedMethod(param);
    }

    public final void invokeAfter(MethodHookParam param) throws Throwable {
        afterHookedMethod(param);
    }

    public static final class Unhook {
        private final Member member;
        private final XC_MethodHook callback;

        public Unhook(Member member, XC_MethodHook callback) {
            this.member = member;
            this.callback = callback;
        }

        public Member getHookedMethod() { return member; }
        public XC_MethodHook getCallback() { return callback; }
        public void unhook() { com.chatnotify.compat.CompatRuntime.unhook(member, callback); }
    }

    public static final class MethodHookParam extends XCallback.Param {
        public Object thisObject;
        public Object[] args;
        public Member method;
        private Object result;
        private Throwable throwable;
        private boolean returnEarly;

        public Object getResult() { return result; }
        public void setResult(Object value) { result = value; returnEarly = true; }
        public Throwable getThrowable() { return throwable; }
        public void setThrowable(Throwable value) { throwable = value; }
        public boolean hasThrowable() { return throwable != null; }
        public boolean isReturnEarly() { return returnEarly; }
        public Object getResultOrThrowable() throws Throwable {
            if (throwable != null) throw throwable;
            return result;
        }
    }
}
'''

XPOSED_REPLACEMENT_JAVA = r'''package de.robv.android.xposed;

public abstract class XC_MethodReplacement extends XC_MethodHook {
    public static final XC_MethodReplacement DO_NOTHING = new XC_MethodReplacement(PRIORITY_HIGHEST) {
        @Override
        protected Object replaceHookedMethod(MethodHookParam param) throws Throwable {
            return null;
        }
    };

    public XC_MethodReplacement() {
        super();
    }

    public XC_MethodReplacement(int priority) {
        super(priority);
    }

    protected abstract Object replaceHookedMethod(MethodHookParam param) throws Throwable;

    @Override
    protected final void beforeHookedMethod(MethodHookParam param) throws Throwable {
        param.setResult(replaceHookedMethod(param));
    }

    @Override
    protected final void afterHookedMethod(MethodHookParam param) throws Throwable {}

    public static XC_MethodReplacement returnConstant(final Object value) {
        return new XC_MethodReplacement() {
            @Override
            protected Object replaceHookedMethod(MethodHookParam param) throws Throwable {
                return value;
            }
        };
    }

    public static XC_MethodReplacement returnConstant(int priority, final Object value) {
        return new XC_MethodReplacement(priority) {
            @Override
            protected Object replaceHookedMethod(MethodHookParam param) throws Throwable {
                return value;
            }
        };
    }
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
import com.chatnotify.compat.CompatRuntime;
import java.lang.reflect.Constructor;
import java.lang.reflect.Member;
import java.lang.reflect.Method;
import java.util.HashSet;
import java.util.Set;

public final class XposedBridge {
    private static final String TAG = "ChatNotifyXposedCompat";
    public static final ClassLoader BOOTCLASSLOADER = ClassLoader.getSystemClassLoader();
    public static int XPOSED_BRIDGE_VERSION = 82;

    public static int getXposedVersion() {
        return XPOSED_BRIDGE_VERSION;
    }

    public static void log(String text) {
        Log.i(TAG, text == null ? "null" : text);
    }

    public static void log(Throwable throwable) {
        Log.e(TAG, "hook error", throwable);
        CompatRuntime.log("扩展适配器异常：" + throwable);
    }

    public static XC_MethodHook.Unhook hookMethod(Member member, XC_MethodHook callback) {
        if (member == null) throw new NullPointerException("member is null");
        if (callback == null) throw new NullPointerException("callback is null");
        CompatRuntime.hook(member, callback);
        return new XC_MethodHook.Unhook(member, callback);
    }

    public static void unhookMethod(Member member, XC_MethodHook callback) {
        CompatRuntime.unhook(member, callback);
    }

    public static Object invokeOriginalMethod(Member member, Object thisObject, Object[] args)
            throws NullPointerException, IllegalAccessException, IllegalArgumentException,
            java.lang.reflect.InvocationTargetException {
        try {
            return CompatRuntime.invokeOriginal(member, thisObject, args);
        } catch (NullPointerException | IllegalAccessException | IllegalArgumentException error) {
            throw error;
        } catch (java.lang.reflect.InvocationTargetException error) {
            throw error;
        } catch (Throwable error) {
            throw new java.lang.reflect.InvocationTargetException(error);
        }
    }

    public static Set<XC_MethodHook.Unhook> hookAllMethods(
            Class<?> hookClass, String methodName, XC_MethodHook callback) {
        Set<XC_MethodHook.Unhook> result = new HashSet<>();
        if (hookClass == null || methodName == null || callback == null) return result;
        for (Method method : hookClass.getDeclaredMethods()) {
            if (!method.getName().equals(methodName)) continue;
            method.setAccessible(true);
            result.add(hookMethod(method, callback));
        }
        return result;
    }

    public static Set<XC_MethodHook.Unhook> hookAllConstructors(
            Class<?> hookClass, XC_MethodHook callback) {
        Set<XC_MethodHook.Unhook> result = new HashSet<>();
        if (hookClass == null || callback == null) return result;
        for (Constructor<?> constructor : hookClass.getDeclaredConstructors()) {
            constructor.setAccessible(true);
            result.add(hookMethod(constructor, callback));
        }
        return result;
    }

    private XposedBridge() {}
}
'''

XPOSED_HELPERS_JAVA = r'''package de.robv.android.xposed;

import android.content.res.Resources;
import com.chatnotify.compat.CompatRuntime;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.WeakHashMap;

public final class XposedHelpers {
    private static final Map<Object, Map<String, Object>> ADDITIONAL_INSTANCE =
            Collections.synchronizedMap(new WeakHashMap<Object, Map<String, Object>>());
    private static final Map<Object, Map<String, Object>> ADDITIONAL_STATIC =
            Collections.synchronizedMap(new WeakHashMap<Object, Map<String, Object>>());
    private static final Map<String, Integer> METHOD_DEPTH = new HashMap<>();

    public static Class<?> findClass(String className, ClassLoader loader) {
        ClassLoader candidate = loader;
        while (candidate != null) {
            try {
                return Class.forName(className, false, candidate);
            } catch (Throwable ignored) {
            }
            candidate = candidate.getParent();
        }
        candidate = Thread.currentThread().getContextClassLoader();
        while (candidate != null) {
            try {
                return Class.forName(className, false, candidate);
            } catch (Throwable ignored) {
            }
            candidate = candidate.getParent();
        }
        try {
            return Class.forName(className);
        } catch (Throwable missing) {
            throw new NoClassDefFoundError(className);
        }
    }

    public static Class<?> findClassIfExists(String className, ClassLoader loader) {
        try {
            return findClass(className, loader);
        } catch (Throwable ignored) {
            return null;
        }
    }

    public static XC_MethodHook.Unhook findAndHookMethod(
            String className, ClassLoader loader, String methodName, Object... parameterTypesAndCallback) {
        return findAndHookMethod(findClass(className, loader), methodName, parameterTypesAndCallback);
    }

    public static XC_MethodHook.Unhook findAndHookMethod(
            Class<?> clazz, String methodName, Object... parameterTypesAndCallback) {
        XC_MethodHook callback = callback(parameterTypesAndCallback);
        Class<?>[] types = parameterTypes(parameterTypesAndCallback);
        Method method = findMethod(clazz, methodName, types);
        if (method == null) throw new NoSuchMethodError(clazz.getName() + "#" + methodName);
        CompatRuntime.hook(method, callback);
        return new XC_MethodHook.Unhook(method, callback);
    }

    public static XC_MethodHook.Unhook findAndHookConstructor(
            Class<?> clazz, Object... parameterTypesAndCallback) {
        XC_MethodHook callback = callback(parameterTypesAndCallback);
        Class<?>[] types = parameterTypes(parameterTypesAndCallback);
        Constructor<?> constructor;
        try {
            constructor = clazz.getDeclaredConstructor(types);
            constructor.setAccessible(true);
            CompatRuntime.hook(constructor, callback);
        } catch (NoSuchMethodException error) {
            throw new NoSuchMethodError(clazz.getName() + ".<init>");
        }
        return new XC_MethodHook.Unhook(constructor, callback);
    }

    public static Method findMethodExact(
            String className, ClassLoader classLoader, String methodName, Object... parameterTypes) {
        Class<?> clazz;
        try {
            clazz = findClass(className, classLoader);
        } catch (Throwable error) {
            CompatRuntime.log("未找到类 " + className);
            throw error;
        }
        Method method = findMethod(clazz, methodName, classTypes(parameterTypes));
        if (method == null) {
            CompatRuntime.log("未找到方法 " + className + "#" + methodName);
            throw new NoSuchMethodError(className + "#" + methodName);
        }
        return method;
    }

    public static Method findMethodExactIfExists(
            String className, ClassLoader classLoader, String methodName, Object... parameterTypes) {
        try {
            return findMethodExact(className, classLoader, methodName, parameterTypes);
        } catch (Throwable ignored) {
            return null;
        }
    }

    public static Method findMethodExact(
            Class<?> clazz, String methodName, Class<?>... parameterTypes) {
        Method method = findMethod(clazz, methodName, parameterTypes);
        if (method == null) throw new NoSuchMethodError(clazz.getName() + "#" + methodName);
        return method;
    }

    public static Method findMethodExact(
            Class<?> clazz, String methodName, Object... parameterTypes) {
        Method method = findMethod(clazz, methodName, classTypes(parameterTypes));
        if (method == null) throw new NoSuchMethodError(clazz.getName() + "#" + methodName);
        return method;
    }

    public static Method findMethodExactIfExists(
            Class<?> clazz, String methodName, Object... parameterTypes) {
        try {
            return findMethodExact(clazz, methodName, parameterTypes);
        } catch (Throwable ignored) {
            return null;
        }
    }

    public static Field findField(Class<?> clazz, String fieldName) {
        Class<?> current = clazz;
        while (current != null) {
            try {
                Field field = current.getDeclaredField(fieldName);
                field.setAccessible(true);
                return field;
            } catch (NoSuchFieldException ignored) {
            }
            current = current.getSuperclass();
        }
        throw new NoSuchFieldError(clazz.getName() + "#" + fieldName);
    }

    public static Field findFieldIfExists(Class<?> clazz, String fieldName) {
        try {
            return findField(clazz, fieldName);
        } catch (Throwable ignored) {
            return null;
        }
    }

    public static Object getObjectField(Object obj, String fieldName) {
        if (obj == null) throw new NullPointerException("object is null");
        try {
            return findField(obj.getClass(), fieldName).get(obj);
        } catch (IllegalAccessException error) {
            XposedHelpers.<RuntimeException>rethrow(error);
            return null;
        }
    }

    public static void setObjectField(Object obj, String fieldName, Object value) {
        if (obj == null) throw new NullPointerException("object is null");
        try {
            findField(obj.getClass(), fieldName).set(obj, value);
        } catch (IllegalAccessException error) {
            XposedHelpers.<RuntimeException>rethrow(error);
        }
    }

    public static boolean getBooleanField(Object obj, String fieldName) {
        return ((Boolean) getFieldValue(obj, fieldName)).booleanValue();
    }

    public static void setBooleanField(Object obj, String fieldName, boolean value) {
        setFieldValue(obj, fieldName, Boolean.valueOf(value));
    }

    public static byte getByteField(Object obj, String fieldName) {
        return ((Number) getFieldValue(obj, fieldName)).byteValue();
    }

    public static void setByteField(Object obj, String fieldName, byte value) {
        setFieldValue(obj, fieldName, Byte.valueOf(value));
    }

    public static char getCharField(Object obj, String fieldName) {
        return ((Character) getFieldValue(obj, fieldName)).charValue();
    }

    public static void setCharField(Object obj, String fieldName, char value) {
        setFieldValue(obj, fieldName, Character.valueOf(value));
    }

    public static short getShortField(Object obj, String fieldName) {
        return ((Number) getFieldValue(obj, fieldName)).shortValue();
    }

    public static void setShortField(Object obj, String fieldName, short value) {
        setFieldValue(obj, fieldName, Short.valueOf(value));
    }

    public static int getIntField(Object obj, String fieldName) {
        return ((Number) getFieldValue(obj, fieldName)).intValue();
    }

    public static void setIntField(Object obj, String fieldName, int value) {
        setFieldValue(obj, fieldName, Integer.valueOf(value));
    }

    public static long getLongField(Object obj, String fieldName) {
        return ((Number) getFieldValue(obj, fieldName)).longValue();
    }

    public static void setLongField(Object obj, String fieldName, long value) {
        setFieldValue(obj, fieldName, Long.valueOf(value));
    }

    public static float getFloatField(Object obj, String fieldName) {
        return ((Number) getFieldValue(obj, fieldName)).floatValue();
    }

    public static void setFloatField(Object obj, String fieldName, float value) {
        setFieldValue(obj, fieldName, Float.valueOf(value));
    }

    public static double getDoubleField(Object obj, String fieldName) {
        return ((Number) getFieldValue(obj, fieldName)).doubleValue();
    }

    public static void setDoubleField(Object obj, String fieldName, double value) {
        setFieldValue(obj, fieldName, Double.valueOf(value));
    }

    public static Object getStaticObjectField(Class<?> clazz, String fieldName) {
        try {
            return findField(clazz, fieldName).get(null);
        } catch (IllegalAccessException error) {
            XposedHelpers.<RuntimeException>rethrow(error);
            return null;
        }
    }

    public static void setStaticObjectField(Class<?> clazz, String fieldName, Object value) {
        try {
            findField(clazz, fieldName).set(null, value);
        } catch (IllegalAccessException error) {
            XposedHelpers.<RuntimeException>rethrow(error);
        }
    }

    public static int getStaticIntField(Class<?> clazz, String fieldName) {
        return ((Number) getStaticObjectField(clazz, fieldName)).intValue();
    }

    public static void setStaticIntField(Class<?> clazz, String fieldName, int value) {
        setStaticObjectField(clazz, fieldName, Integer.valueOf(value));
    }

    public static boolean getStaticBooleanField(Class<?> clazz, String fieldName) {
        return ((Boolean) getStaticObjectField(clazz, fieldName)).booleanValue();
    }

    public static void setStaticBooleanField(Class<?> clazz, String fieldName, boolean value) {
        setStaticObjectField(clazz, fieldName, Boolean.valueOf(value));
    }

    public static Object callMethod(Object obj, String methodName, Object... args) {
        if (obj == null) throw new NullPointerException("callMethod target is null");
        Method method = findMethodBestMatch(obj.getClass(), methodName, getParameterTypes(args), args);
        return invoke(method, obj, args);
    }

    public static Object callMethod(
            Object obj, String methodName, Class<?>[] parameterTypes, Object... args) {
        if (obj == null) throw new NullPointerException("callMethod target is null");
        Method method = findMethodBestMatch(obj.getClass(), methodName, parameterTypes, args);
        return invoke(method, obj, args);
    }

    public static Object callStaticMethod(Class<?> clazz, String methodName, Object... args) {
        Method method = findMethodBestMatch(clazz, methodName, getParameterTypes(args), args);
        return invoke(method, null, args);
    }

    public static Object callStaticMethod(
            Class<?> clazz, String methodName, Class<?>[] parameterTypes, Object... args) {
        Method method = findMethodBestMatch(clazz, methodName, parameterTypes, args);
        return invoke(method, null, args);
    }

    public static Object newInstance(Class<?> clazz, Object... args) {
        return newInstance(clazz, getParameterTypes(args), args);
    }

    public static Object newInstance(Class<?> clazz, Class<?>[] parameterTypes, Object... args) {
        try {
            Constructor<?> constructor = clazz.getDeclaredConstructor(parameterTypes);
            constructor.setAccessible(true);
            return constructor.newInstance(args);
        } catch (InvocationTargetException error) {
            XposedHelpers.<RuntimeException>rethrow(error.getCause());
            return null;
        } catch (Throwable error) {
            XposedHelpers.<RuntimeException>rethrow(error);
            return null;
        }
    }

    public static Class<?>[] getParameterTypes(Object... args) {
        Class<?>[] types = new Class<?>[args == null ? 0 : args.length];
        for (int i = 0; i < types.length; i++) {
            Object value = args[i];
            if (value == null) {
                types[i] = null;
            } else if (value instanceof Class) {
                types[i] = (Class<?>) value;
            } else {
                types[i] = value.getClass();
            }
        }
        return types;
    }

    private static Object getFieldValue(Object obj, String fieldName) {
        if (obj == null) throw new NullPointerException("object is null");
        try {
            return findField(obj.getClass(), fieldName).get(obj);
        } catch (IllegalAccessException error) {
            XposedHelpers.<RuntimeException>rethrow(error);
            return null;
        }
    }

    private static void setFieldValue(Object obj, String fieldName, Object value) {
        if (obj == null) throw new NullPointerException("object is null");
        try {
            findField(obj.getClass(), fieldName).set(obj, value);
        } catch (IllegalAccessException error) {
            XposedHelpers.<RuntimeException>rethrow(error);
        }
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

    public static Method findMethodBestMatch(
            Class<?> clazz, String name, Class<?>[] types, Object[] args) {
        Method best = null;
        int bestScore = Integer.MAX_VALUE;
        Class<?> current = clazz;
        while (current != null) {
            for (Method method : current.getDeclaredMethods()) {
                if (!method.getName().equals(name)) continue;
                Class<?>[] parameters = method.getParameterTypes();
                if (parameters.length != args.length) continue;
                int score = matchScore(parameters, types, args);
                if (score >= 0 && score < bestScore) {
                    method.setAccessible(true);
                    best = method;
                    bestScore = score;
                }
            }
            current = current.getSuperclass();
        }
        if (best == null) throw new NoSuchMethodError(clazz.getName() + "#" + name);
        return best;
    }

    private static int matchScore(Class<?>[] parameters, Class<?>[] types, Object[] args) {
        int score = 0;
        for (int i = 0; i < parameters.length; i++) {
            Class<?> parameter = parameters[i];
            Class<?> type = types != null && i < types.length ? types[i] : null;
            if (type == null) {
                if (args[i] == null) {
                    if (parameter.isPrimitive()) return -1;
                    score++;
                } else {
                    type = args[i].getClass();
                }
            }
            if (type == null) continue;
            if (parameter.equals(type)) continue;
            if (compatible(parameter, type)) {
                score += 2;
            } else {
                return -1;
            }
        }
        return score;
    }

    private static boolean compatible(Class<?> parameter, Class<?> argument) {
        if (parameter.isAssignableFrom(argument)) return true;
        if (!parameter.isPrimitive()) return false;
        if (parameter == boolean.class) return argument == Boolean.class;
        if (parameter == char.class) return argument == Character.class;
        if (!Number.class.isAssignableFrom(argument)) return false;
        if (parameter == byte.class) return argument == Byte.class;
        if (parameter == short.class) return argument == Short.class || argument == Byte.class;
        if (parameter == int.class) {
            return argument == Integer.class || argument == Short.class || argument == Byte.class;
        }
        if (parameter == long.class) return Number.class.isAssignableFrom(argument);
        if (parameter == float.class) return Number.class.isAssignableFrom(argument);
        if (parameter == double.class) return Number.class.isAssignableFrom(argument);
        return false;
    }

    private static Object invoke(Method method, Object receiver, Object[] args) {
        try {
            return method.invoke(receiver, args);
        } catch (InvocationTargetException error) {
            XposedHelpers.<RuntimeException>rethrow(error.getCause());
            return null;
        } catch (Throwable error) {
            XposedHelpers.<RuntimeException>rethrow(error);
            return null;
        }
    }

    @SuppressWarnings("unchecked")
    private static <T extends Throwable> void rethrow(Throwable error) throws T {
        throw (T) error;
    }

    private static XC_MethodHook callback(Object[] values) {
        if (values.length == 0 || !(values[values.length - 1] instanceof XC_MethodHook)) {
            throw new IllegalArgumentException("missing XC_MethodHook");
        }
        return (XC_MethodHook) values[values.length - 1];
    }

    private static Class<?>[] parameterTypes(Object[] values) {
        // findAndHookMethod/findAndHookConstructor 的最后一项是回调，需要排除。
        Class<?>[] types = new Class<?>[values.length - 1];
        for (int i = 0; i < types.length; i++) {
            if (!(values[i] instanceof Class)) {
                throw new IllegalArgumentException("parameter type must be Class");
            }
            types[i] = (Class<?>) values[i];
        }
        return types;
    }

    private static Class<?>[] classTypes(Object[] values) {
        // findMethodExact 的参数类型列表没有末尾回调，不能漏掉最后一项。
        Class<?>[] types = new Class<?>[values.length];
        for (int i = 0; i < types.length; i++) {
            if (!(values[i] instanceof Class)) {
                throw new IllegalArgumentException("parameter type must be Class");
            }
            types[i] = (Class<?>) values[i];
        }
        return types;
    }

    public static Field findFirstFieldByExactType(Class<?> clazz, Class<?> type) {
        Class<?> current = clazz;
        while (current != null) {
            for (Field field : current.getDeclaredFields()) {
                if (field.getType() == type) {
                    field.setAccessible(true);
                    return field;
                }
            }
            current = current.getSuperclass();
        }
        throw new NoSuchFieldError("No field of type " + type + " in " + clazz);
    }

    public static XC_MethodHook.Unhook findAndHookConstructor(
            String className, ClassLoader loader, Object... parameterTypesAndCallback) {
        return findAndHookConstructor(findClass(className, loader), parameterTypesAndCallback);
    }

    public static Constructor<?> findConstructorExact(Class<?> clazz, Object... parameterTypes) {
        return findConstructor(clazz, classTypes(parameterTypes));
    }

    public static Constructor<?> findConstructorExact(Class<?> clazz, Class<?>... parameterTypes) {
        return findConstructor(clazz, parameterTypes == null ? new Class<?>[0] : parameterTypes);
    }

    public static Constructor<?> findConstructorExactIfExists(Class<?> clazz, Object... parameterTypes) {
        try {
            return findConstructorExact(clazz, parameterTypes);
        } catch (Throwable ignored) {
            return null;
        }
    }

    public static Constructor<?> findConstructorExact(
            String className, ClassLoader classLoader, Object... parameterTypes) {
        return findConstructor(findClass(className, classLoader), classTypes(parameterTypes));
    }

    public static Constructor<?> findConstructorExactIfExists(
            String className, ClassLoader classLoader, Object... parameterTypes) {
        try {
            return findConstructorExact(className, classLoader, parameterTypes);
        } catch (Throwable ignored) {
            return null;
        }
    }

    public static Constructor<?> findConstructorBestMatch(Class<?> clazz, Class<?>... parameterTypes) {
        Class<?>[] types = parameterTypes == null ? new Class<?>[0] : parameterTypes;
        return findConstructorBestMatch(clazz, types, new Object[types.length]);
    }

    public static Constructor<?> findConstructorBestMatch(Class<?> clazz, Object... args) {
        return findConstructorBestMatch(clazz, getParameterTypes(args), args);
    }

    public static Constructor<?> findConstructorBestMatch(
            Class<?> clazz, Class<?>[] parameterTypes, Object[] args) {
        Constructor<?> best = null;
        int bestScore = Integer.MAX_VALUE;
        for (Constructor<?> constructor : clazz.getDeclaredConstructors()) {
            Class<?>[] parameters = constructor.getParameterTypes();
            if (parameters.length != args.length) continue;
            int score = matchScore(parameters, parameterTypes, args);
            if (score >= 0 && score < bestScore) {
                constructor.setAccessible(true);
                best = constructor;
                bestScore = score;
            }
        }
        if (best == null) throw new NoSuchMethodError(clazz.getName() + ".<init>");
        return best;
    }

    private static Constructor<?> findConstructor(Class<?> clazz, Class<?>[] types) {
        try {
            Constructor<?> constructor = clazz.getDeclaredConstructor(types);
            constructor.setAccessible(true);
            return constructor;
        } catch (NoSuchMethodException error) {
            throw new NoSuchMethodError(clazz.getName() + ".<init>");
        }
    }

    public static Method[] findMethodsByExactParameters(
            Class<?> clazz, Class<?> returnType, Class<?>... parameterTypes) {
        Class<?>[] types = parameterTypes == null ? new Class<?>[0] : parameterTypes;
        List<Method> result = new ArrayList<>();
        for (Method method : clazz.getDeclaredMethods()) {
            if (returnType != null && method.getReturnType() != returnType) continue;
            if (!Arrays.equals(method.getParameterTypes(), types)) continue;
            method.setAccessible(true);
            result.add(method);
        }
        return result.toArray(new Method[0]);
    }

    public static Method findMethodBestMatch(
            Class<?> clazz, String methodName, Class<?>... parameterTypes) {
        Class<?>[] types = parameterTypes == null ? new Class<?>[0] : parameterTypes;
        return findMethodBestMatch(clazz, methodName, types, new Object[types.length]);
    }

    public static Method findMethodBestMatch(
            Class<?> clazz, String methodName, Object... args) {
        return findMethodBestMatch(clazz, methodName, getParameterTypes(args), args);
    }

    public static Class<?>[] getClassesAsArray(Class<?>... classes) {
        return classes == null ? new Class<?>[0] : classes;
    }

    public static Object getSurroundingThis(Object obj) {
        return getObjectField(obj, "this$0");
    }

    public static void setSurroundingThis(Object obj, Object surroundingThis) {
        if (obj == null) throw new NullPointerException("object is null");
        try {
            findField(obj.getClass(), "this$0").set(obj, surroundingThis);
        } catch (IllegalAccessException error) {
            XposedHelpers.<RuntimeException>rethrow(error);
        }
    }

    public static byte getStaticByteField(Class<?> clazz, String fieldName) {
        return ((Number) getStaticObjectField(clazz, fieldName)).byteValue();
    }

    public static void setStaticByteField(Class<?> clazz, String fieldName, byte value) {
        setStaticObjectField(clazz, fieldName, Byte.valueOf(value));
    }

    public static char getStaticCharField(Class<?> clazz, String fieldName) {
        return ((Character) getStaticObjectField(clazz, fieldName)).charValue();
    }

    public static void setStaticCharField(Class<?> clazz, String fieldName, char value) {
        setStaticObjectField(clazz, fieldName, Character.valueOf(value));
    }

    public static short getStaticShortField(Class<?> clazz, String fieldName) {
        return ((Number) getStaticObjectField(clazz, fieldName)).shortValue();
    }

    public static void setStaticShortField(Class<?> clazz, String fieldName, short value) {
        setStaticObjectField(clazz, fieldName, Short.valueOf(value));
    }

    public static long getStaticLongField(Class<?> clazz, String fieldName) {
        return ((Number) getStaticObjectField(clazz, fieldName)).longValue();
    }

    public static void setStaticLongField(Class<?> clazz, String fieldName, long value) {
        setStaticObjectField(clazz, fieldName, Long.valueOf(value));
    }

    public static float getStaticFloatField(Class<?> clazz, String fieldName) {
        return ((Number) getStaticObjectField(clazz, fieldName)).floatValue();
    }

    public static void setStaticFloatField(Class<?> clazz, String fieldName, float value) {
        setStaticObjectField(clazz, fieldName, Float.valueOf(value));
    }

    public static double getStaticDoubleField(Class<?> clazz, String fieldName) {
        return ((Number) getStaticObjectField(clazz, fieldName)).doubleValue();
    }

    public static void setStaticDoubleField(Class<?> clazz, String fieldName, double value) {
        setStaticObjectField(clazz, fieldName, Double.valueOf(value));
    }

    public static Object setAdditionalInstanceField(Object obj, String key, Object value) {
        if (obj == null) throw new NullPointerException("object is null");
        if (key == null) throw new NullPointerException("key is null");
        synchronized (ADDITIONAL_INSTANCE) {
            Map<String, Object> map = ADDITIONAL_INSTANCE.get(obj);
            if (map == null) {
                map = new HashMap<>();
                ADDITIONAL_INSTANCE.put(obj, map);
            }
            if (value == null) {
                Object old = map.remove(key);
                if (map.isEmpty()) ADDITIONAL_INSTANCE.remove(obj);
                return old;
            }
            return map.put(key, value);
        }
    }

    public static Object getAdditionalInstanceField(Object obj, String key) {
        if (obj == null) throw new NullPointerException("object is null");
        if (key == null) throw new NullPointerException("key is null");
        synchronized (ADDITIONAL_INSTANCE) {
            Map<String, Object> map = ADDITIONAL_INSTANCE.get(obj);
            return map == null ? null : map.get(key);
        }
    }

    public static Object removeAdditionalInstanceField(Object obj, String key) {
        if (obj == null) throw new NullPointerException("object is null");
        if (key == null) throw new NullPointerException("key is null");
        synchronized (ADDITIONAL_INSTANCE) {
            Map<String, Object> map = ADDITIONAL_INSTANCE.get(obj);
            if (map == null) return null;
            Object old = map.remove(key);
            if (map.isEmpty()) ADDITIONAL_INSTANCE.remove(obj);
            return old;
        }
    }

    private static Object staticKey(Object obj) {
        if (obj == null) throw new NullPointerException("object is null");
        return obj instanceof Class ? obj : obj.getClass();
    }

    public static Object setAdditionalStaticField(Object obj, String key, Object value) {
        return setAdditionalInstanceField(staticKey(obj), "static:" + key, value);
    }

    public static Object getAdditionalStaticField(Object obj, String key) {
        return getAdditionalInstanceField(staticKey(obj), "static:" + key);
    }

    public static Object removeAdditionalStaticField(Object obj, String key) {
        return removeAdditionalInstanceField(staticKey(obj), "static:" + key);
    }

    public static byte[] assetAsByteArray(Resources resources, String fileName) throws IOException {
        if (resources == null) throw new NullPointerException("resources is null");
        InputStream input = resources.getAssets().open(fileName);
        try {
            ByteArrayOutputStream output = new ByteArrayOutputStream();
            byte[] buffer = new byte[8192];
            int count;
            while ((count = input.read(buffer)) != -1) {
                output.write(buffer, 0, count);
            }
            return output.toByteArray();
        } finally {
            try {
                input.close();
            } catch (IOException ignored) {
            }
        }
    }

    public static String getMD5Sum(String str) throws IOException {
        try {
            MessageDigest digest = MessageDigest.getInstance("MD5");
            byte[] bytes = digest.digest(str == null ? new byte[0] : str.getBytes("UTF-8"));
            StringBuilder builder = new StringBuilder(bytes.length * 2);
            for (byte value : bytes) {
                builder.append(String.format("%02x", value & 0xff));
            }
            return builder.toString();
        } catch (java.security.NoSuchAlgorithmException error) {
            throw new IOException(error);
        }
    }

    public static int incrementMethodDepth(String method) {
        synchronized (METHOD_DEPTH) {
            Integer current = METHOD_DEPTH.get(method);
            int next = (current == null ? 0 : current) + 1;
            METHOD_DEPTH.put(method, next);
            return next;
        }
    }

    public static int decrementMethodDepth(String method) {
        synchronized (METHOD_DEPTH) {
            Integer current = METHOD_DEPTH.get(method);
            int next = current == null ? 0 : current - 1;
            if (next <= 0) METHOD_DEPTH.remove(method); else METHOD_DEPTH.put(method, next);
            return Math.max(next, 0);
        }
    }

    public static int getMethodDepth(String method) {
        synchronized (METHOD_DEPTH) {
            Integer current = METHOD_DEPTH.get(method);
            return current == null ? 0 : current;
        }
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
import java.lang.reflect.Field;

public final class XposedPluginAdapter implements ChatNotifyPlugin {
    @Override
    public void onPackageReady(PluginContext context) {
        CompatRuntime.install(context);
        try {
            Class<?> type = Class.forName("__HOOK_CLASS__", true, getClass().getClassLoader());
            Object instance;
            try {
                instance = type.getDeclaredConstructor().newInstance();
            } catch (NoSuchMethodException missing) {
                Field singleton = type.getDeclaredField("INSTANCE");
                singleton.setAccessible(true);
                instance = singleton.get(null);
            }
            if (instance instanceof IXposedHookLoadPackage) {
                String packageName = context.packageName();
                // 宿主仓库用 system 代表系统框架，Xposed 模块仍按标准包名 android 判断。
                if ("system".equals(packageName)) packageName = "android";
                XC_LoadPackage.LoadPackageParam param = new XC_LoadPackage.LoadPackageParam();
                param.packageName = packageName;
                param.processName = processName(packageName);
                param.classLoader = context.targetClassLoader();
                param.isFirstApplication = true;
                ((IXposedHookLoadPackage) instance).handleLoadPackage(param);
            }
        } catch (Throwable error) {
            XposedBridge.log(error);
            if (error instanceof RuntimeException) throw (RuntimeException) error;
            if (error instanceof Error) throw (Error) error;
            throw new RuntimeException(error);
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


LEGACY_XPOSED_ENTRY = "com.chatnotify.compat.XposedPluginAdapter"
LEGACY_XPOSED_CLASS_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+$")


def compat_source_files(xposed_entry: str) -> dict[str, str]:
    return {
        "com/chatnotify/compat/CompatRuntime.java": COMPAT_RUNTIME_JAVA,
        "com/chatnotify/compat/XposedPluginAdapter.java": XPOSED_ADAPTER_JAVA.replace("__HOOK_CLASS__", xposed_entry),
        "de/robv/android/xposed/callbacks/XCallback.java": XPOSED_CALLBACK_JAVA,
        "de/robv/android/xposed/XC_MethodHook.java": XPOSED_HOOK_JAVA,
        "de/robv/android/xposed/XC_MethodReplacement.java": XPOSED_REPLACEMENT_JAVA,
        "de/robv/android/xposed/IXposedHookLoadPackage.java": XPOSED_ENTRY_JAVA,
        "de/robv/android/xposed/callbacks/XC_LoadPackage.java": XPOSED_LOAD_JAVA,
        "de/robv/android/xposed/XposedBridge.java": XPOSED_BRIDGE_JAVA,
        "de/robv/android/xposed/XposedHelpers.java": XPOSED_HELPERS_JAVA,
    }


def build_legacy_apk_dex(original_dex: bytes, xposed_entry: str) -> bytes:
    """把带 assets/xposed_init 的经典 Xposed APK 合并为带适配层的单 dex。"""
    android_jar = find_android_jar()
    javac = find_build_tool("javac", "适配旧版 Xposed APK")
    d8 = find_build_tool("d8", "适配旧版 Xposed APK")
    with tempfile.TemporaryDirectory(prefix="chatnotify-xposed-apk-") as temp:
        root = Path(temp)
        api_source = root / "api-source"
        api_classes = root / "api-classes"
        sources = root / "sources"
        classes = root / "classes"
        dex_dir = root / "dex"
        for directory in (api_source, api_classes, sources, classes, dex_dir):
            directory.mkdir()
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
        for relative, content in compat_source_files(xposed_entry).items():
            path = sources / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        java_files = sorted(str(path) for path in sources.rglob("*.java"))
        run_build_command([
            javac, "-encoding", "UTF-8", "-source", "8", "-target", "8",
            "-bootclasspath", android_jar, "-classpath", f"{android_jar}:{api_jar}",
            "-d", str(classes), *java_files,
        ], "编译旧版 Xposed 兼容层")
        classes_jar = root / "compat.jar"
        with zipfile.ZipFile(classes_jar, "w") as jar:
            for path in sorted(classes.rglob("*.class")):
                jar.write(path, path.relative_to(classes).as_posix())
        original = root / "original.dex"
        original.write_bytes(original_dex)
        run_build_command([
            d8, "--min-api", "29", "--lib", android_jar, "--lib", str(api_jar),
            "--output", str(dex_dir), str(original), str(classes_jar),
        ], "合并旧版 Xposed 兼容层")
        dex_path = dex_dir / "classes.dex"
        if not dex_path.is_file():
            raise PublishError("旧版 Xposed 兼容层没有生成 classes.dex")
        if any(path.name != "classes.dex" for path in dex_dir.glob("classes*.dex")):
            raise PublishError("APK 合并兼容层后超过单 dex 上限（65536 方法）")
        return dex_path.read_bytes()


def normalize_source_name(name: str) -> str:
    """校验源码 zip 条目路径，拒绝绝对路径、盘符和 ..，返回用于写入临时目录的相对路径。"""
    raw = str(name).replace("\\", "/")
    if not raw or "\x00" in raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise PublishError("源码包中存在非法路径")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise PublishError("源码包中存在非法路径")
    return "/".join(parts)


def source_target(root: Path, name: str) -> Path:
    normalized = normalize_source_name(name)
    target = root.joinpath(*normalized.split("/"))
    root_resolved = root.resolve()
    target_resolved = target.resolve(strict=False)
    if root_resolved not in target_resolved.parents:
        raise PublishError("源码包路径越出临时目录")
    return target


def validate_java_package(value: str, label: str = "package/namespace") -> str:
    if value and not JAVA_PACKAGE_RE.fullmatch(value):
        raise PublishError(f"源码包的 {label} 不合法")
    return value


def is_build_source_path(name: str, suffix: str) -> bool:
    if not name.lower().endswith(suffix):
        return False
    normalized = "/" + normalize_source_name(name)
    parts = [part for part in normalized.split("/") if part]
    lowered = normalized.lower()
    if any(part.lower() in ("build", ".gradle", ".idea", ".git") for part in parts[:-1]):
        return False
    if "/de/robv/android/xposed/" in lowered or "/com/chatnotify/compat/" in lowered:
        return False
    return True

# 只参与编译、绝不能打进模块 DEX 的桩类目录/标记。
_COMPILE_ONLY_DIRS = {
    "stub_src", "stubs", "stub", "compileonly", "compile_only", "compile-only",
    "provided", "provided_src", "provided-src",
}


def is_compile_only_source(name: str, text: str = "") -> bool:
    parts = [part.lower() for part in name.replace("\\", "/").split("/") if part]
    if any(part in _COMPILE_ONLY_DIRS for part in parts[:-1]):
        return True
    lowered = text.lower()
    return "compile-only stub" in lowered or "compile only stub" in lowered or "仅用于编译" in text


def dex_defined_class_descriptors(data: bytes) -> set[str]:
    """读取 DEX class_defs，得到真正被定义进包的类描述符（用于拦截桩类泄漏）。"""
    if len(data) < 0x70 or data[:4] != b"dex\n":
        return set()
    u32 = lambda off: struct.unpack_from("<I", data, off)[0]
    string_ids_off = u32(0x3C)
    type_ids_off = u32(0x44)
    class_defs_size = u32(0x60)
    class_defs_off = u32(0x64)

    def read_uleb(off: int) -> tuple[int, int]:
        result = shift = 0
        while off < len(data):
            byte = data[off]
            off += 1
            result |= (byte & 0x7F) << shift
            if not byte & 0x80:
                break
            shift += 7
        return result, off

    def string_at(index: int) -> str:
        off = u32(string_ids_off + index * 4)
        _, pos = read_uleb(off)
        end = data.find(b"\x00", pos)
        return data[pos:end if end >= 0 else len(data)].decode("utf-8", "replace")

    def descriptor_at(type_index: int) -> str:
        return string_at(u32(type_ids_off + type_index * 4))

    defined: set[str] = set()
    for index in range(class_defs_size):
        entry = class_defs_off + index * 32
        if entry + 32 > len(data):
            break
        defined.add(descriptor_at(u32(entry)))
    return defined



def select_entry_source_closure(
    source_bytes: dict[str, bytes], native_plugin: bool, xposed_entry: str
) -> dict[str, bytes]:
    if not any(name.lower().endswith(".kt") for name in source_bytes):
        return dict(source_bytes)
    texts = {name: data.decode("utf-8", "replace") for name, data in source_bytes.items()}
    symbol_files: dict[str, set[str]] = {}
    for name, text in texts.items():
        for match in re.finditer(r"\b(?:class|interface|object)\s+(\w+)", text):
            symbol_files.setdefault(match.group(1), set()).add(name)
    roots: set[str] = set()
    entry_name = xposed_entry.rsplit(".", 1)[-1] if xposed_entry else ""
    for name, text in texts.items():
        if entry_name and re.search(r"\b(?:class|object)\s+" + re.escape(entry_name) + r"\b", text):
            roots.add(name)
        if native_plugin and "ChatNotifyPlugin" in text:
            roots.add(name)
    if not roots:
        return dict(source_bytes)
    selected = set(roots)
    queue = list(roots)
    while queue:
        name = queue.pop()
        text = texts[name]
        for symbol, files in symbol_files.items():
            if not files or name in files and len(files) == 1:
                continue
            if not re.search(r"\b" + re.escape(symbol) + r"\b", text):
                continue
            for other in files:
                if other not in selected:
                    selected.add(other)
                    queue.append(other)
    return {name: source_bytes[name] for name in sorted(selected)}


def find_kotlin_stdlib(kotlinc: str) -> str:
    candidates: list[Path] = []
    override = os.environ.get("KOTLIN_STDLIB", "").strip()
    if override:
        candidates.append(Path(override))
    kotlin_home = os.environ.get("KOTLIN_HOME", "").strip()
    if kotlin_home:
        candidates.append(Path(kotlin_home) / "lib" / "kotlin-stdlib.jar")
    compiler = Path(kotlinc).resolve()
    candidates.append(compiler.parent.parent / "lib" / "kotlin-stdlib.jar")
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    raise PublishError("服务器缺少 kotlin-stdlib.jar，无法构建 Kotlin 源码包")


def build_config_source(package: str, meta_info: dict[str, Any]) -> str:
    validate_java_package(package)
    version_name = (
        str(meta_info.get("version") or "1.0.0")
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )
    application_id = str(meta_info.get("package") or package).replace("\\", "\\\\").replace('"', '\\"')
    validate_java_package(application_id, "package")
    version_code = int(meta_info.get("versionCode") or 1)
    return (
        f"package {package};\n"
        "public final class BuildConfig {\n"
        "    public static final boolean DEBUG = false;\n"
        f'    public static final String APPLICATION_ID = "{application_id}";\n'
        f'    public static final String LIBRARY_PACKAGE_NAME = "{application_id}";\n'
        '    public static final String BUILD_TYPE = "release";\n'
        '    public static final String FLAVOR = "";\n'
        f"    public static final int VERSION_CODE = {version_code};\n"
        f'    public static final String VERSION_NAME = "{version_name}";\n'
        "}\n"
    )


def build_source_package(raw_bytes: bytes) -> tuple[dict[str, Any], bytes]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile as exc:
        raise PublishError("上传内容不是有效的源码 zip") from exc
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_SOURCE_ARCHIVE_ENTRIES:
            raise PublishError("源码包文件数量超过上限")
        entries = [
            (normalize_source_name(name), name)
            for name in archive.namelist()
            if name and not name.endswith("/") and not name.startswith("__MACOSX/")
        ]
        names = [name for name, _ in entries]
        if len(set(names)) != len(names):
            raise PublishError("源码包存在重复文件路径")
        budget = ZipReadBudget(name_map=dict(entries))
        all_source_bytes = {
            name: budget.read(archive, name, max_bytes=MAX_SOURCE_ENTRY_BYTES, label="源码文件")
            for name in names
            if is_build_source_path(name, ".java") or is_build_source_path(name, ".kt")
        }
        if not all_source_bytes:
            if any(name.lower().endswith(".kt") for name in names):
                raise PublishError("源码包里没有可用于构建的 Kotlin 源码文件")
            raise PublishError("源码包里没有找到 Java 或 Kotlin 源码文件")
        source_texts = {
            name: data.decode("utf-8", "replace") for name, data in all_source_bytes.items()
        }
        meta_info = read_source_metadata(archive, names, source_texts, budget)
    compile_only_bytes = {
        name: data for name, data in all_source_bytes.items()
        if is_compile_only_source(name, source_texts.get(name, ""))
    }
    source_bytes = {name: data for name, data in all_source_bytes.items() if name not in compile_only_bytes}
    if not source_bytes:
        raise PublishError("源码包里只有编译期桩类，没有模块源码")
    compile_texts = {
        name: data.decode("utf-8", "replace") for name, data in source_bytes.items()
    }
    native_plugin = any("ChatNotifyPlugin" in text for text in compile_texts.values())
    xposed_entry = str(meta_info.get("xposedEntry") or "").strip()
    if not native_plugin and not xposed_entry:
        raise PublishError("源码里没有找到 ChatNotifyPlugin 或 IXposedHookLoadPackage 入口，无法构建模块")

    android_jar = find_android_jar()
    javac = find_build_tool("javac", "构建源码包")
    d8 = find_build_tool("d8", "构建源码包")
    has_kotlin = any(name.lower().endswith(".kt") for name in (*source_bytes, *compile_only_bytes))
    compile_bytes = (
        select_entry_source_closure(source_bytes, native_plugin, xposed_entry)
        if any(name.lower().endswith(".kt") for name in source_bytes) else source_bytes
    )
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
        for name, data in compile_bytes.items():
            target = source_target(sources, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        if not native_plugin:
            for relative, content in compat_source_files(xposed_entry).items():
                path = sources / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")

        compile_texts = {
            name: data.decode("utf-8", "replace") for name, data in compile_bytes.items()
        }
        raw_package = str(meta_info.get("package") or "").strip()
        namespace = str(meta_info.get("namespace") or "").strip()
        validate_java_package(raw_package, "package")
        validate_java_package(namespace, "namespace")
        package_name = namespace or raw_package
        uses_build_config = any(re.search(r"\bBuildConfig\s*\.", text) for text in compile_texts.values())
        defines_build_config = any(re.search(r"\bclass\s+BuildConfig\b", text) for text in compile_texts.values())
        if uses_build_config and not defines_build_config:
            generated_dir = source_target(sources, "generated")
            if package_name:
                generated_dir = generated_dir.joinpath(*package_name.split("."))
                root_resolved = sources.resolve()
                resolved_generated = generated_dir.resolve(strict=False)
                if root_resolved not in resolved_generated.parents:
                    raise PublishError("源码包路径越出临时目录")
            generated_dir.mkdir(parents=True, exist_ok=True)
            (generated_dir / "BuildConfig.java").write_text(
                build_config_source(package_name, {**meta_info, "package": package_name}),
                encoding="utf-8",
            )

        stub_sources = root / "stub-sources"
        for name, data in compile_only_bytes.items():
            target = source_target(stub_sources, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        stub_classes = root / "stub-classes"
        stub_jar = root / "compile-only-stub.jar"
        stub_class_descriptors: set[str] = set()
        if compile_only_bytes:
            stub_classes.mkdir()
            stub_java_files = sorted(str(path) for path in stub_sources.rglob("*.java"))
            stub_kotlin_files = sorted(str(path) for path in stub_sources.rglob("*.kt"))
            if stub_kotlin_files:
                kotlinc = find_build_tool("kotlinc", "编译编译期 Kotlin 桩类")
                kotlin_stdlib = find_kotlin_stdlib(kotlinc)
                run_build_command([
                    kotlinc, "-jvm-target", "1.8",
                    "-classpath", f"{android_jar}:{kotlin_stdlib}",
                    "-d", str(stub_classes), *stub_kotlin_files, *stub_java_files,
                ], "编译编译期 Kotlin 桩类")
            if stub_java_files:
                run_build_command([
                    javac, "-encoding", "UTF-8", "-source", "8", "-target", "8",
                    "-bootclasspath", android_jar, "-classpath", android_jar,
                    "-d", str(stub_classes), *stub_java_files,
                ], "编译编译期桩类")
            with zipfile.ZipFile(stub_jar, "w") as jar:
                for path in sorted(stub_classes.rglob("*.class")):
                    rel = path.relative_to(stub_classes).as_posix()
                    jar.write(path, rel)
                    stub_class_descriptors.add("L" + rel[:-6] + ";")
        stub_classpath = f":{stub_jar}" if compile_only_bytes else ""

        java_files = sorted(str(path) for path in sources.rglob("*.java"))
        kotlin_files = sorted(str(path) for path in sources.rglob("*.kt"))
        classes_dir = root / "classes"
        classes_dir.mkdir()
        if kotlin_files:
            kotlinc = find_build_tool("kotlinc", "构建 Kotlin 源码包")
            kotlin_stdlib = find_kotlin_stdlib(kotlinc)
            kotlin_classes = root / "kotlin-classes"
            kotlin_classes.mkdir()
            kotlin_classpath = f"{android_jar}:{api_jar}:{kotlin_stdlib}{stub_classpath}"
            run_build_command([
                kotlinc, "-jvm-target", "1.8",
                "-classpath", kotlin_classpath,
                "-d", str(kotlin_classes), *kotlin_files, *java_files,
            ], "编译 Kotlin 源码包")
            if java_files:
                run_build_command([
                    javac, "-encoding", "UTF-8", "-source", "8", "-target", "8",
                    "-bootclasspath", android_jar,
                    "-classpath", f"{kotlin_classpath}:{kotlin_classes}",
                    "-d", str(classes_dir), *java_files,
                ], "编译源码包")
            for path in sorted(kotlin_classes.rglob("*.class")):
                target = classes_dir / path.relative_to(kotlin_classes)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
        else:
            run_build_command([
                javac, "-encoding", "UTF-8", "-source", "8", "-target", "8",
                "-bootclasspath", android_jar, "-classpath", f"{android_jar}:{api_jar}{stub_classpath}",
                "-d", str(classes_dir), *java_files,
            ], "编译源码包")
        classes_jar = root / "classes.jar"
        with zipfile.ZipFile(classes_jar, "w") as jar:
            for path in sorted(classes_dir.rglob("*.class")):
                jar.write(path, path.relative_to(classes_dir).as_posix())
        dex_dir = root / "dex"
        dex_dir.mkdir()
        dex_inputs = [str(classes_jar)]
        if kotlin_files:
            dex_inputs.append(kotlin_stdlib)
        d8_libs = ["--lib", android_jar, "--lib", str(api_jar)]
        if compile_only_bytes:
            d8_libs.extend(["--lib", str(stub_jar)])
        run_build_command([
            d8, "--min-api", "29", *d8_libs,
            "--output", str(dex_dir), *dex_inputs,
        ], "转换 DEX")
        dex_path = dex_dir / "classes.dex"
        if not dex_path.is_file():
            raise PublishError("源码构建没有生成 classes.dex")
        if any(path.name != "classes.dex" for path in dex_dir.glob("classes*.dex")):
            raise PublishError("源码编译后的 DEX 超过单文件上限（65536 方法）")
        dex = dex_path.read_bytes()
        leaked_stubs = stub_class_descriptors & dex_defined_class_descriptors(dex)
        if leaked_stubs:
            raise PublishError("编译期桩类被错误打包进模块 DEX：" + "、".join(sorted(leaked_stubs)))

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
    extra_meta = meta_info.get("moduleMeta") if isinstance(meta_info.get("moduleMeta"), dict) else {}
    extra_id = ""
    if extra_meta:
        extra_id = str(extra_meta.get("id") or "").strip()
        if extra_id:
            meta["id"] = extra_id
        for key in (
            "name", "summary", "description", "author", "authorLinks",
            "systems", "devices", "scopeVersions", "scopeNames", "minHost",
            "settings", "pages", "hotToggle", "hotOff", "preview",
            "openSource", "upstreamUrl", "applyHint",
        ):
            if key in extra_meta:
                meta[key] = extra_meta[key]
        if not meta.get("scope") and isinstance(extra_meta.get("scope"), list):
            meta["scope"] = extra_meta["scope"]
    meta["_idDerived"] = not bool(extra_id)
    meta["_sourceWithoutModuleJson"] = not bool(extra_meta)
    permissions = [str(item) for item in (meta_info.get("permissions") or []) if str(item).strip()]
    if permissions:
        meta["permissions"] = permissions
    meta_bytes = (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return parse_module_files(meta_bytes, dex)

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


def strip_unknown_meta_fields(meta: dict[str, Any]) -> None:
    """只保留公开元数据白名单字段；下划线开头的内部标记留给发布流程使用，不进入索引。"""
    for key in list(meta.keys()):
        if isinstance(key, str) and key.startswith("_"):
            continue
        if key not in ALLOWED_META_FIELDS:
            meta.pop(key, None)


def validate_meta(meta: dict[str, Any]) -> None:
    if "systems" not in meta and isinstance(meta.get("system"), str) and meta["system"].strip():
        meta["systems"] = [meta["system"].strip()]
    strip_unknown_meta_fields(meta)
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
    for item in scope:
        normalized = normalize_scope_value(item)
        if item != item.strip() or len(item) > 255 or (
            normalized != "system" and not SCOPE_RE.fullmatch(normalized)
        ):
            raise PublishError(f"module.json 的 scope 包含非法作用域：{item}")
    if "scopeNames" in meta:
        names = meta["scopeNames"]
        if not isinstance(names, dict):
            raise PublishError("module.json 的 scopeNames 必须是对象")
        for key in names:
            if not isinstance(key, str) or not key.strip():
                raise PublishError("module.json 的 scopeNames 键必须是非空字符串")
            normalized = normalize_scope_value(key)
            if key != key.strip() or len(key) > 255 or (
                normalized != "system" and not SCOPE_RE.fullmatch(normalized)
            ):
                raise PublishError(f"module.json 的 scopeNames 包含非法作用域：{key}")
    if "settings" in meta:
        settings = meta.get("settings")
        if not isinstance(settings, list):
            raise PublishError("module.json 的 settings 必须是数组")
        if len(settings) > MAX_SETTINGS:
            raise PublishError(f"module.json 的 settings 最多 {MAX_SETTINGS} 项")
        setting_keys: set[str] = set()
        for item in settings:
            if not isinstance(item, dict):
                raise PublishError("module.json 的 settings 每一项必须是对象")
            key = item.get("key")
            title = item.get("title")
            setting_type = item.get("type", "switch")
            if not isinstance(key, str) or not SETTING_KEY_RE.fullmatch(key):
                raise PublishError("module.json 的 settings 包含非法 key")
            if key in RESERVED_SETTING_KEYS:
                raise PublishError(f"module.json 的 settings 不能使用保留 key：{key}")
            if key in setting_keys:
                raise PublishError(f"module.json 的 settings key 重复：{key}")
            setting_keys.add(key)
            if not isinstance(title, str) or not title.strip() or len(title) > 200:
                raise PublishError(f"module.json 的 settings 标题不合法：{key}")
            if not isinstance(setting_type, str) or setting_type not in SETTING_TYPES:
                raise PublishError(f"module.json 的 settings 类型不支持：{key}")
    else:
        setting_keys = set()
    if "hotToggle" in meta and not isinstance(meta.get("hotToggle"), bool):
        raise PublishError("module.json 的 hotToggle 必须是布尔值")
    if "hotOff" in meta:
        hot_off = meta.get("hotOff")
        if not isinstance(hot_off, dict):
            raise PublishError("module.json 的 hotOff 必须是对象")
        if meta.get("hotToggle") is not True:
            raise PublishError("module.json 声明 hotOff 时必须同时设置 hotToggle: true")
        if len(hot_off) > MAX_HOT_OFF_KEYS:
            raise PublishError(f"module.json 的 hotOff 最多 {MAX_HOT_OFF_KEYS} 项")
        for key, value in hot_off.items():
            if not isinstance(key, str) or key in RESERVED_SETTING_KEYS:
                raise PublishError("module.json 的 hotOff 不能使用保留 key")
            if key not in setting_keys:
                raise PublishError(f"module.json 的 hotOff 只能覆盖已声明的设置：{key}")
            if isinstance(value, bool):
                continue
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if value != value or abs(value) > 1_000_000_000_000:
                    raise PublishError(f"module.json 的 hotOff 数值不合法：{key}")
                continue
            if isinstance(value, str) and len(value) <= MAX_HOT_OFF_STRING:
                continue
            raise PublishError(f"module.json 的 hotOff 值不合法：{key}")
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
    if "uploaderId" in meta and not norm_user_id(meta.get("uploaderId")):
        raise PublishError("module.json 的 uploaderId 必须是有效 GitHub 数字 ID")
    if "maintainers" in meta:
        maintainers = meta.get("maintainers")
        if not isinstance(maintainers, list) or any(
            not isinstance(item, dict) or not norm_user_id(item.get("id"))
            for item in maintainers
        ):
            raise PublishError("module.json 的 maintainers 必须是包含有效数字 ID 的数组")
        if len(maintainers) > MAX_MAINTAINERS:
            raise PublishError(f"module.json 的 maintainers 最多 {MAX_MAINTAINERS} 个")
    if "developers" in meta:
        developers = meta.get("developers")
        if not isinstance(developers, list) or any(
            not isinstance(item, dict) or not norm_user_id(item.get("id"))
            for item in developers
        ):
            raise PublishError("module.json 的 developers 必须是包含有效数字 ID 的数组")
        if len(developers) > MAX_DEVELOPERS:
            raise PublishError(f"module.json 的 developers 最多 {MAX_DEVELOPERS} 个")
    if "permissions" in meta:
        permissions = meta.get("permissions")
        if not isinstance(permissions, list) or any(not isinstance(item, str) or not item.strip() for item in permissions):
            raise PublishError("module.json 的 permissions 必须是字符串数组")
    if "minHost" in meta:
        min_host = meta.get("minHost")
        if isinstance(min_host, bool) or not isinstance(min_host, int) or not (0 <= min_host <= 2_000_000_000):
            raise PublishError("module.json 的 minHost 必须是非负整数")
    meta_bytes = (json.dumps(public_meta(meta), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(meta_bytes) > MAX_META_BYTES:
        raise PublishError("module.json 信息过大，超过 256KB 上限")


def public_meta(meta: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in meta.items()
        if key in ALLOWED_META_FIELDS and not str(key).startswith("_")
    }


def ensure_index_entry_size(entry: dict[str, Any]) -> None:
    raw = (json.dumps(entry, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(raw) > MAX_INDEX_ENTRY_BYTES:
        raise PublishError("模块信息过大，索引条目超过 256KB 上限")


def encode_index(index: dict[str, Any]) -> bytes:
    raw = (json.dumps(index, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(raw) > MAX_INDEX_BYTES:
        raise PublishError("模块索引超过 2MB 上限，无法写入")
    return raw


def build_canonical_package(meta: dict[str, Any], dex: bytes) -> bytes:
    if len(dex) > MAX_DEX_BYTES:
        raise PublishError("classes.dex 超过 12MB 上限")
    buf = io.BytesIO()
    meta_bytes = (json.dumps(public_meta(meta), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(meta_bytes) > MAX_MODULE_JSON_BYTES:
        raise PublishError("module.json 超过 256KB 上限")
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("module.json", meta_bytes)
        archive.writestr("classes.dex", dex)
    canonical = buf.getvalue()
    if len(canonical) > MAX_MODULE_BYTES:
        raise PublishError("生成的模块包超过 16MB 上限")
    return canonical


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
    if not release_signing.verify_index(index):
        raise PublishError("线上模块索引签名校验失败，已拒绝继续发布")
    return index


def gitee_request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: int = 60,
) -> requests.Response:
    if not GITEE_TOKEN:
        raise PublishError("服务端未配置 GITEE_TOKEN，无法发布到模块仓库")
    headers = {
        "Authorization": f"Bearer {GITEE_TOKEN}",
        "Accept": "application/json",
    }
    url = f"{GITEE_API}/repos/{GITEE_REPO}/{path.lstrip('/')}"
    attempts = 3 if method.upper() == "GET" else 1
    last_error: requests.RequestException | None = None
    for attempt in range(attempts):
        try:
            response = requests.request(
                method,
                url,
                params=params,
                headers=headers,
                json=payload,
                timeout=timeout,
            )
        except requests.RequestException as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(2 * (attempt + 1))
                continue
            raise
        if method.upper() == "GET" and is_retryable_gitee_status(response.status_code) and attempt + 1 < attempts:
            time.sleep(2 * (attempt + 1))
            continue
        return response
    raise last_error or PublishError("Gitee 请求失败")


def git_blob_sha(content: bytes) -> str:
    return hashlib.sha1(f"blob {len(content)}\0".encode("ascii") + content).hexdigest()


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
    return PublishError(
        f"{action}失败（HTTP {response.status_code}）"
        f"{': ' + security_utils.redact_secrets(message) if message else ''}"
    )


def _sanitize_git_output(text: str) -> str:
    value = security_utils.redact_secrets(text or "")
    if GITEE_TOKEN:
        value = value.replace(GITEE_TOKEN, "***")
    value = re.sub(r"https://[^@\s]+@gitee\.com/", "https://***@gitee.com/", value)
    value = " ".join(value.split())
    return value[-400:]


def put_file_via_git(path: str, content: bytes, message: str) -> None:
    """大文件走 Git 推送写入，避免 Gitee contents API 上传超时。"""
    try:
        if get_file_sha(path) == git_blob_sha(content):
            return
    except (requests.RequestException, PublishError):
        pass
    if not GITEE_TOKEN:
        raise PublishError("服务端未配置 GITEE_TOKEN，无法发布到模块仓库")
    git_url = f"https://oauth2:{quote(GITEE_TOKEN, safe='')}@gitee.com/{GITEE_REPO}.git"
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    last_error = ""
    for attempt in range(GIT_PUSH_ATTEMPTS):
        workdir = tempfile.mkdtemp(prefix="gitee-git-put-")
        try:
            def run_git(args: list[str], *, use_dir: bool = True, timeout: int = GIT_PUSH_TIMEOUT) -> subprocess.CompletedProcess[str]:
                command = ["git", "-C", workdir, *args] if use_dir else ["git", *args]
                return subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=env)

            clone = run_git(
                [
                    "clone", "--quiet", "--filter=blob:none", "--no-checkout",
                    "--depth", "1", "--single-branch", "--branch", GITEE_BRANCH, git_url, workdir,
                ],
                use_dir=False,
            )
            if clone.returncode != 0:
                last_error = _sanitize_git_output(clone.stderr or clone.stdout)
            else:
                read_tree = run_git(["read-tree", "HEAD"])
                if read_tree.returncode != 0:
                    last_error = _sanitize_git_output(read_tree.stderr or read_tree.stdout)
                    continue
                target = Path(workdir) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
                add = run_git(["add", "--", path])
                if add.returncode != 0:
                    last_error = _sanitize_git_output(add.stderr or add.stdout)
                else:
                    commit = run_git(
                        [
                            "-c", "user.name=chatnotify-bot",
                            "-c", "user.email=chatnotify-bot@gitee.com",
                            "commit", "--quiet", "-m", message, "--", path,
                        ]
                    )
                    if commit.returncode != 0:
                        last_error = _sanitize_git_output(commit.stderr or commit.stdout)
                        try:
                            if get_file_sha(path) == git_blob_sha(content):
                                return
                        except (requests.RequestException, PublishError):
                            pass
                    else:
                        push = run_git(["push", "--quiet", "origin", f"HEAD:{GITEE_BRANCH}"])
                        if push.returncode == 0:
                            return
                        last_error = _sanitize_git_output(push.stderr or push.stdout)
        except subprocess.TimeoutExpired:
            last_error = f"Git 操作超时（{GIT_PUSH_TIMEOUT} 秒）"
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        if attempt + 1 < GIT_PUSH_ATTEMPTS:
            time.sleep(3 * (attempt + 1))
    raise PublishError(f"经 Git 写入 {path} 失败：{last_error or '未知错误'}")


def delete_file_via_git(path: str, message: str) -> None:
    """经 Git 推送删除文件，避免 Gitee contents DELETE 接口排队超时。"""
    try:
        if get_file_sha(path) is None:
            return
    except (requests.RequestException, PublishError):
        pass
    if not GITEE_TOKEN:
        raise PublishError("服务端未配置 GITEE_TOKEN，无法更新模块仓库")
    git_url = f"https://oauth2:{quote(GITEE_TOKEN, safe='')}@gitee.com/{GITEE_REPO}.git"
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    last_error = ""
    for attempt in range(GIT_PUSH_ATTEMPTS):
        workdir = tempfile.mkdtemp(prefix="gitee-git-delete-")
        try:
            def run_git(args: list[str], *, use_dir: bool = True, timeout: int = GIT_PUSH_TIMEOUT) -> subprocess.CompletedProcess[str]:
                command = ["git", "-C", workdir, *args] if use_dir else ["git", *args]
                return subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=env)

            clone = run_git(
                [
                    "clone", "--quiet", "--filter=blob:none", "--no-checkout",
                    "--depth", "1", "--single-branch", "--branch", GITEE_BRANCH, git_url, workdir,
                ],
                use_dir=False,
            )
            if clone.returncode != 0:
                last_error = _sanitize_git_output(clone.stderr or clone.stdout)
            else:
                read_tree = run_git(["read-tree", "HEAD"])
                if read_tree.returncode != 0:
                    last_error = _sanitize_git_output(read_tree.stderr or read_tree.stdout)
                    continue
                remove = run_git(["update-index", "--force-remove", "--", path])
                if remove.returncode != 0:
                    last_error = _sanitize_git_output(remove.stderr or remove.stdout)
                else:
                    commit = run_git(
                        [
                            "-c", "user.name=chatnotify-bot",
                            "-c", "user.email=chatnotify-bot@gitee.com",
                            "commit", "--quiet", "-m", message,
                        ]
                    )
                    if commit.returncode != 0:
                        last_error = _sanitize_git_output(commit.stderr or commit.stdout)
                        try:
                            if get_file_sha(path) is None:
                                return
                        except (requests.RequestException, PublishError):
                            pass
                    else:
                        push = run_git(["push", "--quiet", "origin", f"HEAD:{GITEE_BRANCH}"])
                        if push.returncode == 0:
                            return
                        last_error = _sanitize_git_output(push.stderr or push.stdout)
        except subprocess.TimeoutExpired:
            last_error = f"Git 操作超时（{GIT_PUSH_TIMEOUT} 秒）"
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        if attempt + 1 < GIT_PUSH_ATTEMPTS:
            time.sleep(3 * (attempt + 1))
    raise PublishError(f"经 Git 删除 {path} 失败：{last_error or '未知错误'}")


def _put_file_via_api(path: str, content: bytes, message: str) -> None:
    """经 Gitee contents API 写入文件，超时或 5xx 时按最新 sha 重试。"""
    expected_blob = git_blob_sha(content)
    encoded = base64.b64encode(content).decode("ascii")
    last_error: Exception | None = None
    last_response: requests.Response | None = None
    for attempt in range(MAX_GITEE_ATTEMPTS):
        try:
            sha = get_file_sha(path)
        except requests.RequestException as exc:
            last_error = exc
            if attempt + 1 < MAX_GITEE_ATTEMPTS:
                time.sleep(3 * (attempt + 1))
                continue
            break
        if sha == expected_blob:
            return
        payload: dict[str, Any] = {
            "content": encoded,
            "message": message,
            "branch": GITEE_BRANCH,
        }
        if sha:
            payload["sha"] = sha
        try:
            response = gitee_request(
                "PUT" if sha else "POST",
                f"contents/{quote(path, safe='')}",
                payload=payload,
                timeout=GITEE_WRITE_TIMEOUT,
            )
        except requests.RequestException as exc:
            last_error = exc
            try:
                if get_file_sha(path) == expected_blob:
                    return
            except requests.RequestException:
                pass
            if attempt + 1 < MAX_GITEE_ATTEMPTS:
                time.sleep(3 * (attempt + 1))
                continue
            break
        if response.status_code in (200, 201):
            return
        last_response = response
        last_error = publish_api_error(f"写入 {path} ", response)
        if is_retryable_gitee_status(response.status_code) and attempt + 1 < MAX_GITEE_ATTEMPTS:
            try:
                if get_file_sha(path) == expected_blob:
                    return
            except requests.RequestException:
                pass
            time.sleep(3 * (attempt + 1))
            continue
        raise last_error
    if isinstance(last_error, requests.RequestException):
        raise PublishError(
            f"写入 {path} 失败：网络请求超时/异常，已重试 {MAX_GITEE_ATTEMPTS} 次："
            f"{security_utils.safe_exception_text(last_error)}"
        )
    if last_error is not None:
        raise last_error
    if last_response is not None:
        raise publish_api_error(f"写入 {path} ", last_response)
    raise PublishError(f"写入 {path} 失败：已重试 {MAX_GITEE_ATTEMPTS} 次仍未成功")


def put_file(path: str, content: bytes, message: str) -> None:
    """写入仓库文件；大文件走 Git 推送，小文件直接走 contents API，Git 失败时小文件回退 API。"""
    if len(content) >= GIT_PUSH_THRESHOLD:
        try:
            put_file_via_git(path, content, message)
            return
        except PublishError:
            if len(content) > API_FALLBACK_MAX_BYTES:
                raise
    _put_file_via_api(path, content, message)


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
                online_index = index_response.json()
                items = online_index.get("modules", []) if isinstance(online_index, dict) else []
                found = next((item for item in items if isinstance(item, dict) and item.get("id") == module_id), None)
                expected_sha256 = hashlib.sha256(zip_bytes).hexdigest()
                if (
                    release_signing.verify_index(online_index)
                    and found
                    and found.get("versionCode") == version_code
                    and found.get("md5") == expected_md5
                    and found.get("sha256") == expected_sha256
                    and release_signing.verify_module_entry(found)
                ):
                    zip_response = requests.get(
                        f"{DOWNLOAD_BASE}/{module_id}.zip",
                        params={"t": int(time.time() * 1000) + attempt},
                        timeout=60,
                    )
                    if (
                        zip_response.status_code == 200
                        and hashlib.md5(zip_response.content).hexdigest() == expected_md5
                        and hashlib.sha256(zip_response.content).hexdigest() == expected_sha256
                    ):
                        return
                    last_error = f"模块包回读校验失败（HTTP {zip_response.status_code}）"
                else:
                    last_error = "线上索引尚未更新到新版本"
            else:
                last_error = f"线上索引回读失败（HTTP {index_response.status_code}）"
        except (requests.RequestException, ValueError) as exc:
            last_error = f"线上回读异常：{security_utils.safe_exception_text(exc)}"
        time.sleep(min(5 * (attempt + 1), 20))
    raise PublishError(last_error)


def enforce_hot_toggle_policy(meta: dict[str, Any], existing: dict[str, Any] | None) -> None:
    """支持热切换可跳过杀作用域进程，只有管理员或原本已获准热切换的模块才能新增/开启。"""
    if meta.get("hotToggle") is not True:
        return
    if isinstance(existing, dict) and existing.get("hotToggle") is True:
        return
    if is_admin_user_id(current_actor_id()):
        return
    raise PublishError("仅管理员可以新增或开启支持热切换的扩展模块")


def publish(meta: dict[str, Any], dex: bytes, changelog: str) -> dict[str, Any]:
    validate_meta(meta)
    canonical = build_canonical_package(meta, dex)
    if len(canonical) > MAX_MODULE_BYTES:
        raise PublishError("生成的模块包超过 16MB 上限")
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
        actor_id = current_actor_id()
        if not actor_id:
            raise PublishError("缺少操作者 GitHub 数字 ID，无法确认更新权限，已拒绝写入")
        existing_uploader = norm_user_id(existing.get("uploaderId"))
        meta_uploader = norm_user_id(meta.get("uploaderId"))
        authorized = update_authorized_ids(existing)
        # 查重阶段已把线上身份与解析出的原始开源开发者写回 meta；仅 uploaderId 对齐时采信，防伪造身份。
        if existing_uploader and meta_uploader == existing_uploader:
            authorized |= update_authorized_ids(meta)
        if not is_admin_user_id(actor_id) and actor_id not in authorized:
            raise PublishError(
                "无权更新已有模块：仅原上传者、原始开源模块开发者、管理员显式绑定的维护者或站点管理员可以更新"
            )
    enforce_hot_toggle_policy(meta, existing)
    normalized_log = normalize_changelog(changelog)
    if not normalized_log:
        normalized_log = normalize_changelog(str(meta.get("updateLog") or ""))
    if not normalized_log:
        normalized_log = f"1. 发布 {version}"

    if not existing and not normalize_developers(meta.get("developers")):
        developers = resolve_upstream_developers(meta.get("upstreamUrl"))
        if developers:
            meta["developers"] = developers
    clean_meta = public_meta(meta)
    entry = {k: v for k, v in clean_meta.items() if k not in ("size", "md5", "downloadUrl", "updateLog")}
    entry["scope"] = entry.get("scope", [])
    entry["updateLog"] = normalized_log
    entry["size"] = len(canonical)
    entry["md5"] = file_md5
    entry = release_signing.sign_module_entry(entry, canonical)
    entry["downloadUrl"] = f"{DOWNLOAD_BASE}/{module_id}.zip"
    if existing:
        identity = identity_from_entry(existing)
        identity.update(identity_from_entry(meta))
        for key in IDENTITY_KEYS:
            entry.pop(key, None)
        entry.update(identity)
        entry_index = modules.index(existing)
        modules[entry_index] = entry
    else:
        modules.append(entry)
    ensure_index_entry_size(entry)
    index["updatedAt"] = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    release_signing.sign_index(index)
    index_bytes = encode_index(index)

    message = f"自动发布扩展模块 {module_id} {version} ({version_code})"
    put_file(f"source/{module_id}/module.json", (json.dumps(clean_meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), message)
    put_file(f"source/{module_id}/classes.dex", dex, message)
    put_file(f"modules/{module_id}.zip", canonical, message)
    put_file("modules.json", index_bytes, message)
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


APPROVAL_LABEL = "通过"
REJECT_LABEL = "已驳回"
REVIEW_MARKER = "<!-- chatnotify-review -->"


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
        print(f"GitHub API request failed: {security_utils.safe_exception_text(exc)}", file=sys.stderr)
        return None


def github_event_payload() -> dict[str, Any]:
    """读取触发本次 workflow 的事件快照，避免审核后 Issue 被改写造成 TOCTOU。"""
    path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_issue_context() -> dict[str, Any]:
    event = github_event_payload()
    snapshot = event.get("issue") if isinstance(event.get("issue"), dict) else None
    if snapshot:
        return snapshot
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
        "title": os.environ.get("ISSUE_TITLE", ""),
        "body": os.environ.get("ISSUE_BODY", ""),
        "user": {
            "login": os.environ.get("ISSUE_AUTHOR", ""),
            "id": os.environ.get("ISSUE_AUTHOR_ID", ""),
        },
        "labels": [],
    }


def issue_author_identity(issue: dict[str, Any]) -> tuple[str, str]:
    user = issue.get("user") if isinstance(issue.get("user"), dict) else {}
    login = str(user.get("login") or os.environ.get("ISSUE_AUTHOR", "")).strip().lstrip("@")
    author_id = norm_user_id(user.get("id")) or norm_user_id(os.environ.get("ISSUE_AUTHOR_ID"))
    return login, author_id


def require_owner_identity(issue: dict[str, Any], action: str) -> str:
    login, author_id = issue_author_identity(issue)
    actor_id = current_actor_id()
    if not author_id or not actor_id or author_id != OWNER_ID or actor_id != OWNER_ID:
        actor = login or str(os.environ.get("ACTOR") or "未知").strip()
        raise PublishError(
            f"仅管理员账号 @{OWNER_LOGIN} 可以{action}（当前提交账号：@{actor}）"
        )
    return login or OWNER_LOGIN


def enforce_upload_actor(issue: dict[str, Any]) -> tuple[str, str]:
    login, author_id = issue_author_identity(issue)
    actor_id = current_actor_id()
    if not author_id or not actor_id:
        raise PublishError("缺少 GitHub 身份编号，无法确认上传者或操作者身份，已驳回")
    if actor_id != author_id and actor_id != OWNER_ID:
        raise PublishError(f"提交操作账号不是本 Issue 的作者，只有管理员 @{OWNER_LOGIN} 可以代为编辑发布")
    if login:
        os.environ["ISSUE_AUTHOR"] = login
    os.environ["ISSUE_AUTHOR_ID"] = author_id
    return login or str(os.environ.get("ISSUE_AUTHOR") or "").strip(), author_id


def github_actor_is_owner(value: Any) -> bool:
    return is_admin_user_id(value)


def github_owner_decision(issue: dict[str, Any]) -> str | None:
    payload = github_event_payload()
    event = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    action = os.environ.get("GITHUB_EVENT_ACTION", "").strip() or str(payload.get("action") or "").strip()
    if not github_actor_is_owner(current_actor_id()):
        return None
    labels = issue.get("labels") or []
    label_names = {
        str(label.get("name") or "").strip()
        for label in labels
        if isinstance(label, dict)
    }
    if event == "issue_comment":
        # 只使用事件快照里的评论和 Issue，不再回查实时接口，防止审核后改写表单触发 TOCTOU。
        comment = payload.get("comment") if isinstance(payload.get("comment"), dict) else None
        if comment is None:
            comment_id = os.environ.get("GITHUB_COMMENT_ID", "").strip()
            if not comment_id:
                return None
            comment = {"user": {"id": current_actor_id()}, "body": ""}
        user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
        if not github_actor_is_owner(user.get("id")):
            return None
        body = str(comment.get("body") or "")
        if re.search(r"(?:^|\s)/(?:驳回|reject)(?=\s|$)", body):
            return "reject"
        if re.search(r"(?:^|\s)/(?:通过|approve)(?=\s|$)", body):
            return "approve"
        return None
    if event == "issues" and action == "labeled" and APPROVAL_LABEL in label_names:
        return "approve"
    return None


def ensure_label(name: str, color: str, description: str) -> None:
    encoded = quote(name, safe="")
    response = github_api("GET", f"labels/{encoded}")
    if response is not None and response.status_code == 404:
        github_api(
            "POST",
            "labels",
            json_body={"name": name, "color": color, "description": description},
        )


def remove_label(name: str) -> None:
    issue = os.environ.get("ISSUE_NUMBER", "").strip()
    if not issue:
        return
    github_api("DELETE", f"issues/{issue}/labels/{quote(name, safe='')}")


def github_post_review(body: str) -> None:
    issue = os.environ.get("ISSUE_NUMBER", "").strip()
    if not issue or not os.environ.get("GITHUB_TOKEN", "").strip() or not os.environ.get("GITHUB_REPOSITORY", "").strip():
        return
    full_body = f"{REVIEW_MARKER}\n{security_utils.redact_secrets(body)}"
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


def github_close_issue(reason: str = "completed") -> None:
    issue = os.environ.get("ISSUE_NUMBER", "").strip()
    if not issue:
        return
    github_api(
        "PATCH",
        f"issues/{issue}",
        json_body={"state": "closed", "state_reason": reason},
    )


def format_pending_review(meta: dict[str, Any], uploader: str) -> str:
    scope = "、".join(str(item) for item in (meta.get("scope") or [])) or "未填写"
    return (
        "## 模块待审核\n\n"
        f"- 模块：{meta.get('name')}（`{meta.get('id')}`）\n"
        f"- 版本：{meta.get('version')}（{meta.get('versionCode')}）\n"
        f"- 入口：`{meta.get('entry')}`\n"
        f"- 作用域：{scope}\n"
        f"- 上传者：{uploader or '未知'}\n\n"
        "### 审核发布\n\n"
        f"当前未发布。请管理员在「对话通知 → 扩展模块 → 测试版 → 审核」操作，"
        f"或在本 Issue 回复 `/通过` 或 `/驳回`；仅 GitHub 账号 `{OWNER_LOGIN}` 的指令生效。"
    )


def format_final_success(result: dict[str, Any]) -> str:
    return (
        "## 模块发布成功\n\n"
        f"- 模块：{result['name']}（`{result['id']}`）\n"
        f"- 版本：{result['version']}（{result['versionCode']}）\n"
        f"- 大小：{result['size']} 字节\n"
        f"- MD5：`{result['md5']}`\n"
        f"- 测试版包：{result['downloadUrl']}\n\n"
        "已通过管理员审核并回读线上索引和模块包校验通过。回到「对话通知 → 扩展模块 → 测试版」下拉刷新即可看到。"
    )


def cleanup_rejected_files(module_id: str, channel: str, reason: str) -> dict[str, Any]:
    """驳回时只清理本次上传可能留下的孤儿文件，绝不删除已存在的模块或文件。"""
    if not module_id:
        return {"ok": True, "skipped": True, "moduleId": "", "channel": channel, "entryRemoved": False, "deleted": []}
    try:
        import atomic_index
        import module_files

        pub = sys.modules[__name__]
        module_files.configure_repo(pub, channel)
        index, _sha = atomic_index.read_live_index(pub)
        if any(isinstance(item, dict) and item.get("id") == module_id for item in index.get("modules", [])):
            return {
                "ok": True,
                "preservedExisting": True,
                "moduleId": module_id,
                "channel": channel,
                "entryRemoved": False,
                "deleted": [],
            }
        result = module_files.cleanup_module(pub, channel, module_id, reason, remove_index=False)
        result["ok"] = True
        return result
    except Exception as exc:  # noqa: BLE001 - 驳回结果必须返回并说明清理失败
        safe = security_utils.safe_exception_text(exc)
        print(f"cleanup rejected module failed: {safe}", file=sys.stderr)
        return {"ok": False, "moduleId": module_id, "channel": channel, "error": safe}


def format_cleanup_result(cleanup: dict[str, Any] | None) -> list[str]:
    if not cleanup or cleanup.get("skipped"):
        return []
    if cleanup.get("preservedExisting"):
        return [
            "",
            "### 已有模块已保留",
            "",
            f"- 检测到模块 `{cleanup.get('moduleId') or ''}` 已存在，本次驳回不会删除或修改原模块及文件。",
        ]
    if cleanup.get("ok"):
        deleted = cleanup.get("deleted") or []
        return [
            "",
            "### 残留文件清理",
            "",
            f"- 已清理模块 `{cleanup.get('moduleId') or ''}` 的残留文件 {len(deleted)} 个"
            + ("（并已移除仓库索引条目）" if cleanup.get("entryRemoved") else ""),
        ]
    return [
        "",
        "### 残留文件清理",
        "",
        f"- 清理失败：{cleanup.get('error') or '未知错误'}，请管理员手动检查对应模块仓库。",
    ]


def format_rejected(
    reason: str = "",
    cleanup: dict[str, Any] | None = None,
    *,
    automatic: bool = False,
) -> str:
    if automatic:
        head = "## 模块已驳回\n\n自动检测到高风险内容，已驳回本次上传，不会发布到测试版。"
    else:
        head = f"## 模块已驳回\n\n管理员 @{OWNER_LOGIN} 已驳回本次上传，不会发布到测试版。"
    lines = [head]
    if reason:
        lines.extend(["", f"- 驳回原因：{security_utils.redact_secrets(reason)}"])
    lines.extend(format_cleanup_result(cleanup))
    lines.extend(["", "修改后可重新提交上传 Issue。"])
    return "\n".join(lines)


def handle_module_rejected(
    module_id: str,
    channel: str,
    reason: str,
    *,
    automatic: bool = True,
) -> dict[str, Any]:
    ensure_label(REJECT_LABEL, "CF222E", "驳回的上传模块")
    remove_label(APPROVAL_LABEL)
    cleanup = cleanup_rejected_files(module_id, channel, reason)
    github_post_review(format_rejected(reason, cleanup, automatic=automatic))
    github_close_issue("not_planned")
    return cleanup


def extract_module_id_from_issue(issue_context: dict[str, Any]) -> str:
    issue_body = str(issue_context.get("body") or "")
    urls = extract_attachment_urls(issue_body)
    for url in urls:
        try:
            data = download_attachment(url, os.environ.get("GITHUB_TOKEN", ""))
            meta, _dex = parse_upload(data)
            module_id = str(meta.get("id") or "").strip()
            if ID_RE.fullmatch(module_id):
                return module_id
        except Exception:  # noqa: BLE001 - 驳回时尽量识别编号，解析失败不阻塞驳回
            continue
    return ""


def github_comment_failure(error: str) -> None:
    body = (
        "## 模块发布失败\n\n"
        f"{security_utils.redact_secrets(error) or '未知错误'}\n\n"
        "修正源码、模块包或表单内容后，可编辑本 Issue 重新触发；也可以新建上传 Issue。"
    )
    github_post_review(body)


def main() -> int:
    package_path = os.environ.get("MODULE_PACKAGE_PATH", "")
    try:
        issue_context = load_issue_context()
        author, _author_id = enforce_upload_actor(issue_context)
        decision = github_owner_decision(issue_context)
        if decision == "reject":
            module_id = extract_module_id_from_issue(issue_context)
            cleanup = cleanup_rejected_files(module_id, "beta", "管理员驳回")
            ensure_label(REJECT_LABEL, "CF222E", "驳回的上传模块")
            remove_label(APPROVAL_LABEL)
            github_post_review(format_rejected("管理员驳回", cleanup, automatic=False))
            github_close_issue("not_planned")
            print(json.dumps({"rejected": True, "cleanup": cleanup}, ensure_ascii=False))
            return 0
        issue_body = str(issue_context.get("body") or os.environ.get("ISSUE_BODY", ""))
        changelog = issue_section(issue_body, "更新日志") if issue_body else os.environ.get("MODULE_CHANGELOG", "")
        if package_path:
            meta, dex = parse_upload(Path(package_path).read_bytes())
        else:
            urls = extract_attachment_urls(issue_body)
            if not urls:
                raise PublishError("没有在「模块包」栏找到 GitHub 附件链接，请上传 zip（APK 请先打成 zip）后再提交")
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
            }, ensure_ascii=False))
            return 0
        if decision != "approve":
            ensure_label(APPROVAL_LABEL, "0E8A16", "审核通过后发布扩展模块")
            github_post_review(format_pending_review(meta, author))
            print(json.dumps({
                "pendingReview": True,
                "id": meta["id"],
                "name": meta["name"],
                "version": meta["version"],
                "versionCode": meta["versionCode"],
            }, ensure_ascii=False))
            return 0
        try:
            result = publish(meta, dex, changelog)
        finally:
            remove_label(APPROVAL_LABEL)
        github_post_review(format_final_success(result))
        github_close_issue("completed")
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except ModuleRejected as exc:
        cleanup = handle_module_rejected(exc.module_id, exc.channel, exc.reason, automatic=True)
        print(json.dumps({"rejected": True, "moduleId": exc.module_id, "reason": exc.reason, "cleanup": cleanup}, ensure_ascii=False))
        return 0
    except PublishError as exc:
        message = security_utils.safe_exception_text(exc)
        github_comment_failure(message)
        print(f"publish failed: {message}", file=sys.stderr)
        return 1
    except requests.RequestException as exc:
        message = f"网络请求失败：{security_utils.safe_exception_text(exc)}"
        github_comment_failure(message)
        print(message, file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - workflow must report a clean status to the issue
        message = f"处理模块包时出现异常：{security_utils.safe_exception_text(exc)}"
        github_comment_failure(message)
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
