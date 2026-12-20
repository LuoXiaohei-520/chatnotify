#!/usr/bin/env python3
"""扩展模块上传：分离「原始开源链接」，解析并自动识别「开源项目声明」。"""

from __future__ import annotations

import io
import json
import re
import zipfile
from typing import Any
from urllib.parse import urlparse

import publish_module as base

DECL_URL_RE = re.compile(r"https?://[A-Za-z0-9_\-./?%&=+#:@!$'*,;~]+")
RAW_URL_RE = re.compile(r"https?://[^\s<>\"'\)]+")


def issue_section(body: str, heading: str) -> str:
    pattern = re.compile(r"^###\s*" + re.escape(heading) + r"\s*$(.*?)(?=^###\s|\Z)", re.M | re.S)
    match = pattern.search(body)
    return match.group(1).strip() if match else ""


def clean_issue_text(text: str) -> str:
    value = text.strip()
    return "" if value.startswith("_No response_") else value


def source_name_from_url(url: str) -> str:
    parsed = urlparse(url)
    parts = [part for part in parsed.path.split("/") if part]
    if parts:
        name = parts[-1][:-4] if parts[-1].endswith(".git") else parts[-1]
        if name:
            return name
    return parsed.netloc or url


def parse_open_source_text(text: str, *, strict: bool = False) -> list[dict[str, str]]:
    """把「名称 | 链接 | 备注」逐行声明解析为模块 openSource 列表。"""
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("_No response_"):
            continue
        line = re.sub(r"^(?:[-*•]+|\d+[.、)])\s*", "", line).strip()
        match = DECL_URL_RE.search(line)
        if not match:
            if strict:
                raise base.PublishError("「开源项目声明」每行都需要包含完整链接，并以 https:// 开头；格式：名称 | 链接 | 备注")
            continue
        url = match.group(0).rstrip(".,;!?，。；！？、（）()[]【】<>「」")
        if not urlparse(url).netloc:
            if strict:
                raise base.PublishError("「开源项目声明」里的链接格式不正确，请填写完整 https:// 链接")
            continue
        if url in seen:
            continue
        seen.add(url)
        parts = [part.strip() for part in re.split(r"[|｜]", line)]
        name = note = ""
        if len(parts) >= 2:
            url_index = next((index for index, part in enumerate(parts) if DECL_URL_RE.search(part)), -1)
            if url_index >= 0:
                before = [part for part in parts[:url_index] if part]
                after = [part for part in parts[url_index + 1:] if part]
                name = before[0] if before else ""
                note = " ".join(after)
        else:
            before = line[:match.start()].strip()
            after = line[match.end():].strip()
            name = before if len(before) <= 120 else ""
            note = after
        name = name.strip(" \t-—–:：,，;；·|｜")[:100] or source_name_from_url(url)
        note = note.lstrip(" \t-—–:：,，;；·|｜").strip()[:300]
        item = {"name": name, "url": url}
        if note:
            item["note"] = note
        entries.append(item)
    return entries


def normalize_open_source(value: Any) -> list[dict[str, str]]:
    if value is None:
        return []
    if isinstance(value, str):
        return parse_open_source_text(value)
    items = value if isinstance(value, list) else [value]
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, str):
            for entry in parse_open_source_text(item):
                if entry["url"] not in seen:
                    seen.add(entry["url"])
                    entries.append(entry)
            continue
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip().rstrip(".,;!?，。；！？、（）()[]【】<>「」")
        if not url or not urlparse(url).netloc or not url.lower().startswith(("http://", "https://")):
            continue
        if url in seen:
            continue
        seen.add(url)
        name = str(item.get("name") or "").strip()[:100] or source_name_from_url(url)
        note = str(item.get("note") or "").strip()[:300]
        entry = {"name": name, "url": url}
        if note:
            entry["note"] = note
        entries.append(entry)
    return entries


def apply_meta_open_source(meta: dict[str, Any]) -> None:
    entries = normalize_open_source(meta.get("openSource"))
    if entries:
        meta["openSource"] = entries
    else:
        meta.pop("openSource", None)


def read_source_open_source(raw_zip: bytes) -> list[dict[str, str]]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw_zip))
    except zipfile.BadZipFile:
        return []
    with archive:
        candidates: list[tuple[int, int, str]] = []
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = info.filename
            if name != "module.json" and not name.endswith("/module.json"):
                continue
            parts = [part for part in name.split("/")[:-1] if part]
            if any(part in ("build", ".gradle", "node_modules", "__MACOSX") for part in parts):
                continue
            priority = 0 if name == "module.json" else 1 if name.endswith("assets/module.json") else 2
            candidates.append((priority, len(parts), name))
        for _, _, name in sorted(candidates):
            try:
                if archive.getinfo(name).file_size > 2 * 1024 * 1024:
                    continue
                data = json.loads(archive.read(name).decode("utf-8-sig"))
            except (KeyError, UnicodeDecodeError, json.JSONDecodeError, OSError):
                continue
            if isinstance(data, dict):
                entries = normalize_open_source(data.get("openSource"))
                if entries:
                    return entries
    return []


def mask_original_source_section(body: str) -> str:
    """让基础发布脚本忽略旧「原始开源链接」段落，避免覆盖模块的 openSource 声明。"""
    return re.sub(r"(?m)^###\s*原始开源链接\s*$", "### 原始开源链接（已分离）", body, count=1)


def apply_upload_declarations(meta: dict[str, Any], issue_body: str) -> None:
    source_text = clean_issue_text(issue_section(issue_body, "原始开源链接"))
    if source_text:
        urls = [url.rstrip(".,;!?，。；！？、") for url in RAW_URL_RE.findall(source_text) if urlparse(url).netloc]
        if not urls:
            raise base.PublishError("「原始开源链接」需要填写完整链接，并以 https:// 开头")
        meta["upstreamUrl"] = urls[0]
    declaration_text = clean_issue_text(issue_section(issue_body, "开源项目声明"))
    if declaration_text:
        entries = parse_open_source_text(declaration_text, strict=True)
        if not entries:
            raise base.PublishError("「开源项目声明」至少需要填写一条包含完整链接的声明")
        meta["openSource"] = entries
    else:
        apply_meta_open_source(meta)
