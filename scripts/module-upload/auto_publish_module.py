#!/usr/bin/env python3
"""上传后自动查杀并发布到测试版，不再等待人工审核。"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import compatibility_meta as compat
import publish_module as base
import sync_review_index as scan

_STATE: dict[str, Any] = {}
_UPSTREAM_DIR = Path(__file__).resolve().parents[1] / "module-upstream"
if str(_UPSTREAM_DIR) not in sys.path:
    sys.path.insert(0, str(_UPSTREAM_DIR))
import bind_upstream  # noqa: E402


def _format_final_success(result: dict[str, Any]) -> str:
    security = _STATE.get("security") or {"summary": "未执行", "details": []}
    vt = _STATE.get("vt") or {"summary": "未执行", "link": ""}
    lines = [
        "## 模块发布成功",
        "",
        f"- 模块：{result['name']}（`{result['id']}`）",
        f"- 版本：{result['version']}（{result['versionCode']}）",
        f"- 大小：{result['size']} 字节",
        f"- MD5：`{result['md5']}`",
        f"- 测试版包：{result['downloadUrl']}",
        "",
        "### 病毒查杀",
        "",
        f"- VirusTotal：{vt.get('summary', '未执行')}",
    ]
    if vt.get("link"):
        lines.append(f"- 检测链接：{vt['link']}")
    lines.extend([
        "",
        "### 危险代码静态检测",
        "",
        f"- {security.get('summary', '未执行')}",
    ])
    for detail in (security.get("details") or [])[:6]:
        lines.append(f"- {detail}")
    upstream = _STATE.get("upstream") or {}
    if upstream.get("bound"):
        uploader = str(os.environ.get("ISSUE_AUTHOR") or "").strip().lstrip("@")
        mention = f"@{uploader} " if uploader else ""
        lines.extend([
            "",
            "### 原始开源项目检测",
            "",
            f"- {mention}已自动绑定开源上游：{upstream.get('url')}",
            "- 以后该上游发布新版本或默认分支有新提交时，会自动检查并尝试适配，适配结果先发布到测试版；需要适配或校验失败时会在本仓库创建 Issue 并 @ 上传开发者。",
        ])
    lines.extend([
        "",
        "已自动发布到测试版，无需人工审核，并回读线上索引和模块包校验通过。",
        "回到「对话通知 → 关于 → 实验室」打开「扩展模块显示测试版」，再到「扩展模块 → 测试版」下拉刷新即可看到；测试确认没问题后，可在模块详情页点「转到正式版」发布到正式版。",
    ])
    return "\n".join(lines)


def main() -> int:
    # 去掉人工审核闸门：上传 Issue 经校验和查杀后直接自动发布到测试版。
    base.github_owner_decision = lambda _issue: "approve"
    base.ensure_label = lambda *_args, **_kwargs: None
    base.remove_label = lambda *_args, **_kwargs: None
    base.format_final_success = _format_final_success
    original_publish = base.publish

    def publish_with_scan(meta: dict[str, Any], dex: bytes, changelog: str) -> dict[str, Any]:
        canonical = base.build_canonical_package(meta, dex)
        security = scan.local_security_scan(scan.collect_scan_text(canonical))
        vt = scan.virustotal_scan(canonical)
        if str(vt.get("summary") or "").startswith("发现风险"):
            engines = "、".join(vt.get("engines") or [])
            raise base.PublishError(
                "病毒查杀未通过：" + str(vt.get("summary")) + (f"（{engines}）" if engines else "")
            )
        _STATE["security"] = security
        _STATE["vt"] = vt
        # publish() 内部会再次生成模块包，这里复用已查杀的字节，避免 ZIP 时间戳变化导致检测与上架内容不一致。
        base.build_canonical_package = lambda _meta, _dex: canonical
        result = original_publish(meta, dex, changelog)
        _STATE["upstream"] = bind_upstream.bind_upstream(
            meta, os.environ.get("ISSUE_AUTHOR", "") or str(meta.get("uploader") or "")
        )
        return result

    base.publish = publish_with_scan
    original_apply_form_metadata = base.apply_form_metadata

    def apply_form_metadata_with_defaults(meta: dict[str, Any], issue_body: str) -> None:
        original_apply_form_metadata(meta, issue_body)
        compat.fill_compatibility(meta)

    base.apply_form_metadata = apply_form_metadata_with_defaults
    return base.main()


if __name__ == "__main__":
    raise SystemExit(main())
