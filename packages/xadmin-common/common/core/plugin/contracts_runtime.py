#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件间契约运行期注册表与 ``PluginContext`` 契约面 mixin.

三层打通：

1. 清单声明（``xadmin.json`` 的 ``contracts.provides`` / ``contracts.requires``）；
2. 加载期复核：插件启用前 ``ensure_manifest_requires_available`` 校验 ``requires``
   每一项主版本在当前生效提供方（已启用插件运行期提供方 / 宿主核心契约层 1）可满足；
3. 运行期绑定：``PluginContext.provide_contract`` 写入内核级注册表（随上下文清理撤销），
   ``PluginContext.require_contract`` 动态解析（提供方禁用后失效、重新启用后恢复）。

宿主核心契约（``common.contracts.__all__`` 白名单）由宿主层 1 提供，运行期
``provide_contract`` 一律拒绝（与清单校验期 ``XADM-PKG-211`` 同口径）。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any

from common.contracts import __all__ as CORE_CONTRACT_NAMES
from common.contracts import disabled_provider_package
from common.core.package.issue_codes import (
    CODE_CONTRACT_PROVIDER_DUPLICATE,
    CODE_CONTRACT_PROVIDER_UNDECLARED,
    CODE_CONTRACT_UNRESOLVED,
    CODE_CORE_CONTRACT_CONFLICT,
)

#: 宿主核心契约名集合（层 1 白名单）
CORE_CONTRACTS = frozenset(CORE_CONTRACT_NAMES)

_UNSET: Any = object()


class ContractRuntimeError(ValueError):
    """运行期契约提供 / 解析 / 版本协商失败（携带稳定问题码 ``code``）。"""

    def __init__(
        self,
        message: str,
        code: str = CODE_CONTRACT_UNRESOLVED,
        *,
        name: str = "",
        required_major: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.name = name
        self.required_major = required_major


@dataclass(frozen=True)
class ContractProviderRecord:
    """单个运行期契约提供方的只读登记记录。"""

    name: str
    provider: Any
    version: str = "1"
    package_id: str = ""


def _major(version: Any) -> str:
    """取版本主版本串（与静态解析 ``version.split('.', 1)[0]`` 同口径）。"""

    return str(version or "1").split(".", 1)[0].strip() or "1"


def _normalize_major(major: Any) -> str | None:
    if major is None:
        return None
    return _major(major)


def _declared_ref(manifest: Any, name: str, attribute: str) -> Any:
    contracts = getattr(manifest, "contracts", None)
    for ref in getattr(contracts, attribute, ()) or ():
        if getattr(ref, "name", None) == name:
            return ref
    return None


class ContractRuntimeRegistry:
    """线程安全的运行期契约提供方注册表（单提供方，重复注册 fail-fast）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._providers: dict[str, ContractProviderRecord] = {}

    def provide(
        self,
        name: str,
        provider: Any,
        *,
        version: str = "1",
        package_id: str = "",
    ) -> ContractProviderRecord:
        record = ContractProviderRecord(name=name, provider=provider, version=version or "1", package_id=package_id)
        with self._lock:
            existing = self._providers.get(name)
            if existing is not None:
                raise ContractRuntimeError(
                    f"契约 {name} 已有提供方 {existing.package_id or '<host>'}@{existing.version}，"
                    f"重复提供被拒绝（duplicate contract provider；{CODE_CONTRACT_PROVIDER_DUPLICATE}）",
                    CODE_CONTRACT_PROVIDER_DUPLICATE,
                    name=name,
                )
            self._providers[name] = record
        return record

    def revoke(self, name: str, *, package_id: str = "", provider: Any = _UNSET) -> bool:
        """按包 / 提供方身份撤销提供方（幂等；避免误删被替换后的新登记）。"""

        with self._lock:
            record = self._providers.get(name)
            if record is None:
                return False
            if package_id and record.package_id != package_id:
                return False
            if provider is not _UNSET and record.provider is not provider:
                return False
            self._providers.pop(name, None)
            return True

    def get(self, name: str) -> ContractProviderRecord | None:
        with self._lock:
            return self._providers.get(name)

    def list_providers(self) -> dict[str, ContractProviderRecord]:
        """当前全部提供方快照（副本，诊断 / 测试用）。"""

        with self._lock:
            return dict(self._providers)

    def clear(self) -> None:
        with self._lock:
            self._providers.clear()


_REGISTRY_LOCK = threading.RLock()
_DEFAULT_REGISTRY: ContractRuntimeRegistry | None = None


def get_contract_registry() -> ContractRuntimeRegistry:
    """获取进程级默认运行期契约注册表（懒创建）。"""

    global _DEFAULT_REGISTRY
    with _REGISTRY_LOCK:
        if _DEFAULT_REGISTRY is None:
            _DEFAULT_REGISTRY = ContractRuntimeRegistry()
        return _DEFAULT_REGISTRY


def reset_contract_registry() -> None:
    """重置进程级运行期契约注册表（测试隔离；幂等）。"""

    global _DEFAULT_REGISTRY
    with _REGISTRY_LOCK:
        if _DEFAULT_REGISTRY is not None:
            _DEFAULT_REGISTRY.clear()


def _resolve_core_provider(name: str, required_major: str | None) -> Any:
    if required_major is not None and required_major != "1":
        raise ContractRuntimeError(
            f"宿主核心契约 {name} 主版本不匹配（host core contract major mismatch）："
            f"要求主版本 {required_major}，宿主核心契约仅提供主版本 1（{CODE_CONTRACT_UNRESOLVED}）",
            CODE_CONTRACT_UNRESOLVED,
            name=name,
            required_major=required_major,
        )
    disabled_package = disabled_provider_package(name)
    if disabled_package is not None:
        raise ContractRuntimeError(
            f"宿主核心契约 {name} 的提供方包 {disabled_package} 已被 PACKAGE_DISABLE 摘除，契约仅余空实现"
            f"（contract unavailable；{CODE_CONTRACT_UNRESOLVED}）",
            CODE_CONTRACT_UNRESOLVED,
            name=name,
            required_major=required_major or "",
        )
    try:
        import common.contracts as core_contracts

        return getattr(core_contracts, name)
    except Exception as exc:  # noqa: BLE001 核心契约解析失败按 fail-closed 转明确契约错误
        raise ContractRuntimeError(
            f"宿主核心契约 {name} 解析失败（host core contract resolution failed）：{exc}（{CODE_CONTRACT_UNRESOLVED}）",
            CODE_CONTRACT_UNRESOLVED,
            name=name,
            required_major=required_major or "",
        ) from exc


def ensure_manifest_requires_available(manifest: Any, registry: ContractRuntimeRegistry | None = None) -> None:
    """启用期复核：清单 ``contracts.requires`` 每项主版本须有当前生效提供方。"""

    runtime = registry or get_contract_registry()
    package_id = str(getattr(manifest, "id", "") or "")
    contracts = getattr(manifest, "contracts", None)
    for ref in getattr(contracts, "requires", ()) or ():
        name = str(getattr(ref, "name", "") or "")
        version = str(getattr(ref, "version", "1") or "1")
        required_major = _major(version)
        if name in CORE_CONTRACTS:
            if required_major != "1":
                raise ContractRuntimeError(
                    f"插件 {package_id} 需要的宿主核心契约 {name}@{version} 主版本不满足"
                    f"（core contract major mismatch）：宿主核心契约仅提供主版本 1（{CODE_CONTRACT_UNRESOLVED}）",
                    CODE_CONTRACT_UNRESOLVED,
                    name=name,
                    required_major=required_major,
                )
            disabled_package = disabled_provider_package(name)
            if disabled_package is not None:
                raise ContractRuntimeError(
                    f"插件 {package_id} 需要的宿主核心契约 {name}@{version} 的提供方包 {disabled_package} "
                    f"已被 PACKAGE_DISABLE 摘除，契约仅余空实现（contract unavailable；{CODE_CONTRACT_UNRESOLVED}）",
                    CODE_CONTRACT_UNRESOLVED,
                    name=name,
                    required_major=required_major,
                )
            continue
        record = runtime.get(name)
        if record is None:
            raise ContractRuntimeError(
                f"插件 {package_id} 需要的契约 {name}@{version} 当前无已启用提供方"
                f"（contract unavailable；要求主版本 {required_major}；no provider；{CODE_CONTRACT_UNRESOLVED}）",
                CODE_CONTRACT_UNRESOLVED,
                name=name,
                required_major=required_major,
            )
        if _major(record.version) != required_major:
            raise ContractRuntimeError(
                f"插件 {package_id} 需要的契约 {name}@{version} 主版本不满足（contract major mismatch）："
                f"要求主版本 {required_major}；当前提供方 {record.package_id or '<host>'}@{record.version}"
                f"（主版本 {_major(record.version)}；{CODE_CONTRACT_UNRESOLVED}）",
                CODE_CONTRACT_UNRESOLVED,
                name=name,
                required_major=required_major,
            )


class ContractContextMixin:
    """``PluginContext`` 的契约运行期注册 / 消费面（清单声明为前置约束）。"""

    manifest: Any
    package_id: str

    def _record_undo(self, callback: Any) -> None:  # pragma: no cover - 由 PluginContext 提供
        raise NotImplementedError

    def provide_contract(self, name: str, provider: Any, *, version: str | None = None) -> Any:
        """提供本包清单 ``contracts.provides`` 声明的契约（单提供方；清理时自动撤销）。"""

        declaration = _declared_ref(self.manifest, name, "provides")
        if declaration is None:
            raise ContractRuntimeError(
                f"插件 {self.package_id} 未在清单 contracts.provides 中声明契约 {name}，不能提供"
                f"（contract provider not declared；{CODE_CONTRACT_PROVIDER_UNDECLARED}）",
                CODE_CONTRACT_PROVIDER_UNDECLARED,
                name=name,
            )
        if name in CORE_CONTRACTS:
            raise ContractRuntimeError(
                f"插件 {self.package_id} 不得在运行期提供核心契约 {name}（core contract conflict；"
                f"核心契约由宿主层 1 提供；{CODE_CORE_CONTRACT_CONFLICT}）",
                CODE_CORE_CONTRACT_CONFLICT,
                name=name,
            )
        declared_version = str(getattr(declaration, "version", "1") or "1")
        if version is not None and _major(version) != _major(declared_version):
            raise ContractRuntimeError(
                f"插件 {self.package_id} 提供契约 {name} 的版本 {version} 与清单声明 {declared_version} 主版本不一致"
                f"（contract version mismatch；{CODE_CONTRACT_PROVIDER_UNDECLARED}）",
                CODE_CONTRACT_PROVIDER_UNDECLARED,
                name=name,
            )
        record_version = version or declared_version
        registry = get_contract_registry()
        registry.provide(name, provider, version=record_version, package_id=self.package_id)
        self._record_undo(lambda: registry.revoke(name, package_id=self.package_id, provider=provider))
        return provider

    def require_contract(self, name: str, major: int | str | None = None) -> Any:
        """解析契约提供方：宿主核心契约（层 1）或已启用插件的运行期提供方（fail-closed）。"""

        requirement = _declared_ref(self.manifest, name, "requires")
        required_major = _normalize_major(major)
        if required_major is None and requirement is not None:
            required_major = _major(getattr(requirement, "version", "1") or "1")
        if name in CORE_CONTRACTS:
            return _resolve_core_provider(name, required_major)
        record = get_contract_registry().get(name)
        if record is None:
            label = f"要求主版本 {required_major}" if required_major else "未限定主版本"
            raise ContractRuntimeError(
                f"契约 {name} 不可用（contract unavailable）：{label}；当前无已启用提供方"
                f"（no provider；{CODE_CONTRACT_UNRESOLVED}）",
                CODE_CONTRACT_UNRESOLVED,
                name=name,
                required_major=required_major or "",
            )
        if required_major is not None and _major(record.version) != required_major:
            raise ContractRuntimeError(
                f"契约 {name} 主版本不匹配（contract major mismatch）：要求主版本 {required_major}；"
                f"当前提供方 {record.package_id or '<host>'}@{record.version}"
                f"（主版本 {_major(record.version)}；{CODE_CONTRACT_UNRESOLVED}）",
                CODE_CONTRACT_UNRESOLVED,
                name=name,
                required_major=required_major,
            )
        return record.provider
