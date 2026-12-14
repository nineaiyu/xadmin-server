# -*- coding: utf-8 -*-
"""账号安全风险巡检集成测试。

口径钉死：
- 巡检幂等（同一用户同一风险类型一行），风险消失自动置 RESOLVED；
- 人工 IGNORED（豁免）不被巡检翻回 PENDING；
- 处置动作留痕（handled_by / handled_at）；强制改密经 record_password_hash 清除标记。
"""

import pytest

from identity.models import AccountRisk, UserInfo

pytestmark = pytest.mark.django_db

LIST_URL = "/api/identity/account-risks"
SCAN_URL = "/api/identity/account-risks/scan"
STATS_URL = "/api/identity/account-risks/stats"


def _handle_url(pk):
    return f"/api/identity/account-risks/{pk}/handle"


def _risk_of(user, risk_type):
    return AccountRisk.objects.filter(user=user, risk_type=risk_type).first()


class TestAccountRiskScan:
    def test_scan_creates_superuser_no_mfa(self, superuser):
        from identity.utils.account_risk import scan_account_risks

        stats = scan_account_risks()
        assert stats["created"] >= 1
        risk = _risk_of(superuser, AccountRisk.RiskType.SUPERUSER_NO_MFA)
        assert risk is not None
        assert risk.level == AccountRisk.Level.HIGH
        assert risk.status == AccountRisk.Status.PENDING

    def test_scan_is_idempotent(self, superuser):
        from identity.utils.account_risk import scan_account_risks

        scan_account_risks()
        total = AccountRisk.objects.count()
        stats = scan_account_risks()
        assert stats["created"] == 0
        assert AccountRisk.objects.count() == total

    def test_risk_auto_resolved_when_disappeared(self, superuser, settings):
        from identity.utils.account_risk import scan_account_risks

        settings.SECURITY_SUPERUSER_MAX_COUNT = 0
        scan_account_risks()
        assert _risk_of(superuser, AccountRisk.RiskType.SUPERUSER_NO_MFA) is not None
        # 绑定 OTP → 管理员未绑 MFA 风险消失
        superuser.otp_secret_key = "JBSWY3DPEHPK3PXP"
        superuser.mfa_level = UserInfo.MFALevelChoices.ENABLED
        superuser.save(update_fields=["otp_secret_key", "mfa_level"])
        scan_account_risks()
        risk = _risk_of(superuser, AccountRisk.RiskType.SUPERUSER_NO_MFA)
        assert risk.status == AccountRisk.Status.RESOLVED

    def test_ignored_risk_kept_by_next_scan(self, superuser, auth_client):
        from identity.utils.account_risk import scan_account_risks

        scan_account_risks()
        risk = _risk_of(superuser, AccountRisk.RiskType.SUPERUSER_NO_MFA)
        resp = auth_client.post(_handle_url(risk.pk), {"action": "ignore"}, format="json")
        assert resp.data["code"] == 1000, resp.data
        risk.refresh_from_db()
        assert risk.status == AccountRisk.Status.IGNORED
        assert risk.handled_by_id == superuser.pk
        assert risk.handled_at is not None
        scan_account_risks()
        risk.refresh_from_db()
        # 豁免不被打扰（巡检不翻回 PENDING）
        assert risk.status == AccountRisk.Status.IGNORED

    def test_unsupported_handle_action(self, superuser, auth_client):
        from identity.utils.account_risk import scan_account_risks

        scan_account_risks()
        risk = _risk_of(superuser, AccountRisk.RiskType.SUPERUSER_NO_MFA)
        resp = auth_client.post(_handle_url(risk.pk), {"action": "unknown"}, format="json")
        assert resp.data["code"] == 1001


class TestAccountRiskDispose:
    def test_force_change_password_then_login_flag(self, superuser, auth_client, settings):
        from identity.utils.account_risk import scan_account_risks
        from settings.services import record_password_hash

        scan_account_risks()
        risk = _risk_of(superuser, AccountRisk.RiskType.SUPERUSER_NO_MFA)
        resp = auth_client.post(_handle_url(risk.pk), {"action": "force_change_password"}, format="json")
        assert resp.data["code"] == 1000, resp.data
        superuser.refresh_from_db()
        assert superuser.must_change_password is True
        # 改密（任意链路都经 record_password_hash）清除标记
        record_password_hash(superuser, "pbkdf2_sha256$fake")
        superuser.refresh_from_db()
        assert superuser.must_change_password is False

    def test_userinfo_exposes_must_change_password(self, auth_client, superuser):
        """引导改密：强制改密标记随 userinfo 下发（刷新页面后仍可引导）"""
        superuser.must_change_password = True
        superuser.save(update_fields=["must_change_password"])
        resp = auth_client.get("/api/identity/userinfo")
        assert resp.data["code"] == 1000, resp.data
        assert resp.data["data"]["must_change_password"] is True

    def test_disable_user_action(self, normal_user, superuser, auth_client):
        from identity.utils.account_risk import scan_account_risks

        scan_account_risks()
        risk = AccountRisk.objects.create(
            user=normal_user,
            user_display=normal_user.nickname,
            risk_type=AccountRisk.RiskType.LOGIN_STALE,
            level=AccountRisk.Level.LOW,
        )
        resp = auth_client.post(_handle_url(risk.pk), {"action": "disable"}, format="json")
        assert resp.data["code"] == 1000, resp.data
        normal_user.refresh_from_db()
        assert normal_user.is_active is False

    def test_batch_handle_returns_detail(self, superuser, normal_user, auth_client):
        from identity.utils.account_risk import scan_account_risks

        scan_account_risks()
        risks = list(AccountRisk.objects.filter(status=AccountRisk.Status.PENDING)[:2])
        resp = auth_client.post(
            "/api/identity/account-risks/batch-handle",
            {"pks": [str(risk.pk) for risk in risks], "action": "notify"},
            format="json",
        )
        assert resp.data["code"] == 1000, resp.data
        assert len(resp.data["data"]["success"]) == len(risks)

    def test_scan_and_stats_endpoints(self, auth_client, superuser):
        resp = auth_client.post(SCAN_URL, format="json")
        assert resp.data["code"] == 1000, resp.data
        task_id = resp.data["data"]["task_id"]
        status = auth_client.get(f"{SCAN_URL}-status", {"task_id": task_id})
        assert status.data["code"] == 1000, status.data
        assert status.data["data"]["status"] == "SUCCESS"
        assert status.data["data"]["progress"] == 100
        assert status.data["data"]["result"]["total"] >= 1
        resp = auth_client.get(STATS_URL)
        assert resp.data["code"] == 1000, resp.data
        assert resp.data["data"]["pending"] >= 1
        assert "ignore" in resp.data["data"]["actions"]

    def test_list_endpoint_filters(self, auth_client, superuser):
        from identity.utils.account_risk import scan_account_risks

        scan_account_risks()
        resp = auth_client.get(LIST_URL, {"risk_type": "superuser_no_mfa"})
        assert resp.data["code"] == 1000, resp.data
        assert resp.data["data"]["total"] >= 1


class TestScanTaskOwnership:
    """scan-status 只允许任务发起人与超管查看；他人 task_id 与不存在同口径 404。"""

    SCAN_STATUS_URL = "/api/identity/account-risks/scan-status"

    def test_other_user_gets_404(self, api_client, normal_user, menu_factory, role):
        from django.core.cache import cache as django_cache

        from identity.models import UserInfo
        from identity.utils.account_risk_scan import dispatch_account_risk_scan

        other = UserInfo.objects.create_user(username="scan_other", password="Test@123456")
        other.roles.add(role)
        execution = dispatch_account_risk_scan(normal_user)
        role.menu.add(menu_factory("scan-status:get", path="api/identity/account-risks/scan-status$", method="GET"))
        django_cache.clear()

        api_client.force_authenticate(user=other)
        resp = api_client.get(self.SCAN_STATUS_URL, {"task_id": str(execution.pk)})
        assert resp.status_code == 404
        assert "detail" in resp.data

    def test_owner_and_superuser_can_read(self, api_client, normal_user, menu_factory, role, superuser):
        from django.core.cache import cache as django_cache

        from identity.utils.account_risk_scan import dispatch_account_risk_scan

        execution = dispatch_account_risk_scan(normal_user)
        role.menu.add(menu_factory("scan-status:get", path="api/identity/account-risks/scan-status$", method="GET"))
        django_cache.clear()

        api_client.force_authenticate(user=normal_user)
        owned = api_client.get(self.SCAN_STATUS_URL, {"task_id": str(execution.pk)})
        assert owned.data["code"] == 1000, owned.data

        api_client.force_authenticate(user=superuser)
        admin = api_client.get(self.SCAN_STATUS_URL, {"task_id": str(execution.pk)})
        assert admin.data["code"] == 1000, admin.data

    def test_unknown_task_also_404(self, auth_client):
        resp = auth_client.get(self.SCAN_STATUS_URL, {"task_id": "00000000-0000-0000-0000-000000000000"})
        assert resp.status_code == 404


class TestGlobalRiskUniqueness:
    """全局风险（user 为空）每类只允许一行：NULL 不参与普通唯一约束，由条件唯一约束兜底。"""

    def test_global_risk_type_rejects_duplicate(self):
        from django.db import IntegrityError, transaction

        AccountRisk.objects.create(
            user=None,
            risk_type=AccountRisk.RiskType.SUPERUSER_COUNT,
            user_display="Global",
        )
        with pytest.raises(IntegrityError), transaction.atomic():
            AccountRisk.objects.create(
                user=None,
                risk_type=AccountRisk.RiskType.SUPERUSER_COUNT,
                user_display="Global",
            )


class TestScanLockOwnership:
    """巡检锁带令牌：旧任务结束只释放自己持有的锁，不误删新一轮的锁。"""

    @staticmethod
    def _run_task(monkeypatch, token):
        import uuid

        from identity import tasks

        monkeypatch.setattr("identity.utils.account_risk.scan_account_risks", lambda **kwargs: {"created": 0})
        tasks.scan_account_risks_task.apply(
            kwargs={"operator_pk": None, "lock_token": token},
            task_id=str(uuid.uuid4()),
        )

    def test_stale_task_keeps_new_run_lock(self, monkeypatch):
        from django.core.cache import cache

        from identity.utils.account_risk_scan import SCAN_LOCK_KEY

        cache.set(SCAN_LOCK_KEY, "new-run-token", 60)
        self._run_task(monkeypatch, "old-run-token")
        assert cache.get(SCAN_LOCK_KEY) == "new-run-token"

    def test_owner_task_releases_own_lock(self, monkeypatch):
        from django.core.cache import cache

        from identity.utils.account_risk_scan import SCAN_LOCK_KEY

        cache.set(SCAN_LOCK_KEY, "same-token", 60)
        self._run_task(monkeypatch, "same-token")
        assert cache.get(SCAN_LOCK_KEY) is None
