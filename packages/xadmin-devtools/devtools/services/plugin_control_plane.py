#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""托管包控制面服务：安装记录、权限授权、生命周期事件、激活单写与信任策略.

- 安装记录：``PackageInstallation`` 的写入 / 更新 / 查询（异常仅告警，不阻断主流程）；
- 权限授权：``PackagePermissionGrant`` 的授予 / 撤销 / 查询与 ``package_granted_permissions``
  （未托管包返回 ``None``，交由 ``PermissionPolicy`` 的 legacy 语义）；
- 生命周期事件：``PackageLifecycleEvent`` 结构化事件 best-effort 写入；
- 激活单写：``claim_activation`` 在行锁事务内推进 ``RuntimePluginState.activated_generation``，
  同一代次只有一个进程执行插件 ``on_activate``；``reset_activation`` 在停用时清除标记。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from common.utils import get_logger
from devtools.services.plugin_archive_records import (
    archive_install_metadata as archive_install_metadata,
)
from devtools.services.plugin_archive_records import (
    sync_installations as sync_installations,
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
) -> bool:
    """写入一条包生命周期结构化事件（表不可用 / 异常仅告警，不抛出）。"""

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
    }
    if enabled is not None:
        fields["enabled"] = enabled
    if generation is not None:
        fields["generation"] = generation
    return upsert_installation(package_id, **fields)


def record_archive_install(
    package_id: str,
    version: str,
    target_dir: str,
    *,
    trust_level: str,
    signature_algorithm: str,
    artifact_sha256: str,
) -> dict[str, Any] | None:
    """归档落位成功后写入安装记录（runtime 形态，保留既有启用态）。"""

    return record_installation(
        package_id,
        version=version,
        source="runtime_archive",
        mode="runtime",
        path=str(target_dir),
        trust_level=trust_level,
        signature_algorithm=signature_algorithm,
        artifact_sha256=artifact_sha256,
        requires_restart=False,
        last_error="",
    )


def delete_installation(package_id: str) -> bool:
    """删除安装记录（卸载清理时调用；无记录 / 表不可用返回 ``False``，异常仅告警）。"""

    package_text = str(package_id or "").strip()
    if not package_text or not _django_ready():
        return False
    try:
        from devtools.models import PackageInstallation

        deleted, _detail = PackageInstallation.objects.filter(package_id=package_text).delete()
        return int(deleted) > 0
    except Exception as exc:  # noqa: BLE001 删除失败仅告警
        logger.warning("删除包安装记录失败：package=%s error=%s", package_text, str(exc))
        return False


def record_archive_install_failure(package_id: str, message: str) -> bool:
    """归档安装失败时更新已有记录的 ``last_error``（无记录时不做任何事）。"""

    text = str(message or "").strip()
    if not package_id or not text:
        return False
    return update_installation(package_id, last_error=text[:4000])


def _record_archive_audit(action: str, result: Any, payload: dict[str, Any]) -> None:
    """归档安装 / 升级的可选持久化审计（``plugin_audit`` 缺失或写入失败都不阻断主流程）。"""

    try:
        from devtools.services.plugin_audit import record_plugin_audit
    except ImportError:
        return
    if not callable(record_plugin_audit):
        return
    detail = {
        "ok": bool(payload.get("ok")),
        "path": str(payload.get("path") or ""),
        "problems": list(payload.get("problems") or []),
    }
    try:
        record_plugin_audit(
            action=action,
            package_id=result.package_id or str(payload.get("package_id") or ""),
            version=result.version or str(payload.get("version") or ""),
            error=str(payload.get("error") or ""),
            detail=detail,
        )
    except Exception as exc:  # noqa: BLE001 审计记录失败不得阻断安装 / 升级主流程
        logger.warning("运行时插件归档操作审计写入失败：%s", str(exc))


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
    try:
        from devtools.models import PackageInstallation, PackagePermissionGrant

        if not PackageInstallation.objects.filter(package_id=package_text).exists():
            return None
        values = PackagePermissionGrant.objects.filter(package_id=package_text).values_list("permission", flat=True)
        return frozenset(str(value) for value in values)
    except Exception as exc:  # noqa: BLE001 容错：查询失败按未托管处理
        logger.debug("读取包授权失败（按未托管处理）：package=%s error=%s", package_text, exc)
        return None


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


def _bump_generation_after_permission_change(package_id: str) -> int | None:
    """授权变更后递增控制面代次（延迟导入激活模块以避免模块循环依赖）。"""

    try:
        from devtools.services.plugin_runtime_activation import bump_control_generation
    except ImportError:
        return None
    return bump_control_generation(package_id)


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
    from devtools.models import PackagePermissionGrant

    actor_text = _actor_text(actor)
    for name in names:
        PackagePermissionGrant.objects.update_or_create(
            package_id=package_text,
            permission=name,
            defaults={"granted_by": actor_text, "reason": str(reason or "")},
        )
    generation = _bump_generation_after_permission_change(package_text)
    payload: dict[str, Any] = {"permissions": names, "reason": str(reason or "")}
    if generation is not None:
        payload["generation"] = generation
    record_lifecycle_event(
        package_text,
        "grant",
        actor=actor_text,
        payload=payload,
    )
    return list_grants(package_text)


def revoke_permissions(package_id: str, permissions: Iterable[str]) -> list[dict[str, Any]]:
    """撤销托管包权限并写生命周期事件，返回该包剩余授权记录。"""

    package_text = str(package_id or "").strip()
    if not package_text:
        raise ValueError("package_id 不能为空")
    names = _validated_permissions(permissions)
    from devtools.models import PackagePermissionGrant

    deleted, _detail = PackagePermissionGrant.objects.filter(
        package_id=package_text,
        permission__in=names,
    ).delete()
    generation = _bump_generation_after_permission_change(package_text)
    payload: dict[str, Any] = {"permissions": names, "removed": int(deleted)}
    if generation is not None:
        payload["generation"] = generation
    record_lifecycle_event(
        package_text,
        "revoke",
        payload=payload,
    )
    return list_grants(package_text)


# ---------------------------------------------------------------- 激活单写


def claim_activation(package_id: str, generation: int) -> bool:
    """DB 单写者激活判定：把 ``activated_generation`` 推进到 ``generation``，重复代次返回 ``False``。"""

    package_text = str(package_id or "").strip()
    if not package_text or not _django_ready():
        return False
    try:
        from django.db import transaction

        from devtools.models import RuntimePluginControl, RuntimePluginState

        claimed_generation = int(generation)
        with transaction.atomic():
            RuntimePluginControl.objects.select_for_update().get_or_create(pk=_CONTROL_ROW_PK)
            row, _created = RuntimePluginState.objects.select_for_update().get_or_create(
                package_id=package_text,
                defaults={"enabled": True, "generation": claimed_generation, "activated_generation": -1},
            )
            if int(row.activated_generation) >= claimed_generation:
                return False
            row.activated_generation = claimed_generation
            row.save(update_fields=["activated_generation", "updated_at"])
            return True
    except Exception as exc:  # noqa: BLE001 异常按不激活处理（安全侧：不重复激活）
        logger.warning("插件激活单写判定失败（按不激活处理）：package=%s error=%s", package_text, str(exc))
        return False


def reset_activation(package_id: str) -> bool:
    """清除激活标记（停用 / 清理时调用，允许再次启用后重新激活）。"""

    package_text = str(package_id or "").strip()
    if not package_text or not _django_ready():
        return False
    try:
        from devtools.models import RuntimePluginState

        updated = RuntimePluginState.objects.filter(package_id=package_text).update(activated_generation=-1)
        return int(updated) > 0
    except Exception as exc:  # noqa: BLE001 清除失败仅告警
        logger.warning("清除插件激活标记失败：package=%s error=%s", package_text, str(exc))
        return False
