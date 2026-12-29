#!/usr/bin/env python3
"""模块包留空时，从「原始开源链接」自动拉取 Release 附件或仓库源码用于上传适配。"""

from __future__ import annotations

import io
import os
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

import requests

import publish_module as base

LINK_PREFIX = "chatnotify-open-source:"
GITHUB_API = "https://api.github.com"
MAX_BYTES = base.MAX_UPLOAD_BYTES


def _extend_xposed_helpers() -> None:
    """补齐常见 XposedHelpers 重载，方便从开源链接直接编译标准 Xposed 源码。"""
    marker = "    public static Set<Object> findAndHookConstructor(\n            Class<?> clazz, Object... parameterTypesAndCallback) {"
    if "Class<?> clazz, ClassLoader loader, String methodName" in base.XPOSED_HELPERS_JAVA:
        return
    if marker not in base.XPOSED_HELPERS_JAVA:
        return
    extra = """
    public static Set<Object> findAndHookMethod(Class<?> clazz, ClassLoader loader, String methodName, Object... parameterTypesAndCallback) {
        return findAndHookMethod(clazz, methodName, parameterTypesAndCallback);
    }

    public static Set<Object> findAndHookConstructor(String className, ClassLoader loader, Object... parameterTypesAndCallback) {
        return findAndHookConstructor(findClass(className, loader), parameterTypesAndCallback);
    }

    public static Set<Object> findAndHookConstructor(Class<?> clazz, ClassLoader loader, Object... parameterTypesAndCallback) {
        return findAndHookConstructor(clazz, parameterTypesAndCallback);
    }

"""
    base.XPOSED_HELPERS_JAVA = base.XPOSED_HELPERS_JAVA.replace(marker, extra + marker, 1)


_extend_xposed_helpers()


def source_link_from_body(body: str) -> str:
    text = base.clean_issue_text(base.issue_section(body, "原始开源链接"))
    urls = [url.rstrip(".,;!?，。；！？、）)]") for url in base.URL_RE.findall(text)]
    return urls[0] if urls else ""


def _headers(token: str) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "ChatNotify-Module-Intake",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


GITHUB_REDIRECT_HOSTS = {
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "raw.githubusercontent.com",
    "github-releases.githubusercontent.com",
    "codeload.github.com",
}


def _is_github_download_url(value: str, redirect: bool) -> bool:
    try:
        parsed = urlparse(str(value or "").strip())
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.fragment:
        return False
    path = unquote(parsed.path)
    if "\\" in path or ".." in path.split("/"):
        return False
    if host in ("github.com", "www.github.com"):
        return bool(re.match(r"^/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(?:releases/download|archive)(?:/|$)", path))
    if host == "codeload.github.com":
        return bool(re.match(r"^/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(?:zip|tar)/(?:refs/(?:heads|tags)/|)", path))
    return redirect and host in GITHUB_REDIRECT_HOSTS


def _is_gitee_download_url(value: str, redirect: bool) -> bool:
    try:
        parsed = urlparse(str(value or "").strip())
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.fragment:
        return False
    path = unquote(parsed.path)
    if "\\" in path or ".." in path.split("/"):
        return False
    if host not in ("gitee.com", "www.gitee.com"):
        return False
    if redirect:
        return True
    return bool(re.match(r"^/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/releases/download(?:/|$)", path))


def _download(url: str, validator, label: str) -> bytes:
    return base.download_safe_url(
        url,
        validator,
        label=label,
        timeout=150,
        max_bytes=MAX_BYTES,
    )


def _validate_candidate(data: bytes, label: str) -> bytes:
    try:
        base.parse_upload(data)
    except base.PublishError as exc:
        raise base.PublishError(f"{label}无法自动构建：{exc}") from exc
    return data


def _github_repo(parts: list[str]) -> tuple[str, str] | None:
    if len(parts) < 2:
        return None
    owner = parts[0]
    repo = parts[1][:-4] if parts[1].endswith(".git") else parts[1]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner) or not re.fullmatch(r"[A-Za-z0-9_.-]+", repo):
        return None
    if owner in (".", "..") or repo in (".", ".."):
        return None
    return owner, repo


def _pick_asset(assets: list[dict]) -> list[dict]:
    picked = []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "").lower()
        url = str(asset.get("browser_download_url") or "").strip()
        if url and name.endswith((".apk", ".zip")):
            picked.append({"name": name, "url": url, "rank": 0 if name.endswith(".apk") else 1})
    return sorted(picked, key=lambda item: (item["rank"], item["name"]))


def _fetch_github(link: str, token: str) -> bytes:
    parsed = urlparse(link)
    parts = [part for part in parsed.path.split("/") if part]
    repo_info = _github_repo(parts)
    if repo_info is None:
        raise base.PublishError("「原始开源链接」不是有效的 GitHub 仓库链接")
    owner, repo = repo_info
    repo_slug = f"{owner}/{repo}"
    errors: list[str] = []

    # 直接指向 Release 附件或源码归档的链接
    if ("/releases/download/" in parsed.path or "/archive/" in parsed.path) and parts[-1].lower().endswith((".apk", ".zip")):
        data = _download(link, _is_github_download_url, f"开源链接附件 {parts[-1]}")
        return _validate_candidate(data, f"开源链接附件 {parts[-1]}")

    tag = ""
    if "releases" in parts:
        index = parts.index("releases")
        if index + 2 < len(parts) and parts[index + 1] == "tag":
            tag = parts[index + 2]

    # 1. 优先使用最新 Release（或链接指定 Tag）里的 APK / zip 附件
    release_url = (
        f"{GITHUB_API}/repos/{repo_slug}/releases/tags/{quote(tag, safe='')}" if tag
        else f"{GITHUB_API}/repos/{repo_slug}/releases/latest"
    )
    try:
        response = requests.get(release_url, headers=_headers(token), timeout=45)
    except requests.RequestException as exc:
        response = None
        errors.append(f"Release 查询失败：{exc}")
    if response is not None and response.status_code == 200:
        try:
            assets = _pick_asset((response.json() or {}).get("assets") or [])
        except ValueError:
            assets = []
        for asset in assets:
            try:
                data = _download(asset["url"], _is_github_download_url, f"Release 附件 {asset['name']}")
                return _validate_candidate(data, f"Release 附件 {asset['name']}")
            except base.PublishError as exc:
                errors.append(str(exc))
    elif response is not None and response.status_code not in (404, 403):
        errors.append(f"Release 查询失败（HTTP {response.status_code}）")

    # 2. 拉取仓库源码自动构建（公开 codeload / archive 地址，不携带 GitHub token）
    source_urls = []
    if tag:
        source_urls.append(f"https://github.com/{repo_slug}/archive/refs/tags/{quote(tag, safe='')}.zip")
    else:
        source_urls.extend([
            f"https://codeload.github.com/{repo_slug}/zip/refs/heads/main",
            f"https://codeload.github.com/{repo_slug}/zip/refs/heads/master",
        ])
    for index, url in enumerate(source_urls):
        label = "仓库源码" if index == 0 else f"仓库源码（{url.rsplit('/', 1)[-1]}）"
        try:
            data = _download(url, _is_github_download_url, label)
            return _validate_candidate(data, label)
        except base.PublishError as exc:
            errors.append(str(exc))
            if "HTTP 404" in str(exc) and index < len(source_urls) - 1:
                continue
            if index == 0 and len(source_urls) > 1:
                continue
            break

    detail = "；".join(errors[-3:]) if errors else "仓库里没有可用的 Release APK/zip 或可构建源码"
    raise base.PublishError(
        f"已读取开源链接 {repo_slug}，但无法自动生成扩展模块：{detail}。"
        "请确认仓库是标准 Android / Xposed 源码模块，或仓库 Release 提供 APK；也可以直接在「模块包」上传源码 zip / APK。"
    )


def _zip_repo(root: Path) -> bytes:
    out = io.BytesIO()
    total = 0
    root_real = root.resolve()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(root.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            if not path.resolve().is_relative_to(root_real):
                continue
            rel = path.relative_to(root).as_posix()
            if rel.startswith(".git/"):
                continue
            total += path.stat().st_size
            if total > MAX_BYTES:
                raise base.PublishError("仓库源码超过 80MB 上限")
            archive.write(path, rel)
    return out.getvalue()


def _fetch_gitee(link: str) -> bytes:
    parsed = urlparse(link)
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2 or not re.fullmatch(r"[A-Za-z0-9_.-]+", parts[0]) or not re.fullmatch(r"[A-Za-z0-9_.-]+", parts[1][:-4] if parts[1].endswith(".git") else parts[1]):
        raise base.PublishError("「原始开源链接」不是有效的 Gitee 仓库链接")
    owner, repo = parts[0], parts[1][:-4] if parts[1].endswith(".git") else parts[1]
    if "/releases/download/" in parsed.path and parts[-1].lower().endswith((".apk", ".zip")):
        data = _download(link, _is_gitee_download_url, f"开源链接附件 {parts[-1]}")
        return _validate_candidate(data, f"开源链接附件 {parts[-1]}")
    with tempfile.TemporaryDirectory(prefix="module-link-src-") as temp:
        env = base.build_subprocess_env()
        env["GIT_TERMINAL_PROMPT"] = "0"
        result = subprocess.run(
            ["git", "clone", "--depth", "1", f"https://gitee.com/{owner}/{repo}.git", temp],
            capture_output=True, text=True, timeout=180,
            env=env,
        )
        if result.returncode != 0:
            raw_detail = (result.stderr or result.stdout or "").strip()
            detail = re.sub(r"\s+", " ", base.security_utils.redact_secrets(raw_detail))[:400]
            raise base.PublishError(f"拉取 Gitee 仓库 {owner}/{repo} 失败：{detail}")
        data = _zip_repo(Path(temp))
    return _validate_candidate(data, "Gitee 仓库源码")


def fetch_from_open_source_link(link: str, token: str = "") -> bytes:
    try:
        parsed = urlparse(str(link or "").strip())
        host = (parsed.hostname or "").lower()
    except ValueError as exc:
        raise base.PublishError("「原始开源链接」不是有效的链接") from exc
    path = unquote(parsed.path)
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.fragment or "\\" in path or ".." in path.split("/"):
        raise base.PublishError("「原始开源链接」必须是有效的 https GitHub / Gitee 仓库链接")
    if host in ("github.com", "www.github.com"):
        return _fetch_github(link, token)
    if host in ("gitee.com", "www.gitee.com"):
        return _fetch_gitee(link)
    raise base.PublishError("「原始开源链接」只支持 GitHub 或 Gitee 仓库链接")
