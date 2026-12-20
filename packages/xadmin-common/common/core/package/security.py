#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""清单安全扩展声明（``permissions`` / ``sandbox``）的解析与校验。

- ``permissions``：字符串数组，权限名须为小写点分至少两段，支持 ``*`` 与 ``prefix.*``，
  重复声明按错误处理（fail-fast，不去重）；
- ``sandbox``：严格字段集（未知字段报错），``mode`` 仅 ``inprocess`` / ``subprocess``，
  ``timeoutMs`` / ``maxConcurrency`` / ``circuitBreakerThreshold`` / ``resetMs`` 为正整数，
  ``memoryMb`` / ``cpuSeconds`` 为非负整数（0 表示不设）；各数值字段另有硬上限
  （见 :data:`SANDBOX_LIMITS`），超限按 ``XADM-PKG-102`` 拒绝；缺省字段回落默认声明。

解析期（``load_package_manifest``）直接抛 :class:`PackageManifestError`：类型 / 未知字段 /
sandbox 枚举与数值范围用 ``XADM-PKG-102``，非法权限名 / 重复声明用 ``XADM-PKG-103``；校验期
（``validate_package_manifest``）以同样规则产出 ``Problem``，覆盖直接构造清单的场景。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .models import (
    WILDCARD_PERMISSION,
    PackageManifest,
    PackageManifestError,
    SandboxDeclaration,
    is_valid_declared_permission_name,
)

_SANDBOX_MODES = frozenset({"inprocess", "subprocess"})
_SANDBOX_KEYS = frozenset(
    {"mode", "timeoutMs", "maxConcurrency", "circuitBreakerThreshold", "resetMs", "memoryMb", "cpuSeconds"}
)
#: sandbox 数值字段上下界（snake_case 字段名 → (最小值, 最大值)）；上限防超大超时 / 并发 / 资源声明
SANDBOX_LIMITS: dict[str, tuple[int, int]] = {
    "timeout_ms": (1, 300_000),
    "max_concurrency": (1, 64),
    "circuit_breaker_threshold": (1, 100),
    "reset_ms": (1, 3_600_000),
    "memory_mb": (0, 4096),
    "cpu_seconds": (0, 3600),
}


def parse_permissions(data: dict[str, Any], path: Path) -> tuple[str, ...]:
    """解析 ``permissions``：字符串数组、权限名合法且不重复（重复声明按错误处理）。"""

    value = data.get("permissions")
    if value is None:
        return ()
    if not isinstance(value, list):
        raise PackageManifestError(f"{path} 的 permissions 必须是字符串数组", "XADM-PKG-102")
    permissions: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise PackageManifestError(f"{path} 的 permissions[{index}] 必须是字符串", "XADM-PKG-102")
        name = item.strip()
        if name == WILDCARD_PERMISSION:
            raise PackageManifestError(
                f"{path} 的 permissions[{index}] 不得声明顶层通配 *：请声明具体权限或 prefix.*",
                "XADM-PKG-103",
            )
        if not is_valid_declared_permission_name(name):
            raise PackageManifestError(
                f"{path} 的 permissions[{index}] {item!r} 不合法：须为小写点分至少两段，或 prefix.*（顶层 * 仅限宿主授权）",
                "XADM-PKG-103",
            )
        if name in seen:
            raise PackageManifestError(f"{path} 的 permissions 重复声明：{name}", "XADM-PKG-103")
        seen.add(name)
        permissions.append(name)
    return tuple(permissions)


def _sandbox_int(payload: dict[str, Any], key: str, default: int, path: Path, *, field: str) -> int:
    value = payload.get(key)
    if value is None:
        return default
    minimum, maximum = SANDBOX_LIMITS[field]
    label = "非负整数" if minimum == 0 else "正整数"
    if isinstance(value, bool) or not isinstance(value, int):
        raise PackageManifestError(f"{path} 的 sandbox.{key} 必须是整数", "XADM-PKG-102")
    if value < minimum:
        raise PackageManifestError(f"{path} 的 sandbox.{key} 必须是{label}，得到 {value}", "XADM-PKG-102")
    if value > maximum:
        raise PackageManifestError(f"{path} 的 sandbox.{key} 超过上限 {maximum}，得到 {value}", "XADM-PKG-102")
    return value


def parse_sandbox(data: dict[str, Any], path: Path) -> SandboxDeclaration:
    """解析 ``sandbox``：严格字段集 + 枚举 / 数值范围（含上限）校验（缺省字段回落默认声明）。"""

    raw = data.get("sandbox")
    if raw is None:
        payload: dict[str, Any] = {}
    elif not isinstance(raw, dict):
        raise PackageManifestError(f"{path} 的 sandbox 必须是 JSON 对象", "XADM-PKG-102")
    else:
        payload = raw
    unknown = sorted(set(payload) - _SANDBOX_KEYS)
    if unknown:
        raise PackageManifestError(f"{path} 的 sandbox 包含未知字段：{'、'.join(unknown)}", "XADM-PKG-102")
    defaults = SandboxDeclaration()
    raw_mode = payload.get("mode")
    if raw_mode is None:
        mode = defaults.mode
    elif not isinstance(raw_mode, str):
        raise PackageManifestError(f"{path} 的 sandbox.mode 必须是字符串", "XADM-PKG-102")
    elif raw_mode.strip() not in _SANDBOX_MODES:
        choices = " / ".join(sorted(_SANDBOX_MODES))
        raise PackageManifestError(f"{path} 的 sandbox.mode {raw_mode!r} 不合法：仅支持 {choices}", "XADM-PKG-102")
    else:
        mode = raw_mode.strip()
    return SandboxDeclaration(
        mode=mode,
        timeout_ms=_sandbox_int(payload, "timeoutMs", defaults.timeout_ms, path, field="timeout_ms"),
        max_concurrency=_sandbox_int(
            payload, "maxConcurrency", defaults.max_concurrency, path, field="max_concurrency"
        ),
        circuit_breaker_threshold=_sandbox_int(
            payload,
            "circuitBreakerThreshold",
            defaults.circuit_breaker_threshold,
            path,
            field="circuit_breaker_threshold",
        ),
        reset_ms=_sandbox_int(payload, "resetMs", defaults.reset_ms, path, field="reset_ms"),
        memory_mb=_sandbox_int(payload, "memoryMb", defaults.memory_mb, path, field="memory_mb"),
        cpu_seconds=_sandbox_int(payload, "cpuSeconds", defaults.cpu_seconds, path, field="cpu_seconds"),
    )


def check_permissions(manifest: PackageManifest, add: Any) -> None:
    """校验 ``permissions`` 声明（直接构造清单时同样生效）：命名合法且不重复。"""

    seen: set[str] = set()
    for name in manifest.permissions:
        if name == WILDCARD_PERMISSION or not is_valid_declared_permission_name(name):
            if name == WILDCARD_PERMISSION:
                add("XADM-PKG-103", "permissions 不得声明顶层通配 *：请声明具体权限或 prefix.*")
                continue
            add(
                "XADM-PKG-103",
                f"permissions 中的 {name!r} 不合法：须为小写点分至少两段，或 prefix.*（顶层 * 仅限宿主授权）",
            )
            continue
        if name in seen:
            add("XADM-PKG-103", f"permissions 重复声明：{name}")
        seen.add(name)


def check_sandbox(manifest: PackageManifest, add: Any) -> None:
    """校验 ``sandbox`` 声明（直接构造清单时同样生效）：模式枚举与数值范围（含上限）。"""

    sandbox = manifest.sandbox
    if sandbox.mode not in _SANDBOX_MODES:
        choices = " / ".join(sorted(_SANDBOX_MODES))
        add("XADM-PKG-102", f"sandbox.mode {sandbox.mode!r} 不合法：仅支持 {choices}")
    positives = (
        ("timeoutMs", "timeout_ms", sandbox.timeout_ms),
        ("maxConcurrency", "max_concurrency", sandbox.max_concurrency),
        ("circuitBreakerThreshold", "circuit_breaker_threshold", sandbox.circuit_breaker_threshold),
        ("resetMs", "reset_ms", sandbox.reset_ms),
    )
    for camel, field_name, value in positives:
        _minimum, maximum = SANDBOX_LIMITS[field_name]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            add("XADM-PKG-102", f"sandbox.{camel} {value!r} 不合法：必须是正整数")
        elif value > maximum:
            add("XADM-PKG-102", f"sandbox.{camel} {value!r} 超过上限 {maximum}")
    non_negatives = (("memoryMb", "memory_mb", sandbox.memory_mb), ("cpuSeconds", "cpu_seconds", sandbox.cpu_seconds))
    for camel, field_name, value in non_negatives:
        _minimum, maximum = SANDBOX_LIMITS[field_name]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            add("XADM-PKG-102", f"sandbox.{camel} {value!r} 不合法：必须是非负整数")
        elif value > maximum:
            add("XADM-PKG-102", f"sandbox.{camel} {value!r} 超过上限 {maximum}")
