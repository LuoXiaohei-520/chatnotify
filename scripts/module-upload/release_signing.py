#!/usr/bin/env python3
"""离线 Ed25519 签名 / 验签，用于扩展模块与临时 Root 方案清单和载荷。"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from typing import Any

KEY_ID = "cnrel1"
PUBLIC_KEY_B64 = "wBF5HLYQVuQtZKkt6itSgMCYeO8Z1oPS0cP0a94u6kg="
_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_I = pow(2, (_P - 1) // 4, _P)
_BY = (4 * pow(5, _P - 2, _P)) % _P


def _inv(x: int) -> int:
    return pow(x, _P - 2, _P)


def _add(p: tuple[int, int, int, int], q: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = t1 * 2 * _D * t2 % _P
    d = z1 * 2 * z2 % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return e * f % _P, g * h % _P, f * g % _P, e * h % _P


def _dbl(p: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    x, y, z, t = p
    a = x * x % _P
    b = y * y % _P
    c = 2 * z * z % _P
    h = (a + b) % _P
    e = (h - (x + y) * (x + y)) % _P
    g = (a - b) % _P
    f = (c + g) % _P
    return e * f % _P, g * h % _P, f * g % _P, e * h % _P


def _mul(s: int, p: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    r = (0, 1, 1, 0)
    a = p
    while s > 0:
        if s & 1:
            r = _add(r, a)
        a = _dbl(a)
        s >>= 1
    return r


def _decode(raw: bytes) -> tuple[int, int, int, int] | None:
    if len(raw) != 32:
        return None
    sign = (raw[31] >> 7) & 1
    y = int.from_bytes(raw[:31] + bytes([raw[31] & 0x7F]), "little")
    if y >= _P:
        return None
    y2 = y * y % _P
    x2 = (y2 - 1) * _inv(_D * y2 + 1) % _P
    x = pow(x2, (_P + 3) // 8, _P)
    if x * x % _P != x2:
        x = x * _I % _P
    if x * x % _P != x2:
        return None
    if x == 0 and sign:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x, y, 1, x * y % _P


def _encode(point: tuple[int, int, int, int]) -> bytes:
    x, y, z, _ = point
    zi = _inv(z)
    x = x * zi % _P
    y = y * zi % _P
    out = bytearray(y.to_bytes(32, "little"))
    out[31] |= (x & 1) << 7
    return bytes(out)


def _base() -> tuple[int, int, int, int]:
    point = _decode(_BY.to_bytes(32, "little"))
    if point is None:
        raise RuntimeError("Ed25519 base point invalid")
    return point


_B = _base()


def _seed_from_text(raw: str) -> bytes:
    text = raw.strip()
    if text.startswith("seed_hex="):
        text = text.split("=", 1)[1].strip()
    try:
        if len(text) == 64:
            seed = bytes.fromhex(text)
        else:
            seed = base64.b64decode(text + "=" * (-len(text) % 4), validate=True)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("签名密钥格式无效") from exc
    if len(seed) != 32:
        raise RuntimeError("签名密钥长度必须为 32 字节")
    return seed


def _key_material() -> tuple[int, bytes, bytes]:
    raw = os.environ.get("MODULE_SIGNING_KEY", "").strip()
    if not raw:
        path = os.environ.get("MODULE_SIGNING_KEY_FILE", "").strip()
        if path and os.path.isfile(path):
            raw = open(path, "r", encoding="utf-8").read().strip()
    if not raw:
        raise RuntimeError("服务端未配置 MODULE_SIGNING_KEY，无法生成模块签名")
    seed = _seed_from_text(raw)
    digest = hashlib.sha512(seed).digest()
    scalar_bytes = bytearray(digest[:32])
    scalar_bytes[0] &= 248
    scalar_bytes[31] &= 63
    scalar_bytes[31] |= 64
    scalar = int.from_bytes(scalar_bytes, "little")
    prefix = digest[32:]
    public = _encode(_mul(scalar, _B))
    return scalar, prefix, public


def sign_message(message: bytes) -> str:
    scalar, prefix, public = _key_material()
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _L
    r_bytes = _encode(_mul(r, _B))
    k = int.from_bytes(hashlib.sha512(r_bytes + public + message).digest(), "little") % _L
    s = (r + k * scalar) % _L
    return base64.b64encode(r_bytes + s.to_bytes(32, "little")).decode("ascii")


def verify_message(message: bytes, signature_b64: str, public_b64: str | None = None) -> bool:
    pub_b64 = public_b64 or os.environ.get("MODULE_SIGNING_PUBLIC_KEY", "").strip() or PUBLIC_KEY_B64
    if not pub_b64:
        return False
    try:
        pub = base64.b64decode(pub_b64 + "=" * (-len(pub_b64) % 4))
        sig = base64.b64decode(signature_b64 + "=" * (-len(signature_b64) % 4))
    except Exception:  # noqa: BLE001
        return False
    if len(pub) != 32 or len(sig) != 64:
        return False
    a = _decode(pub)
    r = _decode(sig[:32])
    if a is None or r is None:
        return False
    s = int.from_bytes(sig[32:], "little")
    if s >= _L:
        return False
    k = int.from_bytes(hashlib.sha512(sig[:32] + pub + message).digest(), "little") % _L
    left = _mul(s, _B)
    right = _add(r, _mul(k, a))
    return (
        left[0] * right[2] % _P == right[0] * left[2] % _P
        and left[1] * right[2] % _P == right[1] * left[2] % _P
    )


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def module_package_message(module_id: str, version_code: int, sha256_hex: str) -> bytes:
    return f"{KEY_ID}:module\n{module_id}\n{int(version_code)}\n{sha256_hex.lower()}".encode("utf-8")


def scheme_payload_message(scheme_id: str, version_code: int, sha256_hex: str) -> bytes:
    return f"{KEY_ID}:scheme\n{scheme_id}\n{int(version_code)}\n{sha256_hex.lower()}".encode("utf-8")


def sign_index(index: dict[str, Any]) -> dict[str, Any]:
    payload = {k: v for k, v in index.items() if k not in ("signature", "keyId")}
    index["signature"] = sign_message(canonical_json(payload).encode("utf-8"))
    index["keyId"] = KEY_ID
    return index


def verify_index(index: dict[str, Any]) -> bool:
    if index.get("keyId") != KEY_ID or not isinstance(index.get("signature"), str):
        return False
    payload = {k: v for k, v in index.items() if k not in ("signature", "keyId")}
    return verify_message(canonical_json(payload).encode("utf-8"), index["signature"])


def sign_module_entry(entry: dict[str, Any], package_bytes: bytes) -> dict[str, Any]:
    sha256_hex = hashlib.sha256(package_bytes).hexdigest()
    entry["sha256"] = sha256_hex
    entry["packageSignature"] = sign_message(
        module_package_message(str(entry.get("id") or ""), int(entry.get("versionCode") or 0), sha256_hex)
    )
    return entry


def verify_module_entry(entry: dict[str, Any]) -> bool:
    return verify_message(
        module_package_message(str(entry.get("id") or ""), int(entry.get("versionCode") or 0), str(entry.get("sha256") or "")),
        str(entry.get("packageSignature") or ""),
    )


def sign_scheme_entry(entry: dict[str, Any]) -> dict[str, Any]:
    scheme_id = str(entry.get("id") or "")
    version_code = int(entry.get("versionCode") or 0)
    entry["payloadSignature"] = sign_message(
        scheme_payload_message(scheme_id, version_code, str(entry.get("payloadSha256") or ""))
    )
    for payload in entry.get("payloads") or []:
        if isinstance(payload, dict):
            payload["signature"] = sign_message(
                scheme_payload_message(scheme_id, version_code, str(payload.get("sha256") or ""))
            )
    return entry


def verify_scheme_entry(entry: dict[str, Any]) -> bool:
    scheme_id = str(entry.get("id") or "")
    version_code = int(entry.get("versionCode") or 0)
    if not verify_message(
        scheme_payload_message(scheme_id, version_code, str(entry.get("payloadSha256") or "")),
        str(entry.get("payloadSignature") or ""),
    ):
        return False
    payloads = entry.get("payloads") or []
    if isinstance(payloads, list):
        for payload in payloads:
            if not isinstance(payload, dict):
                return False
            if not verify_message(
                scheme_payload_message(scheme_id, version_code, str(payload.get("sha256") or "")),
                str(payload.get("signature") or ""),
            ):
                return False
    return True