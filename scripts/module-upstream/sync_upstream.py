#!/usr/bin/env python3
"""检测已绑定开源仓库的新版本与默认分支提交，适配校验后先发布到测试版并通知上传开发者。"""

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
from urllib.parse import quote, unquote, urlparse

import requests

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "module-upload"))
import atomic_index as atomic  # noqa: E402
import publish_module as pub  # noqa: E402
import release_signing  # noqa: E402
import security_utils  # noqa: E402
import sync_review_index as security_scan  # noqa: E402

STABLE_REPO = os.environ.get("PROMOTE_TARGET_REPO", "LuoXiaohei520/chatnotify-modules")
STABLE_BRANCH = os.environ.get("PROMOTE_TARGET_BRANCH", "master")
STABLE_RAW_BASE = os.environ.get(
    "STABLE_RAW_BASE",
    f"https://gitee.com/{STABLE_REPO}/raw/{STABLE_BRANCH}",
).rstrip("/")
BETA_REPO = os.environ.get("BETA_REPO", "LuoXiaohei520/chatnotify-modules-beta")
BETA_BRANCH = os.environ.get("BETA_BRANCH", "master")
BETA_RAW_BASE = os.environ.get(
    "BETA_RAW_BASE",
    f"https://gitee.com/{BETA_REPO}/raw/{BETA_BRANCH}",
).rstrip("/")
GITHUB_REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "LuoXiaohei-520/chatnotify").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
FORCE_ID = os.environ.get("FORCE_ID", "").strip()
STATE_PATH = ROOT / ".github" / "upstream-state.json"
BINDINGS_PATH = ROOT / "scripts" / "module-upstream" / "upstreams.json"


def github_request(method: str, url: str, *, json_body: dict[str, Any] | None = None,
                   params: dict[str, Any] | None = None) -> requests.Response:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "ChatNotify-Upstream-Sync",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return requests.request(method, url, headers=headers, json=json_body, params=params, timeout=45)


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


def fetch_index(raw_base: str, label: str) -> dict[str, dict[str, Any]]:
    response = requests.get(
        f"{raw_base}/modules.json",
        params={"t": int(time.time() * 1000)},
        headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
        timeout=45,
    )
    response.raise_for_status()
    data = response.json()
    modules = data.get("modules") if isinstance(data, dict) else None
    if not isinstance(modules, list):
        raise RuntimeError(f"{label}模块索引格式无效")
    if not release_signing.verify_index(data):
        raise RuntimeError(f"{label}模块索引签名校验失败")
    return {
        str(item.get("id")): item
        for item in modules
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }


def fetch_latest_release(binding: dict[str, Any]) -> dict[str, Any]:
    repo = str(binding["repo"]).strip()
    response = github_request("GET", f"https://api.github.com/repos/{repo}/releases/latest")
    if response.status_code == 200:
        data = response.json()
        if isinstance(data, dict):
            tag = str(data.get("tag_name") or data.get("name") or "").strip()
            if tag:
                assets = []
                for asset in data.get("assets") or []:
                    if isinstance(asset, dict) and asset.get("browser_download_url"):
                        assets.append({
                            "name": str(asset.get("name") or ""),
                            "url": str(asset.get("browser_download_url") or ""),
                        })
                return {
                    "tag": tag,
                    "name": str(data.get("name") or tag),
                    "zipballUrl": str(data.get("zipball_url") or ""),
                    "htmlUrl": str(data.get("html_url") or binding.get("url") or ""),
                    "assets": assets,
                }
    if response.status_code not in (200, 404):
        raise RuntimeError(f"读取 GitHub Release 失败：HTTP {response.status_code}")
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
        "assets": [],
    }


def fetch_head_commit(repo: str) -> dict[str, Any]:
    response = github_request(
        "GET",
        f"https://api.github.com/repos/{repo}/commits",
        params={"per_page": 1},
    )
    if response.status_code != 200:
        raise RuntimeError(f"读取默认分支提交失败：HTTP {response.status_code}")
    data = response.json()
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        return {}
    item = data[0]
    commit = item.get("commit") if isinstance(item.get("commit"), dict) else {}
    message = str(commit.get("message") or "").splitlines()[0]
    author = commit.get("author") if isinstance(commit.get("author"), dict) else {}
    return {
        "sha": str(item.get("sha") or ""),
        "message": message[:160],
        "date": str(author.get("date") or ""),
        "htmlUrl": str(item.get("html_url") or ""),
    }


MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 10000
MAX_ARCHIVE_TOTAL_BYTES = 128 * 1024 * 1024
MAX_ARCHIVE_ENTRY_BYTES = 32 * 1024 * 1024
GITHUB_ARCHIVE_HOSTS = {
    "api.github.com", "codeload.github.com", "github.com",
    "objects.githubusercontent.com", "release-assets.githubusercontent.com",
}


def is_trusted_archive_url(url: str, redirect: bool = False) -> bool:
    try:
        parsed = urlparse(str(url or "").strip())
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.fragment:
        return False
    path = unquote(parsed.path)
    if not host or "\\" in path or ".." in path.split("/") or any(ord(ch) < 32 for ch in path):
        return False
    if host == "api.github.com":
        return bool(re.match(r"^/repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/zipball(?:/|$)", path))
    if host == "codeload.github.com":
        return bool(re.match(
            r"^/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(?:legacy\.(?:zip|tar\.gz)|(?:zip|tar)/(?:refs/)?)",
            path,
        ))
    if host in GITHUB_ARCHIVE_HOSTS:
        return redirect or host == "github.com"
    return False


def safe_extract_archive(data: bytes, destination: Path) -> None:
    destination_real = destination.resolve()
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise RuntimeError("上游源码包不是有效 zip") from exc
    with archive:
        entries = archive.infolist()
        if len(entries) > MAX_ARCHIVE_ENTRIES:
            raise RuntimeError("上游源码包条目数过多")
        total = 0
        for info in entries:
            name = info.filename.replace("\\", "/")
            if not name or name.startswith("/") or ".." in name.split("/"):
                raise RuntimeError("上游源码包包含不安全路径")
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                continue
            target = (destination_real / name).resolve()
            if target != destination_real and not target.is_relative_to(destination_real):
                raise RuntimeError("上游源码包路径越界")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if info.file_size > MAX_ARCHIVE_ENTRY_BYTES:
                raise RuntimeError("上游源码包单个文件过大")
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with archive.open(info) as source, open(target, "wb") as output:
                while True:
                    chunk = source.read(65536)
                    if not chunk:
                        break
                    written += len(chunk)
                    total += len(chunk)
                    if written > MAX_ARCHIVE_ENTRY_BYTES or total > MAX_ARCHIVE_TOTAL_BYTES:
                        raise RuntimeError("上游源码包解压后体积过大")
                    output.write(chunk)


def download_archive(url: str, destination: Path) -> None:
    if not url:
        raise RuntimeError("上游没有源码包地址")
    # 公开源码包不携带任何 GitHub Token；严格限制主机、重定向与体积后安全解压。
    data = pub.download_safe_url(
        url,
        is_trusted_archive_url,
        label="上游源码包",
        timeout=180,
        max_bytes=MAX_ARCHIVE_BYTES,
    )
    safe_extract_archive(data, destination)


ADAPTER_ENV_KEYS = (
    "PATH", "HOME", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE",
    "JAVA_HOME", "KOTLIN_HOME", "KOTLIN_STDLIB", "ANDROID_HOME", "ANDROID_SDK_ROOT",
    "ANDROID_JAR", "AAPT2", "GRADLE_USER_HOME", "USER", "LOGNAME",
)


def adapter_env(extra: dict[str, str]) -> dict[str, str]:
    env = {key: os.environ[key] for key in ADAPTER_ENV_KEYS if key in os.environ}
    env.update(extra)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def ensure_label(name: str, color: str, description: str) -> None:
    encoded = quote(name, safe="")
    response = github_request("GET", f"https://api.github.com/repos/{GITHUB_REPOSITORY}/labels/{encoded}")
    if response.status_code == 404:
        github_request(
            "POST",
            f"https://api.github.com/repos/{GITHUB_REPOSITORY}/labels",
            json_body={"name": name, "color": color, "description": description},
        )


def uploader_mention(binding: dict[str, Any], current: dict[str, Any] | None) -> str:
    login = str(binding.get("uploader") or (current or {}).get("uploader") or "").strip().lstrip("@")
    return f"@{login} " if login else ""


def issue_comment_exists(issue_number: int, body: str) -> bool:
    """同一失败正文只评论一次，避免每次定时扫描重复刷 Issue 评论。"""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "ChatNotify-Upstream-Sync",
        "Authorization": f"Bearer {GITHUB_TOKEN}",
    }
    for page in range(1, 6):
        response = requests.get(
            f"https://api.github.com/repos/{GITHUB_REPOSITORY}/issues/{issue_number}/comments",
            params={"per_page": 100, "page": page},
            headers=headers,
            timeout=45,
        )
        if response.status_code != 200:
            return False
        items = response.json()
        if not isinstance(items, list) or not items:
            return False
        if any(isinstance(item, dict) and str(item.get("body") or "").strip() == body.strip()
               for item in items):
            return True
        if len(items) < 100:
            return False
    return False


def notify_issue(binding: dict[str, Any], title: str, label: str, color: str, description: str, body: str) -> None:
    if not GITHUB_TOKEN:
        print(f"[{binding['id']}] {title}", file=sys.stderr)
        return
    ensure_label(label, color, description)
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
    if existing:
        if issue_comment_exists(int(existing["number"]), body):
            print(f"[{binding['id']}] 相同失败通知已存在，跳过重复评论")
            return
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


def run_adapter(binding: dict[str, Any], release: dict[str, Any], source_url: str,
                source_ref: str, current: dict[str, Any], work: Path) -> dict[str, Any]:
    module_id = str(binding["id"])
    adapter_value = str(binding.get("adapter") or "").strip()
    if not adapter_value:
        raise RuntimeError("尚未配置适配器")
    adapter = ROOT / adapter_value
    if not adapter.is_file():
        raise RuntimeError(f"缺少适配器脚本：{adapter_value}")
    upstream = work / "upstream"
    upstream.mkdir(parents=True, exist_ok=True)
    download_archive(source_url, upstream)
    meta_path = work / "stable-meta.json"
    meta_path.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    output_dir = work / "dist"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_zip = output_dir / f"{module_id}.zip"
    env = adapter_env({
        "UPSTREAM_DIR": str(upstream),
        "UPSTREAM_TAG": source_ref,
        "UPSTREAM_REPO": str(binding.get("repo") or ""),
        "UPSTREAM_ASSETS_JSON": json.dumps(release.get("assets") or [], ensure_ascii=False),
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
        raise RuntimeError(f"新模块 versionCode={meta.get('versionCode')} 未大于当前版本 {current_code}")
    verify = adapter.with_name(adapter.stem + "_verify.py")
    if not verify.is_file():
        raise RuntimeError(f"缺少逐项校验脚本：{verify.relative_to(ROOT)}")
    verify_run = subprocess.run([sys.executable, str(verify)], env=env, cwd=str(ROOT), timeout=1800)
    if verify_run.returncode != 0:
        raise RuntimeError(f"逐项校验未通过（退出码 {verify_run.returncode}）")
    return {"meta": meta, "dex": dex, "changelog": str(meta.get("updateLog") or "")}


def publish_beta(binding: dict[str, Any], release: dict[str, Any], built: dict[str, Any]) -> dict[str, Any]:
    meta = built["meta"]
    dex = built["dex"]
    canonical = pub.build_canonical_package(meta, dex)
    security = security_scan.local_security_scan(
        security_scan.collect_scan_text(canonical), str(meta.get("id") or "")
    )
    if security.get("rejectReasons"):
        raise RuntimeError("安全检测未通过：" + "；".join(str(item) for item in security["rejectReasons"][:4]))
    if os.environ.get("VIRUSTOTAL_API_KEY", "").strip():
        vt = security_scan.virustotal_scan(canonical)
        if str(vt.get("summary") or "").startswith("发现风险"):
            engines = "、".join(vt.get("engines") or [])
            raise RuntimeError("VirusTotal 检测到风险" + (f"（{engines}）" if engines else ""))
    pub.GITEE_REPO = BETA_REPO
    pub.GITEE_BRANCH = BETA_BRANCH
    pub.RAW_BASE = BETA_RAW_BASE
    pub.DOWNLOAD_BASE = f"{BETA_RAW_BASE}/modules"
    # 上游自动同步属于受信任内部发布，用站点管理员身份通过 publish() 的二次鉴权。
    os.environ["ACTOR_ID"] = pub.OWNER_ID
    os.environ["ISSUE_AUTHOR_ID"] = pub.OWNER_ID
    built = dict(built)
    built["meta"] = meta
    built["dex"] = dex
    changelog = built.get("changelog") or f"自动同步上游 {binding['repo']} {release['tag']}"
    try:
        return atomic.publish_with_atomic_index(pub, pub.publish, meta, dex, changelog)
    finally:
        os.environ["ACTOR_ID"] = ""
        os.environ["ISSUE_AUTHOR_ID"] = ""




ADAPTER_RULES = """
### 适配硬规则（永久生效，改代码前必须逐条核对）

1. **能力不能空实现**：适配桥接映射上游 API 到宿主 `PluginContext` 时，禁止保留返回 `false`/空实现的桩。上游调用的每项能力都必须真实转发，例如 FucSuperX 的 `deoptimize(Member)` 必须经 `PluginContext.deoptimize(Executable)` 调到宿主 libxposed `XposedInterface.deoptimize(Executable)`；旧宿主用 `catch (Throwable)` 降级并记日志。宿主新增接口时同步更新 `scripts/module-upload/publish_module.py` 的 `PLUGIN_API_SOURCES` 与适配源码快照的 `api/`，自检必须确认非空实现。
2. **可选最终防线不能致命**：上游新增的 `NativeHeadsUpGuard` 等可选/兜底 Hook 安装失败时，只能降级记日志，禁止抛异常中止主桥接（否则像通知上岛 2.0.10 那样 `SourceBridge.install` 失败，整个模块完全失效）。适配器必须把致命分支改为非致命；校验脚本必须确认降级标记存在且致命文案不存在；上游结构变化匹配不到时必须报错交由人工确认，不能静默放过。
3. **同步前检查清单**：逐项检查新增 API 映射、空实现桩、`throw new IllegalStateException` / fail-closed 路径、主入口 attach 时机、`SharedPreferences` no-op 对新键的影响；验证脚本覆盖这些不变量后再发布测试版。
4. **更新必须重载旧 DEX**：只替换共享 DEX 不会让已运行的作用域进程加载新代码（宿主按 `id@token` 去重）；宿主更新已启用模块后必须终止对应作用域进程（`PluginStore.install` → `killScopes`）。修复包即使上游版本号不变也必须递增 `versionCode`；校验脚本确认最终 DEX 含修复特征且 versionCode 大于线上版本，发布后回读 `modules.json` 校验。用户反馈“更新后全失效”时先查旧 DEX/作用域注入，不要只重复改补丁。
5. **热切换元数据不能丢失**：适配源码快照的 `module.json` 声明 `hotToggle: true` 时，必须用 `_common.preserve_hot_toggle` 把 `hotToggle`/`hotOff` 带入发布包；禁止只沿用正式版索引旧元数据导致字段丢失，否则宿主关闭/开启/删除模块会调用 `killScopes` 自动重启系统界面。FucSuperX、OriginModifier 适配器必须在快照缺少 `hotToggle=true` 时报错；verify 必须确认 `hotToggle=true` 且 DEX 含 `MODULE_EVENT`、`host_enabled` 热切换接收器标记（FucSuperX 还要含 `conf receiver ready`）。
6. **跨进程 Context 必须回退原 Context**：SystemUI 的 `getApplicationContext()` 可能为 null，禁止把空结果保存为桥接 Context 或在未挂接时抑制原生悬浮通知；`origin-notify-island.py` 保留 `attached using raw context`，verify 检查该标记存在且 `listener.getApplicationContext` 不存在。
7. **通知正文不能空覆盖、设置必须实时同步、卡片高度必须跟随正文**：通知上岛必须跳过空 `EXTRA_BIG_TEXT` / 空 `EXTRA_MESSAGES` 项并回退 `EXTRA_TEXT`，否则展开卡片正文空白；`Prefs` 必须监听 `io.github.luoxiaohei_520.chatnotify.MODULE_EVENT` 的 `settings` JSON 并按 `id` 更新快照、通知 listener，`enabled` 同时受 `host_enabled` 约束，`SourceBridge`/`IslandHost` attach 后调用 `Prefs.attach(context)`，否则原生岛常驻等设置不生效。展开卡片必须恢复旧稳定包的 `cardHeight(body)` 与 `onMeasure` 自适应逻辑，不能只按偏矮的 `musicCardHeight()` 固定高度把正文挤出不可见；消息数组按 `time` 取最新一条，空正文或 `"-"` 回退 `EXTRA_TEXT`。`origin-notify-island.py` 必须保留 `patch_body_extraction`、`patch_attach_context`、`patch_host_attach`、`patch_card_layout`；verify 必须检查 `Card height adaptive enabled`、`Notification newest message selected`、`Notification body fallback used`、`Landroid/text/StaticLayout$Builder;`、`io.github.luoxiaohei_520.chatnotify.MODULE_EVENT`、`host_enabled` 与 `notify_resident`，并同步发布 `notify-island-helpers.zip`。
8. **修复默认验收并写入机器人**：每次提交修复后，如果用户没有反驳、也没有反馈仍有问题，就默认该修复已确认有效；必须立即把根因、修复与回归门禁写入 `FIX_LESSONS.md`、`AGENTS.md`、`.github/copilot-instructions.md`、本规则与对应校验脚本，无需等待用户再次明确确认。若用户后续反驳仍有问题，则继续修复并更新对应记录。
9. **快照适配不能只继承旧索引元数据，失败通知不能重复刷屏**：FucSuperX 等快照适配器同步新上游时，必须同步更新 `adapters-src/<id>.zip` 的 `snapshot.json` 与 `module.json`；需要把快照的 `settings`/`pages`/`description` 等描述字段合并进发布元数据（简介保持固定并校验，`hotToggle` 继续由 `preserve_hot_toggle` 带入），否则新上游的页面/设置（如 FucSuperX 4.4.1 的多任务页与 iOS 状态栏选项）不会出现在模块详情页。verify 必须检查新版本新增设置项/页面/选项和关键 Hook 类；`notify_issue` 对相同失败正文去重，避免每次定时扫描重复评论同一 Issue。
10. **热切换必须完整原地生效，不能交半成品**：声明 `hotToggle: true` 的模块，总开关、模块内单应用开关和各设置开关都必须原地热停用、热恢复，禁止杀进程/重启作用域第三方应用冒充立即生效。停用后后台应用切回前台不得卡死：visibility/preDraw 监听器必须返回 `true` 跳过本模块绘制，不能返回 `false` 取消整窗遍历；运行时钩子与适配器必须读实时配置（广播/轮询/`onPostResume` 刷新并推送），不能依赖启动缓存；关闭时还原原生底栏/顶栏/模糊/insets/padding/背景/elevation/alpha 并保留原生视图快照，重开时重建或挂回液态视图；单应用开关关闭要立刻还原并停用对应钩子。verify 必须静态检查这些模式，发布前必须覆盖“总开关关闭后后台应用切回不卡死、重开立即恢复底栏顶栏、单应用开关关闭立即生效”三项；离线编译通过不算验证，未真机验证需明确标注。已发生事故：LiquidTab 3.0.8 关闭总开关后进入后台应用卡死、重开不恢复、单应用开关仍需重启，3.0.9 才补齐。
11. **无 module.json 的 APK 更新/源码更新必须绑定标题目标并补全元数据**：`publish_module.py` 的 `apk_to_package`/`build_source_package` 要标记 `_idDerived`、`_apkWithoutModuleJson`/`_sourceWithoutModuleJson`；`apply_existing_update_metadata` 对标题 `[模块更新] 模块编号` 的推导编号绑定线上目标编号（显式编号不一致仍拒绝），从线上模块包 `module.json` 继承 `settings/scopeNames/preview/hotToggle/pages/minHost/permissions/applyHint`、合并 `scope`，过滤 `hotOff` 里已废弃的 `host_enabled`；版本名变化但 versionCode 不高于线上最大值时自动递增为线上最大 versionCode+1，同名版本重复上传仍拒绝。`verify_source_builder.py` 的 `check_derived_apk_update_metadata` 必须覆盖 GameBlur 1.7 原始 APK 回归。
"""


def issue_body(binding: dict[str, Any], current: dict[str, Any], release: dict[str, Any], reason: str) -> str:
    mention = uploader_mention(binding, current)
    target = "测试版" if current.get("_channel") == "beta" else "正式版"
    return (
        f"{mention}\n\n## 上游更新待适配：{binding['id']}\n\n"
        f"- 上游仓库：{binding.get('url')}\n"
        f"- 检测到的版本：`{release.get('tag')}`（{release.get('name')}）\n"
        f"- 上游页面：{release.get('htmlUrl')}\n"
        f"- 当前{target}版本：{current.get('version')}（{current.get('versionCode')}）\n\n"
        f"### 未自动发布的原因\n\n{reason}\n\n"
        "### 发布门禁\n\n"
        "适配成功并通过版本号、包结构、Hook/设置与旧 DEX 重载自检后，才会先发布到测试版仓库；不会直接覆盖正式版。"
        + ADAPTER_RULES
    )


def branch_issue_body(binding: dict[str, Any], current: dict[str, Any], head: dict[str, Any], reason: str) -> str:
    mention = uploader_mention(binding, current)
    return (
        f"{mention}\n\n## 上游默认分支有新提交：{binding['id']}\n\n"
        f"- 上游仓库：{binding.get('url')}\n"
        f"- 最新提交：`{head.get('sha', '')[:12]}` {head.get('message', '')}\n"
        f"- 提交页面：{head.get('htmlUrl')}\n"
        f"- 当前测试版版本：{current.get('version', '未发布')}（{current.get('versionCode', 0)}）\n\n"
        f"### 处理结果\n\n{reason}\n\n"
        "已记录本次提交；上游发布新版本或适配成功后仍会先发布到测试版。"
        + ADAPTER_RULES
    )


def main() -> int:
    bindings = json.loads(BINDINGS_PATH.read_text(encoding="utf-8")).get("modules") or []
    stable = fetch_index(STABLE_RAW_BASE, "正式版")
    beta = fetch_index(BETA_RAW_BASE, "测试版")
    state = load_state()
    failed = False
    for binding in bindings:
        module_id = str(binding.get("id") or "").strip()
        if not module_id or (module_id not in stable and module_id not in beta):
            continue
        current = dict(beta.get(module_id) or stable.get(module_id) or {})
        current["_channel"] = "beta" if module_id in beta else "stable"
        stable_item = stable.get(module_id)
        if stable_item and int(stable_item.get("versionCode") or 0) > int(current.get("versionCode") or 0):
            current = dict(stable_item)
            current["_channel"] = "stable"
        entry = state.get(module_id) if isinstance(state.get(module_id), dict) else {}
        release_handled = False
        try:
            release = fetch_latest_release(binding)
            tag = str(release.get("tag") or "") if release else ""
            if tag:
                upstream_version = version_number(tag)
                current_version = version_number(str(current.get("version") or ""))
                need_release = FORCE_ID == module_id or (
                    entry.get("syncedTag") != tag
                    and upstream_version != current_version
                    and entry.get("notifiedTag") != tag
                )
                if not need_release:
                    entry.update({
                        "repo": binding.get("repo"), "syncedTag": tag,
                        "notifiedTag": "", "checkedAt": int(time.time()),
                    })
                else:
                    release_handled = True
                    with tempfile.TemporaryDirectory(prefix=f"upstream-{module_id}-") as temp:
                        work = Path(temp)
                        try:
                            built = run_adapter(binding, release, release.get("zipballUrl", ""), tag, current, work)
                            result = publish_beta(binding, release, built)
                            entry.update({
                                "repo": binding.get("repo"), "syncedTag": tag,
                                "notifiedTag": "", "betaVersionCode": result.get("versionCode"),
                                "checkedAt": int(time.time()),
                            })
                            print(f"[{module_id}] 已自动适配并发布测试版 {result.get('version')}（{result.get('versionCode')}）")
                        except Exception as exc:  # noqa: BLE001 - 记录所有适配失败并阻止发布
                            failed = True
                            message = security_utils.safe_exception_text(exc)
                            title = f"[上游更新待适配] {module_id} {tag}"
                            notify_issue(binding, title, "上游更新", "1D76DB", "开源上游仓库发布新版本，等待适配与校验",
                                         issue_body(binding, current, release, message))
                            entry.update({
                                "repo": binding.get("repo"), "syncedTag": entry.get("syncedTag", ""),
                                "notifiedTag": tag, "checkedAt": int(time.time()),
                            })
                            print(f"[{module_id}] 上游 {tag} 未自动发布：{message}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001
            failed = True
            print(f"[{module_id}] 检查上游版本失败：{security_utils.safe_exception_text(exc)}", file=sys.stderr)

        try:
            head = fetch_head_commit(str(binding["repo"]))
            sha = str(head.get("sha") or "")
            old_sha = str(entry.get("headSha") or "")
            entry["headSha"] = sha
            entry["headMessage"] = head.get("message", "")
            entry["headDate"] = head.get("date", "")
            entry["checkedAt"] = int(time.time())
            if sha and old_sha and sha != old_sha and not release_handled:
                with tempfile.TemporaryDirectory(prefix=f"upstream-head-{module_id}-") as temp:
                    work = Path(temp)
                    branch_release = {
                        "tag": f"branch-{sha[:7]}", "name": head.get("message", ""),
                        "htmlUrl": head.get("htmlUrl", ""), "assets": [],
                    }
                    try:
                        built = run_adapter(binding, branch_release,
                                            f"https://api.github.com/repos/{binding['repo']}/zipball/{sha}",
                                            f"branch-{sha[:7]}", current, work)
                        result = publish_beta(binding, branch_release, built)
                        entry["headSyncedSha"] = sha
                        print(f"[{module_id}] 默认分支 {sha[:7]} 已适配并发布测试版 {result.get('version')}")
                    except Exception as exc:  # noqa: BLE001
                        title = f"[上游分支更新] {module_id} {sha[:7]}"
                        notify_issue(binding, title, "上游更新", "1D76DB", "开源上游仓库默认分支有新提交",
                                     branch_issue_body(binding, current, head, security_utils.safe_exception_text(exc)))
                        print(f"[{module_id}] 默认分支 {sha[:7]} 未自动发布：{security_utils.safe_exception_text(exc)}", file=sys.stderr)
            elif FORCE_ID == module_id and sha and not old_sha:
                print(f"[{module_id}] 已记录默认分支提交 {sha[:7]}")
        except Exception as exc:  # noqa: BLE001
            print(f"[{module_id}] 检查默认分支提交失败：{security_utils.safe_exception_text(exc)}", file=sys.stderr)
        state[module_id] = entry
    save_state(state)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
