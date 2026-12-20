# -*- coding: utf-8 -*-
"""功能模块注册表（可裁剪架构）单元测试。

覆盖四层裁剪语义：模块解析（预设/增删/依赖校验）、路由 404 拦截、
菜单与权限点隐藏、周期任务不注册（含历史条目清理）。
"""

import pytest
from asgiref.sync import async_to_sync
from django.core.exceptions import ImproperlyConfigured
from django.test import Client

from common.core import modules
from common.core.modules import (
    CORE,
    OPTIONAL,
    STANDARD,
    ModuleTrimWebsocketMiddleware,
    all_module_specs,
    disabled_route_patterns,
    disabled_ws_patterns,
    filter_menu_queryset,
    is_module_enabled,
    is_ws_path_trimmed,
    module_combination_signature,
    module_signature,
    modules_report,
    resolve_modules,
)
from system.models import Menu
from system.services.seeding import read_model_rows

WS_SCREEN_PK = "5eed0001-0000-0000-0000-000000000002"

pytestmark = pytest.mark.django_db


class TestModuleDeclaration:
    """清单自身的一致性守护（防止声明漂移）。"""

    def test_ids_unique(self):
        ids = [spec.id for spec in all_module_specs()]
        assert len(ids) == len(set(ids))

    def test_levels_valid(self):
        assert {spec.level for spec in all_module_specs()} <= {CORE, STANDARD, OPTIONAL}

    def test_depends_point_to_declared_modules(self):
        specs = all_module_specs()
        ids = {spec.id for spec in specs}
        for spec in specs:
            assert set(spec.depends) <= ids, spec.id

    def test_declared_menu_names_exist_in_seed(self):
        """声明的菜单 name 必须真实存在于种子中（拼错即裁剪失效）。"""
        seed_rows = read_model_rows("system.menu")
        names = {row["fields"]["name"] for row in seed_rows if row.get("model") == "system.menu"}
        # demo 示例菜单 DemoBook 由 seed_demo_book 运行期创建（不在种子 JSON，见 TestMenuFilter）
        specs = [spec for spec in all_module_specs() if spec.id != "demo"]
        missing = {name for spec in specs for name in spec.menus if name not in names}
        assert not missing, f"模块声明了不存在的菜单：{sorted(missing)}"

    def test_core_modules_cannot_be_disabled_by_construction(self):
        assert all(spec.level == CORE for spec in all_module_specs() if spec.id.startswith("core_"))


class TestModuleResolution:
    def test_default_is_full_and_nothing_disabled(self):
        resolution = resolve_modules()
        assert resolution.preset == "full"
        assert resolution.is_full
        assert not resolution.disabled
        assert disabled_route_patterns() == ()
        assert disabled_ws_patterns() == ()
        assert module_signature() == "full"

    def test_preset_standard_disables_optional_only(self, module_config):
        module_config(preset="standard")
        resolution = resolve_modules()
        assert resolution.is_full is False
        # 覆盖面含 app 侧声明（demo 等随 app 安装发现的 optional 模块）
        optional_ids = {spec.id for spec in modules.all_module_specs() if spec.level == OPTIONAL}
        assert resolution.disabled == frozenset(optional_ids)
        assert is_module_enabled("approval") is True
        assert is_module_enabled("chat") is False

    def test_standard_preset_disables_release_extras(self, module_config):
        """发行预设审计：代码生成（devtools）与官方示例（demo）默认关闭。"""
        module_config(preset="standard")
        assert is_module_enabled("devtools") is False
        assert is_module_enabled("demo") is False

    def test_preset_core_keeps_core_only(self, module_config):
        module_config(preset="core")
        resolution = resolve_modules()
        assert resolution.enabled == frozenset(spec.id for spec in all_module_specs() if spec.level == CORE)
        assert is_module_enabled("datamask") is False

    def test_explicit_enable_and_disable_override_preset(self, module_config):
        module_config(preset="core", enable=["chat"], disable=["datamask"])
        assert is_module_enabled("chat") is True
        assert is_module_enabled("datamask") is False

    def test_unknown_module_rejected(self, module_config):
        module_config(disable=["not-exist"])
        with pytest.raises(ImproperlyConfigured, match="未知模块"):
            resolve_modules()

    def test_invalid_preset_rejected(self, module_config):
        module_config(preset="tiny")
        with pytest.raises(ImproperlyConfigured, match="MODULE_PRESET"):
            resolve_modules()

    def test_core_module_cannot_be_disabled(self, module_config):
        module_config(disable=["core_rbac"])
        with pytest.raises(ImproperlyConfigured, match="内核模块不可关闭"):
            resolve_modules()

    def test_dependency_must_be_enabled(self, module_config, monkeypatch):
        from dataclasses import replace

        specs = tuple(
            replace(spec, depends=("analysis",)) if spec.id == "chat" else spec for spec in modules.all_module_specs()
        )
        # 拆分后 all_module_specs 的实现位于 registry 子模块（包级导出仅作再导出），
        # 内部解析读取 registry 命名空间，故补丁打在实现模块上
        monkeypatch.setattr("common.core.modules.registry.all_module_specs", lambda: specs)
        module_config(preset="full", disable=["analysis"])
        with pytest.raises(ImproperlyConfigured, match="模块依赖未满足"):
            resolve_modules()

    def test_module_signature_reflects_combination(self, module_config):
        module_config(preset="standard")
        first = module_signature()
        assert first.startswith("standard-")
        module_config(preset="core")
        assert module_signature() != first

    def test_module_combination_signature_matches_documented_algorithm(self, module_config):
        import hashlib

        module_config(preset="standard")
        resolution = resolve_modules()
        levels = {spec.id: spec.level for spec in all_module_specs()}
        expected = hashlib.sha256(
            "\n".join(sorted(f"{mid}:{levels[mid]}" for mid in resolution.enabled)).encode("utf-8")
        ).hexdigest()[:16]
        assert module_combination_signature() == expected
        module_config(preset="full")
        assert module_combination_signature() != expected

    def test_module_signature_vector_matches_frontend(self):
        """前后端共用测试向量：pairs -> sha256[:16]（前端 build/moduleSignature.spec.ts 同值）。"""

        from common.core.modules.signature import module_signature_from_pairs

        assert module_signature_from_pairs([("alpha", "core"), ("beta", "optional")]) == "d71042cc4365e186"

    def test_modules_report_lists_every_module(self, module_config):
        module_config(preset="standard")
        report = modules_report()
        assert len(report) == len(modules.all_module_specs())
        by_id = {item["id"]: item for item in report}
        assert by_id["chat"]["enabled"] is False
        assert by_id["core_rbac"]["enabled"] is True
        assert by_id["core_rbac"]["level"] == CORE


class TestRouteGate:
    def test_disabled_module_route_patterns_compiled(self, module_config):
        module_config(disable=["chat", "ai"])
        patterns = disabled_route_patterns()
        assert any(pattern.match("/api/chat/room") for pattern in patterns)
        assert any(pattern.match("/api/ai/profiles") for pattern in patterns)
        assert not any(pattern.match("/api/identity/user") for pattern in patterns)

    def test_middleware_blocks_disabled_module_with_404(self, module_config):
        module_config(disable=["chat"])
        response = Client().get("/api/chat/room")
        assert response.status_code == 404
        assert response.json()["code"] == 1001
        # 响应携带命中模块 id：前端据此给出「模块已停用」专用提示
        assert response.json()["module"] == "chat"

    def test_match_disabled_module_returns_id(self, module_config):
        from common.core.modules import match_disabled_module

        module_config(disable=["chat", "ai"])
        assert match_disabled_module("/api/chat/room") == "chat"
        assert match_disabled_module("/api/ai/profiles") == "ai"
        assert match_disabled_module("/api/identity/user") == ""
        assert match_disabled_module("") == ""

    def test_middleware_passes_through_other_paths(self, module_config):
        module_config(disable=["chat"])
        # 内核路径不会被模块网关拦截（未登录应为 401/403，而非模块 404）
        response = Client().get("/api/identity/user")
        assert response.status_code != 404

    def test_middleware_noop_when_nothing_disabled(self):
        response = Client().get("/api/chat/room")
        assert response.status_code != 404

    def test_oauth_server_route_gate_isolated_from_other_open_platform_paths(self, module_config):
        """停用 oauth_server 只拦 OAuth 授权/换发端点，API 应用与 open/token 仍可达。"""
        from common.core.modules import match_disabled_module

        module_config(disable=["oauth_server"])
        for path in (
            "/api/identity/open/oauth/authorize",
            "/api/identity/open/oauth/approve",
            "/api/identity/open/oauth/token",
            "/api/identity/open/oauth/revoke",
        ):
            assert match_disabled_module(path) == "oauth_server", path
        for path in ("/api/identity/api-applications", "/api/identity/open/token"):
            assert match_disabled_module(path) == "", path

        blocked = Client().get("/api/identity/open/oauth/token")
        assert blocked.status_code == 404
        assert blocked.json()["code"] == 1001
        assert blocked.json()["module"] == "oauth_server"

        for path, method in (
            ("/api/identity/api-applications", "get"),
            ("/api/identity/open/token", "post"),
        ):
            request = getattr(Client(), method)(
                path,
                data="{}" if method == "post" else None,
                content_type="application/json" if method == "post" else None,
            )
            body = request.json() if request.get("Content-Type", "").startswith("application/json") else {}
            assert body.get("module") != "oauth_server", path
            assert not (request.status_code == 404 and body.get("code") == 1001), path

    def test_open_platform_wide_route_still_covers_oauth_when_disabled_alone(self, module_config):
        """旧语义不变：只停用 open_platform 时宽路由仍覆盖 OAuth 端点。"""
        from common.core.modules import match_disabled_module

        module_config(disable=["open_platform"])
        for path in (
            "/api/identity/api-applications",
            "/api/identity/open/token",
            "/api/identity/open/oauth/token",
        ):
            assert match_disabled_module(path) == "open_platform", path

        blocked = Client().get("/api/identity/open/oauth/authorize")
        assert blocked.status_code == 404
        assert blocked.json()["code"] == 1001
        assert blocked.json()["module"] == "open_platform"

    def test_devtools_route_blocked_when_disabled(self, module_config):
        """代码生成页/方案端点随 devtools 模块停用（同为单一路由前缀）。"""
        module_config(disable=["devtools"])
        patterns = disabled_route_patterns()
        assert any(pattern.match("/api/system/codegen/models") for pattern in patterns)
        assert any(pattern.match("/api/system/codegen-plans/1") for pattern in patterns)
        assert not any(pattern.match("/api/system/dict") for pattern in patterns)


class TestWebsocketGate:
    """第六层裁剪：停用模块的 WS 通道在准入层拒绝（close 4404）。"""

    @staticmethod
    def _run_middleware(inner, path):
        sent = []

        async def send(message):
            sent.append(message)

        async def receive():  # pragma: no cover - 中间件不读取入站帧
            return {"type": "websocket.connect"}

        async_to_sync(ModuleTrimWebsocketMiddleware(inner))({"type": "websocket", "path": path}, receive, send)
        return sent

    def test_disabled_module_ws_patterns_compiled(self, module_config):
        module_config(disable=["chat", "analysis", "ops"])
        assert any(pattern.match("/ws/chat/") for pattern in disabled_ws_patterns())
        assert is_ws_path_trimmed("/ws/chat/")
        assert is_ws_path_trimmed(f"/ws/screen/{WS_SCREEN_PK}")
        assert is_ws_path_trimmed("/ws/system/monitor/")
        # 内核通道不声明 ws_routes，不受影响
        assert not is_ws_path_trimmed("/ws/message/xadmin/demo")
        assert not is_ws_path_trimmed("/ws/tasks/log/0123456789abcdef0123456789abcdef")

    def test_ws_gate_noop_when_nothing_disabled(self):
        assert disabled_ws_patterns() == ()
        assert not is_ws_path_trimmed("/ws/chat/")

    def test_disabled_channel_rejected_before_inner_app(self, module_config):
        module_config(disable=["chat"])
        inner_calls = []

        async def inner(scope, receive, send):  # pragma: no cover - 不应被调用
            inner_calls.append(scope)

        sent = self._run_middleware(inner, "/ws/chat/")
        assert sent == [{"type": "websocket.close", "code": 4404}]
        assert inner_calls == []

    def test_enabled_channel_passes_through(self, module_config):
        module_config(disable=["chat"])
        inner_calls = []

        async def inner(scope, receive, send):
            inner_calls.append(scope["path"])

        sent = self._run_middleware(inner, "/ws/system/monitor/")
        assert sent == []
        assert inner_calls == ["/ws/system/monitor/"]

    def test_http_scope_never_gated(self, module_config):
        """同一路径的 http scope 不由本中间件处理（只拦 websocket 类型）。"""

        module_config(disable=["chat"])
        inner_calls = []

        async def inner(scope, receive, send):
            inner_calls.append(scope["path"])

        async_to_sync(ModuleTrimWebsocketMiddleware(inner))(
            {"type": "http", "path": "/ws/chat/"},
            lambda: None,
            lambda message: None,
        )
        assert inner_calls == ["/ws/chat/"]


class TestMenuFilter:
    def test_full_preset_keeps_everything(self, module_config, menu_factory, normal_user, role):
        menu = menu_factory("Chat", menu_type=Menu.MenuChoices.MENU, path="/chat/index")
        role.menu.add(menu)
        queryset = filter_menu_queryset(Menu.objects.filter(is_active=True))
        assert menu in queryset

    def test_runtime_created_demo_menu_hidden_when_module_disabled(self, module_config, menu_factory):
        """demo 示例菜单由 seed_demo_book 运行期创建（不在种子 JSON）：
        停用 demo 模块后按菜单 name 在查询期过滤，子树（含运行期权限点）一并隐藏。"""
        directory = menu_factory("demo", menu_type=Menu.MenuChoices.DIRECTORY, path="/demo")
        menu = menu_factory("DemoBook", menu_type=Menu.MenuChoices.MENU, path="/demo/book/index", parent=directory)
        perm = menu_factory("list:DemoBook", path="api/demo/book$", method="GET", parent=menu)

        queryset = filter_menu_queryset(Menu.objects.filter(is_active=True))
        assert menu in queryset  # full 预设默认可见

        module_config(disable=["demo"])
        queryset = filter_menu_queryset(Menu.objects.filter(is_active=True))
        assert menu not in queryset
        assert perm not in queryset
        assert directory not in queryset  # 子树被清空的目录一并隐藏

    def test_disabled_module_subtree_hidden(self, module_config, menu_factory, normal_user, role):
        directory = menu_factory("integration", menu_type=Menu.MenuChoices.DIRECTORY, path="/integration")
        menu = menu_factory(
            "WebhookSubscription",
            menu_type=Menu.MenuChoices.MENU,
            path="/integration/subscription/index",
            parent=directory,
        )
        perm = menu_factory(
            "list:WebhookSubscription", path="api/task/webhooks/subscriptions$", method="GET", parent=menu
        )
        sibling = menu_factory(
            "IntegrationApiApp", menu_type=Menu.MenuChoices.MENU, path="/integration/api-app/index", parent=directory
        )

        module_config(disable=["webhook"])
        queryset = filter_menu_queryset(Menu.objects.filter(is_active=True))
        assert menu not in queryset
        assert perm not in queryset
        assert sibling in queryset
        # 目录下仍有未停用子菜单（open_platform），目录本体保留
        assert directory in queryset

    def test_emptied_directory_hidden(self, module_config, menu_factory, normal_user, role):
        directory = menu_factory("formCollection", menu_type=Menu.MenuChoices.DIRECTORY, path="/form-collection")
        menu_factory(
            "FormDesigner", menu_type=Menu.MenuChoices.MENU, path="/form-collection/designer/index", parent=directory
        )
        menu_factory(
            "FormMySubmission", menu_type=Menu.MenuChoices.MENU, path="/form-collection/my/index", parent=directory
        )

        module_config(disable=["dform"])
        queryset = filter_menu_queryset(Menu.objects.filter(is_active=True))
        assert directory not in queryset

    def test_empty_directory_hidden_only_when_package_disable_active(self, settings, module_config, menu_factory):
        """整包摘除后被摘包种子未装载，平台占位目录在库里没有子行：仅包级摘除时按空分组隐藏。

        普通模块级裁剪保持原口径（空目录不隐藏），`module remove --apply` 的种子幂等守护依赖该口径。
        """
        empty_dir = menu_factory("approval", menu_type=Menu.MenuChoices.DIRECTORY, path="/approval")
        visible = menu_factory("SystemUser", menu_type=Menu.MenuChoices.MENU, path="/system/user/index")

        module_config(disable=["dform"])
        assert empty_dir in filter_menu_queryset(Menu.objects.filter(is_active=True))

        settings.PACKAGE_DISABLE = ["approval", "dataset"]
        module_config()  # 重新应用配置并清派生缓存（读取当前 PACKAGE_DISABLE）
        queryset = filter_menu_queryset(Menu.objects.filter(is_active=True))
        assert empty_dir not in queryset
        assert visible in queryset

        settings.PACKAGE_DISABLE = []
        module_config()

    def test_permission_prefix_hidden_for_core_directory(self, module_config, menu_factory, normal_user, role):
        """菜单树覆盖不到的权限点（如全局搜索）按 permissions 前缀隐藏。"""
        root = menu_factory("system", menu_type=Menu.MenuChoices.DIRECTORY, path="/system")
        perm = menu_factory("retrieve:SystemGlobalSearch", path="api/system/global-search$", method="GET", parent=root)
        sibling = menu_factory("SystemUser", menu_type=Menu.MenuChoices.MENU, path="/system/user/index", parent=root)

        queryset = filter_menu_queryset(Menu.objects.filter(is_active=True))
        assert perm in queryset  # 默认全开

        module_config(disable=["search"])
        queryset = filter_menu_queryset(Menu.objects.filter(is_active=True))
        assert perm not in queryset
        assert sibling in queryset
        assert root in queryset  # 目录下仍有可见子菜单，目录保留

    def test_unrelated_permission_not_hidden(self, module_config, menu_factory):
        """路由前缀推导出的权限前缀不得误伤（如 ai 前缀不得命中 api-applications）。"""
        perm = menu_factory("list:SystemUser", path="api/identity/user$", method="GET")
        module_config(disable=["ai", "chat", "analysis", "webhook", "open_platform", "search"])
        assert perm in filter_menu_queryset(Menu.objects.filter(is_active=True))

    def test_user_menu_queryset_applies_module_filter(self, module_config, menu_factory, normal_user, role):
        from common.core.permission import get_user_menu_queryset

        menu = menu_factory("Chat", menu_type=Menu.MenuChoices.MENU, path="/chat/index")
        role.menu.add(menu)

        module_config(disable=["chat"])
        assert menu not in get_user_menu_queryset(normal_user)

    def test_menu_filter_read_failure_fails_closed_and_retries(self, module_config, menu_factory, monkeypatch):
        """菜单表读取失败 fail-closed（返回空集）且不缓存失败，下次请求重试恢复过滤。"""

        from common.core.modules import gate

        menu = menu_factory("Chat", menu_type=Menu.MenuChoices.MENU, path="/chat/index")
        module_config(disable=["chat"])
        gate._disabled_menu_pks_uncached.cache_clear()
        original = gate._menu_rows_for_filter
        calls = {"count": 0}

        def flaky():
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("db down")
            return original()

        monkeypatch.setattr(gate, "_menu_rows_for_filter", flaky)
        try:
            assert list(filter_menu_queryset(Menu.objects.filter(is_active=True))) == []
            assert menu not in filter_menu_queryset(Menu.objects.filter(is_active=True))
            assert calls["count"] >= 2
        finally:
            gate._disabled_menu_pks_uncached.cache_clear()


class TestRoutesApiWithTrimmedModules:
    """走真实接口：停用模块的页面与权限码不再下发（前端菜单随之消失）。"""

    @staticmethod
    def _flatten(routes):
        paths = []
        for route in routes:
            paths.append(route.get("path"))
            paths.extend(TestRoutesApiWithTrimmedModules._flatten(route.get("children") or []))
        return paths

    @staticmethod
    def _routes(api_client):
        payload = api_client.get("/api/system/routes").json()
        return TestRoutesApiWithTrimmedModules._flatten(payload["data"]), payload["auths"]

    def test_routes_api_hides_disabled_module(self, module_config, api_client, superuser, menu_factory):
        from django.core.cache import cache

        menu_factory("Chat", menu_type=Menu.MenuChoices.MENU, path="/chat/index")
        perm = menu_factory("list:Chat", path="api/chat/room$", method="GET")
        api_client.force_authenticate(user=superuser)

        paths, auths = self._routes(api_client)
        assert "/chat/index" in paths
        assert "list:Chat" in auths

        module_config(disable=["chat"])
        # 模块组合变更需重启进程；重启时由 invalidate_trimmed_caches 完成同等清理
        cache.clear()
        paths, auths = self._routes(api_client)
        assert "/chat/index" not in paths
        assert "list:Chat" not in auths
        assert perm.pk  # 数据仍在（软裁剪不删数据）

    def test_non_superuser_routes_api_follows_module_filter(
        self, module_config, api_client, normal_user, role, menu_factory
    ):
        menu = menu_factory("Chat", menu_type=Menu.MenuChoices.MENU, path="/chat/index")
        role.menu.add(menu)
        api_client.force_authenticate(user=normal_user)

        module_config(disable=["chat"])
        paths, _auths = self._routes(api_client)
        assert "/chat/index" not in paths


class TestPeriodTaskGating:
    def _entry(self, name, module_id, task="message.tasks.clean_chat_history_job"):
        return {
            name: {
                "task": task,
                "crontab": "23 3 * * *",
                "interval": None,
                "args": (),
                "kwargs": {},
                "description": "",
                "module": module_id,
            }
        }

    def _run_registration(self, monkeypatch, entries):
        from common import tasks as common_tasks
        from common.celery import decorator as celery_decorator

        monkeypatch.setattr(celery_decorator, "get_register_period_tasks", lambda: list(entries))
        common_tasks.create_or_update_registered_periodic_tasks()

    def test_enabled_module_task_registered(self, module_config, monkeypatch):
        from django_celery_beat.models import PeriodicTask

        module_config()  # full
        self._run_registration(monkeypatch, [self._entry("unit-chat-clean", "chat")])
        assert PeriodicTask.objects.filter(name="unit-chat-clean").exists()

    def test_disabled_module_task_not_registered(self, module_config, monkeypatch):
        from django_celery_beat.models import PeriodicTask

        module_config(disable=["chat"])
        self._run_registration(monkeypatch, [self._entry("unit-chat-clean", "chat")])
        assert not PeriodicTask.objects.filter(name="unit-chat-clean").exists()

    def test_stale_entry_removed_when_module_disabled(self, module_config, monkeypatch):
        from django_celery_beat.models import PeriodicTask

        module_config()
        self._run_registration(monkeypatch, [self._entry("unit-chat-clean", "chat")])
        assert PeriodicTask.objects.filter(name="unit-chat-clean").exists()

        module_config(disable=["chat"])
        self._run_registration(monkeypatch, [self._entry("unit-chat-clean", "chat")])
        assert not PeriodicTask.objects.filter(name="unit-chat-clean").exists()

    def test_core_task_without_module_always_registered(self, module_config, monkeypatch):
        from django_celery_beat.models import PeriodicTask

        module_config(preset="core")
        entry = self._entry("unit-core-clean", None, task="common.tasks.purge_soft_deleted")
        self._run_registration(monkeypatch, [entry])
        assert PeriodicTask.objects.filter(name="unit-core-clean").exists()


class TestTrimmedCacheInvalidation:
    def test_noop_when_full(self):
        assert modules.invalidate_trimmed_caches() == 0

    def test_invalidates_when_module_disabled(self, module_config):
        module_config(disable=["chat"])
        # 不依赖被清理的键的具体数量，只要求链路可用且不抛异常
        assert modules.invalidate_trimmed_caches() >= 0


class TestTaskCenterModuleSplit:
    """ops 只裁剪运维监控；任务中心/下载中心由 task_center 独立裁剪。"""

    def _match(self, module_id, path):
        import re

        spec = next(item for item in all_module_specs() if item.id == module_id)
        return any(re.match(pattern, path) for pattern in spec.routes)

    def test_ops_does_not_own_task_routes(self):
        assert self._match("ops", "/api/task/exports") is False
        assert self._match("ops", "/api/task/webhooks/subscriptions") is False
        assert self._match("ops", "/api/system/monitor/heartbeat") is True

    def test_task_center_owns_download_and_task_routes(self):
        assert self._match("task_center", "/api/task/exports") is True
        assert self._match("task_center", "/api/task/unified") is True
        assert self._match("task_center", "/api/task/webhooks/subscriptions") is False

    def test_webhook_module_only_owns_webhook_routes(self):
        assert self._match("webhook", "/api/task/webhooks/subscriptions") is True
        assert self._match("webhook", "/api/task/exports") is False
