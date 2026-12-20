#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin dev`` 策略解析：默认 dev 宽松策略与 strict 托管同等策略 / 差异预检.

- ``dev``（默认）：``PermissionPolicy(dev_mode=True)``，放行敏感扩展点且沿用 legacy 权限语义；
- ``strict``：与生产托管冻结策略一致（``enforce_trust`` / ``enforce_grants`` 开启、
  ``dev_mode=False``、敏感扩展点需宿主 opt-in）；dev 会话无 DB 账本时未托管包按空授权
  fail-closed（``package_granted_permissions`` 返回 ``None``，授权交集为空）。
"""

from __future__ import annotations

from typing import Any

from common.core.package import PackageManifest
from common.core.plugin.lifecycle import PluginRuntimeManager
from common.core.plugin.permissions import PermissionPolicy

POLICY_DEV = "dev"
POLICY_STRICT = "strict"
POLICY_CHOICES = (POLICY_DEV, POLICY_STRICT)
POLICY_NOTES = {
    POLICY_DEV: "本次按 dev 策略加载（宽松调试：dev_mode 放行敏感扩展点、不强制授权 / 执行信任；交付前请用 --policy strict 自检）",
    POLICY_STRICT: "本次按 strict 策略加载（与生产托管一致：强制执行信任 / 授权 fail-closed、敏感扩展点需宿主 opt-in）",
}


def resolve_policy(options: dict[str, Any]) -> str:
    raw = str(options.get("policy") or POLICY_DEV).strip().lower()
    return raw if raw in POLICY_CHOICES else POLICY_DEV


def _strict_policy() -> PermissionPolicy:
    """严格策略：与生产托管策略一致；无 DB 账本时未托管包按空授权 fail-closed。"""

    from devtools.services.plugin_control_plane import package_granted_permissions
    from devtools.services.plugin_inprocess_opt_in import is_inprocess_opted_in
    from devtools.services.plugin_trust_policy import host_trust_resolver, runtime_worker_isolation

    return PermissionPolicy(
        dev_mode=False,
        trust_resolver=host_trust_resolver(),
        grant_resolver=package_granted_permissions,
        enforce_grants=True,
        enforce_trust=True,
        inprocess_opt_in_resolver=is_inprocess_opted_in,
        worker_isolation_resolver=runtime_worker_isolation,
    )


def default_manager(policy: str = POLICY_DEV) -> PluginRuntimeManager:
    """本地调试管理器：dev 策略 dev_mode 放行；strict 策略走生产托管同等校验。"""

    if policy == POLICY_STRICT:
        return PluginRuntimeManager(permission_policy=_strict_policy())
    return PluginRuntimeManager(permission_policy=PermissionPolicy(dev_mode=True))


def strict_warnings(
    manifest: PackageManifest,
    extensions: list[dict[str, Any]],
    current_policy: PermissionPolicy,
) -> list[str]:
    """按严格策略复核当前加载结果，收集与 dev 策略的差异（仅告警，不改加载结果）。"""

    from common.core.package.trust import TrustLevel
    from common.core.plugin.point_security import enabled_sensitive_points, is_host_opt_in_point

    warnings: list[str] = []
    strict = _strict_policy()
    try:
        denial = strict.execution_denial(manifest)
    except Exception:  # noqa: BLE001 严格预检失败转告警，不阻断调试结果输出
        denial = "严格策略执行信任预检失败"
    if denial:
        warnings.append(f"严格策略将拒绝加载：{denial}")
    if strict.trust_resolver.resolve(manifest) is not TrustLevel.BUILTIN:
        enabled = enabled_sensitive_points()
        for item in extensions:
            point_id = str(item.get("point_id") or "")
            if point_id and is_host_opt_in_point(point_id) and point_id not in enabled:
                warnings.append(
                    f"严格策略下敏感扩展点 {point_id} 需宿主显式开启（XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS）；"
                    "当前 dev 策略已放行"
                )
    missing = sorted(current_policy.effective_permissions(manifest) - strict.effective_permissions(manifest))
    if missing:
        warnings.append(
            "严格策略下生效权限不足（未托管包按空授权 fail-closed；需先 xadmin runtime install 并 "
            f"xadmin package grant）：缺少 {', '.join(missing)}"
        )
    return warnings
