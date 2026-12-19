#!/usr/bin/env python3
"""Origin-AtomicLyric 适配器：校验快照版本后重建模块包；新上游版本需要先更新适配快照。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import zipfile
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
    with tempfile.TemporaryDirectory(prefix="atomiclyric-adapter-") as temp:
        work = Path(temp)
        snapshot, _info = _snapshot.fetch_snapshot("origin-atomiclyric", work, tag)
        dex_path = snapshot / "classes.dex"
        if not dex_path.is_file():
            raise RuntimeError("适配快照缺少 classes.dex")
        meta = common.write_meta(common.base_meta(), version, f"1. 同步上游 Origin-AtomicLyric {version}。")
        output = Path(os.environ["OUTPUT_ZIP"])
        output.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("module.json", json.dumps(common.pub.public_meta(meta), ensure_ascii=False, indent=2) + "\n")
            archive.writestr("classes.dex", dex_path.read_bytes())
    print(f"[origin-atomiclyric] {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
