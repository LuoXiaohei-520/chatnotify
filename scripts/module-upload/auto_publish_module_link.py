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


def publish_with_duplicate_check(pub, publish_func, meta, dex, changelog):
    duplicate_detector.check_duplicate(meta, dex)
    return _ORIGINAL_PUBLISH_WITH_ATOMIC_INDEX(pub, publish_func, meta, dex, changelog)


def format_rejected_with_duplicate(reason="", cleanup=None, *, automatic=False):
    if automatic and str(reason).startswith("与已有模块重复"):
        return "\n".join([
            "## 模块已驳回：重复上传",
            "",
            "检测到本次上传的模块与正式版或测试版仓库中的已有模块结构相同或高度相似，已直接驳回；不会发布到测试版，也不会改动原有模块。",
            "",
            f"- 驳回原因：{reason}",
            "",
            "请确认是否为本人原创模块；如需更新已有模块，请使用原模块编号提交新版本。",
        ])
    return _ORIGINAL_FORMAT_REJECTED(reason, cleanup, automatic=automatic)


atomic_index.publish_with_atomic_index = publish_with_duplicate_check
base.format_rejected = format_rejected_with_duplicate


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
