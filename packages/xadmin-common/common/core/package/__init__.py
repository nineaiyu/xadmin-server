#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一 Package 模型公共入口（清单加载/校验、兼容定位、只读注册表）。"""

from .assembly import (
    ASSEMBLY_CORE,
    ASSEMBLY_DEMO_SEED,
    ASSEMBLY_MANUAL,
    ASSEMBLY_XADMIN_APPS,
    InstalledAppsAssembly,
    assemble_installed_apps,
    load_official_packages,
    official_manifest_files,
)
from .compat import v2_manifest_path
from .contracts import (
    ContractEntry,
    ContractProvider,
    ContractRequirement,
    ContractResolution,
    resolve_contracts,
)
from .manifest import (
    MANIFEST_FILENAME,
    MANIFEST_SCHEMA_VERSION,
    PACKAGE_ENTRY_POINT_GROUP,
    PackageManifestError,
    host_version,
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
from .startup import validate_installed_packages

__all__ = [
    "ASSEMBLY_CORE",
    "ASSEMBLY_DEMO_SEED",
    "ASSEMBLY_MANUAL",
    "ASSEMBLY_XADMIN_APPS",
    "InstalledAppsAssembly",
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
    "assemble_installed_apps",
    "discover_package_records",
    "host_version",
    "load_official_packages",
    "official_manifest_files",
    "load_package_manifest",
    "manifest_to_dict",
    "package_dict",
    "resolve_contracts",
    "v2_manifest_path",
    "validate_installed_packages",
    "validate_package_manifest",
    "validate_package_registry",
]
