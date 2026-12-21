#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""动态扩展点注册表（扩展点体系核心）：``define`` 后使用，``call`` 默认故障隔离并按贡献透传 ``contribution_id``。"""

import itertools
import sys
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace as dataclass_replace
from typing import Any

from common.core.package.issue_codes import CODE_ALIAS_CYCLE, CODE_UNKNOWN_POINT
from common.core.plugin.extension_point_models import (
    _ERROR_POLICIES,
    _OPTIONAL_KEYS,
    RevisionMixin,
    _accepts_context,
    _Entry,
    _major,
    _validate_contribution_id,
    _validate_metadata,
    _validate_point_id,
    _validate_stability,
    _validate_version,
    _wrap_adapter,
)
from common.core.plugin.extension_point_models import (
    ExtensionCallReport as ExtensionCallReport,
)
from common.core.plugin.extension_point_models import (
    ExtensionContribution as ExtensionContribution,
)
from common.core.plugin.extension_point_models import (
    ExtensionFailure as ExtensionFailure,
)
from common.core.plugin.extension_point_models import (
    ExtensionPointError as ExtensionPointError,
)
from common.core.plugin.extension_point_models import (
    ExtensionPointSpec as ExtensionPointSpec,
)
from common.core.plugin.extension_point_models import (
    _accepts_contribution_id as _accepts_contribution_id,
)
from common.utils import get_logger

logger = get_logger(__name__)

_Caller = Callable[..., Any]


class ExtensionPointRegistry(RevisionMixin):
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
                raise ExtensionPointError(
                    f"扩展点别名存在环（alias cycle at {current}）", CODE_ALIAS_CYCLE, reason="alias_cycle"
                )
            seen.add(current)
            current = self._aliases[current]
        return current

    def _require_point(self, point_id: Any) -> tuple[str, ExtensionPointSpec]:
        pid = _validate_point_id(point_id)
        canonical = self._canonical(pid)
        spec = self._points.get(canonical)
        if spec is None:
            raise ExtensionPointError(
                f"扩展点 {point_id!r} 未定义（not defined）", CODE_UNKNOWN_POINT, reason="unknown_point"
            )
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
        stability: str = "experimental",
    ) -> ExtensionPointSpec:
        pid, ver = _validate_point_id(point_id), _validate_version(version)
        if error_policy not in _ERROR_POLICIES:
            raise ExtensionPointError(
                f"非法 error_policy（invalid error_policy）：{error_policy!r}", "invalid_error_policy"
            )
        stability = _validate_stability(stability)
        spec = ExtensionPointSpec(
            pid, ver, category, description, error_policy, _validate_metadata(metadata), stability
        )
        with self._lock:
            if pid in self._aliases:
                raise ExtensionPointError(f"扩展点 {pid} 是别名（is an alias）", "alias_conflict")
            existing = self._points.get(pid)
            if existing is not None and not replace:
                raise ExtensionPointError(f"扩展点 {pid} 已定义（point already defined）", "point_exists")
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
                raise ExtensionPointError(f"别名 {alias} 是已定义扩展点（is a defined point）", "alias_conflict")
            if alias in self._aliases:
                raise ExtensionPointError(f"别名 {alias} 已存在（alias exists）", "alias_exists")
            canonical = self._canonical(target)
            if canonical not in self._points:
                raise ExtensionPointError(
                    f"别名目标 {point_id!r} 未定义（not defined）", CODE_UNKNOWN_POINT, reason="unknown_point"
                )
            self._aliases[alias] = canonical
        return canonical

    def resolve_point_id(self, point_id: Any) -> str:
        with self._lock:
            return self._require_point(point_id)[0]

    def register_adapter(self, point_id: Any, from_major: int, adapter: Callable[..., Any]) -> Callable[..., Any]:
        if not isinstance(from_major, int) or isinstance(from_major, bool) or from_major < 0:
            raise ExtensionPointError(f"非法 from_major {from_major!r}（invalid from_major）", "invalid_version")
        if not callable(adapter):
            raise TypeError(f"adapter 必须可调用（callable），收到 {type(adapter).__name__}")
        with self._lock:
            canonical = self._require_point(point_id)[0]
            key = (canonical, from_major)
            if key in self._adapters:
                raise ExtensionPointError(f"适配器已存在（adapter exists）：{canonical}@{from_major}", "adapter_exists")
            self._adapters[key] = adapter
            self._bump_revision()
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
            raise TypeError(f"contribution provider 必须可调用（callable），收到 {type(provider).__name__}")
        if not isinstance(priority, int) or isinstance(priority, bool):
            raise TypeError(f"contribution priority 必须是 int（must be int），收到 {priority!r}")
        if not isinstance(package, str):
            raise TypeError(f"contribution package 必须是 str（must be str），收到 {type(package).__name__}")
        meta = _validate_metadata(metadata)
        with self._lock:
            canonical, spec = self._require_point(point_id)
            effective = self._bind_provider(canonical, spec.version, provider, ver)
            contribution = ExtensionContribution(canonical, cid, effective, ver, priority, package, meta)
            entries = self._entries.setdefault(canonical, {})
            existing = entries.get(cid)
            if existing is not None and not replace:
                raise ExtensionPointError(f"贡献 {cid} 已注册（already registered）", "duplicate_contribution")
            sequence = existing.sequence if existing is not None else next(self._sequence)
            entries[cid] = _Entry(contribution, sequence, provider)
            self._bump_revision()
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
                removed = self._entries.get(canonical, {}).pop(cid, None) is not None
            except ExtensionPointError:
                return False
            if removed:
                self._bump_revision()
            return removed

    def unregister_package(self, package_id: str) -> int:
        if not isinstance(package_id, str) or not package_id:
            raise ExtensionPointError("非法 package_id（invalid package_id）", "invalid_package")
        removed = 0
        with self._lock:
            for pid, entries in list(self._entries.items()):
                for cid, entry in list(entries.items()):
                    if entry.contribution.package == package_id:
                        entries.pop(cid, None)
                        removed += 1
                if not entries:
                    self._entries.pop(pid, None)
            if removed:
                self._bump_revision()
        return removed

    @staticmethod
    def _is_standard_point(point_id: str) -> bool:
        from common.core.plugin.standard_points import STANDARD_EXTENSION_POINTS

        return point_id in STANDARD_EXTENSION_POINTS

    def remove_point(
        self,
        point_id: Any,
        *,
        remove_contributions: bool = False,
        allow_standard: bool = False,
    ) -> bool:
        """移除扩展点声明（连同别名与适配器）；点不存在时幂等返回 ``False``。

        标准点默认拒绝（``allow_standard=True`` 才允许）；有贡献须 ``remove_contributions=True``；
        别名与适配器一并清理，在途调用持有快照；非法 ``point_id`` 抛 ``ExtensionPointError``。
        """
        pid = _validate_point_id(point_id)
        with self._lock:
            canonical = self._canonical(pid)
            if canonical not in self._points:
                return False
            if not allow_standard and self._is_standard_point(canonical):
                raise ExtensionPointError(f"标准扩展点 {canonical!r} 不可移除（cannot be removed）", "standard_point")
            entries = self._entries.get(canonical, {})
            if entries and not remove_contributions:
                raise ExtensionPointError(
                    f"扩展点 {canonical!r} 仍有 {len(entries)} 个贡献（still has contributions）；"
                    "请先撤销或传 remove_contributions=True",
                    "point_has_contributions",
                )
            self._points.pop(canonical, None)
            self._entries.pop(canonical, None)
            self._aliases = {alias: target for alias, target in self._aliases.items() if target != canonical}
            self._adapters = {key: value for key, value in self._adapters.items() if key[0] != canonical}
            self._bump_revision()
            return True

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
            "stability": spec.stability,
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
        contribution: ExtensionContribution | None = None,
    ) -> Any:
        call_kwargs = dict(kwargs)
        if context is not None and "context" not in call_kwargs and _accepts_context(provider):
            call_kwargs["context"] = context
        if executor is not None and contribution is not None and _accepts_contribution_id(executor):
            call_kwargs.setdefault("contribution_id", contribution.contribution_id)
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
                value = self._invoke(contribution.provider, args, kwargs, context, executor, contribution)
            except BaseException as exc:  # noqa: BLE001 扩展点故障隔离：单个贡献异常不阻断其余贡献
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

    def call_first(
        self,
        point_id: Any,
        *args: Any,
        default: Any = None,
        context: Any = None,
        executor: Callable[..., Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        """返回首个非 ``None`` 结果（异常隔离跳过）；``context`` / ``executor`` 与 ``call`` 同口径。"""
        _canonical, _spec, contributions = self._snapshot_for_call(point_id)
        for contribution in contributions:
            try:
                value = self._invoke(contribution.provider, args, kwargs, context, executor, contribution)
            except BaseException:  # noqa: BLE001 首个非空结果语义：单个提供方失败隔离跳过
                logger.exception("extension provider failed: point=%s cid=%s", point_id, contribution.contribution_id)
                continue
            if value is not None:
                return value
        return default

    def chain(
        self,
        point_id: Any,
        initial: Any,
        *args: Any,
        context: Any = None,
        executor: Callable[..., Any] | None = None,
        **kwargs: Any,
    ) -> tuple[Any, ExtensionCallReport]:
        """值依次经各贡献转换（出错跳过并保留上一值），返回 ``(最终值, 报告)``；``context`` / ``executor`` 同 ``call``。"""
        canonical, _spec, contributions = self._snapshot_for_call(point_id)
        value, produced, failures = initial, [], []
        for contribution in contributions:
            try:
                value = self._invoke(contribution.provider, (value, *args), kwargs, context, executor, contribution)
            except BaseException as exc:  # noqa: BLE001 转换链故障隔离：保留上一值并继续后续贡献
                logger.exception("extension chain failed: point=%s cid=%s", canonical, contribution.contribution_id)
                failures.append(ExtensionFailure(contribution.contribution_id, type(exc).__name__, str(exc)))
                continue
            produced.append(value)
        report = ExtensionCallReport(canonical, tuple(produced), tuple(failures), bool(failures))
        return value, report

    def clear_all(self) -> None:
        with self._lock:
            self._points, self._entries, self._aliases, self._adapters = {}, {}, {}, {}
            self._bump_revision()

    def reset_to_builtins(self) -> None:
        self.clear_all()
        from common.core.plugin import standard_points

        standard_points.register_standard_points(self)
        if globals().get("_DEFAULT_REGISTRY") is self:
            standard_points.install_standard_point_builtins()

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
            self._bump_revision()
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
