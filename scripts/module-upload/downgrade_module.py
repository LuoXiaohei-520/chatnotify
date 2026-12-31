#!/usr/bin/env python3
"""降级扩展模块：仅管理员 GitHub 账号可以恢复历史版本。"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
from typing import Any
from urllib.parse import quote

import atomic_index as atomic
import publish_module as pub
import release_signing
import security_utils
import unlist_module as github

TITLE_RE = re.compile(r"^\[模块降级\]\s*(stable|beta):([A-Za-z0-9_-]{1,48})\s*$")
REPOS = {
    "stable": "LuoXiaohei520/chatnotify-modules",
    "beta": "LuoXiaohei520/chatnotify-modules-beta",
}
CHANNEL_NAMES = {"stable": "正式版", "beta": "测试版"}
MAX_HISTORY_PAGES = 5


def select_repo(channel: str) -> None:
    repo = REPOS[channel]
    pub.GITEE_REPO = repo
    pub.GITEE_BRANCH = "master"
    pub.RAW_BASE = f"https://gitee.com/{repo}/raw/master"
    pub.DOWNLOAD_BASE = f"https://gitee.com/{repo}/raw/master/modules"


def parse_target_code(body: str) -> int | None:
    text = pub.clean_issue_text(pub.issue_section(body, "目标版本代码"))
    if not text or text == "_No response_":
        return None
    match = re.fullmatch(r"(?:(?:versionCode|版本代码)\s*[=:：]?\s*)?[vV]?(\d+)", text)
    if not match:
        raise pub.PublishError("「目标版本代码」只能填写正整数；留空则自动降级到上一个版本")
    code = int(match.group(1))
    if code <= 0:
        raise pub.PublishError("「目标版本代码」必须是正整数")
    return code


def fetch_historical_file(path: str, ref: str) -> bytes | None:
    response = pub.gitee_request("GET", f"contents/{quote(path, safe='')}", params={"ref": ref})
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise pub.publish_api_error(f"读取历史文件 {path} ", response)
    data = response.json()
    content = data.get("content") if isinstance(data, dict) else None
    if not content:
        return None
    try:
        return base64.b64decode(content)
    except (ValueError, TypeError) as exc:
        raise pub.PublishError(f"历史文件 {path} 内容解码失败") from exc


def list_zip_commits(module_id: str) -> list[str]:
    shas: list[str] = []
    seen: set[str] = set()
    for page in range(1, MAX_HISTORY_PAGES + 1):
        response = pub.gitee_request(
            "GET",
            "commits",
            params={
                "sha": pub.GITEE_BRANCH,
                "path": f"modules/{module_id}.zip",
                "per_page": 100,
                "page": page,
            },
        )
        if response.status_code != 200:
            raise pub.publish_api_error("读取模块历史提交", response)
        data = response.json()
        if not isinstance(data, list):
            raise pub.PublishError("读取模块历史提交失败：返回结构无效")
        if not data:
            break
        for item in data:
            if not isinstance(item, dict):
                continue
            sha = str(item.get("sha") or "").strip()
            if sha and sha not in seen:
                seen.add(sha)
                shas.append(sha)
        if len(data) < 100:
            break
    return shas


def historical_entries(sha: str) -> list[dict[str, Any]] | None:
    raw = fetch_historical_file("modules.json", sha)
    if raw is None:
        return None
    try:
        index = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise pub.PublishError(f"历史索引解析失败（{sha[:8]}）：{exc}") from exc
    if not isinstance(index, dict) or not release_signing.verify_index(index):
        return None
    modules = index.get("modules")
    return modules if isinstance(modules, list) else None


def find_downgrade_target(
    module_id: str,
    current: dict[str, Any],
    target_code: int | None,
) -> tuple[int, dict[str, Any], bytes, dict[str, Any], bytes, str]:
    current_code = current.get("versionCode")
    if not isinstance(current_code, int):
        raise pub.PublishError("线上模块缺少有效的 versionCode，无法降级")
    if target_code is not None and target_code >= current_code:
        raise pub.PublishError(
            f"目标版本 versionCode={target_code} 不低于当前版本 versionCode={current_code}，不能降级"
        )
    history_codes: set[int] = set()
    for sha in list_zip_commits(module_id):
        raw = fetch_historical_file(f"modules/{module_id}.zip", sha)
        if raw is None:
            continue
        try:
            meta, dex = pub.load_package(raw, allow_non_dex=pub.is_utility_tool_module(module_id))
        except pub.PublishError:
            continue
        if meta.get("id") != module_id:
            continue
        code = meta.get("versionCode")
        if not isinstance(code, int) or code <= 0 or code >= current_code:
            continue
        history_codes.add(code)
        if target_code is not None and code != target_code:
            continue
        modules = historical_entries(sha)
        entry = next(
            (item for item in (modules or []) if isinstance(item, dict) and item.get("id") == module_id),
            None,
        )
        if entry is None or entry.get("versionCode") != code:
            continue
        if not release_signing.verify_module_entry(entry):
            continue
        restored = dict(entry)
        for key in ("uploader", "uploaderId", "maintainers", "developers"):
            value = current.get(key)
            if value not in (None, "", []):
                restored[key] = value
            else:
                restored.pop(key, None)
        for key in ("upstreamUrl", "authorLinks"):
            if key not in restored and current.get(key) not in (None, "", []):
                restored[key] = current[key]
        restored["size"] = len(raw)
        restored["md5"] = hashlib.md5(raw).hexdigest()
        restored = release_signing.sign_module_entry(restored, raw)
        restored["downloadUrl"] = f"{pub.DOWNLOAD_BASE}/{module_id}.zip"
        return code, restored, raw, meta, dex, sha
    if target_code is not None:
        available = "、".join(str(code) for code in sorted(history_codes, reverse=True)) or "无"
        raise pub.PublishError(
            f"未找到 versionCode={target_code} 的历史版本；当前版本 versionCode={current_code}，"
            f"可降级历史版本：{available}"
        )
    raise pub.PublishError(f"没有找到低于当前版本 versionCode={current_code} 的可降级历史版本")


def apply_downgrade(
    module_id: str,
    target_code: int,
    entry: dict[str, Any],
    raw_zip: bytes,
    meta: dict[str, Any],
    dex: bytes,
) -> None:
    message = f"降级扩展模块 {module_id} 到 {entry.get('version') or target_code} ({target_code})"
    pub.put_file(
        f"source/{module_id}/module.json",
        (json.dumps(pub.public_meta(meta), ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        message,
    )
    pub.put_file(f"source/{module_id}/classes.dex", dex, message)
    pub.put_file(f"modules/{module_id}.zip", raw_zip, message)

    def mutate(index: dict[str, Any]) -> bool:
        modules = index["modules"]
        live = next((item for item in modules if isinstance(item, dict) and item.get("id") == module_id), None)
        if live is None:
            raise pub.PublishError(f"线上仓库中已不存在模块 {module_id}")
        live_code = live.get("versionCode")
        if not isinstance(live_code, int) or target_code >= live_code:
            raise pub.PublishError(
                f"线上版本已变为 versionCode={live_code}，无法降级到 versionCode={target_code}"
            )
        modules[modules.index(live)] = entry
        return True

    atomic.mutate_live_index(pub, message, mutate)
    pub.verify_online(module_id, target_code, raw_zip)


def main() -> int:
    try:
        issue = pub.load_issue_context()
        title = str(os.environ.get("ISSUE_TITLE") or issue.get("title") or "").strip()
        body = str(issue.get("body") or os.environ.get("ISSUE_BODY", ""))
        match = TITLE_RE.fullmatch(title)
        if not match:
            raise pub.PublishError("降级标题格式不正确，应为「[模块降级] 通道:模块编号」")
        channel, module_id = match.group(1), match.group(2)
        author = pub.require_owner_identity(issue, "降级模块")
        if not pub.GITEE_TOKEN:
            raise pub.PublishError("服务端未配置 GITEE_TOKEN，无法降级模块")
        target_code = parse_target_code(body)
        select_repo(channel)
        index, _ = atomic.read_live_index(pub)
        current = next(
            (item for item in index.get("modules", []) if isinstance(item, dict) and item.get("id") == module_id),
            None,
        )
        if current is None:
            raise pub.PublishError(f"{CHANNEL_NAMES[channel]}仓库中没有模块 {module_id}")
        code, entry, raw_zip, meta, dex, commit = find_downgrade_target(module_id, current, target_code)
        pub.apply_identity_to_meta(meta, current)
        apply_downgrade(module_id, code, entry, raw_zip, meta, dex)

        old_version = f"{current.get('version') or '?'}（{current.get('versionCode')}）"
        new_version = f"{entry.get('version') or '?'}（{code}）"
        github.github_comment(
            "## 模块已降级\n\n"
            f"- 模块：{entry.get('name') or module_id}（`{module_id}`）\n"
            f"- 通道：{CHANNEL_NAMES[channel]}\n"
            f"- 原版本：{old_version}\n"
            f"- 降级到：{new_version}\n"
            f"- 历史提交：`{commit[:8]}`\n"
            f"- 操作账号：@{author}\n\n"
            "已恢复该历史版本的模块包、源码快照与索引，并回读线上索引校验通过。"
            "已安装更高版本的设备需删除模块后重新下载旧版本。"
        )
        github.github_close("completed")
        print(json.dumps({"downgraded": module_id, "channel": channel, "from": current.get("versionCode"), "to": code}, ensure_ascii=False))
        return 0
    except pub.PublishError as exc:
        message = security_utils.safe_exception_text(exc)
        github.github_comment(f"## 模块降级失败\n\n{message}\n\n请确认模块编号、通道、目标版本代码和提交账号后重试。")
        print(f"downgrade failed: {message}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - workflow must report a clean status to the issue
        message = security_utils.safe_exception_text(exc)
        github.github_comment(f"## 模块降级失败\n\n处理降级时出现异常：{message}")
        print(f"downgrade failed: {message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
