# -*- coding: utf-8 -*-
"""权限版本号与按用户权限束缓存的单元测试。

失效模型：按用户缓存的权限数据（权限束 / 路由快照）键里带权限版本签名，失效 = 翻转版本。
本文件守护：两级版本的作用范围、旧条目清理、请求内 memo、失效不再扫描键空间，
以及权限束对外视图（接口权限 / 字段权限）的行为与时效。
"""

from types import SimpleNamespace

import pytest
from django.core.cache import cache
from redis import Redis
from redis.client import Pipeline

from common.core import permission_version
from common.core.permission import get_user_permission, get_user_permission_menus
from common.core.permission_field import bundle_cache_key, get_user_field_queryset_for_menus
from common.core.request_memo import clear_request_memo, request_memo
from identity.models import UserInfo
from identity.signal_handler import batch_invalid_cache
from server.utils import set_current_request
from system.models import FieldPermission, ModelLabelField

pytestmark = pytest.mark.django_db


@pytest.fixture
def redis_commands(monkeypatch):
    """记录测试期间发出的 Redis 命令名（含管线内排队的命令）。"""
    calls: list[str] = []

    def _record(name: str) -> None:
        calls.append(str(name).split(" ", 1)[0].upper() if name else "")

    original_execute = Redis.execute_command
    original_pipeline = Pipeline.execute_command

    def _execute(self, *args, **kwargs):
        if args:
            _record(args[0])
        return original_execute(self, *args, **kwargs)

    def _pipeline_execute(self, *args, **kwargs):
        if args:
            _record(args[0])
        return original_pipeline(self, *args, **kwargs)

    monkeypatch.setattr(Redis, "execute_command", _execute)
    monkeypatch.setattr(Pipeline, "execute_command", _pipeline_execute)
    return calls


def _create_user(username: str) -> UserInfo:
    return UserInfo.objects.create_user(username=username, password="Test@123456")


class TestSignature:
    def test_signature_is_stable_and_two_level(self, normal_user, superuser):
        normal_sig = permission_version.signature(normal_user.pk)
        assert normal_sig == permission_version.signature(normal_user.pk)
        other_sig = permission_version.signature(superuser.pk)
        # 全局段相同、用户段不同
        assert normal_sig.split("g", 1)[1] == other_sig.split("g", 1)[1]
        assert normal_sig.split("g", 1)[0] != other_sig.split("g", 1)[0]

    def test_bump_user_versions_only_affects_target_users(self, normal_user, superuser):
        before_target = permission_version.signature(normal_user.pk)
        before_other = permission_version.signature(superuser.pk)
        assert permission_version.bump_user_versions([normal_user.pk]) == 1
        assert permission_version.signature(normal_user.pk) != before_target
        assert permission_version.signature(superuser.pk) == before_other
        assert permission_version.bump_user_versions([]) == 0

    def test_bump_global_version_affects_everyone(self, normal_user, superuser):
        before = (permission_version.signature(normal_user.pk), permission_version.signature(superuser.pk))
        assert permission_version.bump_global_version() is not None
        assert permission_version.signature(normal_user.pk) != before[0]
        assert permission_version.signature(superuser.pk) != before[1]

    def test_missing_version_key_initializes_to_unpredictable_value(self, normal_user):
        """版本键被驱逐后不得回到固定初值：否则撤销前写入的同版本条目会重新可达。"""
        first = int(permission_version.signature(normal_user.pk).split("g", 1)[0][1:])
        assert first > 1_000_000
        cache.delete(permission_version._user_version_key(normal_user.pk))
        second = int(permission_version.signature(normal_user.pk).split("g", 1)[0][1:])
        assert second > 1_000_000
        assert second != first

    @pytest.mark.parametrize("scope", ["global", "user"])
    def test_version_always_stays_within_redis_incr_range(self, normal_user, scope):
        """版本值必须是 Redis ``INCR`` 可自增的整数。

        初值超过 64 位有符号上限时，每次翻转都会在 Redis 侧报错：版本永不变化，
        等于撤销权限不生效，且只在日志里留一条错误。
        """
        if scope == "global":
            key = permission_version.GLOBAL_VERSION_KEY
            assert permission_version.bump_global_version() is not None
        else:
            key = permission_version._user_version_key(normal_user.pk)
            assert permission_version.bump_user_versions([normal_user.pk]) == 1
        stored = cache.get(key)
        assert isinstance(stored, int)
        assert 0 <= stored < 2**63
        # 再次翻转必须真正把版本推进 1（初值与自增结果都不能触顶）
        if scope == "global":
            assert permission_version.bump_global_version() == stored + 1
        else:
            assert permission_version.bump_user_versions([normal_user.pk]) == 1
            assert cache.get(key) == stored + 1

    def test_signature_memoized_within_request_and_refreshed_after_bump(self, normal_user):
        set_current_request(SimpleNamespace())
        try:
            first = permission_version.signature(normal_user.pk)
            assert permission_version.signature(normal_user.pk) == first
            permission_version.bump_user_versions([normal_user.pk])
            assert permission_version.signature(normal_user.pk) != first
        finally:
            set_current_request(None)


class TestStaleCleanup:
    def test_bump_user_versions_removes_registered_old_entries(self, normal_user):
        old_signature = permission_version.signature(normal_user.pk)
        key = bundle_cache_key(normal_user.pk, old_signature)
        cache.set(key, {"status": "ok", "data": {"menus": {}, "fields": {}}}, 300)
        assert cache.get(key) is not None

        permission_version.bump_user_versions([normal_user.pk])

        assert cache.get(key) is None
        assert bundle_cache_key(normal_user.pk, permission_version.signature(normal_user.pk)) != key

    def test_bump_global_version_leaves_old_entries_to_ttl(self, normal_user):
        """全局版本翻转无法枚举全部用户：旧条目不删除，仅靠签名不可达 + TTL 回收。"""
        old_signature = permission_version.signature(normal_user.pk)
        key = bundle_cache_key(normal_user.pk, old_signature)
        cache.set(key, {"status": "ok", "data": {"menus": {}, "fields": {}}}, 300)

        permission_version.bump_global_version()

        assert cache.get(key) is not None
        assert permission_version.signature(normal_user.pk) != old_signature


class TestRequestMemo:
    def test_loader_runs_once_per_key_within_request(self):
        set_current_request(SimpleNamespace())
        try:
            counter = {"n": 0}

            def _loader():
                counter["n"] += 1
                return counter["n"]

            assert request_memo("k1", _loader) == 1
            assert request_memo("k1", _loader) == 1
            assert request_memo("k2", _loader) == 2
            assert counter["n"] == 2
            clear_request_memo()
            assert request_memo("k1", _loader) == 3
        finally:
            set_current_request(None)

    def test_without_request_context_loader_runs_every_time(self):
        set_current_request(None)
        counter = {"n": 0}

        def _loader():
            counter["n"] += 1
            return counter["n"]

        assert request_memo("k", _loader) == 1
        assert request_memo("k", _loader) == 2


class TestInvalidationCost:
    def test_batch_invalid_cache_does_not_scan_keyspace(self, redis_commands):
        """失效 15 个用户：不出现 SCAN / KEYS，非管线往返是常数次，不随用户数线性增长。"""
        users = [_create_user(f"scan-{index}") for index in range(15)]
        for user in users:
            get_user_permission(user, "GET")
        old_keys = [bundle_cache_key(user.pk, permission_version.signature(user.pk)) for user in users]
        redis_commands.clear()  # 只度量失效调用本身（建用户时的逐个翻转不计入）

        batch_invalid_cache([user.pk for user in users])

        assert "SCAN" not in redis_commands
        assert "KEYS" not in redis_commands
        # 每个用户在管线里恰好一对 SET NX + INCRBY（缺失时随机初值 + 自增，原子）
        assert redis_commands.count("INCRBY") == len(users)
        assert redis_commands.count("SET") == len(users)
        # 管线外：MGET 读旧版本一次、DEL 清旧条目一次（+ MULTI / EXEC 各一次）
        assert redis_commands.count("MGET") == 1
        assert redis_commands.count("DEL") == 1
        assert all(cache.get(key) is None for key in old_keys)

    def test_user_version_flip_clears_route_snapshot_key(self, normal_user):
        from system.views.user.routes import routes_cache_key

        old_signature = permission_version.signature(normal_user.pk)
        key = routes_cache_key(normal_user.pk, old_signature)
        cache.set(key, {"status": "ok"}, 300)

        batch_invalid_cache([normal_user.pk])

        assert cache.get(key) is None


class TestPermissionBundleViews:
    def test_head_shares_get_permission(self, normal_user, role, menu_factory):
        perm = menu_factory("用户查询", path="api/identity/user$", method="GET")
        role.menu.add(perm)
        assert get_user_permission(normal_user, "HEAD") == get_user_permission(normal_user, "GET")
        assert "api/identity/user$" in get_user_permission(normal_user, "HEAD")

    def test_head_entry_is_invalidated_with_get(self, normal_user, role, menu_factory):
        """HEAD 与 GET 同一份权限束：撤权后两者同时失效（历史实现 HEAD 键不在失效清单）。"""
        perm = menu_factory("用户查询", path="api/identity/user$", method="GET")
        role.menu.add(perm)
        assert "api/identity/user$" in get_user_permission(normal_user, "HEAD")
        role.menu.remove(perm)
        assert get_user_permission(normal_user, "HEAD") == {}
        assert get_user_permission(normal_user, "GET") == {}

    def test_field_permission_revocation_is_immediate(self, normal_user, role, menu_factory):
        """字段白名单收回即时生效，不再等 10s TTL。"""
        perm = menu_factory("用户查询", path="api/identity/user$", method="GET")
        role.menu.add(perm)
        model_field = ModelLabelField.objects.create(
            name="demo.book", label="书籍", field_type=ModelLabelField.FieldChoices.ROLE
        )
        field = ModelLabelField.objects.create(
            name="name", label="书名", parent=model_field, field_type=ModelLabelField.FieldChoices.ROLE
        )
        grant = FieldPermission.objects.create(role=role, menu=perm)
        grant.field.add(field)
        assert get_user_field_queryset_for_menus(normal_user, [perm.pk]) == {"demo.book": {"name"}}

        grant.field.remove(field)

        assert get_user_field_queryset_for_menus(normal_user, [perm.pk]) == {}

    def test_menus_view_matches_legacy_shape(self, normal_user, role, menu_factory):
        perm = menu_factory("用户查询", path="api/identity/user$", method="GET")
        role.menu.add(perm)
        menus = get_user_permission_menus(normal_user, "GET")
        assert set(menus) == {"api/identity/user$"}
        assert menus["api/identity/user$"] == [(perm.pk, perm.name, None)]
        assert get_user_permission(normal_user, "GET") == {"api/identity/user$": (perm.pk, None)}

    def test_bundle_cached_once_per_user_not_per_method(self, normal_user, role, menu_factory):
        role.menu.add(menu_factory("用户查询", path="api/identity/user$", method="GET"))
        role.menu.add(menu_factory("用户新增", path="api/identity/user$", method="POST"))
        assert get_user_permission(normal_user, "GET")
        assert get_user_permission(normal_user, "POST")
        key = bundle_cache_key(normal_user.pk, permission_version.signature(normal_user.pk))
        cached = cache.get(key)
        assert cached is not None
        assert set(cached["data"]["menus"]) == {"GET", "POST"}

    def test_dept_role_change_refreshes_member_bundle(self, normal_user, dept, role, menu_factory):
        normal_user.dept = dept
        normal_user.save(update_fields=["dept"])
        normal_user.roles.clear()
        role.menu.add(menu_factory("用户查询", path="api/identity/user$", method="GET"))
        assert get_user_permission(normal_user, "GET") == {}
        dept.roles.add(role)
        assert "api/identity/user$" in get_user_permission(normal_user, "GET")


class TestRoleUserCacheInvalidation:
    def test_role_member_scope_covers_direct_and_dept_members(self, role, dept):
        direct = _create_user("direct-member")
        direct.roles.add(role)
        via_dept = _create_user("dept-member")
        via_dept.dept = dept
        via_dept.save(update_fields=["dept"])
        dept.roles.add(role)
        outsider = _create_user("outsider")
        before = {user.pk: permission_version.signature(user.pk) for user in (direct, via_dept, outsider)}

        role.description = "changed"
        role.save(update_fields=["description"])

        after = {user.pk: permission_version.signature(user.pk) for user in (direct, via_dept, outsider)}
        assert after[direct.pk] != before[direct.pk]
        assert after[via_dept.pk] != before[via_dept.pk]
        assert after[outsider.pk] == before[outsider.pk]
