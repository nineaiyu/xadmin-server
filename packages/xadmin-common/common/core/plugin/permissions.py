#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件权限管控体系：权限命名校验、安全上下文、宿主策略、风险分级与审计钩子。

:class:`PermissionPolicy` 的信任等级由宿主经 ``TrustResolver`` 判定（清单 ``kind`` 不参与
授权）：仅 ``builtin`` 或 ``allow_all`` 授予 ``*``；其余为清单合法声明 + 宿主
``trusted_permissions``，配置授权解析器（``GrantResolver``）时再与授权账本求交集。
权限上下文存放在 ``contextvars.ContextVar`` 中（线程 / 协程局部，可嵌套）；
:func:`require_permission` / :func:`permission_guard` 负责越权拒绝与审计钩子通知。
本模块只做权限判定，不直接写数据库 / 发领域事件，避免与调用方形成循环依赖。
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from common.core.package.models import is_valid_declared_permission_name, is_valid_permission_name
from common.core.package.trust import TrustLevel, TrustResolver, default_trust_resolver
from common.core.plugin.execution_trust import evaluate_execution_denial
from common.core.plugin.loose_policy_warning import warn_default_loose_policy
from common.utils import get_logger

logger = get_logger(__name__)

#: 通配全部权限
WILDCARD = "*"

LIFECYCLE_MANAGE = "lifecycle.manage"
EXTENSION_REGISTER = "extension.register"
EVENT_SUBSCRIBE = "event.subscribe"
EVENT_PUBLISH = "event.publish"
CAPABILITY_REGISTER = "capability.register"
SERVICE_REGISTER = "service.register"
ROUTE_REGISTER = "route.register"
SETTINGS_READ = "settings.read"
SETTINGS_WRITE = "settings.write"
DATA_READ = "data.read"
DATA_WRITE = "data.write"
NETWORK_OUTBOUND = "network.outbound"
FILESYSTEM_READ = "filesystem.read"
FILESYSTEM_WRITE = "filesystem.write"
SANDBOX_SPAWN = "sandbox.spawn"

#: 框架约定的常用插件权限集合
KNOWN_PERMISSIONS: frozenset[str] = frozenset(
    {
        LIFECYCLE_MANAGE,
        EXTENSION_REGISTER,
        EVENT_SUBSCRIBE,
        EVENT_PUBLISH,
        CAPABILITY_REGISTER,
        SERVICE_REGISTER,
        ROUTE_REGISTER,
        SETTINGS_READ,
        SETTINGS_WRITE,
        DATA_READ,
        DATA_WRITE,
        NETWORK_OUTBOUND,
        FILESYSTEM_READ,
        FILESYSTEM_WRITE,
        SANDBOX_SPAWN,
    }
)

#: 权限风险分级（``high`` / ``medium`` / ``low``；未登记权限默认 ``medium``）
PERMISSION_RISKS: dict[str, str] = {
    LIFECYCLE_MANAGE: "high",
    EXTENSION_REGISTER: "high",
    CAPABILITY_REGISTER: "high",
    ROUTE_REGISTER: "high",
    SETTINGS_WRITE: "high",
    NETWORK_OUTBOUND: "high",
    FILESYSTEM_WRITE: "high",
    SANDBOX_SPAWN: "high",
    EVENT_SUBSCRIBE: "medium",
    EVENT_PUBLISH: "medium",
    DATA_WRITE: "medium",
    FILESYSTEM_READ: "medium",
    SETTINGS_READ: "low",
    DATA_READ: "low",
    SERVICE_REGISTER: "low",
}

#: 高风险权限集合
HIGH_RISK_PERMISSIONS: frozenset[str] = frozenset(name for name, risk in PERMISSION_RISKS.items() if risk == "high")


def is_high_risk_permission(name: str) -> bool:
    """权限名是否属于高风险（未登记权限按 ``medium`` 处理）。"""

    return PERMISSION_RISKS.get(name, "medium") == "high"


#: 默认授权解析器：入参为 package_id，返回已授权限集（``None`` = 该包未被控制面托管）
GrantResolver = Callable[[str], frozenset[str] | None]

_GRANT_RESOLVER_LOCK = threading.RLock()
_GRANT_STATE: dict[str, GrantResolver | None] = {"resolver": None}


def set_default_grant_resolver(resolver: GrantResolver | None) -> GrantResolver | None:
    """设置模块级默认授权解析器（``None`` 清除；线程安全）。"""
    if resolver is not None and not callable(resolver):
        raise TypeError(f"grant resolver must be callable, got {type(resolver).__name__}")
    with _GRANT_RESOLVER_LOCK:
        _GRANT_STATE["resolver"] = resolver
    return resolver


def get_default_grant_resolver() -> GrantResolver | None:
    """返回当前模块级默认授权解析器（未设置返回 ``None``）。"""
    with _GRANT_RESOLVER_LOCK:
        return _GRANT_STATE["resolver"]


def clear_default_grant_resolver() -> None:
    """清除模块级默认授权解析器（测试隔离用）。"""
    set_default_grant_resolver(None)


#: 宿主可判定的信任等级集合（清单 ``kind`` 不参与授权，不在其中）
TRUST_LEVELS = frozenset(level.value for level in TrustLevel)


class PluginPermissionError(PermissionError):
    """插件越权：当前安全上下文缺少所需权限（错误码 ``XADM-PKG-410``）。"""

    code = "XADM-PKG-410"

    def __init__(self, permission: str, package_id: str = "", message: str = "") -> None:
        self.permission = permission
        self.package_id = package_id
        detail = message or f"插件 {package_id or '<unknown>'} 越权：缺少权限 {permission!r}（{self.code}）"
        super().__init__(detail)


class InvalidPermissionError(ValueError):
    """非法权限名（不满足小写点分命名 / 通配形态）。"""


def validate_permission_name(name: str) -> str:
    """校验权限名合法性并返回原名；非法抛 :class:`InvalidPermissionError`。"""

    if not isinstance(name, str) or not is_valid_permission_name(name):
        raise InvalidPermissionError(
            f"非法插件权限名：{name!r}（须匹配 ^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)+$，或 * / prefix.*）"
        )
    return name


def permission_matches(granted: str, required: str) -> bool:
    """已授权限 ``granted`` 是否覆盖所需权限 ``required``（支持 ``*`` 与 ``prefix.*``）。"""

    if granted == WILDCARD or granted == required:
        return True
    if granted.endswith(".*"):
        prefix = granted[:-1]
        return required.startswith(prefix) and len(required) > len(prefix)
    return False


@dataclass(frozen=True)
class PluginSecurityContext:
    """插件调用期间的安全上下文（身份 + 生效权限集，只读快照）。"""

    package_id: str
    permissions: frozenset[str] = frozenset()
    trust_level: str = TrustLevel.UNVERIFIED.value
    mode: str = "inprocess"
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.permissions, frozenset):
            object.__setattr__(self, "permissions", frozenset(self.permissions))

    def has(self, permission: str) -> bool:
        """是否拥有 ``permission``（支持 ``*`` 与 ``prefix.*`` 通配授权）。"""

        validate_permission_name(permission)
        return any(permission_matches(granted, permission) for granted in self.permissions)

    def require(self, permission: str) -> None:
        """要求具备 ``permission``；不足即抛 :class:`PluginPermissionError`。"""

        if not self.has(permission):
            raise PluginPermissionError(permission, self.package_id)


def _build_trust_resolver(
    official_ids: Iterable[str],
    official_paths: Iterable[str | Path],
) -> TrustResolver:
    """未显式传入解析器时：以默认解析器为基线，追加便捷参数中的官方 id / 路径。"""

    extra_ids = tuple(official_ids)
    extra_paths = tuple(official_paths)
    base = default_trust_resolver()
    if not extra_ids and not extra_paths:
        return base
    return base.with_extra(official_ids=extra_ids, official_paths=extra_paths)


def _as_trust_level(value: TrustLevel | str | None, resolver: TrustResolver, manifest: Any) -> TrustLevel:
    """归一化信任等级入参；未知取值（含旧 ``official`` / ``third-party``）按 unverified 处理。"""

    if value is None:
        return resolver.resolve(manifest)
    if isinstance(value, TrustLevel):
        return value
    try:
        return TrustLevel(str(value))
    except ValueError:
        return TrustLevel.UNVERIFIED


class PermissionPolicy:
    """宿主权限策略：按宿主判定的信任等级与清单声明计算生效权限（见模块 docstring）。"""

    def __init__(
        self,
        *,
        dev_mode: bool = False,
        trusted_permissions: Iterable[str] = (),
        allow_all: bool = False,
        trust_resolver: TrustResolver | None = None,
        official_ids: Iterable[str] = (),
        official_paths: Iterable[str | Path] = (),
        grant_resolver: GrantResolver | None = None,
        enforce_grants: bool | None = None,
        enforce_trust: bool = False,
        inprocess_opt_in_resolver: Callable[[str], bool] | None = None,
        worker_isolation_resolver: Callable[[], str] | None = None,
    ) -> None:
        self._dev_mode = bool(dev_mode)
        self._allow_all = bool(allow_all)
        trusted: list[str] = []
        for name in trusted_permissions:
            validate_permission_name(name)
            if name not in trusted:
                trusted.append(name)
        self._trusted_permissions = frozenset(trusted)
        self._trust_resolver = (
            trust_resolver if trust_resolver is not None else _build_trust_resolver(official_ids, official_paths)
        )
        self._grant_resolver = grant_resolver if grant_resolver is not None else get_default_grant_resolver()
        self._enforce_grants = None if enforce_grants is None else bool(enforce_grants)
        self._enforce_trust = bool(enforce_trust)
        self._inprocess_opt_in_resolver = inprocess_opt_in_resolver
        self._worker_isolation_resolver = worker_isolation_resolver
        if self._enforce_grants is None and not self._enforce_trust and not self._dev_mode and not self._allow_all:
            warn_default_loose_policy()

    @property
    def dev_mode(self) -> bool:
        return self._dev_mode

    @property
    def allow_all(self) -> bool:
        return self._allow_all

    @property
    def trusted_permissions(self) -> frozenset[str]:
        return self._trusted_permissions

    @property
    def trust_resolver(self) -> TrustResolver:
        return self._trust_resolver

    @staticmethod
    def _kind(manifest: Any) -> str:
        kind = getattr(manifest, "kind", "third-party")
        return kind if isinstance(kind, str) and kind else "third-party"

    @staticmethod
    def _declared_permissions(manifest: Any) -> set[str]:
        """清单中合法声明的权限集合（非法权限名只告警不授予）。"""

        declared: set[str] = set()
        for name in getattr(manifest, "permissions", ()) or ():
            if not is_valid_declared_permission_name(name):
                logger.warning(
                    "忽略清单中的非法权限声明：%r（包 %s；不得声明顶层 *）", name, getattr(manifest, "id", "")
                )
                continue
            declared.add(name)
        return declared

    def _resolve_granted(self, package_id: str) -> frozenset[str] | None:
        """向授权解析器取已授权限集；``None`` 表示该包未被控制面托管。"""

        resolver = self._grant_resolver
        if resolver is None:
            return None
        try:
            granted = resolver(package_id)
        except Exception:  # noqa: BLE001 授权解析器异常按未授权 fail-closed
            logger.warning("插件授权解析器执行失败：package=%s", package_id, exc_info=True)
            return frozenset()
        if granted is None:
            return None
        try:
            return frozenset(granted)
        except TypeError:
            return frozenset()

    def _resolve_grant_state(self, manifest: Any, declared: set[str]) -> tuple[frozenset[str], bool]:
        """计算（生效权限集, 是否启用了授权账本交集约束）。"""

        legacy = frozenset(declared | set(self._trusted_permissions))
        if self._enforce_grants is False:
            return legacy, False
        granted = self._resolve_granted(str(getattr(manifest, "id", "") or ""))
        if self._enforce_grants is True or granted is not None:
            allowed = granted or frozenset()
            effective = frozenset(name for name in legacy if any(permission_matches(item, name) for item in allowed))
            return effective, True
        return legacy, False

    def effective_permissions(
        self,
        manifest: Any,
        *,
        trust_level: TrustLevel | str | None = None,
    ) -> frozenset[str]:
        """生效权限集：``allow_all`` 或宿主判定 ``builtin`` 为 ``*``；其余为声明 + 宿主可信权限。

        信任等级由宿主解析（清单 ``kind`` 不参与授权）；清单声明里的非法权限名
        （绕过清单校验的防御场景）只告警不授予，落在 fail-safe 侧。配置授权解析器时
        进一步与授权账本求交集（``enforce_grants=True`` 时未托管包按空授权 fail-closed）。
        """

        level = _as_trust_level(trust_level, self._trust_resolver, manifest)
        if self._allow_all or level is TrustLevel.BUILTIN:
            return frozenset({WILDCARD})
        effective, _enforced = self._resolve_grant_state(manifest, self._declared_permissions(manifest))
        return effective

    def resolve(self, manifest: Any) -> PluginSecurityContext:
        """把清单解析为插件安全上下文（宿主判定信任等级、生效权限、沙箱模式与元数据）。"""

        kind = self._kind(manifest)
        level = self._trust_resolver.resolve(manifest)
        sandbox = getattr(manifest, "sandbox", None)
        mode = getattr(sandbox, "mode", "inprocess")
        if not isinstance(mode, str) or not mode:
            mode = "inprocess"
        declared = tuple(name for name in (getattr(manifest, "permissions", ()) or ()) if isinstance(name, str))
        if self._allow_all or level is TrustLevel.BUILTIN:
            effective, enforced_grants = frozenset({WILDCARD}), False
        else:
            effective, enforced_grants = self._resolve_grant_state(manifest, self._declared_permissions(manifest))
        metadata: dict[str, Any] = {
            "kind": kind,
            "claimed_kind": kind,
            "trust_level": level.value,
            "declared_permissions": list(declared),
            "granted_permissions": sorted(effective),
            "enforced_grants": enforced_grants,
            "dev_mode": self._dev_mode,
            "allow_all": self._allow_all,
            "trusted_permissions": sorted(self._trusted_permissions),
        }
        return PluginSecurityContext(
            package_id=str(getattr(manifest, "id", "") or ""),
            permissions=effective,
            trust_level=level.value,
            mode=mode,
            metadata=metadata,
        )

    def execution_denial(self, manifest: Any) -> str | None:
        """执行模式校验：签名可信 ≠ 允许在宿主进程内执行（严格模式下，判定见 ``execution_trust``）."""

        return evaluate_execution_denial(
            manifest,
            trust_resolver=self._trust_resolver,
            enforce_trust=self._enforce_trust,
            dev_mode=self._dev_mode,
            inprocess_opt_in_resolver=self._inprocess_opt_in_resolver,
            worker_isolation_resolver=self._worker_isolation_resolver,
        )

    def audit_context(self, ctx: PluginSecurityContext | None) -> dict[str, Any]:
        """审计友好的上下文字典（宿主写审计日志 / 事件载荷用；``None`` = 宿主上下文）。"""

        if ctx is None:
            return {"package_id": "", "trust_level": "host", "mode": "host", "permissions": [], "metadata": {}}
        return {
            "package_id": ctx.package_id,
            "trust_level": ctx.trust_level,
            "mode": ctx.mode,
            "permissions": sorted(ctx.permissions),
            "metadata": dict(ctx.metadata),
        }


_SECURITY_CONTEXT: ContextVar[PluginSecurityContext | None] = ContextVar("xadmin_plugin_security_context", default=None)


def current_security_context() -> PluginSecurityContext | None:
    """返回当前插件安全上下文；宿主上下文返回 ``None``。"""

    return _SECURITY_CONTEXT.get()


@contextmanager
def security_scope(context: PluginSecurityContext | None) -> Iterator[PluginSecurityContext | None]:
    """切换当前插件安全上下文（可嵌套；退出恢复上一层；传入 ``None`` 切回宿主）。"""

    token = _SECURITY_CONTEXT.set(context)
    try:
        yield context
    finally:
        _SECURITY_CONTEXT.reset(token)


#: 越权审计回调：入参为（触发越权的插件上下文, 被拒绝的权限名）
PermissionAuditHook = Callable[[PluginSecurityContext, str], None]

_AUDIT_LOCK = threading.RLock()
_AUDIT_HOOKS: list[PermissionAuditHook] = []


def register_permission_audit_hook(hook: PermissionAuditHook) -> PermissionAuditHook:
    """登记越权审计回调（重复登记同一回调 fail-fast），返回 ``hook``。"""

    if not callable(hook):
        raise TypeError(f"permission audit hook must be callable, got {type(hook).__name__}")
    with _AUDIT_LOCK:
        if hook in _AUDIT_HOOKS:
            raise ValueError("permission audit hook already registered（重复登记）")
        _AUDIT_HOOKS.append(hook)
    return hook


def unregister_permission_audit_hook(hook: PermissionAuditHook) -> bool:
    """撤销越权审计回调（幂等：未登记返回 ``False``）。"""

    with _AUDIT_LOCK:
        if hook in _AUDIT_HOOKS:
            _AUDIT_HOOKS.remove(hook)
            return True
    return False


def reset_permission_audit_hooks() -> None:
    """清空越权审计回调（测试隔离用）。"""

    with _AUDIT_LOCK:
        _AUDIT_HOOKS.clear()


def _notify_permission_denied(context: PluginSecurityContext, permission: str) -> None:
    with _AUDIT_LOCK:
        hooks = list(_AUDIT_HOOKS)
    for hook in hooks:
        try:
            hook(context, permission)
        except Exception:  # noqa: BLE001 审计回调失败不得影响越权拒绝主流程
            logger.exception("插件权限审计回调失败：%r", hook)


def require_permission(permission: str) -> None:
    """校验当前上下文是否具备 ``permission``（宿主上下文直接放行）。

    插件上下文不足时写告警日志、通知全部审计回调并抛 :class:`PluginPermissionError`。
    """

    validate_permission_name(permission)
    context = _SECURITY_CONTEXT.get()
    if context is None:
        return
    if context.has(permission):
        return
    _notify_permission_denied(context, permission)
    logger.warning("插件 %s 越权：缺少权限 %s（%s）", context.package_id, permission, PluginPermissionError.code)
    raise PluginPermissionError(permission, context.package_id)


@contextmanager
def permission_guard(permission: str) -> Iterator[None]:
    """``with permission_guard("event.publish"): ...``：进入时校验权限，不足即抛。"""

    require_permission(permission)
    yield
