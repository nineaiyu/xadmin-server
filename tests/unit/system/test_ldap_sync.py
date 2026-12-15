# -*- coding: utf-8 -*-
"""LDAP 同步服务单元测试：建号/更新/冲突审计/消失策略/部门树/恢复。

同步契约：逐条 savepoint 隔离、冲突跳过并落 OperationLog(LDAP:conflict)、
摘要落 OperationLog(LDAP:sync)、有动作时通知超管。
"""

import json
from unittest import mock

import pytest

from audit.models import OperationLog
from identity.ldap import sync as ldap_sync
from identity.ldap import sync_dir
from identity.models import DeptInfo, LdapUserBinding, UserInfo

pytestmark = pytest.mark.django_db

PEOPLE_BASE = "ou=people,dc=corp,dc=com"
DEPT_BASE = "ou=depts,dc=corp,dc=com"


def user_entry(dn, username, **attrs):
    payload = {
        "sAMAccountName": username,
        "cn": attrs.pop("cn", username.title()),
        "mail": attrs.pop("mail", f"{username}@corp.com"),
        "telephoneNumber": attrs.pop("phone", ""),
        "userAccountControl": attrs.pop("uac", 512),
    }
    payload.update(attrs)
    return {"type": "searchResEntry", "dn": dn, "attributes": payload}


def ou_entry(dn, name):
    return {"type": "searchResEntry", "dn": dn, "attributes": {"ou": name, "name": name}}


class FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture
def sync_on(settings):
    settings.LDAP_SYNC_ENABLED = True
    settings.LDAP_SERVER_URI = "ldap://fake"
    settings.LDAP_USER_SEARCH_BASE = PEOPLE_BASE
    settings.LDAP_DEPT_ENABLED = False
    settings.LDAP_DEPT_SEARCH_BASE = ""
    return settings


@pytest.fixture
def stub_directory(monkeypatch):
    """按 search_base 路由假搜索结果；``batch_size`` 可控制流式批大小。"""
    holder = {"by_base": {}}

    def fake_batches(conn, search_base, search_filter, attributes, config=None, batch_size=None):
        entries = holder["by_base"].get(search_base, [])
        size = holder.get("batch_size") or max(len(entries), 1)
        for index in range(0, len(entries), size):
            yield entries[index : index + size]

    # 连接桩接受 config 快照参数（测试连接按表单快照显式传参）
    monkeypatch.setattr(ldap_sync, "service_connection", lambda config=None: FakeConn())
    monkeypatch.setattr(ldap_sync, "iter_paged_search_batches", fake_batches)
    # 部门/用户同步实现位于 sync_dir（sync.py 仅再导出），连接桩须同时挂钩两侧绑定
    monkeypatch.setattr(sync_dir, "service_connection", lambda config=None: FakeConn(), raising=False)
    monkeypatch.setattr(sync_dir, "iter_paged_search_batches", fake_batches, raising=False)
    return holder


class TestGates:
    def test_disabled_skips(self, settings, stub_directory):
        settings.LDAP_SYNC_ENABLED = False
        summary = ldap_sync.run_ldap_sync()
        assert summary == {"skipped": True, "reason": "LDAP_SYNC_ENABLED is off"}


class TestUserSync:
    def test_creates_user_with_binding(self, sync_on, stub_directory):
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry("cn=alice,ou=people,dc=corp,dc=com", "alice")]
        summary = ldap_sync.run_ldap_sync()
        assert summary["created_users"] == 1
        user = UserInfo.objects.get(username="alice")
        assert not user.has_usable_password()  # 目录用户无本地密码
        assert user.email == "alice@corp.com"
        binding = LdapUserBinding.objects.get(user=user)
        assert binding.dn == "cn=alice,ou=people,dc=corp,dc=com"
        assert binding.synced_at is not None

    def test_updates_bound_user_and_status(self, sync_on, stub_directory):
        user = UserInfo.objects.create_user(username="alice", nickname="Old")
        user.set_unusable_password()
        user.save()
        LdapUserBinding.objects.create(user=user, dn="cn=alice,ou=people,dc=corp,dc=com")
        stub_directory["by_base"][PEOPLE_BASE] = [
            user_entry("cn=alice,ou=people,dc=corp,dc=com", "alice", cn="Alice New", uac=514)
        ]
        summary = ldap_sync.run_ldap_sync()
        assert summary["updated_users"] == 1
        user.refresh_from_db()
        assert user.nickname == "Alice New"
        assert user.is_active is False  # 目录禁用位同步

    def test_username_conflict_skipped_and_audited(self, sync_on, stub_directory):
        """用户名被本地无绑定账号占用：跳过 + 逐条冲突审计，绝不冒名更新。"""
        local = UserInfo.objects.create_user(username="alice", nickname="Local")
        local.set_password("Local-Pass-1")
        local.save()
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry("cn=alice,ou=people,dc=corp,dc=com", "alice")]
        summary = ldap_sync.run_ldap_sync()
        assert summary["conflict_users"] == 1
        local.refresh_from_db()
        assert local.nickname == "Local"
        assert local.has_usable_password()
        log = OperationLog.objects.get(module="LDAP:conflict")
        assert "local user" in log.changes

    def test_recycled_username_conflict(self, sync_on, stub_directory):
        user = UserInfo.objects.create_user(username="alice", password="Local-Pass-1")
        user.delete()
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry("cn=alice,ou=people,dc=corp,dc=com", "alice")]
        summary = ldap_sync.run_ldap_sync()
        assert summary["conflict_users"] == 1
        assert "recycled" in OperationLog.objects.get(module="LDAP:conflict").changes

    def test_email_conflict_cleared(self, sync_on, stub_directory):
        UserInfo.objects.create_user(username="bob", password="Local-Pass-1", email="alice@corp.com")
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry("cn=alice,ou=people,dc=corp,dc=com", "alice")]
        summary = ldap_sync.run_ldap_sync()
        assert summary["created_users"] == 1
        assert UserInfo.objects.get(username="alice").email == ""
        # 冲突被清理也要留痕
        assert OperationLog.objects.filter(module="LDAP:conflict").exists()

    def test_sync_auto_create_off(self, sync_on, stub_directory):
        sync_on.LDAP_SYNC_AUTO_CREATE = False
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry("cn=alice,ou=people,dc=corp,dc=com", "alice")]
        summary = ldap_sync.run_ldap_sync()
        assert summary["skipped_users"] == 1
        assert not UserInfo.objects.filter(username="alice").exists()

    def test_multi_batch_creates_all_users(self, sync_on, stub_directory):
        """流式分批：每批独立提交，跨批条目全部落库且总数正确。"""
        stub_directory["batch_size"] = 2
        stub_directory["by_base"][PEOPLE_BASE] = [
            user_entry(f"cn=multi{i},ou=people,dc=corp,dc=com", f"multi{i}") for i in range(5)
        ]
        summary = ldap_sync.run_ldap_sync()
        assert summary["created_users"] == 5
        assert summary["total_entries"] == 5
        assert UserInfo.objects.filter(username__startswith="multi").count() == 5

    def test_multi_batch_updates_bound_users(self, sync_on, stub_directory):
        """流式分批：后续批次的既有绑定同样能被预取并更新（不是只查全量一次）。"""
        stub_directory["batch_size"] = 1
        for index in range(2):
            user = UserInfo.objects.create_user(username=f"bound{index}", nickname="Old")
            user.set_unusable_password()
            user.save()
            LdapUserBinding.objects.create(user=user, dn=f"cn=bound{index},ou=people,dc=corp,dc=com")
        stub_directory["by_base"][PEOPLE_BASE] = [
            user_entry(f"cn=bound{index},ou=people,dc=corp,dc=com", f"bound{index}", cn=f"New{index}")
            for index in range(2)
        ]
        summary = ldap_sync.run_ldap_sync()
        assert summary["updated_users"] == 2
        assert UserInfo.objects.get(username="bound0").nickname == "New0"
        assert UserInfo.objects.get(username="bound1").nickname == "New1"

    def test_below_min_entries_skips_processing(self, sync_on, stub_directory):
        """空目录保护对流式生效：未达最小条目数时整轮不写、不执行 missing 策略。"""
        user = UserInfo.objects.create_user(username="ghost-min", nickname="Ghost")
        user.set_unusable_password()
        user.save()
        LdapUserBinding.objects.create(user=user, dn="cn=ghost-min,ou=people,dc=corp,dc=com")
        sync_on.LDAP_SYNC_MIN_ENTRIES = 2
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry("cn=alive,ou=people,dc=corp,dc=com", "alive")]
        summary = ldap_sync.run_ldap_sync()
        assert summary["total_entries"] == 1
        assert summary["created_users"] == 0
        assert summary["deactivated_users"] == 0
        user.refresh_from_db()
        assert user.is_active is True


class TestDisableOwnership:
    """停用归属：本地停用不被同步撤销，只有同步发起的停用才随目录恢复自动启用。"""

    DN = "cn=alice,ou=people,dc=corp,dc=com"

    def _bound(self, active, disabled_by_sync):
        user = UserInfo.objects.create_user(username="alice", nickname="Alice")
        user.set_unusable_password()
        user.is_active = active
        user.save()
        LdapUserBinding.objects.create(user=user, dn=self.DN, disabled_by_sync=disabled_by_sync)
        return user

    def test_local_deactivation_survives_directory_enable(self, sync_on, stub_directory):
        user = self._bound(active=False, disabled_by_sync=False)
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry(self.DN, "alice")]
        ldap_sync.run_ldap_sync()
        user.refresh_from_db()
        assert user.is_active is False
        assert LdapUserBinding.objects.get(user=user).disabled_by_sync is False

    def test_sync_deactivation_resurrected_by_directory_enable(self, sync_on, stub_directory):
        user = self._bound(active=False, disabled_by_sync=True)
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry(self.DN, "alice")]
        ldap_sync.run_ldap_sync()
        user.refresh_from_db()
        assert user.is_active is True
        assert LdapUserBinding.objects.get(user=user).disabled_by_sync is False

    def test_directory_disable_marks_sync_flag(self, sync_on, stub_directory):
        user = self._bound(active=True, disabled_by_sync=False)
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry(self.DN, "alice", uac=514)]
        ldap_sync.run_ldap_sync()
        user.refresh_from_db()
        assert user.is_active is False
        assert LdapUserBinding.objects.get(user=user).disabled_by_sync is True


class TestMissingPolicy:
    BINDING_DN = "cn=ghost,ou=people,dc=corp,dc=com"

    def _prepare(self, settings_fixture):
        user = UserInfo.objects.create_user(username="ghost", nickname="Ghost")
        user.set_unusable_password()
        user.save()
        LdapUserBinding.objects.create(user=user, dn=self.BINDING_DN)
        return user

    def test_deactivate(self, sync_on, stub_directory):
        user = self._prepare(sync_on)
        # 目录仍有其他条目（仅 ghost 消失），missing 策略正常生效
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry("cn=alive,ou=people,dc=corp,dc=com", "alive")]
        summary = ldap_sync.run_ldap_sync()
        assert summary["deactivated_users"] == 1
        user.refresh_from_db()
        assert user.is_active is False
        assert user.deleted_at is None

    def test_multi_batch_missing_policy(self, sync_on, stub_directory):
        """流式分批下 seen_dns 跨批累积：只对真正消失的绑定执行策略。"""
        user = self._prepare(sync_on)
        stub_directory["batch_size"] = 1
        stub_directory["by_base"][PEOPLE_BASE] = [
            user_entry("cn=alive1,ou=people,dc=corp,dc=com", "alive1"),
            user_entry("cn=alive2,ou=people,dc=corp,dc=com", "alive2"),
        ]
        summary = ldap_sync.run_ldap_sync()
        assert summary["deactivated_users"] == 1
        user.refresh_from_db()
        assert user.is_active is False

    def test_deactivate_marks_sync_flag(self, sync_on, stub_directory):
        """消失策略的停用由同步发起：置停用标志，目录回退时可自动恢复。"""
        user = self._prepare(sync_on)
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry("cn=alive,ou=people,dc=corp,dc=com", "alive")]
        ldap_sync.run_ldap_sync()
        user.refresh_from_db()
        assert user.is_active is False
        assert LdapUserBinding.objects.get(user=user).disabled_by_sync is True

    def test_soft_delete_to_recycle_bin(self, sync_on, stub_directory):
        sync_on.LDAP_SYNC_MISSING_POLICY = "soft_delete"
        user = self._prepare(sync_on)
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry("cn=alive,ou=people,dc=corp,dc=com", "alive")]
        summary = ldap_sync.run_ldap_sync()
        assert summary["soft_deleted_users"] == 1
        user.refresh_from_db()
        assert user.deleted_at is not None
        # 删除由同步发起：目录条目回归时才允许自动恢复
        assert LdapUserBinding.objects.get(user=user).deleted_by_sync is True

    def test_ignore(self, sync_on, stub_directory):
        sync_on.LDAP_SYNC_MISSING_POLICY = "ignore"
        user = self._prepare(sync_on)
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry("cn=alive,ou=people,dc=corp,dc=com", "alive")]
        ldap_sync.run_ldap_sync()
        user.refresh_from_db()
        assert user.is_active is True

    def test_empty_directory_skips_missing_policy(self, sync_on, stub_directory):
        """空目录保护：过滤条件误配返回 0 条时不得批量停用/软删绑定用户。"""
        user = self._prepare(sync_on)
        stub_directory["by_base"][PEOPLE_BASE] = []
        summary = ldap_sync.run_ldap_sync()
        assert summary["deactivated_users"] == 0
        assert summary["soft_deleted_users"] == 0
        user.refresh_from_db()
        assert user.is_active is True
        assert user.deleted_at is None

    def test_reappear_restores_soft_deleted(self, sync_on, stub_directory):
        """目录重新出现：同步发起的软删自动恢复并重新启用。"""
        user = self._prepare(sync_on)
        binding = LdapUserBinding.objects.get(user=user)
        binding.deleted_by_sync = True
        binding.save(update_fields=["deleted_by_sync"])
        user.delete()
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry(self.BINDING_DN, "ghost")]
        summary = ldap_sync.run_ldap_sync()
        assert summary["restored_users"] == 1
        user.refresh_from_db()
        assert user.deleted_at is None
        assert user.is_active is True
        assert LdapUserBinding.objects.get(user=user).deleted_by_sync is False

    def test_manual_deletion_survives_directory_presence(self, sync_on, stub_directory):
        """管理员手工软删的账号不被目录同步复活（与本地停用同口径）。"""
        user = self._prepare(sync_on)
        user.delete()  # 回收站手工删除：binding.deleted_by_sync 保持 False
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry(self.BINDING_DN, "ghost")]
        summary = ldap_sync.run_ldap_sync()
        assert summary["restored_users"] == 0
        user = UserInfo.all_objects.get(pk=user.pk)
        assert user.deleted_at is not None
        assert LdapUserBinding.objects.get(user_id=user.pk).deleted_by_sync is False

    def test_local_users_without_binding_untouched(self, sync_on, stub_directory):
        """无绑定的本地账号永远不受同步策略影响。"""
        local = UserInfo.objects.create_user(username="purelocal", password="Local-Pass-1")
        stub_directory["by_base"][PEOPLE_BASE] = []
        ldap_sync.run_ldap_sync()
        local.refresh_from_db()
        assert local.is_active is True
        assert local.deleted_at is None


class TestDeptSync:
    def test_ou_tree_created_with_namespace_code(self, sync_on, stub_directory):
        sync_on.LDAP_DEPT_ENABLED = True
        sync_on.LDAP_DEPT_SEARCH_BASE = DEPT_BASE
        stub_directory["by_base"][DEPT_BASE] = [
            ou_entry("ou=rd,ou=depts,dc=corp,dc=com", "研发部"),
            ou_entry("ou=backend,ou=rd,ou=depts,dc=corp,dc=com", "后端组"),
        ]
        summary = ldap_sync.run_ldap_sync()
        assert summary["created_depts"] == 2
        parent = DeptInfo.objects.get(code="ldap:ou=rd,ou=depts,dc=corp,dc=com")
        child = DeptInfo.objects.get(code="ldap:ou=backend,ou=rd,ou=depts,dc=corp,dc=com")
        assert child.parent_id == parent.pk
        assert child.name == "后端组"

    def test_user_assigned_to_nearest_ancestor_dept(self, sync_on, stub_directory):
        sync_on.LDAP_DEPT_ENABLED = True
        sync_on.LDAP_DEPT_SEARCH_BASE = DEPT_BASE
        stub_directory["by_base"][DEPT_BASE] = [ou_entry("ou=rd,ou=depts,dc=corp,dc=com", "研发部")]
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry("cn=alice,ou=rd,ou=depts,dc=corp,dc=com", "alice")]
        ldap_sync.run_ldap_sync()
        user = UserInfo.objects.get(username="alice")
        assert user.dept.code == "ldap:ou=rd,ou=depts,dc=corp,dc=com"

    def test_missing_dept_deactivated(self, sync_on, stub_directory):
        sync_on.LDAP_DEPT_ENABLED = True
        sync_on.LDAP_DEPT_SEARCH_BASE = DEPT_BASE
        stale = DeptInfo.objects.create(name="旧部门", code="ldap:ou=old,ou=depts,dc=corp,dc=com")
        # 目录仍有其他 OU（仅旧部门消失），missing 策略正常生效
        stub_directory["by_base"][DEPT_BASE] = [ou_entry("ou=new,ou=depts,dc=corp,dc=com", "新部门")]
        summary = ldap_sync.run_ldap_sync()
        assert summary["deactivated_depts"] == 1
        stale.refresh_from_db()
        assert stale.is_active is False

    def test_empty_dept_directory_skips_missing_policy(self, sync_on, stub_directory):
        """空 OU 目录同样不执行消失清扫：避免过滤误配批量停用部门。"""
        sync_on.LDAP_DEPT_ENABLED = True
        sync_on.LDAP_DEPT_SEARCH_BASE = DEPT_BASE
        stale = DeptInfo.objects.create(name="保留部门", code="ldap:ou=keep,ou=depts,dc=corp,dc=com")
        stub_directory["by_base"][DEPT_BASE] = []
        summary = ldap_sync.run_ldap_sync()
        assert summary["deactivated_depts"] == 0
        stale.refresh_from_db()
        assert stale.is_active is True

    def test_manual_dept_codes_untouched(self, sync_on, stub_directory):
        """无 ldap: 前缀的手工部门不被同步触碰。"""
        sync_on.LDAP_DEPT_ENABLED = True
        sync_on.LDAP_DEPT_SEARCH_BASE = DEPT_BASE
        manual = DeptInfo.objects.create(name="手工部", code="dev")
        stub_directory["by_base"][DEPT_BASE] = []
        ldap_sync.run_ldap_sync()
        manual.refresh_from_db()
        assert manual.is_active is True


class TestAuditAndNotify:
    def test_summary_audit_written(self, sync_on, stub_directory):
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry("cn=alice,ou=people,dc=corp,dc=com", "alice")]
        ldap_sync.run_ldap_sync()
        log = OperationLog.objects.get(module="LDAP:sync")
        changes = json.loads(log.changes)
        assert changes["created_users"] == 1
        assert log.auth_type == OperationLog.AuthType.LDAP

    def test_notify_on_actions(self, sync_on, stub_directory):
        """有建号动作时发布超管摘要通知。"""
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry("cn=alice,ou=people,dc=corp,dc=com", "alice")]
        with mock.patch("identity.notifications.LdapSyncMessage.publish") as publish:
            ldap_sync.run_ldap_sync()
        assert publish.called

    def test_no_notify_when_idle(self, sync_on, stub_directory):
        stub_directory["by_base"][PEOPLE_BASE] = []
        with mock.patch("identity.notifications.LdapSyncMessage.publish") as publish:
            ldap_sync.run_ldap_sync()
        assert not publish.called


class TestConnectionTest:
    def test_counts_users_and_depts(self, sync_on, stub_directory):
        sync_on.LDAP_DEPT_ENABLED = True
        sync_on.LDAP_DEPT_SEARCH_BASE = DEPT_BASE
        stub_directory["by_base"][PEOPLE_BASE] = [user_entry("cn=a,dc=corp,dc=com", "a")]
        stub_directory["by_base"][DEPT_BASE] = [ou_entry("ou=x,dc=corp,dc=com", "x")]
        result = ldap_sync.test_ldap_connection()
        assert result == {"user_count": 1, "dept_count": 1}

    def test_missing_uri_raises_config_error(self, settings):
        settings.LDAP_SERVER_URI = ""
        with pytest.raises(ldap_sync.LdapConfigError):
            ldap_sync.test_ldap_connection()


class TestRestoreResync:
    """回收站恢复后触发目录同步：软删期间跳过的角色对齐立即补上。"""

    @staticmethod
    def _restore(user):
        user.deleted_at = None
        user.save(update_fields=["deleted_at"])

    def test_restore_enqueues_sync(self, sync_on, django_capture_on_commit_callbacks, monkeypatch):
        from django.utils import timezone

        user = UserInfo.objects.create_user(username="restored-ldap", password="x")
        user.deleted_at = timezone.now()
        user.save(update_fields=["deleted_at"])

        calls: list[int] = []
        monkeypatch.setattr("identity.ldap.tasks.enqueue_ldap_sync", lambda: calls.append(1))

        with django_capture_on_commit_callbacks(execute=True):
            self._restore(user)
        assert calls == [1]

    def test_restore_with_ldap_disabled_does_not_enqueue(
        self, settings, django_capture_on_commit_callbacks, monkeypatch
    ):
        from django.utils import timezone

        settings.LDAP_SYNC_ENABLED = False
        user = UserInfo.objects.create_user(username="restored-no-ldap", password="x")
        user.deleted_at = timezone.now()
        user.save(update_fields=["deleted_at"])

        calls: list[int] = []
        monkeypatch.setattr("identity.ldap.tasks.enqueue_ldap_sync", lambda: calls.append(1))

        with django_capture_on_commit_callbacks(execute=True):
            self._restore(user)
        assert calls == []

    def test_normal_edit_does_not_enqueue(self, sync_on, django_capture_on_commit_callbacks, monkeypatch):
        user = UserInfo.objects.create_user(username="restored-edit", password="x")
        calls: list[int] = []
        monkeypatch.setattr("identity.ldap.tasks.enqueue_ldap_sync", lambda: calls.append(1))

        user.nickname = "新昵称"
        with django_capture_on_commit_callbacks(execute=True):
            user.save(update_fields=["nickname"])
        assert calls == []
