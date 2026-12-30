#!/usr/bin/env python3
"""自动维护扩展模块上传黑名单：同一账号累计两次恶意上传后永久拉黑。"""

from __future__ import annotations

import base64
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import requests

import security_utils

BLOCKLIST_PATH = ".github/upload-blocklist.json"
BLOCK_LABEL = "永久拉黑"
MAX_MALICIOUS_UPLOADS = 2
SHANGHAI_TZ = timezone(timedelta(hours=8))
_REPO_API = "https://api.github.com"


class BlocklistError(Exception):
    pass


def _enabled() -> bool:
    return bool(os.environ.get("GITHUB_TOKEN", "").strip() and os.environ.get("GITHUB_REPOSITORY", "").strip())


def _empty() -> dict[str, Any]:
    return {"blocked": {}, "violations": {}}


def _normalize(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return _empty()
    blocked = data.get("blocked") if isinstance(data.get("blocked"), dict) else {}
    violations = data.get("violations") if isinstance(data.get("violations"), dict) else {}
    return {"blocked": blocked, "violations": violations}


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {os.environ.get('GITHUB_TOKEN', '').strip()}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _api(method: str, path: str, *, json_body: dict[str, Any] | None = None) -> requests.Response:
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not repo:
        raise BlocklistError("未配置 GITHUB_REPOSITORY，无法访问上传黑名单")
    try:
        return requests.request(
            method,
            f"{_REPO_API}/repos/{repo}/{path.lstrip('/')}",
            headers=_headers(),
            json=json_body,
            timeout=30,
        )
    except requests.RequestException as exc:
        raise BlocklistError(f"访问上传黑名单失败：{exc}") from exc


def _read_live() -> tuple[dict[str, Any], str | None]:
    if not _enabled():
        raise BlocklistError("未配置 GITHUB_TOKEN 或 GITHUB_REPOSITORY，无法读取上传黑名单")
    response = _api("GET", f"contents/{BLOCKLIST_PATH}")
    if response.status_code == 404:
        return _empty(), None
    if response.status_code != 200:
        raise BlocklistError(f"读取上传黑名单失败（HTTP {response.status_code}）")
    payload = response.json()
    try:
        raw = base64.b64decode(str(payload.get("content") or ""))
        data = json.loads(raw.decode("utf-8")) if raw.strip() else _empty()
    except Exception as exc:  # noqa: BLE001 - 黑名单文件损坏时不能静默失效
        raise BlocklistError("上传黑名单文件格式损坏") from exc
    return _normalize(data), str(payload.get("sha") or "") or None


def _write_live(data: dict[str, Any], sha: str | None, message: str) -> requests.Response:
    encoded = base64.b64encode((json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")).decode("ascii")
    body: dict[str, Any] = {"message": message, "content": encoded}
    if sha:
        body["sha"] = sha
    return _api("PUT", f"contents/{BLOCKLIST_PATH}", json_body=body)


def _mutate(mutator: Callable[[dict[str, Any]], dict[str, Any]], message: str) -> dict[str, Any]:
    last_status = "无响应"
    for _attempt in range(6):
        data, sha = _read_live()
        result = mutator(data)
        response = _write_live(data, sha, message)
        if response.status_code in (200, 201):
            return result
        last_status = f"HTTP {response.status_code}"
        if response.status_code not in (400, 409, 412, 422):
            break
    raise BlocklistError(f"更新上传黑名单失败（{last_status}）")


def _user_id(value: Any) -> str:
    text = str(value or "").strip()
    return text if text.isdigit() and 0 < len(text) <= 20 else ""


def _keys(login: str, user_id: str = "") -> list[str]:
    keys: list[str] = []
    uid = _user_id(user_id)
    if uid:
        keys.append(f"id:{uid}")
    text = login.strip().lstrip("@").lower()
    if text:
        keys.append(text)
    return keys


def is_blocked(login: str, user_id: str = "") -> dict[str, Any] | None:
    if not _enabled():
        return None
    keys = _keys(login, user_id)
    if not keys:
        return None
    data, _sha = _read_live()
    for key in keys:
        entry = data["blocked"].get(key)
        if isinstance(entry, dict):
            return entry
    return None


def _record(
    data: dict[str, Any],
    login: str,
    issue_number: str,
    module_id: str,
    reason: str,
    user_id: str = "",
) -> dict[str, Any]:
    keys = _keys(login, user_id)
    key = keys[0] if keys else ""
    if not key:
        return {"recorded": False, "count": 0, "blocked": False, "newlyBlocked": False, "issues": []}
    entries = data["violations"].get(key)
    if not isinstance(entries, list):
        entries = []
    issue = str(issue_number or "").strip()
    if not issue:
        issue = f"module:{module_id}"
    existing = next((item for item in entries if isinstance(item, dict) and str(item.get("issue") or "") == issue), None)
    recorded = existing is None
    if recorded:
        entries.append({
            "issue": issue,
            "moduleId": str(module_id or ""),
            "reason": str(reason or "")[:500],
            "at": datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds"),
        })
        data["violations"][key] = entries
    distinct = [str(item.get("issue") or "") for item in entries if isinstance(item, dict)]
    count = len({item for item in distinct if item})
    currently_blocked = key in data["blocked"]
    newly_blocked = False
    if count >= MAX_MALICIOUS_UPLOADS and not currently_blocked:
        blocked_entry = {
            "login": login.strip().lstrip("@"),
            "blockedAt": datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds"),
            "reason": f"累计 {count} 次上传含恶意代码的模块",
            "issues": distinct,
        }
        uid = _user_id(user_id)
        if uid:
            blocked_entry["userId"] = uid
        data["blocked"][key] = blocked_entry
        newly_blocked = True
    return {
        "recorded": recorded,
        "count": count,
        "blocked": key in data["blocked"],
        "newlyBlocked": newly_blocked,
        "issues": distinct,
    }


def record_malicious(author: str, issue_number: str, module_id: str, reason: str, user_id: str = "") -> dict[str, Any]:
    login = author.strip().lstrip("@")
    if not login and not _user_id(user_id):
        return {"recorded": False, "count": 0, "blocked": False, "newlyBlocked": False, "issues": []}
    if not _enabled():
        return {"recorded": False, "count": 0, "blocked": False, "newlyBlocked": False, "issues": [], "disabled": True}
    try:
        return _mutate(
            lambda data: _record(data, login, issue_number, module_id, reason, user_id),
            f"记录恶意上传：{login}（Issue #{issue_number or module_id}）",
        )
    except BlocklistError as exc:
        print(f"record malicious upload failed: {security_utils.safe_exception_text(exc)}", file=sys.stderr)
        return {"recorded": False, "count": 0, "blocked": False, "newlyBlocked": False, "issues": [], "error": str(exc)}


def format_blocked_upload(login: str, entry: dict[str, Any]) -> str:
    issues = "、".join(f"#{item}" for item in (entry.get("issues") or []) if str(item).isdigit())
    reason = str(entry.get("reason") or "屡次上传含恶意代码的模块")
    lines = [
        "## 账号已被永久拉黑",
        "",
        f"- 账号：@{login}",
        f"- 原因：{reason}",
        "该账号已被自动永久禁止上传扩展模块，本次及后续上传都会直接拦截，不会进行检测或发布。",
    ]
    if issues:
        lines.append(f"- 相关 Issue：{issues}")
    return "\n".join(lines)


def format_violation_note(login: str, result: dict[str, Any]) -> str:
    if result.get("error"):
        return f"恶意上传记录写入失败：{result['error']}，请管理员手动核查账号 @{login}。"
    count = int(result.get("count") or 0)
    issues = "、".join(f"#{item}" for item in (result.get("issues") or []))
    if result.get("blocked"):
        suffix = f"（{issues}）" if issues else ""
        return f"账号 @{login} 已累计 {count} 次上传含恶意代码的模块{suffix}，已自动永久拉黑，后续上传将直接拦截。"
    if count:
        return f"账号 @{login} 已记录 {count}/{MAX_MALICIOUS_UPLOADS} 次恶意上传，再次上传含恶意代码的模块将自动永久拉黑。"
    return ""


def _main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "check":
        login = argv[2] if len(argv) >= 3 else ""
        entry = is_blocked(login)
        print(json.dumps({"login": login, "blocked": bool(entry), "entry": entry}, ensure_ascii=False))
        return 0
    print("usage: blocklist.py check <login>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
