#!/usr/bin/env python3
"""自助上传入口：模块包留空时支持只填「原始开源链接」自动拉取源码/Release 适配。"""

from __future__ import annotations

import atomic_index
import auto_publish_module
import duplicate_detector
import link_source
import publish_module as base

_ORIGINAL_EXTRACT_ATTACHMENT_URLS = base.extract_attachment_urls
_ORIGINAL_DOWNLOAD_ATTACHMENT = base.download_attachment
_ORIGINAL_PUBLISH_WITH_ATOMIC_INDEX = atomic_index.publish_with_atomic_index
_ORIGINAL_FORMAT_REJECTED = base.format_rejected


def _is_admin_downgrade(pub, meta):
    if not duplicate_detector.is_admin_login(meta.get("uploader")):
        return False
    new_code = meta.get("versionCode")
    if not isinstance(new_code, int):
        return False
    modules = atomic_index.read_live_index(pub)[0].get("modules", [])
    existing = next((item for item in modules if isinstance(item, dict) and item.get("id") == meta.get("id")), None)
    old_code = existing.get("versionCode") if existing else None
    return isinstance(old_code, int) and new_code < old_code


def publish_with_duplicate_check(pub, publish_func, meta, dex, changelog):
    duplicate_detector.check_duplicate(meta, dex)
    if _is_admin_downgrade(pub, meta):
        return atomic_index.publish_admin_downgrade(pub, meta, dex, changelog)
    return _ORIGINAL_PUBLISH_WITH_ATOMIC_INDEX(pub, publish_func, meta, dex, changelog)


def format_rejected_with_policy(reason="", cleanup=None, *, automatic=False):
    text = str(reason or "")
    if automatic and text.startswith("与已有模块重复"):
        return "\n".join([
            "## 模块已驳回：重复上传",
            "",
            "检测到本次上传的模块与正式版或测试版仓库中的已有模块结构相同或高度相似，已直接驳回；不会发布到测试版，也不会改动原有模块。",
            "",
            f"- 驳回原因：{text}",
            "",
            "如果这是你的原创模块，请使用原模块编号提交更新；如需更新已有模块，请联系管理员 @" + str(base.OWNER_LOGIN) + "。",
        ])
    if automatic and text.startswith("不允许降级"):
        return "\n".join([
            "## 模块已驳回：不允许降级",
            "",
            f"- 驳回原因：{text}",
            "",
            f"不能把模块从最新版本降级到旧版本；如需降级，请联系管理员 @{base.OWNER_LOGIN} 处理。",
        ])
    if automatic and text.startswith("无权更新已有模块"):
        return "\n".join([
            "## 模块已驳回：无权更新",
            "",
            f"- 驳回原因：{text}",
            "",
            f"只有原上传者、原始开源项目开发者或管理员可以更新已有模块；如需变更，请联系管理员 @{base.OWNER_LOGIN}。",
        ])
    return _ORIGINAL_FORMAT_REJECTED(reason, cleanup, automatic=automatic)


atomic_index.publish_with_atomic_index = publish_with_duplicate_check
base.format_rejected = format_rejected_with_policy


def extract_attachment_urls_with_link(body: str) -> list[str]:
    urls = _ORIGINAL_EXTRACT_ATTACHMENT_URLS(body)
    if urls:
        return urls
    link = link_source.source_link_from_body(body)
    if not link:
        raise base.PublishError("请在「模块包」上传源码 zip / APK，或者只填写「原始开源链接」后再提交")
    return [link_source.LINK_PREFIX + link]


def download_attachment_with_link(url: str, gh_token: str) -> bytes:
    if url.startswith(link_source.LINK_PREFIX):
        return link_source.fetch_from_open_source_link(url[len(link_source.LINK_PREFIX):], gh_token)
    return _ORIGINAL_DOWNLOAD_ATTACHMENT(url, gh_token)


base.extract_attachment_urls = extract_attachment_urls_with_link
base.download_attachment = download_attachment_with_link


if __name__ == "__main__":
    raise SystemExit(auto_publish_module.main())
