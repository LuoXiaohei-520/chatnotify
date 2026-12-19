#!/usr/bin/env python3
"""把公开的待审核上传 Issue 同步到 Gitee，避免 App 直连 GitHub API 被限流。"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

import requests

GITHUB_REPO = os.environ.get("GITHUB_REPOSITORY", "LuoXiaohei-520/chatnotify").strip()
GITEE_REPO = os.environ.get("REVIEW_GITEE_REPO", "LuoXiaohei520/chatnotify-modules-beta").strip()
GITEE_PATH = "review/issues.json"
GITEE_BRANCH = os.environ.get("REVIEW_GITEE_BRANCH", "master").strip()


def section(body: str, name: str) -> str:
    pattern = re.compile(r"(?m)^###\s*" + re.escape(name) + r"\s*\n([\s\S]*?)(?=\n###\s|\Z)")
    match = pattern.search(body)
    value = match.group(1).strip() if match else ""
    return "" if value == "_No response_" else value


def fetch_open_uploads() -> list[dict]:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise RuntimeError("缺少 GITHUB_TOKEN")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ChatNotify-Review-Index",
    }
    result: list[dict] = []
    page = 1
    while page <= 5:
        response = requests.get(
            f"https://api.github.com/repos/{GITHUB_REPO}/issues",
            params={"state": "open", "per_page": 100, "page": page, "sort": "created", "direction": "desc"},
            headers=headers,
            timeout=45,
        )
        if response.status_code != 200:
            raise RuntimeError(f"读取 GitHub Issue 失败（HTTP {response.status_code}）")
        items = response.json()
        if not isinstance(items, list) or not items:
            break
        for item in items:
            if not isinstance(item, dict) or item.get("pull_request"):
                continue
            title = str(item.get("title") or "")
            if not title.startswith("[模块上传]"):
                continue
            body = str(item.get("body") or "")
            labels = [
                str(label.get("name") or "").strip()
                for label in (item.get("labels") or [])
                if isinstance(label, dict) and str(label.get("name") or "").strip()
            ]
            fallback = title.removeprefix("[模块上传]").strip()
            result.append({
                "number": int(item.get("number") or 0),
                "title": title,
                "author": str((item.get("user") or {}).get("login") or ""),
                "url": str(item.get("html_url") or ""),
                "labels": labels,
                "moduleName": section(body, "模块名称") or fallback or "未命名模块",
                "intro": section(body, "模块介绍"),
            })
        if len(items) < 100:
            break
        page += 1
    return result


def save_to_gitee(payload: dict) -> None:
    token = os.environ.get("GITEE_TOKEN", "").strip()
    if not token:
        raise RuntimeError("缺少 GITEE_TOKEN")
    api = f"https://gitee.com/api/v5/repos/{GITEE_REPO}/contents/{GITEE_PATH}"
    content = base64.b64encode((json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")).decode("ascii")
    for attempt in range(2):
        current = requests.get(api, params={"access_token": token, "ref": GITEE_BRANCH}, timeout=30)
        info = current.json() if current.status_code == 200 else None
        sha = info.get("sha") if isinstance(info, dict) else None
        data = {
            "access_token": token,
            "content": content,
            "message": "更新公开审核列表",
            "branch": GITEE_BRANCH,
        }
        if sha:
            data["sha"] = sha
        response = requests.put(api, data=data, timeout=45)
        if response.status_code in (200, 201):
            print(f"synced {len(payload['issues'])} issues to {GITEE_REPO}/{GITEE_PATH}")
            return
        if response.status_code not in (409, 422) or attempt == 1:
            raise RuntimeError(f"写入 Gitee 审核列表失败（HTTP {response.status_code}）：{response.text[:200]}")
        time.sleep(2)
    raise RuntimeError("写入 Gitee 审核列表失败")


def main() -> int:
    try:
        payload = {
            "updatedAt": datetime.now(timezone.utc).isoformat(),
            "issues": fetch_open_uploads(),
        }
        save_to_gitee(payload)
        return 0
    except Exception as exc:  # noqa: BLE001 - workflow records the failure cleanly
        print(f"sync review index failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
