#!/usr/bin/env python3
"""上传后自动校验并发布到测试版，检测到恶意代码会自动驳回。"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import blocklist
import compatibility_meta as compat
import duplicate_detector
import atomic_index as atomic
import open_source
import publish_module as base
import sync_review_index as scan

DAILY_UPLOAD_LIMIT = 2
SHANGHAI_TZ = timezone(timedelta(hours=8))
_STATE: dict[str, Any] = {}
_UPSTREAM_DIR = Path(__file__).resolve().parents[1] / "module-upstream"
if str(_UPSTREAM_DIR) not in sys.path:
    sys.path.insert(0, str(_UPSTREAM_DIR))
import bind_upstream  # noqa: E402


def _daily_upload_count(author: str, author_id: str = "") -> int | None:
    """统计账号今天（北京时间自然日）已成功发布的上传 Issue 数量。"""
    author_id = base.norm_user_id(author_id)
    if (not author and not author_id) or not os.environ.get("GITHUB_TOKEN", "").strip() or not os.environ.get("GITHUB_REPOSITORY", "").strip():
        return None
    today = datetime.now(SHANGHAI_TZ).date()
    count = 0
    for page in range(1, 6):
        response = base.github_api(
            "GET",
            "issues",
            params={
                "creator": author,
                "state": "closed",
                "sort": "updated",
                "direction": "desc",
                "per_page": 100,
                "page": page,
            },
        )
        if response is None or response.status_code != 200:
            status = response.status_code if response is not None else "无响应"
            raise base.PublishError(f"读取今日上传记录失败（HTTP {status}），请稍后重试")
        items = response.json()
        if not isinstance(items, list):
            raise base.PublishError("读取今日上传记录失败，请稍后重试")
        if not items:
            break
        for item in items:
            if not isinstance(item, dict):
                continue
            user = item.get("user") if isinstance(item.get("user"), dict) else {}
            same_author = base.norm_user_id(user.get("id")) == author_id if author_id else (
                str(user.get("login") or "").lower() == author.lower()
            )
            if not same_author:
                continue
            if not str(item.get("title") or "").startswith(("[模块上传]", "[模块更新]")):
                continue
            if item.get("state") != "closed" or item.get("state_reason") != "completed":
                continue
            closed_at = item.get("closed_at")
            if not closed_at:
                continue
            try:
                closed = datetime.fromisoformat(str(closed_at).replace("Z", "+00:00"))
            except ValueError:
                continue
            if closed.tzinfo is None:
                closed = closed.replace(tzinfo=timezone.utc)
            if closed.astimezone(SHANGHAI_TZ).date() == today:
                count += 1
        if len(items) < 100:
            break
    return count


def _daily_limit_exempt() -> bool:
    """管理员账号（上传者或操作者）不受每日上传/更新次数限制。"""
    return base.is_admin_user_id(os.environ.get("ISSUE_AUTHOR_ID", "")) or base.is_admin_user_id(
        os.environ.get("ACTOR_ID", "")
    )


def _enforce_daily_limit() -> None:
    if _daily_limit_exempt():
        return
    author = os.environ.get("ISSUE_AUTHOR", "").strip().lstrip("@")
    uploaded_today = _daily_upload_count(author, os.environ.get("ISSUE_AUTHOR_ID", ""))
    if uploaded_today is not None and uploaded_today >= DAILY_UPLOAD_LIMIT:
        raise base.PublishError(
            f"每个账号每天最多上传或更新 {DAILY_UPLOAD_LIMIT} 次模块，今天已成功提交 {uploaded_today} 次，请明天再试。"
        )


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
        "### 恶意代码检测",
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
        "查看测试版：打开「对话通知 → 关于 → 实验室」开启「扩展模块显示测试版」，再到「扩展模块 → 测试版」下拉刷新。",
        "测试完成后转正式版：进入「扩展模块 → 测试版」找到这个模块，打开详情页点「转到正式版」，按提示提交即可。",
    ])
    return "\n".join(lines)


def main() -> int:
    # 去掉人工审核闸门：上传 Issue 经校验和恶意代码检测后直接自动发布到测试版。
    base.github_owner_decision = lambda _issue: "approve"
    base.format_final_success = _format_final_success
    original_publish = base.publish

    def publish_with_scan(meta: dict[str, Any], dex: bytes, changelog: str) -> dict[str, Any]:
        # 先做同编号权限校验与身份保留，再按最终元数据生成待检测/发布的规范包。
        duplicate_detector.check_duplicate(meta, dex)
        canonical = base.build_canonical_package(meta, dex)
        try:
            scan_parts = [scan.collect_scan_text(canonical)]
            raw_package = _STATE.get("raw_package")
            if isinstance(raw_package, bytes) and raw_package:
                scan_parts.insert(0, scan.collect_scan_text(raw_package))
        except scan.SecurityScanError as exc:
            raise base.ModuleRejected(str(meta.get("id") or ""), "beta", f"安全检测失败：{exc}") from exc
        security = scan.local_security_scan("\n".join(scan_parts), str(meta.get("id") or ""))
        vt = scan.virustotal_scan(canonical)
        reasons: list[str] = []
        vt_risk = str(vt.get("summary") or "").startswith("发现风险")
        if vt_risk:
            engines = "、".join(vt.get("engines") or [])
            reasons.append(
                "检测到恶意代码：" + str(vt.get("summary")) + (f"（{engines}）" if engines else "")
            )
        for reason in security.get("rejectReasons") or []:
            if reason not in reasons:
                reasons.append(str(reason))
        # 只有真正命中恶意代码/Root 提权与宿主 root 桥接/格机破坏性代码才计入永久拉黑次数；单纯敏感权限仍只驳回。
        _STATE["malicious"] = vt_risk or bool(security.get("root")) or bool(security.get("destructive"))
        if reasons:
            raise base.ModuleRejected(str(meta.get("id") or ""), "beta", "；".join(reasons))
        _STATE["security"] = security
        _STATE["vt"] = vt
        # publish() 内部会再次生成模块包，这里复用已查杀的字节，避免 ZIP 时间戳变化导致检测与上架内容不一致。
        base.build_canonical_package = lambda _meta, _dex: canonical
        result = atomic.publish_with_atomic_index(base, original_publish, meta, dex, changelog)
        _STATE["upstream"] = bind_upstream.bind_upstream(
            meta, os.environ.get("ISSUE_AUTHOR", "") or str(meta.get("uploader") or "")
        )
        return result

    base.publish = publish_with_scan

    original_load_issue_context = base.load_issue_context

    def load_issue_context_with_blocklist() -> dict[str, Any]:
        issue_context = original_load_issue_context()
        title = str(issue_context.get("title") or "").strip()
        if title:
            os.environ["ISSUE_TITLE"] = title
        user = issue_context.get("user") if isinstance(issue_context.get("user"), dict) else {}
        author = str(user.get("login") or os.environ.get("ISSUE_AUTHOR", "")).strip()
        if author:
            os.environ["ISSUE_AUTHOR"] = author
        author_id = base.norm_user_id(user.get("id")) or base.norm_user_id(os.environ.get("ISSUE_AUTHOR_ID"))
        if author_id:
            os.environ["ISSUE_AUTHOR_ID"] = author_id
        try:
            blocked = blocklist.is_blocked(author, author_id) if (author or author_id) else None
        except blocklist.BlocklistError as exc:
            raise base.PublishError(str(exc)) from exc
        if blocked:
            base.ensure_label(blocklist.BLOCK_LABEL, "000000", "恶意上传累计两次，永久禁止上传扩展模块")
            base.remove_label(base.APPROVAL_LABEL)
            base.github_post_review(blocklist.format_blocked_upload(author, blocked))
            base.github_close_issue("not_planned")
            print(json.dumps({"blocked": True, "author": author, "reason": blocked.get("reason", "")}, ensure_ascii=False))
            raise SystemExit(0)
        return issue_context

    base.load_issue_context = load_issue_context_with_blocklist

    original_handle_rejected = base.handle_module_rejected

    def handle_rejected_with_blocklist(
        module_id: str,
        channel: str,
        reason: str,
        *,
        automatic: bool = True,
    ) -> dict[str, Any]:
        if not automatic:
            return original_handle_rejected(module_id, channel, reason, automatic=False)
        base.ensure_label(base.REJECT_LABEL, "CF222E", "驳回的上传模块")
        base.remove_label(base.APPROVAL_LABEL)
        cleanup = base.cleanup_rejected_files(module_id, channel, reason)
        note = ""
        if _STATE.get("malicious"):
            author = os.environ.get("ISSUE_AUTHOR", "").strip().lstrip("@")
            outcome = blocklist.record_malicious(
                author,
                os.environ.get("ISSUE_NUMBER", "").strip(),
                module_id,
                reason,
                os.environ.get("ISSUE_AUTHOR_ID", ""),
            )
            if outcome.get("blocked"):
                base.ensure_label(blocklist.BLOCK_LABEL, "000000", "恶意上传累计两次，永久禁止上传扩展模块")
            note = blocklist.format_violation_note(author, outcome)
        body = base.format_rejected(reason, cleanup, automatic=True)
        if note:
            body += f"\n\n### 账号恶意上传记录\n\n- {note}"
        base.github_post_review(body)
        base.github_close_issue("not_planned")
        return cleanup

    base.handle_module_rejected = handle_rejected_with_blocklist

    original_parse_upload = base.parse_upload

    def parse_upload_capture(raw_bytes: bytes) -> tuple[dict[str, Any], bytes]:
        _STATE["raw_package"] = raw_bytes
        return original_parse_upload(raw_bytes)

    base.parse_upload = parse_upload_capture
    original_apply_form_metadata = base.apply_form_metadata

    def apply_form_metadata_with_defaults(meta: dict[str, Any], issue_body: str) -> None:
        _enforce_daily_limit()
        # 更新已有模块：先继承线上原模块信息，再由更新表单中明确填写的内容覆盖。
        base.apply_existing_update_metadata(meta, os.environ.get("ISSUE_TITLE", "").strip())
        original_apply_form_metadata(meta, open_source.mask_original_source_section(issue_body))
        open_source.apply_upload_declarations(meta, issue_body)
        compat.fill_compatibility(meta)

    base.apply_form_metadata = apply_form_metadata_with_defaults
    original_build_source_package = base.build_source_package

    def build_source_package_with_open_source(raw_zip: bytes) -> tuple[dict[str, Any], bytes]:
        meta, dex = original_build_source_package(raw_zip)
        declarations = open_source.read_source_open_source(raw_zip)
        if declarations:
            meta["openSource"] = declarations
        return meta, dex

    base.build_source_package = build_source_package_with_open_source
    return base.main()


if __name__ == "__main__":
    raise SystemExit(main())
