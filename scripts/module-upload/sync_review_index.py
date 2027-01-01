#!/usr/bin/env python3
"""把公开的待审核上传 Issue 同步到 Gitee，并附带模块信息与安全检测结果。"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import sys
import time
import zipfile
from datetime import datetime, timezone
from typing import Any

import requests

GITHUB_REPO = os.environ.get("GITHUB_REPOSITORY", "LuoXiaohei-520/chatnotify").strip()
GITEE_REPO = os.environ.get("REVIEW_GITEE_REPO", "LuoXiaohei520/chatnotify-modules-beta").strip()
GITEE_PATH = "review/issues.json"
GITEE_BRANCH = os.environ.get("REVIEW_GITEE_BRANCH", "master").strip()
VIRUSTOTAL_API = "https://www.virustotal.com/api/v3"
URL_RE = re.compile(r"https?://[^\s<>\"')]+")

PERMISSION_REASONS = {
    "READ_SMS": "读取短信",
    "RECEIVE_SMS": "接收短信",
    "SEND_SMS": "发送短信",
    "READ_CALL_LOG": "读取通话记录",
    "READ_CONTACTS": "读取联系人",
    "CAMERA": "使用相机",
    "RECORD_AUDIO": "录音",
    "ACCESS_FINE_LOCATION": "精确定位",
    "ACCESS_BACKGROUND_LOCATION": "后台定位",
    "READ_PHONE_STATE": "读取手机状态和设备标识",
    "BIND_ACCESSIBILITY_SERVICE": "无障碍服务",
    "BIND_DEVICE_ADMIN": "设备管理器",
    "MANAGE_EXTERNAL_STORAGE": "管理所有文件",
    "REQUEST_INSTALL_PACKAGES": "安装应用",
    "SYSTEM_ALERT_WINDOW": "悬浮窗",
    "QUERY_ALL_PACKAGES": "查询所有应用",
    "INTERNET": "网络访问",
}

REJECT_PERMISSION_REASONS = {
    "READ_SMS": "读取短信",
    "RECEIVE_SMS": "接收短信",
    "SEND_SMS": "发送短信",
    "READ_CALL_LOG": "读取通话记录",
    "WRITE_CALL_LOG": "写入通话记录",
    "PROCESS_OUTGOING_CALLS": "监听拨出电话",
    "CALL_PHONE": "拨打电话",
    "ANSWER_PHONE_CALLS": "接听电话",
    "READ_CONTACTS": "读取联系人",
    "WRITE_CONTACTS": "修改联系人",
    "GET_ACCOUNTS": "读取账户",
    "READ_CALENDAR": "读取日历",
    "WRITE_CALENDAR": "修改日历",
    "CAMERA": "使用相机",
    "RECORD_AUDIO": "录音",
    "BODY_SENSORS": "读取身体传感器",
    "ACCESS_FINE_LOCATION": "精确定位",
    "ACCESS_COARSE_LOCATION": "粗略定位",
    "ACCESS_BACKGROUND_LOCATION": "后台定位",
    "READ_PHONE_STATE": "读取手机状态和设备标识",
    "READ_PHONE_NUMBERS": "读取本机号码",
    "BIND_ACCESSIBILITY_SERVICE": "无障碍服务",
    "BIND_DEVICE_ADMIN": "设备管理器",
    "BIND_NOTIFICATION_LISTENER_SERVICE": "通知使用权",
    "MANAGE_EXTERNAL_STORAGE": "管理所有文件",
    "READ_EXTERNAL_STORAGE": "读取外部存储",
    "WRITE_EXTERNAL_STORAGE": "写入外部存储",
    "READ_MEDIA_IMAGES": "读取图片",
    "READ_MEDIA_VIDEO": "读取视频",
    "READ_MEDIA_AUDIO": "读取音频",
    "REQUEST_INSTALL_PACKAGES": "安装应用",
    "DELETE_PACKAGES": "卸载应用",
    "SYSTEM_ALERT_WINDOW": "悬浮窗",
    "QUERY_ALL_PACKAGES": "查询所有应用",
    "PACKAGE_USAGE_STATS": "读取应用使用情况",
    "WRITE_SECURE_SETTINGS": "修改安全设置",
    "REQUEST_IGNORE_BATTERY_OPTIMIZATIONS": "忽略电池优化",
}

DESTRUCTIVE_PATTERNS: list[tuple[str, str]] = [
    (r"\bmv\b(?=[^\n;|&]{0,300}?(?:['\"]?(?:/)?(?:system(?:_root|_ext)?|vendor(?:_dlkm)?|product|odm(?:_dlkm)?|sbin|boot|metadata|persist|data/(?:system|adb|misc)|proc|dev/block)(?:/|\b)|/(?:init[^\s;|&'\"]*\.rc|default\.prop|build\.prop)\b))[^\n;|&]{0,300}", "mv 重命名系统关键文件"),
    (r"\bcp\b(?=[^\n;|&]{0,300}?(?:['\"]?(?:/)?(?:system(?:_root|_ext)?|vendor(?:_dlkm)?|product|odm(?:_dlkm)?|sbin|boot|metadata|persist|data/(?:system|adb|misc)|proc|dev/block)(?:/|\b)|/(?:init[^\s;|&'\"]*\.rc|default\.prop|build\.prop)\b))[^\n;|&]{0,300}", "cp 覆盖系统关键文件"),
    (r"(?<![A-Za-z0-9_])(?:/system/bin/|/vendor/bin/|/sbin/|/debug_ramdisk/|busybox\s+)?(?:mount|umount)\s+(?:--?[A-Za-z]|\S*(?:/system|/vendor|/product|/odm|/data|/dev/block|/proc|/sys|/mnt|/sdcard|/storage|by-name))", "mount/umount 挂载卸载命令"),
    (r"\brm\s+-(?:[A-Za-z]*r[A-Za-z]*f|[A-Za-z]*f[A-Za-z]*r)[A-Za-z]*\s+(?:--no-preserve-root\s+)?(?:['\"]?(?:/\S*|\$[A-Za-z_]\w*(?:/\S*)?|\$\{[A-Za-z_]\w*\}(?:/\S*)?|~(?:/\S*)?)|['\"]?\*)", "rm -rf 绝对路径/变量路径"),
    (r"\bmkfs(?:\.[A-Za-z0-9_]+)?\b", "mkfs 格式化命令"),
    (r"\bdd\s+(?:[^\n;|&]*\s)?(?:of=\s*['\"]?/(?:dev/(?:block|mapper|disk)\S*|(?:data|system|vendor|boot|metadata|persist)(?:/\S*)?)|if=/dev/(?:zero|random|urandom)\b)", "dd 写入设备/分区命令"),
    (r"\bchattr\s+(?:-\S+\s+)*\+[A-Za-z]*i[A-Za-z]*\b", "chattr +i 锁定文件命令"),
    (r"\bchmod\b(?=[^\n;|&]*(?:\s-[A-Za-z]*R[A-Za-z]*\b|\s--recursive\b))(?=[^\n;|&]*\s['\"]?[01]{1,4}['\"]?(?=\s|$))(?=[^\n;|&]*\s['\"]?(?:/(?:system_root|system_ext|system|vendor_dlkm|vendor|product|odm_dlkm|odm|boot|metadata|persist|data(?:/system)?|dev|sdcard|proc)(?:/\*|/)?|/)(?=['\"\s;|&]|$))", "chmod 递归锁死/剥夺权限命令"),
    (r"(?<![<>=!-])\d*>{1,2}\|?\s*['\"]?/(?:dev/(?:\*|(?:block|mapper|disk|mtdblock|mtd|nand|loop|sd[a-z][A-Za-z0-9]*|mmcblk[A-Za-z0-9]*|mem|kmem|port)(?:/|\b))|(?:system_root|system_ext|system|vendor_dlkm|vendor|product|odm_dlkm|odm|boot|metadata|persist|by-name)(?:/|\b)|data/system(?:/|\b)|proc/sysrq-trigger\b)|\b(?:cat|yes|head|tail|tee|cp)\b[^\n;|&]*?/dev/(?:zero|urandom|random)\b[^\n;|&]*?>{1,2}\|?\s*['\"]?/(?=['\"\s;|&]|$)", "重定向写入设备/系统分区"),
    (r"\bfastboot\s+(?:-w|erase|format)\b", "fastboot 清空/格式化命令"),
    (r"\bwipe\s+(?:data|userdata|cache|metadata|all)\b", "wipe 清空数据命令"),
    (r"--wipe_data\b", "--wipe_data 清空数据参数"),
    (r"\breboot\s+(?:recovery|bootloader|fastboot)\b", "重启到 Recovery/Bootloader"),
    (r"\bformat\s+(?:/data|/system|/sdcard|userdata)\b", "format 格式化命令"),
    (r":\(\)\s*\{\s*:\|:&\s*\};:", "fork 炸弹脚本"),
]

ROOT_RULES: list[tuple[str, list[str]]] = [
    ("Root 提权命令（su）", [
        r"(?i)(?:\bsu\s+(?:-\w+\s+)*-(?:c|s)\b|/(?:system/(?:bin|xbin)|sbin|debug_ramdisk|data/adb/(?:magisk|ksu)/bin)/su\b)",
    ]),
    ("Root 提权参数组合（su + -c）", [
        r"""(?<![A-Za-z0-9_])(?:su[\s"'`,;:\[\](){}]{0,12}-c|-c[\s"'`,;:\[\](){}]{0,12}su)(?![A-Za-z0-9_])""",
    ]),
    ("宿主 root 桥接入口", [
        r"\bFanBridgeService\b|\bcom[./]liquidglass[./]chatnotify[./]FanBridge\b",
    ]),
    ("访问宿主内部接口", [
        r"com[./]liquidglass[./]chatnotify[./](?:MainActivity(?:Kt)?|ConfigProvider|PluginStore|FanBridgeService|FanBridge|NativeGuard|RuntimeGate|UpdateChecker|HookEntry|ScopeStatus|DebugLogExport|ScopeGuard|SafeNet|ModuleSecurityScanner)\b",
    ]),
    ("调用宿主 Root 桥接函数", [
        r"\b(?:probeRoot|runRootCapture|runRootCaptureCode|runRootCommand|runWithRoot|killScopeProcess|killScopes)\b",
    ]),
]

CONFIG_PROXY_PATTERN = re.compile(r"\bmodules_(?:refresh|launch|manager)\b")
TRUSTED_CONFIG_PROXY_MODULES = {"originmodifier"}

SCAN_PATTERNS: list[tuple[str, str, list[tuple[str, str]]]] = [
    ("高", "动态加载代码", [
        (r"DexClassLoader", "DexClassLoader"),
        (r"InMemoryDexClassLoader", "InMemoryDexClassLoader"),
        (r"dalvik/system/DexFile", "DexFile"),
        (r"loadDex", "loadDex"),
    ]),
    ("高", "执行系统命令", [
        (r"ProcessBuilder", "ProcessBuilder"),
        (r"Runtime\.getRuntime", "Runtime.getRuntime"),
        (r"Runtime\.exec", "Runtime.exec"),
    ]),
    ("高", "短信或设备标识操作", [
        (r"SmsManager", "SmsManager"),
        (r"sendTextMessage", "sendTextMessage"),
        (r"TelephonyManager", "TelephonyManager"),
        (r"getDeviceId", "getDeviceId"),
        (r"getImei", "getImei"),
        (r"getSubscriberId", "getSubscriberId"),
    ]),
    ("高", "无障碍或设备管理", [
        (r"AccessibilityService", "AccessibilityService"),
        (r"DevicePolicyManager", "DevicePolicyManager"),
        (r"BIND_ACCESSIBILITY_SERVICE", "BIND_ACCESSIBILITY_SERVICE"),
        (r"BIND_DEVICE_ADMIN", "BIND_DEVICE_ADMIN"),
    ]),
    ("中", "网络请求", [
        (r"HttpURLConnection", "HttpURLConnection"),
        (r"openConnection\s*\(", "openConnection"),
        (r"java\.net\.Socket", "java.net.Socket"),
        (r"okhttp", "OkHttp"),
        (r"Retrofit", "Retrofit"),
        (r"WebSocket", "WebSocket"),
    ]),
    ("中", "文件读写", [
        (r"FileInputStream", "FileInputStream"),
        (r"FileOutputStream", "FileOutputStream"),
        (r"RandomAccessFile", "RandomAccessFile"),
        (r"getExternalStorageDirectory", "getExternalStorageDirectory"),
    ]),
    ("中", "剪贴板、定位、相机或录音", [
        (r"ClipboardManager", "ClipboardManager"),
        (r"getPrimaryClip", "getPrimaryClip"),
        (r"LocationManager", "LocationManager"),
        (r"getLastKnownLocation", "getLastKnownLocation"),
        (r"MediaRecorder", "MediaRecorder"),
        (r"AudioRecord", "AudioRecord"),
    ]),
    ("低", "反射调用（Xposed 模块常见）", [
        (r"Class\.forName", "Class.forName"),
        (r"getDeclaredMethod", "getDeclaredMethod"),
        (r"getDeclaredField", "getDeclaredField"),
        (r"setAccessible", "setAccessible"),
        (r"java/lang/reflect/Method", "reflect.Method"),
        (r"java/lang/reflect/Field", "reflect.Field"),
    ]),
    ("低", "加载本地库", [
        (r"System\.loadLibrary", "System.loadLibrary"),
        (r"System\.load\s*\(", "System.load"),
    ]),
]


def section(body: str, name: str) -> str:
    pattern = re.compile(r"(?m)^###\s*" + re.escape(name) + r"\s*\n([\s\S]*?)(?=\n###\s|\Z)")
    match = pattern.search(body)
    value = match.group(1).strip() if match else ""
    return "" if value == "_No response_" else value


def extract_attachment_urls(body: str) -> list[str]:
    import publish_module as pub

    package_text = section(body, "模块包")
    urls = []
    for url in URL_RE.findall(package_text):
        url = url.rstrip(".,;")
        if pub.is_allowed_attachment_url(url):
            urls.append(url)
    return list(dict.fromkeys(urls))


def download_attachment(url: str, token: str = "") -> bytes:
    import publish_module as pub

    del token
    try:
        return pub.download_safe_url(
            url,
            pub.is_allowed_attachment_url,
            label="模块包",
            timeout=90,
            max_bytes=60 * 1024 * 1024,
        )
    except Exception as exc:  # noqa: BLE001 - 审核列表必须继续同步
        raise RuntimeError(str(exc)) from exc


class SecurityScanError(ValueError):
    """模块扫描输入异常或超出安全预算；调用方必须拒绝发布，不能静默跳过。"""


MAX_DEX_STRINGS = 1_000_000
MAX_DEX_STRING_BYTES = 64 * 1024
MAX_DEX_TEXT_CHARS = 8 * 1024 * 1024
MAX_SCAN_ENTRY_BYTES = 4 * 1024 * 1024
MAX_SCAN_RAW_BYTES = 8 * 1024 * 1024
MAX_SCAN_TEXT_CHARS = 8 * 1024 * 1024
MAX_SCAN_ENTRIES = 5000


def _read_uleb128(raw: bytes, offset: int) -> tuple[int, int]:
    value = 0
    shift = 0
    for _ in range(5):
        if offset >= len(raw):
            raise SecurityScanError("DEX 字符串长度字段不完整")
        byte = raw[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, offset
        shift += 7
    raise SecurityScanError("DEX 字符串长度字段不合法")


def dex_strings(raw: bytes, max_chars: int = MAX_DEX_TEXT_CHARS) -> str:
    """完整提取 DEX 全部字符串常量；结构异常或超预算时失败关闭，禁止截断跳过。"""
    if len(raw) < 0x70 or raw[:4] != b"dex\n":
        raise SecurityScanError("DEX 文件头不合法，无法完成安全检测")
    count = int.from_bytes(raw[0x38:0x3C], "little")
    ids_off = int.from_bytes(raw[0x3C:0x40], "little")
    if count <= 0 or ids_off < 0x70 or ids_off + count * 4 > len(raw):
        raise SecurityScanError("DEX 字符串表结构异常，无法完成安全检测")
    if count > MAX_DEX_STRINGS:
        raise SecurityScanError(f"DEX 字符串数量超过上限（{MAX_DEX_STRINGS}）")
    out: list[str] = []
    used = 0
    for index in range(count):
        off = ids_off + index * 4
        data_off = int.from_bytes(raw[off:off + 4], "little")
        if data_off < 0x70 or data_off >= len(raw):
            raise SecurityScanError("DEX 字符串偏移越界，无法完成安全检测")
        utf16_len, p = _read_uleb128(raw, data_off)
        if utf16_len > MAX_DEX_STRING_BYTES or p >= len(raw):
            raise SecurityScanError("DEX 字符串长度异常，无法完成安全检测")
        end_limit = min(len(raw), p + MAX_DEX_STRING_BYTES)
        end = raw.find(b"\x00", p, end_limit)
        if end < 0 or end - p > MAX_DEX_STRING_BYTES:
            raise SecurityScanError("DEX 字符串过长或缺少结束符，无法完成安全检测")
        try:
            text = raw[p:end].decode("utf-8", "replace")
        except Exception:
            text = raw[p:end].decode("latin1", "replace")
        used += len(text) + 1
        if used > max_chars:
            raise SecurityScanError("DEX 字符串展开内容超过安全检测上限")
        out.append(text)
    return "\n".join(out)


def _read_zip_entry_limited(archive: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    try:
        with archive.open(info) as stream:
            while True:
                chunk = stream.read(min(65536, limit - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise SecurityScanError(f"模块文件过大，无法完成安全检测（{info.filename}）")
                chunks.append(chunk)
    except SecurityScanError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise SecurityScanError(f"读取模块文件失败（{info.filename}）：{exc}") from exc
    return b"".join(chunks)


def collect_scan_text(data: bytes) -> str:
    parts: list[str] = []
    text_chars = 0
    raw_total = 0
    if zipfile.is_zipfile(io.BytesIO(data)):
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as exc:
            raise SecurityScanError("模块包不是有效的 zip 文件") from exc
        with archive:
            infos = archive.infolist()
            if len(infos) > MAX_SCAN_ENTRIES:
                raise SecurityScanError("模块包条目数过多，无法完成安全检测")
            for info in infos:
                if info.is_dir():
                    continue
                name = info.filename.lower()
                if not name.endswith((
                    ".dex", ".java", ".kt", ".xml", ".json", ".txt", ".smali", ".properties",
                    ".sh", ".bash", ".zsh", ".py", ".js", ".mjs", ".lua", ".bat", ".cmd", ".ps1",
                    ".rc", ".prop", ".cfg", ".conf", ".ini", ".yaml", ".yml", ".html",
                )):
                    continue
                if info.file_size < 0 or info.file_size > MAX_SCAN_ENTRY_BYTES:
                    raise SecurityScanError(f"模块文件过大，无法完成安全检测（{info.filename}）")
                if raw_total + info.file_size > MAX_SCAN_RAW_BYTES:
                    raise SecurityScanError("模块扫描内容超过上限，无法完成安全检测")
                raw = _read_zip_entry_limited(archive, info, min(MAX_SCAN_ENTRY_BYTES, MAX_SCAN_RAW_BYTES - raw_total))
                if not raw:
                    continue
                raw_total += len(raw)
                if name.endswith(".dex"):
                    text = dex_strings(raw, MAX_SCAN_TEXT_CHARS - text_chars)
                else:
                    text = raw.decode("utf-8", "ignore")
                text_chars += len(text) + 1
                if text_chars > MAX_SCAN_TEXT_CHARS:
                    raise SecurityScanError("模块扫描文本超过上限，无法完成安全检测")
                parts.append(text)
    else:
        if len(data) > MAX_SCAN_TEXT_CHARS:
            raise SecurityScanError("模块扫描内容超过上限，无法完成安全检测")
        parts.append(data.decode("latin1", "ignore"))
    return "\n".join(parts)


def module_id_from_package(data: bytes) -> str:
    if not zipfile.is_zipfile(io.BytesIO(data)):
        return ""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            meta = json.loads(archive.read("module.json").decode("utf-8", "ignore"))
        return str(meta.get("id") or "")
    except Exception:
        return ""


def local_security_scan(text: str, module_id: str = "") -> dict[str, Any]:
    details: list[str] = []
    levels: list[str] = []
    reject_reasons: list[str] = []
    destructive_labels: list[str] = []
    root_labels: list[str] = []
    for pattern, label in DESTRUCTIVE_PATTERNS:
        if re.search(pattern, text, re.I) and label not in destructive_labels:
            destructive_labels.append(label)
    for label, patterns in ROOT_RULES:
        if all(re.search(pattern, text) for pattern in patterns) and label not in root_labels:
            root_labels.append(label)
    if module_id not in TRUSTED_CONFIG_PROXY_MODULES and CONFIG_PROXY_PATTERN.search(text) and "宿主 root 桥接入口" not in root_labels:
        root_labels.append("宿主 root 桥接入口")
    for level, category, patterns in SCAN_PATTERNS:
        count = 0
        examples: list[str] = []
        for pattern, label in patterns:
            hits = len(re.findall(pattern, text, re.I))
            if hits:
                count += hits
                if label not in examples:
                    examples.append(label)
        if count:
            levels.append(level)
            details.append(f"【{level}】{category}：命中 {count} 次（{'、'.join(examples[:4])}）")
    permissions = sorted(set(re.findall(r"android\.permission\.([A-Z0-9_]+)", text)))
    interesting = [name for name in permissions if name in PERMISSION_REASONS]
    if interesting:
        levels.append("中" if any(PERMISSION_REASONS[name] not in ("发送通知", "读取网络状态") for name in interesting) else "低")
        details.append("【权限】" + "、".join(f"{name}（{PERMISSION_REASONS[name]}）" for name in interesting[:8]))
    sensitive = [name for name in permissions if name in REJECT_PERMISSION_REASONS]
    if root_labels:
        levels.append("高")
        reject_reasons.append("检测到恶意代码：" + "、".join(root_labels[:6]))
        details.insert(0, "【高】【Root 提权/宿主 root 桥接】" + "、".join(root_labels[:6]))
    if destructive_labels:
        levels.append("高")
        reason = "检测到格机/破坏性代码或脚本：" + "、".join(destructive_labels[:10])
        reject_reasons.append(reason)
        details.insert(0, "【高】【格机/破坏性脚本】" + "、".join(destructive_labels[:10]))
    if sensitive:
        levels.append("高")
        reason = "检测到敏感权限：" + "、".join(
            f"{name}（{REJECT_PERMISSION_REASONS[name]}）" for name in sensitive[:12]
        )
        reject_reasons.append(reason)
        details.insert(0, "【高】【敏感权限】" + "、".join(
            f"{name}（{REJECT_PERMISSION_REASONS[name]}）" for name in sensitive[:12]
        ))
    risk = "高" if "高" in levels else "中" if "中" in levels else "低" if "低" in levels else "未发现明显可疑项"
    if not details:
        details.append("未命中危险 API 关键词，未发现敏感权限")
    if reject_reasons:
        details.append("说明：命中恶意 Root 提权/宿主 root 桥接、格机/破坏性脚本或敏感权限会自动驳回。")
    details.append("说明：本地静态检测基于源码/DEX/Manifest 关键词，不能替代完整安全审计。")
    summary = f"风险等级：{risk}" + ("（自动驳回）" if reject_reasons else "")
    return {
        "summary": summary,
        "details": details[:12],
        "root": bool(root_labels),
        "destructive": bool(destructive_labels),
        "sensitivePermissions": sensitive,
        "rejectReasons": reject_reasons,
    }


def vt_summary(sha256: str, stats: Any, results: Any) -> dict[str, Any]:
    clean: dict[str, int] = {}
    if isinstance(stats, dict):
        for key, value in stats.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                clean[str(key)] = int(value)
    malicious = clean.get("malicious", 0)
    suspicious = clean.get("suspicious", 0)
    total = sum(clean.values())
    engines = []
    if isinstance(results, dict):
        for engine, info in results.items():
            if isinstance(info, dict) and info.get("category") == "malicious":
                engines.append(f"{engine}: {info.get('result') or 'malicious'}")
    if malicious:
        summary = f"发现风险：{malicious} / {total} 个引擎报毒"
    else:
        summary = f"未发现病毒：0 / {total} 个引擎报毒"
    if suspicious:
        summary += f"，{suspicious} 个可疑"
    return {
        "summary": summary,
        "link": f"https://www.virustotal.com/gui/file/{sha256}",
        "engines": engines[:8],
    }


def virustotal_scan(data: bytes) -> dict[str, Any]:
    key = os.environ.get("VIRUSTOTAL_API_KEY", "").strip()
    if not key:
        return {"summary": "未配置 VirusTotal 多引擎检测（VIRUSTOTAL_API_KEY）", "link": "", "engines": []}
    sha256 = hashlib.sha256(data).hexdigest()
    headers = {"x-apikey": key, "User-Agent": "ChatNotify-Review-Index"}
    try:
        response = requests.get(f"{VIRUSTOTAL_API}/files/{sha256}", headers=headers, timeout=45)
        if response.status_code == 200:
            attrs = response.json().get("data", {}).get("attributes", {})
            if isinstance(attrs, dict) and isinstance(attrs.get("last_analysis_stats"), dict):
                return vt_summary(sha256, attrs.get("last_analysis_stats"), attrs.get("last_analysis_results"))
        if response.status_code in (400, 404):
            upload = requests.post(
                f"{VIRUSTOTAL_API}/files",
                headers=headers,
                files={"file": (f"module-{sha256[:12]}.zip", data)},
                timeout=180,
            )
            if upload.status_code in (200, 201):
                analysis_id = str(upload.json().get("data", {}).get("id") or "")
                deadline = time.monotonic() + 100
                while analysis_id and time.monotonic() < deadline:
                    time.sleep(15)
                    poll = requests.get(
                        f"{VIRUSTOTAL_API}/analyses/{analysis_id}",
                        headers=headers,
                        timeout=45,
                    )
                    if poll.status_code != 200:
                        continue
                    attrs = poll.json().get("data", {}).get("attributes", {})
                    if str(attrs.get("status") or "") == "completed":
                        return vt_summary(sha256, attrs.get("stats"), attrs.get("results"))
        if response.status_code in (401, 403):
            return {"summary": "病毒检测失败：VirusTotal API Key 无效或无权限", "link": "", "engines": []}
        return {
            "summary": "病毒检测结果生成中，请稍后刷新",
            "link": f"https://www.virustotal.com/gui/file/{sha256}",
            "engines": [],
        }
    except Exception as exc:  # noqa: BLE001 - review list must still be synced
        return {"summary": f"病毒检测失败：{exc}", "link": "", "engines": []}


def inspect_issue(body: str, number: int, token: str) -> dict[str, Any]:
    urls = extract_attachment_urls(body)
    if not urls:
        return {
            "virusSummary": "未找到模块包链接，无法检测",
            "virusLink": "",
            "securitySummary": "",
            "securityDetails": [],
        }
    try:
        data = download_attachment(urls[0], token)
    except Exception as exc:  # noqa: BLE001
        return {
            "virusSummary": f"无法读取模块包：{exc}",
            "virusLink": "",
            "securitySummary": "",
            "securityDetails": [],
        }
    try:
        scan_text = collect_scan_text(data)
        security = local_security_scan(scan_text, module_id_from_package(data))
    except SecurityScanError as exc:
        security = {
            "summary": "风险等级：高（无法完成安全检测）",
            "details": [f"安全检测失败：{exc}"],
            "root": False,
            "destructive": False,
            "sensitivePermissions": [],
            "rejectReasons": [f"安全检测失败：{exc}"],
        }
    vt = virustotal_scan(data)
    virus_summary = vt["summary"]
    if not os.environ.get("VIRUSTOTAL_API_KEY", "").strip():
        virus_summary = "未配置多引擎病毒检测；" + security["summary"]
    details = list(vt.get("engines") or []) + security["details"]
    return {
        "virusSummary": virus_summary,
        "virusLink": vt.get("link", ""),
        "securitySummary": security["summary"],
        "securityDetails": details,
    }


def fetch_open_uploads(existing: dict[int, dict], token: str) -> list[dict]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ChatNotify-Review-Index",
    }
    result: list[dict] = []
    page = 1
    while page <= 5:
        response = requests.get(
            f"https://api.github.com/repos/{GITHUB_REPO}/issues",
            params={"state": "open", "per_page": 100, "page": page, "sort": "created", "direction": "desc"},
            headers=headers,
            timeout=45,
        )
        if response.status_code != 200:
            raise RuntimeError(f"读取 GitHub Issue 失败（HTTP {response.status_code}）")
        items = response.json()
        if not isinstance(items, list) or not items:
            break
        for item in items:
            if not isinstance(item, dict) or item.get("pull_request"):
                continue
            title = str(item.get("title") or "")
            if not title.startswith("[模块上传]"):
                continue
            body = str(item.get("body") or "")
            number = int(item.get("number") or 0)
            labels = [
                str(label.get("name") or "").strip()
                for label in (item.get("labels") or [])
                if isinstance(label, dict) and str(label.get("name") or "").strip()
            ]
            fallback = title.removeprefix("[模块上传]").strip()
            updated_at = str(item.get("updated_at") or "")
            prev = existing.get(number)
            if prev and prev.get("updatedAt") == updated_at and prev.get("virusSummary") and prev.get("securitySummary"):
                scan = {key: prev.get(key) for key in ("virusSummary", "virusLink", "securitySummary", "securityDetails")}
            else:
                scan = inspect_issue(body, number, token)
            entry = {
                "number": number,
                "title": title,
                "author": str((item.get("user") or {}).get("login") or ""),
                "url": str(item.get("html_url") or ""),
                "labels": labels,
                "updatedAt": updated_at,
                "moduleName": section(body, "模块名称") or fallback or "未命名模块",
                "intro": section(body, "模块介绍"),
                "package": section(body, "模块包"),
                "developer": section(body, "开发者"),
                "authorLinks": section(body, "开发者关注链接"),
                "systems": section(body, "支持的系统版本"),
                "devices": section(body, "支持的机型"),
                "scopeVersions": section(body, "支持的作用域版本"),
                "openSource": section(body, "开源项目声明"),
                "upstreamUrl": section(body, "原始开源链接"),
                "changelog": section(body, "更新日志"),
            }
            entry.update(scan)
            result.append(entry)
        if len(items) < 100:
            break
        page += 1
    return result


def load_existing_issues() -> dict[int, dict]:
    api = f"https://gitee.com/api/v5/repos/{GITEE_REPO}/contents/{GITEE_PATH}"
    try:
        response = requests.get(api, params={"ref": GITEE_BRANCH}, timeout=30)
        if response.status_code != 200:
            return {}
        info = response.json()
        if not isinstance(info, dict) or not info.get("content"):
            return {}
        payload = json.loads(base64.b64decode(info["content"]).decode("utf-8"))
        return {int(item["number"]): item for item in payload.get("issues", []) if isinstance(item, dict) and item.get("number")}
    except Exception:
        return {}


def save_to_gitee(payload: dict) -> None:
    token = os.environ.get("GITEE_TOKEN", "").strip()
    if not token:
        raise RuntimeError("缺少 GITEE_TOKEN")
    api = f"https://gitee.com/api/v5/repos/{GITEE_REPO}/contents/{GITEE_PATH}"
    content = base64.b64encode((json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")).decode("ascii")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    for attempt in range(2):
        current = requests.get(api, params={"ref": GITEE_BRANCH}, headers=headers, timeout=30)
        info = current.json() if current.status_code == 200 else None
        sha = info.get("sha") if isinstance(info, dict) else None
        data = {
            "content": content,
            "message": "更新公开审核列表",
            "branch": GITEE_BRANCH,
        }
        if sha:
            data["sha"] = sha
        response = requests.put(api, data=data, headers=headers, timeout=45)
        if response.status_code in (200, 201):
            print(f"synced {len(payload['issues'])} issues to {GITEE_REPO}/{GITEE_PATH}")
            return
        if response.status_code not in (409, 422) or attempt == 1:
            raise RuntimeError(
                f"写入 Gitee 审核列表失败（HTTP {response.status_code}）："
                f"{security_utils.redact_secrets(response.text[:200])}"
            )
        time.sleep(2)
    raise RuntimeError("写入 Gitee 审核列表失败")


def main() -> int:
    try:
        token = os.environ.get("GITHUB_TOKEN", "").strip()
        if not token:
            raise RuntimeError("缺少 GITHUB_TOKEN")
        payload = {
            "updatedAt": datetime.now(timezone.utc).isoformat(),
            "issues": fetch_open_uploads(load_existing_issues(), token),
        }
        save_to_gitee(payload)
        return 0
    except Exception as exc:  # noqa: BLE001 - workflow records the failure cleanly
        print(f"sync review index failed: {security_utils.safe_exception_text(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
