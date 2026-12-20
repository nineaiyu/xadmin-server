#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一包清单（``xadmin.json``）的加载与解析（字段定义 / 校验按域拆分）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .frontend import parse_module_frontend
from .manifest_checks import validate_package_manifest as validate_package_manifest
from .manifest_fields import (
    ASSEMBLIES as ASSEMBLIES,
)
from .manifest_fields import (
    BACKEND_KEYS,
    CONTRACT_REF_KEYS,
    CONTRACTS_KEYS,
    DATA_KEYS,
    FRONTEND_KEYS,
    MODULE_KEYS,
    SDK_KEYS,
    TOP_LEVEL_KEYS,
    backend_rule_problems,
    optional_object,
    optional_text,
    reject_unknown,
    required_text,
    string_list,
)
from .manifest_fields import (
    MANIFEST_FILENAME as MANIFEST_FILENAME,
)
from .manifest_fields import (
    MANIFEST_SCHEMA_VERSION as MANIFEST_SCHEMA_VERSION,
)
from .manifest_fields import (
    PACKAGE_ENTRY_POINT_GROUP as PACKAGE_ENTRY_POINT_GROUP,
)
from .manifest_fields import (
    host_version as host_version,
)
from .models import (
    BackendDeclaration,
    ContractRef,
    ContractsDeclaration,
    DataDeclaration,
    FrontendDeclaration,
    ModuleDeclaration,
    PackageManifest,
)
from .models import PackageManifestError as PackageManifestError
from .runtime import parse_runtime
from .security import parse_permissions, parse_sandbox

#: 兼容按私有名访问顶层键集合（守护测试对账 JSON Schema）
_TOP_LEVEL_KEYS = TOP_LEVEL_KEYS
_SDK_KEYS = SDK_KEYS
_CONTRACTS_KEYS = CONTRACTS_KEYS
_CONTRACT_REF_KEYS = CONTRACT_REF_KEYS
_MODULE_KEYS = MODULE_KEYS
_BACKEND_KEYS = BACKEND_KEYS
_FRONTEND_KEYS = FRONTEND_KEYS
_DATA_KEYS = DATA_KEYS


# ---------------------------------------------------------------- 加载辅助


def _manifest_file(path: Path) -> Path:
    if path.is_file():
        return path
    if not path.exists():
        raise PackageManifestError(f"{path} 不存在，未找到 {MANIFEST_FILENAME}", "XADM-PKG-101")
    candidate = path / MANIFEST_FILENAME
    if candidate.is_file():
        return candidate
    nested = sorted(path.glob(f"*/{MANIFEST_FILENAME}")) if path.is_dir() else []
    if len(nested) == 1:
        return nested[0]
    if len(nested) > 1:
        names = "、".join(item.parent.name for item in nested)
        raise PackageManifestError(
            f"{path} 下存在多个 {MANIFEST_FILENAME}（候选：{names}），请传入包目录或清单文件本身",
            "XADM-PKG-101",
        )
    raise PackageManifestError(f"{path} 下未找到 {MANIFEST_FILENAME}", "XADM-PKG-101")


def _read_json(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PackageManifestError(f"无法读取 {path}：{exc}", "XADM-PKG-101") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PackageManifestError(f"{path} 不是合法 JSON：{exc}", "XADM-PKG-101") from exc
    if not isinstance(data, dict):
        raise PackageManifestError(f"{path} 顶层必须是 JSON 对象", "XADM-PKG-102")
    return data


def _contract_refs(container: dict[str, Any], key: str, path: Path) -> tuple[ContractRef, ...]:
    value = container.get(key)
    if value is None:
        return ()
    if not isinstance(value, list):
        raise PackageManifestError(f"{path} 的 contracts.{key} 必须是数组", "XADM-PKG-102")
    refs: list[ContractRef] = []
    for index, item in enumerate(value):
        context = f"contracts.{key}[{index}]"
        if not isinstance(item, dict):
            raise PackageManifestError(f"{path} 的 {context} 必须是 JSON 对象", "XADM-PKG-102")
        reject_unknown(item, CONTRACT_REF_KEYS, context, path)
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise PackageManifestError(f"{path} 的 {context} 缺少必填字段 name", "XADM-PKG-102")
        version = item.get("version", "1")
        if version is None:
            version = "1"
        if not isinstance(version, str):
            raise PackageManifestError(f"{path} 的 {context}.version 必须是字符串", "XADM-PKG-102")
        refs.append(ContractRef(name=name.strip(), version=version.strip() or "1"))
    return tuple(refs)


def _parse_module(item: Any, index: int, path: Path) -> ModuleDeclaration:
    context = f"modules[{index}]"
    if not isinstance(item, dict):
        raise PackageManifestError(f"{path} 的 {context} 必须是 JSON 对象", "XADM-PKG-102")
    reject_unknown(item, MODULE_KEYS, context, path)
    module_id = required_text(item, "id", path)
    raw_name = item.get("name")
    if raw_name is None:
        name = module_id
    elif not isinstance(raw_name, str):
        raise PackageManifestError(f"{path} 的 {context}.name 必须是字符串", "XADM-PKG-102")
    else:
        name = raw_name.strip() or module_id
    return ModuleDeclaration(
        id=module_id,
        name=name,
        label_key=optional_text(item, "labelKey", path),
        level=optional_text(item, "level", path, "optional") or "optional",
        depends=string_list(item, "depends", path),
        routes=string_list(item, "routes", path),
        ws=string_list(item, "ws", path),
        tasks=string_list(item, "tasks", path),
        menus=string_list(item, "menus", path),
        permissions=string_list(item, "permissions", path),
        owner=optional_text(item, "owner", path),
        note=optional_text(item, "note", path),
        frontend=parse_module_frontend(item, context, path),
        impact_tables=string_list(item, "impactTables", path),
    )


def _parse_modules(data: dict[str, Any], path: Path) -> tuple[ModuleDeclaration, ...]:
    value = data.get("modules")
    if value is None:
        return ()
    if not isinstance(value, list):
        raise PackageManifestError(f"{path} 的 modules 必须是数组", "XADM-PKG-102")
    return tuple(_parse_module(item, index, path) for index, item in enumerate(value))


def _parse_backend(data: dict[str, Any], path: Path) -> BackendDeclaration:
    backend = optional_object(data, "backend", path)
    reject_unknown(backend, BACKEND_KEYS, "backend", path)
    assembly = optional_text(backend, "assembly", path, "manual") or "manual"
    apps = string_list(backend, "apps", path)
    app_configs = string_list(backend, "appConfigs", path)
    raw_order = backend.get("order", 0)
    order = 0 if raw_order is None else raw_order
    problems = backend_rule_problems(apps=apps, app_configs=app_configs, assembly=assembly, order=order)
    if problems:
        code, message = problems[0]
        raise PackageManifestError(f"{path} 的 {message}", code)
    return BackendDeclaration(
        apps=apps,
        settings_schema=optional_text(backend, "settingsSchema", path),
        app_configs=app_configs,
        assembly=assembly,
        order=int(order),
    )


def _parse_frontend(data: dict[str, Any], path: Path) -> FrontendDeclaration:
    frontend = optional_object(data, "frontend", path)
    reject_unknown(frontend, FRONTEND_KEYS, "frontend", path)
    return FrontendDeclaration(
        package=optional_text(frontend, "package", path),
        mode=optional_text(frontend, "mode", path, "bundled") or "bundled",
        i18n=optional_text(frontend, "i18n", path),
        contributions=optional_text(frontend, "contributions", path),
        extensions=optional_text(frontend, "extensions", path),
    )


def _parse_data(data: dict[str, Any], path: Path) -> DataDeclaration:
    payload = optional_object(data, "data", path)
    reject_unknown(payload, DATA_KEYS, "data", path)
    return DataDeclaration(
        retention=optional_text(payload, "retention", path, "keep-on-disable") or "keep-on-disable",
        purge=optional_text(payload, "purge", path, "explicit") or "explicit",
    )


def _parse_manifest(file: Path, data: dict[str, Any]) -> PackageManifest:
    reject_unknown(data, TOP_LEVEL_KEYS, "顶层", file)
    schema_version = data.get("schemaVersion")
    if not isinstance(schema_version, int) or isinstance(schema_version, bool):
        raise PackageManifestError(f"{file} 缺少必填整数字段 schemaVersion", "XADM-PKG-102")
    if schema_version != MANIFEST_SCHEMA_VERSION:
        raise PackageManifestError(
            f"{file} 的 schemaVersion={schema_version} 不受支持（仅支持 {MANIFEST_SCHEMA_VERSION}）",
            "XADM-PKG-102",
        )
    sdk = optional_object(data, "sdk", file)
    reject_unknown(sdk, SDK_KEYS, "sdk", file)
    contracts = optional_object(data, "contracts", file)
    reject_unknown(contracts, CONTRACTS_KEYS, "contracts", file)
    return PackageManifest(
        id=required_text(data, "id", file),
        name=required_text(data, "name", file),
        version=required_text(data, "version", file),
        schema_version=schema_version,
        kind=optional_text(data, "kind", file, "third-party") or "third-party",
        description=optional_text(data, "description", file),
        authors=string_list(data, "authors", file),
        license=optional_text(data, "license", file),
        homepage=optional_text(data, "homepage", file),
        repository=optional_text(data, "repository", file),
        tags=string_list(data, "tags", file),
        icon=optional_text(data, "icon", file),
        schema_ref=optional_text(data, "$schema", file),
        host=optional_text(data, "host", file),
        sdk_backend=optional_text(sdk, "backend", file),
        sdk_frontend=optional_text(sdk, "frontend", file),
        requires=string_list(data, "requires", file),
        contracts=ContractsDeclaration(
            provides=_contract_refs(contracts, "provides", file),
            requires=_contract_refs(contracts, "requires", file),
        ),
        modules=_parse_modules(data, file),
        backend=_parse_backend(data, file),
        frontend=_parse_frontend(data, file),
        seeds=string_list(data, "seeds", file),
        data=_parse_data(data, file),
        permissions=parse_permissions(data, file),
        sandbox=parse_sandbox(data, file),
        runtime=parse_runtime(data, file),
        root=file.parent,
    )


def load_package_manifest(path: str | Path) -> PackageManifest:
    """加载 ``xadmin.json``（接受清单文件 / 包目录 / 唯一一层 ``*/xadmin.json`` 的分发根）。"""

    file = _manifest_file(Path(path))
    data = _read_json(file)
    return _parse_manifest(file, data)
