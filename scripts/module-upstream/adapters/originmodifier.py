#!/usr/bin/env python3
"""OriginModifier 适配器：从已适配源码快照编译扩展模块；新上游版本若未同步快照则报错通知。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _common as common  # noqa: E402
import _snapshot  # noqa: E402


def main() -> int:
    tag = os.environ.get("UPSTREAM_TAG", "").strip()
    version = common.clean_version(tag)
    if not version:
        raise RuntimeError("缺少 UPSTREAM_TAG")
    with tempfile.TemporaryDirectory(prefix="originmodifier-adapter-") as temp:
        work = Path(temp)
        snapshot, _info = _snapshot.fetch_snapshot("originmodifier", work, tag)
        api = snapshot / "api"
        if not api.is_dir():
            common.copy_plugin_api(api)
        meta = common.write_meta(common.base_meta(), version, f"1. 同步上游 OriginModifier {version}。")
        snapshot_meta_path = snapshot / "module.json"
        if not snapshot_meta_path.is_file():
            raise RuntimeError("OriginModifier 适配快照缺少 module.json，无法确认热切换声明")
        snapshot_meta = json.loads(snapshot_meta_path.read_text(encoding="utf-8"))
        if snapshot_meta.get("hotToggle") is not True:
            raise RuntimeError("OriginModifier 适配快照未声明 hotToggle=true，开关/删除会触发宿主重启系统界面")
        meta = common.preserve_hot_toggle(meta, snapshot_meta)
        common.build_java_module([snapshot / "src"], api, meta, os.environ["OUTPUT_ZIP"])
    print(f"[originmodifier] {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
