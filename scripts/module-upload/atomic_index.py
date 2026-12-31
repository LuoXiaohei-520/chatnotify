#!/usr/bin/env python3
"""Gitee 模块索引并发安全读写：实时读取、局部合并、sha 冲突重试。"""

from __future__ import annotations

import base64
import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import requests

import release_signing
import version_history


def read_live_index(pub: Any) -> tuple[dict[str, Any], str]:
    """通过 contents API 读取最新 modules.json，避开 raw 地址最长 60 秒的 CDN 缓存。"""
    response = pub.gitee_request("GET", "contents/modules.json", params={"ref": pub.GITEE_BRANCH})
    if response.status_code != 200:
        raise pub.publish_api_error("读取模块仓库索引", response)
    data = response.json()
    content = data.get("content") if isinstance(data, dict) else None
    sha = data.get("sha") if isinstance(data, dict) else None
    if not content or not sha:
        raise pub.PublishError("模块仓库索引内容为空")
    try:
        index = json.loads(base64.b64decode(content).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise pub.PublishError("模块仓库索引不是有效 JSON") from exc
    if not isinstance(index, dict) or not isinstance(index.get("modules"), list):
        raise pub.PublishError("模块仓库索引结构无效")
    if not release_signing.verify_index(index):
        raise pub.PublishError("模块仓库索引签名校验失败，已拒绝写入")
    return index, str(sha)


def is_index_conflict(response: Any) -> bool:
    # Gitee 在文件 sha 过期时可能返回 400/409/412/422，统一按并发冲突重读后重试。
    return response.status_code in (400, 409, 412, 422)


def mutate_live_index(pub: Any, message: str, mutate: Callable[[dict[str, Any]], bool]) -> None:
    """基于最新索引做局部合并；写入携带当前 sha，冲突或网络超时时重新读取后重试。"""
    last_error: Exception | None = None
    for attempt in range(5):
        try:
            index, sha = read_live_index(pub)
        except requests.RequestException as exc:
            last_error = exc
            time.sleep(2 + attempt * 2)
            continue
        if mutate(index) is False:
            return
        index["updatedAt"] = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
        entry_limit = getattr(pub, "MAX_INDEX_ENTRY_BYTES", 256 * 1024)
        for item in index.get("modules", []):
            if not isinstance(item, dict):
                continue
            item_size = len((json.dumps(item, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            if item_size > entry_limit:
                raise pub.PublishError("模块信息过大，索引条目超过 256KB 上限")
        release_signing.sign_index(index)
        index_bytes = (json.dumps(index, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(index_bytes) > getattr(pub, "MAX_INDEX_BYTES", 2 * 1024 * 1024):
            raise pub.PublishError("模块索引超过 2MB 上限，无法写入")
        put_via_git = getattr(pub, "put_file_via_git", None)
        if callable(put_via_git):
            try:
                put_via_git("modules.json", index_bytes, message)
                return
            except (requests.RequestException, pub.PublishError) as exc:
                last_error = exc
                api_fallback = getattr(pub, "_put_file_via_api", None)
                if callable(api_fallback) and len(index_bytes) <= getattr(pub, "API_FALLBACK_MAX_BYTES", 512 * 1024):
                    try:
                        api_fallback("modules.json", index_bytes, message)
                        return
                    except (requests.RequestException, pub.PublishError) as api_exc:
                        last_error = api_exc
                if attempt < 4:
                    time.sleep(2 + attempt * 2)
                    continue
                raise
        payload = {
            "content": base64.b64encode(index_bytes).decode("ascii"),
            "message": message,
            "branch": pub.GITEE_BRANCH,
            "sha": sha,
        }
        try:
            response = pub.gitee_request("PUT", "contents/modules.json", payload=payload, timeout=120)
        except requests.RequestException as exc:
            last_error = exc
            if attempt < 4:
                time.sleep(2 + attempt * 2)
                continue
            raise
        if response.status_code in (200, 201):
            return
        if is_index_conflict(response) or getattr(pub, "is_retryable_gitee_status", lambda _: False)(response.status_code):
            last_error = pub.publish_api_error("更新模块索引", response)
            time.sleep(1 + attempt)
            continue
        raise pub.publish_api_error("更新模块索引", response)
    if isinstance(last_error, requests.RequestException):
        raise pub.PublishError(f"更新模块索引失败：网络请求超时/异常：{last_error}")
    raise last_error or pub.PublishError("更新模块索引失败：多次写入冲突")


def replace_module_entry(
    pub: Any,
    module_id: str,
    entry: dict[str, Any],
    message: str,
    *,
    allow_downgrade: bool = False,
) -> None:
    def mutate(index: dict[str, Any]) -> bool:
        modules = index["modules"]
        existing = next((item for item in modules if isinstance(item, dict) and item.get("id") == module_id), None)
        if existing:
            old_code = existing.get("versionCode")
            new_code = entry.get("versionCode")
            if (
                isinstance(old_code, int)
                and isinstance(new_code, int)
                and new_code < old_code
                and not allow_downgrade
            ):
                raise pub.PublishError(f"模块索引中已存在更高版本（versionCode={old_code}），拒绝用 {new_code} 覆盖")
            modules[modules.index(existing)] = entry
        else:
            modules.append(entry)
        if not release_signing.verify_module_entry(entry):
            raise pub.PublishError("待写入的模块条目缺少有效包签名")
        return True

    mutate_live_index(pub, message, mutate)


def remove_module_entry(pub: Any, module_id: str, message: str) -> dict[str, Any] | None:
    removed: dict[str, Any] | None = None

    def mutate(index: dict[str, Any]) -> bool:
        nonlocal removed
        modules = index["modules"]
        target = next((item for item in modules if isinstance(item, dict) and item.get("id") == module_id), None)
        if target is None:
            return False
        modules.remove(target)
        removed = target
        return True

    mutate_live_index(pub, message, mutate)
    return removed


def publish_admin_downgrade(
    pub: Any,
    meta: dict[str, Any],
    dex: bytes,
    changelog: str,
) -> dict[str, Any]:
    """管理员把已有模块覆盖为低版本：复用正常发布格式，允许索引写入更低 versionCode。"""
    pub.validate_meta(meta)
    canonical = pub.build_canonical_package(meta, dex)
    if len(canonical) > pub.MAX_MODULE_BYTES:
        raise pub.PublishError("生成的模块包超过 16MB 上限")
    file_md5 = hashlib.md5(canonical).hexdigest()
    module_id = meta["id"]
    version_code = meta["versionCode"]
    version = meta["version"].strip()
    normalized_log = pub.normalize_changelog(changelog)
    if not normalized_log:
        normalized_log = pub.normalize_changelog(str(meta.get("updateLog") or ""))
    if not normalized_log:
        normalized_log = f"1. 发布 {version}"
    clean_meta = pub.public_meta(meta)
    entry = {k: v for k, v in clean_meta.items() if k not in ("size", "md5", "downloadUrl", "updateLog")}
    entry["scope"] = entry.get("scope", [])
    entry["updateLog"] = normalized_log
    entry["size"] = len(canonical)
    entry["md5"] = file_md5
    entry = release_signing.sign_module_entry(entry, canonical)
    entry["downloadUrl"] = f"{pub.DOWNLOAD_BASE}/{module_id}.zip"
    pub.ensure_index_entry_size(entry)
    message = f"管理员降级扩展模块 {module_id} {version} ({version_code})"
    pub.put_file(
        f"source/{module_id}/module.json",
        (json.dumps(clean_meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        message,
    )
    pub.put_file(f"source/{module_id}/classes.dex", dex, message)
    pub.put_file(f"modules/{module_id}.zip", canonical, message)
    replace_module_entry(pub, module_id, entry, message, allow_downgrade=True)
    pub.verify_online(module_id, version_code, canonical)
    version_history.record_version(pub, module_id, version, version_code, message)
    return {
        "id": module_id,
        "name": meta["name"],
        "version": version,
        "versionCode": version_code,
        "size": len(canonical),
        "md5": file_md5,
        "downloadUrl": entry["downloadUrl"],
    }


def publish_with_atomic_index(
    pub: Any,
    publish_func: Callable[[dict[str, Any], bytes, str], dict[str, Any]],
    meta: dict[str, Any],
    dex: bytes,
    changelog: str,
) -> dict[str, Any]:
    """包装发布流程：开始时读实时索引，最终只把本模块条目合并进最新索引。"""
    original_fetch = pub.fetch_index
    original_put = pub.put_file
    module_id = meta["id"]

    def live_fetch() -> dict[str, Any]:
        return read_live_index(pub)[0]

    def atomic_put(path: str, content: bytes, message: str) -> None:
        if path != "modules.json":
            original_put(path, content, message)
            return
        index = json.loads(content.decode("utf-8"))
        entry = next(
            (item for item in index.get("modules", []) if isinstance(item, dict) and item.get("id") == module_id),
            None,
        )
        if entry is None:
            raise pub.PublishError("待发布模块未写入索引")
        replace_module_entry(pub, module_id, entry, message)

    pub.fetch_index = live_fetch
    pub.put_file = atomic_put
    try:
        result = publish_func(meta, dex, changelog)
    finally:
        pub.fetch_index = original_fetch
        pub.put_file = original_put
    version_history.record_version(
        pub,
        module_id,
        str(meta.get("version") or ""),
        meta.get("versionCode"),
        f"记录扩展模块版本 {module_id} {meta.get('version') or ''} ({meta.get('versionCode')})",
    )
    return result
