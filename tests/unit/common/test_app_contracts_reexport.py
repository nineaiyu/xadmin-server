# -*- coding: utf-8 -*-
"""各业务 app 契约面再导出守护：声明可解析、对象同源恒等、跨 app 依赖为零。"""

import ast
import importlib.util
from importlib import import_module
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"

CONTRACT_APPS = (
    "ai",
    "approval",
    "audit",
    "dataset",
    "devtools",
    "file",
    "identity",
    "message",
    "mfa",
    "notifications",
    "open_platform",
    "settings",
    "system",
    "task",
)


def _load_gate():
    spec = importlib.util.spec_from_file_location(
        "package_dependency_gate_repo", SCRIPTS / "check_package_dependencies.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("app", CONTRACT_APPS)
def test_contract_exports_resolve_and_round_trip_identity(app: str):
    """契约 ``__all__`` 全部可解析；惰性导出与提供方对象 ``is`` 恒等。"""
    contracts = import_module(f"{app}.contracts")
    names = list(getattr(contracts, "__all__", []))
    assert names, f"{app}.contracts 必须声明 __all__"

    lazy_exports = dict(getattr(contracts, "_LAZY_EXPORTS", {}))
    lazy_modules = dict(getattr(contracts, "_LAZY_MODULES", {}))

    for name in names:
        value = getattr(contracts, name)
        if name in lazy_exports:
            provider = import_module(lazy_exports[name])
            assert value is getattr(provider, name), f"{app}.contracts.{name} 与提供方不是同一对象"
        if name in lazy_modules:
            assert value is import_module(lazy_modules[name]), f"{app}.contracts.{name} 未返回源子模块"


def test_new_exports_present_for_cross_app_closure():
    """本次收口新增的契约导出均在对应 app 契约面可见（防误删导致消费者回退）。"""
    expected = {
        "ai": {"ActionSpec", "api_action", "api_action_specs", "tracked_chat"},
        "approval": {"apply_definition", "approve_task", "reject_task", "user_display", "visible_instances_for"},
        "audit": {"LoginLogSerializer", "OperationLog", "UserLoginLog", "auto_clean_operation_log", "record"},
        "dataset": {"validate_submission_data", "visible_dataset_queryset"},
        "devtools": {"ai_draft", "gui"},
        "file": {"UploadFile", "ensure_image_cache", "storage_migrate", "store_upload_file"},
        "identity": {
            "UserInfo",
            "ApiApplication",
            "PersonalAccessToken",
            "apply_grant_fields",
            "apply_grant_row_scope",
            "get_active_superuser_queryset",
            "get_users_by_role_codes",
            "grant_options_for_user",
            "publish_api_quota_warning",
            "scope_options_for_user",
            "validate_providers",
        },
        "message": {"get_online_info", "get_online_users_layers", "send_logout_msg"},
        "mfa": {"check_user_mfa_code", "generate_login_mfa_token", "is_login_mfa_required"},
        "notifications": {"BACKEND", "SystemMessage", "UserMessage", "register_message"},
        "open_platform": {
            "CLIENT_SECRET_PREFIX",
            "EVENT_CATALOG",
            "application_token_expires_at",
            "apply_grant_fields",
            "apply_grant_row_scope",
            "build_client_credentials",
            "consume_authorize_code",
            "dispatch_deliveries",
            "emit_webhook_event",
            "issue_application_token",
            "publish_api_quota_warning",
            "send_test_callback",
            "validate_authorize_request",
        },
        "settings": {"BaseSettingViewSet", "LoginBlockUtil", "MFABlockUtils", "Setting", "record_password_hash"},
        "system": {"Menu", "TaggedObjectSerializerMixin", "fill_field_permissions", "get_dict_items"},
        "task": {
            "emit_webhook_event",
            "deliver_webhook",
            "ensure_tasks_registered",
            "ExportRecord",
            "update_progress",
            "MAX_ATTEMPTS",
            "build_payload",
            "dispatch_deliveries",
            "event_catalog_payload",
            "get_event_label",
            "send_test_delivery",
            "validate_events",
        },
    }
    for app, names in expected.items():
        contracts = import_module(f"{app}.contracts")
        missing = names - set(contracts.__all__)
        assert missing == set(), f"{app}.contracts 缺少导出：{sorted(missing)}"


def test_repo_has_no_cross_app_service_top_level_import():
    """扫描面零跨 app 顶层 services/utils/sdk import。"""
    assert _load_gate().scan() == {}


def test_legacy_open_platform_shims_removed():
    """旧 shim 已清理：开放平台能力只经 open_platform.contracts / open_platform.services 导入。"""
    legacy_modules = (
        "identity.services.open_platform",
        "identity.services.open_oauth",
        "identity.services.token_issue",
        "task.utils.webhook",
        "identity.views.open",
        "task.services.webhook",
    )
    for module in legacy_modules:
        with pytest.raises(ModuleNotFoundError):
            import_module(module)


def test_split_source_packages_consume_core_models_via_contracts():
    """新拆出的源码插件包只能经核心契约面消费核心模型，不直接依赖核心 models 模块。"""
    core_apps = ("identity", "system", "audit", "settings", "file", "task", "notifications")
    packages = ("xadmin-ldap", "xadmin-ops", "xadmin-datamask")
    offenders: list[str] = []
    for package in packages:
        root = REPO_ROOT / "packages" / package
        for path in sorted(root.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom) or node.level or not node.module:
                    continue
                if any(node.module.startswith(f"{app}.models") for app in core_apps):
                    offenders.append(f"{path.relative_to(REPO_ROOT).as_posix()}:{node.lineno} {node.module}")
    assert offenders == []


def test_repo_has_no_cross_app_service_import_at_any_level():
    """业务源码（含函数内惰性 import）一律经 ``<app>.contracts`` 消费跨域能力。"""
    gate = _load_gate()
    dirs = gate.discover_app_dirs()
    apps = set(dirs)
    offenders: list[str] = []
    for app in sorted(apps):
        for path in sorted(dirs[app].rglob("*.py")):
            rel_parts = path.relative_to(REPO_ROOT).parts
            if set(rel_parts) & gate.EXCLUDED_SEGMENTS:
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom) or node.level or not node.module:
                    continue
                if gate._target_module(node.module, app, apps) is not None:
                    offenders.append(f"{path.relative_to(REPO_ROOT).as_posix()}:{node.lineno} {node.module}")
    assert offenders == []
