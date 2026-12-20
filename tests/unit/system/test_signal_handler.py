# -*- coding: utf-8 -*-
"""system/signal_handler.py 信号处理器单元测试。

这些 handler 是一系列 post_save/pre_delete 的 receiver，副作用是失效用户的
权限缓存（权限束 / 路由快照）：翻转该用户的权限版本，旧条目立即不可达并被清理。
本文件通过直接调用 handler（含参数对齐）与触发真实 post_save 信号两种方式，
断言旧版本条目被清除、权限读取立即看到新授权。
"""

from unittest import mock

import pytest
from django.core.cache import cache

from identity.models import DeptInfo, UserInfo, UserRole
from identity.signal_handler import (
    invalid_dept_cache_handler,
    invalid_role_cache_handler,
    invalid_user_cache,
    invalid_user_cache_handler,
)
from system.models import Menu, SystemConfig
from system.signal_handler import clean_cache_handler, invalid_config_cache_handler

pytestmark = pytest.mark.django_db


def permission_cache_key(pk, method="GET"):
    """权限束缓存实际存储的 key：带调用时刻的权限版本签名（整束按用户缓存，与 method 无关）。"""
    from common.core.permission_field import bundle_cache_key
    from common.core.permission_version import signature

    return bundle_cache_key(pk, signature(pk))


def prime_permission_cache(pk):
    """在当前版本签名下写入占位条目并返回其键（供断言「旧条目被清」）。"""
    key = permission_cache_key(pk)
    cache.set(key, {"data": 1})
    return key


def warm_permission_cache(user):
    """调用真实缓存函数预热，返回 {path: (pk, model)}。"""
    from common.core.permission import get_user_permission

    return get_user_permission(user, "GET")


class TestInvalidUserCacheHandler:
    def test_direct_call_clears_user_permission_cache(self):
        user = UserInfo.objects.create_user(username="u1", password="Test@123456")
        key = prime_permission_cache(user.pk)
        invalid_user_cache_handler(sender=UserInfo, instance=user)
        assert cache.get(key) is None

    def test_post_save_signal_clears_user_permission_cache_on_permission_fields(self):
        """部门归属变更走真实 post_save：权限束旧条目被清。"""
        dept = DeptInfo.objects.create(name="缓存失效部门", code="cache-invalidate-dept", rank=1)
        user = UserInfo.objects.create_user(username="u1", password="Test@123456")
        key = prime_permission_cache(user.pk)
        user.dept = dept
        user.save(update_fields=["dept"])
        assert cache.get(key) is None

    @pytest.mark.parametrize("update_fields", [["last_login"], ["nickname"]])
    def test_post_save_signal_keeps_cache_on_permission_irrelevant_fields(self, update_fields):
        """与权限无关的字段保存不失效：刷新令牌写 last_login 不应把 24h 权限缓存打回冷态。"""
        user = UserInfo.objects.create_user(username="u1", password="Test@123456")
        key = prime_permission_cache(user.pk)
        if update_fields == ["last_login"]:
            # 与 simplejwt UPDATE_LAST_LOGIN 的真实写法一致
            from django.contrib.auth.models import update_last_login

            update_last_login(None, user)
        else:
            user.save(update_fields=update_fields)
        assert cache.get(key) is not None


class TestCleanCacheHandler:
    def test_menu_save_clears_superuser_permission_cache(self, superuser, menu_factory):
        menu = menu_factory("m", menu_type=Menu.MenuChoices.MENU)
        key = prime_permission_cache(superuser.pk)
        clean_cache_handler(sender=Menu, instance=menu)
        assert cache.get(key) is None

    def test_menu_post_save_signal_clears_superuser_permission_cache(self, superuser, menu_factory):
        menu = menu_factory("m", menu_type=Menu.MenuChoices.MENU)
        key = prime_permission_cache(superuser.pk)
        menu.rank = menu.rank + 1
        menu.save(update_fields=["rank"])
        assert cache.get(key) is None


class TestInvalidRoleCacheHandler:
    def test_role_save_clears_bound_user_permission_cache(self, normal_user, role):
        key = prime_permission_cache(normal_user.pk)
        invalid_role_cache_handler(sender=UserRole, instance=role)
        assert cache.get(key) is None

    def test_role_post_save_signal_clears_bound_user_permission_cache(self, normal_user, role):
        key = prime_permission_cache(normal_user.pk)
        role.description = "desc"
        role.save(update_fields=["description"])
        assert cache.get(key) is None


class TestInvalidDeptCacheHandler:
    def test_dept_save_clears_member_permission_cache(self, dept, normal_user):
        normal_user.dept = dept
        normal_user.save(update_fields=["dept"])
        key = prime_permission_cache(normal_user.pk)
        invalid_dept_cache_handler(sender=DeptInfo, instance=dept)
        assert cache.get(key) is None


class TestInvalidConfigCacheHandler:
    def test_config_save_invalidates_config_cache(self):
        instance = SystemConfig(key="site_name", value={}, description="desc")
        with mock.patch("system.signal_handler.SysConfig.invalid_config_cache") as inval:
            invalid_config_cache_handler(sender=SystemConfig, instance=instance)
        inval.assert_called_once_with("site_name")


class TestInvalidUserCacheSignal:
    def test_by_user_kwarg(self):
        user = UserInfo.objects.create_user(username="u1", password="Test@123456")
        key = prime_permission_cache(user.pk)
        invalid_user_cache(sender=UserInfo, user=user)
        assert cache.get(key) is None

    def test_by_user_pk_kwarg(self):
        user = UserInfo.objects.create_user(username="u1", password="Test@123456")
        key = prime_permission_cache(user.pk)
        invalid_user_cache(sender=UserInfo, user_pk=user.pk)
        assert cache.get(key) is None

    def test_without_user_returns_without_error(self):
        # 既无 user 也无 user_pk 时，handler 直接返回，不抛错且不影响其他缓存
        key = prime_permission_cache(999999)
        invalid_user_cache(sender=UserInfo)
        assert cache.get(key) is not None


class TestRealCacheRefreshFlow:
    """真实链路测试：预热 get_user_permission 缓存后变更权限数据，断言结果立即刷新。

    覆盖三条变更路径（含不走 API 的 ORM M2M 直改）：
    - role.menu M2M（post_save 之外的 m2m_changed 路径）
    - user.roles M2M
    - dept.roles M2M（部门继承角色）
    """

    def test_role_menu_m2m_add_refreshes_cache(self, normal_user, role, menu_factory):
        assert warm_permission_cache(normal_user) == {}
        perm = menu_factory("用户查询", path="api/identity/user$", method="GET")
        role.menu.add(perm)  # 不经过实例 save，依赖 m2m_changed 接收器失效
        assert "api/identity/user$" in warm_permission_cache(normal_user)

    def test_role_menu_m2m_remove_refreshes_cache(self, normal_user, role, menu_factory):
        perm = menu_factory("用户查询", path="api/identity/user$", method="GET")
        role.menu.add(perm)
        assert "api/identity/user$" in warm_permission_cache(normal_user)
        role.menu.remove(perm)
        assert warm_permission_cache(normal_user) == {}

    def test_role_menu_m2m_clear_refreshes_cache(self, normal_user, role, menu_factory):
        perm = menu_factory("用户查询", path="api/identity/user$", method="GET")
        role.menu.add(perm)
        assert "api/identity/user$" in warm_permission_cache(normal_user)
        role.menu.clear()
        assert warm_permission_cache(normal_user) == {}

    def test_user_roles_m2m_add_refreshes_cache(self, role, menu_factory):
        perm = menu_factory("用户查询", path="api/identity/user$", method="GET")
        role.menu.add(perm)
        user = UserInfo.objects.create_user(username="lisi", password="Test@123456")
        assert warm_permission_cache(user) == {}
        user.roles.add(role)  # 用户未重新 save，仅 M2M 变更
        assert "api/identity/user$" in warm_permission_cache(user)

    def test_user_roles_m2m_remove_refreshes_cache(self, normal_user, role, menu_factory):
        perm = menu_factory("用户查询", path="api/identity/user$", method="GET")
        role.menu.add(perm)
        assert "api/identity/user$" in warm_permission_cache(normal_user)
        normal_user.roles.remove(role)
        assert warm_permission_cache(normal_user) == {}

    def test_dept_roles_m2m_add_refreshes_member_cache(self, dept, role, menu_factory):
        perm = menu_factory("用户查询", path="api/identity/user$", method="GET")
        role.menu.add(perm)
        member = UserInfo.objects.create_user(username="wangwu", password="Test@123456")
        member.dept = dept
        member.save(update_fields=["dept"])
        assert warm_permission_cache(member) == {}
        dept.roles.add(role)  # 部门继承角色，仅 M2M 变更
        assert "api/identity/user$" in warm_permission_cache(member)

    def test_reverse_user_roles_m2m_add_refreshes_cache(self, role, menu_factory):
        """反向访问器（role.userinfo_set.add(user)）：pk_set 是用户主键，失效的必须是用户。"""
        perm = menu_factory("用户查询", path="api/identity/user$", method="GET")
        role.menu.add(perm)
        user = UserInfo.objects.create_user(username="zhaoliu", password="Test@123456")
        assert warm_permission_cache(user) == {}
        role.userinfo_set.add(user)
        assert "api/identity/user$" in warm_permission_cache(user)

    def test_reverse_role_menu_m2m_add_refreshes_cache(self, normal_user, role, menu_factory):
        """反向访问器（menu.userrole_set.add(role)）：pk_set 是角色主键，失效角色成员。"""
        assert warm_permission_cache(normal_user) == {}
        perm = menu_factory("用户查询", path="api/identity/user$", method="GET")
        perm.userrole_set.add(role)
        assert "api/identity/user$" in warm_permission_cache(normal_user)

    def test_reverse_dept_roles_m2m_add_refreshes_member_cache(self, dept, role, menu_factory):
        """反向访问器（role.deptinfo_set.add(dept)）：pk_set 是部门主键，失效部门成员。"""
        perm = menu_factory("用户查询", path="api/identity/user$", method="GET")
        role.menu.add(perm)
        member = UserInfo.objects.create_user(username="sunqi", password="Test@123456")
        member.dept = dept
        member.save(update_fields=["dept"])
        assert warm_permission_cache(member) == {}
        role.deptinfo_set.add(dept)
        assert "api/identity/user$" in warm_permission_cache(member)
