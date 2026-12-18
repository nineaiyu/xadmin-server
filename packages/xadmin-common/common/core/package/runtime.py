#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""清单运行时能力声明（``runtime``）的解析与校验。

``runtime`` 显式区分「runtime 插件形态可用能力」与「需要 Django-app 形态 / 重启的能力」：

- ``capabilities``：字符串数组，合法取值见 :data:`RUNTIME_CAPABILITIES`（保持声明顺序、不允许重复）；
  ``models`` / ``migrations`` 属 Django-app 形态能力，声明即报错并提示改用 ``backend.apps`` + 迁移；
- ``requiresRestart``：布尔值，缺省 ``False``；声明为 ``True`` 表示变更需重启宿主进程才生效；
- ``seeds``：声明式种子数组（``collection`` / ``file`` / 可选 ``keyField`` / 可选 ``overwrite``），
  启用插件时由宿主按声明顺序幂等灌入 ``context.storage``，文件为插件根内的安全相对路径；
- ``publicRoutes``：公开路由 pattern 数组，每项必须为以宿主保留前缀
  ``^/api/xadmin-ext/<package_id>/`` 开头的非空字符串（仅这些路由允许匿名访问）。

解析期（``load_package_manifest``）直接抛 :class:`PackageManifestError`（``XADM-PKG-102``）；
校验期（``validate_package_manifest``）以同样规则产出 ``Problem``，覆盖直接构造清单的场景。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from common.core.plugin.route_prefix import pattern_has_reserved_prefix

from .models import PackageManifest, PackageManifestError, RuntimeDeclaration, RuntimeSeedDeclaration

#: runtime 插件可声明能力（与 PluginContext 注册面 / runtime 扩展能力对齐，顺序即错误提示顺序）
RUNTIME_CAPABILITIES: tuple[str, ...] = (
    "routes",
    "menus",
    "storage",
    "extensions",
    "capabilities",
    "events",
    "i18n",
    "hooks",
    "frontend",
)
_RUNTIME_CAPABILITY_SET = frozenset(RUNTIME_CAPABILITIES)
#: 需要 Django-app 形态（backend.apps + 迁移）的能力：runtime 插件不支持
_UNSUPPORTED_CAPABILITIES = frozenset({"models", "migrations"})
_RUNTIME_KEYS = frozenset({"capabilities", "requiresRestart", "seeds", "publicRoutes"})
_PACKAGE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")
_PUBLIC_ROUTE_PREFIX = "/api/xadmin-ext"
_SEED_KEYS = frozenset({"collection", "file", "keyField", "overwrite"})
#: 种子 collection 最大长度（与 storage.validate_collection_name 一致）
_MAX_COLLECTION_LENGTH = 128
_DJANGO_APP_HINT = "runtime 插件不支持模型/迁移，请使用 Django-app 形态（backend.apps + 迁移）"


def _choices() -> str:
    return " / ".join(RUNTIME_CAPABILITIES)


def _unsupported_message(capability: str) -> str:
    return f"runtime.capabilities 声明了不支持的能力 {capability!r}：{_DJANGO_APP_HINT}"


def _invalid_message(capability: Any) -> str:
    return f"runtime.capabilities 中的 {capability!r} 不合法：仅支持 {_choices()}"


def _parse_capabilities(value: Any, path: Path) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise PackageManifestError(f"{path} 的 runtime.capabilities 必须是字符串数组", "XADM-PKG-102")
    capabilities: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise PackageManifestError(f"{path} 的 runtime.capabilities[{index}] 必须是字符串", "XADM-PKG-102")
        capability = item.strip()
        if capability in _UNSUPPORTED_CAPABILITIES:
            raise PackageManifestError(f"{path} 的 {_unsupported_message(capability)}", "XADM-PKG-102")
        if capability not in _RUNTIME_CAPABILITY_SET:
            raise PackageManifestError(
                f"{path} 的 runtime.capabilities[{index}] {item!r} 不合法：仅支持 {_choices()}",
                "XADM-PKG-102",
            )
        if capability in seen:
            raise PackageManifestError(f"{path} 的 runtime.capabilities 重复声明：{capability}", "XADM-PKG-102")
        seen.add(capability)
        capabilities.append(capability)
    return tuple(capabilities)


def is_safe_seed_file(value: Any) -> bool:
    """种子文件路径是否为安全相对路径（禁绝对路径、``..`` 段、反斜杠与空字节）。"""

    if not isinstance(value, str) or not value.strip():
        return False
    if "\x00" in value or "\\" in value:
        return False
    if value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        return False
    return ".." not in value.split("/")


def _seed_collection_error(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return "必须是非空字符串"
    if len(value) > _MAX_COLLECTION_LENGTH:
        return f"长度不能超过 {_MAX_COLLECTION_LENGTH}（当前 {len(value)}）"
    return None


def _parse_seed_entry(index: int, item: Any, path: Path) -> RuntimeSeedDeclaration:
    prefix = f"{path} 的 runtime.seeds[{index}]"
    if not isinstance(item, dict):
        raise PackageManifestError(f"{prefix} 必须是 JSON 对象", "XADM-PKG-102")
    unknown = sorted(set(item) - _SEED_KEYS)
    if unknown:
        raise PackageManifestError(f"{prefix} 包含未知字段：{'、'.join(unknown)}", "XADM-PKG-102")
    collection_error = _seed_collection_error(item.get("collection"))
    if collection_error:
        raise PackageManifestError(f"{prefix}.collection {collection_error}", "XADM-PKG-102")
    raw_file = item.get("file")
    if not is_safe_seed_file(raw_file):
        raise PackageManifestError(
            f"{prefix}.file {raw_file!r} 必须是安全的相对路径（禁绝对路径、'..'、反斜杠与空字节）",
            "XADM-PKG-102",
        )
    file_value = str(raw_file)
    key_field = item.get("keyField", "key")
    if not isinstance(key_field, str) or not key_field.strip():
        raise PackageManifestError(f"{prefix}.keyField 必须是非空字符串", "XADM-PKG-102")
    overwrite = item.get("overwrite", False)
    if not isinstance(overwrite, bool):
        raise PackageManifestError(f"{prefix}.overwrite 必须是布尔值", "XADM-PKG-102")
    return RuntimeSeedDeclaration(
        collection=item["collection"],
        file=file_value,
        key_field=key_field,
        overwrite=overwrite,
    )


def _parse_seeds(value: Any, path: Path) -> tuple[RuntimeSeedDeclaration, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise PackageManifestError(f"{path} 的 runtime.seeds 必须是数组", "XADM-PKG-102")
    return tuple(_parse_seed_entry(index, item, path) for index, item in enumerate(value))


def _public_route_error(package_id: Any, pattern: Any) -> str | None:
    """公开路由 pattern 校验：非空字符串且以 ``^/api/xadmin-ext/<package_id>/`` 开头。"""

    if not isinstance(pattern, str) or not pattern.strip():
        return "必须是非空字符串"
    if not isinstance(package_id, str) or not _PACKAGE_ID_PATTERN.match(package_id):
        return f"无法校验宿主保留前缀（package id {package_id!r} 不合法）"
    prefix = f"{_PUBLIC_ROUTE_PREFIX}/{package_id}/"
    if pattern_has_reserved_prefix(pattern, prefix):
        return None
    return f"必须使用宿主保留前缀 ^/api/xadmin-ext/{package_id}/，收到 {pattern!r}"


def _parse_public_routes(value: Any, path: Path, package_id: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise PackageManifestError(f"{path} 的 runtime.publicRoutes 必须是字符串数组", "XADM-PKG-102")
    routes: list[str] = []
    for index, item in enumerate(value):
        error = _public_route_error(package_id, item)
        if error:
            raise PackageManifestError(f"{path} 的 runtime.publicRoutes[{index}] {error}", "XADM-PKG-102")
        routes.append(str(item))
    return tuple(routes)


def parse_runtime(data: dict[str, Any], path: Path) -> RuntimeDeclaration:
    """解析 ``runtime`` 段（缺失或 null 视为空声明；未知字段拒收；能力保持声明顺序且去重校验）。"""

    raw = data.get("runtime")
    if raw is None:
        return RuntimeDeclaration()
    if not isinstance(raw, dict):
        raise PackageManifestError(f"{path} 的 runtime 必须是 JSON 对象", "XADM-PKG-102")
    unknown = sorted(set(raw) - _RUNTIME_KEYS)
    if unknown:
        raise PackageManifestError(f"{path} 的 runtime 包含未知字段：{'、'.join(unknown)}", "XADM-PKG-102")
    requires_restart = raw.get("requiresRestart")
    if requires_restart is None:
        requires_restart = False
    elif not isinstance(requires_restart, bool):
        raise PackageManifestError(f"{path} 的 runtime.requiresRestart 必须是布尔值", "XADM-PKG-102")
    capabilities = _parse_capabilities(raw.get("capabilities"), path)
    seeds = _parse_seeds(raw.get("seeds"), path)
    raw_id = data.get("id")
    package_id = raw_id.strip() if isinstance(raw_id, str) else raw_id
    public_routes = _parse_public_routes(raw.get("publicRoutes"), path, package_id)
    return RuntimeDeclaration(
        capabilities=capabilities,
        requires_restart=requires_restart,
        seeds=seeds,
        public_routes=public_routes,
    )


def _validate_seed(index: int, seed: Any, add: Any) -> None:
    prefix = f"runtime.seeds[{index}]"
    if not isinstance(seed, RuntimeSeedDeclaration):
        add("XADM-PKG-102", f"{prefix} 必须是 RuntimeSeedDeclaration")
        return
    collection_error = _seed_collection_error(seed.collection)
    if collection_error:
        add("XADM-PKG-102", f"{prefix}.collection {collection_error}")
    if not is_safe_seed_file(seed.file):
        add(
            "XADM-PKG-102",
            f"{prefix}.file {seed.file!r} 必须是安全的相对路径（禁绝对路径、'..'、反斜杠与空字节）",
        )
    if not isinstance(seed.key_field, str) or not seed.key_field.strip():
        add("XADM-PKG-102", f"{prefix}.keyField 必须是非空字符串")
    if not isinstance(seed.overwrite, bool):
        add("XADM-PKG-102", f"{prefix}.overwrite 必须是布尔值")


def validate_runtime(manifest: PackageManifest, add: Any) -> None:
    """校验运行时能力声明（非法能力 / 重复项 / 模型迁移提示 / ``requiresRestart`` / ``seeds``）。"""

    runtime = manifest.runtime
    if not isinstance(runtime.requires_restart, bool):
        add("XADM-PKG-102", f"runtime.requiresRestart {runtime.requires_restart!r} 必须是布尔值")
    seen: set[str] = set()
    for capability in runtime.capabilities:
        if isinstance(capability, str) and capability in _UNSUPPORTED_CAPABILITIES:
            add("XADM-PKG-102", _unsupported_message(capability))
            continue
        if not isinstance(capability, str) or capability not in _RUNTIME_CAPABILITY_SET:
            add("XADM-PKG-102", _invalid_message(capability))
            continue
        if capability in seen:
            add("XADM-PKG-102", f"runtime.capabilities 重复声明：{capability}")
            continue
        seen.add(capability)
    seeds = getattr(runtime, "seeds", ())
    if isinstance(seeds, (tuple, list)):
        for index, seed in enumerate(seeds):
            _validate_seed(index, seed, add)
    else:
        add("XADM-PKG-102", "runtime.seeds 必须是 RuntimeSeedDeclaration 序列")
    public_routes = getattr(runtime, "public_routes", ())
    if isinstance(public_routes, (tuple, list)):
        for index, pattern in enumerate(public_routes):
            error = _public_route_error(manifest.id, pattern)
            if error:
                add("XADM-PKG-102", f"runtime.publicRoutes[{index}] {error}")
    else:
        add("XADM-PKG-102", "runtime.publicRoutes 必须是字符串数组")


def runtime_requires_restart(manifest: PackageManifest) -> bool:
    """运行时是否需要重启宿主进程才生效。

    显式声明 ``runtime.requiresRestart`` 或清单带 Django-app 形态（``backend.apps`` 非空）时为 True：
    Django-app 形态的模型 / 迁移 / 种子需要宿主重启装配，不能仅靠 runtime 热重载。
    """

    return bool(manifest.runtime.requires_restart or manifest.backend.apps)
