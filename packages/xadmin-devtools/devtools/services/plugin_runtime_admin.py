#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件宿主的跨包管理契约门面（``plugin_runtime_admin`` v1）.

供独立官方包（如 ``xadmin-market``）经 ``devtools.contracts`` 调用宿主能力：
安装记录 / 运行时插件列表与状态、归档安装 / 升级 / 回滚 / 卸载、信任策略、
插件审计与包授权读写。本模块只做薄转发，不复制宿主的实现，也不绕过权限链。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from common.core.plugin.permissions import validate_permission_name
from common.utils import get_logger
from devtools.services.plugin_audit import record_plugin_audit as _record_plugin_audit
from devtools.services.plugin_control_plane import grant_permissions, list_grants, revoke_permissions
from devtools.services.plugin_runtime_host import RuntimePluginHost, get_runtime_host
from devtools.services.trust_store import package_signature_policy as _package_signature_policy
from devtools.services.trust_store import trusted_keys as _trusted_keys

logger = get_logger(__name__)

__all__ = [
    "list_installed_packages",
    "list_package_grants",
    "list_runtime_plugins",
    "package_signature_policy",
    "record_plugin_audit",
    "runtime_install_archive",
    "runtime_remove_archive",
    "runtime_rollback",
    "runtime_status",
    "runtime_upgrade_archive",
    "set_package_grants",
    "trusted_keys",
]


def _host() -> RuntimePluginHost:
    return get_runtime_host()


def list_installed_packages() -> list[dict[str, Any]]:
    """列出托管包安装记录摘要（``PackageInstallation``；DB 未就绪 / 异常时返回空列表）。"""

    try:
        from devtools.models import PackageInstallation
    except Exception as exc:  # noqa: BLE001 模型不可用时按无记录降级，不阻断市场目录
        logger.warning("读取包安装记录列表失败：%s", str(exc))
        return []
    try:
        rows = PackageInstallation.objects.all().order_by("package_id")
        return [
            {
                "package_id": row.package_id,
                "version": row.version,
                "source": row.source,
                "mode": row.mode,
                "path": row.path,
                "trust_level": row.trust_level,
                "artifact_sha256": row.artifact_sha256,
                "enabled": bool(row.enabled),
                "installed_at": row.installed_at.isoformat() if row.installed_at else "",
            }
            for row in rows
        ]
    except Exception as exc:  # noqa: BLE001 查询异常不得阻断只读查询
        logger.warning("读取包安装记录列表失败（已忽略）：%s", str(exc))
        return []


def list_runtime_plugins() -> list[dict[str, Any]]:
    """列出运行时插件条目（宿主 ``list_plugins()`` 同口径）。"""

    return _host().list_plugins()


def runtime_status(package_id: str) -> dict[str, Any]:
    """单插件状态（宿主 ``status()`` 同口径，未知插件返回 ``XADM-PKG-301`` 载荷）。"""

    return _host().status(str(package_id or ""))


def trusted_keys() -> Mapping[str, Any]:
    """当前可信公钥映射（缺省读 ``<BASE_DIR>/extensions/trusted_keys``）。"""

    return _trusted_keys()


def package_signature_policy() -> str:
    """当前归档签名策略（``signed-only`` / ``allow-unsigned``）。"""

    return _package_signature_policy()


def runtime_install_archive(
    archive_path: str,
    *,
    enable: bool = False,
    overwrite: bool = False,
    actor: Any = None,
) -> dict[str, Any]:
    """经宿主机校验与信任链安装 ``.xadminpkg``（显式带可信公钥与签名策略）。"""

    return _host().install_archive(
        archive_path,
        enable=bool(enable),
        overwrite=bool(overwrite),
        trusted_keys=trusted_keys(),
        policy=package_signature_policy(),
        actor=actor,
    )


def runtime_upgrade_archive(archive_path: str, *, actor: Any = None) -> dict[str, Any]:
    """经宿主机升级已安装归档（保留启用状态，显式带可信公钥与签名策略）。"""

    return _host().upgrade_archive(
        archive_path,
        trusted_keys=trusted_keys(),
        policy=package_signature_policy(),
        actor=actor,
    )


def runtime_rollback(package_id: str, *, actor: Any = None) -> dict[str, Any]:
    """回滚插件到上一历史版本。"""

    return _host().rollback(str(package_id or ""), actor=actor)


def runtime_remove_archive(package_id: str) -> dict[str, Any]:
    """卸载插件（目录 / 历史 / 启用意图 / 安装记录 / 制品）。"""

    return _host().remove_archive(str(package_id or ""))


def record_plugin_audit(
    action: str,
    package_id: str,
    *,
    state: str = "",
    error: str = "",
    detail: Mapping[str, Any] | None = None,
    actor: Any = None,
) -> None:
    """写入插件审计（旁路容错，失败不抛出）。"""

    _record_plugin_audit(
        action,
        package_id,
        state=state,
        error=error,
        detail=detail,
        actor=actor,
    )


def list_package_grants(package_id: str) -> list[dict[str, Any]]:
    """列出托管包的显式授权记录（按权限名升序）。"""

    return list_grants(str(package_id or ""))


def _normalized_grants(permissions: Iterable[str] | str) -> list[str]:
    """校验并去重授权权限名列表（允许空前缀通配 ``prefix.*``，拒绝顶层 ``*``）。"""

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
    return names


def set_package_grants(
    package_id: str,
    permissions: Iterable[str] | str,
    *,
    actor: Any = "",
    reason: str = "",
) -> list[dict[str, Any]]:
    """全量替换托管包授权：撤销多余权限、补授缺失权限，推进权限代次并写审计。"""

    package_text = str(package_id or "").strip()
    if not package_text:
        raise ValueError("package_id 不能为空")
    desired = _normalized_grants(permissions)
    current = [str(row.get("permission") or "") for row in list_grants(package_text)]
    to_add = sorted(set(desired) - set(current))
    to_remove = sorted(set(current) - set(desired))
    if to_add or to_remove:
        from django.db import transaction

        with transaction.atomic():
            if to_remove:
                revoke_permissions(package_text, to_remove)
            if to_add:
                grant_permissions(package_text, to_add, actor=actor, reason=str(reason or ""))
        record_plugin_audit(
            "set_grants",
            package_text,
            state="updated",
            detail={
                "added": to_add,
                "removed": to_remove,
                "permissions": desired,
                "reason": str(reason or ""),
            },
            actor=actor,
        )
    return list_grants(package_text)
