#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""runtime 扩展清单签名信任策略（Ed25519 + 可信公钥目录）。

可信公钥目录 ``<BASE_DIR>/extensions/trusted_keys/*.pub``，``keyId`` = 文件名去掉
``.pub`` 后缀，支持 PEM SubjectPublicKeyInfo 与 32 字节 raw 公钥；非法公钥文件打
warning 并忽略。

信任判定：
- **signed-only 模式**（至少存在 1 把有效可信公钥）：仅验签通过的清单可信；
- **开发模式**（无有效可信公钥）：未签名清单可信，带 ``signature`` 字段的清单仍必须
  验签通过，否则不可信（防止无公钥时伪造签名绕过）。

签名输入 = 去除 ``signature`` 字段后的清单字典，经
``json.dumps(..., ensure_ascii=False, sort_keys=True, separators=(",", ":"))`` 的
UTF-8 字节。
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from django.conf import settings

from common.utils import get_logger

logger = get_logger(__name__)

EXTENSIONS_DIR_NAME = "extensions"
TRUSTED_KEYS_DIR_NAME = "trusted_keys"
TRUSTED_KEY_SUFFIX = ".pub"

SIGNATURE_FIELD = "signature"
SIGNATURE_ALGORITHM = "ed25519"
_SIGNATURE_FIELDS = frozenset({"algorithm", "keyId", "value"})
RAW_PUBLIC_KEY_LENGTH = 32

SignatureStatus = Literal["unsigned", "trusted", "untrusted"]

SIGNATURE_STATUS_UNSIGNED: SignatureStatus = "unsigned"
SIGNATURE_STATUS_TRUSTED: SignatureStatus = "trusted"
SIGNATURE_STATUS_UNTRUSTED: SignatureStatus = "untrusted"
TrustedKeys = dict[str, Ed25519PublicKey]


def _extensions_dir(base_dir: str | Path | None = None) -> Path:
    base = Path(str(base_dir if base_dir is not None else settings.BASE_DIR))
    return base / EXTENSIONS_DIR_NAME


def _load_public_key(data: bytes) -> Ed25519PublicKey | None:
    """解析 Ed25519 公钥：支持 PEM SubjectPublicKeyInfo 与 32 字节 raw。"""

    stripped = data.strip()
    if stripped:
        try:
            key = load_pem_public_key(stripped)
        except (ValueError, TypeError, UnsupportedAlgorithm):
            key = None
        if key is not None:
            return key if isinstance(key, Ed25519PublicKey) else None
    if len(data) == RAW_PUBLIC_KEY_LENGTH:
        try:
            return Ed25519PublicKey.from_public_bytes(data)
        except ValueError:
            return None
    return None


def load_trusted_keys_from_dir(directory: str | Path | None = None) -> TrustedKeys:
    """加载指定可信公钥目录下的 ``*.pub``；目录缺失或空返回空映射，非法文件告警忽略。"""

    if directory is None:
        return {}
    root = Path(directory)
    if not root.is_dir():
        return {}
    keys: TrustedKeys = {}
    for path in sorted(root.glob(f"*{TRUSTED_KEY_SUFFIX}")):
        if not path.is_file():
            continue
        key_id = path.name[: -len(TRUSTED_KEY_SUFFIX)]
        if key_id.strip() == "":
            logger.warning("可信公钥文件名 %s 缺少有效 keyId，已忽略", path)
            continue
        try:
            data = path.read_bytes()
        except OSError as exc:
            logger.warning("可信公钥文件 %s 读取失败，已忽略：%s", path, exc)
            continue
        public_key = _load_public_key(data)
        if public_key is None:
            logger.warning("可信公钥文件 %s 不是合法的 Ed25519 公钥，已忽略", path)
            continue
        keys[key_id] = public_key
    return keys


def load_trusted_keys(base_dir: str | Path | None = None) -> TrustedKeys:
    """加载可信公钥目录；目录缺失或空返回空映射（开发模式），非法文件告警忽略。"""

    directory = _extensions_dir(base_dir) / TRUSTED_KEYS_DIR_NAME
    return load_trusted_keys_from_dir(directory)


def canonical_signature_payload(manifest: Mapping[str, Any]) -> bytes:
    """签名输入：去除 ``signature`` 字段后的规范化 JSON UTF-8 字节。"""

    payload = {key: value for key, value in manifest.items() if key != SIGNATURE_FIELD}
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return serialized.encode("utf-8")


def _decode_signature_value(value: object) -> bytes | None:
    if not isinstance(value, str) or value == "":
        return None
    try:
        decoded = base64.b64decode(value, validate=True)
    except ValueError:
        return None
    return decoded if decoded else None


def signature_status(manifest: Mapping[str, Any], trusted_keys: Mapping[str, Ed25519PublicKey]) -> SignatureStatus:
    """判定清单签名状态：``unsigned`` / ``trusted`` / ``untrusted``。"""

    if SIGNATURE_FIELD not in manifest:
        return SIGNATURE_STATUS_UNSIGNED
    signature = manifest.get(SIGNATURE_FIELD)
    if not isinstance(signature, dict):
        return SIGNATURE_STATUS_UNTRUSTED
    if set(signature) != _SIGNATURE_FIELDS:
        return SIGNATURE_STATUS_UNTRUSTED
    if signature.get("algorithm") != SIGNATURE_ALGORITHM:
        return SIGNATURE_STATUS_UNTRUSTED
    key_id = signature.get("keyId")
    if not isinstance(key_id, str) or key_id.strip() == "":
        return SIGNATURE_STATUS_UNTRUSTED
    public_key = trusted_keys.get(key_id)
    if public_key is None:
        return SIGNATURE_STATUS_UNTRUSTED
    raw_signature = _decode_signature_value(signature.get("value"))
    if raw_signature is None:
        return SIGNATURE_STATUS_UNTRUSTED
    try:
        payload = canonical_signature_payload(manifest)
    except (TypeError, ValueError):
        return SIGNATURE_STATUS_UNTRUSTED
    try:
        public_key.verify(raw_signature, payload)
    except (InvalidSignature, ValueError):
        return SIGNATURE_STATUS_UNTRUSTED
    return SIGNATURE_STATUS_TRUSTED


def is_manifest_trusted(manifest: Mapping[str, Any], trusted_keys: Mapping[str, Ed25519PublicKey]) -> bool:
    """按信任策略判定清单是否可信：signed-only 仅信任验签通过，开发模式允许未签名。"""

    status = signature_status(manifest, trusted_keys)
    if status == SIGNATURE_STATUS_TRUSTED:
        return True
    if status == SIGNATURE_STATUS_UNSIGNED:
        return len(trusted_keys) == 0
    return False
