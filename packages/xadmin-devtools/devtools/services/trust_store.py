#!/usr/bin/env python
"""统一归档信任库：可信公钥目录、签名策略与 Ed25519 验签（CLI / HTTP / 运行时宿主共用）.

可信公钥目录默认复用前端扩展的 ``<BASE_DIR>/extensions/trusted_keys/*.pub``，
``keyId`` = 文件名去掉 ``.pub`` 后缀，支持 PEM SubjectPublicKeyInfo 与 32 字节 raw 公钥。

签名策略由环境变量或同名 Django 配置项 ``XADMIN_PACKAGE_SIGNATURE_POLICY`` 指定：

- ``signed-only``：只允许携带 ``signature.ed25519`` 且通过可信公钥验签的归档；
- ``allow-unsigned``：未签名归档放行，带签名归档仍必须验签通过。

解析优先级：环境变量 → 同名 Django 配置项 → 未显式配置时按运行环境判定
（pytest 测试环境 ``allow-unsigned``；Django ``DEBUG`` / ``DEBUG_DEV`` 为真 ``allow-unsigned``；
其余生产语义与无 Django 配置的独立脚本场景一律保守回退 ``signed-only``）。
独立脚本如需安装未签名归档，必须显式配置 ``allow-unsigned``。
"""

from __future__ import annotations

import base64
import binascii
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from common.core.package import Problem
from common.utils import get_logger
from devtools.services.extensions_trust import (
    EXTENSIONS_DIR_NAME,
    TRUSTED_KEYS_DIR_NAME,
    TrustedKeys,
    load_trusted_keys,
    load_trusted_keys_from_dir,
)

if TYPE_CHECKING:
    from devtools.services.xadmin_cli.package_archive import ArchiveVerifyResult

logger = get_logger(__name__)

POLICY_SIGNED_ONLY = "signed-only"
POLICY_ALLOW_UNSIGNED = "allow-unsigned"
DEFAULT_SIGNATURE_POLICY = POLICY_SIGNED_ONLY
SIGNATURE_POLICIES = frozenset({POLICY_SIGNED_ONLY, POLICY_ALLOW_UNSIGNED})
SIGNATURE_POLICY_ENV = "XADMIN_PACKAGE_SIGNATURE_POLICY"
SIGNATURE_POLICY_SETTING = "XADMIN_PACKAGE_SIGNATURE_POLICY"
POLICY_SOURCE_ENV = "env"
POLICY_SOURCE_SETTINGS = "settings"
POLICY_SOURCE_DEBUG = "debug"
POLICY_SOURCE_TEST = "test"
POLICY_SOURCE_DEFAULT = "default"
PYTEST_CURRENT_TEST_ENV = "PYTEST_CURRENT_TEST"

TrustedKeysSource = Mapping[str, Ed25519PublicKey] | str | Path | None


class ArchiveKeyError(RuntimeError):
    """签名 / 验签密钥不可用或解析失败（转成 ``XADM-PKG-403``）."""


def _settings_value(name: str) -> Any:
    try:
        from django.conf import settings
        from django.core.exceptions import ImproperlyConfigured
    except ImportError:
        return None
    try:
        return getattr(settings, name, None)
    except ImproperlyConfigured:
        return None


def _parse_signature_policy(value: Any) -> str | None:
    """解析单个策略值：合法值归一化返回，空值返回 None，未知值告警并返回 None."""

    raw = str(value or "").strip().lower().replace("_", "-")
    if raw in SIGNATURE_POLICIES:
        return raw
    if raw:
        logger.warning("未知归档签名策略 %r，已忽略", value)
    return None


def normalize_signature_policy(value: Any) -> str:
    """规范化签名策略；空值或未知值回退保守默认 ``signed-only``."""

    parsed = _parse_signature_policy(value)
    return parsed if parsed is not None else DEFAULT_SIGNATURE_POLICY


def _settings_debug_enabled() -> bool | None:
    """Django settings 的 ``DEBUG`` / ``DEBUG_DEV`` 是否开启；settings 不可用时返回 None."""

    debug = _settings_value("DEBUG")
    debug_dev = _settings_value("DEBUG_DEV")
    if debug is None and debug_dev is None:
        return None
    return bool(debug) or bool(debug_dev)


def _in_pytest() -> bool:
    return bool(os.environ.get(PYTEST_CURRENT_TEST_ENV, "").strip())


def _resolve_signature_policy() -> tuple[str, str]:
    """解析策略并返回 ``(policy, source)``：显式配置优先，其次按运行环境判定."""

    env_value = os.environ.get(SIGNATURE_POLICY_ENV, "").strip()
    if env_value:
        parsed = _parse_signature_policy(env_value)
        if parsed is not None:
            return parsed, POLICY_SOURCE_ENV
    setting_value = _settings_value(SIGNATURE_POLICY_SETTING)
    if str(setting_value or "").strip():
        parsed = _parse_signature_policy(setting_value)
        if parsed is not None:
            return parsed, POLICY_SOURCE_SETTINGS
    if _in_pytest():
        return POLICY_ALLOW_UNSIGNED, POLICY_SOURCE_TEST
    if _settings_debug_enabled():
        return POLICY_ALLOW_UNSIGNED, POLICY_SOURCE_DEBUG
    return DEFAULT_SIGNATURE_POLICY, POLICY_SOURCE_DEFAULT


def package_signature_policy() -> str:
    """当前生效的归档签名策略：显式配置优先，未配置时生产语义默认 ``signed-only``."""

    return _resolve_signature_policy()[0]


def policy_source() -> str:
    """当前策略来源：``env`` / ``settings`` / ``test`` / ``debug`` / ``default``."""

    return _resolve_signature_policy()[1]


def _default_keys_dir() -> Path | None:
    base = _settings_value("BASE_DIR")
    if not base:
        return None
    return Path(str(base)) / EXTENSIONS_DIR_NAME / TRUSTED_KEYS_DIR_NAME


def trusted_keys_dir(source: str | Path | None = None) -> Path:
    """可信公钥目录路径：显式目录优先，兼容传入含 ``extensions/trusted_keys`` 的基线目录."""

    if source is not None and str(source).strip() != "":
        path = Path(str(source)).expanduser()
        nested = path / EXTENSIONS_DIR_NAME / TRUSTED_KEYS_DIR_NAME
        return nested if nested.is_dir() else path
    default = _default_keys_dir()
    return default if default is not None else Path(EXTENSIONS_DIR_NAME) / TRUSTED_KEYS_DIR_NAME


def _resolve_trusted_keys(source: TrustedKeysSource = None) -> TrustedKeys:
    if isinstance(source, Mapping):
        return dict(source)
    if source is not None and str(source).strip() != "":
        path = Path(str(source)).expanduser()
        nested = path / EXTENSIONS_DIR_NAME / TRUSTED_KEYS_DIR_NAME
        if nested.is_dir():
            return load_trusted_keys(path)
        return load_trusted_keys_from_dir(path)
    base = _settings_value("BASE_DIR")
    if not base:
        return {}
    return load_trusted_keys(Path(str(base)))


def trusted_keys(source: TrustedKeysSource = None) -> TrustedKeys:
    """加载可信公钥映射：可传目录 / 基线目录 / 现成映射，缺省读 ``<BASE_DIR>/extensions/trusted_keys``."""

    return _resolve_trusted_keys(source)


def trust_store_summary(source: TrustedKeysSource = None) -> dict[str, Any]:
    """信任库摘要（策略、公钥目录与 keyId 列表；不暴露任何密钥内容）."""

    keys = _resolve_trusted_keys(source)
    directory = trusted_keys_dir(source if isinstance(source, (str, Path)) else None)
    policy, source_name = _resolve_signature_policy()
    return {
        "policy": policy,
        "policy_source": source_name,
        "trusted_keys_dir": str(directory),
        "trusted_key_ids": sorted(keys),
        "trusted_key_count": len(keys),
    }


def load_ed25519_private(path: Path) -> Ed25519PrivateKey:
    """读取签名私钥：支持 32 字节 raw 与 PEM PKCS8."""

    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ArchiveKeyError(f"无法读取签名私钥 {path}：{exc}") from exc
    try:
        if len(raw) == 32:
            return Ed25519PrivateKey.from_private_bytes(raw)
        key = serialization.load_pem_private_key(raw, password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        raise ArchiveKeyError(f"签名私钥解析失败（需 32 字节 raw 或 PEM PKCS8）：{exc}") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise ArchiveKeyError("签名私钥不是 Ed25519 类型")
    return key


def load_ed25519_public(path: Path) -> Ed25519PublicKey:
    """读取验签公钥：支持 32 字节 raw 与 PEM SubjectPublicKeyInfo."""

    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ArchiveKeyError(f"无法读取验签公钥 {path}：{exc}") from exc
    try:
        if len(raw) == 32:
            return Ed25519PublicKey.from_public_bytes(raw)
        key = serialization.load_pem_public_key(raw)
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        raise ArchiveKeyError(f"验签公钥解析失败（需 32 字节 raw 或 PEM SubjectPublicKeyInfo）：{exc}") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise ArchiveKeyError("验签公钥不是 Ed25519 类型")
    return key


def key_id_from_path(path: Path) -> str:
    """按私钥 / 公钥文件名推导 keyId（去掉常见密钥后缀，与前端 ``xadmin-ext`` 约定一致）."""

    name = Path(path).name
    stripped = True
    while stripped:
        stripped = False
        lowered = name.lower()
        for suffix in (".priv", ".pem", ".key", ".raw"):
            if lowered.endswith(suffix) and len(name) > len(suffix):
                name = name[: -len(suffix)]
                stripped = True
                break
    return name


def encode_signature_envelope(signature: bytes, key_id: str | None) -> bytes:
    """把 Ed25519 裸签名封装为带 ``keyId`` 的 JSON（``signature.ed25519`` 新格式）."""

    payload: dict[str, str] = {
        "algorithm": "ed25519",
        "signature": base64.b64encode(signature).decode("ascii"),
    }
    if key_id:
        payload["keyId"] = key_id
    return (json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def decode_signature_payload(raw: bytes) -> tuple[bytes, str | None]:
    """解码 ``signature.ed25519``：新格式 JSON 封装返回 ``(签名, keyId)``；旧裸 base64 兼容返回 ``(签名, None)``."""

    try:
        text = raw.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise ArchiveKeyError(f"签名内容不是合法 UTF-8：{exc}") from exc
    if not text:
        raise ArchiveKeyError("签名内容为空")
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ArchiveKeyError(f"签名封装 JSON 解析失败：{exc}") from exc
        if not isinstance(data, dict) or data.get("algorithm") != "ed25519":
            raise ArchiveKeyError("签名封装非法：algorithm 必须为 ed25519")
        key_id_raw = data.get("keyId")
        key_id = key_id_raw.strip() if isinstance(key_id_raw, str) and key_id_raw.strip() else None
        value = data.get("signature")
        if not isinstance(value, str) or not value:
            raise ArchiveKeyError("签名封装缺少 signature 字段")
        try:
            signature = base64.b64decode(value, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ArchiveKeyError(f"签名封装 base64 解析失败：{exc}") from exc
        if not signature:
            raise ArchiveKeyError("签名内容为空")
        return signature, key_id
    try:
        signature = base64.b64decode(text, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ArchiveKeyError(f"签名 base64 解析失败：{exc}") from exc
    if not signature:
        raise ArchiveKeyError("签名内容为空")
    return signature, None


def decode_signature(raw: bytes) -> bytes:
    """解码 ``signature.ed25519`` 为原始签名字节（兼容旧裸 base64 与新 JSON 封装）."""

    signature, _key_id = decode_signature_payload(raw)
    return signature


def _problem_403(message: str, *, package: str = "", path: str = "") -> tuple[bool, Problem]:
    return False, Problem(code="XADM-PKG-403", message=message, package=package, path=path)


def _verify_with_key(
    public_key: Ed25519PublicKey,
    raw_signature: bytes,
    checksums: bytes,
    *,
    package: str,
    path: str,
    key_id: str = "",
) -> tuple[bool, Problem | None]:
    try:
        public_key.verify(raw_signature, checksums)
    except InvalidSignature:
        suffix = f"（keyId={key_id}）" if key_id else ""
        return _problem_403(f"Ed25519 签名校验失败：签名与 checksums.txt 不匹配{suffix}", package=package, path=path)
    except (ValueError, TypeError) as exc:
        return _problem_403(f"Ed25519 签名校验失败：{exc}", package=package, path=path)
    return True, None


def verify_signature(
    signature_raw: bytes,
    checksums: bytes,
    *,
    key_path: Path | None = None,
    trusted_keys: Mapping[str, Ed25519PublicKey] | None = None,
    archive: str = "",
    package: str = "",
) -> tuple[bool, Problem | None, str | None]:
    """校验归档签名：``key_path`` 优先，否则按封装 ``keyId`` 命中可信公钥（旧裸签名兼容遍历）.

    返回 ``(ok, problem, signer_key_id)``；``signer_key_id`` 为签名封装里的 ``keyId``，
    旧裸签名（无 ``keyId``）返回 ``None``。
    """

    try:
        raw_signature, signer_key_id = decode_signature_payload(signature_raw)
    except ArchiveKeyError as exc:
        return _problem_403(str(exc), package=package, path=archive) + (None,)
    if key_path is not None:
        try:
            public_key = load_ed25519_public(Path(key_path))
        except ArchiveKeyError as exc:
            return _problem_403(str(exc), package=package, path=str(key_path)) + (None,)
        ok, problem = _verify_with_key(
            public_key, raw_signature, checksums, package=package, path=str(key_path), key_id=signer_key_id or ""
        )
        return ok, problem, signer_key_id if ok else None
    keys = dict(trusted_keys or {})
    if not keys:
        return _problem_403(
            "归档包含签名，必须通过 --key 提供 Ed25519 公钥或配置可信公钥目录",
            package=package,
            path=archive,
        ) + (None,)
    if signer_key_id:
        matched_key = keys.get(signer_key_id)
        if matched_key is None:
            return _problem_403(
                f"Ed25519 签名校验失败：可信公钥目录中没有 keyId={signer_key_id} 对应的公钥"
                f"（可用：{', '.join(sorted(keys))}）",
                package=package,
                path=archive,
            ) + (None,)
        ok, problem = _verify_with_key(
            matched_key, raw_signature, checksums, package=package, path=archive, key_id=signer_key_id
        )
        return ok, problem, signer_key_id if ok else None
    matched_key_id: str | None = None
    for key_id in sorted(keys):
        ok, _problem = _verify_with_key(
            keys[key_id], raw_signature, checksums, package=package, path=archive, key_id=key_id
        )
        if ok:
            matched_key_id = key_id
            break
    if matched_key_id is not None:
        return True, None, None
    return _problem_403(
        "Ed25519 签名校验失败：可信公钥目录中没有匹配的公钥（keyId=" + ", ".join(sorted(keys)) + "）",
        package=package,
        path=archive,
    ) + (None,)


def verify_archive_with_trust(
    archive_path: str | Path,
    *,
    policy: str | None = None,
    key_path: str | Path | None = None,
    trusted_keys: TrustedKeysSource = None,
) -> ArchiveVerifyResult:
    """按信任库策略校验 ``.xadminpkg``：未传参数时读取默认可信公钥目录与签名策略."""

    from devtools.services.xadmin_cli.package_archive import verify_archive

    resolved_policy = package_signature_policy() if policy is None else normalize_signature_policy(policy)
    keys = _resolve_trusted_keys(trusted_keys)
    resolved_key = Path(key_path) if key_path else None
    return verify_archive(
        Path(archive_path),
        key_path=resolved_key,
        trusted_keys=keys,
        policy=resolved_policy,
    )
