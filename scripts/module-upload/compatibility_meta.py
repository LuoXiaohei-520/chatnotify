#!/usr/bin/env python3
"""补齐开发者未填写的兼容信息，只根据已声明的系统与作用域推导通用描述。"""

from __future__ import annotations

from typing import Any


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def fill_compatibility(meta: dict[str, Any]) -> None:
    systems = _string_list(meta.get("systems"))
    if not systems and isinstance(meta.get("system"), str) and meta["system"].strip():
        systems = [meta["system"].strip()]
    scope = _string_list(meta.get("scope"))
    if not _string_list(meta.get("devices")) and systems:
        systems_text = " / ".join(systems)
        if any("originos" in item.casefold() for item in systems):
            spacer = "" if systems_text.endswith(("）", ")")) else " "
            meta["devices"] = [f"vivo / iQOO {systems_text}{spacer}机型（未注明具体机型）"]
        else:
            meta["devices"] = [f"支持 {systems_text} 的机型（未注明具体机型）"]
    if not _string_list(meta.get("scopeVersions")) and systems and scope:
        names = meta.get("scopeNames") if isinstance(meta.get("scopeNames"), dict) else {}
        labels: list[str] = []
        for package in scope:
            label = str(names.get(package) or ("系统框架" if package == "system" else package)).strip()
            if label and label not in labels:
                labels.append(label)
        if labels:
            meta["scopeVersions"] = [
                f"{'、'.join(labels)}：{' / '.join(systems)}（未注明具体小版本）"
            ]
