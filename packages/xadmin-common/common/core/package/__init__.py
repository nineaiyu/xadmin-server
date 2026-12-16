#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一 Package 模型公共入口（清单加载/校验、legacy 适配、只读注册表）。"""

from .builtin import (
    BUILTIN_APP_LABELS,
    BUILTIN_APP_SPECS,
    BUILTIN_CORE_APP_CONFIGS,
    BuiltinAppSpec,
    builtin_app_config,
)
from .compat import locate_plugin_manifest, v2_manifest_path, v2_to_plugin_manifest
from .contracts import (
    ContractEntry,
    ContractProvider,
    ContractRequirement,
    ContractResolution,
    resolve_contracts,
)
from .legacy import (
    LEGACY_BUILTIN_APPS,
    legacy_builtin_manifests,
    legacy_v1_manifests,
    v1_manifest_to_package,
)
from .manifest import (
    MANIFEST_FILENAME,
    MANIFEST_SCHEMA_VERSION,
    PACKAGE_ENTRY_POINT_GROUP,
    PackageManifestError,
    load_package_manifest,
    validate_package_manifest,
)
from .models import (
    BackendDeclaration,
    ContractRef,
    ContractsDeclaration,
    DataDeclaration,
    FrontendDeclaration,
    ModuleDeclaration,
    PackageManifest,
    manifest_to_dict,
)
from .registry import (
    PackageRecord,
    Problem,
    discover_package_records,
    package_dict,
    validate_package_registry,
)

__all__ = [
    "BUILTIN_APP_LABELS",
    "BUILTIN_APP_SPECS",
    "BUILTIN_CORE_APP_CONFIGS",
    "LEGACY_BUILTIN_APPS",
    "BuiltinAppSpec",
    "MANIFEST_FILENAME",
    "MANIFEST_SCHEMA_VERSION",
    "PACKAGE_ENTRY_POINT_GROUP",
    "BackendDeclaration",
    "ContractEntry",
    "ContractProvider",
    "ContractRef",
    "ContractRequirement",
    "ContractResolution",
    "ContractsDeclaration",
    "DataDeclaration",
    "FrontendDeclaration",
    "ModuleDeclaration",
    "PackageManifest",
    "PackageManifestError",
    "PackageRecord",
    "Problem",
    "builtin_app_config",
    "discover_package_records",
    "legacy_builtin_manifests",
    "legacy_v1_manifests",
    "load_package_manifest",
    "locate_plugin_manifest",
    "manifest_to_dict",
    "package_dict",
    "resolve_contracts",
    "v1_manifest_to_package",
    "v2_manifest_path",
    "v2_to_plugin_manifest",
    "validate_package_manifest",
    "validate_package_registry",
]
