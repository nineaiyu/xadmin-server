#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一包清单（``xadmin.json``）的加载、解析与字段校验。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from common.settings_contract import kernel_setting

from .frontend import parse_module_frontend, validate_module_frontend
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
from .runtime import parse_runtime, validate_runtime
from .security import check_permissions, check_sandbox, parse_permissions, parse_sandbox
from .settings_schema import validate_manifest_settings_schema

if TYPE_CHECKING:
    from .registry import Problem

#: 清单文件名
MANIFEST_FILENAME = "xadmin.json"
#: 当前支持的清单 schemaVersion
MANIFEST_SCHEMA_VERSION = 2
#: entry points group：包分发方声明清单提供方
PACKAGE_ENTRY_POINT_GROUP = "xadmin.packages"

_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")
_MODULE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
_APP_LABEL_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
_CONTRACT_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
_CONTRACT_VERSION_PATTERN = re.compile(r"^[0-9]+(\.[0-9]+)*$")
_FRONTEND_SEMVER_CHARS = re.compile(r"^[~^<>=*0-9.x|, \-]+$")

_KINDS = frozenset({"official", "third-party"})
_MODULE_LEVELS = frozenset({"core", "standard", "optional"})
_FRONTEND_MODES = frozenset({"bundled", "runtime"})
_DATA_RETENTIONS = frozenset({"keep-on-disable", "purge-on-remove"})
#: 官方装配语义枚举（非官方/legacy 清单保持 manual）
ASSEMBLIES = frozenset({"core", "xadmin-apps", "demo-seed", "manual"})
#: 官方 AppConfig 路径形态：<app>.apps.<Class>
_APP_CONFIG_PATTERN = re.compile(r"^[a-z][a-z0-9_]*\.apps\.[A-Za-z_][A-Za-z0-9_]*$")

_TOP_LEVEL_KEYS = frozenset(
    {
        "schemaVersion",
        "id",
        "name",
        "version",
        "kind",
        "description",
        "host",
        "sdk",
        "requires",
        "contracts",
        "modules",
        "backend",
        "frontend",
        "seeds",
        "data",
        "permissions",
        "sandbox",
        "runtime",
    }
)
_SDK_KEYS = frozenset({"backend", "frontend"})
_CONTRACTS_KEYS = frozenset({"provides", "requires"})
_CONTRACT_REF_KEYS = frozenset({"name", "version"})
_MODULE_KEYS = frozenset(
    {"id", "name", "level", "depends", "routes", "ws", "tasks", "menus", "permissions", "owner", "note", "frontend"}
)
_BACKEND_KEYS = frozenset({"apps", "settingsSchema", "appConfigs", "assembly", "order"})
_FRONTEND_KEYS = frozenset({"package", "mode", "i18n", "contributions", "extensions"})
_DATA_KEYS = frozenset({"retention", "purge"})


def host_version() -> str:
    """宿主版本号（``settings.VERSION``，事实源 ``server/const.py``；未提供 = 空串）。"""

    return str(kernel_setting("VERSION") or "").strip()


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


def _reject_unknown(data: dict[str, Any], allowed: frozenset[str], context: str, path: Path) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise PackageManifestError(f"{path} 的 {context} 包含未知字段：{'、'.join(unknown)}", "XADM-PKG-102")


def _required_text(data: dict[str, Any], key: str, path: Path) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PackageManifestError(f"{path} 缺少必填字段 {key}（非空字符串）", "XADM-PKG-102")
    return value.strip()


def _optional_text(data: dict[str, Any], key: str, path: Path, default: str = "") -> str:
    value = data.get(key)
    if value is None:
        return default
    if not isinstance(value, str):
        raise PackageManifestError(f"{path} 的 {key} 必须是字符串", "XADM-PKG-102")
    return value.strip()


def _optional_object(data: dict[str, Any], key: str, path: Path) -> dict[str, Any]:
    value = data.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise PackageManifestError(f"{path} 的 {key} 必须是 JSON 对象", "XADM-PKG-102")
    return value


def _string_list(data: dict[str, Any], key: str, path: Path) -> tuple[str, ...]:
    value = data.get(key)
    if value is None:
        return ()
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise PackageManifestError(f"{path} 的 {key} 必须是字符串数组", "XADM-PKG-102")
    return tuple(item.strip() for item in value)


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
        _reject_unknown(item, _CONTRACT_REF_KEYS, context, path)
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
    _reject_unknown(item, _MODULE_KEYS, context, path)
    module_id = _required_text(item, "id", path)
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
        level=_optional_text(item, "level", path, "optional") or "optional",
        depends=_string_list(item, "depends", path),
        routes=_string_list(item, "routes", path),
        ws=_string_list(item, "ws", path),
        tasks=_string_list(item, "tasks", path),
        menus=_string_list(item, "menus", path),
        permissions=_string_list(item, "permissions", path),
        owner=_optional_text(item, "owner", path),
        note=_optional_text(item, "note", path),
        frontend=parse_module_frontend(item, context, path),
    )


def _parse_modules(data: dict[str, Any], path: Path) -> tuple[ModuleDeclaration, ...]:
    value = data.get("modules")
    if value is None:
        return ()
    if not isinstance(value, list):
        raise PackageManifestError(f"{path} 的 modules 必须是数组", "XADM-PKG-102")
    return tuple(_parse_module(item, index, path) for index, item in enumerate(value))


def _optional_order(data: dict[str, Any], key: str, path: Path) -> int:
    value = data.get(key, 0)
    if value is None:
        return 0
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise PackageManifestError(f"{path} 的 backend.{key} 必须是非负整数", "XADM-PKG-102")
    return value


def _parse_backend(data: dict[str, Any], path: Path) -> BackendDeclaration:
    backend = _optional_object(data, "backend", path)
    _reject_unknown(backend, _BACKEND_KEYS, "backend", path)
    assembly = _optional_text(backend, "assembly", path, "manual") or "manual"
    if assembly not in ASSEMBLIES:
        choices = " / ".join(sorted(ASSEMBLIES))
        raise PackageManifestError(f"{path} 的 backend.assembly {assembly!r} 不合法：仅支持 {choices}", "XADM-PKG-102")
    apps = _string_list(backend, "apps", path)
    app_configs = _string_list(backend, "appConfigs", path)
    for app_config in app_configs:
        if not _APP_CONFIG_PATTERN.match(app_config):
            raise PackageManifestError(
                f"{path} 的 backend.appConfigs 中的 {app_config!r} 不合法：须形如 <app>.apps.<Class>",
                "XADM-PKG-103",
            )
    if assembly != "manual" and len(app_configs) != len(apps):
        raise PackageManifestError(
            f"{path} 的 backend.appConfigs 数量（{len(app_configs)}）与 backend.apps 数量（{len(apps)}）不一致",
            "XADM-PKG-103",
        )
    return BackendDeclaration(
        apps=apps,
        settings_schema=_optional_text(backend, "settingsSchema", path),
        app_configs=app_configs,
        assembly=assembly,
        order=_optional_order(backend, "order", path),
    )


def _parse_frontend(data: dict[str, Any], path: Path) -> FrontendDeclaration:
    frontend = _optional_object(data, "frontend", path)
    _reject_unknown(frontend, _FRONTEND_KEYS, "frontend", path)
    return FrontendDeclaration(
        package=_optional_text(frontend, "package", path),
        mode=_optional_text(frontend, "mode", path, "bundled") or "bundled",
        i18n=_optional_text(frontend, "i18n", path),
        contributions=_optional_text(frontend, "contributions", path),
        extensions=_optional_text(frontend, "extensions", path),
    )


def _parse_data(data: dict[str, Any], path: Path) -> DataDeclaration:
    payload = _optional_object(data, "data", path)
    _reject_unknown(payload, _DATA_KEYS, "data", path)
    return DataDeclaration(
        retention=_optional_text(payload, "retention", path, "keep-on-disable") or "keep-on-disable",
        purge=_optional_text(payload, "purge", path, "explicit") or "explicit",
    )


def _parse_manifest(file: Path, data: dict[str, Any]) -> PackageManifest:
    _reject_unknown(data, _TOP_LEVEL_KEYS, "顶层", file)
    schema_version = data.get("schemaVersion")
    if not isinstance(schema_version, int) or isinstance(schema_version, bool):
        raise PackageManifestError(f"{file} 缺少必填整数字段 schemaVersion", "XADM-PKG-102")
    if schema_version != MANIFEST_SCHEMA_VERSION:
        raise PackageManifestError(
            f"{file} 的 schemaVersion={schema_version} 不受支持（仅支持 {MANIFEST_SCHEMA_VERSION}）",
            "XADM-PKG-102",
        )
    sdk = _optional_object(data, "sdk", file)
    _reject_unknown(sdk, _SDK_KEYS, "sdk", file)
    contracts = _optional_object(data, "contracts", file)
    _reject_unknown(contracts, _CONTRACTS_KEYS, "contracts", file)
    return PackageManifest(
        id=_required_text(data, "id", file),
        name=_required_text(data, "name", file),
        version=_required_text(data, "version", file),
        schema_version=schema_version,
        kind=_optional_text(data, "kind", file, "third-party") or "third-party",
        description=_optional_text(data, "description", file),
        host=_optional_text(data, "host", file),
        sdk_backend=_optional_text(sdk, "backend", file),
        sdk_frontend=_optional_text(sdk, "frontend", file),
        requires=_string_list(data, "requires", file),
        contracts=ContractsDeclaration(
            provides=_contract_refs(contracts, "provides", file),
            requires=_contract_refs(contracts, "requires", file),
        ),
        modules=_parse_modules(data, file),
        backend=_parse_backend(data, file),
        frontend=_parse_frontend(data, file),
        seeds=_string_list(data, "seeds", file),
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


# ---------------------------------------------------------------- 字段校验


def _problem(code: str, message: str, package: str = "", module: str = "") -> Problem:
    from .registry import Problem

    return Problem(code=code, message=message, package=package, module=module)


def _safe_relative(value: str) -> bool:
    normalized = value.replace("\\", "/")
    if not normalized or normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return False
    return ".." not in normalized.split("/")


def _check_identity(manifest: PackageManifest, add: Any) -> None:
    if not _ID_PATTERN.match(manifest.id or ""):
        add("XADM-PKG-103", f"id {manifest.id!r} 不合法：须匹配 ^[a-z][a-z0-9_-]*$")
    if not (manifest.name or "").strip():
        add("XADM-PKG-102", "name 不能为空")
    try:
        Version(manifest.version)
    except InvalidVersion:
        add("XADM-PKG-103", f"version {manifest.version!r} 不是合法的 PEP 440 版本号")
    if manifest.kind not in _KINDS:
        add("XADM-PKG-103", f"kind {manifest.kind!r} 不合法：仅支持 official / third-party")
    if manifest.frontend.mode not in _FRONTEND_MODES:
        add("XADM-PKG-102", f"frontend.mode {manifest.frontend.mode!r} 不合法：仅支持 bundled / runtime")
    if manifest.data.retention not in _DATA_RETENTIONS:
        add("XADM-PKG-102", f"data.retention {manifest.data.retention!r} 不合法")
    if manifest.data.purge != "explicit":
        add("XADM-PKG-102", f"data.purge {manifest.data.purge!r} 不合法：仅支持 explicit")


def _check_constraint(label: str, spec: str, current: str, add: Any) -> None:
    if not spec.strip():
        return
    try:
        specifier = SpecifierSet(spec)
    except InvalidSpecifier:
        add("XADM-PKG-103", f"{label} {spec!r} 不是合法的版本约束")
        return
    if not current.strip():
        return
    try:
        current_version = Version(current)
    except InvalidVersion:
        add("XADM-PKG-206", f"当前版本号 {current!r} 不可解析，无法校验 {label} 约束 {spec}")
        return
    if not specifier.contains(current_version, prereleases=True):
        add("XADM-PKG-206", f"{label} 约束 {spec} 不包含当前版本 {current}")


def _check_versions(manifest: PackageManifest, host_version: str, sdk_backend_version: str, add: Any) -> None:
    _check_constraint("host", manifest.host, host_version, add)
    _check_constraint("sdk.backend", manifest.sdk_backend, sdk_backend_version, add)
    frontend = manifest.sdk_frontend.strip()
    if frontend and not _FRONTEND_SEMVER_CHARS.match(frontend):
        add("XADM-PKG-103", f"sdk.frontend {manifest.sdk_frontend!r} 含非法字符")


def _check_paths(manifest: PackageManifest, add: Any) -> None:
    named_paths = (
        ("backend.settingsSchema", manifest.backend.settings_schema),
        ("frontend.contributions", manifest.frontend.contributions),
        ("frontend.extensions", manifest.frontend.extensions),
    )
    for label, value in named_paths:
        if value and not _safe_relative(value):
            add("XADM-PKG-105", f"{label} {value!r} 必须是安全的相对路径（禁绝对路径与 '..'）")
    for seed in manifest.seeds:
        if not _safe_relative(seed):
            add("XADM-PKG-105", f"seeds 中的 {seed!r} 必须是安全的相对路径（禁绝对路径与 '..'）")


def _check_contracts(manifest: PackageManifest, add: Any) -> None:
    for ref in (*manifest.contracts.provides, *manifest.contracts.requires):
        if not _CONTRACT_NAME_PATTERN.match(ref.name):
            add("XADM-PKG-106", f"contract name {ref.name!r} 不合法")
        if not _CONTRACT_VERSION_PATTERN.match(ref.version):
            add("XADM-PKG-106", f"contract {ref.name!r} 的 version {ref.version!r} 不合法")


def _check_modules(manifest: PackageManifest, add: Any) -> None:
    seen: set[str] = set()
    for module in manifest.modules:
        if not _MODULE_ID_PATTERN.match(module.id):
            add("XADM-PKG-104", f"模块 id {module.id!r} 不合法：须匹配 ^[a-z][a-z0-9_]*$", module=module.id)
        if module.id in seen:
            add("XADM-PKG-104", f"模块 id 重复声明：{module.id}", module=module.id)
        seen.add(module.id)
        if module.level not in _MODULE_LEVELS:
            add("XADM-PKG-104", f"模块 {module.id} 的 level {module.level!r} 不合法", module=module.id)
        for dep in module.depends:
            if not _MODULE_ID_PATTERN.match(dep):
                add("XADM-PKG-104", f"模块 {module.id} 的依赖 {dep!r} 不合法", module=module.id)
        validate_module_frontend(module, add)


def validate_package_manifest(
    manifest: PackageManifest,
    host_version: str = "",
    sdk_backend_version: str = "",
) -> list[Problem]:
    """校验清单字段格式 / 模块 / 路径 / 契约 / 兼容区间与声明的配置 Schema（空串跳过版本比对）。"""

    problems: list[Problem] = []
    package = manifest.id

    def add(code: str, message: str, module: str = "") -> None:
        problems.append(_problem(code, message, package=package, module=module))

    if manifest.schema_version != MANIFEST_SCHEMA_VERSION:
        add("XADM-PKG-102", f"schemaVersion={manifest.schema_version} 不受支持（仅支持 {MANIFEST_SCHEMA_VERSION}）")
    _check_identity(manifest, add)
    check_permissions(manifest, add)
    check_sandbox(manifest, add)
    _check_versions(manifest, host_version, sdk_backend_version, add)
    _check_paths(manifest, add)
    _check_contracts(manifest, add)
    _check_modules(manifest, add)
    for app in manifest.backend.apps:
        if not _APP_LABEL_PATTERN.match(app):
            add("XADM-PKG-103", f"backend.apps 中的 {app!r} 不合法：须匹配 ^[a-z][a-z0-9_]*$")
    _check_backend_assembly(manifest, add)
    validate_runtime(manifest, add)
    problems.extend(validate_manifest_settings_schema(manifest))
    return problems


def _check_backend_assembly(manifest: PackageManifest, add: Any) -> None:
    backend = manifest.backend
    if backend.assembly not in ASSEMBLIES:
        choices = " / ".join(sorted(ASSEMBLIES))
        add("XADM-PKG-102", f"backend.assembly {backend.assembly!r} 不合法：仅支持 {choices}")
    if isinstance(backend.order, bool) or not isinstance(backend.order, int) or backend.order < 0:
        add("XADM-PKG-102", f"backend.order {backend.order!r} 不合法：必须是非负整数")
    for app_config in backend.app_configs:
        if not isinstance(app_config, str) or not _APP_CONFIG_PATTERN.match(app_config):
            add("XADM-PKG-103", f"backend.appConfigs 中的 {app_config!r} 不合法：须形如 <app>.apps.<Class>")
    if backend.assembly != "manual" and len(backend.app_configs) != len(backend.apps):
        add(
            "XADM-PKG-103",
            f"backend.appConfigs 数量（{len(backend.app_configs)}）与 backend.apps 数量（{len(backend.apps)}）不一致",
        )
