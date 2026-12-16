#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""LDAP 定时同步服务：OU → 部门树、目录条目 → 用户/状态。

设计要点：
- ``run_ldap_sync`` 为唯一入口，返回摘要 dict；连接/配置错误直接抛出
  （周期任务层转 TaskExecution FAILURE），不影响在线登录；
- 分页流式：按 LDAP 页大小逐批预取「本批绑定 + 本批角色」，大目录不再一次性
  驻留全部条目/绑定；批次之间已提交（同步幂等），中途断连不会执行 missing 策略；
- 逐条目 savepoint 隔离，单条失败不中断整批；
- 冲突（用户名被本地账号/回收站占用等）默认跳过并逐条 ``OperationLog``
  审计（module=LDAP:conflict），摘要另行落一条 LDAP:sync 审计；
- 目录侧消失的用户按 ``LDAP_SYNC_MISSING_POLICY``（deactivate/soft_delete/
  ignore）处置；目录重新出现时自动恢复（软删→restore；停用→启用），但仅限
  同步发起的停用/删除，管理员在本地的停用与回收站删除保持有效（不复活、不改角色）；
- 部门树 code 以 ``ldap:`` 前缀命名空间隔离，杜绝与手工部门编码冲突。
"""

import json
from typing import Any

from django.conf import settings
from django.utils.translation import gettext as _

from audit.contracts import OperationLog
from common.core.response import API_SUCCESS_CODE
from common.utils import get_logger
from identity.ldap.client import (
    LdapConfigError,
    get_attr_map,
    iter_paged_search_batches,
    service_connection,
)

logger = get_logger(__name__)

DEPT_CODE_PREFIX = "ldap:"
LDAP_FILTER_OU = "(objectClass=organizationalUnit)"

# 摘要通知阈值以下的事件只在审计/日志留痕，避免每轮轰炸站内信
_SUMMARY_AUDIT_KEYS = [
    "created_users",
    "updated_users",
    "deactivated_users",
    "soft_deleted_users",
    "restored_users",
    "conflict_users",
    "created_depts",
    "updated_depts",
    "deactivated_depts",
    "skipped_users",
    "roles_added",
    "roles_removed",
    "total_entries",
]


def get_group_role_map() -> dict[str, Any]:
    """组 → 平台角色映射（LDAP_GROUP_ROLE_MAP；键为组 DN 或 CN，大小写不敏感）。"""
    mapping = getattr(settings, "LDAP_GROUP_ROLE_MAP", None) or {}
    result = {}
    for key, code in mapping.items():
        key, code = str(key).strip().lower(), str(code).strip()
        if key and code:
            result[key] = code
    return result


def _group_matches(key: str, values: list[Any]) -> bool:
    """组标识匹配：完整 DN 相等，或 DN 的 CN 段相等（`CN=<key>,...`）。"""
    for value in values:
        if value == key or value.startswith(f"cn={key},"):
            return True
    return False


def prefetch_role_map(user_pks: Any = None) -> dict[Any, set[str]] | None:
    """映射内角色的「用户 → 角色码」快照（一次查询）：避免逐用户查当前角色。

    未配置组映射时返回 None（角色同步不启用，调用方无需查库）。
    ``user_pks`` 传入时只取该批用户的角色（流式同步按批预取）；空批返回空 dict。
    """
    mapping = get_group_role_map()
    if not mapping:
        return None
    from identity.models import UserInfo

    mapped_codes = set(mapping.values())
    queryset = UserInfo.roles.through.objects.filter(userrole__code__in=mapped_codes)
    if user_pks is not None:
        pks = list(user_pks)
        if not pks:
            return {}
        queryset = queryset.filter(userinfo_id__in=pks)
    result: dict[Any, set[str]] = {}
    for user_id, code in queryset.values_list("userinfo_id", "userrole__code"):
        result.setdefault(user_id, set()).add(str(code))
    return result


def _sync_roles(user: Any, attrs: Any, summary: Any, roles_map: dict[Any, set[str]] | None = None) -> None:
    """按 LDAP 组映射挂/撤平台角色（只管理映射中出现的角色，不动手工授权）。

    - 命中组 → 挂对应角色；未命中 → 撤该角色；
    - 映射为空 = 不启用（存量行为零变化）；角色 code 不存在或已停用 → 跳过挂载；
    - ``roles_map`` 为批量预取的当前角色快照（按用户），传入时不再逐用户查库。
    """
    mapping = get_group_role_map()
    if not mapping:
        return
    group_attr = getattr(settings, "LDAP_ATTR_GROUPS", "memberOf")
    # entry_to_attrs 会把属性名统一小写：配置里的 memberOf 必须按小写回退取，
    # 否则恒取不到组，映射内角色会被当成「未命中」全部撤销
    raw = attrs.get(group_attr) or attrs.get(str(group_attr).lower()) or []
    values = [str(item).strip().lower() for item in (raw if isinstance(raw, (list, tuple)) else [raw])]
    wanted = {code for key, code in mapping.items() if _group_matches(key, values)}

    from identity.models import UserRole

    mapped_codes = set(mapping.values())
    if roles_map is not None:
        current = set(roles_map.get(user.pk) or ()) & mapped_codes
    else:
        current = set(user.roles.filter(code__in=mapped_codes).values_list("code", flat=True))
    to_add, to_remove = wanted - current, current - wanted
    if to_add:
        roles = list(UserRole.objects.filter(code__in=to_add, is_active=True))
        if roles:
            user.roles.add(*roles)
            summary["roles_added"] += len(roles)
            if roles_map is not None:
                roles_map[user.pk] = current | {role.code for role in roles}
    if to_remove:
        user.roles.remove(*user.roles.filter(code__in=to_remove))
        summary["roles_removed"] += len(to_remove)
        if roles_map is not None:
            roles_map[user.pk] = current - to_remove


def run_ldap_sync() -> dict[str, Any]:
    """执行一次完整同步。返回摘要 dict；连接失败抛 LDAPException/LdapConfigError。"""
    from identity.ldap.sync_dir import _sync_depts, _sync_users  # noqa: E402  (反向依赖，延迟导入避免循环)

    if not settings.LDAP_SYNC_ENABLED:
        return {"skipped": True, "reason": "LDAP_SYNC_ENABLED is off"}
    summary = {key: 0 for key in _SUMMARY_AUDIT_KEYS}
    with service_connection() as conn:
        dept_by_dn = _sync_depts(conn, summary)
        _sync_users(conn, summary, dept_by_dn)
    _audit_summary(summary)
    _notify_summary(summary)
    return summary


def test_ldap_connection(config: Any = None) -> dict[str, Any]:
    """连接测试（管理页「测试」按钮）：服务 bind + 按配置快照实际搜索计数。

    ``config`` 传 ``LdapConfig`` 快照时完全按快照连搜（测试连接按表单值
    传参，不临时改写进程全局 settings）；传 None（缺省）读 django settings，
    与登录/同步链路同源。
    """
    from identity.ldap.client import LdapConfig

    cfg = config if config is not None else LdapConfig.from_settings()
    if not cfg.server_uri:
        raise LdapConfigError(str(_("LDAP_SERVER_URI is empty")))
    with service_connection(cfg) as conn:
        user_count = 0
        if cfg.user_search_base:
            user_count = sum(
                len(batch)
                for batch in iter_paged_search_batches(
                    conn,
                    cfg.user_search_base,
                    cfg.user_filter,
                    [get_attr_map(cfg).get("username", "sAMAccountName")],
                    config=cfg,
                )
            )
        dept_count = 0
        if cfg.dept_enabled and cfg.dept_search_base:
            dept_count = sum(
                len(batch)
                for batch in iter_paged_search_batches(conn, cfg.dept_search_base, LDAP_FILTER_OU, ["ou"], config=cfg)
            )
    return {"user_count": user_count, "dept_count": dept_count}


# ---------------------------------------------------------------- 审计与通知


def _audit_summary(summary: dict[str, Any]) -> None:
    try:
        OperationLog.objects.create(
            module="LDAP:sync",
            auth_type=OperationLog.AuthType.LDAP,
            status_code=API_SUCCESS_CODE,
            response_code=API_SUCCESS_CODE,
            changes=json.dumps(summary, ensure_ascii=False)[:4096],
        )
    except Exception:  # noqa: BLE001 审计失败不影响同步结果
        logger.warning("write LDAP sync audit failed", exc_info=True)


def _notify_summary(summary: dict[str, Any]) -> None:
    """有处置/冲突动作时向超管发摘要通知（每轮最多一条）。"""
    interesting = {k: v for k, v in summary.items() if k not in ("total_entries",) and v}
    if not interesting:
        return
    try:
        from identity.notifications import LdapSyncMessage

        LdapSyncMessage(interesting).publish()
    except Exception:  # noqa: BLE001 通知失败不影响同步结果
        logger.warning("send LDAP sync message failed", exc_info=True)


# 实现拆至 identity.ldap.sync_dir：经模块级 __getattr__ 延迟再导出（保持调用面，避免循环导入）。
_MOVED_EXPORTS = (
    "_apply_missing_policy",
    "_audit_conflict",
    "_extract_fields",
    "_norm_code",
    "_resolve_user_dept",
    "_sync_depts",
    "_sync_one_user",
    "_sync_users",
    "_update_user",
)


def __getattr__(name: Any) -> Any:
    if name in _MOVED_EXPORTS:
        from importlib import import_module

        return getattr(import_module("identity.ldap.sync_dir"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
