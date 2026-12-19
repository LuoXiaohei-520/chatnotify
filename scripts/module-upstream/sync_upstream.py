#!/usr/bin/env python3
"""检测已绑定开源仓库的新版本，自动适配、校验并在全部通过后发布到正式版。"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "module-upload"))
import publish_module as pub  # noqa: E402

STABLE_REPO = os.environ.get("PROMOTE_TARGET_REPO", "LuoXiaohei520/chatnotify-modules")
STABLE_BRANCH = os.environ.get("PROMOTE_TARGET_BRANCH", "master")
STABLE_RAW_BASE = os.environ.get(
    "PROMOTE_TARGET_RAW_BASE",
    f"https://gitee.com/{STABLE_REPO}/raw/{STABLE_BRANCH}",
).rstrip("/")
GITHUB_REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "LuoXiaohei-520/chatnotify").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
FORCE_ID = os.environ.get("FORCE_ID", "").strip()
STATE_PATH = ROOT / ".github" / "upstream-state.json"
BINDINGS_PATH = ROOT / "scripts" / "module-upstream" / "upstreams.json"


def github_request(method: str, url: str, *, json_body: dict[str, Any] | None = None) -> requests.Response:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "ChatNotify-Upstream-Sync",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return requests.request(method, url, headers=headers, json=json_body, timeout=45)


def load_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {}
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def version_number(text: str) -> str:
    match = re.search(r"\d+(?:\.\d+)+", str(text or ""))
    return match.group(0) if match else ""


def fetch_stable_index() -> dict[str, dict[str, Any]]:
    response = requests.get(
        f"{STABLE_RAW_BASE}/modules.json",
        params={"t": int(time.time() * 1000)},
        headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
        timeout=45,
    )
    response.raise_for_status()
    data = response.json()
    modules = data.get("modules") if isinstance(data, dict) else None
    if not isinstance(modules, list):
        raise RuntimeError("正式版模块索引格式无效")
    return {
        str(item.get("id")): item
        for item in modules
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }


def fetch_latest_release(binding: dict[str, Any]) -> dict[str, Any]:
    repo = str(binding["repo"]).strip()
    session = github_request("GET", f"https://api.github.com/repos/{repo}/releases/latest")
    if session.status_code == 200:
        data = session.json()
        if isinstance(data, dict):
            tag = str(data.get("tag_name") or data.get("name") or "").strip()
            if tag:
                return {
                    "tag": tag,
                    "name": str(data.get("name") or tag),
                    "zipballUrl": str(data.get("zipball_url") or ""),
                    "htmlUrl": str(data.get("html_url") or binding.get("url") or ""),
                }
    if session.status_code not in (200, 404):
        raise RuntimeError(f"读取 GitHub Release 失败：HTTP {session.status_code}")
    tags = github_request("GET", f"https://api.github.com/repos/{repo}/tags?per_page=1")
    if tags.status_code != 200:
        raise RuntimeError(f"读取 GitHub Tag 失败：HTTP {tags.status_code}")
    data = tags.json()
    if not isinstance(data, list) or not data:
        return {}
    tag = str(data[0].get("name") or "").strip()
    if not tag:
        return {}
    return {
        "tag": tag,
        "name": tag,
        "zipballUrl": f"https://api.github.com/repos/{repo}/zipball/{tag}",
        "htmlUrl": str(binding.get("url") or ""),
    }


def download_archive(release: dict[str, Any], destination: Path) -> None:
    url = release.get("zipballUrl")
    if not url:
        raise RuntimeError("上游 Release 没有源码包地址")
    headers = {"User-Agent": "ChatNotify-Upstream-Sync"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    response = requests.get(url, headers=headers, timeout=180, allow_redirects=True)
    response.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        archive.extractall(destination)


def ensure_label(name: str, color: str, description: str) -> None:
    encoded = quote(name, safe="")
    response = github_request("GET", f"https://api.github.com/repos/{GITHUB_REPOSITORY}/labels/{encoded}")
    if response.status_code == 404:
        github_request(
            "POST",
            f"https://api.github.com/repos/{GITHUB_REPOSITORY}/labels",
            json_body={"name": name, "color": color, "description": description},
        )


def notify_issue(binding: dict[str, Any], release: dict[str, Any], current: dict[str, Any], message: str) -> None:
    if not GITHUB_TOKEN:
        print(f"[{binding['id']}] {message}", file=sys.stderr)
        return
    label = "上游更新"
    ensure_label(label, "1D76DB", "开源上游仓库发布新版本，等待适配与校验")
    module_id = str(binding["id"])
    title = f"[上游更新待适配] {module_id} {release['tag']}"
    query = f"repo:{GITHUB_REPOSITORY} is:issue is:open in:title \"{title}\""
    response = requests.get(
        "https://api.github.com/search/issues",
        params={"q": query, "per_page": 10},
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "ChatNotify-Upstream-Sync",
            **({"Authorization": f"Bearer {GITHUB_TOKEN}"} if GITHUB_TOKEN else {}),
        },
        timeout=45,
    )
    existing = None
    if response.status_code == 200:
        items = response.json().get("items") or []
        existing = next((item for item in items if isinstance(item, dict) and item.get("title") == title), None)
    body = (
        f"## 上游新版本待适配：{module_id}\n\n"
        f"- 上游仓库：{binding.get('url')}\n"
        f"- 最新版本：`{release.get('tag')}`（{release.get('name')}）\n"
        f"- 上游页面：{release.get('htmlUrl')}\n"
        f"- 正式版当前版本：{current.get('version')}（{current.get('versionCode')}）\n\n"
        f"### 未自动发布的原因\n\n{message}\n\n"
        "### 发布门禁\n\n"
        "只有对应适配器重新生成模块包，并通过模块加载、版本号、Hook/设置自检脚本后才会发布到正式版；不会直接覆盖线上模块。"
    )
    if existing:
        github_request(
            "POST",
            f"https://api.github.com/repos/{GITHUB_REPOSITORY}/issues/{existing['number']}/comments",
            json_body={"body": body},
        )
    else:
        github_request(
            "POST",
            f"https://api.github.com/repos/{GITHUB_REPOSITORY}/issues",
            json_body={"title": title, "body": body, "labels": [label]},
        )


def run_adapter(binding: dict[str, Any], release: dict[str, Any], current: dict[str, Any], work: Path) -> dict[str, Any]:
    module_id = str(binding["id"])
    adapter_value = str(binding.get("adapter") or "").strip()
    if not adapter_value:
        raise RuntimeError("尚未配置适配器")
    adapter = ROOT / adapter_value
    if not adapter.is_file():
        raise RuntimeError(f"缺少适配器脚本：{adapter_value}")
    upstream = work / "upstream"
    upstream.mkdir(parents=True, exist_ok=True)
    download_archive(release, upstream)
    meta_path = work / "stable-meta.json"
    meta_path.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    output_dir = work / "dist"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_zip = output_dir / f"{module_id}.zip"
    env = dict(os.environ)
    env.update({
        "UPSTREAM_DIR": str(upstream),
        "UPSTREAM_TAG": str(release.get("tag") or ""),
        "MODULE_ID": module_id,
        "OUTPUT_ZIP": str(output_zip),
        "STABLE_META_JSON": str(meta_path),
    })
    completed = subprocess.run([sys.executable, str(adapter)], env=env, cwd=str(ROOT), timeout=1800)
    if completed.returncode != 0:
        raise RuntimeError(f"适配器执行失败（退出码 {completed.returncode}）")
    if not output_zip.is_file():
        raise RuntimeError(f"适配器未生成模块包：{output_zip.name}")
    raw = output_zip.read_bytes()
    meta, dex = pub.load_package(raw)
    pub.validate_meta(meta)
    if meta.get("id") != module_id:
        raise RuntimeError(f"模块包 id 为 {meta.get('id')}，与绑定模块 {module_id} 不一致")
    current_code = int(current.get("versionCode") or 0)
    if int(meta.get("versionCode") or 0) <= current_code:
        raise RuntimeError(f"新模块 versionCode={meta.get('versionCode')} 未大于正式版当前 {current_code}")
    verify = adapter.with_name(adapter.stem + "_verify.py")
    if not verify.is_file():
        raise RuntimeError(f"缺少逐项校验脚本：{verify.relative_to(ROOT)}")
    verify_run = subprocess.run([sys.executable, str(verify)], env=env, cwd=str(ROOT), timeout=1800)
    if verify_run.returncode != 0:
        raise RuntimeError(f"逐项校验未通过（退出码 {verify_run.returncode}）")
    return {"meta": meta, "dex": dex, "changelog": str(meta.get("updateLog") or "")}


def publish_stable(binding: dict[str, Any], release: dict[str, Any], built: dict[str, Any]) -> dict[str, Any]:
    pub.GITEE_REPO = STABLE_REPO
    pub.GITEE_BRANCH = STABLE_BRANCH
    pub.RAW_BASE = STABLE_RAW_BASE
    pub.DOWNLOAD_BASE = f"{STABLE_RAW_BASE}/modules"
    changelog = built.get("changelog") or f"自动同步上游 {binding['repo']} {release['tag']}"
    return pub.publish(built["meta"], built["dex"], changelog)


def main() -> int:
    bindings = json.loads(BINDINGS_PATH.read_text(encoding="utf-8")).get("modules") or []
    stable = fetch_stable_index()
    state = load_state()
    failed = False
    for binding in bindings:
        module_id = str(binding.get("id") or "").strip()
        if not module_id or module_id not in stable:
            continue
        current = stable[module_id]
        try:
            release = fetch_latest_release(binding)
            if not release:
                print(f"[{module_id}] 上游没有 Release 或 Tag，跳过")
                continue
            tag = release["tag"]
            entry = state.get(module_id) if isinstance(state.get(module_id), dict) else {}
            if FORCE_ID != module_id:
                if entry.get("syncedTag") == tag or entry.get("notifiedTag") == tag:
                    continue
                upstream_version = version_number(tag)
                current_version = version_number(str(current.get("version") or ""))
                if upstream_version and upstream_version == current_version:
                    state[module_id] = {
                        "repo": binding.get("repo"), "syncedTag": tag,
                        "notifiedTag": "", "checkedAt": int(time.time()),
                    }
                    continue
            with tempfile.TemporaryDirectory(prefix=f"upstream-{module_id}-") as temp:
                work = Path(temp)
                try:
                    built = run_adapter(binding, release, current, work)
                    result = publish_stable(binding, release, built)
                    state[module_id] = {
                        "repo": binding.get("repo"), "syncedTag": tag,
                        "notifiedTag": "", "versionCode": result.get("versionCode"),
                        "checkedAt": int(time.time()),
                    }
                    print(f"[{module_id}] 已自动适配并发布正式版 {result.get('version')}（{result.get('versionCode')}）")
                except Exception as exc:  # noqa: BLE001 - 记录所有适配失败并阻止发布
                    failed = True
                    message = str(exc)
                    notify_issue(binding, release, current, message)
                    state[module_id] = {
                        "repo": binding.get("repo"), "syncedTag": entry.get("syncedTag", ""),
                        "notifiedTag": tag, "checkedAt": int(time.time()),
                    }
                    print(f"[{module_id}] 上游 {tag} 未自动发布：{message}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001
            failed = True
            print(f"[{module_id}] 检查上游失败：{exc}", file=sys.stderr)
    save_state(state)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
