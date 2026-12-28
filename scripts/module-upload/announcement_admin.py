#!/usr/bin/env python3
"""公告云端管理：仅管理员 GitHub 数字 ID 发布或删除，写入 Gitee 公告索引。"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

OWNER_ID = "364814996"
GITEE_OWNER = "LuoXiaohei520"
GITEE_REPO = "chatnotify-modules-beta"
GITEE_BRANCH = "master"
ANNOUNCEMENTS_PATH = "announcements.json"
GITEE_API = "https://gitee.com/api/v5"
GITHUB_API = "https://api.github.com"
TIMEOUT = 45
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_ANNOUNCEMENTS = 200
MAX_CONTENT = 2000
MIN_TIME = 1_700_000_000_000
MAX_TIME = 4_102_444_800_000
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{7,47}$")
DELETE_TITLE_RE = re.compile(r"^\[删除公告\]\s+([a-z0-9][a-z0-9_-]{7,47})\s*$")
PUBLISH_TITLE_RE = re.compile(r"^\[发布公告\]")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
CONFLICT_STATUS = (400, 404, 409, 412, 422)

GITEE_TOKEN = os.environ.get("GITEE_TOKEN", "").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
GITHUB_REPO = os.environ.get("GITHUB_REPOSITORY", "LuoXiaohei-520/chatnotify").strip()
ISSUE_NUMBER = os.environ.get("ISSUE_NUMBER", "").strip()
ISSUE_TITLE = os.environ.get("ISSUE_TITLE", "").strip()
ISSUE_BODY = os.environ.get("ISSUE_BODY", "").replace("\r\n", "\n").replace("\r", "\n")
ISSUE_AUTHOR_ID = os.environ.get("ISSUE_AUTHOR_ID", "").strip()
ACTOR_ID = os.environ.get("ACTOR_ID", "").strip()


class AdminError(Exception):
    pass


class HttpResponse:
    def __init__(self, status_code: int, content: bytes) -> None:
        self.status_code = status_code
        self.content = content


def redact(text: object) -> str:
    value = str(text or "")
    for secret in (GITEE_TOKEN, GITHUB_TOKEN):
        if len(secret) >= 6:
            value = value.replace(secret, "***")
            if len(secret) >= 16:
                value = value.replace(secret[:8], "***")
    return value


def response_json(response: HttpResponse) -> Any:
    try:
        return json.loads(response.content.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise AdminError("响应内容不是有效 JSON") from exc


def http_request(method: str, url: str, headers: dict[str, str], payload: dict[str, Any] | None = None) -> HttpResponse:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"User-Agent": "chatnotify-announcement-bot", "Content-Type": "application/json", **headers},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
            status = response.status
    except urllib.error.HTTPError as exc:
        body = exc.read(MAX_RESPONSE_BYTES + 1)
        status = exc.code
    if len(body) > MAX_RESPONSE_BYTES:
        raise AdminError("响应内容过大")
    return HttpResponse(status, body)


def sanitize_content(raw: str) -> str:
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = "".join(
        ch if ch in ("\n", "\t") or not (ord(ch) < 32 or 127 <= ord(ch) < 160) else " "
        for ch in text
    )
    return "\n".join(line.rstrip() for line in cleaned.split("\n")).strip()


def parse_publish_body(body: str) -> str:
    normalized = body.replace("\r\n", "\n").replace("\r", "\n")
    matches = list(re.finditer(r"(?m)^###[ \t]*公告内容[ \t]*$", normalized))
    if not matches:
        raise AdminError("公告表单格式无效：缺少「公告内容」")
    match = matches[0]
    content = normalized[match.end():].strip("\n")
    if content.strip() == "_No response_":
        content = ""
    content = sanitize_content(content)
    if not content:
        raise AdminError("公告内容不能为空")
    if len(content) > MAX_CONTENT:
        raise AdminError(f"公告内容不能超过 {MAX_CONTENT} 字")
    return content


def validate_entry(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise AdminError("线上公告索引存在无效条目")
    ident = item.get("id")
    content = item.get("content")
    published_at = item.get("publishedAt")
    if not isinstance(ident, str) or not ID_RE.fullmatch(ident):
        raise AdminError("线上公告索引存在无效编号")
    if not isinstance(content, str):
        raise AdminError("线上公告索引存在无效内容")
    content = sanitize_content(content)
    if not content or len(content) > MAX_CONTENT:
        raise AdminError("线上公告索引存在空公告或超长公告")
    if isinstance(published_at, bool) or not isinstance(published_at, int) or not (MIN_TIME <= published_at <= MAX_TIME):
        raise AdminError("线上公告索引存在无效时间")
    issue_number = item.get("issueNumber")
    if issue_number is not None and (isinstance(issue_number, bool) or not isinstance(issue_number, int) or issue_number <= 0):
        raise AdminError("线上公告索引存在无效来源编号")
    clean = {
        "id": ident,
        "content": content,
        "publishedAt": published_at,
    }
    published_date = item.get("publishedDate")
    if isinstance(published_date, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", published_date):
        clean["publishedDate"] = published_date
    else:
        clean["publishedDate"] = datetime.fromtimestamp(published_at / 1000, timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    if issue_number is not None:
        clean["issueNumber"] = issue_number
    return clean


def parse_store(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise AdminError("线上公告索引不是有效 JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("announcements"), list):
        raise AdminError("线上公告索引结构无效")
    announcements = [validate_entry(item) for item in data["announcements"]]
    if len(announcements) > MAX_ANNOUNCEMENTS:
        raise AdminError("线上公告数量超过上限")
    ids = [item["id"] for item in announcements]
    if len(ids) != len(set(ids)):
        raise AdminError("线上公告索引存在重复编号")
    return {"announcements": announcements}


def apply_publish(
    store: dict[str, Any],
    content: str,
    issue_number: int,
    now_ms: int,
) -> tuple[str, bool]:
    content = sanitize_content(content)
    if not content or len(content) > MAX_CONTENT:
        raise AdminError("公告内容无效")
    announcements = store["announcements"]
    existing = next((item for item in announcements if item.get("issueNumber") == issue_number), None)
    if existing is not None:
        existing["content"] = content
        return existing["id"], False
    published_at = max(min(now_ms, MAX_TIME), MIN_TIME)
    ident = f"ann_{published_at}_{secrets.token_hex(3)}"
    while any(item.get("id") == ident for item in announcements):
        ident = f"ann_{published_at}_{secrets.token_hex(3)}"
    announcements.append(
        {
            "id": ident,
            "content": content,
            "publishedAt": published_at,
            "publishedDate": datetime.fromtimestamp(published_at / 1000, timezone(timedelta(hours=8))).strftime("%Y-%m-%d"),
            "issueNumber": issue_number,
        }
    )
    announcements.sort(key=lambda item: item.get("publishedAt", 0), reverse=True)
    del announcements[MAX_ANNOUNCEMENTS:]
    return ident, True


def apply_delete(store: dict[str, Any], ident: str) -> bool:
    announcements = store["announcements"]
    before = len(announcements)
    store["announcements"] = [item for item in announcements if item.get("id") != ident]
    return len(store["announcements"]) != before


def gitee_request(method: str, *, params: dict[str, Any] | None = None, payload: dict[str, Any] | None = None) -> HttpResponse:
    if not GITEE_TOKEN:
        raise AdminError("服务端未配置 GITEE_TOKEN")
    url = f"{GITEE_API}/repos/{GITEE_OWNER}/{GITEE_REPO}/contents/{ANNOUNCEMENTS_PATH}"
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    return http_request(
        method,
        url,
        {"Authorization": f"Bearer {GITEE_TOKEN}", "Accept": "application/json"},
        payload,
    )


def read_store() -> tuple[dict[str, Any], str | None]:
    response = gitee_request("GET", params={"ref": GITEE_BRANCH})
    if response.status_code == 404:
        return {"announcements": []}, None
    if response.status_code != 200:
        raise AdminError(f"读取公告索引失败（HTTP {response.status_code}）")
    data = response_json(response)
    if not isinstance(data, dict):
        raise AdminError("读取公告索引失败：结构无效")
    encoded = data.get("content")
    sha = data.get("sha")
    if not isinstance(encoded, str) or not isinstance(sha, str) or not sha:
        raise AdminError("读取公告索引失败：缺少内容或版本号")
    try:
        text = base64.b64decode(encoded).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise AdminError("读取公告索引失败：内容编码无效") from exc
    return parse_store(text), sha


def write_store(store: dict[str, Any], sha: str | None, message: str) -> HttpResponse:
    content = (json.dumps(store, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    payload: dict[str, Any] = {
        "content": base64.b64encode(content).decode("ascii"),
        "message": message,
        "branch": GITEE_BRANCH,
    }
    if sha:
        payload["sha"] = sha
        return gitee_request("PUT", payload=payload)
    return gitee_request("POST", payload=payload)


def mutate_store(mutator: Any) -> Any:
    last_error: AdminError | None = None
    for attempt in range(5):
        store, sha = read_store()
        result = mutator(store)
        response = write_store(store, sha, "chore: 更新公告")
        if response.status_code in (200, 201):
            return result
        if response.status_code in CONFLICT_STATUS:
            last_error = AdminError(f"写入公告索引冲突（HTTP {response.status_code}），请稍后重试")
            time.sleep(0.3 + attempt * 0.3)
            continue
        raise AdminError(f"写入公告索引失败（HTTP {response.status_code}）")
    raise last_error or AdminError("写入公告索引失败：多次冲突")


def github_request(method: str, path: str, payload: dict[str, Any] | None = None) -> HttpResponse:
    if not GITHUB_TOKEN or not REPO_RE.fullmatch(GITHUB_REPO):
        raise AdminError("服务端未配置 GitHub 访问")
    return http_request(
        method,
        f"{GITHUB_API}/repos/{GITHUB_REPO}/{path}",
        {
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        payload,
    )


def comment(body: str) -> None:
    try:
        github_request("POST", f"issues/{ISSUE_NUMBER}/comments", {"body": redact(body)})
    except Exception:
        pass


def add_label(name: str) -> None:
    try:
        github_request("POST", "labels", {"name": name, "color": "CF222E", "description": "公告处理失败或未通过验证"})
    except Exception:
        pass
    try:
        github_request("POST", f"issues/{ISSUE_NUMBER}/labels", {"labels": [name]})
    except Exception:
        pass


def close_issue(reason: str) -> None:
    try:
        github_request("PATCH", f"issues/{ISSUE_NUMBER}", {"state": "closed", "state_reason": reason})
    except Exception:
        pass


def is_admin() -> bool:
    return ISSUE_AUTHOR_ID == OWNER_ID and ACTOR_ID == OWNER_ID


def run() -> int:
    if not ISSUE_NUMBER.isdigit():
        return 1
    if PUBLISH_TITLE_RE.match(ISSUE_TITLE):
        mode = "publish"
    else:
        match = DELETE_TITLE_RE.fullmatch(ISSUE_TITLE)
        if not match:
            comment("标题格式无效，未执行任何操作。")
            return 1
        mode = "delete"
        delete_id = match.group(1)

    if not is_admin():
        add_label("验证失败")
        comment("验证失败：仅管理员 @LuoXiaohei-520 可以发布或删除公告。")
        close_issue("not_planned")
        return 0

    issue_number = int(ISSUE_NUMBER)
    try:
        if mode == "publish":
            content = parse_publish_body(ISSUE_BODY)

            def publish(store: dict[str, Any]) -> tuple[str, bool]:
                return apply_publish(store, content, issue_number, int(time.time() * 1000))

            ident, created = mutate_store(publish)
            comment(f"{'发布' if created else '更新'}成功：公告编号 `{ident}`。")
            close_issue("completed")
            return 0

        def delete(store: dict[str, Any]) -> bool:
            if not apply_delete(store, delete_id):
                raise AdminError("公告不存在或已删除")
            return True

        mutate_store(delete)
        comment(f"删除成功：公告编号 `{delete_id}`。")
        close_issue("completed")
        return 0
    except AdminError as exc:
        add_label("处理失败")
        comment(f"处理失败：{redact(exc).strip() or type(exc).__name__}")
        return 1
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        add_label("处理失败")
        comment(f"处理失败：{redact(exc).strip() or type(exc).__name__}")
        return 1


if __name__ == "__main__":
    sys.exit(run())
