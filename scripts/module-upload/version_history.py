#!/usr/bin/env python3
"""维护 versions.json：记录仓库已上传过的全部版本，供 App 降级时直接选择。"""

from __future__ import annotations

import base64
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import requests


def record_version(pub: Any, module_id: str, version: str, version_code: int, message: str = "") -> None:
    if not module_id or not isinstance(version_code, int) or version_code <= 0:
        return
    version_text = str(version or "").strip()
    last_error: Exception | None = None
    for attempt in range(6):
        try:
            response = pub.gitee_request("GET", "contents/versions.json", params={"ref": pub.GITEE_BRANCH})
        except requests.RequestException as exc:
            last_error = exc
            time.sleep(2 + attempt * 2)
            continue
        sha = None
        history: dict[str, Any] = {"schema": 1, "versions": {}}
        if response.status_code == 200:
            data = response.json()
            if isinstance(data, dict) and data.get("content"):
                sha = str(data.get("sha") or "") or None
                try:
                    history = json.loads(base64.b64decode(data["content"]).decode("utf-8"))
                except (ValueError, TypeError, UnicodeDecodeError) as exc:
                    raise pub.PublishError(f"versions.json 解析失败：{exc}") from exc
        elif response.status_code != 404:
            last_error = pub.publish_api_error("读取版本列表", response)
            time.sleep(1 + attempt)
            continue
        if not isinstance(history, dict):
            raise pub.PublishError("versions.json 结构无效")
        versions = history.get("versions")
        if not isinstance(versions, dict):
            versions = {}
            history["versions"] = versions
        items = versions.get(module_id)
        if not isinstance(items, list):
            items = []
            versions[module_id] = items
        if any(isinstance(item, dict) and item.get("versionCode") == version_code for item in items):
            return
        items.append({"versionCode": version_code, "version": version_text})
        items.sort(key=lambda item: int(item.get("versionCode") or 0) if isinstance(item, dict) else 0, reverse=True)
        history["schema"] = history.get("schema") or 1
        history["updatedAt"] = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
        history_bytes = (json.dumps(history, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        history_message = message or f"更新版本列表 {module_id} {version_text} ({version_code})"
        put_via_git = getattr(pub, "put_file_via_git", None)
        if callable(put_via_git):
            try:
                put_via_git("versions.json", history_bytes, history_message)
                return
            except (requests.RequestException, pub.PublishError) as exc:
                last_error = exc
                time.sleep(2 + attempt * 2)
                continue
        payload = {
            "content": base64.b64encode(history_bytes).decode("ascii"),
            "message": history_message,
            "branch": pub.GITEE_BRANCH,
        }
        if sha:
            payload["sha"] = sha
        try:
            put = pub.gitee_request("PUT", "contents/versions.json", payload=payload, timeout=120)
        except requests.RequestException as exc:
            last_error = exc
            time.sleep(2 + attempt * 2)
            continue
        if put.status_code in (200, 201):
            return
        if put.status_code in (400, 409, 412, 422) or getattr(pub, "is_retryable_gitee_status", lambda _: False)(put.status_code):
            last_error = pub.publish_api_error("更新版本列表", put)
            time.sleep(1 + attempt)
            continue
        raise pub.publish_api_error("更新版本列表", put)
    if isinstance(last_error, requests.RequestException):
        raise pub.PublishError(f"更新版本列表失败：网络请求超时/异常：{last_error}")
    raise last_error or pub.PublishError("更新版本列表失败：多次写入冲突")
