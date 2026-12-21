#!/usr/bin/env python3
"""按模块编号清理模块仓库中的全部关联文件，仅删除目标模块自己的文件。"""

from __future__ import annotations

import os
import re
import time
from typing import Any
from urllib.parse import quote

import atomic_index

MODULE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")


def configure_repo(pub: Any, channel: str) -> None:
    repos = {
        "stable": ("LuoXiaohei520/chatnotify-modules", "master"),
        "beta": ("LuoXiaohei520/chatnotify-modules-beta", "master"),
    }
    repo, branch = repos[channel]
    pub.GITEE_REPO = repo
    pub.GITEE_BRANCH = branch
    pub.RAW_BASE = f"https://gitee.com/{repo}/raw/{branch}"
    pub.DOWNLOAD_BASE = f"{pub.RAW_BASE}/modules"


def is_module_file(path: str, module_id: str) -> bool:
    """只匹配该模块自己的产物，避免误删其他模块文件。"""
    if path == f"modules/{module_id}.zip":
        return True
    if path.startswith(f"source/{module_id}/"):
        return True
    if path == f"adapters-src/{module_id}.zip":
        return True
    if path.startswith("images/"):
        name = path.rsplit("/", 1)[-1]
        return name.startswith(f"{module_id}-") or name.startswith(f"{module_id}.")
    return False


def list_repo_files(pub: Any) -> list[str]:
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            response = pub.gitee_request(
                "GET",
                f"git/trees/{quote(pub.GITEE_BRANCH, safe='')}",
                params={"recursive": "1"},
            )
            if response.status_code != 200:
                raise pub.publish_api_error("读取模块仓库文件列表", response)
            data = response.json()
            tree = data.get("tree") if isinstance(data, dict) else None
            if not isinstance(tree, list):
                raise pub.PublishError("模块仓库文件列表结构无效")
            return [str(item.get("path")) for item in tree if isinstance(item, dict) and item.get("type") == "blob"]
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            time.sleep(1 + attempt)
    raise pub.PublishError(f"读取模块仓库文件列表失败：{last_error}")


def module_files(pub: Any, module_id: str) -> list[str]:
    return sorted(path for path in list_repo_files(pub) if is_module_file(path, module_id))


def delete_module_file(pub: Any, path: str, message: str) -> bool:
    for attempt in range(4):
        sha = pub.get_file_sha(path)
        if not sha:
            return False
        response = pub.gitee_request(
            "DELETE",
            f"contents/{quote(path, safe='')}",
            params={"sha": sha, "message": message, "branch": pub.GITEE_BRANCH},
        )
        if response.status_code in (200, 204):
            return True
        if response.status_code == 404:
            return False
        if response.status_code in (400, 409, 412, 422) and attempt < 3:
            time.sleep(1 + attempt)
            continue
        raise pub.publish_api_error(f"删除 {path} ", response)
    return False


def cleanup_module(
    pub: Any,
    channel: str,
    module_id: str,
    reason: str,
    *,
    remove_index: bool = True,
) -> dict[str, Any]:
    """清理指定通道下该模块的索引条目、模块包、全部源码与图片文件。"""
    if not MODULE_ID_RE.fullmatch(module_id or ""):
        raise pub.PublishError(f"模块编号不合法，无法清理：{module_id!r}")
    configure_repo(pub, channel)
    message = f"驳回清理模块 {module_id}：{reason}"[:120]
    removed_entry = atomic_index.remove_module_entry(pub, module_id, message) if remove_index else None
    paths = module_files(pub, module_id)
    deleted: list[str] = []
    for path in paths:
        if delete_module_file(pub, path, message):
            deleted.append(path)
    remaining: list[str] = []
    for attempt in range(4):
        remaining = module_files(pub, module_id)
        if not remaining:
            break
        for path in remaining:
            if delete_module_file(pub, path, message):
                deleted.append(path)
        time.sleep(1 + attempt)
    if remaining:
        raise pub.PublishError(f"清理模块 {module_id} 残留文件失败：{', '.join(remaining[:5])}")
    if remove_index:
        index, _ = atomic_index.read_live_index(pub)
        if any(isinstance(item, dict) and item.get("id") == module_id for item in index.get("modules", [])):
            raise pub.PublishError(f"清理模块 {module_id} 后线上索引仍存在该模块")
    return {
        "moduleId": module_id,
        "channel": channel,
        "entryRemoved": bool(removed_entry),
        "deleted": sorted(dict.fromkeys(deleted)),
    }
