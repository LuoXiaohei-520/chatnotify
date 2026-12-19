#!/usr/bin/env python3
"""FucSuperX 适配器：从已适配源码快照编译扩展模块；新上游版本若未同步快照则报错通知。"""

from __future__ import annotations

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
    with tempfile.TemporaryDirectory(prefix="fucsuperx-adapter-") as temp:
        work = Path(temp)
        snapshot, _info = _snapshot.fetch_snapshot("fucsuperx", work, tag)
        api = snapshot / "api"
        if not api.is_dir():
            common.copy_plugin_api(api)
        meta = common.write_meta(common.base_meta(), version, f"1. 同步上游 FucSuperX {version}。")
        sources = [snapshot / "src"]
        if (snapshot / "stubs").is_dir():
            sources.append(snapshot / "stubs")
        common.build_java_module(sources, api, meta, os.environ["OUTPUT_ZIP"])
    print(f"[fucsuperx] {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
