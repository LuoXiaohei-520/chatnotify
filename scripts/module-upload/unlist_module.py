#!/usr/bin/env python3
"""Remove a module from the beta ChatNotify module repository when its Issue is closed."""

from __future__ import annotations

import hashlib
import os
import re
import sys
import time
from typing import Any

import requests

import atomic_index as atomic
import publish_module as base

OWNER_LOGIN = os.environ.get("OWNER_LOGIN", "LuoXiaohei-520")
ISSUE_TITLE = os.environ.get("ISSUE_TITLE", "")
ISSUE_AUTHOR = os.environ.get("ISSUE_AUTHOR", "")
ISSUE_STATE = os.environ.get("ISSUE_STATE", "")
ACTOR = os.environ.get("ACTOR", "")
BETA_REPO = os.environ.get("BETA_REPO", "LuoXiaohei520/chatnotify-modules-beta")
BETA_BRANCH = os.environ.get("BETA_BRANCH", "master")
BETA_RAW_BASE = os.environ.get(
    "BETA_RAW_BASE",
    f"https://gitee.com/{BETA_REPO}/raw/{BETA_BRANCH}",
).rstrip("/")
TITLE_RE = re.compile(r"^\[模块下架\]\s*([A-Za-z0-9_-]{1,48})\s*$")


def module_image_paths(module_id: str) -> list[str]:
    prefix = f"images/{module_id}-"
    response = requests.get(
        f"https://gitee.com/api/v5/repos/{BETA_REPO}/contents/images",
        params={"ref": BETA_BRANCH, "t": int(time.time() * 1000)},
        headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
        timeout=45,
    )
    if response.status_code != 200:
        return []
    try:
        items = response.json()
    except ValueError:
        return []
    if not isinstance(items, list):
        return []
    return [
        str(item.get("path"))
        for item in items
        if isinstance(item, dict) and str(item.get("path") or "").startswith(prefix)
    ]


def delete_file(path: str, message: str) -> None:
    response = base.gitee_request("GET", f"contents/{path}", params={"ref": BETA_BRANCH})
    if response.status_code == 404:
        return
    if response.status_code != 200:
        raise base.publish_api_error(f"读取 {path}", response)
    data = response.json()
    sha = data.get("sha") if isinstance(data, dict) else None
    if not sha:
        raise base.PublishError(f"无法读取 {path} 的 sha")
    response = base.gitee_request(
        "DELETE",
        f"contents/{path}",
        payload={"message": message, "branch": BETA_BRANCH, "sha": sha},
    )
    if response.status_code not in (200, 204):
        raise base.publish_api_error(f"删除 {path}", response)


def verify_removed(module_id: str) -> None:
    response = requests.get(
        f"{BETA_RAW_BASE}/modules.json",
        params={"t": int(time.time() * 1000)},
        headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
        timeout=45,
    )
    if response.status_code == 200:
        try:
            index = response.json()
        except ValueError:
            index = {}
        modules = index.get("modules") if isinstance(index, dict) else []
        if any(isinstance(item, dict) and item.get("id") == module_id for item in modules):
            raise base.PublishError(f"模块 {module_id} 仍存在于测试版索引中")
    package = requests.get(
        f"{BETA_RAW_BASE}/modules/{module_id}.zip",
        params={"t": int(time.time() * 1000)},
        headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
        timeout=45,
    )
    if package.status_code == 200:
        # raw CDN 可能滞后，继续核对 contents API 的实时结果。
        api = base.gitee_request("GET", f"contents/modules/{module_id}.zip", params={"ref": BETA_BRANCH})
        if api.status_code == 200:
            raise base.PublishError(f"模块包 {module_id}.zip 仍存在于测试版仓库中")
    elif package.status_code not in (403, 404, 410):
        raise base.PublishError(f"回读测试版模块包失败（HTTP {package.status_code}）")


def remove_from_beta(module_id: str) -> None:
    message = f"下架模块 {module_id}"
    try:
        target = atomic.remove_module_entry(base, module_id, message)
    except base.PublishError as exc:
        # 索引里没有该模块时也继续清理可能残留的模块包和源码。
        print(f"索引移除提示：{exc}", file=sys.stderr)
        target = None
    paths = [f"modules/{module_id}.zip", f"source/{module_id}/module.json", f"source/{module_id}/classes.dex"]
    preview = str(target.get("preview") or "") if isinstance(target, dict) else ""
    preview_match = re.search(r"/raw/master/(images/[^?\s]+)", preview)
    if preview_match:
        paths.append(preview_match.group(1))
    paths.extend(module_image_paths(module_id))
    for path in dict.fromkeys(paths):
        delete_file(path, message)
    verify_removed(module_id)


def fetch_beta_index() -> dict[str, Any]:
    # 回读校验前直接调用实时 API：raw 地址在 Gitee 有 CDN 缓存。
    response = requests.get(
        f"{BETA_RAW_BASE}/modules.json",
        params={"t": int(time.time() * 1000)},
        headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
        timeout=45,
    )
    if response.status_code != 200:
        raise base.PublishError(f"读取测试版模块索引失败（HTTP {response.status_code}）")
    try:
        index = response.json()
    except ValueError as exc:
        raise base.PublishError("测试版模块索引不是有效 JSON") from exc
    if not isinstance(index, dict) or not isinstance(index.get("modules"), list):
        raise base.PublishError("测试版模块索引结构无效")
    return index


def main() -> int:
    try:
        match = TITLE_RE.match(ISSUE_TITLE.strip())
        if not match:
            raise base.PublishError("Issue 标题格式应为「[模块下架] 模块ID」")
        module_id = match.group(1)
        index = fetch_beta_index()
        target = next(
            (item for item in index["modules"] if isinstance(item, dict) and item.get("id") == module_id),
            None,
        )
        if target is None:
            verify_removed(module_id)
            print(f"模块 {module_id} 已不在测试版中")
            return 0
        if ACTOR != OWNER_LOGIN and ACTOR != ISSUE_AUTHOR:
            raise base.PublishError(
                "仅限模块上传者或开发者本人下架测试版模块"
                f"（当前账号：{ACTOR or '未知'}）"
            )
        remove_from_beta(module_id)
        print(f"已从测试版下架模块 {module_id}")
        return 0
    except base.PublishError as exc:
        print(f"unlist failed: {exc}", file=sys.stderr)
        return 1
    except requests.RequestException as exc:
        print(f"unlist failed: 网络请求失败：{exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - workflow must report a clean status to the issue
        print(f"unlist failed: 处理模块下架时出现异常：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
