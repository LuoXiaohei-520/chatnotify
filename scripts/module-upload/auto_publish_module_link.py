#!/usr/bin/env python3
"""自助上传入口：模块包留空时支持只填「原始开源链接」自动拉取源码/Release 适配。"""

from __future__ import annotations

import auto_publish_module
import link_source
import publish_module as base

_ORIGINAL_EXTRACT_ATTACHMENT_URLS = base.extract_attachment_urls
_ORIGINAL_DOWNLOAD_ATTACHMENT = base.download_attachment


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
