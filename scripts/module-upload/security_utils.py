#!/usr/bin/env python3
"""上传/发布脚本的异常与日志脱敏工具。"""

from __future__ import annotations

import re
from typing import Any

_PATTERNS = (
    (re.compile(r"(?i)(access_token=)[^&\s\"']+"), r"\1***"),
    (re.compile(r"(?i)(authorization\s*[:=]\s*(?:bearer|token)\s+)[^\s\"']+"), r"\1***"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1***"),
    (re.compile(r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}\b"), "***"),
    (re.compile(r"(https?://)[^/@\s]+:[^/@\s]+@"), r"\1***@"),
    (re.compile(r"(?i)(token\s*[:=]\s*)[^\s\"',;]+"), r"\1***"),
)


def redact_secrets(value: Any) -> str:
    text = str(value or "")
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def safe_exception_text(exc: BaseException | str, limit: int = 500) -> str:
    return redact_secrets(exc).strip()[: max(1, int(limit))]
