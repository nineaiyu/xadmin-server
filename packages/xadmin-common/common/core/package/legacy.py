#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""Legacy 适配器：内置 Django app 与 v1 ``plugin.json`` 投影为 v2 ``PackageManifest``。"""

from __future__ import annotations

import sys
from collections.abc import Iterator, Sequence
from importlib import import_module
from pathlib import Path
from typing import Any

from common.core.plugin_manifest import (
    MANIFEST_FILENAME as LEGACY_PLUGIN_FILENAME,
)
from common.core.plugin_manifest import (
    PluginManifest,
    PluginManifestError,
    host_version,
    iter_manifest_files,
    load_manifest,
)
from common.settings_contract import kernel_setting
from common.utils import get_logger

from .manifest import MANIFEST_FILENAME, MANIFEST_SCHEMA_VERSION
from .models import (
    BackendDeclaration,
    ContractRef,
    ContractsDeclaration,
    DataDeclaration,
    FrontendDeclaration,
    ModuleDeclaration,
    PackageManifest,
)

logger = get_logger(__name__)

#: 内置 xadmin app（17 个）；后续由各自的 ``xadmin.json`` 取代，届时移除本清单
LEGACY_BUILTIN_APPS: tuple[str, ...] = (
    "ai",
    "approval",
    "audit",
    "captcha",
    "dataset",
    "demo",
    "demo_seed",
    "devtools",
    "file",
    "identity",
    "integrations",
    "message",
    "mfa",
    "notifications",
    "settings",
    "system",
    "task",
)


def _configured_app_labels() -> list[str]:
    raw = kernel_setting("XADMIN_APPS") or []
    if isinstance(raw, str):
        raw = [raw]
    labels: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        label = item.strip().split(".", 1)[0]
        if label and label not in labels:
            labels.append(label)
    return labels


def _app_path(config: Any) -> Path | None:
    value = getattr(config, "path", None)
    if not value:
        return None
    return Path(str(value))


def _app_label(config: Any) -> str:
    label = str(getattr(config, "label", "") or "")
    if label:
        return label
    name = str(getattr(config, "name", "") or "")
    return name.rsplit(".", 1)[-1]


def _app_verbose_name(config: Any, label: str) -> str:
    value = getattr(config, "verbose_name", None)
    return str(value) if value else label


def _app_description(config: Any) -> str:
    name = str(getattr(config, "name", "") or "")
    module = sys.modules.get(name)
    doc = getattr(module, "__doc__", "") or ""
    for line in str(doc).strip().splitlines():
        if line.strip():
            return line.strip()
    return ""


def _has_legacy_manifest(directory: Path | None) -> bool:
    if directory is None:
        return False
    return (directory / MANIFEST_FILENAME).is_file() or (directory / LEGACY_PLUGIN_FILENAME).is_file()


def _declaration_from_spec(spec: Any, owner: str) -> ModuleDeclaration:
    return ModuleDeclaration(
        id=str(getattr(spec, "id", "")),
        name=str(getattr(spec, "label", "") or getattr(spec, "id", "")),
        level=str(getattr(spec, "level", "optional") or "optional"),
        depends=tuple(str(item) for item in (getattr(spec, "depends", ()) or ())),
        routes=tuple(str(item) for item in (getattr(spec, "routes", ()) or ())),
        ws=tuple(str(item) for item in (getattr(spec, "ws_routes", ()) or ())),
        tasks=(),
        menus=tuple(str(item) for item in (getattr(spec, "menus", ()) or ())),
        permissions=tuple(str(item) for item in (getattr(spec, "permissions", ()) or ())),
        owner=str(getattr(spec, "owner", "") or owner),
    )


def _catalog_modules(label: str) -> list[ModuleDeclaration]:
    from common.core.modules import MODULES

    return [_declaration_from_spec(spec, label) for spec in MODULES if str(getattr(spec, "owner", "") or "") == label]


def _app_declared_modules(config: Any, label: str) -> list[ModuleDeclaration]:
    app_name = str(getattr(config, "name", "") or label)
    module_path = f"{app_name}.modules"
    try:
        module = import_module(module_path)
    except ModuleNotFoundError:
        return []
    except (ImportError, AttributeError) as exc:
        logger.warning("legacy app 模块声明加载失败，已跳过：%s (%s)", module_path, exc)
        return []
    declared = tuple(getattr(module, "MODULES", ()) or ())
    return [_declaration_from_spec(spec, label) for spec in declared if getattr(spec, "id", "")]


def _modules_for(config: Any | None, label: str) -> tuple[ModuleDeclaration, ...]:
    collected: list[ModuleDeclaration] = []
    seen: set[str] = set()
    sources = _catalog_modules(label)
    if config is not None:
        sources.extend(_app_declared_modules(config, label))
    for declaration in sources:
        if declaration.id in seen:
            continue
        seen.add(declaration.id)
        collected.append(declaration)
    return tuple(collected)


def _build_legacy_manifest(
    config: Any,
    label: str,
    version: str,
    directory: Path | None,
) -> PackageManifest:
    seeds = ("seeds",) if directory is not None and (directory / "seeds" / "manifest.json").is_file() else ()
    return PackageManifest(
        id=label,
        name=_app_verbose_name(config, label),
        version=version,
        schema_version=MANIFEST_SCHEMA_VERSION,
        kind="official",
        description=_app_description(config),
        host="",
        requires=(),
        contracts=ContractsDeclaration(),
        modules=_modules_for(config, label),
        backend=BackendDeclaration(apps=(label,)),
        frontend=FrontendDeclaration(),
        seeds=seeds,
        data=DataDeclaration(),
        root=directory or Path(),
    )


def legacy_builtin_manifests(app_configs: Sequence[Any] | None = None) -> list[PackageManifest]:
    """为已装配的 xadmin app 与 ``XADMIN_APPS`` 中未覆盖 app 派生 v2 清单。"""

    if app_configs is None:
        from django.apps import apps as django_apps

        app_configs = list(django_apps.get_app_configs())
    configured = _configured_app_labels()
    builtin = set(LEGACY_BUILTIN_APPS)
    configured_set = set(configured)
    version = host_version() or "0.0.0"
    manifests: list[PackageManifest] = []
    handled: set[str] = set()
    for config in app_configs:
        label = _app_label(config)
        if not label or label in handled:
            continue
        if label not in builtin and label not in configured_set:
            continue
        handled.add(label)
        directory = _app_path(config)
        if _has_legacy_manifest(directory):
            continue
        manifests.append(_build_legacy_manifest(config, label, version, directory))
    for label in configured:
        if label in handled:
            continue
        handled.add(label)
        manifests.append(_synthetic_manifest(label, version))
    return manifests


def _synthetic_manifest(label: str, version: str) -> PackageManifest:
    """``XADMIN_APPS`` 未装配 app 的最小派生（无目录/口径信息）。"""

    return PackageManifest(
        id=label,
        name=label,
        version=version,
        schema_version=MANIFEST_SCHEMA_VERSION,
        kind="official",
        modules=_modules_for(None, label),
        backend=BackendDeclaration(apps=(label,)),
        frontend=FrontendDeclaration(),
        data=DataDeclaration(),
        root=Path(),
    )


def v1_manifest_to_package(loaded: PluginManifest) -> PackageManifest:
    """按 v1 ``plugin.json`` 字段映射为 v2 ``PackageManifest``（不校验、不写盘）。"""

    extensions = ""
    if isinstance(loaded.frontend, dict):
        raw_extensions = loaded.frontend.get("extensions")
        if isinstance(raw_extensions, str):
            extensions = raw_extensions
    seeds = ("seeds",) if (loaded.root / "seeds").is_dir() else ()
    return PackageManifest(
        id=loaded.id,
        name=loaded.name,
        version=loaded.version,
        schema_version=MANIFEST_SCHEMA_VERSION,
        kind="third-party",
        description=loaded.description,
        host=loaded.host,
        requires=tuple(loaded.requires),
        contracts=ContractsDeclaration(
            provides=tuple(ContractRef(name=name, version="1") for name in loaded.contracts),
        ),
        modules=tuple(ModuleDeclaration(id=module_id, level="optional") for module_id in loaded.modules),
        backend=BackendDeclaration(apps=tuple(loaded.apps)),
        frontend=FrontendDeclaration(mode="bundled", extensions=extensions),
        seeds=seeds,
        data=DataDeclaration(),
        root=loaded.root,
    )


def iter_legacy_v1_manifests() -> Iterator[tuple[str, Path, PackageManifest]]:
    """遍历可发现的 v1 ``plugin.json``：产出 ``(入口名, 清单路径, v2 清单)``。"""

    for label, path in iter_manifest_files():
        try:
            loaded = load_manifest(path)
        except PluginManifestError as exc:
            logger.warning("v1 插件清单 %s 解析失败，已跳过：%s", path, exc)
            continue
        yield label, path, v1_manifest_to_package(loaded)


def legacy_v1_manifests() -> list[PackageManifest]:
    """全部可发现的 v1 ``plugin.json`` 映射为 v2 清单。"""

    return [manifest for _label, _path, manifest in iter_legacy_v1_manifests()]
