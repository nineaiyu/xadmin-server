#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""v1 ``plugin.json`` → v2 ``xadmin.json`` 的字段映射与校验前构造（纯函数，无 IO）。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from common.core.package import (
    MANIFEST_SCHEMA_VERSION,
    BackendDeclaration,
    ContractRef,
    ContractsDeclaration,
    DataDeclaration,
    FrontendDeclaration,
    ModuleDeclaration,
    ModuleFrontendDeclaration,
    PackageManifest,
    Problem,
    SandboxDeclaration,
)

from .package_adopt import default_host_range, default_sdk_ranges

_MODULE_KEYS = frozenset(
    {"id", "name", "level", "depends", "routes", "ws", "tasks", "menus", "permissions", "owner", "note", "frontend"}
)
_MODULE_FRONTEND_KEYS = frozenset({"views", "api", "i18n"})
_BACKEND_KEYS = frozenset({"apps", "settingsSchema"})
_FRONTEND_KEYS = frozenset({"package", "mode", "i18n", "contributions", "extensions"})
_SANDBOX_INT_FIELDS: dict[str, tuple[str, int, int]] = {
    "timeoutMs": ("timeout_ms", 5000, 1),
    "maxConcurrency": ("max_concurrency", 4, 1),
    "circuitBreakerThreshold": ("circuit_breaker_threshold", 5, 1),
    "resetMs": ("reset_ms", 30000, 1),
    "memoryMb": ("memory_mb", 0, 0),
    "cpuSeconds": ("cpu_seconds", 0, 0),
}
_SANDBOX_KEYS = frozenset({"mode"} | set(_SANDBOX_INT_FIELDS))
_TOP_LEVEL_TARGETS = {
    "id": "id",
    "name": "name",
    "version": "version",
    "description": "description",
    "kind": "kind",
    "host": "host",
    "sdk": "sdk",
    "apps": "backend.apps",
    "backend": "backend",
    "modules": "modules",
    "frontend": "frontend",
    "seeds": "seeds",
    "contracts": "contracts",
    "requires": "requires",
    "permissions": "permissions",
    "sandbox": "sandbox",
}


class MigrateError(ValueError):
    """v1 清单缺失 / 非法 / 字段类型不符（携带结构化 Problem）。"""

    def __init__(self, code: str, message: str, path: str = "") -> None:
        super().__init__(message)
        self.problem = Problem(code=code, message=message, path=path)


@dataclass(frozen=True)
class MigrateOutcome:
    """一次 v1 → v2 转换结果：清单 + 字段映射摘要 + 告警。"""

    manifest: PackageManifest
    diff: dict[str, str]
    warnings: tuple[str, ...]


# ---------------------------------------------------------------- 基础取值


def _required_str(data: dict[str, Any], key: str, file: Path, *, context: str = "") -> str:
    value = data.get(key)
    label = f"{context}.{key}" if context else key
    if not isinstance(value, str) or not value.strip():
        raise MigrateError("XADM-PKG-102", f"{file} 缺少必填字段 {label}（非空字符串）", str(file))
    return value.strip()


def _optional_str(data: dict[str, Any], key: str, file: Path, default: str = "") -> str:
    value = data.get(key)
    if value is None:
        return default
    if not isinstance(value, str):
        raise MigrateError("XADM-PKG-102", f"{file} 的 {key} 必须是字符串", str(file))
    return value.strip()


def _str_list(value: Any, context: str, file: Path) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise MigrateError("XADM-PKG-102", f"{file} 的 {context} 必须是字符串数组", str(file))
    return tuple(item.strip() for item in value)


# ---------------------------------------------------------------- 字段映射


def _resolve_host(data: dict[str, Any], file: Path, warnings: list[str]) -> str:
    host = _optional_str(data, "host", file)
    if host:
        return host
    fallback = default_host_range()
    warnings.append(f"v1 缺少 host，已补默认兼容区间 {fallback}")
    return fallback


def _resolve_sdk(data: dict[str, Any], file: Path, warnings: list[str]) -> tuple[str, str]:
    backend_default, frontend_default = default_sdk_ranges()
    raw = data.get("sdk")
    if raw is None:
        warnings.append(f"v1 缺少 sdk，已补默认兼容区间 backend={backend_default}、frontend={frontend_default}")
        return backend_default, frontend_default
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            warnings.append(
                f"v1 sdk 为空字符串，已补默认兼容区间 backend={backend_default}、frontend={frontend_default}"
            )
            return backend_default, frontend_default
        warnings.append("v1 sdk 为字符串，已映射为 sdk.backend，并补默认 sdk.frontend")
        return text, frontend_default
    if not isinstance(raw, dict):
        raise MigrateError("XADM-PKG-102", f"{file} 的 sdk 必须是字符串或 JSON 对象", str(file))
    for key in sorted(set(raw) - {"backend", "frontend"}):
        warnings.append(f"v1 sdk 的字段 {key} 未映射（已忽略）")
    backend_raw = raw.get("backend")
    frontend_raw = raw.get("frontend")
    if backend_raw is not None and not isinstance(backend_raw, str):
        raise MigrateError("XADM-PKG-102", f"{file} 的 sdk.backend 必须是字符串", str(file))
    if frontend_raw is not None and not isinstance(frontend_raw, str):
        raise MigrateError("XADM-PKG-102", f"{file} 的 sdk.frontend 必须是字符串", str(file))
    backend = (backend_raw or "").strip()
    frontend = (frontend_raw or "").strip()
    if not backend:
        backend = backend_default
        warnings.append(f"v1 缺少 sdk.backend，已补默认兼容区间 {backend_default}")
    if not frontend:
        frontend = frontend_default
        warnings.append(f"v1 缺少 sdk.frontend，已补默认值 {frontend_default}")
    return backend, frontend


def _parse_backend_declaration(
    data: dict[str, Any], file: Path, plugin_id: str, warnings: list[str]
) -> BackendDeclaration:
    raw_backend = data.get("backend")
    backend: dict[str, Any] = {}
    apps_source = data.get("apps")
    if raw_backend is not None:
        if isinstance(raw_backend, dict):
            backend = raw_backend
        elif isinstance(raw_backend, list):
            if apps_source is None:
                apps_source = raw_backend
            else:
                warnings.append("v1 同时声明 apps 与 backend 列表，已以 apps 为准")
        else:
            raise MigrateError("XADM-PKG-102", f"{file} 的 backend 必须是 JSON 对象或字符串数组", str(file))
    for key in sorted(set(backend) - _BACKEND_KEYS):
        warnings.append(f"v1 backend 的字段 {key} 未映射（已忽略）")
    backend_apps = backend.get("apps")
    if apps_source is not None:
        apps = _str_list(apps_source, "apps", file)
        if backend_apps is not None and _str_list(backend_apps, "backend.apps", file) != apps:
            warnings.append("v1 同时声明 apps 与 backend.apps 且不一致，已以 apps 为准")
    else:
        apps = _str_list(backend_apps, "backend.apps", file)
    if not apps:
        fallback = plugin_id.replace("-", "_")
        apps = (fallback,)
        warnings.append(f"v1 缺少 apps，已按 id 回落为 [{fallback}]")
    raw_schema = backend.get("settingsSchema")
    if raw_schema is not None and not isinstance(raw_schema, str):
        raise MigrateError("XADM-PKG-102", f"{file} 的 backend.settingsSchema 必须是字符串", str(file))
    return BackendDeclaration(apps=apps, settings_schema=(raw_schema or "").strip())


def _module_frontend(value: Any, context: str, file: Path, warnings: list[str]) -> ModuleFrontendDeclaration:
    if value is None:
        return ModuleFrontendDeclaration()
    if not isinstance(value, dict):
        raise MigrateError("XADM-PKG-102", f"{file} 的 {context}.frontend 必须是 JSON 对象", str(file))
    for key in sorted(set(value) - _MODULE_FRONTEND_KEYS):
        warnings.append(f"v1 {context}.frontend 的字段 {key} 未映射（已忽略）")
    return ModuleFrontendDeclaration(
        views=_str_list(value.get("views"), f"{context}.frontend.views", file),
        api=_str_list(value.get("api"), f"{context}.frontend.api", file),
        i18n=_str_list(value.get("i18n"), f"{context}.frontend.i18n", file),
    )


def _parse_module(item: dict[str, Any], index: int, file: Path, warnings: list[str]) -> ModuleDeclaration:
    context = f"modules[{index}]"
    for key in sorted(set(item) - _MODULE_KEYS):
        warnings.append(f"v1 {context} 的字段 {key} 未映射（已忽略）")
    module_id = _required_str(item, "id", file, context=context)
    name = _optional_str(item, "name", file, default=module_id) or module_id
    level = _optional_str(item, "level", file) or "optional"
    return ModuleDeclaration(
        id=module_id,
        name=name,
        level=level,
        depends=_str_list(item.get("depends"), f"{context}.depends", file),
        routes=_str_list(item.get("routes"), f"{context}.routes", file),
        ws=_str_list(item.get("ws"), f"{context}.ws", file),
        tasks=_str_list(item.get("tasks"), f"{context}.tasks", file),
        menus=_str_list(item.get("menus"), f"{context}.menus", file),
        permissions=_str_list(item.get("permissions"), f"{context}.permissions", file),
        owner=_optional_str(item, "owner", file),
        note=_optional_str(item, "note", file),
        frontend=_module_frontend(item.get("frontend"), context, file, warnings),
    )


def _parse_modules(value: Any, file: Path, warnings: list[str]) -> tuple[ModuleDeclaration, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise MigrateError("XADM-PKG-102", f"{file} 的 modules 必须是数组", str(file))
    modules: list[ModuleDeclaration] = []
    for index, item in enumerate(value):
        if isinstance(item, str):
            module_id = item.strip()
            if not module_id:
                raise MigrateError("XADM-PKG-102", f"{file} 的 modules[{index}] 不能为空", str(file))
            modules.append(ModuleDeclaration(id=module_id, name=module_id, level="optional"))
        elif isinstance(item, dict):
            modules.append(_parse_module(item, index, file, warnings))
        else:
            raise MigrateError(
                "XADM-PKG-102",
                f"{file} 的 modules[{index}] 必须是字符串或 JSON 对象",
                str(file),
            )
    return tuple(modules)


def _parse_frontend(value: Any, file: Path, warnings: list[str]) -> FrontendDeclaration:
    if value is None:
        return FrontendDeclaration(mode="bundled")
    if isinstance(value, str):
        return FrontendDeclaration(mode="bundled", extensions=value.strip())
    if not isinstance(value, dict):
        raise MigrateError("XADM-PKG-102", f"{file} 的 frontend 必须是字符串或 JSON 对象", str(file))
    for key in sorted(set(value) - _FRONTEND_KEYS):
        warnings.append(f"v1 frontend 的字段 {key} 未映射（已忽略）")
    fields: dict[str, str] = {}
    for key in sorted(_FRONTEND_KEYS):
        raw = value.get(key)
        if raw is None:
            continue
        if not isinstance(raw, str):
            raise MigrateError("XADM-PKG-102", f"{file} 的 frontend.{key} 必须是字符串", str(file))
        fields[key] = raw.strip()
    return FrontendDeclaration(
        package=fields.get("package", ""),
        mode=fields.get("mode", "") or "bundled",
        i18n=fields.get("i18n", ""),
        contributions=fields.get("contributions", ""),
        extensions=fields.get("extensions", ""),
    )


def _parse_contract_refs(value: Any, context: str, file: Path) -> tuple[ContractRef, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise MigrateError("XADM-PKG-102", f"{file} 的 {context} 必须是数组", str(file))
    refs: list[ContractRef] = []
    for index, item in enumerate(value):
        label = f"{context}[{index}]"
        if isinstance(item, str):
            name = item.strip()
            if not name:
                raise MigrateError("XADM-PKG-102", f"{file} 的 {label} 不能为空", str(file))
            refs.append(ContractRef(name=name, version="1"))
            continue
        if not isinstance(item, dict):
            raise MigrateError("XADM-PKG-102", f"{file} 的 {label} 必须是字符串或 JSON 对象", str(file))
        unknown = sorted(set(item) - {"name", "version"})
        if unknown:
            raise MigrateError(
                "XADM-PKG-102",
                f"{file} 的 {label} 包含未知字段：{'、'.join(unknown)}",
                str(file),
            )
        name = _required_str(item, "name", file, context=label)
        version = _optional_str(item, "version", file, default="1") or "1"
        refs.append(ContractRef(name=name, version=version))
    return tuple(refs)


def _parse_contracts(value: Any, file: Path, warnings: list[str]) -> ContractsDeclaration:
    if value is None:
        return ContractsDeclaration()
    if isinstance(value, list):
        return ContractsDeclaration(provides=_parse_contract_refs(value, "contracts", file))
    if isinstance(value, dict):
        for key in sorted(set(value) - {"provides", "requires"}):
            warnings.append(f"v1 contracts 的字段 {key} 未映射（已忽略）")
        return ContractsDeclaration(
            provides=_parse_contract_refs(value.get("provides"), "contracts.provides", file),
            requires=_parse_contract_refs(value.get("requires"), "contracts.requires", file),
        )
    raise MigrateError("XADM-PKG-102", f"{file} 的 contracts 必须是字符串数组或 JSON 对象", str(file))


_SANDBOX_INPROCESS_WARNING = (
    "已默认 sandbox.mode=inprocess；严格模式下第三方 inprocess 需管理员 "
    "`xadmin package inprocess-opt-in <id>` 授权，或显式改为 subprocess 沙箱"
)


def _parse_sandbox(value: Any, file: Path, warnings: list[str]) -> SandboxDeclaration:
    if value is None:
        warnings.append(f"v1 缺少 sandbox，{_SANDBOX_INPROCESS_WARNING}")
        return SandboxDeclaration()
    if not isinstance(value, dict):
        raise MigrateError("XADM-PKG-102", f"{file} 的 sandbox 必须是 JSON 对象", str(file))
    for key in sorted(set(value) - _SANDBOX_KEYS):
        warnings.append(f"v1 sandbox 的字段 {key} 未映射（已忽略）")
    defaults = SandboxDeclaration()
    raw_mode = value.get("mode")
    if raw_mode is None:
        mode = defaults.mode
        if mode == "inprocess":
            warnings.append(f"v1 sandbox 未声明 mode，{_SANDBOX_INPROCESS_WARNING}")
    elif not isinstance(raw_mode, str):
        raise MigrateError("XADM-PKG-102", f"{file} 的 sandbox.mode 必须是字符串", str(file))
    else:
        mode = raw_mode.strip() or defaults.mode
        if not raw_mode.strip() and mode == "inprocess":
            warnings.append(f"v1 sandbox.mode 为空，{_SANDBOX_INPROCESS_WARNING}")
    ints: dict[str, int] = {}
    for source_key, (field_name, fallback, minimum) in _SANDBOX_INT_FIELDS.items():
        raw = value.get(source_key)
        if raw is None:
            ints[field_name] = fallback
            continue
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise MigrateError("XADM-PKG-102", f"{file} 的 sandbox.{source_key} 必须是整数", str(file))
        if raw < minimum:
            label = "非负整数" if minimum == 0 else "正整数"
            raise MigrateError(
                "XADM-PKG-102",
                f"{file} 的 sandbox.{source_key} 必须是{label}，得到 {raw}",
                str(file),
            )
        ints[field_name] = raw
    return SandboxDeclaration(
        mode=mode,
        timeout_ms=ints["timeout_ms"],
        max_concurrency=ints["max_concurrency"],
        circuit_breaker_threshold=ints["circuit_breaker_threshold"],
        reset_ms=ints["reset_ms"],
        memory_mb=ints["memory_mb"],
        cpu_seconds=ints["cpu_seconds"],
    )


def _parse_seeds(data: dict[str, Any], source_file: Path, file: Path, warnings: list[str]) -> tuple[str, ...]:
    raw = data.get("seeds")
    if raw is not None:
        return _str_list(raw, "seeds", file)
    if (source_file.parent / "seeds").is_dir():
        warnings.append("v1 缺少 seeds，检测到包目录存在 seeds/，已补 seeds")
        return ("seeds",)
    return ()


def _build_diff(data: dict[str, Any], warnings: list[str]) -> dict[str, str]:
    diff: dict[str, str] = {}
    for key, value in data.items():
        target = _TOP_LEVEL_TARGETS.get(key)
        if target is None:
            diff[key] = "dropped"
            warnings.append(f"v1 字段 {key} 未映射（已忽略）")
        elif key == "contracts" and isinstance(value, list):
            diff[key] = "contracts.provides"
        else:
            diff[key] = target
    return diff


def parse_v1_manifest(data: dict[str, Any], source_file: Path) -> MigrateOutcome:
    file = source_file
    warnings: list[str] = []
    plugin_id = _required_str(data, "id", file)
    name = _required_str(data, "name", file)
    version = _required_str(data, "version", file)
    description = _optional_str(data, "description", file)
    kind = _optional_str(data, "kind", file, default="third-party") or "third-party"
    host = _resolve_host(data, file, warnings)
    sdk_backend, sdk_frontend = _resolve_sdk(data, file, warnings)
    backend = _parse_backend_declaration(data, file, plugin_id, warnings)
    modules = _parse_modules(data.get("modules"), file, warnings)
    frontend = _parse_frontend(data.get("frontend"), file, warnings)
    contracts = _parse_contracts(data.get("contracts"), file, warnings)
    requires = _str_list(data.get("requires"), "requires", file)
    seeds = _parse_seeds(data, source_file, file, warnings)
    permissions = _str_list(data.get("permissions"), "permissions", file)
    sandbox = _parse_sandbox(data.get("sandbox"), file, warnings)
    diff = _build_diff(data, warnings)
    manifest = PackageManifest(
        id=plugin_id,
        name=name,
        version=version,
        schema_version=MANIFEST_SCHEMA_VERSION,
        kind=kind,
        description=description,
        host=host,
        sdk_backend=sdk_backend,
        sdk_frontend=sdk_frontend,
        requires=requires,
        contracts=contracts,
        modules=modules,
        backend=backend,
        frontend=frontend,
        seeds=seeds,
        data=DataDeclaration(),
        permissions=permissions,
        sandbox=sandbox,
        root=source_file.parent,
    )
    return MigrateOutcome(manifest=manifest, diff=diff, warnings=tuple(warnings))
