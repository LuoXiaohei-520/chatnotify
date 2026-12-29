#!/usr/bin/env python3
"""根据临时 Root 方案索引生成每个方案独立的修改表单模板。"""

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
TEMPLATE_RE = re.compile(r"^temproot-edit-[a-z0-9._-]{1,64}\.yml$")
SCHEME_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
INDEX_URL = "https://gitee.com/LuoXiaohei520/chatnotify-temproot-repo/raw/master/schemes.json"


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
    for item in items:
        if isinstance(item, dict):
            uid = str(item.get("id") or "").strip()
            login = str(item.get("login") or "").strip()
            if uid:
                lines.append(f"{login} | {uid}" if login else uid)
        elif str(item).strip():
            lines.append(str(item).strip())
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


def build_template(item: dict[str, Any]) -> bytes:
    scheme_id = str(item.get("id") or "").strip()
    name = str(item.get("name") or scheme_id).strip()
    links = [str(link).strip() for link in (item.get("authorLinks") or []) if str(link).strip()]
    lines = [
        f"name: {yaml_str(f'修改提权方案信息（{name[:24]}）')}",
        f"description: {yaml_str(f'修改 {name} 的展示信息（仅管理员）')}",
        f"title: {yaml_str(f'[方案修改] {scheme_id}')}",
        "body:",
        "  - type: markdown",
        "    attributes:",
        "      value: |",
        "        已自动填入当前保存的方案信息，直接修改需要变更的字段后提交即可。",
        "        未改动的字段保持原样；清空可选字段会移除对应信息（方案名称和支持的内核不能为空）。",
    ]
    lines += field(
        "input",
        "scheme_id",
        "方案标识",
        description="请勿修改；与修改标题保持一致",
        value=scheme_id,
        required=True,
    )
    lines += field("input", "scheme_name", "方案名称", description="显示在方案列表和详情页", value=name, required=True)
    lines += field("textarea", "scheme_summary", "方案简介", description="显示在方案详情页顶部", value=str(item.get("summary") or ""))
    lines += field("textarea", "scheme_description", "方案说明", description="显示在方案详情页的方案说明", value=str(item.get("description") or ""))
    lines += field("input", "developer", "开发者", value=str(item.get("developer") or ""))
    lines += field(
        "textarea",
        "maintainers",
        "维护者 GitHub 账号",
        description="仅管理员可绑定；每行一个 GitHub 用户名或「用户名 | 数字ID」；留空会清空。原上传者与原始漏洞方案开发者始终保留更新权限，这里列出的维护者和管理员也可以更新该方案。",
        value=format_maintainers(item.get("maintainers")),
    )
    lines += field("textarea", "author_link", "开发者关注链接", description="每行一个 http/https 链接；清空可移除", value="\n".join(links))
    lines += field("input", "device", "适用设备", value=str(item.get("device") or ""))
    kernels = [str(k).strip() for k in (item.get("kernels") or []) if str(k).strip()]
    if not kernels:
        kernels = [line.strip() for line in str(item.get("kernel") or "").splitlines() if line.strip()]
    lines += field(
        "textarea",
        "kernel",
        "支持的内核",
        description="每行一个内核版本，方案适配几个内核就如实填写几个；必须与设备内核版本完全一致才允许下载",
        value="\n".join(kernels),
        required=True,
    )
    lines += field("input", "warning", "风险提示", description="显示在方案列表和详情页的红色警告；清空可移除", value=str(item.get("warning") or ""))
    lines += field(
        "textarea",
        "open_source_declaration",
        "开源项目声明",
        description="每行一条「名称 | 链接 | 备注」；清空可移除",
        value=format_open_source(item.get("openSource")),
    )
    lines += field("textarea", "changelog", "更新日志", description="显示在方案详情页的更新日志；清空可移除", value=str(item.get("updateLog") or ""))
    return ("\n".join(lines) + "\n").encode("utf-8")


def load_index() -> list[dict[str, Any]]:
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            response = requests.get(
                INDEX_URL,
                params={"t": int(time.time() * 1000) + attempt},
                timeout=30,
                headers={"Cache-Control": "no-cache"},
            )
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or not release_signing.verify_index(data):
                raise RuntimeError("临时 Root 方案索引签名校验失败")
            return [item for item in data.get("schemes", []) if isinstance(item, dict) and item.get("id")]
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            time.sleep(2)
    raise RuntimeError(f"读取临时 Root 方案索引失败：{security_utils.safe_exception_text(last_error)}")


def build_templates() -> dict[str, bytes]:
    templates: dict[str, bytes] = {}
    for item in load_index():
        scheme_id = str(item["id"]).strip()
        if not SCHEME_ID_RE.fullmatch(scheme_id):
            continue
        templates[f"{TEMPLATE_DIR}/temproot-edit-{scheme_id}.yml"] = build_template(item)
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
                print(f"临时 Root 方案修改表单模板已是最新（{len(expected)} 个）")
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
                    "message": f"同步临时 Root 方案修改表单模板（更新 {len(changed)} 个，删除 {len(deleted)} 个）",
                    "tree": new_tree["sha"],
                    "parents": [head_sha],
                },
            )
            github_request("PATCH", "/git/refs/heads/main", json={"sha": new_commit["sha"], "force": False})
            print(f"临时 Root 方案修改表单模板已同步：更新 {len(changed)} 个，删除 {len(deleted)} 个")
            return
        except Exception as exc:  # noqa: BLE001
            if attempt == 2:
                raise
            print(f"同步临时 Root 方案修改表单模板重试：{security_utils.safe_exception_text(exc)}", file=sys.stderr)
            time.sleep(2)


def main() -> int:
    try:
        sync_templates(build_templates())
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"同步临时 Root 方案修改表单模板失败：{security_utils.safe_exception_text(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
