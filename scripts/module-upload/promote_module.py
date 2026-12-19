#!/usr/bin/env python3
"""Promote an existing beta module to the stable ChatNotify module repository."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

import publish_module as pub
import unlist_module as cleanup

OWNER_LOGIN = os.environ.get("OWNER_LOGIN", "LuoXiaohei-520")
ISSUE_TITLE = os.environ.get("ISSUE_TITLE", "")
ISSUE_AUTHOR = os.environ.get("ISSUE_AUTHOR", "")
ACTOR = os.environ.get("ACTOR", "")
BETA_REPO = os.environ.get("BETA_REPO", "LuoXiaohei520/chatnotify-modules-beta")
BETA_BRANCH = os.environ.get("BETA_BRANCH", "master")
BETA_RAW_BASE = os.environ.get(
    "BETA_RAW_BASE",
    f"https://gitee.com/{BETA_REPO}/raw/{BETA_BRANCH}",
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
            "已回读正式版索引和模块包并校验通过，并已从测试版仓库移除该模块。回到「对话通知 → 扩展模块 → 正式版」点右下角刷新即可看到。"
        )
    else:
        body = (
            "## 模块转正失败\n\n"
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


def select_repo(repo: str, branch: str, raw_base: str) -> None:
    pub.GITEE_REPO = repo
    pub.GITEE_BRANCH = branch
    pub.RAW_BASE = raw_base
    pub.DOWNLOAD_BASE = f"{raw_base}/modules"


def can_publish(beta_entry: dict[str, Any]) -> bool:
    if ACTOR == OWNER_LOGIN:
        return True
    uploader = str(beta_entry.get("uploader") or "").strip()
    return bool(uploader) and ACTOR == uploader and ISSUE_AUTHOR == uploader


def fetch_live_index() -> dict[str, Any]:
    response = pub.gitee_request("GET", "contents/modules.json", params={"ref": pub.GITEE_BRANCH})
    if response.status_code != 200:
        raise pub.publish_api_error("读取模块仓库索引", response)
    data = response.json()
    content = data.get("content") if isinstance(data, dict) else None
    if not content:
        raise pub.PublishError("模块仓库索引内容为空")
    try:
        index = json.loads(base64.b64decode(content).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise pub.PublishError("模块仓库索引不是有效 JSON") from exc
    if not isinstance(index, dict) or not isinstance(index.get("modules"), list):
        raise pub.PublishError("模块仓库索引结构无效")
    return index


def remove_beta_module(module_id: str) -> None:
    select_repo(BETA_REPO, BETA_BRANCH, BETA_RAW_BASE)
    index = fetch_live_index()
    modules = index.get("modules") if isinstance(index.get("modules"), list) else []
    target = next((item for item in modules if isinstance(item, dict) and item.get("id") == module_id), None)
    message = f"模块转正后从测试版移除 {module_id}"
    if target is not None:
        modules.remove(target)
        index["modules"] = modules
        index["updatedAt"] = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
        pub.put_file(
            "modules.json",
            (json.dumps(index, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
            message,
        )
    paths = [f"modules/{module_id}.zip", f"source/{module_id}/module.json", f"source/{module_id}/classes.dex"]
    preview = str(target.get("preview") or "") if isinstance(target, dict) else ""
    preview_match = re.search(r"/raw/master/(images/[^?\s]+)", preview)
    if preview_match:
        paths.append(preview_match.group(1))
    paths.extend(cleanup.module_image_paths(module_id))
    for path in dict.fromkeys(paths):
        cleanup.delete_file(path, message)
    cleanup.verify_removed(module_id)


def promote(module_id: str, beta_entry: dict[str, Any] | None = None) -> dict[str, Any]:
    if beta_entry is None:
        beta_entry = fetch_beta_entry(module_id)
    raw_zip = download_beta_package(module_id, beta_entry)
    meta, dex = pub.load_package(raw_zip)
    if meta.get("id") != module_id:
        raise pub.PublishError("测试版模块包内的 id 与请求发布的模块不一致")
    if meta.get("versionCode") != beta_entry.get("versionCode"):
        raise pub.PublishError("测试版模块包版本与索引不一致，请稍后重试")

    select_repo(STABLE_REPO, STABLE_BRANCH, STABLE_RAW_BASE)

    stable_index = pub.fetch_index()
    existing = next(
        (item for item in stable_index["modules"] if isinstance(item, dict) and item.get("id") == module_id),
        None,
    )
    result: dict[str, Any] | None = None
    if existing:
        old_code = existing.get("versionCode")
        if isinstance(old_code, int):
            if meta["versionCode"] < old_code:
                raise pub.PublishError(
                    f"测试版版本号必须高于正式版当前版本（正式版 versionCode={old_code}，测试版 versionCode={meta['versionCode']}）"
                )
            if meta["versionCode"] == old_code:
                response = requests.get(
                    f"{pub.DOWNLOAD_BASE}/{module_id}.zip",
                    params={"t": int(time.time() * 1000)},
                    headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
                    timeout=90,
                )
                if response.status_code != 200:
                    raise pub.PublishError(f"读取正式版模块包失败（HTTP {response.status_code}）")
                stable_meta, stable_dex = pub.load_package(response.content)
                if pub.public_meta(stable_meta) != pub.public_meta(meta) or stable_dex != dex:
                    raise pub.PublishError(
                        f"正式版已存在相同版本号但内容不同的模块包（versionCode={old_code}），请先提升测试版版本号"
                    )
                result = {
                    "id": module_id,
                    "name": existing.get("name") or meta["name"],
                    "version": str(existing.get("version") or meta["version"]).strip(),
                    "versionCode": old_code,
                    "size": int(existing.get("size") or len(response.content)),
                    "md5": str(existing.get("md5") or hashlib.md5(response.content).hexdigest()).lower(),
                    "downloadUrl": str(existing.get("downloadUrl") or f"{pub.DOWNLOAD_BASE}/{module_id}.zip"),
                }
    if result is None:
        changelog = str(beta_entry.get("updateLog") or meta.get("updateLog") or "")
        result = pub.publish(meta, dex, changelog)
    try:
        remove_beta_module(module_id)
    except Exception as exc:  # noqa: BLE001 - 正式版已发布，需明确提示清理失败
        raise pub.PublishError(f"正式版已发布，但从测试版移除模块失败：{exc}") from exc
    return result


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
