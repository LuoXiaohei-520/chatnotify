#!/usr/bin/env python3
"""上传模块填写原始开源链接（upstreamUrl）时，自动登记到 upstreams.json 供定时检测上游版本与分支提交。"""

from __future__ import annotations

import base64
import json
import os
import re
from typing import Any
from urllib.parse import urlparse

import requests

GITHUB_API = "https://api.github.com"
UPSTREAMS_PATH = "scripts/module-upstream/upstreams.json"
GITHUB_REPO = os.environ.get("GITHUB_REPOSITORY", "LuoXiaohei-520/chatnotify").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
BRANCH = os.environ.get("UPSTREAM_BIND_BRANCH", "main")


def github_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "ChatNotify-Upstream-Bind",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return headers


def github_repo_from_url(url: str) -> str:
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return ""
    if parsed.netloc.lower() not in ("github.com", "www.github.com"):
        return ""
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2:
        return ""
    owner = parts[0]
    repo = parts[1][:-4] if parts[1].endswith(".git") else parts[1]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner) or not re.fullmatch(r"[A-Za-z0-9_.-]+", repo):
        return ""
    return f"{owner}/{repo}"


def read_upstreams() -> tuple[dict[str, Any], str]:
    response = requests.get(
        f"{GITHUB_API}/repos/{GITHUB_REPO}/contents/{UPSTREAMS_PATH}",
        headers=github_headers(),
        params={"ref": BRANCH},
        timeout=45,
    )
    if response.status_code != 200:
        raise RuntimeError(f"读取 upstreams.json 失败：HTTP {response.status_code}")
    payload = response.json()
    content = base64.b64decode(payload.get("content") or "").decode("utf-8")
    data = json.loads(content)
    if not isinstance(data, dict):
        data = {}
    return data, str(payload.get("sha") or "")


def write_upstreams(data: dict[str, Any], sha: str, message: str) -> None:
    body: dict[str, Any] = {
        "message": message,
        "content": base64.b64encode(
            (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        ).decode("ascii"),
        "branch": BRANCH,
    }
    if sha:
        body["sha"] = sha
    response = requests.put(
        f"{GITHUB_API}/repos/{GITHUB_REPO}/contents/{UPSTREAMS_PATH}",
        headers=github_headers(),
        json=body,
        timeout=45,
    )
    if response.status_code not in (200, 201):
        raise RuntimeError(f"写入 upstreams.json 失败：HTTP {response.status_code}")


def bind_upstream(meta: dict[str, Any], uploader: str = "") -> dict[str, Any]:
    upstream_url = str(meta.get("upstreamUrl") or "").strip()
    repo = github_repo_from_url(upstream_url) if upstream_url else ""
    if not repo:
        return {"bound": False, "reason": "未填写有效的 GitHub 原始开源链接"}
    module_id = str(meta.get("id") or "").strip()
    if not module_id:
        return {"bound": False, "reason": "缺少模块 ID"}
    login = str(uploader or meta.get("uploader") or "").strip().lstrip("@")
    try:
        data, sha = read_upstreams()
        modules = data.get("modules") if isinstance(data.get("modules"), list) else []
        existing = next(
            (item for item in modules if isinstance(item, dict) and str(item.get("id") or "") == module_id),
            None,
        )
        url = f"https://github.com/{repo}"
        adapter_path = f"scripts/module-upstream/adapters/{module_id}.py"
        if existing is None:
            modules.append({
                "id": module_id,
                "repo": repo,
                "url": url,
                "adapter": adapter_path,
                "uploader": login,
            })
        else:
            if (
                existing.get("repo") == repo
                and existing.get("url") == url
                and str(existing.get("adapter") or "") == adapter_path
                and (not login or existing.get("uploader") == login)
            ):
                return {"bound": True, "repo": repo, "url": url, "unchanged": True}
            existing["repo"] = repo
            existing["url"] = url
            existing.setdefault("adapter", adapter_path)
            if login:
                existing["uploader"] = login
        data["modules"] = modules
        write_upstreams(data, sha, f"绑定上传模块 {module_id} 的开源上游 {repo}")
        return {"bound": True, "repo": repo, "url": url}
    except Exception as exc:  # noqa: BLE001 - 绑定失败不阻断已完成的模块发布
        return {"bound": False, "reason": str(exc)}
