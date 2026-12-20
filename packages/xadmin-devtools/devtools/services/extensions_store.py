#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""runtime 扩展清单扫描与资产解析（纯文件系统，不访问数据库）。

支持两种目录布局（统一由 ``extensions_layout`` 解析）：
- 规范版本化布局：``<BASE_DIR>/extensions/<id>/<version>/xadmin.extension.json``；
- 兼容一级布局：``<BASE_DIR>/extensions/<id>/xadmin.extension.json``（已弃用，仅读取兼容）。

清单结构与信任判定：缺 ``files`` / ``entry`` 或字段非法的不进索引、不提供资产；
签名信任按全局策略与可信公钥目录判定，清单解析、信任结果与资产摘要均按
``(路径, mtime, size[, 策略, 密钥目录指纹])`` 进程内缓存，变化自动失效。
资产解析只允许读取清单已声明且摘要一致的文件与清单自身，阻止路径穿越与目录内无关文件外泄。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from django.conf import settings

from common.utils import get_logger
from devtools.services.extensions_layout import (
    EXTENSION_MANIFEST_FILENAME,
    EXTENSIONS_DIR_NAME,
    iter_manifest_candidates,
    locate_version_dir,
    version_dir,
)
from devtools.services.extensions_trust import (
    is_manifest_trusted,
    load_trusted_keys,
    load_trusted_keys_for,
    resolve_trusted_keys_dir,
    trusted_keys_dir_signature,
)

logger = get_logger(__name__)

EXTENSION_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")
EXTENSION_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")

_PATH_SCHEME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_CONTROL_CHAR_PATTERN = re.compile(r"[\x00-\x1f\x7f]")
_FORBIDDEN_PERCENT_MARKERS = ("%2e", "%2f", "%5c", "%00")

_EXTENSION_ASSET_CONTENT_TYPES: dict[str, str] = {
    ".mjs": "text/javascript; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".yaml": "application/yaml; charset=utf-8",
    ".yml": "application/yaml; charset=utf-8",
}
DEFAULT_EXTENSION_ASSET_CONTENT_TYPE = "application/octet-stream"

_MANIFEST_CACHE: dict[tuple[str, int, int], dict[str, Any] | None] = {}
_TRUST_CACHE: dict[Any, bool] = {}
_DIGEST_CACHE: dict[tuple[str, int, int], str] = {}
_CACHE_LIMIT = 512


@dataclass(frozen=True)
class ResolvedExtensionAsset:
    """已校验的 runtime 扩展资产：相对路径、绝对路径、大小与推导的 Content-Type。"""

    relative_path: str
    absolute_path: Path
    content_type: str
    size: int


def _extensions_root(base_dir: str | Path | None = None) -> Path:
    base = Path(str(base_dir if base_dir is not None else settings.BASE_DIR))
    return base / EXTENSIONS_DIR_NAME


def _stat_key(path: Path) -> tuple[str, int, int] | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return str(path), int(info.st_mtime_ns), int(info.st_size)


def _cache_store(cache: dict[Any, Any], key: Any, value: Any) -> None:
    cache[key] = value
    while len(cache) > _CACHE_LIMIT:
        cache.pop(next(iter(cache)))


def reset_extension_caches() -> None:
    """清空清单 / 信任 / 摘要缓存（测试隔离用）。"""

    _MANIFEST_CACHE.clear()
    _TRUST_CACHE.clear()
    _DIGEST_CACHE.clear()


def _read_manifest(manifest_path: Path, *, log_warning: bool = True) -> dict[str, Any] | None:
    """读取并解析扩展清单（按路径 mtime/size 缓存）；坏 JSON / 非对象条目告警并跳过。"""

    key = _stat_key(manifest_path)
    if key is None:
        return None
    if key in _MANIFEST_CACHE:
        cached = _MANIFEST_CACHE[key]
        return dict(cached) if isinstance(cached, dict) else None
    data: Any = None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        if log_warning:
            logger.warning("runtime 扩展清单 %s 解析失败，已跳过：%s", manifest_path, exc)
        _cache_store(_MANIFEST_CACHE, key, None)
        return None
    if not isinstance(data, dict):
        if log_warning:
            logger.warning("runtime 扩展清单 %s 不是 JSON 对象，已跳过", manifest_path)
        _cache_store(_MANIFEST_CACHE, key, None)
        return None
    _cache_store(_MANIFEST_CACHE, key, data)
    return dict(data)


def _read_asset_manifest(manifest_path: Path) -> dict[str, Any] | None:
    """资产解析用的静默清单读取：任何异常或非对象都按不存在处理。"""

    return _read_manifest(manifest_path, log_warning=False)


def is_valid_manifest_structure(manifest: dict[str, Any]) -> bool:
    """索引 / 资产使用的清单结构校验：必须有合法 ``entry`` 与 ``files`` 摘要映射。"""

    entry = manifest.get("entry")
    if not isinstance(entry, str) or not is_safe_relative_extension_path(entry):
        return False
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        return False
    for key, digest in files.items():
        if not isinstance(key, str) or not is_safe_relative_extension_path(key):
            return False
        if not isinstance(digest, str) or not _SHA256_PATTERN.match(digest):
            return False
    return entry in files


def _trusted_cached(
    manifest_path: Path,
    manifest: dict[str, Any],
    *,
    base_dir: str | Path | None = None,
    trusted_keys: str | Path | None = None,
    policy: str | None = None,
) -> bool:
    """按清单 mtime/size + 策略 + 可信公钥目录指纹缓存信任判定。"""

    from devtools.services import trust_store

    resolved_policy = policy if policy is not None else trust_store.package_signature_policy()
    dir_path = resolve_trusted_keys_dir(trusted_keys, base_dir=base_dir)
    keys_signature = trusted_keys_dir_signature(dir_path)
    stat_key = _stat_key(manifest_path)
    cache_key = (
        stat_key,
        resolved_policy,
        str(trusted_keys or ""),
        str(base_dir or ""),
        keys_signature,
    )
    cached = _TRUST_CACHE.get(cache_key)
    if cached is not None:
        return cached
    if trusted_keys is not None:
        keys = load_trusted_keys_for(trusted_keys, base_dir=base_dir)
    else:
        keys = load_trusted_keys(base_dir)
    result = is_manifest_trusted(manifest, keys, policy=resolved_policy)
    _cache_store(_TRUST_CACHE, cache_key, bool(result))
    return bool(result)


def load_runtime_extension_manifests(base_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """扫描扩展目录下全部清单（双布局、坏条目 / 非法结构跳过、按 ``(id, version, path)`` 稳定排序）。"""

    root = _extensions_root(base_dir)
    if not root.is_dir():
        return []
    collected: list[tuple[str, str, str, dict[str, Any]]] = []
    for candidate in iter_manifest_candidates(root):
        manifest_path = candidate.manifest_path
        data = _read_manifest(manifest_path)
        if data is None:
            continue
        if not is_valid_manifest_structure(data):
            logger.warning("runtime 扩展清单结构非法（缺少 files / entry 或字段不合法），已跳过：%s", manifest_path)
            continue
        if not _trusted_cached(manifest_path, data, base_dir=base_dir):
            logger.warning("runtime 扩展清单 %s 未通过签名信任校验，已跳过", manifest_path)
            continue
        raw_id = data.get("id")
        raw_version = data.get("version")
        manifest_id = raw_id if isinstance(raw_id, str) else candidate.fallback_id
        manifest_version = raw_version if isinstance(raw_version, str) else candidate.fallback_version
        collected.append((manifest_id, manifest_version, str(manifest_path), data))
    collected.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in collected]


def is_safe_relative_extension_path(value: object) -> bool:
    """安全相对路径：非空、非绝对路径、无反斜杠/空字节/控制字符、无 scheme、
    无 ``.``/``..``/空段与编码穿越。"""

    if not isinstance(value, str) or not value:
        return False
    if value != value.strip():
        return False
    if value.startswith("/") or "\\" in value:
        return False
    if "//" in value or value.endswith("/"):
        return False
    if _PATH_SCHEME_PATTERN.match(value):
        return False
    if _CONTROL_CHAR_PATTERN.search(value):
        return False
    if "?" in value or "#" in value:
        return False
    lowered = value.lower()
    if any(marker in lowered for marker in _FORBIDDEN_PERCENT_MARKERS):
        return False
    return all(segment not in ("", ".", "..") for segment in value.split("/"))


def _declared_asset_paths(manifest: dict[str, Any]) -> set[str]:
    """清单允许访问的相对路径集合：清单自身 + entry + styles + locales + files 键。"""

    paths = {EXTENSION_MANIFEST_FILENAME}
    entry = manifest.get("entry")
    if is_safe_relative_extension_path(entry):
        paths.add(str(entry))
    styles = manifest.get("styles")
    if isinstance(styles, list):
        for item in styles:
            if is_safe_relative_extension_path(item):
                paths.add(str(item))
    locales = manifest.get("locales")
    if isinstance(locales, dict):
        for item in locales.values():
            if is_safe_relative_extension_path(item):
                paths.add(str(item))
    files = manifest.get("files")
    if isinstance(files, dict):
        for key in files:
            if is_safe_relative_extension_path(key):
                paths.add(str(key))
    return paths


def _locate_manifest_dir(root: Path, extension_id: str, version: str) -> tuple[Path, dict[str, Any]] | None:
    """定位目标版本目录（布局由 ``extensions_layout`` 统一）；校验清单 id / 版本一致。"""

    manifest_dir = locate_version_dir(root, extension_id, version)
    if manifest_dir is None:
        return None
    manifest = _read_asset_manifest(manifest_dir / EXTENSION_MANIFEST_FILENAME)
    if manifest is None:
        return None
    if manifest.get("id") != extension_id or manifest.get("version") != version:
        return None
    return manifest_dir, manifest


def _content_type_for_path(relative_path: str) -> str:
    suffix = Path(relative_path).suffix.lower()
    return _EXTENSION_ASSET_CONTENT_TYPES.get(suffix, DEFAULT_EXTENSION_ASSET_CONTENT_TYPE)


def _file_sha256_cached(path: Path, stat_result: os.stat_result) -> str | None:
    key = (str(path), int(stat_result.st_mtime_ns), int(stat_result.st_size))
    cached = _DIGEST_CACHE.get(key)
    if cached is not None:
        return cached
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return None
    value = digest.hexdigest()
    _cache_store(_DIGEST_CACHE, key, value)
    return value


def resolve_runtime_extension_asset(
    base_dir: str | Path | None,
    extension_id: str,
    version: str,
    relative_path: str,
) -> ResolvedExtensionAsset | None:
    """校验并定位 runtime 扩展资产；路径非法 / 未知扩展 / 未声明 / 摘要不一致一律返回 ``None``。"""

    if not isinstance(extension_id, str) or not EXTENSION_ID_PATTERN.match(extension_id):
        return None
    if not isinstance(version, str) or not EXTENSION_VERSION_PATTERN.match(version):
        return None
    if not is_safe_relative_extension_path(relative_path):
        return None

    root = _extensions_root(base_dir)
    try:
        root_resolved = root.resolve(strict=True)
    except (OSError, RuntimeError):
        return None

    located = _locate_manifest_dir(root, extension_id, version)
    if located is None:
        return None
    manifest_dir, manifest = located
    if not is_valid_manifest_structure(manifest):
        logger.warning("runtime 扩展清单结构非法，拒绝提供资产：%s@%s", extension_id, version)
        return None
    manifest_path = manifest_dir / EXTENSION_MANIFEST_FILENAME
    if not _trusted_cached(manifest_path, manifest, base_dir=base_dir):
        return None
    if relative_path not in _declared_asset_paths(manifest):
        return None

    try:
        manifest_dir_resolved = manifest_dir.resolve(strict=True)
        if not manifest_dir_resolved.is_relative_to(root_resolved):
            return None
        target = (manifest_dir_resolved / relative_path).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not target.is_relative_to(manifest_dir_resolved) or not target.is_file():
        return None
    if relative_path != EXTENSION_MANIFEST_FILENAME:
        expected = manifest.get("files", {}).get(relative_path)
        if not isinstance(expected, str):
            logger.warning(
                "runtime 扩展资产未在清单 files 声明摘要，已拒绝：%s@%s/%s", extension_id, version, relative_path
            )
            return None
        try:
            stat_result = target.stat()
        except OSError:
            return None
        actual = _file_sha256_cached(target, stat_result)
        if actual is None or actual != expected.lower():
            logger.warning(
                "runtime 扩展资产摘要不一致，已拒绝：%s@%s/%s（期望 %s，实际 %s）",
                extension_id,
                version,
                relative_path,
                expected[:12],
                (actual or "")[:12],
            )
            return None
    try:
        size = target.stat().st_size
    except OSError:
        return None
    return ResolvedExtensionAsset(
        relative_path=relative_path,
        absolute_path=target,
        content_type=_content_type_for_path(relative_path),
        size=size,
    )


__all__ = [
    "DEFAULT_EXTENSION_ASSET_CONTENT_TYPE",
    "EXTENSIONS_DIR_NAME",
    "EXTENSION_ID_PATTERN",
    "EXTENSION_MANIFEST_FILENAME",
    "EXTENSION_VERSION_PATTERN",
    "ResolvedExtensionAsset",
    "is_safe_relative_extension_path",
    "is_valid_manifest_structure",
    "load_runtime_extension_manifests",
    "reset_extension_caches",
    "resolve_runtime_extension_asset",
    "version_dir",
]
