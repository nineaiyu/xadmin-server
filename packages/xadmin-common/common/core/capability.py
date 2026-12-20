#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一能力（Capability / SPI）注册表（内核）。

面向插件与官方包的统一扩展点注册表：核心不感知具体包，提供方经
``register_capability`` / ``@capability`` 登记能力，消费侧经 ``get_capability``
探测并按名取用（缺失返回 ``default``，便于可选能力降级）。

约定：

- 能力名统一小写点分命名（``<domain>.<capability>``，如 ``approval.biz_renderer.leave``）；
  版本为数字点分串（主版本语义，如 ``"1"`` / ``"1.2"``）；
- 重复登记同一能力 fail-fast（静默覆盖是扩展点最难排查的故障形态），
  确需替换须显式 ``replace=True``；
- 内置能力（内核 / 官方包导入期登记）与运行期扩展分开存放：``reset_capabilities``
  只丢弃运行期扩展、回到内置态（与 ``common.core.registry.Registry.reset`` 同口径）；
- 读写均加锁，支持多线程并发注册与查询；返回值均为副本，外部修改不影响注册表。
"""

import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, TypeVar

#: 能力名：小写点分，至少两段（domain.capability，可继续细分）
_CAPABILITY_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")
#: 归属包名：小写点分（可为空串表示未声明）
_PACKAGE_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*$")
#: 版本号：数字点分串（主版本 / 次版本）
_VERSION_RE = re.compile(r"^\d+(?:\.\d+)*$")

_F = TypeVar("_F")


@dataclass(frozen=True)
class CapabilityRecord:
    """单个已登记能力的元数据快照（只读视图）。"""

    name: str
    provider: Any
    version: str = "1"
    package: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


_LOCK = threading.RLock()
#: 内置能力（导入期登记；reset 保留）
_BUILTINS: dict[str, CapabilityRecord] = {}
#: 运行期扩展（register_capability / @capability 写入；可覆盖内置项）
_EXTRAS: dict[str, CapabilityRecord] = {}


def _validate_name(name: Any) -> str:
    if not isinstance(name, str) or not _CAPABILITY_NAME_RE.match(name):
        raise ValueError(
            f"能力名 {name!r} 不合法（capability name is invalid；需为小写点分命名，如 '<domain>.<capability>'）"
        )
    return name


def _validate_version(version: Any) -> str:
    if not isinstance(version, str) or not _VERSION_RE.match(version):
        raise ValueError(
            f"能力版本 {version!r} 不合法（capability version is invalid；需为数字点分串，如 '1' / '1.2'）"
        )
    return version


def _validate_package(package: Any) -> str:
    if not isinstance(package, str) or (package and not _PACKAGE_RE.match(package)):
        raise ValueError(f"能力归属包 {package!r} 不合法（capability package is invalid；需为小写点分包名或空串）")
    return package


def _build_record(
    name: str,
    provider: Any,
    version: str,
    package: str,
    metadata: Mapping[str, Any] | None,
) -> CapabilityRecord:
    _validate_name(name)
    _validate_version(version)
    _validate_package(package)
    if metadata is not None and not isinstance(metadata, Mapping):
        raise TypeError(
            f"能力 metadata 必须是映射（capability metadata must be a mapping），收到 {type(metadata).__name__}"
        )
    return CapabilityRecord(
        name=name,
        provider=provider,
        version=version,
        package=package,
        metadata=dict(metadata or {}),
    )


def _lookup(name: str) -> CapabilityRecord | None:
    record = _EXTRAS.get(name)
    if record is not None:
        return record
    return _BUILTINS.get(name)


def register_capability(
    name: str,
    provider: Any,
    *,
    version: str = "1",
    package: str = "",
    replace: bool = False,
    metadata: Mapping[str, Any] | None = None,
) -> Any:
    """登记能力（二开 / 运行期贡献入口），返回 ``provider``。

    同名能力已存在且未显式 ``replace=True`` 时 fail-fast；``replace=True``
    写入运行期覆盖层，撤销覆盖后回落内置实现。
    """
    record = _build_record(name, provider, version, package, metadata)
    with _LOCK:
        if not replace and (name in _EXTRAS or name in _BUILTINS):
            raise ValueError(
                f"能力 {name!r} 已注册（capability already registered；重复注册；替换请显式 replace=True）"
            )
        _EXTRAS[name] = record
    return provider


def register_builtin_capability(
    name: str,
    provider: Any,
    *,
    version: str = "1",
    package: str = "",
    metadata: Mapping[str, Any] | None = None,
) -> Any:
    """登记内核 / 官方包内置能力（导入期调用；``reset_capabilities`` 保留）。"""
    record = _build_record(name, provider, version, package, metadata)
    with _LOCK:
        if name in _BUILTINS or name in _EXTRAS:
            raise ValueError(f"内置能力 {name!r} 已声明（builtin capability already declared；重复注册）")
        _BUILTINS[name] = record
    return provider


def unregister_capability(name: str) -> bool:
    """移除能力登记（优先丢弃运行期覆盖；幂等，未登记返回 ``False``）。"""
    _validate_name(name)
    with _LOCK:
        if name in _EXTRAS:
            _EXTRAS.pop(name)
            return True
        if name in _BUILTINS:
            _BUILTINS.pop(name)
            return True
    return False


def get_capability(name: str, default: Any = None) -> Any:
    """按名取能力提供方；未登记返回 ``default``（可选能力探测降级用）。"""
    with _LOCK:
        record = _lookup(name)
        return default if record is None else record.provider


def get_capability_record(name: str) -> CapabilityRecord | None:
    """按名取能力元数据快照（未登记返回 ``None``）。"""
    with _LOCK:
        return _lookup(name)


def list_capabilities(prefix: str = "") -> dict[str, CapabilityRecord]:
    """已登记能力快照（按登记顺序：内置在前、运行期扩展在后；可按前缀过滤）。"""
    with _LOCK:
        merged: dict[str, CapabilityRecord] = {}
        for name, record in _BUILTINS.items():
            if name.startswith(prefix):
                merged[name] = _EXTRAS.get(name, record)
        for name, record in _EXTRAS.items():
            if name not in merged and name.startswith(prefix):
                merged[name] = record
        return merged


def reset_capabilities(prefix: str = "") -> None:
    """丢弃运行期扩展能力（测试隔离 / 扩展热清理；内置能力保持）。"""
    with _LOCK:
        if not prefix:
            _EXTRAS.clear()
            return
        for name in [item for item in _EXTRAS if item.startswith(prefix)]:
            _EXTRAS.pop(name, None)


def capability(
    name: str,
    *,
    version: str = "1",
    package: str = "",
    replace: bool = False,
    metadata: Mapping[str, Any] | None = None,
) -> Callable[[_F], _F]:
    """装饰器：把被装饰对象登记为能力并原样返回（``@capability("domain.cap")``）。"""

    def decorator(provider: _F) -> _F:
        register_capability(
            name,
            provider,
            version=version,
            package=package,
            replace=replace,
            metadata=metadata,
        )
        return provider

    return decorator
