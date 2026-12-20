#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""runtime 扩展离线产物校验（纯文件系统，不访问数据库）.

产物由前端 ``pnpm build:runtime-extension`` 生成：``<out>/<id>/<version>/`` 下包含
``xadmin.extension.json`` 与清单 ``files`` 声明的全部文件（相对路径 → SHA-256 十六进制）。
校验覆盖：清单必需字段 / 安全相对路径、``files`` 哈希与磁盘逐字节一致、无未声明或越界
文件与符号链接、Ed25519 签名按信任策略判定（``signed-only`` / ``allow-unsigned``）。
安装 / 移除 / 清单见 ``extensions_install``。

问题码沿用统一包协议：清单 / 结构 / 未声明文件 ``XADM-PKG-401``、校验和不一致或缺失
``402``、签名失败 ``403``。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from common.core.package import Problem
from devtools.services import trust_store
from devtools.services.extensions_store import (
    EXTENSION_ID_PATTERN,
    EXTENSION_MANIFEST_FILENAME,
    EXTENSION_VERSION_PATTERN,
    is_safe_relative_extension_path,
)
from devtools.services.extensions_trust import (
    SIGNATURE_FIELD,
    SIGNATURE_STATUS_TRUSTED,
    SIGNATURE_STATUS_UNSIGNED,
    signature_status,
)

#: 内层清单未通过签名策略时的处置提示（统一归档安装与打包共用口径）
FRONTEND_SIGN_HINT = (
    "请用 xadmin-ext --sign-key 签名内层 xadmin.extension.json 并确保公钥在 "
    "<extensions_dir>/trusted_keys/（即 <BASE_DIR>/extensions/trusted_keys/），或显式设置 "
    "XADMIN_PACKAGE_SIGNATURE_POLICY=allow-unsigned（仅开发）"
)

#: 产物清单允许出现的顶层字段（与前端构建脚本的 MANIFEST_FIELDS 对齐）
MANIFEST_FIELDS = frozenset(
    {"schemaVersion", "id", "name", "version", "host", "sdk", "entry", "styles", "locales", "files", "signature"}
)
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_MANIFEST_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class ExtensionVerifyResult:
    """构建产物校验结果（``problems`` 为空即通过；``warnings`` 记录放行告警）。"""

    ok: bool
    built_dir: Path
    manifest_path: Path
    manifest: dict[str, Any]
    extension_id: str
    version: str
    signed: bool
    trust: str
    policy: str
    warnings: tuple[str, ...]
    problems: tuple[Problem, ...]
    files: dict[str, str]


def _problem(code: str, message: str, *, package: str = "", path: str = "") -> Problem:
    return Problem(code=code, message=message, package=package, path=path)


def _read_manifest(manifest_path: Path, problems: list[Problem]) -> dict[str, Any] | None:
    if not manifest_path.is_file():
        problems.append(_problem("XADM-PKG-401", f"未找到扩展清单：{manifest_path}", path=str(manifest_path)))
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(_problem("XADM-PKG-401", f"扩展清单解析失败：{exc}", path=str(manifest_path)))
        return None
    if not isinstance(data, dict):
        problems.append(_problem("XADM-PKG-401", "扩展清单必须是 JSON 对象", path=str(manifest_path)))
        return None
    return data


def _validate_rel_path(value: Any, label: str, manifest_path: Path, problems: list[Problem]) -> str | None:
    if not is_safe_relative_extension_path(value):
        problems.append(
            _problem("XADM-PKG-401", f"扩展清单 {label} 不是安全的相对路径：{value!r}", path=str(manifest_path))
        )
        return None
    return str(value)


def _validate_declared_assets(
    data: dict[str, Any], manifest_path: Path, problems: list[Problem]
) -> tuple[str, list[str], list[str]]:
    """校验 entry / styles / locales，返回 ``(entry, styles, locale_paths)``。"""

    entry = _validate_rel_path(data.get("entry"), "entry", manifest_path, problems) or ""
    styles: list[str] = []
    raw_styles = data.get("styles")
    if raw_styles is not None:
        if not isinstance(raw_styles, list):
            problems.append(_problem("XADM-PKG-401", "扩展清单 styles 必须是数组", path=str(manifest_path)))
        else:
            for index, item in enumerate(raw_styles):
                checked = _validate_rel_path(item, f"styles[{index}]", manifest_path, problems)
                if checked:
                    styles.append(checked)
    locale_paths: list[str] = []
    raw_locales = data.get("locales")
    if raw_locales is not None:
        if not isinstance(raw_locales, dict):
            problems.append(_problem("XADM-PKG-401", "扩展清单 locales 必须是对象", path=str(manifest_path)))
        else:
            for locale, item in raw_locales.items():
                if not isinstance(locale, str) or not locale.strip():
                    problems.append(_problem("XADM-PKG-401", "扩展清单 locales 键不能为空", path=str(manifest_path)))
                    continue
                checked = _validate_rel_path(item, f"locales.{locale}", manifest_path, problems)
                if checked:
                    locale_paths.append(checked)
    return entry, styles, locale_paths


def _validate_files_map(data: dict[str, Any], manifest_path: Path, problems: list[Problem]) -> dict[str, str]:
    raw_files = data.get("files")
    if not isinstance(raw_files, dict):
        problems.append(_problem("XADM-PKG-401", "扩展清单缺少 files 映射", path=str(manifest_path)))
        return {}
    files: dict[str, str] = {}
    for key, value in raw_files.items():
        if not is_safe_relative_extension_path(key):
            problems.append(_problem("XADM-PKG-401", f"扩展清单 files 路径非法：{key!r}", path=str(manifest_path)))
            continue
        if not isinstance(value, str) or not _SHA256_PATTERN.match(value):
            problems.append(
                _problem("XADM-PKG-401", f"扩展清单 files.{key} 不是合法 SHA-256：{value!r}", path=str(manifest_path))
            )
            continue
        files[str(key)] = value
    return files


def _validate_manifest(
    data: dict[str, Any], manifest_path: Path, problems: list[Problem]
) -> tuple[str, str, dict[str, str]]:
    """校验清单结构并返回 ``(id, version, files)``；结构问题写入 ``problems``。"""

    path_text = str(manifest_path)
    for key in sorted(set(data) - MANIFEST_FIELDS):
        problems.append(_problem("XADM-PKG-401", f"扩展清单包含未知字段：{key}", path=path_text))
    if data.get("schemaVersion") != _MANIFEST_SCHEMA_VERSION:
        problems.append(_problem("XADM-PKG-401", "扩展清单 schemaVersion 必须为 1", path=path_text))
    raw_id = data.get("id")
    extension_id = ""
    if not isinstance(raw_id, str) or not EXTENSION_ID_PATTERN.match(raw_id):
        problems.append(_problem("XADM-PKG-401", f"扩展清单 id 不合法：{raw_id!r}", path=path_text))
    else:
        extension_id = raw_id
    if not isinstance(data.get("name"), str) or not str(data.get("name")).strip():
        problems.append(_problem("XADM-PKG-401", "扩展清单 name 不能为空", path=path_text))
    raw_version = data.get("version")
    version = ""
    if not isinstance(raw_version, str) or not EXTENSION_VERSION_PATTERN.match(raw_version):
        problems.append(_problem("XADM-PKG-401", f"扩展清单 version 不合法：{raw_version!r}", path=path_text))
    else:
        version = raw_version
    for field in ("host", "sdk"):
        if field in data and not isinstance(data[field], str):
            problems.append(_problem("XADM-PKG-401", f"扩展清单 {field} 必须是字符串", path=path_text))
    entry, styles, locale_paths = _validate_declared_assets(data, manifest_path, problems)
    files = _validate_files_map(data, manifest_path, problems)
    for label, rel in [
        ("entry", entry),
        *(("styles", item) for item in styles),
        *(("locales", item) for item in locale_paths),
    ]:
        if rel and rel not in files:
            problems.append(_problem("XADM-PKG-401", f"扩展清单 {label} 文件未在 files 中声明：{rel}", path=path_text))
    return extension_id, version, files


def _scan_disk_files(built: Path, problems: list[Problem]) -> dict[str, Path]:
    """遍历构建目录，拒绝符号链接与越界文件，返回相对路径 → 磁盘路径。"""

    files: dict[str, Path] = {}
    root = built.resolve()
    for dirpath, dirnames, filenames in os.walk(built, followlinks=False):
        current = Path(dirpath)
        for name in sorted(dirnames):
            candidate = current / name
            if candidate.is_symlink():
                rel = candidate.relative_to(built).as_posix()
                problems.append(_problem("XADM-PKG-401", f"构建产物包含符号链接目录：{rel}", path=str(candidate)))
        for name in sorted(filenames):
            candidate = current / name
            rel = candidate.relative_to(built).as_posix()
            if candidate.is_symlink():
                problems.append(_problem("XADM-PKG-401", f"构建产物包含符号链接：{rel}", path=str(candidate)))
                continue
            if not candidate.is_file():
                continue
            resolved = candidate.resolve()
            if root not in resolved.parents:
                problems.append(_problem("XADM-PKG-401", f"构建产物文件越出目录：{rel}", path=str(candidate)))
                continue
            files[rel] = candidate
    return files


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_declared_files(
    files_map: dict[str, str],
    disk_files: dict[str, Path],
    manifest_path: Path,
    problems: list[Problem],
) -> None:
    for rel in sorted(files_map):
        expected = files_map[rel]
        disk = disk_files.get(rel)
        if disk is None:
            problems.append(_problem("XADM-PKG-402", f"清单声明文件缺失：{rel}", path=str(manifest_path)))
            continue
        try:
            actual = _sha256_file(disk)
        except OSError as exc:
            problems.append(_problem("XADM-PKG-402", f"读取声明文件失败：{rel}（{exc}）", path=str(disk)))
            continue
        if actual != expected:
            problems.append(_problem("XADM-PKG-402", f"文件校验和不一致：{rel}", path=str(disk)))
    for rel in sorted(disk_files):
        if rel == EXTENSION_MANIFEST_FILENAME or rel in files_map:
            continue
        problems.append(_problem("XADM-PKG-401", f"存在未声明文件：{rel}", path=str(disk_files[rel])))


def _check_signature(
    manifest: dict[str, Any],
    keys: dict[str, Any],
    policy: str,
    manifest_path: Path,
    problems: list[Problem],
    warnings: list[str],
) -> tuple[str, bool]:
    signed = SIGNATURE_FIELD in manifest
    status = signature_status(manifest, keys)
    if signed:
        if status != SIGNATURE_STATUS_TRUSTED:
            signature = manifest.get(SIGNATURE_FIELD)
            key_id = signature.get("keyId") if isinstance(signature, dict) else ""
            suffix = f"（keyId={key_id}）" if key_id else ""
            problems.append(_problem("XADM-PKG-403", f"扩展清单签名校验失败{suffix}", path=str(manifest_path)))
    elif policy == trust_store.POLICY_SIGNED_ONLY:
        problems.append(
            _problem(
                "XADM-PKG-403", f"扩展清单未签名（签名策略 {trust_store.POLICY_SIGNED_ONLY}）", path=str(manifest_path)
            )
        )
    else:
        warnings.append(f"扩展清单未签名（签名策略 {policy} 放行）")
    return status, signed


def verify_built_extension(
    built_dir: str | Path,
    *,
    trusted_keys: Any = None,
    policy: str | None = None,
) -> ExtensionVerifyResult:
    """校验 runtime 扩展构建产物目录（清单 / 文件哈希 / 未声明文件 / 签名策略）。"""

    built = Path(built_dir).expanduser()
    resolved_policy = (
        trust_store.normalize_signature_policy(policy) if policy is not None else trust_store.package_signature_policy()
    )
    keys = trust_store.trusted_keys(trusted_keys)
    manifest_path = built / EXTENSION_MANIFEST_FILENAME
    problems: list[Problem] = []
    warnings: list[str] = []
    if not built.is_dir():
        problems.append(_problem("XADM-PKG-401", f"构建产物目录不存在：{built}", path=str(built)))
        return ExtensionVerifyResult(
            ok=False,
            built_dir=built,
            manifest_path=manifest_path,
            manifest={},
            extension_id="",
            version="",
            signed=False,
            trust=SIGNATURE_STATUS_UNSIGNED,
            policy=resolved_policy,
            warnings=(),
            problems=tuple(problems),
            files={},
        )
    manifest = _read_manifest(manifest_path, problems)
    if manifest is None:
        return ExtensionVerifyResult(
            ok=False,
            built_dir=built,
            manifest_path=manifest_path,
            manifest={},
            extension_id="",
            version="",
            signed=False,
            trust=SIGNATURE_STATUS_UNSIGNED,
            policy=resolved_policy,
            warnings=(),
            problems=tuple(problems),
            files={},
        )
    extension_id, version, files_map = _validate_manifest(manifest, manifest_path, problems)
    disk_files = _scan_disk_files(built, problems)
    _check_declared_files(files_map, disk_files, manifest_path, problems)
    status, signed = _check_signature(manifest, keys, resolved_policy, manifest_path, problems, warnings)
    return ExtensionVerifyResult(
        ok=not problems,
        built_dir=built,
        manifest_path=manifest_path,
        manifest=manifest,
        extension_id=extension_id,
        version=version,
        signed=signed,
        trust=status,
        policy=resolved_policy,
        warnings=tuple(warnings),
        problems=tuple(problems),
        files=files_map,
    )
