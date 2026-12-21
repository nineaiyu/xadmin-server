#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""identity 域信号接收器：用户 / 角色 / 部门 / 授权缓存失效 + 内置角色同步。

自 system/signal_handler.py 按模型域拆出；Menu/MenuMeta/SystemConfig/Tag/
DataPermission/DataDict 等平台面接收器留在 system 侧同名模块。

按用户缓存的权限数据（权限束 / 路由快照）的缓存键带权限版本签名，失效 = 翻转该用户的
权限版本（``common.core.permission_version``）：一次自增，往返次数与用户数无关。历史实现
按键枚举删除，并对每个用户做一次 ``delete_pattern`` 全键空间扫描，成本 = 用户数 × 键空间。
"""

from typing import Any

from django.conf import settings
from django.contrib.auth import user_logged_out
from django.db import transaction
from django.db.models.signals import (
    m2m_changed,
    post_delete,
    post_migrate,
    post_save,
    pre_delete,
    pre_save,
)
from django.dispatch import receiver

from common.core.filter import invalidate_data_permission_grants_cache
from common.core.package.availability import is_package_enabled
from common.core.permission_version import bump_user_versions
from common.utils import get_logger
from identity.models import DeptInfo, DeptManagerAssignment, UserInfo, UserRole
from identity.signal import invalid_user_cache_signal

logger = get_logger(__name__)

# m2m 直改（绕过 API 不触发实例 save）同样需要失效权限缓存
M2M_CHANGED_ACTIONS = ("post_add", "post_remove", "post_clear")

#: 用户行上会影响权限解析的字段：只有这些字段变更（或不带 ``update_fields`` 的整行保存）
#: 才需要失效权限缓存。其余保存——刷新令牌写 ``last_login``、改昵称 / 头像 / 密码等——与权限
#: 无关：历史上任意保存都清空该用户全部权限缓存，24h 缓存实际只活到下一次刷新令牌。
PERMISSION_RELEVANT_USER_FIELDS = frozenset({"dept", "dept_id", "is_active", "is_superuser", "deleted_at"})


def batch_invalid_cache(pks: Any, batch_length: int = 1000) -> None:
    """失效这些用户的权限缓存（接口权限 / 字段权限 / 路由快照）。

    翻转用户权限版本后，按版本签名缓存的条目立即不可达；旧条目能定位的顺手删除。
    ``batch_length`` 是批大小（每批 MGET / 管线 / DEL 各一轮往返）。
    """
    bump_user_versions(pks, batch_size=batch_length)


def role_member_pks(role: Any) -> set[Any]:
    """角色成员用户主键：直挂成员 ∪ 挂载该角色的部门的成员。"""
    direct = role.userinfo_set.values_list("pk", flat=True).distinct()
    via_dept = DeptInfo.objects.filter(roles=role).values_list("dept_query", flat=True).distinct()
    return set(direct) | set(via_dept)


def invalidate_role_user_caches(role: Any) -> None:
    """角色成员的权限缓存失效（角色行变更、角色菜单授权变更、角色字段授权变更共用）。"""
    batch_invalid_cache(role_member_pks(role))


def invalidate_menu_user_caches(menus: Any) -> None:
    """失效菜单相关的用户权限/路由缓存（Menu 与 MenuMeta 变更共用同一实现）。

    失效面 = 全部超管（auths 快照含全部启用权限点）+ 拥有这些菜单的角色所属用户
    + 通过角色间接持有的部门用户；另清应用授权的 path→pk 映射短缓存。
    接受菜单实例序列（调用方可能一次变更多个：批量生成权限点、父菜单 + 子权限点）。
    """
    menus = [menu for menu in menus if menu is not None]
    if not menus:
        return
    from identity.utils.api_grant import invalid_menu_path_cache

    batch_invalid_cache(UserInfo.objects.filter(is_superuser=True).values_list("pk", flat=True))
    pk1 = UserRole.objects.filter(menu__in=menus, userinfo__isnull=False).values_list("userinfo", flat=True).distinct()
    pk2 = DeptInfo.objects.filter(roles__menu__in=menus).values_list("dept_query", flat=True).distinct()
    batch_invalid_cache(set(pk1) | set(pk2))
    # 应用授权的 path→pk 映射短缓存（超管/白名单出口按地址回查菜单）同源失效
    invalid_menu_path_cache()


@receiver([post_save, pre_delete], sender=UserRole)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def invalid_role_cache_handler(sender: Any, instance: Any, **kwargs: Any) -> None:
    invalidate_role_user_caches(instance)
    logger.info(f"invalid cache {instance}")


@receiver([post_save, pre_delete], sender=UserRole)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def invalid_role_grants_cache_handler(sender: Any, instance: Any, **kwargs: Any) -> None:
    """角色行变更（停用 / 软删 / 删除）：角色承载的数据权限授权池立即失效。"""
    invalidate_data_permission_grants_cache()
    logger.info(f"invalid data permission grants cache by role {instance}")


@receiver(m2m_changed, sender=UserRole.rules.through)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def invalid_role_rules_m2m_cache_handler(sender: Any, instance: Any, action: Any, **kwargs: Any) -> None:
    """角色-数据权限绑定直改（含反向访问器）：授权池立即失效，不翻转用户权限版本。"""
    if action not in M2M_CHANGED_ACTIONS:
        return
    invalidate_data_permission_grants_cache()
    logger.info(f"invalid data permission grants cache by role rules m2m {instance}")


@receiver([post_save, pre_delete], sender=DeptInfo)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def invalid_dept_cache_handler(sender: Any, instance: Any, **kwargs: Any) -> None:
    batch_invalid_cache(instance.userinfo_set.values_list("pk", flat=True).distinct())
    # 部门树变化会影响下级/上级递归结果，缓存一并失效
    DeptInfo.invalid_dept_tree_cache()
    # 部门启用状态 / 层级变化会改变授权池的部门链，授权池缓存一并失效
    invalidate_data_permission_grants_cache()
    logger.info(f"invalid cache {instance}")


@receiver(m2m_changed, sender=UserInfo.rules.through)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def invalid_user_rules_m2m_cache_handler(sender: Any, instance: Any, action: Any, **kwargs: Any) -> None:
    # 用户-授权关系直改：该用户授权池立即失效（走全局版本号）
    if action not in M2M_CHANGED_ACTIONS:
        return
    invalidate_data_permission_grants_cache()
    logger.info(f"invalid data permission grants cache by user rules m2m {instance}")


@receiver([post_save, post_delete], sender=DeptManagerAssignment)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def invalid_manager_assignment_cache_handler(sender: Any, instance: Any, **kwargs: Any) -> None:
    """任命 / 解任部门管理员：任命关系决定「部门管理员」类规则（``value.manager.*``）的取值。

    数据范围的编译结果按授权池版本号做进程内缓存，任命关系变化必须翻转版本，
    否则被解任的管理员最长一个 TTL 内仍按旧管辖范围取数。
    """
    invalidate_data_permission_grants_cache()
    logger.info(f"invalid data permission grants cache by manager assignment {instance}")


@receiver(m2m_changed, sender=UserRole.menu.through)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def invalid_role_menu_m2m_cache_handler(
    sender: Any, instance: Any, action: Any, reverse: Any = False, pk_set: Any = None, **kwargs: Any
) -> None:
    if action not in M2M_CHANGED_ACTIONS:
        return
    if reverse:
        # 反向操作（menu.userrole_set.add(role)）时 instance 是菜单、pk_set 是角色主键
        for role in UserRole.objects.filter(pk__in=pk_set or ()):
            invalidate_role_user_caches(role)
    else:
        invalid_role_cache_handler(sender=UserRole, instance=instance)
    # 菜单授权集合变化会改变 search-columns 的字段面：元数据载荷缓存同源失效
    from common.core.modelset.metadata import invalidate_metadata_payload_cache

    invalidate_metadata_payload_cache()


@receiver([post_save, post_delete], sender=UserInfo)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def invalid_user_cache_handler(sender: Any, instance: Any, **kwargs: Any) -> None:
    """用户行变更 → 失效该用户权限缓存。

    带了 ``update_fields`` 且不含权限相关字段时跳过（见 ``PERMISSION_RELEVANT_USER_FIELDS``）：
    刷新令牌写 ``last_login`` 这类高频保存不应把 24h 权限缓存打回冷态。整行保存与删除
    无法廉价判定变更面，一律失效。
    """
    update_fields = kwargs.get("update_fields")
    permission_relevant = update_fields is None or bool(set(update_fields) & PERMISSION_RELEVANT_USER_FIELDS)
    if update_fields is None or {"dept", "dept_id"} & set(update_fields):
        # 归属部门变化会改变「按部门枚举成员」类规则的可见面（不只影响本人）：授权池
        # 版本翻转，进程内已编译的数据范围随之失效
        invalidate_data_permission_grants_cache()
    if not permission_relevant:
        return
    batch_invalid_cache([instance.pk])
    logger.info(f"invalid cache {instance}")


@receiver(pre_save, sender=UserInfo)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def capture_user_access_state(sender: Any, instance: Any, **kwargs: Any) -> None:
    """记录保存前的启用/删除状态，供 post_save 判定「访问权被收回」。

    登录更新 last_login 等高频保存带 ``update_fields`` 且不涉及两个字段时直接跳过，
    不额外查库；只有可能改变访问权的保存才回读旧值。
    """
    update_fields = kwargs.get("update_fields")
    if not instance.pk or (update_fields is not None and not ({"is_active", "deleted_at"} & set(update_fields))):
        instance._prev_access_state = None
        return
    row = UserInfo.all_objects.filter(pk=instance.pk).values("is_active", "deleted_at").first()
    instance._prev_access_state = (row["is_active"], row["deleted_at"]) if row else None


@receiver(post_save, sender=UserInfo)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def force_logout_on_access_revoked(sender: Any, instance: Any, created: Any = False, **kwargs: Any) -> None:
    """禁用 / 软删除即踢线：HTTP 请求会被认证层即时拦截，但已建立的 WS 长连接
    不会因下一次请求而断开，务必同时让令牌失效并推送下线。"""
    if created:
        return
    previous = getattr(instance, "_prev_access_state", None)
    if previous is None:
        return
    was_active, was_deleted = previous
    revoked = (was_active and not instance.is_active) or (was_deleted is None and instance.deleted_at is not None)
    if not revoked:
        return

    def _kick() -> None:
        from identity.utils.session import force_logout_user

        force_logout_user(instance.pk)

    transaction.on_commit(_kick)


@receiver(post_save, sender=UserInfo)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def resync_ldap_roles_after_restore(sender: Any, instance: Any, created: Any = False, **kwargs: Any) -> None:
    """回收站恢复后投递一次目录同步，让角色与 IdP 立即对齐。

    软删期间目录同步刻意跳过角色（本地删除优先）；恢复后若等下一个周期任务，
    这段时间授权可能与目录不一致。仅同步启用时投递，投递失败不影响恢复。
    """
    if created or instance.deleted_at is not None:
        return
    previous = getattr(instance, "_prev_access_state", None)
    if not previous or previous[1] is None:
        return
    if not getattr(settings, "LDAP_SYNC_ENABLED", False):
        return

    def _sync() -> None:
        try:
            if is_package_enabled("ldap"):
                from ldap.tasks import enqueue_ldap_sync

                enqueue_ldap_sync()
        except Exception:  # noqa: BLE001 目录同步投递失败不回滚恢复
            logger.warning("enqueue ldap sync after restore failed", exc_info=True)

    transaction.on_commit(_sync)


# 清理用户相关缓存，用户登出会自动清理
@receiver([invalid_user_cache_signal, user_logged_out])  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def invalid_user_cache(sender: Any, **kwargs: Any) -> None:
    user_pk = kwargs.get("user_pk", None)
    user = kwargs.get("user", None)
    if isinstance(user, UserInfo):
        user_pk = user.pk
    if user_pk is None:
        return

    batch_invalid_cache([user_pk])


@receiver(m2m_changed, sender=DeptInfo.rules.through)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def invalid_dept_rules_m2m_cache_handler(sender: Any, instance: Any, action: Any, **kwargs: Any) -> None:
    # 部门-授权关系直改：部门链下的授权池立即失效（走全局版本号）
    if action not in M2M_CHANGED_ACTIONS:
        return
    invalidate_data_permission_grants_cache()
    logger.info(f"invalid data permission grants cache by dept rules m2m {instance}")


@receiver(m2m_changed, sender=UserInfo.roles.through)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def invalid_user_roles_m2m_cache_handler(
    sender: Any, instance: Any, action: Any, reverse: Any = False, pk_set: Any = None, **kwargs: Any
) -> None:
    if action not in M2M_CHANGED_ACTIONS:
        return
    # 反向操作（role.userinfo_set.add(user)）时 instance 是角色、pk_set 是用户主键：
    # 只失效 instance.pk 会把角色的主键当成用户主键，真正受影响的用户缓存没有任何失效
    batch_invalid_cache(pk_set or () if reverse else [instance.pk])


@receiver(m2m_changed, sender=DeptInfo.roles.through)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def invalid_dept_roles_m2m_cache_handler(
    sender: Any, instance: Any, action: Any, reverse: Any = False, pk_set: Any = None, **kwargs: Any
) -> None:
    if action not in M2M_CHANGED_ACTIONS:
        return
    # 反向操作（role.deptinfo_set.add(dept)）时 instance 是角色、pk_set 是部门主键
    depts = DeptInfo.objects.filter(pk__in=pk_set or ()) if reverse else [instance]
    user_pks: set[Any] = set()
    for dept in depts:
        user_pks.update(dept.userinfo_set.values_list("pk", flat=True).distinct())
    batch_invalid_cache(user_pks)


@receiver(post_migrate, dispatch_uid="identity.signal_handler.sync_builtin_roles")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def post_migrate_sync_builtin_roles(sender: Any, **kwargs: Any) -> None:
    """migrate 后同步内置角色（幂等）：
    全新库 migrate 完成即有可用角色，存量库升级同样生效；同步失败不阻断 migrate。"""
    if getattr(sender, "name", None) != "identity":
        return
    from identity.builtin import sync_builtin_roles

    try:
        changed = sync_builtin_roles()
        logger.info("builtin roles synced via post_migrate, changed: %s", changed)
    except Exception:  # noqa: BLE001 内置角色同步失败不阻断 migrate（启动期容错）
        logger.exception("sync builtin roles failed")
