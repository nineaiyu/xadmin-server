#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""托管包控制面服务：安装记录、权限授权、生命周期事件、激活申领与信任策略.

激活申领以租约（owner + 时间）单写：``claim_activation_state`` 申领、
``commit_activation`` 在回调成功后提交 ``activated_generation``、
``rollback_activation_claim`` 释放失败申领，``reset_activation`` 在停用时全部清除。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from common.utils import get_logger
from devtools.services.plugin_archive_records import (
    _record_archive_audit as _record_archive_audit,
)
from devtools.services.plugin_archive_records import (
    archive_install_metadata as archive_install_metadata,
)
from devtools.services.plugin_archive_records import (
    delete_installation as delete_installation,
)
from devtools.services.plugin_archive_records import (
    record_archive_install as record_archive_install,
)
from devtools.services.plugin_archive_records import (
    record_archive_install_failure as record_archive_install_failure,
)
from devtools.services.plugin_archive_records import (
    sync_installations as sync_installations,
)
from devtools.services.plugin_runtime_store import (
    grant_ledger_read_token,
    record_grant_ledger_failure,
    record_grant_ledger_success,
)

logger = get_logger(__name__)

#: 安装记录可写字段（白名单过滤入参）
INSTALL_FIELDS = frozenset(
    {
        "version",
        "source",
        "mode",
        "path",
        "trust_level",
        "signature_algorithm",
        "artifact_sha256",
        "enabled",
        "generation",
        "permission_generation",
        "frontend_id",
        "frontend_version",
        "extensions_dir",
        "requires_restart",
        "last_error",
    }
)
_CONTROL_ROW_PK = 1


def _django_ready() -> bool:
    """Django 是否已配置且应用注册完成（未就绪时 DB 服务按容错语义返回空）。"""

    try:
        from django.apps import apps as django_apps
        from django.conf import settings

        return bool(settings.configured and django_apps.ready)
    except Exception:  # noqa: BLE001 未配置 Django 时按未就绪处理
        return False


def _actor_text(actor: Any) -> str:
    if actor is None:
        return ""
    if isinstance(actor, str):
        return actor.strip()[:128]
    username = getattr(actor, "username", None)
    if username:
        return str(username).strip()[:128]
    return str(actor).strip()[:128]


# ---------------------------------------------------------------- 生命周期事件


def record_lifecycle_event(
    package_id: str,
    action: str,
    *,
    from_state: str = "",
    to_state: str = "",
    actor: Any = None,
    payload: Mapping[str, Any] | None = None,
    raise_on_error: bool = False,
) -> bool:
    """写入一条包生命周期结构化事件（默认旁路容错；``raise_on_error`` 供授权事务回滚）."""

    try:
        from devtools.models import PackageLifecycleEvent

        PackageLifecycleEvent.objects.create(
            package_id=str(package_id or "")[:128],
            action=str(action or "")[:64],
            from_state=str(from_state or "")[:32],
            to_state=str(to_state or "")[:32],
            actor=_actor_text(actor),
            payload=dict(payload or {}),
        )
        return True
    except Exception as exc:  # noqa: BLE001 事件写入是旁路，失败只告警
        if raise_on_error:
            raise
        logger.warning("写入包生命周期事件失败：package=%s action=%s error=%s", package_id, action, str(exc))
        return False


# ---------------------------------------------------------------- 安装记录


def _installation_dict(row: Any) -> dict[str, Any]:
    return {
        "package_id": row.package_id,
        "version": row.version,
        "source": row.source,
        "mode": row.mode,
        "path": row.path,
        "trust_level": row.trust_level,
        "signature_algorithm": row.signature_algorithm,
        "artifact_sha256": row.artifact_sha256,
        "enabled": bool(row.enabled),
        "generation": int(row.generation),
        "permission_generation": int(row.permission_generation),
        "frontend_id": row.frontend_id,
        "frontend_version": row.frontend_version,
        "extensions_dir": row.extensions_dir,
        "requires_restart": bool(row.requires_restart),
        "last_error": row.last_error,
        "installed_at": row.installed_at.isoformat() if row.installed_at else "",
        "updated_at": row.updated_at.isoformat() if row.updated_at else "",
    }


def _cleaned_install_fields(fields: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in fields.items() if key in INSTALL_FIELDS}


def get_installation(package_id: str) -> dict[str, Any] | None:
    """读取托管包安装记录（无记录 / 表不可用返回 ``None``）。"""

    package_text = str(package_id or "").strip()
    if not package_text or not _django_ready():
        return None
    try:
        from devtools.models import PackageInstallation

        row = PackageInstallation.objects.filter(package_id=package_text).first()
        return _installation_dict(row) if row is not None else None
    except Exception as exc:  # noqa: BLE001 查询失败仅告警
        logger.warning("读取包安装记录失败：package=%s error=%s", package_text, str(exc))
        return None


def upsert_installation(package_id: str, **fields: Any) -> dict[str, Any] | None:
    """新增或更新安装记录（只写入白名单字段；失败仅告警返回 ``None``）。"""

    package_text = str(package_id or "").strip()
    if not package_text or not _django_ready():
        return None
    try:
        from devtools.models import PackageInstallation

        cleaned = _cleaned_install_fields(fields)
        row = PackageInstallation.objects.filter(package_id=package_text).first()
        if row is None:
            row = PackageInstallation.objects.create(package_id=package_text, **cleaned)
            return _installation_dict(row)
        changed: list[str] = []
        for key, value in cleaned.items():
            if getattr(row, key) != value:
                setattr(row, key, value)
                changed.append(key)
        if changed:
            row.save(update_fields=[*changed, "updated_at"])
        return _installation_dict(row)
    except Exception as exc:  # noqa: BLE001 写入失败不阻断插件主流程
        logger.warning("写入包安装记录失败：package=%s error=%s", package_text, str(exc))
        return None


def update_installation(package_id: str, **fields: Any) -> bool:
    """更新已存在的安装记录（记录不存在返回 ``False``，不为未安装包建记录）。"""

    package_text = str(package_id or "").strip()
    if not package_text or not _django_ready():
        return False
    try:
        from devtools.models import PackageInstallation

        row = PackageInstallation.objects.filter(package_id=package_text).first()
        if row is None:
            return False
        cleaned = _cleaned_install_fields(fields)
        if not cleaned:
            return True
        for key, value in cleaned.items():
            setattr(row, key, value)
        row.save(update_fields=[*cleaned, "updated_at"])
        return True
    except Exception as exc:  # noqa: BLE001 更新失败不阻断主流程
        logger.warning("更新包安装记录失败：package=%s error=%s", package_text, str(exc))
        return False


def record_installation(
    package_id: str,
    *,
    version: str = "",
    source: str = "runtime_archive",
    mode: str = "runtime",
    path: str = "",
    trust_level: str = "unverified",
    signature_algorithm: str = "",
    artifact_sha256: str = "",
    enabled: bool | None = None,
    generation: int | None = None,
    requires_restart: bool = False,
    last_error: str = "",
    permission_generation: int | None = None,
    frontend_id: str = "",
    frontend_version: str = "",
    extensions_dir: str = "",
) -> dict[str, Any] | None:
    """记录一次安装（保留既有 ``enabled`` 除非显式传入），返回安装记录字典。"""

    fields: dict[str, Any] = {
        "version": version,
        "source": source,
        "mode": mode,
        "path": path,
        "trust_level": trust_level,
        "signature_algorithm": signature_algorithm,
        "artifact_sha256": artifact_sha256,
        "requires_restart": requires_restart,
        "last_error": last_error,
        "frontend_id": str(frontend_id or ""),
        "frontend_version": str(frontend_version or ""),
        "extensions_dir": str(extensions_dir or ""),
    }
    if enabled is not None:
        fields["enabled"] = enabled
    if generation is not None:
        fields["generation"] = generation
    if permission_generation is not None:
        fields["permission_generation"] = int(permission_generation)
    return upsert_installation(package_id, **fields)


# ---------------------------------------------------------------- 权限授权


def _validated_permissions(permissions: Iterable[str]) -> list[str]:
    from common.core.plugin.permissions import validate_permission_name

    if isinstance(permissions, str):
        permissions = [permissions]
    names: list[str] = []
    for raw in permissions:
        name = str(raw or "").strip()
        if not name:
            raise ValueError("权限名不能为空")
        if name == "*":
            raise ValueError("不允许授予通配全部权限 *")
        validate_permission_name(name)
        if name not in names:
            names.append(name)
    if not names:
        raise ValueError("至少需要一个权限名")
    return names


def package_granted_permissions(package_id: str) -> frozenset[str] | None:
    """托管包已授予的权限集合；未托管 / Django 未就绪 / 表不可用返回 ``None``。"""

    package_text = str(package_id or "").strip()
    if not package_text or not _django_ready():
        return None
    token = grant_ledger_read_token()
    try:
        from devtools.models import PackageInstallation, PackagePermissionGrant

        if not PackageInstallation.objects.filter(package_id=package_text).exists():
            record_grant_ledger_success(token)
            return None
        values = PackagePermissionGrant.objects.filter(package_id=package_text).values_list("permission", flat=True)
        granted = frozenset(str(value) for value in values)
    except Exception as exc:  # noqa: BLE001 容错：查询失败按未托管处理并标记降级
        record_grant_ledger_failure(package_text, exc)
        logger.warning("读取包授权失败（按未托管处理）：package=%s error=%s", package_text, exc)
        return None
    record_grant_ledger_success(token)
    return granted


def list_grants(package_id: str) -> list[dict[str, Any]]:
    """列出托管包的显式授权记录（按权限名升序；失败返回空列表）。"""

    package_text = str(package_id or "").strip()
    if not package_text or not _django_ready():
        return []
    try:
        from devtools.models import PackagePermissionGrant

        rows = PackagePermissionGrant.objects.filter(package_id=package_text).order_by("permission")
        return [
            {
                "package_id": row.package_id,
                "permission": row.permission,
                "granted_by": row.granted_by,
                "reason": row.reason,
                "created_at": row.created_at.isoformat() if row.created_at else "",
            }
            for row in rows
        ]
    except Exception as exc:  # noqa: BLE001 查询失败返回空列表
        logger.warning("列出包授权失败：package=%s error=%s", package_text, str(exc))
        return []


def _bump_generation_after_permission_change(package_id: str) -> int:
    """授权变更后递增控制面权限代次（不递增激活代次；失败抛出供事务回滚）."""

    from devtools.services.plugin_runtime_activation import bump_permission_generation

    generation = bump_permission_generation(package_id, raise_on_error=True)
    if generation is None:
        raise RuntimeError("递增插件权限代次失败")
    return generation


def grant_permissions(
    package_id: str,
    permissions: Iterable[str],
    *,
    actor: Any = "",
    reason: str = "",
) -> list[dict[str, Any]]:
    """授予托管包权限并写生命周期事件，返回该包当前全部授权记录。"""

    package_text = str(package_id or "").strip()
    if not package_text:
        raise ValueError("package_id 不能为空")
    names = _validated_permissions(permissions)
    from django.db import transaction

    from devtools.models import PackagePermissionGrant

    actor_text = _actor_text(actor)
    with transaction.atomic():
        for name in names:
            PackagePermissionGrant.objects.update_or_create(
                package_id=package_text,
                permission=name,
                defaults={"granted_by": actor_text, "reason": str(reason or "")},
            )
        generation = _bump_generation_after_permission_change(package_text)
        payload: dict[str, Any] = {
            "permissions": names,
            "reason": str(reason or ""),
            "generation": generation,
            "permission_generation": generation,
        }
        record_lifecycle_event(
            package_text,
            "grant",
            actor=actor_text,
            payload=payload,
            raise_on_error=True,
        )
    return list_grants(package_text)


def revoke_permissions(package_id: str, permissions: Iterable[str]) -> list[dict[str, Any]]:
    """撤销托管包权限并写生命周期事件，返回该包剩余授权记录。"""

    package_text = str(package_id or "").strip()
    if not package_text:
        raise ValueError("package_id 不能为空")
    names = _validated_permissions(permissions)
    from django.db import transaction

    from devtools.models import PackagePermissionGrant

    with transaction.atomic():
        deleted, _detail = PackagePermissionGrant.objects.filter(
            package_id=package_text,
            permission__in=names,
        ).delete()
        generation = _bump_generation_after_permission_change(package_text)
        payload: dict[str, Any] = {
            "permissions": names,
            "removed": int(deleted),
            "generation": generation,
            "permission_generation": generation,
        }
        record_lifecycle_event(
            package_text,
            "revoke",
            payload=payload,
            raise_on_error=True,
        )
    return list_grants(package_text)


# ---------------------------------------------------------------- 激活申领


def claim_activation_state(
    package_id: str,
    generation: int,
    *,
    owner: str = "",
    ttl_seconds: float | None = None,
) -> tuple[bool, int]:
    """DB 单写者激活申领（租约）：返回 ``(是否申领成功, 当前 activated_generation)``。"""

    package_text = str(package_id or "").strip()
    if not package_text or not _django_ready():
        return False, -1
    try:
        from django.db import transaction

        from devtools.models import RuntimePluginControl, RuntimePluginState
        from devtools.services.plugin_runtime_activation import activation_claim_is_active, activation_claim_window

        claimed_generation = int(generation)
        now, ttl = activation_claim_window(ttl_seconds)
        with transaction.atomic():
            RuntimePluginControl.objects.select_for_update().get_or_create(pk=_CONTROL_ROW_PK)
            row, _created = RuntimePluginState.objects.select_for_update().get_or_create(
                package_id=package_text,
                defaults={"enabled": True, "generation": claimed_generation, "activated_generation": -1},
            )
            previous = int(row.activated_generation)
            if previous >= claimed_generation:
                return False, previous
            if activation_claim_is_active(row, claimed_generation, now, ttl):
                return False, previous
            row.activation_claim_generation = claimed_generation
            row.activation_claim_owner = str(owner or "").strip()[:128]
            row.activation_claim_at = now
            update_fields = [
                "activation_claim_generation",
                "activation_claim_owner",
                "activation_claim_at",
                "updated_at",
            ]
            row.save(update_fields=update_fields)
            return True, previous
    except Exception as exc:  # noqa: BLE001 异常按不激活处理（安全侧：不重复激活）
        logger.warning("插件激活单写判定失败（按不激活处理）：package=%s error=%s", package_text, str(exc))
        return False, -1


def commit_activation(package_id: str, generation: int, *, owner: str = "") -> bool:
    """条件提交激活成功（委托运行时激活模块的条件更新实现）."""

    from devtools.services.plugin_runtime_activation import commit_activation as _commit

    return _commit(package_id, generation, owner=owner)


def claim_activation(package_id: str, generation: int) -> bool:
    """兼容包装：申领成功后立即提交，``activated_generation`` 立即推进到 ``generation``."""

    claimed, _previous = claim_activation_state(package_id, generation)
    if not claimed:
        return False
    return commit_activation(package_id, generation)


def rollback_activation_claim(package_id: str, generation: int, previous: int = -1, *, owner: str = "") -> bool:
    """激活失败时条件释放申领（委托运行时激活模块；不改 ``activated_generation``）."""

    from devtools.services.plugin_runtime_activation import rollback_activation_claim as _rollback

    return _rollback(package_id, generation, previous, owner=owner)


def reset_activation(package_id: str) -> bool:
    """清除激活标记与申领租约（委托运行时激活模块；停用 / 清理时调用）."""

    from devtools.services.plugin_runtime_activation import reset_activation as _reset

    return _reset(package_id)
