#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""LDAP 组织架合同步：部门树 / 用户绑定 / 缺失策略（自 sync.py 拆分）。

用户与部门均按 LDAP 页大小流式分批：每批一次绑定/角色预取后逐条 savepoint，
大目录不全量驻留内存；空目录保护与 missing 策略口径不变。
"""

import json
from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from audit.contracts import OperationLog
from common.utils import get_logger
from identity.contracts import DeptInfo, UserInfo
from ldap.client import (
    entry_to_attrs,
    first_attr,
    get_attr_map,
    is_entry_disabled,
    iter_paged_search_batches,
    normalize_dn,
)
from ldap.models import LdapUserBinding
from ldap.sync import (
    DEPT_CODE_PREFIX,
    LDAP_FILTER_OU,
    _sync_roles,
    prefetch_role_map,
)

logger = get_logger(__name__)


# ---------------------------------------------------------------- 部门


def _norm_code(dn: str) -> str:
    return DEPT_CODE_PREFIX + dn


def _min_sync_entries() -> int:
    """目录搜索最小条目数：低于该值视为过滤条件误配，跳过 missing 策略。"""
    return max(0, int(getattr(settings, "LDAP_SYNC_MIN_ENTRIES", 1) or 1))


def _sync_depts(conn: Any, summary: dict[str, Any]) -> dict[str, Any]:
    """同步 OU 为部门树。返回 {规范化父 DN: dept_pk} 供用户归属计算。"""
    if not settings.LDAP_DEPT_ENABLED or not settings.LDAP_DEPT_SEARCH_BASE:
        return {}
    min_entries = _min_sync_entries()
    by_dn = {}
    total_entries = 0
    # 流式按批读取：只保留「DN → 部门名」，不驻留整批条目
    for batch in iter_paged_search_batches(conn, settings.LDAP_DEPT_SEARCH_BASE, LDAP_FILTER_OU, ["ou", "name"]):
        total_entries += len(batch)
        for entry in batch:
            attrs = entry_to_attrs(entry)
            name = first_attr(attrs, "name") or first_attr(attrs, "ou")
            if name:
                by_dn[normalize_dn(entry["dn"])] = str(name)[:128]
    if total_entries < min_entries:
        logger.warning(
            "LDAP dept search returned %s entries (< %s); skip missing policy to avoid mass deactivation",
            total_entries,
            min_entries,
        )
        return {}

    # 层级排序保证父部门先落库（目录为空时跳过写入，但仍执行下方消失清扫）
    for dn in sorted(by_dn, key=lambda item: item.count(",")):
        name = by_dn[dn]
        parent_dn = dn.split(",", 1)[1] if "," in dn else ""
        parent = None
        if parent_dn and parent_dn in by_dn:
            parent = DeptInfo.objects.filter(code=_norm_code(parent_dn)).only("pk").first()
        try:
            with transaction.atomic():
                dept, created = DeptInfo.objects.get_or_create(
                    code=_norm_code(dn)[:128],
                    defaults={"name": name, "parent": parent, "is_active": True},
                )
                if created:
                    summary["created_depts"] += 1
                elif dept.name != name or dept.parent_id != (parent.pk if parent else None):
                    dept.name = name
                    dept.parent = parent
                    if not dept.is_active:
                        dept.is_active = True
                    dept.save()
                    summary["updated_depts"] += 1
        except Exception:  # noqa: BLE001 单部门失败不中断整批
            logger.warning("LDAP sync dept failed: %s", dn, exc_info=True)

    # 目录侧消失的 ldap:* 部门：非 ignore 策略时停用（不做软删，保留树结构）
    seen_codes = [_norm_code(dn)[:128] for dn in by_dn]
    if settings.LDAP_SYNC_MISSING_POLICY != "ignore":
        missing = DeptInfo.objects.filter(code__startswith=DEPT_CODE_PREFIX, is_active=True).exclude(
            code__in=seen_codes
        )
        summary["deactivated_depts"] += missing.update(is_active=False)
    DeptInfo.invalid_dept_tree_cache()
    return {dn: _norm_code(dn)[:128] for dn in by_dn}


def _resolve_user_dept(user_dn: str, dept_by_dn: dict[str, Any]) -> Any:
    """按用户 DN 的最近祖先 OU 归属部门；无匹配祖先返回 None。"""
    dn = user_dn
    while "," in dn:
        dn = dn.split(",", 1)[1]
        code = dept_by_dn.get(dn)
        if code:
            return DeptInfo.objects.filter(code=code).only("pk").first()
    return None


# ---------------------------------------------------------------- 用户


def _extract_fields(attrs: dict[str, Any], attr_map: dict[str, Any]) -> dict[str, Any]:
    fields = {}
    for key, default_attr in (("nickname", "cn"), ("email", "mail"), ("phone", "telephoneNumber")):
        value = first_attr(attrs, attr_map.get(key, default_attr))
        if value is not None and str(value).strip():
            fields[key] = str(value).strip()
    return fields


def _audit_conflict(dn: str, username: str, reasons: list[Any]) -> None:
    try:
        OperationLog.objects.create(
            module="LDAP:conflict",
            object_pk=str(username or "")[:64],
            auth_type=OperationLog.AuthType.LDAP,
            status_code=1001,
            response_code=1001,
            changes=json.dumps({"dn": dn, "username": username, "reasons": reasons}, ensure_ascii=False)[:4096],
        )
    except Exception:  # noqa: BLE001 审计失败不影响同步
        logger.warning("write LDAP conflict audit failed", exc_info=True)


def _sync_users(conn: Any, summary: dict[str, Any], dept_by_dn: dict[str, Any]) -> None:
    attr_map = get_attr_map()
    username_attr = attr_map.get("username", "sAMAccountName")
    group_attr = getattr(settings, "LDAP_ATTR_GROUPS", "memberOf")
    attributes = sorted(set(attr_map.values()) | {"userAccountControl", group_attr})
    batches = iter_paged_search_batches(conn, settings.LDAP_USER_SEARCH_BASE, settings.LDAP_USER_FILTER, attributes)
    min_entries = _min_sync_entries()
    pending: list[list[Any]] = []
    buffered = 0
    # 空目录保护：先缓冲到最小条目数再开始写；不足则整轮跳过（含 missing 策略），
    # 避免过滤条件误配时把全部绑定用户批量停用/软删。
    for batch in batches:
        pending.append(batch)
        buffered += len(batch)
        if buffered >= min_entries:
            break
    if buffered < min_entries:
        summary["total_entries"] = buffered
        logger.warning(
            "LDAP directory returned %s entries (< %s); skip missing policy to avoid mass deactivation",
            buffered,
            min_entries,
        )
        return

    seen_dns: set[Any] = set()
    for batch in pending:
        _sync_user_batch(batch, attr_map, username_attr, dept_by_dn, summary, seen_dns)
    for batch in batches:
        _sync_user_batch(batch, attr_map, username_attr, dept_by_dn, summary, seen_dns)

    _apply_missing_policy(seen_dns, summary)


def _sync_user_batch(
    batch: list[Any],
    attr_map: dict[str, Any],
    username_attr: str,
    dept_by_dn: dict[str, Any],
    summary: dict[str, Any],
    seen_dns: set[Any],
) -> None:
    """逐批同步：本批 DN 一次绑定预取 + 本批用户一次角色预取，逐条 savepoint。

    流式化的取舍：批次之间已提交，目录中途断连时保留已完成批次（同步幂等）；
    因异常向上传播，本轮不会继续执行 missing 策略。
    """
    dns = [normalize_dn(entry["dn"]) for entry in batch]
    seen_dns.update(dns)
    bindings = {binding.dn: binding for binding in LdapUserBinding.objects.select_related("user").filter(dn__in=dns)}
    roles_map = prefetch_role_map(user_pks=[binding.user_id for binding in bindings.values() if binding.user_id])
    for entry, dn in zip(batch, dns, strict=True):
        attrs = entry_to_attrs(entry)
        username = first_attr(attrs, username_attr)
        username = str(username).strip() if username else ""
        if not username:
            summary["skipped_users"] += 1
            continue
        try:
            with transaction.atomic():
                _sync_one_user(dn, username, attrs, attr_map, dept_by_dn, summary, bindings, roles_map)
        except Exception:  # noqa: BLE001 单条目失败不中断整批（savepoint 已回滚）
            summary["skipped_users"] += 1
            logger.warning("LDAP sync user failed: %s", dn, exc_info=True)
    summary["total_entries"] += len(batch)


def _sync_one_user(
    dn: Any,
    username: Any,
    attrs: Any,
    attr_map: Any,
    dept_by_dn: Any,
    summary: Any,
    bindings: dict[Any, Any] | None = None,
    roles_map: dict[Any, set[str]] | None = None,
) -> None:
    disabled = is_entry_disabled(attrs)
    fields = _extract_fields(attrs, attr_map)
    # 批量预取绑定（一次查询）后不再逐用户 select；无映射时回退单条查询（脚本/测试直调）
    binding = (
        bindings.get(dn)
        if bindings is not None
        else LdapUserBinding.objects.select_related("user").filter(dn=dn).first()
    )

    if binding is not None:
        user = binding.user
        if user is None:  # 绑定悬空（不该发生，CASCADE 保证），按新建处理
            binding.delete()
            if bindings is not None:
                bindings.pop(dn, None)
        else:
            _update_user(user, binding, dn, fields, disabled, dept_by_dn, summary)
            # 回收站中的手工删除账号不参与角色同步：本地删除决定优先（恢复时再按目录重算）
            if user.deleted_at is None:
                _sync_roles(user, attrs, summary, roles_map=roles_map)
            return

    local = UserInfo.all_objects.filter(username__iexact=username).first()
    if local is not None:
        # 用户名被本地账号或回收站占用：跳过 + 冲突审计（不冒名更新他人账号）
        summary["conflict_users"] += 1
        reason = "username occupied by recycled user" if local.deleted_at else "username occupied by local user"
        _audit_conflict(dn, username, [reason])
        return
    if not settings.LDAP_SYNC_AUTO_CREATE:
        summary["skipped_users"] += 1
        return

    email = fields.get("email", "")
    phone = fields.get("phone", "")
    reasons = []
    if email and UserInfo.all_objects.filter(email=email).exists():
        reasons.append(f"email conflict cleared: {email}")
        email = ""
    if phone and UserInfo.all_objects.filter(phone=phone).exists():
        reasons.append(f"phone conflict cleared: {phone}")
        phone = ""
    dept = _resolve_user_dept(dn, dept_by_dn) if dept_by_dn else None
    user = UserInfo.objects.create_user(
        username=username,
        nickname=fields.get("nickname", username),
        email=email,
        phone=phone[:16],
    )
    user.is_active = not disabled
    user.dept = dept
    user.save(update_fields=["is_active", "dept"])
    new_binding = LdapUserBinding.objects.create(
        user=user, dn=dn, synced_at=timezone.now(), disabled_by_sync=not user.is_active
    )
    if bindings is not None:
        bindings[dn] = new_binding
    summary["created_users"] += 1
    if reasons:
        _audit_conflict(dn, username, reasons)
    _sync_roles(user, attrs, summary, roles_map=roles_map)


def _update_user(user: Any, binding: Any, dn: Any, fields: Any, disabled: Any, dept_by_dn: Any, summary: Any) -> None:
    changed = []
    binding_changed = []
    if user.deleted_at is not None:
        if not binding.deleted_by_sync:
            # 管理员在本地回收站手工删除的账号不被目录同步复活（与本地停用同口径）
            logger.info("LDAP sync keeps local deletion for %s", user.username)
            binding.synced_at = timezone.now()
            binding.save(update_fields=["synced_at", "updated_time"])
            return
        # 目录重新出现：自动恢复（回收站 restore），绑定关系保留
        user.deleted_at = None
        user.is_active = True
        changed.extend(["deleted_at", "is_active"])
        if binding.deleted_by_sync:
            binding.deleted_by_sync = False
            binding_changed.append("deleted_by_sync")
        if binding.disabled_by_sync:
            binding.disabled_by_sync = False
            binding_changed.append("disabled_by_sync")
        summary["restored_users"] += 1
    if disabled:
        # 目录禁用位：停用并记录「停用由同步发起」，目录恢复时才有资格自动启用
        if user.is_active:
            user.is_active = False
            changed.append("is_active")
            if not binding.disabled_by_sync:
                binding.disabled_by_sync = True
                binding_changed.append("disabled_by_sync")
    elif not user.is_active:
        if binding.disabled_by_sync:
            # 仅同步发起的停用可随目录恢复；本地停用（标志为 False）保持停用
            user.is_active = True
            changed.append("is_active")
            binding.disabled_by_sync = False
            binding_changed.append("disabled_by_sync")
        else:
            logger.info("LDAP sync keeps local deactivation for %s", user.username)
    for field in ("nickname", "email", "phone"):
        value = fields.get(field)
        if value is None:
            continue
        if field in ("email", "phone"):
            occupied = UserInfo.all_objects.filter(**{field: value}).exclude(pk=user.pk).exists()
            if occupied:
                summary["conflict_users"] += 1
                _audit_conflict(dn, user.username, [f"{field} conflict cleared: {value}"])
                value = ""
        if str(getattr(user, field) or "") != value:
            setattr(user, field, value)
            changed.append(field)
    if dept_by_dn:
        dept = _resolve_user_dept(dn, dept_by_dn)
        if dept and dept.pk != user.dept_id:
            user.dept = dept
            changed.append("dept")
    if changed:
        user.save()
        summary["updated_users"] += 1
    binding.synced_at = timezone.now()
    binding.save(update_fields=["synced_at", "updated_time", *binding_changed])


def _apply_missing_policy(seen_dns: set[Any], summary: dict[str, Any]) -> None:
    """目录侧已消失的绑定用户按策略处置（ignore/deactivate/soft_delete）。"""
    policy = settings.LDAP_SYNC_MISSING_POLICY
    if policy == "ignore":
        return
    stale = (
        LdapUserBinding.objects.select_related("user").exclude(dn__in=seen_dns).filter(user__deleted_at__isnull=True)
    )
    for binding in stale.iterator():
        user = binding.user
        if user is None:
            continue
        try:
            with transaction.atomic():
                if policy == "soft_delete":
                    user.delete()  # SoftDeleteModel：进回收站可恢复
                    # 删除由目录侧发起：目录条目回归时允许同步自动恢复；
                    # 管理员手工删除（标志为 False）不会被复活
                    binding.deleted_by_sync = True
                    binding.synced_at = timezone.now()
                    binding.save(update_fields=["deleted_by_sync", "synced_at", "updated_time"])
                    summary["soft_deleted_users"] += 1
                else:
                    binding_changed = []
                    if user.is_active:
                        user.is_active = False
                        user.save()
                        summary["deactivated_users"] += 1
                        # 停用由目录侧发起：目录回退时允许同步自动启用
                        if not binding.disabled_by_sync:
                            binding.disabled_by_sync = True
                            binding_changed.append("disabled_by_sync")
                    binding.synced_at = timezone.now()
                    binding.save(update_fields=["synced_at", "updated_time", *binding_changed])
        except Exception:  # noqa: BLE001 单条失败不中断整批
            logger.warning("LDAP missing policy failed: %s", binding.dn, exc_info=True)
