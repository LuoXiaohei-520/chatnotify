#!/usr/bin/env python3
"""逐项校验 Origin-AtomicLyric 模块包：入口与核心 Hook 类。"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _common as common  # noqa: E402

common.verify_package(
    "origin-atomiclyric",
    "com.enddream.atomiclyric.AtomicLyricPlugin",
    [
        b"Lcom/enddream/atomiclyric/AtomicLyricPlugin;",
        b"Lcom/enddream/atomiclyric/IslandProcessHooks;",
        b"Lcom/enddream/atomiclyric/SuperLyricSource;",
        b"Lcom/enddream/atomiclyric/NowPlaying;",
    ],
)
