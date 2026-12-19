#!/usr/bin/env python3
"""适配源码快照下载：快照只对同一上游版本有效，版本变化时明确报错并交由 Issue 通知上传开发者。"""

from __future__ import annotations

import io
import json
import os
import time
import zipfile
from pathlib import Path

import requests

DEFAULT_BASE = "https://gitee.com/LuoXiaohei520/chatnotify-modules-beta/raw/master/adapters-src"


def fetch_snapshot(module_id: str, work: Path, expected_tag: str) -> tuple[Path, dict]:
    base = os.environ.get("ADAPTER_SNAPSHOT_BASE", DEFAULT_BASE).rstrip("/")
    response = requests.get(f"{base}/{module_id}.zip", params={"t": int(time.time() * 1000)}, timeout=120)
    if response.status_code != 200:
        raise RuntimeError(f"读取适配源码快照失败：HTTP {response.status_code}")
    target = work / "_snapshot"
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        archive.extractall(target)
    info_path = target / "snapshot.json"
    info = json.loads(info_path.read_text(encoding="utf-8")) if info_path.is_file() else {}
    tag = str(info.get("tag") or "")
    if tag and tag.lstrip("v") != expected_tag.lstrip("v"):
        raise RuntimeError(
            f"适配源码快照还停留在 {tag}，上游已到 {expected_tag}，需要更新适配源码后再自动发布"
        )
    return target, info
