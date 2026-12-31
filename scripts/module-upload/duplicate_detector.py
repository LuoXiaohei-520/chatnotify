#!/usr/bin/env python3
"""扩展模块上传重复检测：与正式版、测试版已有模块比对结构、代码骨架和元信息。"""

from __future__ import annotations

import base64
import difflib
import hashlib
import json
import os
import re
import struct
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import urlparse

import requests

import publish_module as base
import release_signing

STABLE_REPO = os.environ.get("DUP_STABLE_REPO", "LuoXiaohei520/chatnotify-modules").strip()
STABLE_BRANCH = os.environ.get("DUP_STABLE_BRANCH", "master").strip()
BETA_REPO = os.environ.get("DUP_BETA_REPO", "LuoXiaohei520/chatnotify-modules-beta").strip()
BETA_BRANCH = os.environ.get("DUP_BETA_BRANCH", "master").strip()
GITEE_API = "https://gitee.com/api/v5"
GENERATED_PREFIXES = (
    "Lcom/chatnotify/compat/",
    "Lde/robv/android/xposed/",
    "Lcom/liquidglass/chatnotify/plugin/",
    "Lcom/android/tools/",
    "Lkotlin/",
    "Lkotlinx/",
    "Landroidx/",
    "Lcom/google/",
    "Lorg/jetbrains/",
    "Lorg/intellij/",
    "Lorg/json/",
    "Lokhttp3/",
    "Lokio/",
    "Lretrofit2/",
    "Lcom/squareup/",
    "Lorg/apache/",
)
MAX_MODULE_BYTES = base.MAX_MODULE_BYTES
ADMIN_LOGIN = base.OWNER_LOGIN


def _is_duplicate_exempt(actor_id: str, item: dict[str, Any]) -> bool:
    uid = base.norm_user_id(actor_id)
    return bool(uid) and uid in base.maintainer_ids(item)


def is_admin_id(value: Any) -> bool:
    return base.is_admin_user_id(value)


def _is_update_authorized(actor_id: str, item: dict[str, Any]) -> bool:
    uid = base.norm_user_id(actor_id)
    return bool(uid) and (is_admin_id(uid) or uid in base.update_authorized_ids(item))


def _read_uleb128(data: bytes, offset: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while offset < len(data) and shift < 35:
        byte = data[offset]
        offset += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            break
        shift += 7
    return result, offset


def _dex_strings(data: bytes) -> list[str]:
    if len(data) < 112 or not data.startswith(b"dex\n"):
        return []
    count, table_off = struct.unpack_from("<II", data, 0x38)
    strings: list[str] = []
    for index in range(min(count, 200000)):
        pos = table_off + index * 4
        if pos + 4 > len(data):
            break
        str_off = struct.unpack_from("<I", data, pos)[0]
        if str_off >= len(data):
            strings.append("")
            continue
        _, start = _read_uleb128(data, str_off)
        end = data.find(b"\x00", start)
        if end < 0:
            end = len(data)
        raw = data[start:end]
        try:
            text = raw.decode("utf-8", "replace")
        except Exception:
            text = raw.decode("latin1", "replace")
        strings.append(text)
    return strings


def dex_structure(dex: bytes) -> dict[str, Any]:
    """提取 DEX 自身类和成员签名，排除宿主适配器生成的公共运行时类。"""
    info: dict[str, Any] = {"hash": hashlib.sha256(dex).hexdigest(), "classes": set(), "methods": set(), "fields": set()}
    if len(dex) < 112 or not dex.startswith(b"dex\n"):
        return {**info, "parse_ok": False}
    strings = _dex_strings(dex)
    try:
        type_count, type_off = struct.unpack_from("<II", dex, 0x40)
        proto_ids_size, proto_off = struct.unpack_from("<II", dex, 0x48)
        field_ids_size, field_off = struct.unpack_from("<II", dex, 0x50)
        method_ids_size, method_off = struct.unpack_from("<II", dex, 0x58)
        class_defs_size, class_off = struct.unpack_from("<II", dex, 0x60)
    except struct.error:
        return {**info, "parse_ok": False}

    def string_at(idx: int) -> str:
        return strings[idx] if 0 <= idx < len(strings) else ""

    type_names: list[str] = []
    for i in range(min(type_count, 200000)):
        pos = type_off + i * 4
        if pos + 4 > len(dex):
            break
        type_names.append(string_at(struct.unpack_from("<I", dex, pos)[0]))

    def type_at(idx: int) -> str:
        return type_names[idx] if 0 <= idx < len(type_names) else ""

    def is_own(desc: str) -> bool:
        return desc in info["classes"]

    for i in range(min(class_defs_size, 200000)):
        pos = class_off + i * 32
        if pos + 32 > len(dex):
            break
        class_type_idx = struct.unpack_from("<I", dex, pos)[0]
        desc = type_at(class_type_idx)
        if desc and not desc.startswith(GENERATED_PREFIXES):
            info["classes"].add(desc)

    def proto_sig(proto_idx: int) -> str:
        pos = proto_off + proto_idx * 12
        if proto_idx < 0 or pos + 12 > len(dex):
            return ""
        _, return_type_idx, parameters_off = struct.unpack_from("<III", dex, pos)
        params: list[str] = []
        if parameters_off and parameters_off + 4 <= len(dex):
            size = struct.unpack_from("<I", dex, parameters_off)[0]
            for j in range(min(size, 64)):
                p = parameters_off + 4 + j * 2
                if p + 2 <= len(dex):
                    params.append(type_at(struct.unpack_from("<H", dex, p)[0]))
        return "(" + "".join(params) + ")" + type_at(return_type_idx)

    for i in range(min(method_ids_size, 400000)):
        pos = method_off + i * 8
        if pos + 8 > len(dex):
            break
        class_idx, proto_idx, name_idx = struct.unpack_from("<HHI", dex, pos)
        desc = type_at(class_idx)
        if is_own(desc):
            info["methods"].add(f"{desc}->{string_at(name_idx)}{proto_sig(proto_idx)}")

    for i in range(min(field_ids_size, 400000)):
        pos = field_off + i * 8
        if pos + 8 > len(dex):
            break
        class_idx, type_idx, name_idx = struct.unpack_from("<HHI", dex, pos)
        desc = type_at(class_idx)
        if is_own(desc):
            info["fields"].add(f"{desc}->{string_at(name_idx)}:{type_at(type_idx)}")
    info["parse_ok"] = bool(info["classes"] or info["methods"] or info["fields"])
    return info


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 0.0
    return len(a & b) / max(1, len(a | b))


def _normalize_text(value: Any) -> str:
    text = str(value or "").strip().lower()
    return re.sub(r"\s+", "", text)


def _text_similarity(a: Any, b: Any) -> float:
    left, right = _normalize_text(a), _normalize_text(b)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    return difflib.SequenceMatcher(None, left, right).ratio()


def _list_similarity(a: Any, b: Any) -> float:
    left = {str(item).strip() for item in (a or []) if str(item).strip()}
    right = {str(item).strip() for item in (b or []) if str(item).strip()}
    return _jaccard(left, right)


def _is_shared_entry(entry: str) -> bool:
    return entry in ("", "com.chatnotify.compat.XposedPluginAdapter")


def similarity(candidate_meta: dict[str, Any], candidate_dex: bytes, existing_meta: dict[str, Any], existing_dex: bytes) -> dict[str, Any]:
    a, b = dex_structure(candidate_dex), dex_structure(existing_dex)
    method_sim = _jaccard(a["methods"], b["methods"])
    class_sim = _jaccard(a["classes"], b["classes"])
    field_sim = _jaccard(a["fields"], b["fields"])
    structure_sim = max(method_sim, class_sim, field_sim, (method_sim + class_sim + field_sim) / 3.0)
    exact_code = a["hash"] == b["hash"] and bool(candidate_dex)
    name_sim = max(_text_similarity(candidate_meta.get("name"), existing_meta.get("name")), 0.0)
    summary_sim = max(
        _text_similarity(candidate_meta.get("summary"), existing_meta.get("summary")),
        _text_similarity(candidate_meta.get("description"), existing_meta.get("description")),
    )
    scope_sim = _list_similarity(candidate_meta.get("scope"), existing_meta.get("scope"))
    entry_a = str(candidate_meta.get("entry") or "").strip()
    entry_b = str(existing_meta.get("entry") or "").strip()
    entry_same = bool(entry_a) and entry_a == entry_b
    entry_strong = entry_same and not _is_shared_entry(entry_a)
    duplicate = False
    reasons: list[str] = []
    if exact_code:
        duplicate, reasons = True, ["代码结构完全相同"]
    elif structure_sim >= 0.88 and (a["methods"] or a["classes"]):
        duplicate, reasons = True, [f"代码结构相似度 {structure_sim:.0%}"]
    elif structure_sim >= 0.68 and (entry_strong or (scope_sim >= 0.8 and summary_sim >= 0.65)):
        duplicate, reasons = True, [f"代码结构相似度 {structure_sim:.0%}", "入口/作用域/介绍高度一致"]
    elif entry_strong and scope_sim >= 0.99 and (name_sim >= 0.82 or summary_sim >= 0.82):
        duplicate, reasons = True, ["入口、作用域和名称/介绍高度一致"]
    elif structure_sim >= 0.25 and scope_sim >= 0.99 and summary_sim >= 0.92 and len(_normalize_text(candidate_meta.get("summary"))) >= 12:
        duplicate, reasons = True, ["代码结构、作用域和介绍高度一致"]
    return {
        "duplicate": duplicate,
        "reasons": reasons,
        "structure": round(structure_sim, 4),
        "method": round(method_sim, 4),
        "class": round(class_sim, 4),
        "exactCode": exact_code,
        "name": round(name_sim, 4),
        "summary": round(summary_sim, 4),
        "scope": round(scope_sim, 4),
        "entrySame": entry_same,
        "entry": entry_b,
    }


def _read_index(repo: str, branch: str) -> list[dict[str, Any]]:
    token = os.environ.get("GITEE_TOKEN", "").strip()
    index = None
    if token:
        try:
            response = requests.get(
                f"{GITEE_API}/repos/{repo}/contents/modules.json",
                params={"ref": branch},
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=45,
            )
            if response.status_code == 200:
                content = (response.json() or {}).get("content") or ""
                if content:
                    index = json.loads(base64.b64decode(content).decode("utf-8"))
        except Exception:  # noqa: BLE001
            index = None
    if index is None:
        response = requests.get(
            f"https://gitee.com/{repo}/raw/{branch}/modules.json",
            params={"t": int(time.time() * 1000)},
            headers={"Cache-Control": "no-cache"},
            timeout=45,
        )
        if response.status_code != 200:
            raise base.PublishError(f"重复检测读取仓库索引失败：{repo}（HTTP {response.status_code}）")
        index = response.json()
    modules = index.get("modules") if isinstance(index, dict) else None
    if not isinstance(modules, list) or not isinstance(index, dict):
        raise base.PublishError(f"重复检测读取仓库索引无效：{repo}")
    if not release_signing.verify_index(index):
        raise base.PublishError(f"重复检测的仓库索引签名校验失败，已拒绝继续：{repo}")
    return [item for item in modules if isinstance(item, dict)]


def _module_bytes(item: dict[str, Any]) -> bytes:
    url = str(item.get("downloadUrl") or "").strip()
    if url:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            url = ""
    if not url:
        raise base.PublishError("已有模块缺少下载地址")
    last_error = "无响应"
    for attempt in range(2):
        try:
            response = requests.get(
                url,
                params={"t": int(time.time() * 1000) + attempt},
                timeout=60,
                headers={"Cache-Control": "no-cache"},
            )
            if response.status_code == 200:
                data = response.content
                if len(data) > MAX_MODULE_BYTES:
                    raise base.PublishError("已有模块包超过大小限制")
                return data
            last_error = f"HTTP {response.status_code}"
        except requests.RequestException as exc:
            last_error = str(exc)
    raise base.PublishError(f"重复检测下载已有模块失败：{last_error}")


def _load_existing(item: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
    return base.load_package(_module_bytes(item))


def check_duplicate(meta: dict[str, Any], dex: bytes) -> None:
    """先校验同编号更新的权限和是否降级，再与正式版、测试版其他模块比对重复。"""
    candidate_id = str(meta.get("id") or "").strip()
    candidate_name = str(meta.get("name") or candidate_id)
    actor_id = base.current_actor_id()
    if not actor_id:
        raise base.ModuleRejected("", "beta", "缺少 GitHub 身份编号，无法确认更新权限，已驳回")
    update_target = base.update_target_from_title(os.environ.get("ISSUE_TITLE", ""))
    if update_target and candidate_id != update_target:
        raise base.ModuleRejected(
            "",
            "beta",
            f"上传的模块包编号 `{candidate_id}` 与要更新的模块 `{update_target}` 不一致，请上传目标模块的新版本包",
        )
    candidate_code = meta.get("versionCode")
    same_id_entries: list[tuple[str, str, dict[str, Any]]] = []
    targets: list[tuple[str, str, dict[str, Any]]] = []
    for channel, repo, branch in (("正式版", STABLE_REPO, STABLE_BRANCH), ("测试版", BETA_REPO, BETA_BRANCH)):
        try:
            modules = _read_index(repo, branch)
        except requests.RequestException as exc:
            raise base.PublishError(f"重复检测读取{channel}索引网络失败：{exc}") from exc
        for item in modules:
            existing_id = str(item.get("id") or "").strip()
            if not existing_id:
                continue
            if existing_id == candidate_id:
                same_id_entries.append((channel, existing_id, item))
            elif base.is_utility_tool_module(existing_id):
                # 纯按钮工具模块的 classes.dex 是加密占位数据，不参与代码查重。
                continue
            else:
                targets.append((channel, existing_id, item))

    if update_target and not same_id_entries:
        raise base.ModuleRejected(
            "",
            "beta",
            f"要更新的模块 `{update_target}` 不存在，请改用上传新模块",
        )
    uploader = ""
    uploader_id = ""
    maintainers: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    developers: list[dict[str, str]] = []
    seen_developer_ids: set[str] = set()
    for _channel, _existing_id, item in same_id_entries:
        login = str(item.get("uploader") or "").strip()
        if login and not uploader:
            uploader = login
        uid = base.norm_user_id(item.get("uploaderId"))
        if uid and not uploader_id:
            uploader_id = uid
        for entry in base.normalize_maintainers(item.get("maintainers")):
            entry_id = base.norm_user_id(entry.get("id"))
            if entry_id and entry_id not in seen_ids:
                seen_ids.add(entry_id)
                maintainers.append(entry)
        developer_entries = base.normalize_developers(item.get("developers"))
        if not developer_entries and str(item.get("upstreamUrl") or "").strip():
            try:
                developer_entries = base.resolve_upstream_developers(item.get("upstreamUrl"))
            except base.PublishError:
                developer_entries = []
        for entry in developer_entries:
            entry_id = base.norm_user_id(entry.get("id"))
            if entry_id and entry_id not in seen_developer_ids:
                seen_developer_ids.add(entry_id)
                developers.append(entry)
    identity: dict[str, Any] = {}
    if uploader:
        identity["uploader"] = uploader
    if uploader_id:
        identity["uploaderId"] = uploader_id
    if maintainers:
        identity["maintainers"] = maintainers
    if developers:
        identity["developers"] = developers
    for channel, existing_id, item in same_id_entries:
        old_code = item.get("versionCode")
        old_version = str(item.get("version") or "").strip()
        if isinstance(old_code, int) and isinstance(candidate_code, int):
            if candidate_code == old_code or (update_target and candidate_code < old_code):
                raise base.ModuleRejected(
                    "",
                    "beta",
                    f"版本必须高于旧版本：模块 `{existing_id}` 在{channel}当前版本为 "
                    f"{('v' + old_version + ' ') if old_version else ''}versionCode={old_code}，"
                    f"本次上传 versionCode={candidate_code}，请提升版本后重试",
                )
            if candidate_code < old_code and not is_admin_id(actor_id):
                raise base.ModuleRejected(
                    "",
                    "beta",
                    f"不允许降级：模块 `{existing_id}` 在{channel}当前版本为 versionCode={old_code}，"
                    f"本次上传的是旧版本 versionCode={candidate_code}，请联系管理员 @{ADMIN_LOGIN} 处理",
                )
    if same_id_entries and not _is_update_authorized(actor_id, identity):
        existing_id = same_id_entries[0][1]
        raise base.ModuleRejected(
            "",
            "beta",
            f"无权更新已有模块：`{existing_id}` 仅原上传者、原始开源模块开发者、管理员显式绑定的维护者或站点管理员可以更新，"
            f"请使用有权限的 GitHub 账号，或联系管理员 @{ADMIN_LOGIN} 处理",
        )
    if same_id_entries:
        base.apply_identity_to_meta(meta, identity)

    if not targets:
        return
    matches: list[str] = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {
            pool.submit(_load_existing, item): (channel, existing_id, item)
            for channel, existing_id, item in targets
        }
        for future in as_completed(futures):
            channel, existing_id, item = futures[future]
            try:
                existing_meta, existing_dex = future.result()
            except base.PublishError as exc:
                raise base.PublishError(
                    f"重复检测读取{channel}已有模块「{item.get('name') or existing_id}」失败：{exc}"
                ) from exc
            except Exception as exc:  # noqa: BLE001 - 防止损坏 zip 悄悄绕过重复检测
                raise base.PublishError(
                    f"重复检测解析{channel}已有模块「{item.get('name') or existing_id}」失败：{exc}"
                ) from exc
            result = similarity(meta, dex, existing_meta, existing_dex)
            if not result["duplicate"]:
                continue
            ownership = dict(existing_meta)
            ownership.update({key: value for key, value in item.items() if value not in (None, "", [])})
            if _is_duplicate_exempt(actor_id, ownership):
                continue
            reasons = "、".join(result["reasons"])
            matches.append(
                f"{channel}「{existing_meta.get('name') or existing_id}」（`{existing_id}`）：{reasons}"
            )
    if matches:
        # 不传 candidate_id，避免驳回流程清理掉与上传模块同名的既有模块文件。
        raise base.ModuleRejected(
            "",
            "beta",
            f"与已有模块重复，已驳回上传：「{candidate_name}」（`{candidate_id}`）；{'；'.join(matches[:4])}",
        )
