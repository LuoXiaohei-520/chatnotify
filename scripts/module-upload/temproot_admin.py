#!/usr/bin/env python3
"""临时 Root 方案管理员操作：修改方案信息、降级、下架（仅管理员账号可用）。"""

from __future__ import annotations

import copy
import atexit
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

import release_signing
import security_utils

OWNER_LOGIN = "LuoXiaohei-520"
OWNER_ID = "364814996"
GITEE_REPO = os.environ.get("GITEE_TEMPROOT_REPO", "LuoXiaohei520/chatnotify-temproot-repo").strip()
GITEE_TOKEN = os.environ.get("GITEE_TOKEN", "").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
GITHUB_REPO = os.environ.get("GITHUB_REPOSITORY", "LuoXiaohei-520/chatnotify").strip()
ISSUE_NUMBER = os.environ.get("ISSUE_NUMBER", "").strip()
ISSUE_TITLE = os.environ.get("ISSUE_TITLE", "").strip()
ISSUE_AUTHOR = os.environ.get("ISSUE_AUTHOR", "").strip()
ISSUE_AUTHOR_ID = os.environ.get("ISSUE_AUTHOR_ID", "").strip()
ACTOR = os.environ.get("ACTOR", "").strip()
ACTOR_ID = os.environ.get("ACTOR_ID", "").strip()
ISSUE_BODY = os.environ.get("ISSUE_BODY", "").replace("\r\n", "\n")
MODE_RE = {
    "edit": re.compile(r"^\[方案修改\]\s*([a-z0-9][a-z0-9._-]{0,63})\s*$"),
    "downgrade": re.compile(r"^\[方案降级\]\s*([a-z0-9][a-z0-9._-]{0,63})\s*$"),
    "unlist": re.compile(r"^\[方案下架\]\s*([a-z0-9][a-z0-9._-]{0,63})\s*$"),
}
MODE_PREFIXES = {"edit": "[方案修改]", "downgrade": "[方案降级]", "unlist": "[方案下架]"}
MODE_LABELS = {"edit": "修改", "downgrade": "降级", "unlist": "下架"}
MAX_AUTHOR_LINKS = 5
MAX_OPEN_SOURCE = 10
MAX_PAYLOAD_BYTES = 16 * 1024 * 1024


class AdminError(Exception):
    pass


def clean_text(value: str, limit: int) -> str:
    return value.replace("\r", "").strip()[:limit]


def section(body: str, name: str) -> str | None:
    pattern = re.compile(
        r"(?m)^###[ \t]*" + re.escape(name) + r"[ \t]*\n([\s\S]*?)(?=\n###[ \t]|\Z)"
    )
    match = pattern.search(body.replace("\r\n", "\n").replace("\r", "\n"))
    if not match:
        return None
    value = match.group(1).strip()
    return "" if value == "_No response_" else value


def http_url(value: str) -> str | None:
    value = value.strip()
    return value if value.startswith(("http://", "https://")) else None


def parse_open_source(text: str) -> list[dict[str, str]]:
    links: list[dict[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) < 2:
            raise AdminError("开源项目声明格式错误，应为：名称 | 链接 | 备注")
        name = parts[0][:80]
        url = http_url(parts[1])
        if not name or not url:
            raise AdminError("开源项目声明缺少名称或链接无效")
        note = (parts[2] if len(parts) > 2 else "")[:160]
        links.append({"name": name, "url": url[:300], "note": note})
        if len(links) > MAX_OPEN_SOURCE:
            raise AdminError("开源项目声明超过 10 条")
    return links


def github_request(method: str, path: str, payload: dict[str, Any] | None = None) -> requests.Response | None:
    if not GITHUB_TOKEN or not GITHUB_REPO:
        return None
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    return requests.request(
        method,
        f"https://api.github.com/repos/{GITHUB_REPO}/{path.lstrip('/')}",
        headers=headers,
        json=payload,
        timeout=30,
    )


def github_user_request(login: str) -> requests.Response:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ChatNotify-TempRoot-Admin",
    }
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return requests.get(f"https://api.github.com/users/{login}", headers=headers, timeout=30)


def resolve_open_source_developers(entries: Any) -> list[dict[str, str]]:
    owners: list[str] = []
    for item in entries if isinstance(entries, list) else []:
        url = str(item.get("url") or "") if isinstance(item, dict) else ""
        parsed = urlparse(url)
        parts = [part for part in parsed.path.split("/") if part]
        owner = parts[0] if parsed.netloc.lower() in ("github.com", "www.github.com") and len(parts) >= 2 else ""
        if owner and re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", owner) and owner.lower() not in {o.lower() for o in owners}:
            owners.append(owner)
    developers: list[dict[str, str]] = []
    seen: set[str] = set()
    for owner in owners[:10]:
        response = github_user_request(owner)
        if response.status_code != 200:
            raise AdminError(f"无法解析 GitHub 开发者 @{owner}（HTTP {response.status_code}）")
        data = response.json()
        uid = str(data.get("id") or "").strip()
        if not uid.isdigit():
            raise AdminError(f"GitHub 开发者 @{owner} 缺少数字 ID")
        if uid in seen:
            continue
        seen.add(uid)
        developers.append({"id": uid, "login": str(data.get("login") or owner).strip()})
    return developers


def github_comment(body: str) -> None:
    if ISSUE_NUMBER:
        github_request("POST", f"issues/{ISSUE_NUMBER}/comments", {"body": body})


def github_close(reason: str = "completed") -> None:
    if ISSUE_NUMBER:
        github_request("PATCH", f"issues/{ISSUE_NUMBER}", {"state": "closed", "state_reason": reason})


def parse_title(title: str) -> tuple[str, str]:
    for mode, prefix in MODE_PREFIXES.items():
        if title.startswith(prefix):
            match = MODE_RE[mode].fullmatch(title)
            if not match:
                raise AdminError("标题格式不正确，请使用「" + prefix + " 方案标识」")
            return mode, match.group(1)
    raise AdminError("无法识别管理操作标题")


def require_admin(mode: str) -> None:
    author_id = ISSUE_AUTHOR_ID if ISSUE_AUTHOR_ID.isdigit() else ""
    actor_id = ACTOR_ID if ACTOR_ID.isdigit() else ""
    if not author_id or not actor_id or author_id != OWNER_ID or actor_id != OWNER_ID:
        raise AdminError(
            f"仅管理员账号 @{OWNER_LOGIN} 可以{MODE_LABELS[mode]}临时 Root 方案"
            f"（当前提交账号：@{ISSUE_AUTHOR or ACTOR or '未知'}，需要 Issue 作者和操作者均为管理员本人）"
        )


def sanitize(text: str, token: str) -> str:
    if token:
        text = text.replace(token, "***")
    return text


_ASKPASS_PATH: str | None = None
_ASKPASS_DIR: str | None = None


def git_askpass_path() -> str:
    global _ASKPASS_PATH, _ASKPASS_DIR
    if _ASKPASS_PATH is None:
        _ASKPASS_DIR = tempfile.mkdtemp(prefix="temproot-git-askpass-")
        os.chmod(_ASKPASS_DIR, 0o700)
        path = os.path.join(_ASKPASS_DIR, "askpass.sh")
        Path(path).write_text(
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            "  *sername*) printf '%s\\n' 'oauth2' ;;\n"
            "  *) printf '%s\\n' \"$GIT_ASKPASS_TOKEN\" ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        os.chmod(path, 0o700)
        _ASKPASS_PATH = path
        atexit.register(shutil.rmtree, _ASKPASS_DIR, True)
    return _ASKPASS_PATH


def git_run(args: list[str], cwd: str, token: str, binary: bool = False) -> bytes | str:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": git_askpass_path(),
        "GIT_ASKPASS_TOKEN": token,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, timeout=180, env=env)
    if result.returncode != 0:
        text = (result.stderr or result.stdout or b"").decode("utf-8", "replace")
        raise AdminError(f"git {args[0]} 失败：{sanitize(text.strip(), token)[:500]}")
    return result.stdout if binary else result.stdout.decode("utf-8", "replace")


def clone_repo(token: str, *, full: bool = False) -> tuple[str, str]:
    if not GITEE_TOKEN:
        raise AdminError("服务端未配置 GITEE_TOKEN，无法管理临时 Root 方案")
    tmp = tempfile.mkdtemp(prefix="temproot-admin-")
    clone_url = f"https://gitee.com/{GITEE_REPO}.git"
    args = ["clone"] + ([] if full else ["--depth", "1"]) + [clone_url, tmp]
    git_run(args, "/", token)
    return tmp, clone_url


def read_index(tmp: str) -> dict[str, Any]:
    path = Path(tmp) / "schemes.json"
    if not path.is_file():
        raise AdminError("方案仓库缺少 schemes.json")
    try:
        index = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise AdminError(f"schemes.json 解析失败：{exc}") from exc
    if not isinstance(index, dict) or not isinstance(index.get("schemes"), list):
        raise AdminError("schemes.json 结构无效")
    if not release_signing.verify_index(index):
        raise AdminError("schemes.json 签名校验失败，已拒绝读写")
    for item in index["schemes"]:
        if not isinstance(item, dict) or not release_signing.verify_scheme_entry(item):
            raise AdminError("schemes.json 中存在未通过签名校验的方案条目")
    return index


def write_index(tmp: str, index: dict[str, Any]) -> None:
    index["updatedAt"] = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 8 * 3600))
    for item in index.get("schemes", []):
        if isinstance(item, dict):
            release_signing.sign_scheme_entry(item)
    release_signing.sign_index(index)
    (Path(tmp) / "schemes.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def commit_and_push(tmp: str, clone_url: str, token: str, message: str, paths: list[str]) -> None:
    git_run(["config", "user.name", "ChatNotify Admin Bot"], tmp, token)
    git_run(["config", "user.email", "bot@users.noreply.github.com"], tmp, token)
    git_run(["add", *paths], tmp, token)
    git_run(["commit", "-m", message], tmp, token)
    try:
        git_run(["push", clone_url, "HEAD:master"], tmp, token)
    except AdminError:
        git_run(["pull", "--rebase", clone_url, "master"], tmp, token)
        git_run(["push", clone_url, "HEAD:master"], tmp, token)


def fetch_raw_index() -> dict[str, Any] | None:
    try:
        response = requests.get(
            f"https://gitee.com/{GITEE_REPO}/raw/master/schemes.json",
            params={"t": time.time_ns()},
            timeout=30,
            headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
        )
        if response.status_code == 200:
            data = response.json()
            if isinstance(data, dict):
                return data
    except Exception:  # noqa: BLE001
        pass
    return None


def find_scheme(index: dict[str, Any], scheme_id: str) -> dict[str, Any] | None:
    return next(
        (item for item in index.get("schemes", []) if isinstance(item, dict) and item.get("id") == scheme_id),
        None,
    )


def payload_filename(entry: dict[str, Any]) -> str:
    raw = urlparse(str(entry.get("payloadUrl") or "").strip())
    filename = raw.path.rsplit("/", 1)[-1]
    if (
        not filename
        or filename in (".", "..")
        or "/" in filename
        or "\\" in filename
        or any(ch in filename for ch in "\x00\r\n")
    ):
        raise AdminError("方案载荷地址无效")
    return filename


def kernels_of(entry: dict[str, Any]) -> list[str]:
    raw = entry.get("kernels")
    if isinstance(raw, list):
        kernels = [str(k).strip() for k in raw if str(k).strip()]
        if kernels:
            return kernels
    return [line.strip() for line in str(entry.get("kernel") or "").splitlines() if line.strip()]


def list_index_commits(tmp: str, token: str) -> list[str]:
    output = git_run(["log", "--format=%H", "--", "schemes.json"], tmp, token)
    commits = [line.strip() for line in str(output).splitlines() if line.strip()]
    if not commits:
        raise AdminError("方案仓库没有历史记录")
    return commits


def historical_index(tmp: str, sha: str, token: str) -> dict[str, Any] | None:
    try:
        raw = git_run(["show", f"{sha}:schemes.json"], tmp, token)
        data = json.loads(str(raw))
    except Exception:  # noqa: BLE001
        return None
    return data if isinstance(data, dict) else None


def verify_payload_bytes(entry: dict[str, Any], data: bytes) -> None:
    expected = str(entry.get("payloadSha256") or "").strip().lower()
    if not expected or hashlib.sha256(data).hexdigest() != expected:
        raise AdminError("方案载荷 SHA-256 与索引不一致")
    size = entry.get("payloadSize")
    if isinstance(size, int) and len(data) != size:
        raise AdminError("方案载荷大小与索引不一致")


MAX_MAINTAINERS = 20
LOGIN_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")


def resolve_maintainers(text: str) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        login = ""
        if "|" in line:
            login_part, id_part = [part.strip() for part in line.split("|", 1)]
            uid = id_part.lstrip("@").strip()
            login = login_part.lstrip("@").strip()
            if not uid.isdigit() or not 0 < len(uid) <= 20:
                raise AdminError("维护者「用户名 | 数字ID」格式错误：数字ID 必须是纯数字")
            if login and not LOGIN_RE.fullmatch(login):
                raise AdminError("维护者用户名格式无效")
        else:
            token = line.lstrip("@").strip()
            if token.isdigit():
                uid = token
                if not 0 < len(uid) <= 20:
                    raise AdminError("维护者数字ID 长度超出范围")
            else:
                if not LOGIN_RE.fullmatch(token):
                    raise AdminError("维护者 GitHub 用户名格式无效")
                response = github_user_request(token)
                if response.status_code != 200:
                    raise AdminError(f"无法解析 GitHub 账号 @{token}（HTTP {response.status_code}），请填写「用户名 | 数字ID」")
                data = response.json()
                uid = str(data.get("id") or "").strip()
                login = str(data.get("login") or "").strip()
                if not uid.isdigit():
                    raise AdminError(f"GitHub 账号 @{token} 缺少数字ID")
        if uid in seen:
            continue
        seen.add(uid)
        entries.append({"id": uid, "login": login} if login else {"id": uid})
        if len(entries) > MAX_MAINTAINERS:
            raise AdminError(f"维护者最多 {MAX_MAINTAINERS} 个")
    return entries


def apply_edit_fields(current: dict[str, Any], body: str, scheme_id: str) -> tuple[dict[str, Any], list[str]]:
    meta = copy.deepcopy(current)
    changed: list[str] = []

    raw_id = section(body, "方案标识")
    if raw_id is not None and raw_id.strip() and raw_id.strip() != scheme_id:
        raise AdminError("「方案标识」与修改标题不一致，请勿修改该字段")

    def apply_text(heading: str, key: str, limit: int, *, required: bool = False) -> None:
        raw = section(body, heading)
        if raw is None:
            return
        value = clean_text(raw, limit)
        if required and not value:
            raise AdminError(f"「{heading}」不能为空")
        if len(raw.strip()) > limit:
            raise AdminError(f"「{heading}」最多填 {limit} 个字")
        old = str(current.get(key) or "")
        if value == old:
            return
        if value or required:
            meta[key] = value
        else:
            meta.pop(key, None)
        changed.append(heading)

    apply_text("方案名称", "name", 80, required=True)
    apply_text("方案简介", "summary", 300)
    apply_text("方案说明", "description", 4000)
    apply_text("开发者", "developer", 80)
    apply_text("适用设备", "device", 120)
    kernel_text = section(body, "支持的内核")
    if kernel_text is not None:
        kernels: list[str] = []
        for raw in kernel_text.replace("\r", "").splitlines():
            line = raw.strip()
            if line and line not in kernels:
                kernels.append(line)
        if not kernels:
            raise AdminError("「支持的内核」不能为空")
        if len(kernels) > 8:
            raise AdminError("「支持的内核」最多 8 个")
        if any(len(kernel) > 160 for kernel in kernels):
            raise AdminError("「支持的内核」单个版本最多 160 个字")
        old_kernels = kernels_of(current)
        if kernels != old_kernels:
            existing_payloads = current.get("payloads") if isinstance(current.get("payloads"), list) else []
            if existing_payloads:
                by_kernel = {str(p.get("kernel") or "").strip(): p for p in existing_payloads if isinstance(p, dict)}
                missing = [kernel for kernel in kernels if kernel not in by_kernel]
                if missing:
                    raise AdminError("以下内核缺少对应载荷，不能只改内核列表：" + "、".join(missing))
                selected = [copy.deepcopy(by_kernel[kernel]) for kernel in kernels]
                primary = selected[0]
                meta["kernels"] = kernels
                meta["payloads"] = selected
                meta["kernel"] = kernels[0]
                meta["payloadUrl"] = primary.get("url")
                meta["payloadSize"] = primary.get("size")
                meta["payloadSha256"] = primary.get("sha256")
            else:
                if len(kernels) > 1:
                    raise AdminError("多内核方案缺少对应载荷，不能通过修改表单新增内核")
                meta["kernel"] = kernels[0]
                meta.pop("kernels", None)
                meta.pop("payloads", None)
            changed.append("支持的内核")
    apply_text("风险提示", "warning", 160)
    apply_text("更新日志", "updateLog", 4000)

    links_text = section(body, "开发者关注链接")
    if links_text is not None:
        links: list[str] = []
        for raw in re.split(r"\s+", links_text.strip()):
            if not raw:
                continue
            url = http_url(raw)
            if not url:
                raise AdminError("开发者关注链接必须是 http/https 链接")
            if len(url) > 300:
                raise AdminError("开发者关注链接过长")
            if url not in links:
                links.append(url)
        if len(links) > MAX_AUTHOR_LINKS:
            raise AdminError("开发者关注链接最多 5 个")
        old_links = [str(link).strip() for link in (current.get("authorLinks") or []) if str(link).strip()]
        if links != old_links:
            meta["authorLinks"] = links
            changed.append("开发者关注链接")

    declaration_text = section(body, "开源项目声明")
    if declaration_text is not None:
        declarations = parse_open_source(declaration_text)
        old_declarations = current.get("openSource") if isinstance(current.get("openSource"), list) else []
        if declarations != old_declarations:
            meta["openSource"] = declarations
            developers = resolve_open_source_developers(declarations)
            if developers:
                meta["developers"] = developers
            else:
                meta.pop("developers", None)
            changed.append("开源项目声明")

    maintainers_text = section(body, "维护者 GitHub 账号")
    if maintainers_text is not None:
        maintainers = resolve_maintainers(maintainers_text)
        old_maintainers = current.get("maintainers") if isinstance(current.get("maintainers"), list) else []
        if maintainers != old_maintainers:
            if maintainers:
                meta["maintainers"] = maintainers
            else:
                meta.pop("maintainers", None)
            changed.append("维护者 GitHub 账号")

    if not changed:
        raise AdminError("没有填写需要修改的方案信息")
    return meta, changed


def do_edit(scheme_id: str, token: str) -> str:
    tmp, clone_url = clone_repo(token)
    try:
        index = read_index(tmp)
        current = find_scheme(index, scheme_id)
        if current is None:
            raise AdminError(f"方案仓库中没有方案 {scheme_id}")
        meta, changed = apply_edit_fields(current, ISSUE_BODY, scheme_id)
        entry = {key: value for key, value in meta.items() if value not in (None, "", []) or key in current}
        if not entry.get("openSource"):
            entry.pop("openSource", None)
        if "warning" in entry and not str(entry.get("warning") or "").strip():
            entry.pop("warning", None)
        index["schemes"] = [entry if item is current else item for item in index.get("schemes", [])]
        write_index(tmp, index)
        message = f"管理员修改临时Root方案 {scheme_id} 信息：{'、'.join(changed)}"
        commit_and_push(tmp, clone_url, token, message, ["schemes.json"])
        verified = False
        for _ in range(8):
            online = fetch_raw_index()
            found = find_scheme(online or {}, scheme_id)
            if (
                found is not None
                and release_signing.verify_index(online or {})
                and release_signing.verify_scheme_entry(found)
                and all(found.get(key) == entry.get(key) for key in set(entry) | set(found))
            ):
                verified = True
                break
            time.sleep(2)
        if not verified:
            raise AdminError("修改后回读 schemes.json 校验失败")
        return "\n".join([
            "## 临时 Root 方案信息修改成功",
            "",
            f"- 方案：{entry.get('name')}（`{scheme_id}`）",
            f"- 修改内容：{'、'.join(changed)}",
            "",
            "已同步到临时 Root 方案仓库并回读线上索引校验通过，回到 App 方案仓库刷新即可看到。",
        ])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def parse_target_code(body: str) -> int | None:
    raw = section(body, "目标版本代码")
    if raw is None:
        return None
    text = clean_text(raw, 80)
    if not text or text == "_No response_":
        return None
    match = re.fullmatch(r"(?:(?:versionCode|版本代码)\s*[=:：]?\s*)?[vV]?(\d+)", text)
    if not match:
        raise AdminError("「目标版本代码」只能填写正整数；留空则自动降级到上一个版本")
    code = int(match.group(1))
    if code <= 0:
        raise AdminError("「目标版本代码」必须是正整数")
    return code


def historical_payload(tmp: str, commit: str, filename: str, token: str) -> bytes | None:
    try:
        return git_run(["show", f"{commit}:payloads/{filename}"], tmp, token, binary=True)
    except AdminError:
        return None


def do_downgrade(scheme_id: str, token: str) -> str:
    target_code = parse_target_code(ISSUE_BODY)
    tmp, clone_url = clone_repo(token, full=True)
    try:
        index = read_index(tmp)
        current = find_scheme(index, scheme_id)
        if current is None:
            raise AdminError(f"方案仓库中没有方案 {scheme_id}")
        current_code = current.get("versionCode")
        if not isinstance(current_code, int):
            raise AdminError("线上方案缺少有效的 versionCode，无法降级")
        if target_code is not None and target_code >= current_code:
            raise AdminError(
                f"目标版本 versionCode={target_code} 不低于当前版本 versionCode={current_code}，不能降级"
            )
        available: set[int] = set()
        chosen: tuple[int, dict[str, Any], bytes, str] | None = None
        for sha in list_index_commits(tmp, token):
            hist = historical_index(tmp, sha, token)
            entry = find_scheme(hist or {}, scheme_id)
            if entry is None:
                continue
            code = entry.get("versionCode")
            if not isinstance(code, int) or code <= 0 or code >= current_code:
                continue
            if target_code is not None and code != target_code:
                available.add(code)
                continue
            filename = payload_filename(entry)
            payload_path = Path(tmp) / "payloads" / filename
            data: bytes | None = None
            if payload_path.is_file():
                candidate = payload_path.read_bytes()
                if len(candidate) <= MAX_PAYLOAD_BYTES:
                    try:
                        verify_payload_bytes(entry, candidate)
                        data = candidate
                    except AdminError:
                        data = None
            if data is None:
                historical = historical_payload(tmp, sha, filename, token)
                if historical is not None and len(historical) <= MAX_PAYLOAD_BYTES:
                    try:
                        verify_payload_bytes(entry, historical)
                        data = historical
                    except AdminError:
                        data = None
            if data is None:
                continue
            available.add(code)
            chosen = (code, entry, data, sha)
            break
        if chosen is None:
            if target_code is not None:
                codes = "、".join(str(code) for code in sorted(available, reverse=True)) or "无"
                raise AdminError(
                    f"未找到 versionCode={target_code} 的历史版本；当前版本 versionCode={current_code}，"
                    f"可降级历史版本：{codes}"
                )
            raise AdminError(f"没有找到低于当前版本 versionCode={current_code} 的可降级历史版本")
        code, historical_entry, payload_data, commit = chosen
        restored = copy.deepcopy(historical_entry)
        for identity_key in ("uploader", "uploaderId", "maintainers", "developers"):
            if identity_key in current:
                restored[identity_key] = copy.deepcopy(current[identity_key])
            else:
                restored.pop(identity_key, None)
        filename = payload_filename(restored)
        payload_path = Path(tmp) / "payloads" / filename
        payload_path.parent.mkdir(exist_ok=True)
        staged_paths = ["schemes.json"]
        if not payload_path.is_file() or payload_path.read_bytes() != payload_data:
            payload_path.write_bytes(payload_data)
            staged_paths.append(f"payloads/{filename}")
        index["schemes"] = [restored if item is current else item for item in index.get("schemes", [])]
        write_index(tmp, index)
        message = f"管理员降级临时Root方案 {scheme_id} 到 {restored.get('version') or code} ({code})"
        commit_and_push(tmp, clone_url, token, message, staged_paths)
        verified = False
        for _ in range(8):
            online = fetch_raw_index()
            found = find_scheme(online or {}, scheme_id)
            if (
                found is not None
                and release_signing.verify_index(online or {})
                and release_signing.verify_scheme_entry(found)
                and found.get("versionCode") == code
                and str(found.get("payloadSha256") or "").lower() == str(restored.get("payloadSha256") or "").lower()
            ):
                try:
                    response = requests.get(
                        str(found.get("payloadUrl")),
                        params={"t": time.time_ns()},
                        timeout=60,
                        headers={"Cache-Control": "no-cache"},
                    )
                    if response.status_code == 200:
                        verify_payload_bytes(found, response.content)
                        verified = True
                        break
                except Exception:  # noqa: BLE001
                    pass
            time.sleep(2)
        if not verified:
            raise AdminError("降级后回读 schemes.json 与方案载荷校验失败")
        return "\n".join([
            "## 临时 Root 方案已降级",
            "",
            f"- 方案：{restored.get('name') or scheme_id}（`{scheme_id}`）",
            f"- 原版本：{current.get('version') or '?'}（{current_code}）",
            f"- 降级到：{restored.get('version') or '?'}（{code}）",
            f"- 历史提交：`{commit[:8]}`",
            f"- 操作账号：@{ISSUE_AUTHOR}",
            "",
            "已恢复历史版本的方案索引与方案载荷，并回读线上索引和载荷校验通过。"
            "回到 App 打开该方案详情页点击「使用该提权方案」即可重新下载旧版本。",
        ])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def do_unlist(scheme_id: str, token: str) -> str:
    tmp, clone_url = clone_repo(token, full=True)
    try:
        index = read_index(tmp)
        current = find_scheme(index, scheme_id)
        if current is None:
            raise AdminError(f"方案仓库中没有方案 {scheme_id}")
        def payload_filenames(entry: dict[str, Any]) -> set[str]:
            names: set[str] = set()
            if entry.get("payloadUrl"):
                names.add(payload_filename(entry))
            for variant in entry.get("payloads") or []:
                if isinstance(variant, dict) and variant.get("url"):
                    names.add(payload_filename({"payloadUrl": variant["url"]}))
            return names

        protected: set[str] = set()
        for item in index.get("schemes", []):
            if isinstance(item, dict) and item.get("id") != scheme_id:
                try:
                    protected |= payload_filenames(item)
                except AdminError:
                    continue
        own_files: set[str] = set()
        own_files |= payload_filenames(current)
        for sha in list_index_commits(tmp, token):
            hist = historical_index(tmp, sha, token)
            entry = find_scheme(hist or {}, scheme_id)
            if entry:
                try:
                    own_files |= payload_filenames(entry)
                except AdminError:
                    continue
        index["schemes"] = [item for item in index.get("schemes", []) if item is not current]
        write_index(tmp, index)
        staged = ["schemes.json"]
        payload_dir = Path(tmp) / "payloads"
        for filename in sorted(own_files - protected):
            path = payload_dir / filename
            if path.is_file():
                path.unlink()
                staged.append(f"payloads/{filename}")
        message = f"管理员下架临时Root方案 {scheme_id}"
        commit_and_push(tmp, clone_url, token, message, staged)
        verified = False
        for _ in range(8):
            online = fetch_raw_index()
            if online is not None and release_signing.verify_index(online) and find_scheme(online, scheme_id) is None:
                verified = True
                break
            time.sleep(2)
        if not verified:
            raise AdminError("下架后回读线上索引仍存在该方案")
        return "\n".join([
            "## 临时 Root 方案已下架",
            "",
            f"- 方案：{current.get('name') or scheme_id}（`{scheme_id}`）",
            f"- 版本：{current.get('version') or '?'}（{current.get('versionCode') or '?'}）",
            f"- 操作账号：@{ISSUE_AUTHOR}",
            "",
            "已从临时 Root 方案仓库移除方案索引和对应载荷文件，并回读线上索引确认下架。",
        ])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    mode = next((key for key, prefix in MODE_PREFIXES.items() if ISSUE_TITLE.startswith(prefix)), "")
    try:
        mode, scheme_id = parse_title(ISSUE_TITLE)
        require_admin(mode)
        if mode == "edit":
            comment = do_edit(scheme_id, GITEE_TOKEN)
        elif mode == "downgrade":
            comment = do_downgrade(scheme_id, GITEE_TOKEN)
        else:
            comment = do_unlist(scheme_id, GITEE_TOKEN)
        github_comment(comment)
        github_close("completed")
        print(json.dumps({"ok": True, "mode": mode, "schemeId": scheme_id}, ensure_ascii=False))
        return 0
    except AdminError as exc:
        label = MODE_LABELS.get(mode) or "管理"
        github_comment(f"## 临时 Root 方案{label}失败\n\n{security_utils.safe_exception_text(exc)}\n\n修正后可编辑本 Issue 重新触发。")
        print(f"temproot admin failed: {security_utils.safe_exception_text(exc)}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - workflow must report a clean status to the issue
        label = MODE_LABELS.get(mode) or "管理"
        github_comment(f"## 临时 Root 方案{label}失败\n\n处理时出现异常：{security_utils.safe_exception_text(exc)}")
        print(f"temproot admin failed: {security_utils.safe_exception_text(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
