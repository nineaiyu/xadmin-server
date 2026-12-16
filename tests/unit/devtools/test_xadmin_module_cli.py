# -*- coding: utf-8 -*-
"""``xadmin module list/show`` 单测：JSON 协议字段、退出码、人类输出与模块来源。"""

import io
import json

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from common.core.modules import ModuleResolution, ModuleSpec
from common.core.modules import all_module_specs as real_all_module_specs
from devtools.services.xadmin_cli import module as cli_module

DTO_KEYS = {
    "id",
    "name",
    "level",
    "depends",
    "owner",
    "menus",
    "routes",
    "ws",
    "tasks",
    "permissions",
    "enabled",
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
    assert {"analysis", "core_rbac", "demo"} <= ids

    analysis = next(item for item in payload["modules"] if item["id"] == "analysis")
    assert analysis["name"] == "数据分析（数据集/仪表盘/报表/大屏）"
    assert analysis["level"] == "optional"
    assert analysis["depends"] == ["core_file", "core_notify", "core_rbac", "task_center"]
    assert analysis["owner"] == "dataset"
    assert analysis["menus"] == ["DataDashboard", "DataDataset", "DataReport", "DataScreen"]
    assert "^/ws/screen/" in analysis["ws"]
    assert analysis["tasks"] == []
    assert analysis["permissions"] == []
    assert analysis["enabled"] is True
    assert analysis["source"] == "builtin"

    demo = next(item for item in payload["modules"] if item["id"] == "demo")
    assert demo["source"] == "app"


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


def test_show_human_summary_and_app_source(module_config):
    module_config(preset="full")
    code, stdout, _stderr = _run("module", "show", "demo")

    assert code == 0
    assert "demo" in stdout
    assert "官方示例（图书管理）" in stdout
    assert "来源：app" in stdout
    assert "状态：启用" in stdout
    assert "依赖：" in stdout
    assert "菜单：DemoBook" in stdout


def test_source_app_with_injected_module_spec(monkeypatch):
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
