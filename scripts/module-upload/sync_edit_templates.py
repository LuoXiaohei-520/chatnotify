#!/usr/bin/env python3
"""根据正式版/测试版模块索引生成每个模块独立的修改表单模板。"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
import time
from typing import Any

import requests

import release_signing
import security_utils

REPO = os.environ.get("GITHUB_REPOSITORY", "LuoXiaohei-520/chatnotify").strip()
TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
TEMPLATE_DIR = ".github/ISSUE_TEMPLATE"
TEMPLATE_RE = re.compile(r"^module-edit-(stable|beta)-[A-Za-z0-9_-]+\.yml$")
MODULE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")
CHANNEL_NAMES = {"stable": "正式版", "beta": "测试版"}
INDEX_URLS = {
    "stable": "https://gitee.com/LuoXiaohei520/chatnotify-modules/raw/master/modules.json",
    "beta": "https://gitee.com/LuoXiaohei520/chatnotify-modules-beta/raw/master/modules.json",
}


def yaml_str(value: Any) -> str:
    return json.dumps(str(value or ""), ensure_ascii=False)


def format_open_source(items: Any) -> str:
    if not isinstance(items, list):
        return ""
    lines: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        url = str(item.get("url") or "").strip()
        note = str(item.get("note") or "").strip()
        if not url:
            continue
        line = f"{name} | {url}" if name else url
        if note:
            line += f" | {note}"
        lines.append(line)
    return "\n".join(lines)


def format_maintainers(items: Any) -> str:
    if not isinstance(items, list):
        return ""
    lines: list[str] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, dict):
            uid = str(item.get("id") or "").strip()
            login = str(item.get("login") or "").strip()
            if uid and uid.isdigit() and uid not in seen:
                seen.add(uid)
                lines.append(f"{login} | {uid}" if login else uid)
        else:
            uid = str(item or "").strip()
            if uid.isdigit() and uid not in seen:
                seen.add(uid)
                lines.append(uid)
    return "\n".join(lines)


def field(
    type_: str,
    field_id: str,
    label: str,
    *,
    description: str = "",
    placeholder: str = "",
    value: str | None = None,
    required: bool = False,
) -> list[str]:
    lines = [f"  - type: {type_}", f"    id: {field_id}", "    attributes:", f"      label: {yaml_str(label)}"]
    if description:
        lines.append(f"      description: {yaml_str(description)}")
    if placeholder:
        lines.append(f"      placeholder: {yaml_str(placeholder)}")
    if value:
        lines.append(f"      value: {yaml_str(value)}")
    lines.extend(["    validations:", f"      required: {'true' if required else 'false'}"])
    return lines


def build_template(channel: str, item: dict[str, Any]) -> bytes:
    module_id = str(item.get("id") or "").strip()
    name = str(item.get("name") or module_id).strip()
    channel_name = CHANNEL_NAMES[channel]
    links = [
        str(entry.get("url") or "").strip()
        for entry in (item.get("authorLinks") or [])
        if isinstance(entry, dict) and str(entry.get("url") or "").strip()
    ]
    systems = [str(x).strip() for x in (item.get("systems") or []) if str(x).strip()]
    devices = [str(x).strip() for x in (item.get("devices") or []) if str(x).strip()]
    scope_versions = [str(x).strip() for x in (item.get("scopeVersions") or []) if str(x).strip()]
    summary = str(item.get("summary") or item.get("description") or "").strip()
    lines = [
        f"name: {yaml_str(f'修改模块信息（{channel_name} · {name[:24]}）')}",
        f"description: {yaml_str(f'修改 {name} 的模块信息或替换模块包（仅管理员）')}",
        f"title: {yaml_str(f'[模块修改] {channel}:{module_id}')}",
        "body:",
        "  - type: markdown",
        "    attributes:",
        "      value: |",
        "        已自动填入当前保存的模块信息，直接修改需要变更的字段后提交即可。",
        "        未改动的字段保持原样；清空可选字段会移除对应信息（模块名称不能为空）。",
        "        「模块包」不替换请留空；替换时请上传新的 zip（APK 请先打成 zip，表单不收 .apk），并保留生成的 github.com 链接。",
    ]
    lines += field(
        "input",
        "module_key",
        "模块通道与编号",
        description="请勿修改；格式为 stable:模块编号（正式版）或 beta:模块编号（测试版）",
        value=f"{channel}:{module_id}",
        required=True,
    )
    lines += field("input", "module_name", "模块名称", description="模块在列表和详情页显示的名称", value=name, required=True)
    lines += field("textarea", "module_intro", "模块介绍", description="会同步更新到模块列表和详情页简介", value=summary)
    lines += field("input", "developer", "开发者", value=str(item.get("author") or ""))
    lines += field("textarea", "author_link", "开发者关注链接", description="每行一个链接；清空可移除", value="\n".join(links))
    lines += field(
        "textarea",
        "maintainers",
        "维护者 GitHub 账号",
        description="仅管理员可绑定；每行一个 GitHub 用户名或「用户名 | 数字ID」；留空会清空。原上传者与原始开源仓库开发者始终保留更新权限，这里列出的维护者和管理员也可以更新该模块。",
        value=format_maintainers(item.get("maintainers")),
    )
    lines += field("textarea", "systems", "支持的系统版本", description="每行一条；清空可移除", value="\n".join(systems))
    lines += field("textarea", "devices", "支持的机型", description="每行一条；清空可移除", value="\n".join(devices))
    lines += field(
        "textarea", "scope_versions", "支持的作用域版本", description="每行一条；清空可移除", value="\n".join(scope_versions)
    )
    lines += field(
        "input",
        "open_source",
        "原始开源链接",
        description="模块自身对应的原始开源仓库，用于展示并绑定自动更新；清空可移除",
        value=str(item.get("upstreamUrl") or ""),
    )
    lines += field(
        "textarea",
        "open_source_declaration",
        "开源项目声明",
        description="模块内用到的其他开源项目，每行一条「名称 | 链接 | 备注」；清空可移除",
        value=format_open_source(item.get("openSource")),
    )
    lines += field(
        "textarea", "changelog", "更新日志", description="每行一条，提交后自动编号；清空可移除", value=str(item.get("updateLog") or "")
    )
    lines += field(
        "textarea",
        "package",
        "模块包",
        description="如需替换模块包，请上传新的 zip（APK 请先打成 zip，表单不收 .apk），并保留生成的 github.com 链接；不替换请留空",
        placeholder="将 zip 拖到这里，或点击下方选择文件",
    )
    return ("\n".join(lines) + "\n").encode("utf-8")


def load_index(channel: str) -> list[dict[str, Any]]:
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            response = requests.get(
                INDEX_URLS[channel],
                params={"t": int(time.time() * 1000) + attempt},
                timeout=30,
            )
            if response.status_code == 404 and channel == "beta":
                return []
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or not release_signing.verify_index(data):
                raise RuntimeError("模块索引签名校验失败")
            return [item for item in data.get("modules", []) if isinstance(item, dict) and item.get("id")]
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            time.sleep(2)
    raise RuntimeError(f"读取{CHANNEL_NAMES[channel]}模块索引失败：{security_utils.safe_exception_text(last_error)}")


def build_templates() -> dict[str, bytes]:
    templates: dict[str, bytes] = {}
    for channel in ("stable", "beta"):
        for item in load_index(channel):
            module_id = str(item["id"]).strip()
            if not MODULE_ID_RE.fullmatch(module_id):
                continue
            path = f"{TEMPLATE_DIR}/module-edit-{channel}-{module_id}.yml"
            templates[path] = build_template(channel, item)
    return templates


def git_blob_sha(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def github_request(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    response = requests.request(
        method, f"https://api.github.com/repos/{REPO}{path}", headers=headers, timeout=45, **kwargs
    )
    if response.status_code >= 300:
        raise RuntimeError(
            f"GitHub API {method} {path} 失败（HTTP {response.status_code}）："
            f"{security_utils.redact_secrets(response.text[:200])}"
        )
    return response.json() if response.content else {}


def sync_templates(expected: dict[str, bytes]) -> None:
    if not TOKEN:
        raise RuntimeError("缺少 GITHUB_TOKEN，无法同步修改表单模板")
    for attempt in range(3):
        try:
            head_sha = github_request("GET", "/git/ref/heads/main")["object"]["sha"]
            base_tree_sha = github_request("GET", f"/git/commits/{head_sha}")["tree"]["sha"]
            tree_data = github_request("GET", f"/git/trees/{base_tree_sha}", params={"recursive": "1"})
            existing = {
                entry["path"]: entry["sha"]
                for entry in tree_data.get("tree", [])
                if entry.get("type") == "blob"
                and entry["path"].startswith(f"{TEMPLATE_DIR}/")
                and TEMPLATE_RE.fullmatch(os.path.basename(entry["path"]))
            }
            changed = sorted(path for path, data in expected.items() if existing.get(path) != git_blob_sha(data))
            deleted = sorted(path for path in existing if path not in expected)
            if not changed and not deleted:
                print(f"修改表单模板已是最新（{len(expected)} 个）")
                return
            entries: list[dict[str, Any]] = []
            for path in changed:
                blob = github_request(
                    "POST",
                    "/git/blobs",
                    json={"content": base64.b64encode(expected[path]).decode(), "encoding": "base64"},
                )
                entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
            for path in deleted:
                entries.append({"path": path, "mode": "100644", "type": "blob", "sha": None})
            new_tree = github_request("POST", "/git/trees", json={"base_tree": base_tree_sha, "tree": entries})
            new_commit = github_request(
                "POST",
                "/git/commits",
                json={
                    "message": f"同步扩展模块修改表单模板（更新 {len(changed)} 个，删除 {len(deleted)} 个）",
                    "tree": new_tree["sha"],
                    "parents": [head_sha],
                },
            )
            github_request("PATCH", "/git/refs/heads/main", json={"sha": new_commit["sha"], "force": False})
            print(f"修改表单模板已同步：更新 {len(changed)} 个，删除 {len(deleted)} 个")
            return
        except Exception as exc:  # noqa: BLE001
            if attempt == 2:
                raise
            print(f"同步修改表单模板重试：{security_utils.safe_exception_text(exc)}", file=sys.stderr)
            time.sleep(2)


def main() -> int:
    try:
        sync_templates(build_templates())
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"同步修改表单模板失败：{security_utils.safe_exception_text(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
