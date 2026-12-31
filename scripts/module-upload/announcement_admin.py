#!/usr/bin/env python3
"""公告云端管理：管理员发布/定时发布/删除公告，以及定时同步节日节气祝福。"""

from __future__ import annotations

import base64
import hashlib
import html
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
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
MAX_PINNED = 3
MAX_CONTENT = 2000
MAX_BODY = 64 * 1024
MAX_IMAGES = 4
MAX_IMAGE_URL = 1000
MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_IMAGE_REDIRECTS = 6
ANNOUNCEMENT_IMAGE_DIR = "announcement-images"
MAX_LINE_NUMBER = 2000
MIN_TIME = 1_700_000_000_000
MAX_TIME = 4_102_444_800_000
TZ = timezone(timedelta(hours=8))
FESTIVAL_HOUR = 0
FESTIVAL_LOOKAHEAD_DAYS = 366
CALENDAR_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "announcement_festivals.json")
MEMORIAL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "announcement_memorials.json")
CALENDAR_IMAGES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "announcement_calendar_images.json")
MAX_CALENDAR_BYTES = 256 * 1024
MAX_CALENDAR_IMAGES_BYTES = 128 * 1024
MAX_CALENDAR_EVENTS = 2000
KNOWN_SECTIONS = ("公告类型", "公告内容", "定时日期", "定时时间", "图片插入")
SECTION_RE = re.compile(r"(?m)^###[ \t]*(" + "|".join(KNOWN_SECTIONS) + r")[ \t]*$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{7,47}$")
DELETE_TITLE_RE = re.compile(r"^\[删除公告\]\s+([a-z0-9][a-z0-9_-]{7,47})\s*$")
UNPIN_TITLE_RE = re.compile(r"^\[取消置顶\]\s+([a-z0-9][a-z0-9_-]{7,47})\s*$")
PIN_TITLE_RE = re.compile(r"^\[置顶公告\]\s+([a-z0-9][a-z0-9_-]{7,47})\s*$")
PUBLISH_TITLE_RE = re.compile(r"^\[发布公告\]")
PLAIN_SCHEDULE_RE = re.compile(
    r"定时公告[ \t]*[:：]?[ \t]*"
    r"(\d{4})[ \t]*[-/.年][ \t]*(\d{1,2})[ \t]*[-/.月][ \t]*(\d{1,2})[ \t]*日?[ \t]*"
    r"(?:[,，、][ \t]*|[ \t]+)?"
    r"(\d{1,2})[ \t]*[:：时点][ \t]*(\d{1,2})[ \t]*分?"
)
PIN_COMMAND = "-请置顶"
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
IMAGE_TOKEN_RE = re.compile(
    r"!\[[^\]]*\]\(\s*(https://[^\s)]+)(?:\s+\"[^\"]*\")?\s*\)"
    r"|<img\b[^>]*\bsrc\s*=\s*[\"'](https://[^\"'\s]+)[\"'][^>]*>",
    re.IGNORECASE,
)
CONFLICT_STATUS = (400, 404, 409, 412, 422)
CATEGORIES = ("public", "scheduled", "festival", "memorial")
IMAGE_HOSTS = ("github.com", "gitee.com")
IMAGE_SUFFIXES = (".githubusercontent.com", ".giteeusercontent.com")
GITHUB_IMAGE_REDIRECT_HOSTS = {"github-production-user-asset-6210df.s3.amazonaws.com"}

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


def valid_image_url(raw: Any, *, redirect: bool = False) -> bool:
    if not isinstance(raw, str):
        return False
    url = raw.strip()
    if not url or len(url) > MAX_IMAGE_URL or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme != "https" or not host or parsed.username or parsed.password or port not in (None, 443):
        return False
    if host in IMAGE_HOSTS:
        allowed = True
    elif redirect and host in GITHUB_IMAGE_REDIRECT_HOSTS:
        allowed = True
    else:
        allowed = any(host.endswith(suffix) and len(host) > len(suffix) for suffix in IMAGE_SUFFIXES)
    return allowed and parsed.path not in ("", "/") and parsed.fragment == ""


def is_official_announcement_image(url: Any) -> bool:
    """只接受官方仓库 announcement-images 下固定提交的图片，防止外部图片被替换或删除。"""
    if not isinstance(url, str):
        return False
    try:
        parsed = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return False
    if parsed.scheme != "https" or parsed.hostname != "gitee.com" or parsed.port not in (None, 443):
        return False
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        return False
    pattern = (
        rf"/{re.escape(GITEE_OWNER)}/{re.escape(GITEE_REPO)}/raw/[0-9a-f]{{40}}/"
        rf"{re.escape(ANNOUNCEMENT_IMAGE_DIR)}/[0-9a-f]{{32}}\.(?:jpg|png|gif|webp)"
    )
    return bool(re.fullmatch(pattern, parsed.path))


def _resolve_public_image_ip(host: str) -> str:
    """解析并校验全部 DNS 地址，禁止内网/回环/链路本地/保留地址。"""
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise AdminError("公告图片域名解析失败") from exc
    addresses: list[str] = []
    for info in infos:
        sockaddr = info[4] if len(info) > 4 else ()
        if not sockaddr:
            continue
        addr_text = str(sockaddr[0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(addr_text)
        except ValueError:
            raise AdminError("公告图片地址无效") from None
        if not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            raise AdminError("公告图片地址不允许指向内网或保留地址")
        addresses.append(addr_text)
    if not addresses:
        raise AdminError("公告图片域名解析失败")
    return addresses[0]


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """固定连接已校验的 IP，同时按原域名做 TLS 校验，防止 DNS 重绑定 SSRF。"""

    def __init__(self, host: str, pinned_ip: str) -> None:
        super().__init__(host, 443, timeout=TIMEOUT, context=ssl.create_default_context())
        self._pinned_ip = pinned_ip

    def connect(self) -> None:
        sock = socket.create_connection((self._pinned_ip, self.port), self.timeout, self.source_address)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def fetch_announcement_image(url: str) -> tuple[bytes, str]:
    if not valid_image_url(url):
        raise AdminError("公告图片链接无效")
    current = url.strip()
    for hop in range(MAX_IMAGE_REDIRECTS + 1):
        if hop > 0 and not valid_image_url(current, redirect=True):
            raise AdminError("公告图片重定向地址不受信任")
        parsed = urllib.parse.urlsplit(current)
        host = (parsed.hostname or "").lower().rstrip(".")
        pinned_ip = _resolve_public_image_ip(host)
        request_path = parsed.path or "/"
        if parsed.query:
            request_path += "?" + parsed.query
        connection = _PinnedHTTPSConnection(host, pinned_ip)
        try:
            connection.request("GET", request_path, headers={
                "Host": host,
                "User-Agent": "chatnotify-announcement-bot",
                "Accept": "image/*,*/*;q=0.8",
            })
            response = connection.getresponse()
            status = response.status
            location = response.getheader("Location")
            data = response.read(MAX_IMAGE_BYTES + 1) if status == 200 else b""
        except (OSError, http.client.HTTPException) as exc:
            raise AdminError("公告图片下载失败：" + redact(exc)) from exc
        finally:
            connection.close()
        if status in (301, 302, 303, 307, 308):
            if not location or hop >= MAX_IMAGE_REDIRECTS:
                raise AdminError("公告图片重定向次数过多")
            current = urllib.parse.urljoin(current, location)
            continue
        if status != 200:
            raise AdminError(f"公告图片下载失败（HTTP {status}）")
        if len(data) > MAX_IMAGE_BYTES:
            raise AdminError("公告图片超过 12MB 上限")
        if data.startswith(b"\xff\xd8\xff"):
            return data, ".jpg"
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return data, ".png"
        if data[:6] in (b"GIF87a", b"GIF89a"):
            return data, ".gif"
        if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return data, ".webp"
        raise AdminError("公告图片格式不支持")
    raise AdminError("公告图片重定向次数过多")


def parse_body_sections(body: str) -> dict[str, str]:
    if len(body) > MAX_BODY:
        raise AdminError("公告表单内容过长")
    normalized = body.replace("\r\n", "\n").replace("\r", "\n")
    matches = list(SECTION_RE.finditer(normalized))
    sections: dict[str, str] = {}
    for index, match in enumerate(matches):
        name = match.group(1)
        end = matches[index + 1].start() if index + 1 < len(matches) else len(normalized)
        if name not in sections:
            sections[name] = normalized[match.end():end].strip("\n")
    return sections


def parse_inline_images(raw_content: str) -> tuple[str, list[dict[str, Any]]]:
    normalized = raw_content.replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = normalized.split("\n")
    while raw_lines and not raw_lines[0].strip():
        raw_lines.pop(0)
    while raw_lines and not raw_lines[-1].strip():
        raw_lines.pop()
    text_lines: list[str] = []
    images: list[dict[str, Any]] = []
    for raw_line in raw_lines:
        line = raw_line.rstrip()
        matches = list(IMAGE_TOKEN_RE.finditer(line))
        if not matches:
            text_lines.append(line)
            continue
        urls: list[str] = []
        for match in matches:
            url = html.unescape((match.group(1) or match.group(2) or "").strip())
            if not valid_image_url(url):
                raise AdminError("公告图片无效，请在公告内容里用回形针上传图片（仅支持 GitHub 或 Gitee 图片）")
            urls.append(url)
        parts: list[str] = []
        last = 0
        for match in matches:
            parts.append(line[last:match.start()])
            last = match.end()
        parts.append(line[last:])
        remainder = "".join(parts).strip()
        if remainder:
            text_lines.append(remainder)
        after_line = len(text_lines)
        for url in urls:
            images.append({"url": url, "afterLine": after_line})
    content = sanitize_content("\n".join(text_lines))
    if not content:
        raise AdminError("公告内容不能为空")
    if len(content) > MAX_CONTENT:
        raise AdminError(f"公告内容不能超过 {MAX_CONTENT} 字")
    line_count = content.count("\n") + 1
    images = [
        {"url": item["url"], "afterLine": min(item["afterLine"], line_count)}
        for item in images
    ]
    return content, images


def parse_explicit_images(raw_images: str, line_count: int) -> list[dict[str, Any]]:
    text = raw_images.replace("\r\n", "\n").replace("\r", "\n")
    if text.strip() in ("", "_No response_"):
        return []
    images: list[dict[str, Any]] = []
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        if "|" not in line:
            raise AdminError("图片插入格式无效：每行填写「图片链接 | 行号」")
        url, raw_number = line.rsplit("|", 1)
        url = url.strip()
        raw_number = raw_number.strip()
        if not valid_image_url(url):
            raise AdminError("公告图片链接无效，仅支持 GitHub 或 Gitee 的 https 图片链接")
        if not raw_number.isdigit():
            raise AdminError("图片插入行号格式无效：请填写不小于 0 的整数")
        after_line = int(raw_number)
        if after_line > MAX_LINE_NUMBER:
            raise AdminError("图片插入行号过大")
        if after_line > line_count:
            raise AdminError(f"图片插入行号超过公告行数（当前共 {line_count} 行）")
        images.append({"url": url, "afterLine": after_line})
    return images


def extract_pin_command(raw_content: str) -> tuple[str, bool]:
    normalized = raw_content.replace("\r\n", "\n").replace("\r", "\n")
    if PIN_COMMAND not in normalized:
        return normalized, False
    kept: list[str] = []
    for raw_line in normalized.split("\n"):
        if PIN_COMMAND not in raw_line:
            kept.append(raw_line)
            continue
        line = re.sub(r"[ \t]{2,}", " ", raw_line.replace(PIN_COMMAND, "")).rstrip()
        if line.strip():
            kept.append(line)
    return "\n".join(kept), True


def extract_plain_schedule(raw_content: str) -> tuple[str, tuple[str, str] | None]:
    """识别正文里手写的「定时公告：2027-01-01，00:00」，避免没有填表单时被当成公开公告立即发布。"""
    text = raw_content.replace("\r\n", "\n").replace("\r", "\n")
    matches = list(PLAIN_SCHEDULE_RE.finditer(text))
    if len(matches) > 1:
        raise AdminError("只能填写一个定时公告时间")
    if not matches:
        if re.search(r"定时公告[ \t]*(?:[:：]|\d{4})", text):
            raise AdminError("定时公告时间格式无效，请写成「定时公告：2027-01-01 00:00」")
        return text, None
    match = matches[0]
    year, month, day, hour, minute = (int(match.group(i)) for i in range(1, 6))
    if not (1 <= month <= 12 and 1 <= day <= 31 and 0 <= hour <= 23 and 0 <= minute <= 59):
        raise AdminError("定时日期或时间无效")
    try:
        target = datetime(year, month, day, hour, minute)
    except ValueError as exc:
        raise AdminError("定时日期或时间无效") from exc
    date_text = target.strftime("%Y-%m-%d")
    time_text = target.strftime("%H:%M")
    cleaned = text[:match.start()] + text[match.end():]
    lines = []
    for raw_line in cleaned.split("\n"):
        line = raw_line.strip()
        if line:
            lines.append(line)
    remainder = "\n".join(lines)
    if not remainder:
        raise AdminError("公告内容不能为空")
    return remainder, (date_text, time_text)


def parse_publish_body(body: str, now_ms: int) -> dict[str, Any]:
    sections = parse_body_sections(body)
    date_text = ""
    time_text = ""
    if sections:
        category_text = sections.get("公告类型", "").strip()
        raw_content = sections.get("公告内容", "")
        date_text = sections.get("定时日期", "").strip()
        time_text = sections.get("定时时间", "").strip()
    else:
        category_text = ""
        raw_content = body.strip()
    if category_text in ("", "公开公告", "公开"):
        category = "public"
    elif category_text in ("定时公告", "定时"):
        category = "scheduled"
    else:
        raise AdminError("公告类型无效")
    if raw_content.strip() == "_No response_":
        raw_content = ""
    raw_content, pinned = extract_pin_command(raw_content)
    raw_content, plain_schedule = extract_plain_schedule(raw_content)
    if plain_schedule is not None:
        category = "scheduled"
        if not date_text:
            date_text = plain_schedule[0]
        if not time_text:
            time_text = plain_schedule[1]
    content, images = parse_inline_images(raw_content)
    line_count = content.count("\n") + 1
    images.extend(parse_explicit_images(sections.get("图片插入", ""), line_count))
    if len(images) > MAX_IMAGES:
        raise AdminError(f"每条公告最多插入 {MAX_IMAGES} 张图片")
    images.sort(key=lambda item: item["afterLine"])

    publish_at = now_ms
    if category == "scheduled":
        if not DATE_RE.fullmatch(date_text):
            raise AdminError("定时日期格式应为 年-月-日，例如 2026-12-31")
        if not TIME_RE.fullmatch(time_text):
            raise AdminError("定时时间格式应为 时:分，例如 20:00")
        try:
            target = datetime.strptime(f"{date_text} {time_text}", "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        except ValueError as exc:
            raise AdminError("定时日期或时间无效") from exc
        publish_at = int(target.timestamp() * 1000)
        if publish_at <= now_ms:
            raise AdminError("定时发布时间必须晚于当前时间")
        if publish_at < MIN_TIME or publish_at > MAX_TIME:
            raise AdminError("定时发布时间超出范围")

    return {
        "content": content,
        "category": category,
        "published_at": publish_at,
        "images": images,
        "pinned": pinned,
    }


def validate_images(raw_images: Any) -> list[dict[str, Any]]:
    if raw_images is None:
        return []
    if not isinstance(raw_images, list) or len(raw_images) > MAX_IMAGES:
        raise AdminError("线上公告索引存在无效图片列表")
    result: list[dict[str, Any]] = []
    for item in raw_images:
        if not isinstance(item, dict):
            raise AdminError("线上公告索引存在无效图片")
        url = item.get("url")
        after_line = item.get("afterLine")
        if not valid_image_url(url) or not is_official_announcement_image(url):
            raise AdminError("线上公告索引存在无效图片链接")
        if isinstance(after_line, bool) or not isinstance(after_line, int) or not (0 <= after_line <= MAX_LINE_NUMBER):
            raise AdminError("线上公告索引存在无效图片行号")
        result.append({"url": url.strip(), "afterLine": after_line})
    result.sort(key=lambda item: item["afterLine"])
    return result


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
    category = item.get("category", "public")
    if not isinstance(category, str) or category not in CATEGORIES:
        raise AdminError("线上公告索引存在无效分类")
    images = validate_images(item.get("images"))
    pinned = item.get("pinned")
    if pinned is not None and not isinstance(pinned, bool):
        raise AdminError("线上公告索引存在无效置顶标记")
    issue_number = item.get("issueNumber")
    if issue_number is not None and (isinstance(issue_number, bool) or not isinstance(issue_number, int) or issue_number <= 0):
        raise AdminError("线上公告索引存在无效来源编号")
    clean: dict[str, Any] = {
        "id": ident,
        "content": content,
        "publishedAt": published_at,
        "publishedDate": datetime.fromtimestamp(published_at / 1000, TZ).strftime("%Y-%m-%d"),
        "category": category,
    }
    if images:
        clean["images"] = images
    if pinned:
        clean["pinned"] = True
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
    raw_pending = data.get("pending", [])
    if not isinstance(raw_pending, list):
        raise AdminError("线上待发布索引结构无效")
    announcements = [validate_entry(item) for item in data["announcements"]]
    pending = [validate_entry(item) for item in raw_pending]
    if len(announcements) > MAX_ANNOUNCEMENTS or len(pending) > MAX_ANNOUNCEMENTS:
        raise AdminError("线上公告数量超过上限")
    ids = [item["id"] for item in announcements] + [item["id"] for item in pending]
    if len(ids) != len(set(ids)):
        raise AdminError("线上公告索引存在重复编号")
    return {"announcements": announcements, "pending": pending}


def normalize_store(store: dict[str, Any]) -> None:
    seen: set[str] = set()
    published: list[dict[str, Any]] = []
    for item in store["announcements"]:
        ident = item.get("id")
        if ident not in seen:
            seen.add(ident)
            published.append(item)
    pending: list[dict[str, Any]] = []
    for item in store["pending"]:
        ident = item.get("id")
        if ident not in seen:
            seen.add(ident)
            pending.append(item)
    published.sort(key=lambda item: item.get("publishedAt", 0), reverse=True)
    pending.sort(key=lambda item: item.get("publishedAt", 0))
    del published[MAX_ANNOUNCEMENTS:]
    del pending[MAX_ANNOUNCEMENTS:]
    store["announcements"] = published
    store["pending"] = pending


def reconcile_schedule(store: dict[str, Any], now_ms: int) -> tuple[int, int]:
    future_ids = {item["id"] for item in store["announcements"] if item.get("publishedAt", 0) > now_ms}
    moved_to_pending = 0
    if future_ids:
        future_items = [item for item in store["announcements"] if item.get("id") in future_ids]
        store["announcements"] = [item for item in store["announcements"] if item.get("id") not in future_ids]
        pending_ids = {item["id"] for item in store["pending"]}
        for item in future_items:
            if item["id"] not in pending_ids:
                store["pending"].append(item)
                pending_ids.add(item["id"])
                moved_to_pending += 1
    due_ids = {item["id"] for item in store["pending"] if item.get("publishedAt", 0) <= now_ms}
    moved_to_published = 0
    if due_ids:
        due_items = [item for item in store["pending"] if item.get("id") in due_ids]
        store["pending"] = [item for item in store["pending"] if item.get("id") not in due_ids]
        published_ids = {item["id"] for item in store["announcements"]}
        for item in due_items:
            if item["id"] not in published_ids:
                store["announcements"].append(item)
                published_ids.add(item["id"])
                moved_to_published += 1
    if future_ids or due_ids:
        normalize_store(store)
    return moved_to_published, moved_to_pending


def apply_publish(
    store: dict[str, Any],
    payload: dict[str, Any],
    issue_number: int,
    now_ms: int,
) -> tuple[str, bool, int]:
    content = payload["content"]
    category = payload["category"]
    images = payload["images"]
    pinned = payload["pinned"]
    published_at = payload["published_at"] if category == "scheduled" else now_ms
    announcements = store["announcements"]
    pending = store["pending"]
    existing = next(
        (item for item in announcements + pending if item.get("issueNumber") == issue_number),
        None,
    )
    if pinned:
        ensure_pin_capacity(store, existing.get("id") if existing is not None else None)
    target_list = pending if (category == "scheduled" and published_at > now_ms) else announcements
    if existing is not None:
        ident = existing["id"]
        announcements.remove(existing) if existing in announcements else pending.remove(existing)
        existing["content"] = content
        existing["category"] = category
        existing["publishedAt"] = published_at
        existing["publishedDate"] = datetime.fromtimestamp(published_at / 1000, TZ).strftime("%Y-%m-%d")
        if images:
            existing["images"] = images
        else:
            existing.pop("images", None)
        if pinned:
            existing["pinned"] = True
        else:
            existing.pop("pinned", None)
        target_list.append(existing)
        normalize_store(store)
        return ident, False, published_at
    ident = f"ann_{published_at}_{secrets.token_hex(3)}"
    while any(item.get("id") == ident for item in announcements + pending):
        ident = f"ann_{published_at}_{secrets.token_hex(3)}"
    entry: dict[str, Any] = {
        "id": ident,
        "content": content,
        "publishedAt": published_at,
        "publishedDate": datetime.fromtimestamp(published_at / 1000, TZ).strftime("%Y-%m-%d"),
        "category": category,
        "issueNumber": issue_number,
    }
    if images:
        entry["images"] = images
    if pinned:
        entry["pinned"] = True
    target_list.append(entry)
    normalize_store(store)
    return ident, True, published_at


def ensure_pin_capacity(store: dict[str, Any], exclude_id: str | None = None) -> None:
    pinned = sum(
        1
        for key in ("announcements", "pending")
        for item in store[key]
        if item.get("pinned") and item.get("id") != exclude_id
    )
    if pinned >= MAX_PINNED:
        raise AdminError(f"最多置顶 {MAX_PINNED} 条公告")


def apply_pin(store: dict[str, Any], ident: str, now_ms: int) -> bool:
    for item in store["announcements"]:
        if item.get("id") != ident:
            continue
        if item.get("category") != "public":
            raise AdminError("只能置顶公开公告")
        if item.get("publishedAt", 0) > now_ms:
            raise AdminError("公告尚未发布")
        if item.get("pinned"):
            raise AdminError("公告已置顶")
        ensure_pin_capacity(store)
        item["pinned"] = True
        return True
    if any(item.get("id") == ident for item in store["pending"]):
        raise AdminError("只能置顶已发布的公开公告")
    raise AdminError("公告不存在或已删除")


def apply_unpin(store: dict[str, Any], ident: str) -> bool:
    for key in ("announcements", "pending"):
        for item in store[key]:
            if item.get("id") == ident:
                if not item.get("pinned"):
                    raise AdminError("公告未置顶")
                item.pop("pinned", None)
                return True
    raise AdminError("公告不存在或已删除")


def apply_delete(store: dict[str, Any], ident: str) -> bool:
    removed = False
    for key in ("announcements", "pending"):
        items = store[key]
        kept = [item for item in items if item.get("id") != ident]
        if len(kept) != len(items):
            removed = True
        store[key] = kept
    return removed


def gitee_contents_request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
) -> HttpResponse:
    if not GITEE_TOKEN:
        raise AdminError("服务端未配置 GITEE_TOKEN")
    safe_path = urllib.parse.quote(path, safe="/")
    url = f"{GITEE_API}/repos/{GITEE_OWNER}/{GITEE_REPO}/contents/{safe_path}"
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    return http_request(
        method,
        url,
        {"Authorization": f"Bearer {GITEE_TOKEN}", "Accept": "application/json"},
        payload,
    )


def gitee_request(method: str, *, params: dict[str, Any] | None = None, payload: dict[str, Any] | None = None) -> HttpResponse:
    return gitee_contents_request(method, ANNOUNCEMENTS_PATH, params=params, payload=payload)


def mirror_announcement_image(url: str) -> str:
    value = url.strip()
    if is_official_announcement_image(value):
        return value
    data, ext = fetch_announcement_image(value)
    digest = hashlib.sha256(data).hexdigest()[:32]
    path = f"{ANNOUNCEMENT_IMAGE_DIR}/{digest}{ext}"
    existing = gitee_contents_request("GET", path, params={"ref": GITEE_BRANCH})
    meta = response_json(existing) if existing.status_code == 200 else None
    if not isinstance(meta, dict) or not meta.get("sha"):
        created = gitee_contents_request(
            "POST",
            path,
            payload={
                "content": base64.b64encode(data).decode("ascii"),
                "message": f"chore: 上传公告图片 {digest[:12]}",
                "branch": GITEE_BRANCH,
            },
        )
        if created.status_code not in (200, 201):
            raise AdminError(f"公告图片上传失败（HTTP {created.status_code}）")
    if not GITEE_TOKEN:
        raise AdminError("服务端未配置 GITEE_TOKEN")
    commits_url = (
        f"{GITEE_API}/repos/{GITEE_OWNER}/{GITEE_REPO}/commits?"
        + urllib.parse.urlencode({"sha": GITEE_BRANCH, "path": path, "per_page": 1})
    )
    commits = http_request(
        "GET",
        commits_url,
        {"Authorization": f"Bearer {GITEE_TOKEN}", "Accept": "application/json"},
    )
    if commits.status_code != 200:
        raise AdminError(f"读取公告图片版本失败（HTTP {commits.status_code}）")
    items = response_json(commits)
    commit = items[0].get("sha") if isinstance(items, list) and items and isinstance(items[0], dict) else ""
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise AdminError("读取公告图片版本失败：缺少提交编号")
    return f"https://gitee.com/{GITEE_OWNER}/{GITEE_REPO}/raw/{commit}/{path}"


def read_store() -> tuple[dict[str, Any], str | None]:
    response = gitee_request("GET", params={"ref": GITEE_BRANCH})
    if response.status_code == 404:
        return {"announcements": [], "pending": []}, None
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
    # 纯 ASCII JSON 转义，避免 Gitee raw 对中文纪念日公告误判 451。
    content = (json.dumps(store, ensure_ascii=True, indent=2) + "\n").encode("utf-8")
    payload: dict[str, Any] = {
        "content": base64.b64encode(content).decode("ascii"),
        "message": message,
        "branch": GITEE_BRANCH,
    }
    if sha:
        payload["sha"] = sha
        return gitee_request("PUT", payload=payload)
    return gitee_request("POST", payload=payload)


def mutate_store(mutator: Any, skip_when: Any = None) -> Any:
    last_error: AdminError | None = None
    for attempt in range(5):
        store, sha = read_store()
        result = mutator(store)
        if skip_when is not None and skip_when(result):
            return result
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


def format_cst(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(timestamp_ms / 1000, TZ).strftime("%Y-%m-%d %H:%M")


def _load_calendar(path: str, prefix: str, label: str) -> list[dict[str, str]]:
    try:
        if os.path.getsize(path) > MAX_CALENDAR_BYTES:
            raise AdminError(f"{label}日历文件过大")
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except AdminError:
        raise
    except Exception as exc:
        raise AdminError(f"读取{label}日历失败") from exc
    if not isinstance(data, list) or len(data) > MAX_CALENDAR_EVENTS:
        raise AdminError(f"{label}日历结构无效")
    events: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in data:
        if not isinstance(item, dict):
            raise AdminError(f"{label}日历条目无效")
        date_text = item.get("date")
        name = item.get("name")
        ident = item.get("id")
        if not isinstance(date_text, str) or not DATE_RE.fullmatch(date_text):
            raise AdminError(f"{label}日历日期无效")
        try:
            parsed_date = datetime.strptime(date_text, "%Y-%m-%d").date()
        except ValueError as exc:
            raise AdminError(f"{label}日历日期无效") from exc
        if parsed_date.isoformat() != date_text:
            raise AdminError(f"{label}日历日期无效")
        if not isinstance(name, str) or not name.strip() or len(name) > 24 or any(ord(ch) < 32 for ch in name):
            raise AdminError(f"{label}名称无效")
        if not isinstance(ident, str) or not ID_RE.fullmatch(ident) or not ident.startswith(prefix) or ident in seen:
            raise AdminError(f"{label}编号无效")
        seen.add(ident)
        events.append({"date": date_text, "name": name.strip(), "id": ident})
    events.sort(key=lambda item: (item["date"], item["id"]))
    return events


def load_festival_calendar() -> list[dict[str, str]]:
    return _load_calendar(CALENDAR_PATH, "festival_", "节日节气")


def load_memorial_calendar() -> list[dict[str, str]]:
    return _load_calendar(MEMORIAL_PATH, "memorial_", "纪念日")


def load_calendar_images() -> dict[str, str]:
    try:
        if os.path.getsize(CALENDAR_IMAGES_PATH) > MAX_CALENDAR_IMAGES_BYTES:
            raise AdminError("公告配图配置文件过大")
        with open(CALENDAR_IMAGES_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except AdminError:
        raise
    except Exception as exc:
        raise AdminError("读取公告配图配置失败") from exc
    if not isinstance(data, dict) or not data:
        raise AdminError("公告配图配置结构无效")
    images: dict[str, str] = {}
    for raw_name, raw_url in data.items():
        if not isinstance(raw_name, str):
            raise AdminError("公告配图名称无效")
        name = raw_name.strip()
        if not name or len(name) > 24 or any(ord(ch) < 32 for ch in name) or name in images:
            raise AdminError("公告配图名称无效")
        if not is_official_announcement_image(raw_url):
            raise AdminError(f"公告配图链接无效：{name}")
        images[name] = raw_url.strip()
    return images


def _calendar_event_images(calendar_images: dict[str, str], name: str) -> list[dict[str, Any]]:
    url = calendar_images.get(name)
    if not url:
        raise AdminError(f"缺少{name}公告配图")
    return [{"url": url, "afterLine": 0}]


WISHES = {
    "立春": "东风解冻，草木初萌",
    "雨水": "春雨润物，万物生长",
    "惊蛰": "春雷初响，生机萌动",
    "春分": "昼夜均分，春色正好",
    "清明": "天清地明，追思怀远",
    "谷雨": "雨生百谷，春意正浓",
    "立夏": "万物并秀，夏日初长",
    "小满": "麦穗渐满，岁月安然",
    "芒种": "有收有种，忙碌充实",
    "夏至": "白昼最长，盛夏启幕",
    "小暑": "荷风送香，暑意渐浓",
    "大暑": "盛夏正浓，静享清凉",
    "立秋": "凉风有信，一叶知秋",
    "处暑": "暑气渐退，秋意初现",
    "白露": "露白秋凉，岁月静好",
    "秋分": "昼夜平分，秋色宜人",
    "寒露": "露染秋色，添衣保暖",
    "霜降": "秋深霜重，收获满满",
    "立冬": "冬意初来，万物收藏",
    "小雪": "初雪轻落，岁月温柔",
    "大雪": "瑞雪纷飞，静候丰年",
    "冬至": "冬至阳生，温暖团圆",
    "小寒": "岁寒情暖，静待春来",
    "大寒": "寒尽春生，新年将至",
    "元旦": "新岁启封，万象更新",
    "除夕": "灯火围炉，辞旧迎新",
    "春节": "新春纳福，阖家团圆",
    "元宵节": "花灯映月，元宵团圆",
    "龙抬头": "春龙抬头，鸿运当头",
    "妇女节": "芳华自在，温柔坚定",
    "植树节": "播撒新绿，共赴春光",
    "劳动节": "辛勤耕耘，收获美好",
    "青年节": "青春正好，逐光而行",
    "母亲节": "感恩母爱，岁岁安康",
    "儿童节": "童心未泯，快乐常在",
    "父亲节": "感恩父爱，平安顺遂",
    "端午节": "粽香情浓，端午安康",
    "七夕节": "星河为证，所爱长久",
    "教师节": "桃李芬芳，师恩难忘",
    "中秋节": "月满人圆，中秋快乐",
    "国庆节": "山河锦绣，国泰民安",
    "重阳节": "登高望远，岁岁重阳",
    "腊八节": "粥暖人心，年味渐浓",
    "小年": "小年纳福，喜乐迎春",
}


def festival_content(name: str) -> str:
    wish = WISHES.get(name, "好时节如约而至，愿你顺心如意")
    text = f"{name}到了，{wish}。\n愿你三餐有味、四季安康，所念皆如愿，所行皆坦途。"
    if len(text) <= 20:
        text += "愿每一天都有好心情。"
    if len(text) > MAX_CONTENT:
        raise AdminError("节日节气祝福内容过长")
    return text


MEMORIAL_TEXTS = {
    "中国人民警察节": "中国人民警察节到了，向守护平安的人民警察致敬。\n愿每一次出警都平安归来，万家灯火常安宁。",
    "全国防灾减灾日": "全国防灾减灾日到了，铭记伤痛，敬畏生命。\n愿山河无恙，人间皆安。",
    "全民族抗战爆发纪念日": "全民族抗战爆发纪念日到了，铭记历史，缅怀先烈。\n愿山河永固，和平长存。",
    "中国人民抗日战争胜利纪念日": "中国人民抗日战争胜利纪念日到了，铭记历史，珍爱和平。\n愿吾辈自强，山河长安。",
    "九一八事变纪念日": "九一八事变纪念日到了，警钟长鸣，勿忘国耻。\n愿铭记历史，吾辈自强。",
    "烈士纪念日": "烈士纪念日到了，向人民英雄致敬，缅怀先烈。\n愿英魂长存，山河无恙。",
    "抗美援朝纪念日": "抗美援朝纪念日到了，致敬最可爱的人。\n愿铭记历史，珍爱和平。",
    "南京大屠杀死难者国家公祭日": "南京大屠杀死难者国家公祭日到了，铭记历史，缅怀同胞。\n愿珍爱和平，吾辈自强。",
}


def memorial_content(name: str) -> str:
    text = MEMORIAL_TEXTS.get(name, f"{name}到了，铭记历史，缅怀先烈。\n愿山河无恙，人间皆安。")
    if len(text) <= 20:
        text += "愿铭记历史，珍爱和平。"
    if len(text) > MAX_CONTENT:
        raise AdminError("纪念日公告内容过长")
    return text


def _merge_calendar_events(
    store: dict[str, Any],
    events: list[dict[str, str]],
    category: str,
    now_ms: int,
    calendar_images: dict[str, str],
) -> tuple[list[str], list[str]]:
    existing = {item["id"]: item for item in store["announcements"] + store["pending"]}
    added: list[str] = []
    updated: list[str] = []
    for event in events:
        ident = event["id"]
        target = datetime.strptime(event["date"], "%Y-%m-%d").replace(
            hour=FESTIVAL_HOUR,
            minute=0,
            second=0,
            microsecond=0,
            tzinfo=TZ,
        )
        timestamp = int(target.timestamp() * 1000)
        wanted_images = _calendar_event_images(calendar_images, event["name"])
        current = existing.get(ident)
        if current is not None:
            if current.get("category") != category:
                continue
            moved = current.get("publishedAt") != timestamp
            image_changed = current.get("images") != wanted_images
            if not moved and not image_changed:
                continue
            if moved:
                if current in store["announcements"]:
                    store["announcements"].remove(current)
                else:
                    store["pending"].remove(current)
                current["publishedAt"] = timestamp
                current["publishedDate"] = event["date"]
                (store["announcements"] if timestamp <= now_ms else store["pending"]).append(current)
            current["images"] = [dict(item) for item in wanted_images]
            updated.append(ident)
            continue
        if any(
            item.get("category") == "scheduled"
            and item.get("publishedDate") == event["date"]
            and str(item.get("content", "")).startswith(event["name"] + "到了")
            for item in store["announcements"] + store["pending"]
        ):
            continue
        content = festival_content(event["name"]) if category == "festival" else memorial_content(event["name"])
        entry = validate_entry(
            {
                "id": ident,
                "content": content,
                "publishedAt": timestamp,
                "publishedDate": event["date"],
                "category": category,
                "images": wanted_images,
            }
        )
        if timestamp <= now_ms:
            store["announcements"].append(entry)
        else:
            store["pending"].append(entry)
        existing[ident] = entry
        added.append(ident)
    return added, updated


def run_festival_sync() -> int:
    today = datetime.now(TZ).date()
    now_ms = int(time.time() * 1000)
    horizon = today + timedelta(days=FESTIVAL_LOOKAHEAD_DAYS)
    events = [
        event
        for event in load_festival_calendar()
        if today <= datetime.strptime(event["date"], "%Y-%m-%d").date() <= horizon
    ]
    memorials = [
        event
        for event in load_memorial_calendar()
        if today <= datetime.strptime(event["date"], "%Y-%m-%d").date() <= horizon
    ]
    if not events and not memorials:
        print("没有需要添加的节日节气或纪念日公告")
        return 0
    calendar_images = load_calendar_images()
    last_error: AdminError | None = None
    for attempt in range(5):
        store, sha = read_store()
        added, updated = _merge_calendar_events(store, events, "festival", now_ms, calendar_images)
        added_m, updated_m = _merge_calendar_events(store, memorials, "memorial", now_ms, calendar_images)
        added += added_m
        updated += updated_m
        if not added and not updated:
            print("节日节气与纪念日公告已是最新")
            return 0
        normalize_store(store)
        response = write_store(store, sha, "chore: 同步节日节气与纪念日公告")
        if response.status_code in (200, 201):
            print(f"已添加 {len(added)} 条，修正 {len(updated)} 条节日节气或纪念日公告")
            return 0
        if response.status_code in CONFLICT_STATUS:
            last_error = AdminError(f"写入公告索引冲突（HTTP {response.status_code}），请稍后重试")
            time.sleep(0.3 + attempt * 0.3)
            continue
        raise AdminError(f"写入公告索引失败（HTTP {response.status_code}）")
    raise last_error or AdminError("写入公告索引失败：多次冲突")


def run_promote() -> int:
    now_ms = int(time.time() * 1000)

    def promote(store: dict[str, Any]) -> tuple[int, int]:
        return reconcile_schedule(store, now_ms)

    moved_published, moved_pending = mutate_store(promote, skip_when=lambda result: result == (0, 0))
    if moved_published == 0 and moved_pending == 0:
        print("没有需要处理的定时公告")
    else:
        print(f"已发布 {moved_published} 条，转入待发布 {moved_pending} 条")
    return 0


def run() -> int:
    if not ISSUE_NUMBER.isdigit():
        return 1
    if PUBLISH_TITLE_RE.match(ISSUE_TITLE):
        mode = "publish"
        target_id = ""
    elif DELETE_TITLE_RE.fullmatch(ISSUE_TITLE):
        mode = "delete"
        target_id = DELETE_TITLE_RE.fullmatch(ISSUE_TITLE).group(1)
    elif UNPIN_TITLE_RE.fullmatch(ISSUE_TITLE):
        mode = "unpin"
        target_id = UNPIN_TITLE_RE.fullmatch(ISSUE_TITLE).group(1)
    elif PIN_TITLE_RE.fullmatch(ISSUE_TITLE):
        mode = "pin"
        target_id = PIN_TITLE_RE.fullmatch(ISSUE_TITLE).group(1)
    else:
        comment("标题格式无效，未执行任何操作。")
        return 1

    if not is_admin():
        add_label("验证失败")
        comment("验证失败：仅管理员 @LuoXiaohei-520 可以管理公告。")
        close_issue("not_planned")
        return 0

    issue_number = int(ISSUE_NUMBER)
    try:
        if mode == "publish":
            now_ms = int(time.time() * 1000)
            payload = parse_publish_body(ISSUE_BODY, now_ms)
            if payload["images"]:
                payload["images"] = [
                    {"url": mirror_announcement_image(item["url"]), "afterLine": item["afterLine"]}
                    for item in payload["images"]
                ]

            def publish(store: dict[str, Any]) -> tuple[str, bool, int]:
                return apply_publish(store, payload, issue_number, now_ms)

            ident, created, publish_at = mutate_store(publish)
            pin_note = "（已置顶）" if payload["pinned"] else ""
            if payload["category"] == "scheduled":
                comment(f"定时发布成功{pin_note}：公告编号 `{ident}`，将于 {format_cst(publish_at)} 发布。")
            else:
                comment(f"{'发布' if created else '更新'}成功{pin_note}：公告编号 `{ident}`。")
            close_issue("completed")
            return 0

        if mode == "pin":
            now_ms = int(time.time() * 1000)

            def pin(store: dict[str, Any]) -> bool:
                return apply_pin(store, target_id, now_ms)

            mutate_store(pin)
            comment(f"置顶成功：公告编号 `{target_id}`。")
            close_issue("completed")
            return 0

        if mode == "delete":
            def delete(store: dict[str, Any]) -> bool:
                if not apply_delete(store, target_id):
                    raise AdminError("公告不存在或已删除")
                return True

            mutate_store(delete)
            comment(f"删除成功：公告编号 `{target_id}`。")
            close_issue("completed")
            return 0

        def unpin(store: dict[str, Any]) -> bool:
            return apply_unpin(store, target_id)

        mutate_store(unpin)
        comment(f"取消置顶成功：公告编号 `{target_id}`。")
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
    commands = {
        "--festival-sync": run_festival_sync,
        "--promote": run_promote,
    }
    command = commands.get(" ".join(sys.argv[1:]))
    if command is not None:
        try:
            sys.exit(command())
        except AdminError as exc:
            print(f"处理失败：{redact(exc).strip() or type(exc).__name__}", file=sys.stderr)
            sys.exit(1)
    sys.exit(run())