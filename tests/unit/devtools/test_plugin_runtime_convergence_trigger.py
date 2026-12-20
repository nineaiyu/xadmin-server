# -*- coding: utf-8 -*-
"""运行时宿主收敛触发（PM-59 / PM-55）：控制面变化由 watcher 轮询收敛到运行中的进程.

- PM-59：授权 / 撤权 / inprocess 撤销只推进权限代次——不改文件、不推进全局代次；watcher 的
  ``reload_changed()`` 必须检测到并触发现有 ``sync()``（只热重载受影响的包、不重复
  ``on_activate``），DB 与文件两种状态后端都覆盖；CLI 成功输出说明生效时机。
- PM-55：``xadmin runtime reload`` 写按包重载标记，运行中的服务经 watcher 收敛；生命周期命令
  输出注明状态是 CLI 进程视角、服务端在下一个轮询周期生效。
"""

from __future__ import annotations

import io
import json

import pytest
from django.core.management import call_command

from common.core.plugin.container import ServiceContainer
from common.core.plugin.extension_points import ExtensionPointRegistry
from common.core.plugin.lifecycle import PluginRuntimeManager, PluginState
from common.core.plugin.permissions import PermissionPolicy
from common.core.plugin.sandbox import SandboxManager
from devtools.models import RuntimePluginControl
from devtools.services.plugin_control_plane import grant_permissions, upsert_installation
from devtools.services.plugin_inprocess_opt_in import grant_inprocess_opt_in, revoke_inprocess_opt_in
from devtools.services.plugin_runtime_control import CONTROL_ROW_PK
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_runtime_store import write_state
from devtools.services.plugin_trust_policy import build_runtime_permission_policy
from tests.unit.devtools._plugin_runtime_helpers import (
    clean_runtime_globals,  # noqa: F401 自动清理插件进程级单例
    events_for,
    plugin_source,
    records_for,
    write_plugin,
)

PERMISSIONS = ("service.register", "data.read")


def _isolated_manager(policy: PermissionPolicy | None = None) -> PluginRuntimeManager:
    return PluginRuntimeManager(
        container=ServiceContainer(),
        extension_registry=ExtensionPointRegistry(),
        sandbox_manager=SandboxManager(),
        permission_policy=policy or PermissionPolicy(),
    )


def _probe_source(value: str) -> str:
    """``register`` 回调记录 ``data.read`` 是否在生效权限集里（授权是否真正应用到运行中的插件）."""

    return (
        "from tests.unit.devtools._plugin_runtime_helpers import record_event\n"
        f"VALUE = {value!r}\n"
        "def register(ctx):\n"
        "    record_event(ctx.package_id, 'register', value=VALUE, data_read='data.read' in ctx.security_context.permissions)\n"
        "    ctx.provide_service(f'{ctx.package_id}.greeter', lambda: VALUE, replace=True)\n"
        "\n"
        "def on_activate(ctx):\n"
        "    record_event(ctx.package_id, 'on_activate', value=VALUE)\n"
        "\n"
        "def on_disable(ctx):\n"
        "    record_event(ctx.package_id, 'on_disable', value=VALUE)\n"
    )


def _spy_reloads(host: RuntimePluginHost, calls: list[str]) -> None:
    original = host.manager.reload

    def _reload(package_id: str):
        calls.append(package_id)
        return original(package_id)

    host.manager.reload = _reload  # type: ignore[method-assign]


def _last_data_read() -> bool:
    return bool(records_for("alpha", "register")[-1]["data_read"])


def _run(*args: str):
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


class TestPermissionGenerationConvergence:
    @pytest.mark.django_db
    def test_watcher_detects_permission_generation_change_without_file_change(self, tmp_path):
        """PM-59：只推进权限代次、不改文件——watcher 必须检测到并触发热重载，授权才对运行中的服务生效."""

        write_plugin(tmp_path, "alpha", source=_probe_source("alpha-v1"), permissions=PERMISSIONS)
        host = RuntimePluginHost(tmp_path, manager=_isolated_manager(), state_backend="db")
        upsert_installation("alpha", version="1.0.0")
        grant_permissions("alpha", ["service.register"])
        assert host.enable("alpha")["ok"] is True
        host.scan_changes()  # 建立文件快照基线
        reloads: list[str] = []
        _spy_reloads(host, reloads)
        control = RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK)
        assert _last_data_read() is False
        applied_before = host.reload_changed()
        assert applied_before["changed"] is False

        grant_permissions("alpha", ["data.read"])  # 只推进权限代次
        control.refresh_from_db()
        assert int(control.generation) == host.applied_generation, "全局代次未被推进（检测不能依赖它）"
        assert int(control.permission_generation) > host.applied_permission_generation

        result = host.reload_changed()

        assert result["changed"] is True and result["diff"]["state_changed"] is True
        assert reloads == ["alpha"]
        assert host.manager.get("alpha").state is PluginState.ENABLED
        assert _last_data_read() is True, "授权必须应用到运行中的插件"
        assert events_for("alpha").count("on_activate") == 1, "不重复执行 on_activate"
        assert host.applied_permission_generation == int(control.permission_generation)
        assert host.reload_changed()["changed"] is False
        assert reloads == ["alpha"]

    @pytest.mark.django_db
    def test_watcher_applies_revocation_and_fails_closed_when_reload_breaks(self, tmp_path):
        write_plugin(tmp_path, "alpha", source=_probe_source("alpha-v1"), permissions=PERMISSIONS)
        host = RuntimePluginHost(tmp_path, manager=_isolated_manager(), state_backend="db")
        upsert_installation("alpha", version="1.0.0")
        grant_permissions("alpha", list(PERMISSIONS))
        assert host.enable("alpha")["ok"] is True
        host.scan_changes()
        assert _last_data_read() is True

        from devtools.services.plugin_control_plane import revoke_permissions

        (tmp_path / "alpha" / "plugin.py").write_text("def broken(:\n", encoding="utf-8")
        revoke_permissions("alpha", ["data.read"])

        result = host.reload_changed()

        assert result["changed"] is True
        # 撤权后重载失败：fail-closed（停用卸载），而不是带着旧权限继续运行
        assert host.manager.get("alpha").state is not PluginState.ENABLED
        assert host.reload_changed()["changed"] is False

    @pytest.mark.django_db
    def test_file_backend_watcher_also_converges_on_permission_generation(self, tmp_path):
        """PM-59（文件后端）：启用意图在状态文件里，授权仍走 DB 控制面——watcher 同样要收敛."""

        write_plugin(tmp_path, "alpha", source=_probe_source("alpha-v1"), permissions=PERMISSIONS)
        write_state(tmp_path, ["alpha"])
        host = RuntimePluginHost(tmp_path, manager=_isolated_manager(), state_backend="file")
        upsert_installation("alpha", version="1.0.0")
        grant_permissions("alpha", ["service.register"])
        assert host.sync()["plugins"][0]["enabled"] is True
        host.scan_changes()
        reloads: list[str] = []
        _spy_reloads(host, reloads)
        control = RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK)
        assert _last_data_read() is False

        grant_permissions("alpha", ["data.read"])
        control.refresh_from_db()

        result = host.reload_changed()

        assert result["changed"] is True
        assert reloads == ["alpha"]
        assert _last_data_read() is True
        assert host.applied_permission_generation == int(control.permission_generation)
        assert host.reload_changed()["changed"] is False
        assert reloads == ["alpha"]

    def test_file_backend_without_reachable_control_plane_reports_no_change(self, tmp_path):
        """数据库不可达的纯文件后端：没有控制面可比较，不得误报变化或累积失败."""

        write_plugin(tmp_path, "alpha", source=plugin_source("v1"))
        write_state(tmp_path, ["alpha"])
        host = RuntimePluginHost(tmp_path, manager=_isolated_manager())

        assert host.sync()["plugins"][0]["enabled"] is True
        host.scan_changes()
        for _ in range(3):
            assert host.reload_changed()["changed"] is False
        assert host.watch_stats()["failures"] == 0
        assert host.applied_permission_generation == 0

    @pytest.mark.django_db
    def test_watcher_applies_inprocess_opt_in_revocation_fail_closed(self, tmp_path, monkeypatch):
        """撤权不生效是安全问题：撤销 inprocess 授权后无需人工 sync，watcher 下一轮即停用插件."""

        monkeypatch.setenv("XADMIN_PLUGIN_STRICT_SECURITY", "1")
        source = plugin_source("inprocess-v1") + (
            "\ndef on_activate(ctx):\n"
            "    record_event(ctx.package_id, 'on_activate')\n"
            "\ndef on_disable(ctx):\n"
            "    record_event(ctx.package_id, 'on_disable')\n"
        )
        write_plugin(tmp_path, "alpha", source=source, permissions=("service.register",), sandbox={"mode": "inprocess"})
        host = RuntimePluginHost(
            tmp_path, manager=_isolated_manager(build_runtime_permission_policy()), state_backend="db"
        )
        upsert_installation("alpha", version="1.0.0")
        grant_permissions("alpha", ["service.register"])
        grant_inprocess_opt_in("alpha", actor="admin", reason="reviewed source")
        assert host.enable("alpha")["ok"] is True
        host.scan_changes()
        disables_before = events_for("alpha").count("on_disable")
        assert host.manager.get("alpha").state.name == "ENABLED"

        revoke_inprocess_opt_in("alpha", actor="admin", reason="rollback")

        result = host.reload_changed()

        assert result["changed"] is True
        assert host.manager.get("alpha").state.name == "FAILED"
        assert events_for("alpha").count("on_disable") == disables_before + 1
        assert events_for("alpha").count("on_activate") == 1
        assert host.reload_changed()["changed"] is False

        grant_inprocess_opt_in("alpha", actor="admin", reason="reviewed again")
        assert host.reload_changed()["changed"] is True
        assert host.manager.get("alpha").state.name == "ENABLED"


class TestReloadCommandConvergence:
    @pytest.mark.django_db
    def test_runtime_reload_marks_package_so_watcher_reloads_running_service(self, tmp_path):
        """PM-55：CLI 进程里 reload 完成后控制面代次领先，服务端宿主的 ``reload_changed()`` 能检测到."""

        write_plugin(tmp_path, "alpha", source=_probe_source("v1"), permissions=PERMISSIONS)
        upsert_installation("alpha", version="1.0.0")
        grant_permissions("alpha", list(PERMISSIONS))
        service = RuntimePluginHost(tmp_path, manager=_isolated_manager(), state_backend="db")
        assert service.enable("alpha")["ok"] is True
        service.scan_changes()
        reloads: list[str] = []
        _spy_reloads(service, reloads)
        control = RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK)
        applied = (service.applied_generation, service.applied_permission_generation)
        assert service.reload_changed()["changed"] is False

        code, stdout, stderr = _run("runtime", "reload", "alpha", "--dir", str(tmp_path), "--json")

        assert code == 0, stderr
        assert json.loads(stdout)["ok"] is True
        control.refresh_from_db()
        assert int(control.permission_generation) == applied[1] + 1, "reload 必须留下按包重载标记"
        assert int(control.generation) == applied[0], "只重载一个包，不迫使所有进程做全量 sync"

        result = service.reload_changed()

        assert result["changed"] is True
        assert reloads == ["alpha"], "运行中的服务必须热重载该包"
        assert events_for("alpha").count("on_activate") == 1
        assert service.reload_changed()["changed"] is False
        assert reloads == ["alpha"]

    @pytest.mark.django_db
    def test_runtime_reload_without_control_plane_still_reloads_locally(self, tmp_path, monkeypatch):
        """数据库不可达：reload 标记写不进去也不影响 CLI 进程内的重载结果."""

        from devtools.services import plugin_runtime_ops

        write_plugin(tmp_path, "alpha", source=plugin_source("v1"))
        monkeypatch.setattr(plugin_runtime_ops, "request_package_reload", lambda package_id: None)
        host = RuntimePluginHost(tmp_path, manager=_isolated_manager(), state_backend="file")
        assert host.enable("alpha")["ok"] is True

        result = host.reload("alpha")

        assert result["ok"] is True, result


class TestCliOutputDescribesEffectiveTiming:
    @pytest.mark.django_db
    @pytest.mark.parametrize("action", ["enable", "disable", "reload"])
    def test_runtime_lifecycle_json_states_next_poll(self, tmp_path, action):
        write_plugin(tmp_path, "alpha", source=plugin_source("v1"))
        if action != "enable":
            code, _stdout, stderr = _run("runtime", "enable", "alpha", "--dir", str(tmp_path), "--json")
            assert code == 0, stderr

        code, stdout, stderr = _run("runtime", action, "alpha", "--dir", str(tmp_path), "--json")

        assert code == 0, stderr
        assert json.loads(stdout)["server_apply"] == "next-poll"

    @pytest.mark.django_db
    def test_runtime_lifecycle_human_output_mentions_next_poll(self, tmp_path):
        write_plugin(tmp_path, "alpha", source=plugin_source("v1"))
        for action in ("enable", "disable", "reload"):
            code, stdout, stderr = _run("runtime", action, "alpha", "--dir", str(tmp_path))
            assert code == 0, stderr
            assert "CLI" in stdout, stdout
            assert "轮询周期" in stdout or "poll" in stdout, stdout

    @pytest.mark.django_db
    def test_grant_revoke_and_inprocess_output_state_next_poll(self):
        upsert_installation("acme", version="1.0.0")
        cases = (
            ("grant", ("package", "grant", "acme", "data.read", "--json")),
            ("revoke", ("package", "revoke", "acme", "data.read", "--json")),
            ("inprocess-opt-in", ("package", "inprocess-opt-in", "acme", "--json")),
            ("inprocess-opt-out", ("package", "inprocess-opt-out", "acme", "--json")),
        )
        for name, args in cases:
            code, stdout, _stderr = _run(*args)
            assert code == 0, (name, stdout)
            assert json.loads(stdout)["server_apply"] == "next-poll", name

        for args in (
            ("package", "grant", "acme", "data.read"),
            ("package", "inprocess-opt-in", "acme"),
            ("package", "inprocess-opt-out", "acme"),
        ):
            code, stdout, _stderr = _run(*args)
            assert code == 0, stdout
            assert "轮询周期" in stdout or "poll" in stdout, stdout
