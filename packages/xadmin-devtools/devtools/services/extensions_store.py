#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""runtime 扩展清单扫描与资产解析（纯文件系统，不访问数据库）。

支持两种目录布局：
- 规范版本化布局：``<BASE_DIR>/extensions/<id>/<version>/xadmin.extension.json``；
- 兼容一级布局：``<BASE_DIR>/extensions/<id>/xadmin.extension.json``（版本取清单内 ``version``）。

资产解析只允许读取清单已声明文件与清单自身，阻止路径穿越与目录内无关文件外泄。
索引与资产路由共用签名信任判定（见 ``extensions_trust``）：不可信清单索引跳过、资产 404。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from django.conf import settings

from common.utils import get_logger
from devtools.services.extensions_trust import is_manifest_trusted, load_trusted_keys

logger = get_logger(__name__)

EXTENSION_MANIFEST_FILENAME = "xadmin.extension.json"
EXTENSIONS_DIR_NAME = "extensions"

EXTENSION_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")
EXTENSION_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")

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


def _read_manifest(manifest_path: Path) -> dict[str, Any] | None:
    """读取并解析扩展清单；坏 JSON / 非对象条目告警并跳过。"""

    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("runtime 扩展清单 %s 解析失败，已跳过：%s", manifest_path, exc)
        return None
    if not isinstance(data, dict):
        logger.warning("runtime 扩展清单 %s 不是 JSON 对象，已跳过", manifest_path)
        return None
    return data


def _read_asset_manifest(manifest_path: Path) -> dict[str, Any] | None:
    """资产解析用的静默清单读取：任何异常或非对象都按不存在处理。"""

    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _iter_manifest_candidates(root: Path) -> list[tuple[Path, str, str]]:
    """收集两种布局的清单文件及其目录段回退值 ``(路径, id, version)``。"""

    candidates: list[tuple[Path, str, str]] = []
    for manifest_path in root.glob(f"*/{EXTENSION_MANIFEST_FILENAME}"):
        if manifest_path.is_file():
            candidates.append((manifest_path, manifest_path.parent.name, ""))
    for manifest_path in root.glob(f"*/*/{EXTENSION_MANIFEST_FILENAME}"):
        if manifest_path.is_file():
            candidates.append((manifest_path, manifest_path.parent.parent.name, manifest_path.parent.name))
    return candidates


def load_runtime_extension_manifests(base_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """扫描扩展目录下全部清单（双布局、坏条目跳过、按 ``(id, version, path)`` 稳定排序）。"""

    root = _extensions_root(base_dir)
    if not root.is_dir():
        return []
    from devtools.services import trust_store

    trusted_keys = load_trusted_keys(base_dir)
    policy = trust_store.package_signature_policy()
    collected: list[tuple[str, str, str, dict[str, Any]]] = []
    for manifest_path, fallback_id, fallback_version in _iter_manifest_candidates(root):
        data = _read_manifest(manifest_path)
        if data is None:
            continue
        if not is_manifest_trusted(data, trusted_keys, policy=policy):
            logger.warning("runtime 扩展清单 %s 未通过签名信任校验，已跳过", manifest_path)
            continue
        raw_id = data.get("id")
        raw_version = data.get("version")
        manifest_id = raw_id if isinstance(raw_id, str) else fallback_id
        manifest_version = raw_version if isinstance(raw_version, str) else fallback_version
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
    """定位目标版本目录；规范目录优先，缺失时按一级布局回退（要求清单版本一致）。"""

    version_dir = root / extension_id / version
    canonical_manifest = version_dir / EXTENSION_MANIFEST_FILENAME
    if canonical_manifest.is_file():
        manifest = _read_asset_manifest(canonical_manifest)
        if manifest is None:
            return None
        if manifest.get("id") != extension_id or manifest.get("version") != version:
            return None
        return version_dir, manifest

    flat_dir = root / extension_id
    flat_manifest = flat_dir / EXTENSION_MANIFEST_FILENAME
    if not flat_manifest.is_file():
        return None
    manifest = _read_asset_manifest(flat_manifest)
    if manifest is None:
        return None
    if manifest.get("id") != extension_id or manifest.get("version") != version:
        return None
    return flat_dir, manifest


def _content_type_for_path(relative_path: str) -> str:
    suffix = Path(relative_path).suffix.lower()
    return _EXTENSION_ASSET_CONTENT_TYPES.get(suffix, DEFAULT_EXTENSION_ASSET_CONTENT_TYPE)


def resolve_runtime_extension_asset(
    base_dir: str | Path | None,
    extension_id: str,
    version: str,
    relative_path: str,
) -> ResolvedExtensionAsset | None:
    """校验并定位 runtime 扩展资产；非法路径/未知扩展/未声明/越界文件一律返回 ``None``。"""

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
    from devtools.services import trust_store

    policy = trust_store.package_signature_policy()
    if not is_manifest_trusted(manifest, load_trusted_keys(base_dir), policy=policy):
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
