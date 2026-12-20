#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一包清单（``xadmin.json`` schemaVersion 2）的数据模型与序列化。"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: 顶层通配权限（仅宿主信任策略 / 运行时上下文使用，清单声明不得出现）
WILDCARD_PERMISSION = "*"
#: 插件权限名：小写点分至少两段，支持通配 ``*`` 与 ``prefix.*``
PERMISSION_NAME_PATTERN = re.compile(
    r"^(?:\*|[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+|[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*\.\*)$"
)
#: 沙箱声明字段到清单 camelCase 键的映射（顺序即序列化顺序）
SANDBOX_FIELD_KEYS: tuple[tuple[str, str], ...] = (
    ("mode", "mode"),
    ("timeoutMs", "timeout_ms"),
    ("maxConcurrency", "max_concurrency"),
    ("circuitBreakerThreshold", "circuit_breaker_threshold"),
    ("resetMs", "reset_ms"),
    ("memoryMb", "memory_mb"),
    ("cpuSeconds", "cpu_seconds"),
)


def is_valid_permission_name(value: Any) -> bool:
    """权限名是否合法（小写点分至少两段 / ``*`` / ``prefix.*``）。"""

    return isinstance(value, str) and bool(PERMISSION_NAME_PATTERN.match(value))


def is_valid_declared_permission_name(value: Any) -> bool:
    """清单权限声明名是否合法：拒绝顶层 ``*``，允许具名权限与命名空间通配 ``prefix.*``。"""

    return is_valid_permission_name(value) and value != WILDCARD_PERMISSION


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
    label_key: str = ""
    level: str = "optional"
    depends: tuple[str, ...] = ()
    routes: tuple[str, ...] = ()
    ws: tuple[str, ...] = ()
    tasks: tuple[str, ...] = ()
    menus: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    owner: str = ""
    note: str = ""
    impact_tables: tuple[str, ...] = ()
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
class SandboxDeclaration:
    """沙箱声明：执行模式、超时、并发上限、熔断参数与资源限制（0 表示不设）。"""

    mode: str = "inprocess"
    timeout_ms: int = 5000
    max_concurrency: int = 4
    circuit_breaker_threshold: int = 5
    reset_ms: int = 30000
    memory_mb: int = 0
    cpu_seconds: int = 0

    @property
    def is_default(self) -> bool:
        """是否全部字段均为默认值（默认声明在序列化时整体省略）。"""

        return self == SandboxDeclaration()

    def to_dict(self) -> dict[str, Any]:
        """序列化为 camelCase 字典，只输出与默认值不同的字段（稀疏规范形式，与解析往返一致）。"""

        defaults = SandboxDeclaration()
        data: dict[str, Any] = {}
        for key, field_name in SANDBOX_FIELD_KEYS:
            value = getattr(self, field_name)
            if value != getattr(defaults, field_name):
                data[key] = value
        return data


@dataclass(frozen=True)
class RuntimeSeedDeclaration:
    """运行时插件声明式种子：集合名、种子文件（插件根内相对路径）、键字段与覆盖语义。"""

    collection: str
    file: str
    key_field: str = "key"
    overwrite: bool = False

    def to_dict(self) -> dict[str, Any]:
        """稀疏序列化为 camelCase 字典，只输出与默认值不同的字段（与清单解析往返一致）。"""

        data: dict[str, Any] = {"collection": self.collection, "file": self.file}
        if self.key_field != "key":
            data["keyField"] = self.key_field
        if self.overwrite:
            data["overwrite"] = True
        return data


@dataclass(frozen=True)
class RuntimeDeclaration:
    """运行时插件能力声明：可用能力（保持声明顺序）、是否需重启宿主、声明式种子与公开路由。"""

    capabilities: tuple[str, ...] = ()
    requires_restart: bool = False
    seeds: tuple[RuntimeSeedDeclaration, ...] = ()
    public_routes: tuple[str, ...] = ()

    @property
    def is_default(self) -> bool:
        """是否全部字段均为默认值（默认声明在序列化时整体省略）。"""

        return self == RuntimeDeclaration()

    def to_dict(self) -> dict[str, Any]:
        """稀疏序列化为 camelCase 字典，只输出与默认值不同的字段（与清单解析往返一致）。"""

        data: dict[str, Any] = {}
        if self.capabilities:
            data["capabilities"] = list(self.capabilities)
        if self.requires_restart:
            data["requiresRestart"] = True
        if self.seeds:
            data["seeds"] = [seed.to_dict() for seed in self.seeds]
        if self.public_routes:
            data["publicRoutes"] = list(self.public_routes)
        return data


@dataclass(frozen=True)
class PackageManifest:
    """统一包清单（``root`` = 清单所在目录，非 JSON 字段）。"""

    id: str
    name: str
    version: str
    schema_version: int = 2
    kind: str = "third-party"
    description: str = ""
    authors: tuple[str, ...] = ()
    license: str = ""
    homepage: str = ""
    repository: str = ""
    tags: tuple[str, ...] = ()
    icon: str = ""
    schema_ref: str = ""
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
    permissions: tuple[str, ...] = ()
    sandbox: SandboxDeclaration = field(default_factory=SandboxDeclaration)
    runtime: RuntimeDeclaration = field(default_factory=RuntimeDeclaration)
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
    if module.label_key:
        data["labelKey"] = module.label_key
    if module.impact_tables:
        data["impactTables"] = list(module.impact_tables)
    if module.frontend.views or module.frontend.api or module.frontend.i18n:
        data["frontend"] = {
            "views": list(module.frontend.views),
            "api": list(module.frontend.api),
            "i18n": list(module.frontend.i18n),
        }
    return data


def manifest_to_dict(manifest: PackageManifest) -> dict[str, Any]:
    """序列化清单为 ``xadmin.json`` 形状的 camelCase 字典（不含 ``root``）。

    ``permissions`` / ``sandbox`` / ``runtime`` 为可选扩展：仅在非空 / 非默认时输出，保证既有清单
    与默认声明的序列化结果完全不变（往返一致）。
    """

    data: dict[str, Any] = {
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
    if manifest.permissions:
        data["permissions"] = list(manifest.permissions)
    if not manifest.sandbox.is_default:
        data["sandbox"] = manifest.sandbox.to_dict()
    if not manifest.runtime.is_default:
        data["runtime"] = manifest.runtime.to_dict()
    if manifest.authors:
        data["authors"] = list(manifest.authors)
    if manifest.license:
        data["license"] = manifest.license
    if manifest.homepage:
        data["homepage"] = manifest.homepage
    if manifest.repository:
        data["repository"] = manifest.repository
    if manifest.tags:
        data["tags"] = list(manifest.tags)
    if manifest.icon:
        data["icon"] = manifest.icon
    if manifest.schema_ref:
        data["$schema"] = manifest.schema_ref
    return data
