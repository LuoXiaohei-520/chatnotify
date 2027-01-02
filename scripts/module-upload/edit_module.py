#!/usr/bin/env python3
"""管理修改扩展模块信息与模块包：仅仓库所有者 GitHub 账号可以执行。"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import requests

import atomic_index as atomic
import open_source
import publish_module as pub
import release_signing
import security_utils
import sync_review_index as scan
import unlist_module as github

TITLE_RE = re.compile(r"^\[模块修改\]\s*(stable|beta):([A-Za-z0-9_-]{1,48})\s*$")
KEY_RE = re.compile(r"^(stable|beta):([A-Za-z0-9_-]{1,48})$")
LOGIN_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
REPOS = {
    "stable": "LuoXiaohei520/chatnotify-modules",
    "beta": "LuoXiaohei520/chatnotify-modules-beta",
}
CHANNEL_NAMES = {"stable": "正式版", "beta": "测试版"}
CLEAR_TOKENS = {"-", "无", "清除", "清空"}
_UPSTREAM_DIR = Path(__file__).resolve().parents[1] / "module-upstream"
if str(_UPSTREAM_DIR) not in sys.path:
    sys.path.insert(0, str(_UPSTREAM_DIR))
import bind_upstream  # noqa: E402


def select_repo(channel: str) -> None:
    repo = REPOS[channel]
    pub.GITEE_REPO = repo
    pub.GITEE_BRANCH = "master"
    pub.RAW_BASE = f"https://gitee.com/{repo}/raw/master"
    pub.DOWNLOAD_BASE = f"https://gitee.com/{repo}/raw/master/modules"


def section_text(body: str, heading: str) -> str:
    text = body.replace("\r\n", "\n").replace("\r", "\n")
    return pub.clean_issue_text(pub.issue_section(text, heading))


def parse_edit_list(text: str) -> list[str]:
    values: list[str] = []
    for line in text.splitlines():
        value = line.strip()
        if not value or value.startswith("_No response_") or value in values:
            continue
        values.append(value)
    return values


def is_clear(text: str) -> bool:
    return text.strip() in CLEAR_TOKENS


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
    lines: list[str] = []
    for item in pub.normalize_maintainers(items):
        uid = str(item.get("id") or "").strip()
        login = str(item.get("login") or "").strip()
        if uid:
            lines.append(f"{login} | {uid}" if login else uid)
    return "\n".join(lines)


def github_user_request(login: str) -> requests.Response:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "ChatNotify-Module-Edit",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return requests.get(f"https://api.github.com/users/{quote(login, safe='')}", headers=headers, timeout=30)


def resolve_maintainers(text: str) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        login = ""
        if "|" in line:
            login_part, id_part = [part.strip() for part in line.split("|", 1)]
            uid = id_part.lstrip("@").strip()
            login = login_part.lstrip("@").strip()
            if not uid.isdigit() or not 0 < len(uid) <= 20:
                raise pub.PublishError("维护者「用户名 | 数字ID」格式错误：数字ID 必须是纯数字")
            if login and not LOGIN_RE.fullmatch(login):
                raise pub.PublishError("维护者用户名格式无效")
        else:
            token = line.lstrip("@").strip()
            if token.isdigit():
                uid = token
                if not 0 < len(uid) <= 20:
                    raise pub.PublishError("维护者数字ID 长度超出范围")
            else:
                if not LOGIN_RE.fullmatch(token):
                    raise pub.PublishError("维护者 GitHub 用户名格式无效")
                response = github_user_request(token)
                if response.status_code != 200:
                    raise pub.PublishError(
                        f"无法解析 GitHub 账号 @{token}（HTTP {response.status_code}），请填写「用户名 | 数字ID」"
                    )
                data = response.json()
                uid = str(data.get("id") or "").strip()
                login = str(data.get("login") or "").strip()
                if not uid.isdigit():
                    raise pub.PublishError(f"GitHub 账号 @{token} 缺少数字ID")
        if uid in seen:
            continue
        seen.add(uid)
        entries.append({"id": uid, "login": login} if login else {"id": uid})
        if len(entries) > pub.MAX_MAINTAINERS:
            raise pub.PublishError(f"维护者最多 {pub.MAX_MAINTAINERS} 个")
    return entries


def sync_editable_from_index(meta: dict[str, Any], current: dict[str, Any]) -> None:
    for key in ("name", "summary", "description", "author", "updateLog"):
        value = str(current.get(key) or "")
        if value:
            meta[key] = value
        else:
            meta.pop(key, None)
    links = pub.normalize_author_links(current.get("authorLinks"))
    if links:
        meta["authorLinks"] = links
    else:
        meta.pop("authorLinks", None)
    for key in ("systems", "devices", "scopeVersions"):
        values = pub.existing_list(current, key)
        if values:
            meta[key] = values
        else:
            meta.pop(key, None)
    upstream = str(current.get("upstreamUrl") or "")
    if upstream:
        meta["upstreamUrl"] = upstream
    else:
        meta.pop("upstreamUrl", None)
    declaration = current.get("openSource")
    if isinstance(declaration, list) and declaration:
        meta["openSource"] = declaration
    else:
        meta.pop("openSource", None)


def apply_edit_fields(meta: dict[str, Any], body: str, old: dict[str, Any]) -> list[str]:
    changed: list[str] = []

    name = section_text(body, "模块名称")
    if name != str(old.get("name") or ""):
        if not name.strip():
            raise pub.PublishError("「模块名称」不能为空")
        if len(name) > 100:
            raise pub.PublishError("「模块名称」最多填 100 个字")
        meta["name"] = name
        changed.append("模块名称")

    intro = section_text(body, "模块介绍")
    old_intro = str(old.get("summary") or old.get("description") or "")
    if intro != old_intro:
        if len(intro) > 2000:
            raise pub.PublishError("「模块介绍」最多填 2000 个字")
        meta["summary"] = intro
        changed.append("模块介绍")

    author = section_text(body, "开发者")
    if author != str(old.get("author") or ""):
        if len(author) > 100:
            raise pub.PublishError("「开发者」最多填 100 个字")
        meta["author"] = author
        changed.append("开发者")

    old_links = pub.normalize_author_links(old.get("authorLinks"))
    old_link_text = "\n".join(str(item.get("url") or "") for item in old_links)
    links_text = section_text(body, "开发者关注链接")
    if links_text != old_link_text:
        if not links_text.strip() or is_clear(links_text):
            new_links: list[dict[str, str]] = []
        else:
            new_links = pub.parse_author_links(links_text, str(meta.get("author") or old.get("author") or ""), old_links)
        meta["authorLinks"] = new_links
        changed.append("开发者关注链接")

    if re.search(r"(?m)^###\s*维护者 GitHub 账号\s*$", body):
        old_maintainer_text = format_maintainers(old.get("maintainers"))
        maintainers_text = section_text(body, "维护者 GitHub 账号")
        if maintainers_text != old_maintainer_text:
            if not maintainers_text.strip() or is_clear(maintainers_text):
                meta.pop("maintainers", None)
            else:
                maintainers = resolve_maintainers(maintainers_text)
                if maintainers:
                    meta["maintainers"] = maintainers
                else:
                    meta.pop("maintainers", None)
            changed.append("维护者 GitHub 账号")

    for heading, key in (
        ("支持的系统版本", "systems"),
        ("支持的机型", "devices"),
        ("支持的作用域版本", "scopeVersions"),
    ):
        old_values = pub.existing_list(old, key)
        text = section_text(body, heading)
        if text != "\n".join(old_values):
            values: list[str] = [] if not text.strip() or is_clear(text) else parse_edit_list(text)
            meta[key] = values
            changed.append(heading)

    old_upstream = str(old.get("upstreamUrl") or "")
    upstream_text = section_text(body, "原始开源链接")
    if upstream_text != old_upstream:
        if not upstream_text.strip() or is_clear(upstream_text):
            meta.pop("upstreamUrl", None)
        else:
            urls = [url.rstrip(".,;!?，。；！？、") for url in pub.URL_RE.findall(upstream_text)]
            if not urls:
                raise pub.PublishError("「原始开源链接」需要填写完整链接，并以 https:// 开头")
            url = urls[0]
            if not urlparse(url).netloc:
                raise pub.PublishError("「原始开源链接」不是有效的链接")
            meta["upstreamUrl"] = url
        changed.append("原始开源链接")

    old_declaration = format_open_source(old.get("openSource"))
    declaration_text = section_text(body, "开源项目声明")
    if declaration_text.strip() != old_declaration.strip():
        if not declaration_text.strip() or is_clear(declaration_text):
            meta.pop("openSource", None)
        else:
            entries = open_source.parse_open_source_text(declaration_text, strict=True)
            if not entries:
                raise pub.PublishError("「开源项目声明」至少需要填写一条包含完整链接的声明")
            meta["openSource"] = entries
        changed.append("开源项目声明")

    old_log = str(old.get("updateLog") or "")
    changelog_text = section_text(body, "更新日志")
    if changelog_text != old_log:
        normalized = "" if not changelog_text.strip() or is_clear(changelog_text) else pub.normalize_changelog(changelog_text)
        if normalized:
            meta["updateLog"] = normalized
        else:
            meta.pop("updateLog", None)
        changed.append("更新日志")

    return changed


def fetch_repo_file(module_id: str) -> bytes:
    for attempt in range(3):
        response = requests.get(
            f"{pub.DOWNLOAD_BASE}/{module_id}.zip",
            params={"t": int(time.time() * 1000) + attempt},
            headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
            timeout=90,
        )
        if response.status_code == 200:
            return response.content
        time.sleep(2)
    raise pub.PublishError("读取当前模块包失败，请稍后重试")


def main() -> int:
    try:
        issue = pub.load_issue_context()
        title = str(os.environ.get("ISSUE_TITLE") or issue.get("title") or "").strip()
        body = str(issue.get("body") or os.environ.get("ISSUE_BODY", ""))
        match = TITLE_RE.fullmatch(title)
        key_match = KEY_RE.fullmatch(section_text(body, "模块通道与编号"))
        if match and key_match and match.groups() != key_match.groups():
            raise pub.PublishError("「模块通道与编号」与修改标题不一致，请勿修改该字段")
        selected = match or key_match
        if not selected:
            raise pub.PublishError("修改标题格式不正确，应为「[模块修改] 通道:模块编号」")
        channel, module_id = selected.group(1), selected.group(2)
        author = pub.require_owner_identity(issue, "修改模块信息")
        if not pub.GITEE_TOKEN:
            raise pub.PublishError("服务端未配置 GITEE_TOKEN，无法修改模块")
        select_repo(channel)
        index, _ = atomic.read_live_index(pub)
        current = next(
            (item for item in index.get("modules", []) if isinstance(item, dict) and item.get("id") == module_id),
            None,
        )
        if current is None:
            raise pub.PublishError(f"{CHANNEL_NAMES[channel]}仓库中没有模块 {module_id}")
        old_zip = fetch_repo_file(module_id)
        expected_md5 = str(current.get("md5") or "").strip().lower()
        expected_sha256 = str(current.get("sha256") or "").strip().lower()
        if expected_md5 and hashlib.md5(old_zip).hexdigest() != expected_md5:
            raise pub.PublishError("线上模块包摘要与索引不一致，请稍后重试")
        if expected_sha256 and hashlib.sha256(old_zip).hexdigest() != expected_sha256:
            raise pub.PublishError("线上模块包 SHA-256 与索引不一致，请稍后重试")
        if not release_signing.verify_module_entry(current):
            raise pub.PublishError("线上模块包签名校验失败，已拒绝修改")
        meta, dex = pub.load_package(old_zip, allow_non_dex=pub.is_utility_tool_module(module_id))
        if meta.get("id") != module_id:
            raise pub.PublishError("模块包内的 id 与修改目标不一致")
        old_meta = dict(current)
        existing_code = current.get("versionCode")
        replaced = False
        uploaded_raw = b""
        urls = pub.extract_attachment_urls(body)
        if urls:
            uploaded = None
            last_error = "上传内容不是有效的 APK 或模块包"
            for url in urls:
                try:
                    candidate = pub.download_attachment(url, os.environ.get("GITHUB_TOKEN", ""))
                    parsed = pub.parse_upload(candidate)
                    uploaded = parsed
                    uploaded_raw = candidate
                    break
                except pub.PublishError as exc:
                    last_error = str(exc)
            if uploaded is None:
                raise pub.PublishError(last_error)
            new_meta, new_dex = uploaded
            if new_meta.get("id") != module_id:
                raise pub.PublishError(
                    f"替换模块包的 id（{new_meta.get('id')}）与当前模块 {module_id} 不一致"
                )
            new_code = new_meta.get("versionCode")
            if isinstance(existing_code, int) and isinstance(new_code, int) and new_code <= existing_code:
                raise pub.PublishError(
                    f"替换模块包时 versionCode 必须高于当前版本（当前 {existing_code}，上传 {new_code}）"
                )
            meta, dex = new_meta, new_dex
            replaced = True
        sync_editable_from_index(meta, current)
        pub.apply_identity_to_meta(meta, current)
        changed = apply_edit_fields(meta, body, old_meta)
        if not changed and not replaced:
            raise pub.PublishError("没有填写需要修改的模块信息，也没有上传新的模块包")
        if "原始开源链接" in changed:
            developers = pub.resolve_upstream_developers(meta.get("upstreamUrl"))
            if developers:
                meta["developers"] = developers
            else:
                meta.pop("developers", None)
        pub.validate_meta(meta)
        pub.enforce_hot_toggle_policy(meta, current)
        canonical = pub.build_canonical_package(meta, dex)
        if len(canonical) > pub.MAX_MODULE_BYTES:
            raise pub.PublishError("生成的模块包超过 16MB 上限")
        security_summary = ""
        if replaced:
            try:
                scan_parts = [scan.collect_scan_text(canonical)]
                if uploaded_raw:
                    scan_parts.insert(0, scan.collect_scan_text(uploaded_raw))
            except scan.SecurityScanError as exc:
                raise pub.ModuleRejected(module_id, channel, f"安全检测失败：{exc}") from exc
            security = scan.local_security_scan("\n".join(scan_parts), module_id)
            vt = scan.virustotal_scan(canonical)
            reasons: list[str] = []
            if str(vt.get("summary") or "").startswith("发现风险"):
                engines = "、".join(vt.get("engines") or [])
                reasons.append(
                    "检测到恶意代码：" + str(vt.get("summary")) + (f"（{engines}）" if engines else "")
                )
            for reason in security.get("rejectReasons") or []:
                if reason not in reasons:
                    reasons.append(str(reason))
            if reasons:
                raise pub.ModuleRejected(module_id, channel, "；".join(reasons))
            security_summary = str(security.get("summary") or "")

        message = f"修改扩展模块 {module_id} 信息"
        pub.put_file(f"modules/{module_id}.zip", canonical, message)
        clean_meta = pub.public_meta(meta)
        source_meta_path = f"source/{module_id}/module.json"
        if pub.get_file_sha(source_meta_path):
            pub.put_file(source_meta_path, (json.dumps(clean_meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), message)
            if replaced and pub.get_file_sha(f"source/{module_id}/classes.dex"):
                pub.put_file(f"source/{module_id}/classes.dex", dex, message)

        normalized_log = pub.normalize_changelog(str(meta.get("updateLog") or ""))
        entry = {k: v for k, v in clean_meta.items() if k not in ("size", "md5", "downloadUrl", "updateLog")}
        entry["updateLog"] = normalized_log if "更新日志" in changed else (
            normalized_log or str(meta.get("updateLog") or current.get("updateLog") or "")
        )
        entry["size"] = len(canonical)
        entry["md5"] = hashlib.md5(canonical).hexdigest()
        entry = release_signing.sign_module_entry(entry, canonical)
        entry["downloadUrl"] = f"{pub.DOWNLOAD_BASE}/{module_id}.zip"
        pub.ensure_index_entry_size(entry)
        atomic.replace_module_entry(pub, module_id, entry, message)
        pub.verify_online(module_id, int(meta["versionCode"]), canonical)

        upstream_changed = "原始开源链接" in changed
        upstream_result = bind_upstream.bind_upstream(meta, author) if str(meta.get("upstreamUrl") or "").strip() else {}
        changed_text = "、".join(changed + (["模块包"] if replaced else [])) or "无"
        lines = [
            "## 模块信息修改成功",
            "",
            f"- 模块：{meta.get('name')}（`{module_id}`）",
            f"- 通道：{CHANNEL_NAMES[channel]}",
            f"- 版本：{meta.get('version')}（{meta.get('versionCode')}）",
            f"- 修改内容：{changed_text}",
            f"- 大小：{len(canonical)} 字节",
            f"- MD5：`{hashlib.md5(canonical).hexdigest()}`",
        ]
        if replaced:
            lines.append(f"- 恶意代码检测：{security_summary or '已完成'}")
        if upstream_changed:
            if upstream_result.get("bound"):
                lines.append(f"- 已更新原始开源链接并绑定上游：{upstream_result.get('url')}")
            else:
                lines.append(f"- 已更新原始开源链接（未绑定自动更新：{upstream_result.get('reason', '非 GitHub 仓库')}）")
        lines.extend(["", "已回读线上索引和模块包校验通过，回到「对话通知 → 扩展模块」下拉刷新即可看到。"])
        github.github_comment("\n".join(lines))
        github.github_close("completed")
        print(json.dumps({"edited": module_id, "channel": channel, "changed": changed, "replaced": replaced}, ensure_ascii=False))
        return 0
    except pub.ModuleRejected as exc:
        cleanup = pub.cleanup_rejected_files(exc.module_id, exc.channel, exc.reason)
        pub.ensure_label(pub.REJECT_LABEL, "CF222E", "驳回的模块")
        pub.remove_label(pub.APPROVAL_LABEL)
        lines = [
            "## 模块修改已驳回",
            "",
            f"- 模块：`{exc.module_id}`",
            f"- 通道：{CHANNEL_NAMES.get(exc.channel, exc.channel)}",
            f"- 驳回原因：{exc.reason}",
        ]
        lines.extend(pub.format_cleanup_result(cleanup))
        lines.extend(["", "本次修改未发布，修改后可重新提交修改 Issue。"])
        github.github_comment("\n".join(lines))
        github.github_close("not_planned")
        print(json.dumps({"rejected": True, "moduleId": exc.module_id, "reason": exc.reason, "cleanup": cleanup}, ensure_ascii=False))
        return 0
    except pub.PublishError as exc:
        github.github_comment(f"## 模块信息修改失败\n\n{security_utils.safe_exception_text(exc)}\n\n修正后可编辑本 Issue 重新触发。")
        print(f"edit failed: {security_utils.safe_exception_text(exc)}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - workflow must report a clean status to the issue
        github.github_comment(f"## 模块信息修改失败\n\n处理修改时出现异常：{security_utils.safe_exception_text(exc)}")
        print(f"edit failed: {security_utils.safe_exception_text(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
