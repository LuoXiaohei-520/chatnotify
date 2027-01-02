#!/usr/bin/env python3
"""Promote an existing beta module to the stable ChatNotify module repository."""

from __future__ import annotations

import hashlib
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

import requests

import atomic_index as atomic
import publish_module as pub
import release_signing
import security_utils
import unlist_module as cleanup

_UPSTREAM_DIR = Path(__file__).resolve().parents[1] / "module-upstream"
if str(_UPSTREAM_DIR) not in sys.path:
    sys.path.insert(0, str(_UPSTREAM_DIR))
import bind_upstream  # noqa: E402

OWNER_LOGIN = pub.OWNER_LOGIN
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
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            response = requests.get(
                f"{BETA_RAW_BASE}/modules.json",
                params={"t": int(time.time() * 1000) + attempt},
                headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
                timeout=45,
            )
        except requests.RequestException as exc:
            last_error = exc
            time.sleep(3 * (attempt + 1))
            continue
        if response.status_code == 200:
            break
        last_error = pub.PublishError(f"读取测试版模块索引失败（HTTP {response.status_code}）")
        if pub.is_retryable_gitee_status(response.status_code) and attempt < 2:
            time.sleep(3 * (attempt + 1))
            continue
        raise last_error
    else:
        if isinstance(last_error, requests.RequestException):
            raise pub.PublishError(f"读取测试版模块索引失败：网络请求超时/异常：{last_error}")
        raise last_error or pub.PublishError("读取测试版模块索引失败")
    try:
        index = response.json()
    except ValueError as exc:
        raise pub.PublishError("测试版模块索引不是有效 JSON") from exc
    modules = index.get("modules") if isinstance(index, dict) else None
    if not isinstance(modules, list):
        raise pub.PublishError("测试版模块索引结构无效")
    if not release_signing.verify_index(index):
        raise pub.PublishError("测试版模块索引签名校验失败，已拒绝转正")
    entry = next((item for item in modules if isinstance(item, dict) and item.get("id") == module_id), None)
    if entry is None:
        raise pub.PublishError(f"测试版仓库中没有模块 {module_id}")
    if not release_signing.verify_module_entry(entry):
        raise pub.PublishError("测试版模块索引条目签名校验失败，已拒绝转正")
    return entry


def download_beta_package(module_id: str, entry: dict[str, Any]) -> bytes:
    expected_md5 = str(entry.get("md5") or "").strip().lower()
    expected_sha256 = str(entry.get("sha256") or "").strip().lower()
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            response = requests.get(
                f"{BETA_RAW_BASE}/modules/{module_id}.zip",
                params={"t": int(time.time() * 1000) + attempt},
                headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
                timeout=90,
            )
        except requests.RequestException as exc:
            last_error = exc
            time.sleep(3 * (attempt + 1))
            continue
        if response.status_code != 200:
            last_error = pub.PublishError(f"下载测试版模块包失败（HTTP {response.status_code}）")
            if pub.is_retryable_gitee_status(response.status_code) and attempt < 2:
                time.sleep(3 * (attempt + 1))
                continue
            raise last_error
        if expected_md5 and hashlib.md5(response.content).hexdigest() != expected_md5:
            last_error = pub.PublishError("测试版模块包 MD5 校验失败，可能仍在同步中，请稍后重试")
            time.sleep(3 * (attempt + 1))
            continue
        if hashlib.sha256(response.content).hexdigest() != expected_sha256:
            last_error = pub.PublishError("测试版模块包 SHA-256 校验失败，可能仍在同步中，请稍后重试")
            time.sleep(3 * (attempt + 1))
            continue
        return response.content
    if isinstance(last_error, requests.RequestException):
        raise pub.PublishError(f"下载测试版模块包失败：网络请求超时/异常：{last_error}")
    raise last_error or pub.PublishError("下载测试版模块包失败")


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
            f"{security_utils.redact_secrets(error) or '未知错误'}\n\n"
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


def trusted_promote_identity(beta_entry: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    """只从已验签的正式版/测试版索引合并身份，不读取模块包里的自称身份。"""
    if existing is None:
        return pub.merge_identity_entries([beta_entry], resolve_developers=True)
    if pub.norm_user_id(existing.get("uploaderId")):
        return pub.merge_identity_entries([existing, beta_entry], resolve_developers=True)
    # 旧正式版条目没有 uploaderId 时，publish() 不会采信 meta 的额外身份；这里只认正式版已存身份，避免先放行后拒绝。
    return pub.merge_identity_entries([existing], resolve_developers=False)


def promote_authorized_ids(identity: dict[str, Any]) -> set[str]:
    ids = pub.developer_ids(identity)
    uploader_id = pub.norm_user_id(identity.get("uploaderId"))
    if uploader_id:
        ids.add(uploader_id)
    return ids


def require_promote_identity(
    issue: dict[str, Any],
    beta_entry: dict[str, Any],
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """转正仅允许原上传者、原始开源开发者或站点管理员；Issue 作者与操作者都必须在允许集合内。"""
    login, author_id = pub.issue_author_identity(issue)
    actor_id = pub.current_actor_id()
    if not author_id or not actor_id:
        raise pub.PublishError("缺少 GitHub 身份编号，无法确认上传者或开发者身份，已拒绝转正")
    identity = trusted_promote_identity(beta_entry, existing)
    actor_login = str(os.environ.get("ACTOR") or "").strip().lstrip("@")
    allowed_ids = promote_authorized_ids(identity)

    def allowed(user_id: str) -> bool:
        return pub.is_admin_user_id(user_id) or user_id in allowed_ids

    if not allowed(author_id) or not allowed(actor_id):
        raise pub.PublishError(
            f"仅原上传者、原始开源模块开发者或站点管理员 @{OWNER_LOGIN} 可以发起正式版转正"
            f"（当前账号：@{actor_login or login or '未知'}）"
        )
    return identity


def remove_beta_module(module_id: str) -> None:
    select_repo(BETA_REPO, BETA_BRANCH, BETA_RAW_BASE)
    message = f"模块转正后从测试版移除 {module_id}"
    atomic.remove_module_entry(pub, module_id, message)
    paths = [f"modules/{module_id}.zip", f"source/{module_id}/module.json", f"source/{module_id}/classes.dex"]
    paths.extend(cleanup.module_image_paths(module_id))
    for path in dict.fromkeys(paths):
        cleanup.delete_file(path, message)
    cleanup.verify_removed(module_id)


def promote(
    module_id: str,
    beta_entry: dict[str, Any] | None = None,
    issue: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if beta_entry is None:
        beta_entry = fetch_beta_entry(module_id)
    select_repo(STABLE_REPO, STABLE_BRANCH, STABLE_RAW_BASE)
    stable_index, _ = atomic.read_live_index(pub)
    existing = next(
        (item for item in stable_index["modules"] if isinstance(item, dict) and item.get("id") == module_id),
        None,
    )
    if issue is None:
        issue = pub.load_issue_context()
    identity = require_promote_identity(issue, beta_entry, existing)
    raw_zip = download_beta_package(module_id, beta_entry)
    allow_non_dex = pub.is_utility_tool_module(module_id)
    meta, dex = pub.load_package(raw_zip, allow_non_dex=allow_non_dex)
    if meta.get("id") != module_id:
        raise pub.PublishError("测试版模块包内的 id 与请求发布的模块不一致")
    if meta.get("versionCode") != beta_entry.get("versionCode"):
        raise pub.PublishError("测试版模块包版本与索引不一致，请稍后重试")
    pub.apply_identity_to_meta(meta, identity)
    result: dict[str, Any] | None = None
    if existing:
        old_code = existing.get("versionCode")
        if isinstance(old_code, int):
            if meta["versionCode"] < old_code:
                if not pub.is_admin_user_id(pub.current_actor_id()):
                    raise pub.PublishError(
                        f"不允许降级：正式版当前 versionCode={old_code}，测试版 versionCode={meta['versionCode']} 更低，请联系管理员 @{OWNER_LOGIN} 处理"
                    )
                meta["_allow_downgrade_admin"] = True
            if meta["versionCode"] == old_code:
                stable_bytes = b""
                with requests.get(
                    f"{pub.DOWNLOAD_BASE}/{module_id}.zip",
                    params={"t": int(time.time() * 1000)},
                    headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
                    timeout=90,
                    stream=True,
                ) as response:
                    if response.status_code != 200:
                        raise pub.PublishError(f"读取正式版模块包失败（HTTP {response.status_code}）")
                    chunks = []
                    total = 0
                    for chunk in response.iter_content(65536):
                        total += len(chunk)
                        if total > pub.MAX_MODULE_BYTES:
                            raise pub.PublishError("正式版模块包超过 16MB 上限")
                        chunks.append(chunk)
                    stable_bytes = b"".join(chunks)
                stable_meta, stable_dex = pub.load_package(stable_bytes, allow_non_dex=allow_non_dex)
                if (
                    pub.public_meta(stable_meta) != pub.public_meta(meta)
                    or stable_dex != dex
                    or hashlib.sha256(stable_bytes).hexdigest() != str(existing.get("sha256") or "").strip().lower()
                ):
                    raise pub.PublishError(
                        f"正式版已存在相同版本号但内容不同的模块包（versionCode={old_code}），请先提升测试版版本号"
                    )
                result = {
                    "id": module_id,
                    "name": existing.get("name") or meta["name"],
                    "version": str(existing.get("version") or meta["version"]).strip(),
                    "versionCode": old_code,
                    "size": int(existing.get("size") or len(stable_bytes)),
                    "md5": str(existing.get("md5") or hashlib.md5(stable_bytes).hexdigest()).lower(),
                    "downloadUrl": str(existing.get("downloadUrl") or f"{pub.DOWNLOAD_BASE}/{module_id}.zip"),
                }
    if result is None:
        changelog = str(beta_entry.get("updateLog") or meta.get("updateLog") or "")
        if meta.get("_allow_downgrade_admin"):
            result = atomic.publish_admin_downgrade(pub, meta, dex, changelog)
        else:
            result = atomic.publish_with_atomic_index(pub, pub.publish, meta, dex, changelog)
    try:
        remove_beta_module(module_id)
    except Exception as exc:  # noqa: BLE001 - 正式版已发布，需明确提示清理失败
        raise pub.PublishError(f"正式版已发布，但从测试版移除模块失败：{exc}") from exc
    bind_upstream.bind_upstream(beta_entry, str(beta_entry.get("uploader") or ""))
    return result


def main() -> int:
    try:
        issue = pub.load_issue_context()
        title = str(os.environ.get("ISSUE_TITLE") or issue.get("title") or "").strip()
        match = TITLE_RE.match(title)
        if not match:
            raise pub.PublishError("Issue 标题格式应为「[模块转正] 模块ID」")
        module_id = match.group(1)
        beta_entry = fetch_beta_entry(module_id)
        result = promote(module_id, beta_entry, issue)
        github_comment_and_close(True, result, None)
        print(result)
        return 0
    except pub.PublishError as exc:
        message = security_utils.safe_exception_text(exc)
        github_comment_and_close(False, None, message)
        print(f"promote failed: {message}", file=sys.stderr)
        return 1
    except requests.RequestException as exc:
        message = f"网络请求失败：{security_utils.safe_exception_text(exc)}"
        github_comment_and_close(False, None, message)
        print(message, file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - workflow must report a clean status to the issue
        message = f"处理模块转正时出现异常：{security_utils.safe_exception_text(exc)}"
        github_comment_and_close(False, None, message)
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
