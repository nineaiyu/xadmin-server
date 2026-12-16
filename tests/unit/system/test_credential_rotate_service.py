# -*- coding: utf-8 -*-
"""凭据轮换服务层：批量轮换的事务性 / 首次签发密钥的并发安全。

两条边界都只在「多行 / 并发」场景暴露，接口级用例覆盖不到：
- 模型字段级轮换是逐行改密，中途失败不能留下半轮换状态（对端验签会全量失败）；
- 设置页首次签发走「先查后建」时，两请求并发会撞 key 唯一约束变成 500。
"""

import pytest

from system.models import SystemConfig

pytestmark = pytest.mark.django_db


class TestRotateModelFieldAtomicity:
    @staticmethod
    def _make_subscription(secret):
        from open_platform.services.webhook import encrypt_secret

        from task.services import WebhookSubscription

        return WebhookSubscription.objects.create(
            name=f"sub-{secret}", url="https://example.com/hook", secret=encrypt_secret(secret), events=[]
        )

    def test_partial_failure_rolls_back_all_rows(self, monkeypatch):
        """第二行保存失败时，第一行的新密钥也必须回滚（否则留下半轮换状态）。"""
        from system.services.credential_rotate import rotate_model_field
        from task.services import WebhookSubscription

        self._make_subscription("first-secret")
        self._make_subscription("second-secret")
        before = dict(WebhookSubscription.objects.values_list("name", "secret"))

        original_save = WebhookSubscription.save
        calls = {"count": 0}

        def failing_save(instance, *args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError("boom")
            return original_save(instance, *args, **kwargs)

        monkeypatch.setattr(WebhookSubscription, "save", failing_save)
        with pytest.raises(RuntimeError):
            rotate_model_field("WebhookSubscription.secret")

        assert calls["count"] == 2  # 确认确实走到了第二行（不是提前返回）
        assert dict(WebhookSubscription.objects.values_list("name", "secret")) == before


class TestDisabledSystemConfig:
    """停用行按「未配置」处理：运行期读值只认 is_active=True，停用即回退默认值。"""

    @staticmethod
    def _row(name="SCIM_TOKEN"):
        from system.services.credential import credential_overview

        return next(item for item in credential_overview()["system_configs"] if item["name"] == name)

    def test_disabled_row_is_reported_as_not_configured(self):
        SystemConfig.objects.update_or_create(key="SCIM_TOKEN", defaults={"value": "plain-token", "is_active": False})

        row = self._row()

        assert row["configured"] is False
        assert row["status"] == "empty"
        assert row["masked"] == ""
        assert row["rotate_overdue"] is False

    def test_rotate_skips_disabled_row_without_fake_audit(self):
        from audit.services import OperationLog
        from system.services.credential import AUDIT_MODULE
        from system.services.credential_rotate import regenerate_system_config

        SystemConfig.objects.update_or_create(key="SCIM_TOKEN", defaults={"value": "plain-token", "is_active": False})

        result = regenerate_system_config("SCIM_TOKEN")

        assert result["ok"] is False and result["action"] == "skip"
        assert SystemConfig.objects.get(key="SCIM_TOKEN").value == "plain-token"
        # 没有实际生效的轮换就不能留 rotate 审计（总览的「上次轮换时间」会凭空刷新）
        assert not OperationLog.objects.filter(module=AUDIT_MODULE).exists()

    def test_issue_activates_row_so_new_secret_takes_effect(self):
        """首次签发必须让新密钥立即生效：只换值不激活，接口返回明文而运行期仍读默认值。"""

        from system.services.credential_rotate import issue_system_config_secret

        SystemConfig.objects.update_or_create(key="SCIM_TOKEN", defaults={"value": "old-token", "is_active": False})

        result = issue_system_config_secret("SCIM_TOKEN")

        assert result["ok"] is True and result["value"]
        row = SystemConfig.objects.get(key="SCIM_TOKEN")
        assert row.is_active is True
        assert self._row()["configured"] is True


class TestRotateModelFieldAudit:
    def test_skip_when_nothing_configured_writes_no_rotate_audit(self):
        """没有已配置行时不得记成一次轮换：总览的「上次轮换时间」会凭空刷新。"""
        from audit.services import OperationLog
        from system.services.credential import AUDIT_MODULE, _last_rotated_times, credential_overview
        from system.services.credential_rotate import rotate_model_field
        from task.services import WebhookSubscription

        assert not WebhookSubscription.objects.exists()

        result = rotate_model_field("WebhookSubscription.secret")

        assert result["ok"] is True and result["action"] == "skip"
        assert not OperationLog.objects.filter(module=AUDIT_MODULE).exists()
        assert _last_rotated_times(["WebhookSubscription.secret"]) == {"WebhookSubscription.secret": None}
        row = next(
            item for item in credential_overview()["model_fields"] if item["name"] == "WebhookSubscription.secret"
        )
        assert row["last_rotated"] == "" and row["rotate_overdue"] is False


class TestIssueSystemConfigSecretConcurrency:
    def test_stale_read_reuses_existing_row(self, monkeypatch):
        """先读「行不存在」已过期（并发请求刚创建）时不得再 create：命中已有行即更新值。"""
        from django.db.models import QuerySet

        from system.services.credential_rotate import issue_system_config_secret

        SystemConfig.objects.update_or_create(key="SCIM_TOKEN", defaults={"value": "v1"})
        original_first = QuerySet.first

        def stale_first(self):
            if self.model is SystemConfig:
                return None
            return original_first(self)

        monkeypatch.setattr(QuerySet, "first", stale_first)
        result = issue_system_config_secret("SCIM_TOKEN")

        assert result["ok"] is True
        assert result["value"]
        rows = SystemConfig.objects.filter(key="SCIM_TOKEN")
        assert rows.count() == 1
        assert rows.get().value.startswith("v3:")
