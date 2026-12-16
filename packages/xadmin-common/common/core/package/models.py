#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一包清单（``xadmin.json`` schemaVersion 2）的数据模型与序列化。"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class PackageManifestError(ValueError):
    """清单缺失 / 不可读 / 坏 JSON / 字段不合法（携带问题码 ``code``）。"""

    def __init__(self, message: str, code: str = "XADM-PKG-102") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ContractRef:
    """契约引用：契约名 + 主版本串。"""

    name: str
    version: str = "1"


@dataclass(frozen=True)
class ContractsDeclaration:
    """包声明的契约面：提供与依赖。"""

    provides: tuple[ContractRef, ...] = ()
    requires: tuple[ContractRef, ...] = ()


@dataclass(frozen=True)
class ModuleFrontendDeclaration:
    """模块的前端贡献声明：视图/接口归属 glob 与独占 i18n 命名空间。"""

    views: tuple[str, ...] = ()
    api: tuple[str, ...] = ()
    i18n: tuple[str, ...] = ()


@dataclass(frozen=True)
class ModuleDeclaration:
    """一个功能模块的清单声明。"""

    id: str
    name: str = ""
    level: str = "optional"
    depends: tuple[str, ...] = ()
    routes: tuple[str, ...] = ()
    ws: tuple[str, ...] = ()
    tasks: tuple[str, ...] = ()
    menus: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    owner: str = ""
    note: str = ""
    frontend: ModuleFrontendDeclaration = field(default_factory=ModuleFrontendDeclaration)


@dataclass(frozen=True)
class BackendDeclaration:
    """后端声明：Django app 列表、配置 Schema 与官方装配元数据。"""

    apps: tuple[str, ...] = ()
    settings_schema: str = ""
    app_configs: tuple[str, ...] = ()
    assembly: str = "manual"
    order: int = 0


@dataclass(frozen=True)
class FrontendDeclaration:
    """前端声明：包名、加载模式、i18n、贡献与扩展目录。"""

    package: str = ""
    mode: str = "bundled"
    i18n: str = ""
    contributions: str = ""
    extensions: str = ""


@dataclass(frozen=True)
class DataDeclaration:
    """数据生命周期声明。"""

    retention: str = "keep-on-disable"
    purge: str = "explicit"


@dataclass(frozen=True)
class PackageManifest:
    """统一包清单（``root`` = 清单所在目录，非 JSON 字段）。"""

    id: str
    name: str
    version: str
    schema_version: int = 2
    kind: str = "third-party"
    description: str = ""
    host: str = ""
    sdk_backend: str = ""
    sdk_frontend: str = ""
    requires: tuple[str, ...] = ()
    contracts: ContractsDeclaration = field(default_factory=ContractsDeclaration)
    modules: tuple[ModuleDeclaration, ...] = ()
    backend: BackendDeclaration = field(default_factory=BackendDeclaration)
    frontend: FrontendDeclaration = field(default_factory=FrontendDeclaration)
    seeds: tuple[str, ...] = ()
    data: DataDeclaration = field(default_factory=DataDeclaration)
    root: Path = field(default_factory=Path)


def _contract_ref_dict(ref: ContractRef) -> dict[str, str]:
    return {"name": ref.name, "version": ref.version}


def _module_dict(module: ModuleDeclaration) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": module.id,
        "name": module.name,
        "level": module.level,
        "depends": list(module.depends),
        "routes": list(module.routes),
        "ws": list(module.ws),
        "tasks": list(module.tasks),
        "menus": list(module.menus),
        "permissions": list(module.permissions),
        "owner": module.owner,
        "note": module.note,
    }
    if module.frontend.views or module.frontend.api or module.frontend.i18n:
        data["frontend"] = {
            "views": list(module.frontend.views),
            "api": list(module.frontend.api),
            "i18n": list(module.frontend.i18n),
        }
    return data


def manifest_to_dict(manifest: PackageManifest) -> dict[str, Any]:
    """序列化清单为 ``xadmin.json`` 形状的 camelCase 字典（不含 ``root``）。"""

    return {
        "schemaVersion": manifest.schema_version,
        "id": manifest.id,
        "name": manifest.name,
        "version": manifest.version,
        "kind": manifest.kind,
        "description": manifest.description,
        "host": manifest.host,
        "sdk": {"backend": manifest.sdk_backend, "frontend": manifest.sdk_frontend},
        "requires": list(manifest.requires),
        "contracts": {
            "provides": [_contract_ref_dict(ref) for ref in manifest.contracts.provides],
            "requires": [_contract_ref_dict(ref) for ref in manifest.contracts.requires],
        },
        "modules": [_module_dict(module) for module in manifest.modules],
        "backend": {
            "apps": list(manifest.backend.apps),
            "settingsSchema": manifest.backend.settings_schema,
            "appConfigs": list(manifest.backend.app_configs),
            "assembly": manifest.backend.assembly,
            "order": manifest.backend.order,
        },
        "frontend": {
            "package": manifest.frontend.package,
            "mode": manifest.frontend.mode,
            "i18n": manifest.frontend.i18n,
            "contributions": manifest.frontend.contributions,
            "extensions": manifest.frontend.extensions,
        },
        "seeds": list(manifest.seeds),
        "data": {
            "retention": manifest.data.retention,
            "purge": manifest.data.purge,
        },
    }
