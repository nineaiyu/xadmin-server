# -*- coding: utf-8 -*-
"""open_platform 可摘除装配守护：路由守卫、内核身份能力与模块注册表摘除态。

开放平台包改为 ``backend.assembly="optional"`` 后，``PACKAGE_DISABLE=["open_platform"]``
必须满足：identity / task 路由不再挂载开放平台端点（其余路由完好）；个人访问令牌签发归属
内核、不依赖开放平台契约；模块注册表把 ``open_platform`` / ``webhook`` 模块恒置停用并隐藏
其遗留菜单与权限点。
"""

import ast
from importlib import import_module, reload
from pathlib import Path
from typing import Any

import pytest
from django.test import override_settings
from django.urls import clear_url_caches

from common import contracts
from common.core.auth import PAT_TOKEN_PREFIX, hash_pat_token, new_token_secret
from common.core.modules import (
    MENU_TYPE_DIRECTORY,
    MENU_TYPE_MENU,
    MENU_TYPE_PERMISSION,
    compute_hidden_menu_pks,
    modules_report,
    reset_module_state,
    resolve_modules,
)

OPEN_PLATFORM_IDENTITY_NAMES = frozenset(
    {
        "api_application-list",
        "api_application-detail",
        "my_authorized_application-list",
        "authorized_application-list",
    }
)
OPEN_PLATFORM_TASK_NAMES = frozenset(
    {
        "webhook-subscription-list",
        "webhook-subscription-detail",
        "webhook-delivery-list",
        "webhook-delivery-detail",
    }
)
TASK_SERVICE_WEBHOOK_EXPORTS = ("emit_webhook_event", "deliver_webhook", "EVENT_CATALOG")


def _leaf_entries(patterns: Any) -> list[tuple[Any, str]]:
    """展开 URLConf 叶子：返回 ``[(name, route), ...]``。"""

    entries: list[tuple[Any, str]] = []
    for pattern in patterns:
        nested = getattr(pattern, "url_patterns", None)
        if nested is not None:
            entries.extend(_leaf_entries(nested))
        else:
            entries.append((getattr(pattern, "name", None), str(pattern.pattern)))
    return entries


def _reload_url_modules() -> tuple[Any, Any]:
    """按当前 ``PACKAGE_DISABLE`` 重新装载 identity / task 路由并清理解析缓存。"""

    identity_urls = reload(import_module("identity.urls"))
    task_urls = reload(import_module("task.urls"))
    clear_url_caches()
    return identity_urls, task_urls


@pytest.fixture
def restore_url_modules():
    """用例结束按当前生效配置恢复路由模块与 resolver 缓存。"""

    yield
    _reload_url_modules()


class TestUrlGuards:
    def test_detached_package_routes_are_absent_and_restore(self, restore_url_modules):
        with override_settings(PACKAGE_DISABLE=["open_platform"]):
            identity_urls, task_urls = _reload_url_modules()
            identity_entries = _leaf_entries(identity_urls.urlpatterns)
            task_entries = _leaf_entries(task_urls.urlpatterns)

            assert not OPEN_PLATFORM_IDENTITY_NAMES & {name for name, _route in identity_entries}
            assert not any(route in ("open/token", "open/oauth/authorize") for _name, route in identity_entries)
            assert not OPEN_PLATFORM_TASK_NAMES & {name for name, _route in task_entries}
            assert not any(route.startswith("^webhooks/") for _name, route in task_entries)

            # 其余路由保持挂载
            identity_names = {name for name, _route in identity_entries}
            assert {"personal_access_token-list", "user-list", "role-list"} <= identity_names
            task_names = {name for name, _route in task_entries}
            assert {"periodic_task-list", "export_record-list", "task_center-list"} <= task_names

        identity_urls, task_urls = _reload_url_modules()
        assert OPEN_PLATFORM_IDENTITY_NAMES <= {name for name, _route in _leaf_entries(identity_urls.urlpatterns)}
        assert OPEN_PLATFORM_TASK_NAMES <= {name for name, _route in _leaf_entries(task_urls.urlpatterns)}


class TestKernelTokenSecret:
    def test_new_token_secret_lives_in_kernel_and_contract_is_identity(self):
        from open_platform import contracts as open_platform_contracts
        from open_platform.services import token_issue

        assert open_platform_contracts.new_token_secret is new_token_secret
        assert token_issue.new_token_secret is new_token_secret
        assert token_issue.PAT_TOKEN_PREFIX is PAT_TOKEN_PREFIX

    def test_new_token_secret_generates_prefix_hash_and_display_prefix(self):
        raw, digest, display = new_token_secret()
        assert raw.startswith(f"{PAT_TOKEN_PREFIX}_")
        assert digest == hash_pat_token(raw)
        assert display == raw[:12]

        raw_custom, digest_custom, display_custom = new_token_secret("custom")
        assert raw_custom.startswith("custom_")
        assert digest_custom == hash_pat_token(raw_custom)
        assert display_custom == raw_custom[:12]

    def test_pat_serializer_does_not_import_open_platform(self):
        from identity.serializers import token as token_serializer

        tree = ast.parse(Path(token_serializer.__file__).read_text(encoding="utf-8"))
        imported_modules = {
            node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module is not None
        }
        assert not any(module == "open_platform" or module.startswith("open_platform.") for module in imported_modules)


class TestTaskServicesWhenDetached:
    def test_webhook_reexports_avoid_detached_package(self):
        from task import services as task_services

        for name in (*TASK_SERVICE_WEBHOOK_EXPORTS, *OPEN_PLATFORM_TASK_NAMES):
            task_services.__dict__.pop(name, None)
        contracts.__dict__.pop("emit_webhook_event", None)
        try:
            with override_settings(PACKAGE_DISABLE=["open_platform"]):
                emit = task_services.emit_webhook_event
                assert emit.__module__ == contracts.__name__
                assert emit("user.login_failed", {}) is None
                for name in ("deliver_webhook", "EVENT_CATALOG"):
                    with pytest.raises(AttributeError, match="open_platform"):
                        _ = getattr(task_services, name)
        finally:
            for name in (*TASK_SERVICE_WEBHOOK_EXPORTS, *OPEN_PLATFORM_TASK_NAMES):
                task_services.__dict__.pop(name, None)
            contracts.__dict__.pop("emit_webhook_event", None)


@pytest.mark.django_db
class TestModuleRegistryWhenDetached:
    def test_detached_modules_are_flagged_and_menus_hidden(self, settings):
        settings.PACKAGE_DISABLE = ["open_platform"]
        reset_module_state()
        try:
            resolution = resolve_modules()
            assert {"open_platform", "webhook"} <= resolution.package_disabled
            assert not {"open_platform", "webhook"} & resolution.enabled

            rows = {row["id"]: row for row in modules_report(resolution)}
            for module_id in ("open_platform", "webhook"):
                assert rows[module_id]["package_disabled"] is True
                assert rows[module_id]["enabled"] is False
            assert rows["core_auth"]["package_disabled"] is False
            assert rows["core_auth"]["enabled"] is True

            menu_rows = [
                (1, None, MENU_TYPE_DIRECTORY, "system", "/system"),
                (2, 1, MENU_TYPE_MENU, "IntegrationApiApp", "/integration/api-app/index"),
                (3, 2, MENU_TYPE_PERMISSION, "list:ApiApp", "api/identity/api-applications$"),
                (4, 1, MENU_TYPE_MENU, "WebhookSubscription", "/integration/subscription/index"),
                (5, 4, MENU_TYPE_PERMISSION, "list:WebhookSubscription", "api/task/webhooks/subscriptions$"),
                (6, 1, MENU_TYPE_MENU, "SystemUser", "/system/user/index"),
                (7, 6, MENU_TYPE_PERMISSION, "list:SystemUser", "api/identity/user$"),
            ]
            hidden = compute_hidden_menu_pks(menu_rows)
            assert {2, 3, 4, 5} <= hidden
            assert not {1, 6, 7} & hidden
        finally:
            reset_module_state()
