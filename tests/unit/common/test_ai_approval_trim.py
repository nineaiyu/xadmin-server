# -*- coding: utf-8 -*-
"""AI / 审批官方包可摘除后的运行期降级守护。

覆盖摘除态语义：
- 摘 ``ai``：动作声明空映射、各应用声明文件不触达 AI 契约、标签权限回落内核、
  代码生成 AI 草案 / 体检 / 升级归集按能力不可用跳过；
- 摘 ``approval``：审批拦截空实现放行、文件访问 / 账号风险显示名回落内核、
  通知订阅注册跳过审批、标签审批可见域空集、全局搜索跳过审批源且模块不级联停用、
  前缀平移跳过审批规则；
- 默认不摘除时行为与既有口径一致。
"""

import importlib
import io
from types import SimpleNamespace

import pytest
from django.core.exceptions import ValidationError as DjangoValidationError
from django.test import override_settings

import common.contracts as contracts

pytestmark = pytest.mark.django_db

AI_DECLARATION_MODULES = (
    "audit.ai_declarations",
    "file.ai_declarations",
    "identity.ai_declarations",
    "notifications.ai_declarations",
    "settings.ai_declarations",
    "system.ai_declarations",
    "task.ai_declarations",
)


def _reset_contract_cache() -> None:
    for name in list(contracts._CONTRACT_OVERRIDES):
        contracts.unregister_contract(name)
    for name in contracts._CONTRACT_PROVIDERS:
        contracts.__dict__.pop(name, None)


@pytest.fixture(autouse=True)
def _isolated_contracts():
    _reset_contract_cache()
    yield
    _reset_contract_cache()


@pytest.fixture(autouse=True)
def _reset_modules():
    from common.core.modules import reset_module_state

    reset_module_state()
    yield
    reset_module_state()


class TestAiDetached:
    def test_action_specs_resolve_to_empty_mapping(self):
        with override_settings(PACKAGE_DISABLE=["ai"]):
            specs = contracts.API_ACTION_SPECS
        assert specs == {}

    @pytest.mark.parametrize("module_name", AI_DECLARATION_MODULES)
    def test_declaration_modules_are_empty_without_ai(self, module_name):
        module = importlib.import_module(module_name)
        try:
            with override_settings(PACKAGE_DISABLE=["ai"]):
                reloaded = importlib.reload(module)
                assert reloaded.AI_ACTIONS == {}
        finally:
            importlib.reload(module)

    def test_tag_permission_falls_back_to_kernel_check(self, superuser, normal_user):
        from identity.models import UserInfo
        from identity.models.department import DeptInfo
        from system.services.tags import ensure_tag_permission

        with override_settings(PACKAGE_DISABLE=["ai"]):
            ensure_tag_permission(superuser, UserInfo, str(superuser.pk))
            with pytest.raises(DjangoValidationError):
                ensure_tag_permission(superuser, DeptInfo, "1")
            with pytest.raises(DjangoValidationError):
                ensure_tag_permission(normal_user, UserInfo, str(normal_user.pk))

    def test_codegen_draft_reports_capability_unavailable(self, monkeypatch: pytest.MonkeyPatch):
        from devtools.services.codegen import ai_draft
        from devtools.services.codegen.fields import CodegenError

        monkeypatch.setattr(ai_draft, "draft_enabled", lambda: True)
        with override_settings(PACKAGE_DISABLE=["ai"]):
            with pytest.raises(CodegenError) as exc_info:
                ai_draft.generate_ai_draft(None, "demo.Book", "书籍页")
        message = str(exc_info.value)
        assert "AI capability is unavailable" in message or "AI 能力不可用" in message

    def test_doctor_skips_ai_declarations_check(self):
        from system.management.commands.doctor import Command

        command = Command()
        command.stdout = io.StringIO()
        command._passed = command._warnings = command._failures = 0
        with override_settings(PACKAGE_DISABLE=["ai"]):
            command._check_ai_declarations()
        assert "AI 动作声明" in command.stdout.getvalue()
        assert "AI 包已摘除" in command.stdout.getvalue()
        assert command._passed == 1 and command._failures == 0

    def test_post_upgrade_skips_legacy_backfill(self):
        from system.management.commands.post_upgrade import Command

        command = Command()
        command.stdout = io.StringIO()
        with override_settings(PACKAGE_DISABLE=["ai"]):
            command._backfill_legacy_conversations()
        assert "AI 包已摘除" in command.stdout.getvalue()


class TestApprovalDetached:
    def test_approval_required_runs_view_directly(self):
        from common.core.approval import ApprovalRequired

        calls: list[str] = []

        class _View:
            @ApprovalRequired()
            def destroy(self, request: object, *args: object, **kwargs: object) -> str:
                calls.append(getattr(request, "path", ""))
                return "destroyed"

        request = SimpleNamespace(path="/api/identity/user/1/", method="DELETE", headers={}, query_params={})
        with override_settings(PACKAGE_DISABLE=["approval"], APPROVAL_REQUIRED_PATHS=["^/api/identity/user/.*"]):
            assert contracts.process_approval(_View(), request) is None
            assert _View().destroy(request) == "destroyed"
        assert calls == ["/api/identity/user/1/"]

    def test_file_access_log_falls_back_to_kernel_display_name(self, superuser):
        from file.models import FileAccessLog
        from file.utils.file_audit import log_file_access

        FileAccessLog.objects.filter(filename="trim-audit.txt").delete()
        with override_settings(PACKAGE_DISABLE=["approval"]):
            log_file_access(user=superuser, action=FileAccessLog.Action.UPLOAD, filename="trim-audit.txt")
        row = FileAccessLog.objects.get(filename="trim-audit.txt")
        assert row.user_id == superuser.pk
        assert row.user_display == (superuser.nickname or superuser.username)

    def test_account_risk_display_name_falls_back(self, superuser):
        from django.utils import timezone

        from identity.models import AccountRisk
        from identity.utils.account_risk import _classify_risk_rows

        superuser.nickname = "风险巡检昵称"
        current = {
            (superuser.pk, AccountRisk.RiskType.SUPERUSER_NO_MFA): {
                "user": superuser,
                "level": AccountRisk.Level.HIGH,
                "detail": {},
            }
        }
        with override_settings(PACKAGE_DISABLE=["approval"]):
            to_create, _refreshed, _revived = _classify_risk_rows(current, {}, timezone.now())
        assert to_create[0].user_display == "风险巡检昵称"

    def test_signal_handlers_skip_approval_notifications(self):
        from notifications.signal_handlers import create_system_messages

        with override_settings(PACKAGE_DISABLE=["approval"]):
            create_system_messages(None)

    def test_tag_approval_resource_visible_scope_is_empty(self, superuser):
        from approval.models import ApprovalInstance
        from system.services.tags import _approval_instance_queryset

        with override_settings(PACKAGE_DISABLE=["approval"]):
            queryset = _approval_instance_queryset(ApprovalInstance, superuser)
        assert queryset.query.is_empty()

    def test_global_search_skips_approval_sources(self, superuser):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from system.models import Tag
        from system.search import run_global_search

        Tag.objects.filter(name="trim-search-token").delete()
        Tag.objects.create(name="trim-search-token")
        with override_settings(PACKAGE_DISABLE=["approval"]):
            with CaptureQueriesContext(connection) as captured:
                groups = run_global_search(superuser, "trim-search-token")
        assert any(group["key"] == "tag" for group in groups)
        assert not {group["key"] for group in groups} & {"approval", "leave"}
        sql = " ".join(item["sql"].lower() for item in captured.captured_queries)
        assert "approval_approvalrequest" not in sql
        assert "approval_leave" not in sql

    def test_search_module_is_not_cascaded_off(self):
        from common.core.modules import resolve_modules

        with override_settings(PACKAGE_DISABLE=["approval"]):
            resolution = resolve_modules()
        assert "search" in resolution.enabled
        assert "search" not in resolution.cascaded
        assert "approval" in resolution.package_disabled
        assert "approval_flow" in resolution.package_disabled
        assert "ai" in resolution.cascaded
        assert "dform" in resolution.cascaded

    def test_migrate_api_prefixes_skips_approval_rules(self):
        from django.core.management import call_command

        output = io.StringIO()
        with override_settings(PACKAGE_DISABLE=["approval"]):
            call_command("migrate_api_prefixes", "--apply", stdout=output)
        assert "API 前缀平移完成" in output.getvalue()


class TestDefaultAssembly:
    def test_default_keeps_ai_and_approval_modules_enabled(self):
        from common.core.modules import resolve_modules
        from system.search import SEARCH_PROVIDERS

        with override_settings(PACKAGE_DISABLE=[]):
            resolution = resolve_modules()
        assert {"ai", "approval", "approval_flow", "search"} <= resolution.enabled
        assert resolution.package_disabled == frozenset()
        assert {"approval", "leave"} <= {provider.key for provider in SEARCH_PROVIDERS}
