#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一包清单字段校验与问题码产出（``manifest.py`` 按域拆分）。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from .frontend import validate_module_frontend
from .manifest_fields import (
    APP_LABEL_PATTERN,
    CONTRACT_NAME_PATTERN,
    CONTRACT_VERSION_PATTERN,
    DATA_RETENTIONS,
    FRONTEND_MODES,
    FRONTEND_PACKAGE_PATTERN,
    FRONTEND_SEMVER_CHARS,
    ID_PATTERN,
    KINDS,
    MANIFEST_SCHEMA_VERSION,
    MODULE_ID_PATTERN,
    MODULE_LEVELS,
    backend_rule_problems,
)
from .models import PackageManifest
from .runtime import validate_runtime
from .security import check_permissions, check_sandbox
from .settings_schema import validate_manifest_settings_schema

if TYPE_CHECKING:
    from .registry import Problem


def _problem(code: str, message: str, package: str = "", module: str = "") -> Problem:
    from .registry import Problem

    return Problem(code=code, message=message, package=package, module=module)


def _safe_relative(value: str) -> bool:
    normalized = value.replace("\\", "/")
    if not normalized or normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return False
    return ".." not in normalized.split("/")


def _check_metadata(manifest: PackageManifest, add: Any) -> None:
    for list_label, list_value in (
        ("authors", manifest.authors),
        ("tags", manifest.tags),
    ):
        if not isinstance(list_value, (tuple, list)) or any(not isinstance(item, str) for item in list_value):
            add("XADM-PKG-102", f"{list_label} 必须是字符串数组")
    for text_label, text_value in (
        ("license", manifest.license),
        ("homepage", manifest.homepage),
        ("repository", manifest.repository),
        ("icon", manifest.icon),
        ("$schema", manifest.schema_ref),
    ):
        if not isinstance(text_value, str):
            add("XADM-PKG-102", f"{text_label} 必须是字符串")


def _check_identity(manifest: PackageManifest, add: Any) -> None:
    if not (isinstance(manifest.id, str) and ID_PATTERN.match(manifest.id)):
        add("XADM-PKG-103", f"id {manifest.id!r} 不合法：须匹配 ^[a-z][a-z0-9_-]*$")
    if not (manifest.name or "").strip():
        add("XADM-PKG-102", "name 不能为空")
    try:
        Version(manifest.version)
    except InvalidVersion:
        add("XADM-PKG-103", f"version {manifest.version!r} 不是合法的 PEP 440 版本号")
    if manifest.kind not in KINDS:
        add("XADM-PKG-103", f"kind {manifest.kind!r} 不合法：仅支持 official / third-party")
    if manifest.frontend.mode not in FRONTEND_MODES:
        add("XADM-PKG-102", f"frontend.mode {manifest.frontend.mode!r} 不合法：仅支持 bundled / runtime")
    if manifest.frontend.package and not FRONTEND_PACKAGE_PATTERN.match(manifest.frontend.package):
        add("XADM-PKG-102", f"frontend.package {manifest.frontend.package!r} 不合法：须为小写 npm 包名")
    if manifest.data.retention not in DATA_RETENTIONS:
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
    if frontend and not FRONTEND_SEMVER_CHARS.match(frontend):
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
        if not CONTRACT_NAME_PATTERN.match(ref.name):
            add("XADM-PKG-106", f"contract name {ref.name!r} 不合法")
        if not CONTRACT_VERSION_PATTERN.match(ref.version):
            add("XADM-PKG-106", f"contract {ref.name!r} 的 version {ref.version!r} 不合法")


def _check_module_regexes(module: Any, add: Any) -> None:
    for kind, patterns in (("routes", module.routes), ("ws", module.ws)):
        for pattern in patterns:
            if not isinstance(pattern, str):
                add("XADM-PKG-212", f"模块 {module.id} 的 {kind} 正则 {pattern!r} 必须是字符串", module=module.id)
                continue
            try:
                re.compile(pattern)
            except re.error as exc:
                add(
                    "XADM-PKG-212",
                    f"模块 {module.id} 的 {kind} 正则 {pattern!r} 不可编译：{exc}",
                    module=module.id,
                )


def _check_modules(manifest: PackageManifest, add: Any) -> None:
    seen: set[str] = set()
    for module in manifest.modules:
        if not MODULE_ID_PATTERN.match(module.id):
            add("XADM-PKG-104", f"模块 id {module.id!r} 不合法：须匹配 ^[a-z][a-z0-9_]*$", module=module.id)
        if module.id in seen:
            add("XADM-PKG-104", f"模块 id 重复声明：{module.id}", module=module.id)
        seen.add(module.id)
        if module.level not in MODULE_LEVELS:
            add("XADM-PKG-104", f"模块 {module.id} 的 level {module.level!r} 不合法", module=module.id)
        for dep in module.depends:
            if not MODULE_ID_PATTERN.match(dep):
                add("XADM-PKG-104", f"模块 {module.id} 的依赖 {dep!r} 不合法", module=module.id)
        for hint in module.impact_tables:
            if not MODULE_ID_PATTERN.match(hint):
                add("XADM-PKG-104", f"模块 {module.id} 的 impactTables 项 {hint!r} 不合法", module=module.id)
        if module.label_key and not module.label_key.strip():
            add("XADM-PKG-104", f"模块 {module.id} 的 labelKey 必须是非空字符串", module=module.id)
        _check_module_regexes(module, add)
        validate_module_frontend(module, add)


def _check_backend_assembly(manifest: PackageManifest, add: Any) -> None:
    backend = manifest.backend
    for code, message in backend_rule_problems(
        apps=backend.apps,
        app_configs=backend.app_configs,
        assembly=backend.assembly,
        order=backend.order,
    ):
        add(code, message)
    # optional 装配 = 可经 PACKAGE_DISABLE 摘除，只对官方包成立（第三方包用 manual + XADMIN_APPS 接入）；
    # 该规则要同时看到 kind 与 backend，故放在校验层而不是只认 backend 字段的 backend_rule_problems
    from .assembly import ASSEMBLY_OPTIONAL  # 延迟导入：assembly 依赖本模块，模块级导入会成环

    if backend.assembly == ASSEMBLY_OPTIONAL and manifest.kind != "official":
        add(
            "XADM-PKG-102",
            f"backend.assembly={ASSEMBLY_OPTIONAL!r} 仅允许 kind=official（第三方包请用 manual + XADMIN_APPS 接入）",
        )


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
    _check_metadata(manifest, add)
    _check_identity(manifest, add)
    check_permissions(manifest, add)
    check_sandbox(manifest, add)
    _check_versions(manifest, host_version, sdk_backend_version, add)
    _check_paths(manifest, add)
    _check_contracts(manifest, add)
    _check_modules(manifest, add)
    for app in manifest.backend.apps:
        if not isinstance(app, str) or not APP_LABEL_PATTERN.match(app):
            add("XADM-PKG-103", f"backend.apps 中的 {app!r} 不合法：须匹配 ^[a-z][a-z0-9_]*$")
    _check_backend_assembly(manifest, add)
    validate_runtime(manifest, add)
    problems.extend(validate_manifest_settings_schema(manifest))
    return problems
