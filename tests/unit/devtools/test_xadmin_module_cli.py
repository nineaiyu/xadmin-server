# -*- coding: utf-8 -*-
"""``xadmin module list/show`` 单测：JSON 协议字段、退出码、人类输出与模块来源。"""

import io
import json
import re

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from common.core.modules import ModuleResolution, ModuleSpec
from common.core.modules import all_module_specs as real_all_module_specs
from devtools.services.xadmin_cli import module as cli_module

DTO_KEYS = {
    "id",
    "name",
    "labelKey",
    "level",
    "depends",
    "owner",
    "menus",
    "routes",
    "ws",
    "tasks",
    "permissions",
    "enabled",
    "package_disabled",
    "source",
}


def _run(*args):
    """以 call_command 运行 xadmin，捕获退出码与 stdout/stderr。"""

    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def test_list_json_default_fields(module_config):
    module_config(preset="full")
    code, stdout, _stderr = _run("module", "list", "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert set(payload) == {"ok", "preset", "count", "modules", "problems"}
    assert payload["ok"] is True
    assert payload["preset"] == "full"
    assert payload["problems"] == []
    assert payload["count"] == len(payload["modules"]) == len(real_all_module_specs())
    assert all(set(item) == DTO_KEYS for item in payload["modules"])
    ids = {item["id"] for item in payload["modules"]}
    assert {"analysis", "core_rbac", "demo", "oauth_server"} <= ids

    analysis = next(item for item in payload["modules"] if item["id"] == "analysis")
    assert analysis["name"] == "数据分析（数据集/仪表盘/报表/大屏）"
    assert analysis["labelKey"] == "modules.analysis.label"
    assert analysis["level"] == "optional"
    assert analysis["depends"] == ["core_file", "core_notify", "core_rbac", "task_center"]
    assert analysis["owner"] == "dataset"
    assert analysis["menus"] == ["DataDashboard", "DataDataset", "DataReport", "DataScreen"]
    assert "^/ws/screen/" in analysis["ws"]
    assert analysis["tasks"] == [
        "dataset.analysis_tasks.dispatch_cron_reports",
        "dataset.analysis_tasks.dispatch_scheduled_reports",
        "dataset.analysis_tasks.push_dashboard_data",
        "dataset.analysis_tasks.push_screen_data",
    ]
    assert analysis["permissions"] == []
    assert analysis["enabled"] is True
    assert analysis["package_disabled"] is False
    assert analysis["source"] == "builtin"

    demo = next(item for item in payload["modules"] if item["id"] == "demo")
    assert demo["source"] == "builtin"
    assert demo["tasks"] == []

    oauth_server = next(item for item in payload["modules"] if item["id"] == "oauth_server")
    assert oauth_server["name"] == "OAuth 授权服务器"
    assert oauth_server["level"] == "optional"
    assert oauth_server["depends"] == ["core_auth", "core_log", "core_open_credential", "core_rbac"]
    assert oauth_server["owner"] == "open_platform"
    assert oauth_server["menus"] == []
    assert oauth_server["permissions"] == []
    assert oauth_server["routes"] == ["^/api/identity/open/oauth/"]


def test_list_and_show_flag_package_disabled_modules(module_config, settings):
    """PACKAGE_DISABLE 摘除包的模块在 DTO 中标记 package_disabled 且恒停用。"""

    from common.core.modules import reset_module_state

    module_config(preset="full")
    settings.PACKAGE_DISABLE = ["open_platform"]
    reset_module_state()
    try:
        code, stdout, _stderr = _run("module", "list", "--json")
        assert code == 0
        by_id = {item["id"]: item for item in json.loads(stdout)["modules"]}
        for module_id in ("oauth_server", "open_platform", "webhook"):
            assert by_id[module_id]["package_disabled"] is True
            assert by_id[module_id]["enabled"] is False
        assert by_id["core_auth"]["package_disabled"] is False
        assert by_id["core_auth"]["enabled"] is True

        code, stdout, _stderr = _run("module", "show", "webhook", "--json")
        assert code == 0
        dto = json.loads(stdout)["module"]
        assert dto["package_disabled"] is True
        assert dto["enabled"] is False
    finally:
        settings.PACKAGE_DISABLE = []
        reset_module_state()


def test_list_and_show_tasks_follow_periodic_registry(module_config, monkeypatch):
    """Shell DTO tasks 来自 @register_as_period_task(module=...) 注册表（不再恒为 []）。"""

    module_config(preset="full")
    monkeypatch.setattr(
        "common.celery.decorator.get_register_period_tasks",
        lambda: [
            {"demo_sync_job": {"task": "demo.tasks.sync_job", "module": "demo"}},
            {"chat_clean_job": {"task": "message.tasks.clean_chat", "module": "chat"}},
            {"core_job": {"task": "system.tasks.core_job", "module": None}},
        ],
    )
    code, stdout, _stderr = _run("module", "list", "--json")
    assert code == 0
    by_id = {item["id"]: item for item in json.loads(stdout)["modules"]}
    assert by_id["demo"]["tasks"] == ["demo.tasks.sync_job"]
    assert by_id["chat"]["tasks"] == ["message.tasks.clean_chat"]
    assert by_id["core_rbac"]["tasks"] == []

    code, stdout, _stderr = _run("module", "show", "demo", "--json")
    assert code == 0
    assert json.loads(stdout)["module"]["tasks"] == ["demo.tasks.sync_job"]


def test_list_json_preview_preset_and_overrides(module_config):
    from common.core.modules import resolve_modules

    module_config(preset="full")
    code, stdout, _stderr = _run("module", "list", "--json", "--preset", "standard")

    assert code == 0
    payload = json.loads(stdout)
    assert payload["preset"] == "standard"
    by_id = {item["id"]: item for item in payload["modules"]}
    assert by_id["approval"]["enabled"] is True
    assert by_id["chat"]["enabled"] is False
    assert by_id["analysis"]["enabled"] is False
    assert by_id["demo"]["enabled"] is False
    assert resolve_modules().preset == "full"  # 预演不改变运行期状态

    code, stdout, _stderr = _run("module", "list", "--json", "--preset", "full", "--disable", "chat")
    assert code == 0
    by_id = {item["id"]: item for item in json.loads(stdout)["modules"]}
    assert by_id["chat"]["enabled"] is False
    assert by_id["analysis"]["enabled"] is True


def test_list_illegal_combination_json_and_human(module_config):
    module_config(preset="full")
    code, stdout, stderr = _run("module", "list", "--preset", "core", "--enable", "ai", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["preset"] == "core"
    assert payload["count"] == 0
    assert payload["modules"] == []
    assert len(payload["problems"]) == 1
    assert payload["problems"][0]["code"] == "XADM-MOD-001"
    assert "依赖未满足" in payload["problems"][0]["message"]
    assert "XADM-MOD-001" in stderr

    code, stdout, stderr = _run("module", "list", "--preset", "core", "--enable", "ai")
    assert code == 1
    assert stdout == ""
    assert "XADM-MOD-001" in stderr
    assert "依赖未满足" in stderr

    code, stdout, _stderr = _run("module", "list", "--disable", "not-exist", "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-MOD-001"
    assert "未知模块" in payload["problems"][0]["message"]


def test_list_human_table(module_config):
    module_config(preset="full")
    code, stdout, _stderr = _run("module", "list")

    assert code == 0
    for column in ("ID", "名称", "等级", "启用", "归属", "依赖", "菜单", "路由"):
        assert column in stdout
    assert "analysis" in stdout
    assert "数据分析（数据集/仪表盘/报表/大屏）" in stdout
    assert "dataset" in stdout
    total = len(real_all_module_specs())
    assert f"已启用 {total} / {total} 个模块" in stdout


def test_show_json_known_and_enabled_follows_resolution(module_config):
    module_config(preset="full")
    code, stdout, _stderr = _run("module", "show", "analysis", "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert set(payload) == {"ok", "module", "problems"}
    assert payload["ok"] is True
    assert payload["problems"] == []
    dto = payload["module"]
    assert set(dto) == DTO_KEYS
    assert dto["id"] == "analysis"
    assert dto["owner"] == "dataset"
    assert dto["enabled"] is True
    assert dto["source"] == "builtin"

    module_config(preset="standard")
    code, stdout, _stderr = _run("module", "show", "analysis", "--json")
    assert code == 0
    assert json.loads(stdout)["module"]["enabled"] is False

    code, stdout, _stderr = _run("module", "show", "approval", "--json")
    assert code == 0
    assert json.loads(stdout)["module"]["enabled"] is True


def test_show_unknown_json_and_human(module_config):
    module_config(preset="full")
    code, stdout, stderr = _run("module", "show", "ghost", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["module"] is None
    assert payload["problems"][0]["code"] == "XADM-MOD-001"
    assert payload["problems"][0]["module"] == "ghost"
    assert "XADM-MOD-001" in stderr

    code, stdout, stderr = _run("module", "show", "ghost")
    assert code == 1
    assert stdout == ""
    assert "XADM-MOD-001" in stderr


def test_show_human_summary_and_builtin_source(module_config):
    module_config(preset="full")
    code, stdout, _stderr = _run("module", "show", "demo")

    assert code == 0
    assert "demo" in stdout
    assert "官方示例（图书管理）" in stdout
    assert "来源：builtin" in stdout
    assert "状态：启用" in stdout
    assert "依赖：" in stdout
    assert "菜单：DemoBook" in stdout


def test_source_app_with_injected_module_spec(monkeypatch):
    """非官方清单来源（第三方 app 声明）的模块仍标记为 app。"""

    custom = ModuleSpec(
        id="custom_ext",
        label="外部扩展模块",
        level="optional",
        depends=("core_rbac",),
        menus=("CustomPage",),
        routes=(r"^/api/custom/",),
        owner="custom_app",
    )
    base_specs = real_all_module_specs()
    monkeypatch.setattr(cli_module, "all_module_specs", lambda: (*base_specs, custom))
    monkeypatch.setattr(cli_module, "module_index", lambda: {"custom_ext": custom})
    monkeypatch.setattr(
        cli_module,
        "resolve_modules",
        lambda: ModuleResolution(preset="full", enabled=frozenset({"custom_ext"}), disabled=frozenset()),
    )

    code, stdout, _stderr = _run("module", "list", "--json")
    assert code == 0
    item = next(entry for entry in json.loads(stdout)["modules"] if entry["id"] == "custom_ext")
    assert item["source"] == "app"
    assert item["owner"] == "custom_app"
    assert item["enabled"] is True

    code, stdout, _stderr = _run("module", "show", "custom_ext", "--json")
    assert code == 0
    dto = json.loads(stdout)["module"]
    assert dto["id"] == "custom_ext"
    assert dto["source"] == "app"
    assert dto["owner"] == "custom_app"
    assert dto["enabled"] is True


def test_usage_errors_raise_command_error():
    with pytest.raises(CommandError):
        call_command("xadmin", "module", stdout=io.StringIO(), stderr=io.StringIO())
    with pytest.raises(CommandError):
        call_command("xadmin", "module", "show", stdout=io.StringIO(), stderr=io.StringIO())
    with pytest.raises(CommandError):
        call_command("xadmin", "module", "list", "--preset", "bogus", stdout=io.StringIO(), stderr=io.StringIO())


def test_list_human_reports_disabled_modules(module_config):
    from common.core.modules import CORE, STANDARD, all_module_specs

    module_config(preset="full")
    total = len(all_module_specs())
    non_optional = sum(1 for spec in all_module_specs() if spec.level in (CORE, STANDARD))
    code, stdout, _stderr = _run("module", "list", "--preset", "standard")

    assert code == 0
    assert "预演" in stdout
    assert f"已启用 {non_optional} / {total} 个模块" in stdout
    assert (
        "停用：ai, analysis, approval_flow, chat, demo, devtools, dform, oauth_server, open_platform, plugin_market, scim, search, webhook"
        in stdout
    )


def test_list_config_snippet_with_overrides(module_config):
    module_config(preset="full")
    code, stdout, _stderr = _run("module", "list", "--preset", "core", "--enable", "chat", "--config")

    assert code == 0
    assert "MODULE_PRESET: core" in stdout
    assert "MODULE_ENABLE:\n  - chat" in stdout
    assert "ID" not in stdout  # --config 只输出片段


def test_list_config_snippet_lists_disabled_override(module_config):
    module_config(preset="full")
    code, stdout, _stderr = _run("module", "list", "--preset", "full", "--disable", "chat", "--config")

    assert code == 0
    assert "MODULE_DISABLE:\n  - chat" in stdout
    assert "MODULE_ENABLE" not in stdout


def test_list_disable_argument_accepts_comma_separated(module_config):
    module_config(preset="full")
    code, stdout, _stderr = _run("module", "list", "--disable", "chat,analysis", "--config")

    assert code == 0
    assert "MODULE_DISABLE:\n  - analysis\n  - chat" in stdout


def test_list_illegal_combinations_exit_one(module_config):
    module_config(preset="full")
    code, stdout, stderr = _run("module", "list", "--disable", "core_rbac", "--json")

    assert code == 1
    assert json.loads(stdout)["problems"][0]["code"] == "XADM-MOD-001"
    assert "内核模块不可关闭" in stderr

    code, stdout, stderr = _run("module", "list", "--disable", "not-exist", "--json")
    assert code == 1
    assert "未知模块" in json.loads(stdout)["problems"][0]["message"]


def test_list_preview_does_not_change_runtime_state(module_config):
    from common.core.modules import resolve_modules

    module_config(preset="full")
    _run("module", "list", "--preset", "core")
    assert resolve_modules().is_full


@pytest.mark.django_db
class TestModuleOverride:
    """后台覆盖告警与恢复通道（覆盖行引用已移除模块导致解析失败时的唯一出口）。"""

    def test_clear_override_removes_row_and_supports_json(self):
        from common.core.modules import override_active, reset_module_state, save_override

        save_override(preset="standard")
        reset_module_state()
        assert override_active() is True

        code, stdout, _stderr = _run("module", "clear-override")
        assert code == 0
        assert "已清除后台覆盖行 1 行" in stdout
        assert override_active() is False

        save_override(preset="standard")
        reset_module_state()
        code, stdout, _stderr = _run("module", "clear-override", "--json")
        assert code == 0
        assert json.loads(stdout) == {"ok": True, "removed": 1, "problems": []}
        reset_module_state()

    def test_clear_override_works_with_unresolvable_override(self):
        from django.core.exceptions import ImproperlyConfigured

        from common.core.modules import reset_module_state, resolve_modules, save_override

        save_override(preset="standard", disable=["removed-module"])
        reset_module_state()
        with pytest.raises(ImproperlyConfigured, match="未知模块"):
            resolve_modules()

        code, stdout, _stderr = _run("module", "clear-override")

        assert code == 0
        assert "已清除后台覆盖行 1 行" in stdout
        reset_module_state()
        assert resolve_modules().preset == "full"

    def test_list_and_show_warn_when_override_active(self):
        from common.core.modules import clear_override, reset_module_state, save_override

        save_override(preset="standard")
        try:
            code, _stdout, stderr = _run("module", "list")
            code_show, _stdout_show, stderr_show = _run("module", "show", "chat")
            code_config, _stdout_config, stderr_config = _run("module", "list", "--config")
        finally:
            clear_override()
            reset_module_state()

        assert code == code_show == code_config == 0
        assert "后台覆盖行" in stderr
        assert "xadmin module clear-override" in stderr
        assert "后台覆盖行" in stderr_show
        assert "后台覆盖行" in stderr_config


@pytest.mark.django_db
class TestModuleToggle:
    """``xadmin module enable/disable``：写后台覆盖行（等价模块管理页），重启后生效。"""

    @staticmethod
    def _cleanup():
        from common.core.modules import clear_override, reset_module_state

        clear_override()
        reset_module_state()

    def test_enable_writes_override_and_is_idempotent(self, module_config):
        from common.core.modules import load_override, reset_module_state, resolve_modules

        module_config(preset="core")
        try:
            assert "chat" not in resolve_modules().enabled  # 先固化当前生效解析（不热更新）
            code, stdout, _stderr = _run("module", "enable", "chat")
            assert code == 0
            assert "重启进程后生效" in stdout
            row = load_override()
            assert row is not None and row.preset == "core"
            assert "chat" in row.enable
            # 当前进程生效态不变（装配期语义，重启才生效）
            assert "chat" not in resolve_modules().enabled

            code, stdout, _stderr = _run("module", "enable", "chat", "--json")
            payload = json.loads(stdout)
            assert code == 0 and payload["ok"] is True
            assert payload["changes"] == []
            assert payload["enable"] == ["chat"]

            reset_module_state()
            assert "chat" in resolve_modules().enabled
        finally:
            self._cleanup()

    def test_enable_under_standard_records_minimal_override(self, module_config):
        from common.core.modules import load_override

        module_config(preset="standard")
        try:
            code, _stdout, _stderr = _run("module", "enable", "chat", "--json")
            assert code == 0
            row = load_override()
            assert row is not None and row.preset == "standard"
            assert row.enable == ("chat",)
            assert row.disable == ()
        finally:
            self._cleanup()

    def test_disable_already_disabled_module_is_noop(self, module_config):
        from common.core.modules import load_override

        module_config(preset="standard")
        try:
            code, stdout, _stderr = _run("module", "disable", "chat", "--json")
            assert code == 0
            payload = json.loads(stdout)
            assert payload["changes"] == []
            assert load_override() is None
        finally:
            self._cleanup()

    def test_disable_plugin_runtime_reports_hint_and_notice(self, module_config):
        from common.core.modules import load_override

        module_config(preset="full")
        try:
            # plugin_market 模块依赖 plugin_runtime：停用宿主需连同依赖方一起停用
            code, stdout, _stderr = _run("module", "disable", "plugin_market", "plugin_runtime", "--json")
            assert code == 0
            payload = json.loads(stdout)
            assert payload["changes"] == [
                {"id": "plugin_market", "enabled": False},
                {"id": "plugin_runtime", "enabled": False},
            ]
            assert "停用 plugin_runtime 会停用运行时插件宿主" in payload["notice"]
            row = load_override()
            assert row is not None and "plugin_runtime" in row.disable
        finally:
            self._cleanup()

        module_config(preset="full")
        try:
            code, stdout, _stderr = _run("module", "disable", "plugin_market", "plugin_runtime")
            assert code == 0
            assert "停用 plugin_runtime 会停用运行时插件宿主" in stdout
            assert "重启进程后生效" in stdout
        finally:
            self._cleanup()

    def test_list_human_hints_plugin_runtime_disabled(self, module_config):
        module_config(disable=["plugin_market", "plugin_runtime"])
        code, stdout, _stderr = _run("module", "list")
        assert code == 0
        assert "停用 plugin_runtime 会停用运行时插件宿主" in stdout

    def test_toggle_rejects_unknown_core_and_dependency_failure(self, module_config):
        from common.core.modules import load_override

        module_config(preset="full")
        try:
            code, stdout, stderr = _run("module", "enable", "ghost", "--json")
            assert code == 1
            payload = json.loads(stdout)
            assert payload["ok"] is False
            assert payload["problems"][0]["code"] == "XADM-MOD-001"
            assert "未知模块" in stderr

            code, _stdout, stderr = _run("module", "disable", "core_rbac", "--json")
            assert code == 1
            assert "内核模块不可关闭" in stderr

            code, _stdout, stderr = _run("module", "disable", "task_center", "--json")
            assert code == 1
            assert "依赖未满足" in stderr
            assert load_override() is None
        finally:
            self._cleanup()

    def test_warning_silent_without_override(self, module_config):
        from common.core.modules import clear_override, reset_module_state

        clear_override()
        reset_module_state()
        module_config(preset="full")
        _code, _stdout, stderr = _run("module", "list")
        assert "后台覆盖行" not in stderr


@pytest.mark.django_db
class TestModuleImpact:
    """``xadmin module list --impact``：在某组合下、针对当前库的影响面（只读）。"""

    def test_full_reports_no_hidden(self, module_config):
        module_config(preset="full")
        code, stdout, _stderr = _run("module", "list", "--impact")

        assert code == 0
        assert "影响面：全量启用，无菜单/权限点被隐藏" in stdout

    def test_reports_hidden_scope_and_role_impact(self, module_config, menu_factory, role, normal_user):
        from system.models import Menu

        module_config(preset="full")
        directory = menu_factory("integration", menu_type=Menu.MenuChoices.DIRECTORY, path="/integration")
        chat_page = menu_factory("Chat", menu_type=Menu.MenuChoices.MENU, path="/chat/index", parent=directory)
        chat_perm = menu_factory("list:Chat", path="api/chat/room$", method="GET", parent=chat_page)
        role.menu.add(directory, chat_page, chat_perm)

        code, stdout, _stderr = _run("module", "list", "--preset", "standard", "--impact")

        assert code == 0
        assert re.search(r"chat\s+可选\s+1\s+1\s+1\s+1", stdout)
        assert "将隐藏：目录 1 / 页面 1 / 权限点 1" in stdout
        assert "仍可见：页面 0 / 权限点 0" in stdout
        assert re.search(r"普通用户\s+3\s+/\s*3\s*/\s*1", stdout)

    def test_impact_json_shape(self, module_config):
        module_config(preset="full")
        code, stdout, _stderr = _run("module", "list", "--preset", "standard", "--impact", "--json")

        assert code == 0
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert {"total", "hidden", "modules", "roles", "tables"} <= set(payload["impact"])
        assert "config" not in payload

    def test_impact_matches_runtime_filter(self, menu_factory, module_config):
        """预演口径必须与运行期过滤一致（否则"预演说隐藏 A、实际隐藏 B"）。"""

        from common.core.modules import preview_modules
        from common.core.permission import filter_menu_queryset
        from system.models import Menu
        from system.services.module_impact import module_impact

        directory = menu_factory("integration", menu_type=Menu.MenuChoices.DIRECTORY, path="/integration")
        menu_factory("Chat", menu_type=Menu.MenuChoices.MENU, path="/chat/index", parent=directory)
        menu_factory("list:Chat", path="api/chat/room$", method="GET", parent=directory)

        module_config(preset="standard")
        visible = set(filter_menu_queryset(Menu.objects.all()).values_list("pk", flat=True))
        runtime_hidden = [row for row in Menu.objects.all() if row.pk not in visible]

        impact = module_impact(preview_modules(preset="standard"))
        assert impact["hidden"]["pages"] == sum(1 for row in runtime_hidden if row.menu_type == Menu.MenuChoices.MENU)
        assert impact["hidden"]["permissions"] == sum(
            1 for row in runtime_hidden if row.menu_type == Menu.MenuChoices.PERMISSION
        )
        assert impact["hidden"]["directories"] == sum(
            1 for row in runtime_hidden if row.menu_type == Menu.MenuChoices.DIRECTORY
        )

    def test_impact_is_read_only(self, module_config, menu_factory):
        from common.core.modules import resolve_modules
        from system.models import Menu

        menu = menu_factory("Chat", menu_type=Menu.MenuChoices.MENU, path="/chat/index")

        module_config(preset="full")
        code, _stdout, _stderr = _run("module", "list", "--preset", "standard", "--impact")
        assert code == 0

        menu.refresh_from_db()
        assert menu.is_active
        assert resolve_modules().is_full
