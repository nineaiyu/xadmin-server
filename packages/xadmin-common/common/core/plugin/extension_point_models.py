#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""扩展点数据类型、校验辅助与版本适配包装（扩展点公共契约）.

从 ``extension_points`` 拆出以控制单文件行数：注册表、插件上下文与标准点目录共用
这些类型与校验函数；``common.core.plugin.extension_points`` 继续再导出同名符号，
外部导入路径保持不变。
"""

import inspect
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

_POINT_ID_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")
_CONTRIBUTION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.:-]*$")
_VERSION_RE = re.compile(r"^\d+(?:\.\d+)*$")
_ERROR_POLICIES = frozenset({"isolate", "collect", "fail"})
_STABILITIES = frozenset({"stable", "experimental", "internal"})
_OPTIONAL_KEYS = ("version", "priority", "package", "metadata", "replace")


class ExtensionPointError(ValueError):
    """扩展点注册 / 校验 / 调用错误（可携带稳定 ``code``）。"""

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ExtensionPointSpec:
    """已定义扩展点的不可变声明（版本 / 分类 / 说明 / 异常策略 / 元数据）。"""

    point_id: str
    version: str = "1"
    category: str = ""
    description: str = ""
    error_policy: str = "isolate"
    metadata: Mapping[str, Any] = field(default_factory=dict)
    stability: str = "experimental"

    def __post_init__(self) -> None:
        _validate_stability(self.stability)


@dataclass(frozen=True)
class ExtensionContribution:
    """扩展点贡献的不可变登记记录（含适配器包装后的 provider）。"""

    point_id: str
    contribution_id: str
    provider: Callable[..., Any]
    version: str = "1"
    priority: int = 0
    package: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExtensionFailure:
    """单个贡献调用失败的结构化记录。"""

    contribution_id: str
    error_type: str
    message: str


@dataclass(frozen=True)
class ExtensionCallReport:
    """扩展点一次调用的聚合报告（结果 / 失败 / 降级 / 跳过数）。"""

    point_id: str
    results: tuple[Any, ...] = ()
    failures: tuple[ExtensionFailure, ...] = ()
    degraded: bool = False
    skipped: int = 0


@dataclass
class _Entry:
    """注册表内部条目：贡献 + 登记序 + 未适配的原始提供方。"""

    contribution: ExtensionContribution
    sequence: int
    original_provider: Callable[..., Any]


class RevisionMixin:
    """内容修订号（单调递增）：贡献 / 适配器 / 清空等变更入口调用 ``_bump_revision``。"""

    _lock: Any
    _revision: int = 0

    @property
    def revision(self) -> int:
        with self._lock:
            return self._revision

    def _bump_revision(self) -> None:
        self._revision += 1


def _validate_id(value: Any, label: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        raise ExtensionPointError(f"{label} {value!r} invalid", f"invalid_{label}")
    return value


def _validate_point_id(value: Any) -> str:
    return _validate_id(value, "point_id", _POINT_ID_RE)


def _validate_contribution_id(value: Any) -> str:
    return _validate_id(value, "contribution_id", _CONTRIBUTION_ID_RE)


def _validate_version(value: Any) -> str:
    return _validate_id(value, "version", _VERSION_RE)


def _validate_stability(value: Any) -> str:
    if not isinstance(value, str) or value not in _STABILITIES:
        raise ExtensionPointError(f"invalid stability {value!r}", "invalid_stability")
    return value


def _validate_metadata(metadata: Any) -> dict[str, Any]:
    if metadata is None:
        return {}
    if not isinstance(metadata, Mapping):
        raise TypeError(f"extension metadata must be a mapping, got {type(metadata).__name__}")
    return dict(metadata)


def _major(version: str) -> int:
    return int(version.split(".", 1)[0])


def _wrap_adapter(provider: Callable[..., Any], adapter: Callable[..., Any]) -> Callable[..., Any]:
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        return adapter(provider, *args, **kwargs)

    setattr(wrapped, "__wrapped__", provider)  # noqa: B010 动态附加 __wrapped__ 供 inspect.signature 追踪原始签名
    return wrapped


def _accepts_context(provider: Callable[..., Any]) -> bool:
    try:
        params = inspect.signature(provider).parameters.values()
        return any(p.name == "context" or p.kind is inspect.Parameter.VAR_KEYWORD for p in params)
    except (TypeError, ValueError):
        return False
