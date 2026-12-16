#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""动态扩展点注册表（扩展点体系核心）.

扩展点先 ``define`` 后使用，贡献按 ``priority`` 降序（同级按登记序）调用；重复贡献未显式
``replace=True`` 即 fail-fast；主版本不一致须先 ``register_adapter`` 登记适配器并在登记时
自动包装；``define_alias`` 允许旧点 id 指向新点。``call`` 默认故障隔离（异常收集进报告并
继续），``error_policy="fail"`` / ``fail_fast=True`` 首个异常即停并计入 ``skipped``；
``executor`` 可注入沙箱执行器（异常 / 超时转 failure），``context`` 仅在提供方声明
``context`` 或 ``**kwargs`` 时透传；``reset`` 清空并恢复标准扩展点，``clear_all`` 全清。
"""

import inspect
import itertools
import re
import sys
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from dataclasses import replace as dataclass_replace
from typing import Any

from common.utils import get_logger

logger = get_logger(__name__)

_POINT_ID_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")
_CONTRIBUTION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.:-]*$")
_VERSION_RE = re.compile(r"^\d+(?:\.\d+)*$")
_ERROR_POLICIES = frozenset({"isolate", "collect", "fail"})
_OPTIONAL_KEYS = ("version", "priority", "package", "metadata", "replace")
_Caller = Callable[..., Any]


class ExtensionPointError(ValueError):
    """扩展点注册 / 校验 / 调用错误（可携带稳定 ``code``）。"""

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ExtensionPointSpec:
    point_id: str
    version: str = "1"
    category: str = ""
    description: str = ""
    error_policy: str = "isolate"
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExtensionContribution:
    point_id: str
    contribution_id: str
    provider: Callable[..., Any]
    version: str = "1"
    priority: int = 0
    package: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExtensionFailure:
    contribution_id: str
    error_type: str
    message: str


@dataclass(frozen=True)
class ExtensionCallReport:
    point_id: str
    results: tuple[Any, ...] = ()
    failures: tuple[ExtensionFailure, ...] = ()
    degraded: bool = False
    skipped: int = 0


@dataclass
class _Entry:
    contribution: ExtensionContribution
    sequence: int
    original_provider: Callable[..., Any]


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


class ExtensionPointRegistry:
    """线程安全的动态扩展点注册表（读写均基于快照）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._points: dict[str, ExtensionPointSpec] = {}
        self._entries: dict[str, dict[str, _Entry]] = {}
        self._aliases: dict[str, str] = {}
        self._adapters: dict[tuple[str, int], Callable[..., Any]] = {}
        self._sequence = itertools.count()

    def _canonical(self, point_id: str) -> str:
        current, seen = point_id, set()
        while current in self._aliases:
            if current in seen:
                raise ExtensionPointError(f"alias cycle at {current}", "alias_cycle")
            seen.add(current)
            current = self._aliases[current]
        return current

    def _require_point(self, point_id: Any) -> tuple[str, ExtensionPointSpec]:
        pid = _validate_point_id(point_id)
        canonical = self._canonical(pid)
        spec = self._points.get(canonical)
        if spec is None:
            raise ExtensionPointError(f"extension point {point_id!r} not defined", "unknown_point")
        return canonical, spec

    def _sorted_entries(self, point_id: str) -> list[_Entry]:
        entries = self._entries.get(point_id, {}).values()
        return sorted(entries, key=lambda entry: (-entry.contribution.priority, entry.sequence))

    def _bind_provider(self, point_id: str, point_version: str, provider: _Caller, version: str) -> _Caller:
        contribution_major = _major(version)
        if contribution_major == _major(point_version):
            return provider
        adapter = self._adapters.get((point_id, contribution_major))
        if adapter is None:
            raise ExtensionPointError(
                f"{point_id}: v{version} incompatible with {point_version}", "version_incompatible"
            )
        return _wrap_adapter(provider, adapter)

    def define(
        self,
        point_id: Any,
        *,
        version: str = "1",
        category: str = "",
        description: str = "",
        error_policy: str = "isolate",
        metadata: Mapping[str, Any] | None = None,
        replace: bool = False,
    ) -> ExtensionPointSpec:
        pid, ver = _validate_point_id(point_id), _validate_version(version)
        if error_policy not in _ERROR_POLICIES:
            raise ExtensionPointError(f"invalid error_policy {error_policy!r}", "invalid_error_policy")
        spec = ExtensionPointSpec(pid, ver, category, description, error_policy, _validate_metadata(metadata))
        with self._lock:
            if pid in self._aliases:
                raise ExtensionPointError(f"{pid} is an alias", "alias_conflict")
            existing = self._points.get(pid)
            if existing is not None and not replace:
                raise ExtensionPointError(f"point {pid} already defined", "point_exists")
            rebound: dict[str, _Entry] | None = None
            if existing is not None:
                rebound = {}
                for cid, entry in self._entries.get(pid, {}).items():
                    contribution = entry.contribution
                    provider = self._bind_provider(pid, ver, entry.original_provider, contribution.version)
                    if provider is not contribution.provider:
                        contribution = dataclass_replace(contribution, provider=provider)
                    rebound[cid] = _Entry(contribution, entry.sequence, entry.original_provider)
            self._points[pid] = spec
            if rebound is not None:
                self._entries[pid] = rebound
        return spec

    def define_alias(self, alias_id: Any, point_id: Any) -> str:
        alias, target = _validate_point_id(alias_id), _validate_point_id(point_id)
        with self._lock:
            if alias in self._points:
                raise ExtensionPointError(f"{alias} is a defined point", "alias_conflict")
            if alias in self._aliases:
                raise ExtensionPointError(f"alias {alias} exists", "alias_exists")
            canonical = self._canonical(target)
            if canonical not in self._points:
                raise ExtensionPointError(f"alias target {point_id!r} not defined", "unknown_point")
            self._aliases[alias] = canonical
        return canonical

    def resolve_point_id(self, point_id: Any) -> str:
        with self._lock:
            return self._require_point(point_id)[0]

    def register_adapter(self, point_id: Any, from_major: int, adapter: Callable[..., Any]) -> Callable[..., Any]:
        if not isinstance(from_major, int) or isinstance(from_major, bool) or from_major < 0:
            raise ExtensionPointError(f"invalid from_major {from_major!r}", "invalid_version")
        if not callable(adapter):
            raise TypeError(f"adapter must be callable, got {type(adapter).__name__}")
        with self._lock:
            canonical = self._require_point(point_id)[0]
            key = (canonical, from_major)
            if key in self._adapters:
                raise ExtensionPointError(f"adapter exists: {canonical}@{from_major}", "adapter_exists")
            self._adapters[key] = adapter
        return adapter

    def register(
        self,
        point_id: Any,
        contribution_id: Any,
        provider: Callable[..., Any],
        *,
        version: str = "1",
        priority: int = 0,
        package: str = "",
        metadata: Mapping[str, Any] | None = None,
        replace: bool = False,
    ) -> ExtensionContribution:
        cid, ver = _validate_contribution_id(contribution_id), _validate_version(version)
        if not callable(provider):
            raise TypeError(f"contribution provider must be callable, got {type(provider).__name__}")
        if not isinstance(priority, int) or isinstance(priority, bool):
            raise TypeError(f"contribution priority must be int, got {priority!r}")
        if not isinstance(package, str):
            raise TypeError(f"contribution package must be str, got {type(package).__name__}")
        meta = _validate_metadata(metadata)
        with self._lock:
            canonical, spec = self._require_point(point_id)
            effective = self._bind_provider(canonical, spec.version, provider, ver)
            contribution = ExtensionContribution(canonical, cid, effective, ver, priority, package, meta)
            entries = self._entries.setdefault(canonical, {})
            existing = entries.get(cid)
            if existing is not None and not replace:
                raise ExtensionPointError(f"contribution {cid} already registered", "duplicate_contribution")
            sequence = existing.sequence if existing is not None else next(self._sequence)
            entries[cid] = _Entry(contribution, sequence, provider)
        return contribution

    @staticmethod
    def _contribution_kwargs(item: Any) -> dict[str, Any]:
        if isinstance(item, ExtensionContribution):
            data = vars(item).copy()
            data.pop("point_id", None)
            return data
        if isinstance(item, Mapping):
            if "contribution_id" not in item or "provider" not in item:
                raise TypeError("register_many mapping requires contribution_id/provider")
            return {"contribution_id": item["contribution_id"], "provider": item["provider"]} | {
                key: item[key] for key in _OPTIONAL_KEYS if key in item
            }
        if isinstance(item, tuple) and len(item) == 2:
            return {"contribution_id": item[0], "provider": item[1]}
        raise TypeError(f"unsupported contribution spec: {type(item).__name__}")

    def register_many(self, point_id: Any, contributions: Iterable[Any]) -> list[ExtensionContribution]:
        return [self.register(point_id, **self._contribution_kwargs(item)) for item in contributions]

    def unregister(self, point_id: Any, contribution_id: Any) -> bool:
        cid = _validate_contribution_id(contribution_id)
        with self._lock:
            try:
                canonical = self._canonical(_validate_point_id(point_id))
                return self._entries.get(canonical, {}).pop(cid, None) is not None
            except ExtensionPointError:
                return False

    def unregister_package(self, package_id: str) -> int:
        if not isinstance(package_id, str) or not package_id:
            raise ExtensionPointError("invalid package_id", "invalid_package")
        removed = 0
        with self._lock:
            for pid, entries in list(self._entries.items()):
                for cid, entry in list(entries.items()):
                    if entry.contribution.package == package_id:
                        entries.pop(cid, None)
                        removed += 1
                if not entries:
                    self._entries.pop(pid, None)
        return removed

    def get(self, point_id: Any, contribution_id: Any = None) -> ExtensionPointSpec | ExtensionContribution | None:
        with self._lock:
            try:
                canonical = self._canonical(_validate_point_id(point_id))
                spec = self._points[canonical]
                if contribution_id is None:
                    return spec
                entry = self._entries.get(canonical, {}).get(_validate_contribution_id(contribution_id))
            except (ExtensionPointError, KeyError):
                return None
            return None if entry is None else entry.contribution

    def list_points(self) -> list[ExtensionPointSpec]:
        with self._lock:
            return [self._points[pid] for pid in sorted(self._points)]

    def list_aliases(self) -> dict[str, str]:
        with self._lock:
            return {alias: self._aliases[alias] for alias in sorted(self._aliases)}

    def list_contributions(self, point_id: Any) -> list[ExtensionContribution]:
        with self._lock:
            try:
                canonical = self._canonical(_validate_point_id(point_id))
            except ExtensionPointError:
                return []
            return [entry.contribution for entry in self._sorted_entries(canonical)]

    def _describe_point(self, canonical: str) -> dict[str, Any]:
        spec = self._points[canonical]
        return {
            "point_id": spec.point_id,
            "version": spec.version,
            "category": spec.category,
            "description": spec.description,
            "error_policy": spec.error_policy,
            "metadata": dict(spec.metadata),
            "aliases": sorted(alias for alias, target in self._aliases.items() if target == canonical),
            "adapters": sorted(from_major for point, from_major in self._adapters if point == canonical),
            "contributions": [
                {
                    "contribution_id": entry.contribution.contribution_id,
                    "version": entry.contribution.version,
                    "priority": entry.contribution.priority,
                    "package": entry.contribution.package,
                    "metadata": dict(entry.contribution.metadata),
                }
                for entry in self._sorted_entries(canonical)
            ],
        }

    def describe(self, point_id: Any = None) -> dict[str, Any]:
        with self._lock:
            if point_id is None:
                return {
                    "points": [self._describe_point(pid) for pid in sorted(self._points)],
                    "aliases": self.list_aliases(),
                }
            return self._describe_point(self._require_point(point_id)[0])

    def _snapshot_for_call(self, point_id: Any) -> tuple[str, ExtensionPointSpec, list[ExtensionContribution]]:
        with self._lock:
            canonical, spec = self._require_point(point_id)
            return canonical, spec, [entry.contribution for entry in self._sorted_entries(canonical)]

    @staticmethod
    def _invoke(
        provider: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        context: Any,
        executor: Callable[..., Any] | None,
    ) -> Any:
        call_kwargs = dict(kwargs)
        if context is not None and "context" not in call_kwargs and _accepts_context(provider):
            call_kwargs["context"] = context
        return executor(provider, *args, **call_kwargs) if executor is not None else provider(*args, **call_kwargs)

    def call(
        self,
        point_id: Any,
        *args: Any,
        context: Any = None,
        fail_fast: bool = False,
        executor: Callable[..., Any] | None = None,
        **kwargs: Any,
    ) -> ExtensionCallReport:
        """按序调用全部贡献；默认隔离异常并继续，``fail_fast`` / ``error_policy='fail'`` 遇错即停。"""
        canonical, spec, contributions = self._snapshot_for_call(point_id)
        results: list[Any] = []
        failures: list[ExtensionFailure] = []
        skipped = 0
        stop_on_error = fail_fast or spec.error_policy == "fail"
        for index, contribution in enumerate(contributions):
            try:
                value = self._invoke(contribution.provider, args, kwargs, context, executor)
            except Exception as exc:  # noqa: BLE001 扩展点故障隔离：单个贡献异常不阻断其余贡献
                logger.exception("extension provider failed: point=%s cid=%s", canonical, contribution.contribution_id)
                failures.append(ExtensionFailure(contribution.contribution_id, type(exc).__name__, str(exc)))
                if stop_on_error:
                    skipped = len(contributions) - index - 1
                    break
                continue
            results.append(value)
        return ExtensionCallReport(canonical, tuple(results), tuple(failures), bool(failures), skipped)

    def call_or_raise(self, point_id: Any, *args: Any, context: Any = None, **kwargs: Any) -> ExtensionCallReport:
        report = self.call(point_id, *args, context=context, fail_fast=True, **kwargs)
        if report.failures:
            first = report.failures[0]
            message = f"{report.point_id}/{first.contribution_id}: {first.error_type}: {first.message}"
            raise ExtensionPointError(message, "provider_failed")
        return report

    def call_first(self, point_id: Any, *args: Any, default: Any = None, **kwargs: Any) -> Any:
        """返回首个非 ``None`` 结果（异常隔离跳过）；全部无结果返回 ``default``。"""
        _canonical, _spec, contributions = self._snapshot_for_call(point_id)
        for contribution in contributions:
            try:
                value = self._invoke(contribution.provider, args, kwargs, None, None)
            except Exception:  # noqa: BLE001 首个非空结果语义：单个提供方失败隔离跳过
                logger.exception("extension provider failed: point=%s cid=%s", point_id, contribution.contribution_id)
                continue
            if value is not None:
                return value
        return default

    def chain(self, point_id: Any, initial: Any, *args: Any, **kwargs: Any) -> tuple[Any, ExtensionCallReport]:
        """值依次经各贡献转换（出错跳过并保留上一值），返回 ``(最终值, 报告)``。"""
        canonical, _spec, contributions = self._snapshot_for_call(point_id)
        value, produced, failures = initial, [], []
        for contribution in contributions:
            try:
                value = self._invoke(contribution.provider, (value, *args), kwargs, None, None)
            except Exception as exc:  # noqa: BLE001 转换链故障隔离：保留上一值并继续后续贡献
                logger.exception("extension chain failed: point=%s cid=%s", canonical, contribution.contribution_id)
                failures.append(ExtensionFailure(contribution.contribution_id, type(exc).__name__, str(exc)))
                continue
            produced.append(value)
        report = ExtensionCallReport(canonical, tuple(produced), tuple(failures), bool(failures))
        return value, report

    def clear_all(self) -> None:
        with self._lock:
            self._points, self._entries, self._aliases, self._adapters = {}, {}, {}, {}

    def reset_to_builtins(self) -> None:
        self.clear_all()
        from common.core.plugin import standard_points

        standard_points.register_standard_points(self)

    def reset(self) -> None:
        self.reset_to_builtins()

    def reset_point(self, point_id: Any) -> None:
        canonical = self._canonical(_validate_point_id(point_id))
        with self._lock:
            if canonical not in self._points:
                return
            self._aliases = {alias: target for alias, target in self._aliases.items() if target != canonical}
            self._entries.pop(canonical, None)
            self._adapters = {key: value for key, value in self._adapters.items() if key[0] != canonical}
        module = sys.modules.get("common.core.plugin.standard_points")
        if module is not None:
            module.restore_standard_point(self, canonical)


_DEFAULT_LOCK = threading.RLock()
_DEFAULT_REGISTRY: ExtensionPointRegistry | None = None


def get_extension_registry() -> ExtensionPointRegistry:
    """获取进程级默认扩展点注册表（懒创建）。"""
    global _DEFAULT_REGISTRY
    with _DEFAULT_LOCK:
        if _DEFAULT_REGISTRY is None:
            _DEFAULT_REGISTRY = ExtensionPointRegistry()
        return _DEFAULT_REGISTRY


def reset_extension_points() -> None:
    """重置进程级默认注册表：清空自定义内容并重新登记标准扩展点。"""
    get_extension_registry().reset_to_builtins()
