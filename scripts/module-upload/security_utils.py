#!/usr/bin/env python3
"""上传/发布脚本的异常与日志脱敏工具。"""

from __future__ import annotations

import os
import re
from typing import Any

_PATTERNS = (
    (re.compile(r"(?i)(access_token=)[^&\s\"']+"), r"\1***"),
    (re.compile(r"(?i)(authorization\s*[:=]\s*(?:bearer|token)\s+)[^\s\"']+"), r"\1***"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1***"),
    (re.compile(r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}\b"), "***"),
    (re.compile(r"(https?://)[^/@\s]+:[^/@\s]+@"), r"\1***@"),
    (re.compile(r"(?i)(token\s*[:=]\s*)[^\s\"',;]+"), r"\1***"),
    (re.compile(r"(?i)((?:private[_-]?token|access[_-]?token|refresh[_-]?token|gitee[_-]?token|github[_-]?token|signing[_-]?key|password|passwd|secret)\s*[:=]\s*)[^\s\"',;]+"), r"\1***"),
)


def redact_secrets(value: Any) -> str:
    text = str(value or "")
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    # 环境变量里的真实凭据即使裸奔在异常文本中也统一抹掉。
    for name, secret in os.environ.items():
        upper = name.upper()
        if len(secret) >= 8 and any(marker in upper for marker in ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "SIGNING_KEY")):
            text = text.replace(secret, "***")
    return text


def safe_exception_text(exc: BaseException | str, limit: int = 500) -> str:
    return redact_secrets(exc).strip()[: max(1, int(limit))]
