#!/usr/bin/env python3
"""Promote an existing beta module to the stable ChatNotify module repository."""

from __future__ import annotations

import hashlib
import os
import re
import sys
import time
from typing import Any

import requests

import publish_module as pub

OWNER_LOGIN = os.environ.get("OWNER_LOGIN", "LuoXiaohei-520")
ISSUE_TITLE = os.environ.get("ISSUE_TITLE", "")
ISSUE_AUTHOR = os.environ.get("ISSUE_AUTHOR", "")
ACTOR = os.environ.get("ACTOR", "")
BETA_RAW_BASE = os.environ.get(
    "BETA_RAW_BASE",
    "https://gitee.com/LuoXiaohei520/chatnotify-modules-beta/raw/master",
).rstrip("/")
STABLE_REPO = os.environ.get("PROMOTE_TARGET_REPO", "LuoXiaohei520/chatnotify-modules")
STABLE_BRANCH = os.environ.get("PROMOTE_TARGET_BRANCH", "master")
STABLE_RAW_BASE = os.environ.get(
    "PROMOTE_TARGET_RAW_BASE",
    f"https://gitee.com/{STABLE_REPO}/raw/{STABLE_BRANCH}",
).rstrip("/")
TITLE_RE = re.compile(r"^\[模块转正\]\s*([A-Za-z0-9_-]{1,48})\s*$")


def fetch_beta_entry(module_id: str) -> dict[str, Any]:
    response = requests.get(
        f"{BETA_RAW_BASE}/modules.json",
        params={"t": int(time.time() * 1000)},
        headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
        timeout=45,
    )
    if response.status_code != 200:
        raise pub.PublishError(f"读取测试版模块索引失败（HTTP {response.status_code}）")
    try:
        index = response.json()
    except ValueError as exc:
        raise pub.PublishError("测试版模块索引不是有效 JSON") from exc
    modules = index.get("modules") if isinstance(index, dict) else None
    if not isinstance(modules, list):
        raise pub.PublishError("测试版模块索引结构无效")
    entry = next((item for item in modules if isinstance(item, dict) and item.get("id") == module_id), None)
    if entry is None:
        raise pub.PublishError(f"测试版仓库中没有模块 {module_id}")
    return entry


def download_beta_package(module_id: str, entry: dict[str, Any]) -> bytes:
    response = requests.get(
        f"{BETA_RAW_BASE}/modules/{module_id}.zip",
        params={"t": int(time.time() * 1000)},
        headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
        timeout=90,
    )
    if response.status_code != 200:
        raise pub.PublishError(f"下载测试版模块包失败（HTTP {response.status_code}）")
    expected_md5 = str(entry.get("md5") or "").strip().lower()
    if expected_md5 and hashlib.md5(response.content).hexdigest() != expected_md5:
        raise pub.PublishError("测试版模块包 MD5 校验失败，可能仍在同步中，请稍后重试")
    return response.content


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
            "## 模块已发布到正式版\n\n"
            f"- 模块：{result['name']}（`{result['id']}`）\n"
            f"- 版本：{result['version']}（{result['versionCode']}）\n"
            f"- 大小：{result['size']} 字节\n"
            f"- MD5：`{result['md5']}`\n"
            f"- 正式版包：{result['downloadUrl']}\n\n"
            "已回读正式版索引和模块包并校验通过。回到「对话通知 → 扩展模块 → 正式版」点右下角刷新即可看到。"
        )
    else:
        body = (
            "## 发布正式版失败\n\n"
            f"{error or '未知错误'}\n\n"
            "修正后可直接重新提交本 Issue；也可以从测试版模块详情页再次发起。"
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


def can_publish(beta_entry: dict[str, Any]) -> bool:
    if ACTOR == OWNER_LOGIN:
        return True
    uploader = str(beta_entry.get("uploader") or "").strip()
    return bool(uploader) and ACTOR == uploader and ISSUE_AUTHOR == uploader


def promote(module_id: str, beta_entry: dict[str, Any] | None = None) -> dict[str, Any]:
    if beta_entry is None:
        beta_entry = fetch_beta_entry(module_id)
    raw_zip = download_beta_package(module_id, beta_entry)
    meta, dex = pub.load_package(raw_zip)
    if meta.get("id") != module_id:
        raise pub.PublishError("测试版模块包内的 id 与请求发布的模块不一致")
    if meta.get("versionCode") != beta_entry.get("versionCode"):
        raise pub.PublishError("测试版模块包版本与索引不一致，请稍后重试")

    pub.GITEE_REPO = STABLE_REPO
    pub.GITEE_BRANCH = STABLE_BRANCH
    pub.RAW_BASE = STABLE_RAW_BASE
    pub.DOWNLOAD_BASE = f"{STABLE_RAW_BASE}/modules"

    stable_index = pub.fetch_index()
    existing = next(
        (item for item in stable_index["modules"] if isinstance(item, dict) and item.get("id") == module_id),
        None,
    )
    if existing:
        old_code = existing.get("versionCode")
        if isinstance(old_code, int) and meta["versionCode"] <= old_code:
            raise pub.PublishError(
                f"测试版版本号必须高于正式版当前版本（正式版 versionCode={old_code}，测试版 versionCode={meta['versionCode']}）"
            )
    changelog = str(beta_entry.get("updateLog") or meta.get("updateLog") or "")
    return pub.publish(meta, dex, changelog)


def main() -> int:
    try:
        match = TITLE_RE.match(ISSUE_TITLE.strip())
        if not match:
            raise pub.PublishError("Issue 标题格式应为「[模块转正] 模块ID」")
        module_id = match.group(1)
        beta_entry = fetch_beta_entry(module_id)
        if not can_publish(beta_entry):
            raise pub.PublishError(
                "仅限上传该模块的 GitHub 账号或开发者本人发布到正式版"
                f"（当前账号：{ACTOR or '未知'}）"
            )
        result = promote(module_id, beta_entry)
        github_comment_and_close(True, result, None)
        print(result)
        return 0
    except pub.PublishError as exc:
        github_comment_and_close(False, None, str(exc))
        print(f"promote failed: {exc}", file=sys.stderr)
        return 1
    except requests.RequestException as exc:
        message = f"网络请求失败：{exc}"
        github_comment_and_close(False, None, message)
        print(message, file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - workflow must report a clean status to the issue
        message = f"处理模块转正时出现异常：{exc}"
        github_comment_and_close(False, None, message)
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
