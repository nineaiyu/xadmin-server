#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""包信任等级（宿主判定，清单自声明不参与授权）.

``xadmin.json`` 里的 ``kind: "official"`` 由包清单自声明，可被第三方改写，不能作为
授权依据。信任等级改由宿主判定：

- :class:`TrustLevel`：``builtin``（内置 / 官方）、``verified``（宿主显式信任的第三方）、
  ``unverified``（其余，默认）；
- :class:`TrustResolver`：按宿主配置的包 id 集合与官方目录集合解析信任等级，清单
  ``kind`` 完全不参与；扫描收集的官方 id 与官方目录绑定（仅凭清单自声明同名 id 不能提权），
  显式配置的 id 才可单独命中；目录命中时清单 id 须属官方集合；
- :func:`default_trust_resolver`：按官方包 id 白名单扫描 ``settings.PROJECT_DIR`` 下的官方包清单
  （``<project_dir>/*/xadmin.json`` 与 ``<project_dir>/packages/*/*/xadmin.json``，目录名与
  清单 id 均须命中白名单）收集官方 id 与目录，并用环境变量 ``XADMIN_OFFICIAL_PACKAGES``
  （逗号分隔 id）追加显式官方 id；Django 未配置 / 无清单 / 清单损坏时按空解析器容错返回。

本模块导入期不读取 Django settings，也不导入任何业务 app。
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from enum import StrEnum
from pathlib import Path
from typing import Any

from .assembly import OFFICIAL_PACKAGE_IDS, official_manifest_files
from .manifest import load_package_manifest

#: 追加官方包 id 的环境变量（逗号分隔）
OFFICIAL_PACKAGES_ENV = "XADMIN_OFFICIAL_PACKAGES"


class TrustLevel(StrEnum):
    """宿主判定的包信任等级。"""

    BUILTIN = "builtin"
    VERIFIED = "verified"
    UNVERIFIED = "unverified"


def _manifest_id(manifest: Any) -> str:
    value = getattr(manifest, "id", "")
    return value.strip() if isinstance(value, str) else ""


def _normalize_ids(values: Iterable[str]) -> frozenset[str]:
    result: set[str] = set()
    for raw in values:
        if raw is None:
            continue
        text = str(raw).strip()
        if text:
            result.add(text)
    return frozenset(result)


def _normalize_paths(values: Iterable[str | Path]) -> tuple[Path, ...]:
    result: list[Path] = []
    for raw in values:
        if raw is None:
            continue
        text = str(raw).strip()
        if not text:
            continue
        try:
            resolved = Path(text).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if resolved not in result:
            result.append(resolved)
    return tuple(result)


class TrustResolver:
    """信任等级解析器：只有宿主配置的 id / 路径才被认定为 builtin 或 verified。

    - ``official_ids`` 是宿主显式信任的官方包 id（id 命中即 ``builtin``）；
    - ``official_paths`` 是宿主声明的官方清单目录（清单根目录位于目录内且 id 属官方集合时
      ``builtin``）；
    - ``path_bound_ids`` 是可经官方目录确认的官方 id（默认解析器从扫描到的官方清单收集）：
      仅凭清单自声明的同名 id 命中不会提权，还必须清单位于官方目录内。
    """

    def __init__(
        self,
        *,
        official_ids: Iterable[str] = (),
        official_paths: Iterable[str | Path] = (),
        verified_ids: Iterable[str] = (),
        path_bound_ids: Iterable[str] = (),
    ) -> None:
        self._official_ids = _normalize_ids(official_ids)
        self._path_bound_ids = _normalize_ids(path_bound_ids) | self._official_ids
        self._official_paths = _normalize_paths(official_paths)
        self._verified_ids = _normalize_ids(verified_ids)

    @property
    def official_ids(self) -> frozenset[str]:
        return self._official_ids | self._path_bound_ids

    @property
    def path_bound_ids(self) -> frozenset[str]:
        return self._path_bound_ids - self._official_ids

    @property
    def official_paths(self) -> tuple[Path, ...]:
        return self._official_paths

    @property
    def verified_ids(self) -> frozenset[str]:
        return self._verified_ids

    def with_extra(
        self,
        *,
        official_ids: Iterable[str] = (),
        official_paths: Iterable[str | Path] = (),
    ) -> TrustResolver:
        """追加显式宿主官方 id / 路径，保留既有路径绑定 id 与已验证集合。"""

        extra_ids = _normalize_ids(official_ids)
        return TrustResolver(
            official_ids=self._official_ids | extra_ids,
            path_bound_ids=self._path_bound_ids - extra_ids,
            official_paths=(*self._official_paths, *tuple(official_paths)),
            verified_ids=self._verified_ids,
        )

    def resolve(self, manifest: Any) -> TrustLevel:
        """解析清单的信任等级（清单 ``kind`` 不参与判定）。"""

        package_id = _manifest_id(manifest)
        if package_id and package_id in self._official_ids:
            return TrustLevel.BUILTIN
        if self._in_official_path(manifest):
            return TrustLevel.BUILTIN
        if package_id and package_id in self._verified_ids:
            return TrustLevel.VERIFIED
        return TrustLevel.UNVERIFIED

    def _in_official_path(self, manifest: Any) -> bool:
        if not self._official_paths:
            return False
        package_id = _manifest_id(manifest)
        if self._path_bound_ids and (not package_id or package_id not in self._path_bound_ids):
            return False
        root = getattr(manifest, "root", None)
        if root is None:
            return False
        text = str(root).strip()
        if text in ("", "."):
            return False
        try:
            candidate = Path(root).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            return False
        return any(candidate == base or candidate.is_relative_to(base) for base in self._official_paths)


def _project_dir(project_dir: str | Path | None) -> Path | None:
    if project_dir is not None:
        text = str(project_dir).strip()
        return Path(text) if text else None
    try:
        from django.core.exceptions import ImproperlyConfigured

        from common.settings_contract import kernel_required_setting

        value = kernel_required_setting("PROJECT_DIR")
    except (ImproperlyConfigured, ImportError):  # Django 未配置 / 必给键缺失时按无官方包处理（默认拒绝）
        return None
    return Path(value) if value else None


def _official_manifest_entries(
    base: Path,
    *,
    official_ids: Iterable[str] = OFFICIAL_PACKAGE_IDS,
) -> tuple[frozenset[str], tuple[Path, ...]]:
    """扫描白名单官方包清单，返回（官方 id 集合, 官方清单所在目录集合）。"""

    allowed = _normalize_ids(official_ids)
    if not allowed:
        return frozenset(), ()
    try:
        files = official_manifest_files(base, official_ids=allowed)
    except OSError:
        return frozenset(), ()
    ids: set[str] = set()
    paths: list[Path] = []
    for path in files:
        try:
            manifest = load_package_manifest(path)
        except (OSError, ValueError):
            continue
        package_id = _manifest_id(manifest)
        if not package_id or package_id not in allowed:
            continue
        try:
            parent = path.parent.resolve()
        except (OSError, RuntimeError):
            parent = path.parent
        if parent not in paths:
            paths.append(parent)
        ids.add(package_id)
    return frozenset(ids), tuple(paths)


def _env_official_ids() -> frozenset[str]:
    raw = os.environ.get(OFFICIAL_PACKAGES_ENV, "")
    return _normalize_ids(raw.split(","))


def default_trust_resolver(
    project_dir: str | Path | None = None,
    *,
    official_ids: Iterable[str] = OFFICIAL_PACKAGE_IDS,
) -> TrustResolver:
    """默认信任解析器：白名单官方包清单 id / 目录 + ``XADMIN_OFFICIAL_PACKAGES`` 追加。"""

    base = _project_dir(project_dir)
    ids: frozenset[str] = frozenset()
    official_paths: tuple[Path, ...] = ()
    if base is not None:
        ids, official_paths = _official_manifest_entries(base, official_ids=official_ids)
    return TrustResolver(
        official_ids=_env_official_ids(),
        path_bound_ids=ids,
        official_paths=official_paths,
    )


def resolve_trust_level(manifest: Any, resolver: TrustResolver | None = None) -> TrustLevel:
    """解析清单信任等级（未传解析器时使用默认解析器）。"""

    return (resolver if resolver is not None else default_trust_resolver()).resolve(manifest)


def trust_level_for_signature(
    verified: bool,
    resolver: TrustResolver | None = None,
    manifest: Any = None,
) -> TrustLevel:
    """按签名验签结果与宿主解析器推导信任等级（已验签即 ``verified``）。"""

    if verified:
        return TrustLevel.VERIFIED
    if resolver is not None and manifest is not None:
        return resolver.resolve(manifest)
    return TrustLevel.UNVERIFIED
