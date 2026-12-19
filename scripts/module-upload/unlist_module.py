#!/usr/bin/env python3
"""下架扩展模块：仅仓库所有者 GitHub 账号可以执行。"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

import requests

import publish_module as base

OWNER_LOGIN = "LuoXiaohei-520"
TITLE_RE = re.compile(r"^\[模块下架\]\s*(stable|beta):([A-Za-z0-9_-]{1,48})\s*$")
REPOS = {
    "stable": "LuoXiaohei520/chatnotify-modules",
    "beta": "LuoXiaohei520/chatnotify-modules-beta",
}
CHANNEL_NAMES = {"stable": "正式版", "beta": "测试版"}


def github_request(method: str, path: str, payload: dict[str, Any] | None = None) -> requests.Response | None:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not token or not repo:
        return None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    return requests.request(
        method,
        f"https://api.github.com/repos/{repo}/{path.lstrip('/')}",
        headers=headers,
        json=payload,
        timeout=30,
    )


def github_comment(body: str) -> None:
    issue = os.environ.get("ISSUE_NUMBER", "").strip()
    if issue:
        github_request("POST", f"issues/{issue}/comments", {"body": body})


def github_close(reason: str) -> None:
    issue = os.environ.get("ISSUE_NUMBER", "").strip()
    if issue:
        github_request("PATCH", f"issues/{issue}", {"state": "closed", "state_reason": reason})


def delete_file(path: str, message: str) -> None:
    sha = base.get_file_sha(path)
    if not sha:
        return
    response = requests.delete(
        f"{base.GITEE_API}/repos/{base.GITEE_REPO}/contents/{quote(path, safe='')}",
        params={
            "access_token": base.GITEE_TOKEN,
            "sha": sha,
            "message": message,
            "branch": base.GITEE_BRANCH,
        },
        timeout=60,
    )
    if response.status_code not in (200, 204):
        raise base.publish_api_error(f"删除 {path} ", response)


def module_image_paths(module_id: str) -> list[str]:
    response = base.gitee_request("GET", "contents/images", params={"ref": base.GITEE_BRANCH})
    if response.status_code != 200:
        return []
    items = response.json()
    if not isinstance(items, list):
        return []
    paths: list[str] = []
    for item in items:
        if not isinstance(item, dict) or item.get("type") not in (None, "file"):
            continue
        name = str(item.get("name") or "")
        stem = str(item.get("path") or f"images/{name}")
        if name.startswith(f"{module_id}-") or name.startswith(f"{module_id}."):
            paths.append(stem)
    return paths


def verify_removed(module_id: str) -> None:
    for _ in range(4):
        response = base.gitee_request("GET", "contents/modules.json", params={"ref": base.GITEE_BRANCH})
        if response.status_code == 200:
            data = response.json()
            if isinstance(data, dict) and data.get("content"):
                index = json.loads(base64.b64decode(data["content"]).decode("utf-8"))
                ids = {
                    item.get("id")
                    for item in (index.get("modules") or [])
                    if isinstance(item, dict)
                }
                if module_id not in ids:
                    return
        time.sleep(2)
    raise base.PublishError("下架后回读线上索引仍存在该模块")


def main() -> int:
    try:
        issue = base.load_issue_context()
        title = str(os.environ.get("ISSUE_TITLE") or issue.get("title") or "").strip()
        match = TITLE_RE.fullmatch(title)
        if not match:
            raise base.PublishError("下架标题格式不正确，应为「[模块下架] 通道:模块编号」")
        channel, module_id = match.group(1), match.group(2)
        author = str((issue.get("user") or {}).get("login") or "").strip()
        actor = os.environ.get("ACTOR", "").strip()
        if author != OWNER_LOGIN or (actor and actor != OWNER_LOGIN):
            raise base.PublishError(
                f"仅管理员账号 @{OWNER_LOGIN} 可以下架模块（当前提交账号：@{author or actor or '未知'}）"
            )
        if not base.GITEE_TOKEN:
            raise base.PublishError("服务端未配置 GITEE_TOKEN，无法下架模块")
        repo = REPOS[channel]
        base.GITEE_REPO = repo
        base.GITEE_BRANCH = "master"
        base.RAW_BASE = f"https://gitee.com/{repo}/raw/master"
        base.DOWNLOAD_BASE = f"https://gitee.com/{repo}/raw/master/modules"

        index = base.fetch_index()
        modules = index.get("modules") if isinstance(index.get("modules"), list) else []
        target = next((item for item in modules if isinstance(item, dict) and item.get("id") == module_id), None)
        name = str(target.get("name") or module_id) if isinstance(target, dict) else module_id
        message = f"下架扩展模块 {module_id}"
        if target is not None:
            modules.remove(target)
            index["modules"] = modules
            index["updatedAt"] = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
            base.put_file(
                "modules.json",
                (json.dumps(index, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
                message,
            )

        paths = [f"modules/{module_id}.zip", f"source/{module_id}/module.json", f"source/{module_id}/classes.dex"]
        preview = str(target.get("preview") or "") if isinstance(target, dict) else ""
        preview_match = re.search(r"/raw/master/(images/[^?\s]+)", preview)
        if preview_match:
            paths.append(preview_match.group(1))
        paths.extend(module_image_paths(module_id))
        for path in dict.fromkeys(paths):
            delete_file(path, message)
        verify_removed(module_id)

        github_comment(
            "## 模块已下架\n\n"
            f"- 模块：{name}（`{module_id}`）\n"
            f"- 通道：{CHANNEL_NAMES[channel]}\n"
            f"- 操作账号：@{author}\n\n"
            "已从对应模块仓库移除，并回读线上索引确认下架。"
        )
        github_close("completed")
        print(json.dumps({"unlisted": module_id, "channel": channel}, ensure_ascii=False))
        return 0
    except base.PublishError as exc:
        github_comment(f"## 模块下架失败\n\n{exc}\n\n请确认模块编号、通道和提交账号后重试。")
        print(f"unlist failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - workflow must report a clean status to the issue
        github_comment(f"## 模块下架失败\n\n处理下架时出现异常：{exc}")
        print(f"unlist failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
