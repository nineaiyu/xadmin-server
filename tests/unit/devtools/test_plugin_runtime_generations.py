# -*- coding: utf-8 -*-
"""运行时插件激活代次与授权代次拆分：两个 manager 共享 DB 的收敛与局部重载测试."""

from __future__ import annotations

import threading

import pytest
from django.db import connections

from common.core.plugin.container import ServiceContainer
from common.core.plugin.extension_points import ExtensionPointRegistry
from common.core.plugin.lifecycle import PluginRuntimeManager
from common.core.plugin.permissions import PermissionPolicy
from common.core.plugin.sandbox import SandboxManager
from devtools.models import RuntimePluginControl, RuntimePluginState
from devtools.services import plugin_runtime_ops as runtime_ops
from devtools.services.plugin_control_plane import grant_permissions, revoke_permissions
from devtools.services.plugin_runtime_control import CONTROL_ROW_PK
from devtools.services.plugin_runtime_host import RuntimePluginHost
from tests.unit.devtools._plugin_runtime_helpers import (
    build_plugin_archive,
    clean_runtime_globals,  # noqa: F401  autouse 清理进程级单例
    drop_runtime_modules,
    events_for,
    plugin_source,
    records_for,
    write_plugin,
)


def _activation_source(value: str) -> str:
    """在标准生命周期示例上追加 ``on_activate`` 计数回调。"""

    return (
        plugin_source(value)
        + "\ndef on_activate(ctx):\n"
        + "    record_event(ctx.package_id, 'on_activate', value=VALUE)\n"
        + "\ndef on_deactivate(ctx):\n"
        + "    record_event(ctx.package_id, 'on_deactivate', value=VALUE)\n"
    )


def _isolated_manager() -> PluginRuntimeManager:
    """构造注册表 / 容器 / 沙箱彼此隔离的管理器，模拟两个运行进程共享同一 DB."""

    return PluginRuntimeManager(
        container=ServiceContainer(),
        extension_registry=ExtensionPointRegistry(),
        sandbox_manager=SandboxManager(),
        permission_policy=PermissionPolicy(),
    )


def _spy_reloads(manager: PluginRuntimeManager, calls: list[str]) -> None:
    original = manager.reload

    def _reload(package_id: str):
        calls.append(package_id)
        return original(package_id)

    manager.reload = _reload  # type: ignore[method-assign]


def _count(package_id: str, event: str) -> int:
    return events_for(package_id).count(event)


@pytest.mark.django_db
def test_grant_revoke_reloads_only_affected_package_without_reactivation(tmp_path):
    write_plugin(tmp_path, "alpha", source=_activation_source("alpha-v1"))
    write_plugin(tmp_path, "beta", source=_activation_source("beta-v1"))
    manager_a = _isolated_manager()
    manager_b = _isolated_manager()
    host_a = RuntimePluginHost(tmp_path, manager=manager_a, state_backend="db")
    host_b = RuntimePluginHost(tmp_path, manager=manager_b, state_backend="db")
    reloads_a: list[str] = []
    reloads_b: list[str] = []
    _spy_reloads(manager_a, reloads_a)
    _spy_reloads(manager_b, reloads_b)

    assert host_a.enable("alpha")["ok"] is True
    assert _count("alpha", "on_activate") == 1
    assert host_a.enable("beta")["ok"] is True
    assert _count("alpha", "on_activate") == 1
    assert _count("beta", "on_activate") == 1

    # 第二个 manager 首次同步：同一激活代次已由 A 申领，不能再执行 on_activate。
    host_b.sync()
    assert _count("alpha", "on_activate") == 1
    assert _count("beta", "on_activate") == 1

    reloads_a.clear()
    reloads_b.clear()
    control = RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK)
    activation_generation = int(control.generation)
    permission_generation = int(control.permission_generation)

    grant_permissions("alpha", ["service.register"])
    control.refresh_from_db()
    assert int(control.generation) == activation_generation
    assert int(control.permission_generation) == permission_generation + 1

    synced_a = host_a.sync()
    assert synced_a["reloaded"] == ["alpha"]
    assert synced_a["activated"] == []
    assert reloads_a == ["alpha"]
    assert _count("alpha", "on_activate") == 1
    assert _count("beta", "on_activate") == 1

    synced_b = host_b.sync()
    assert synced_b["reloaded"] == ["alpha"]
    assert synced_b["activated"] == []
    assert reloads_b == ["alpha"]
    assert _count("alpha", "on_activate") == 1
    assert _count("beta", "on_activate") == 1

    reloads_a.clear()
    reloads_b.clear()
    revoke_permissions("alpha", ["service.register"])
    control.refresh_from_db()
    assert int(control.generation) == activation_generation
    assert synced_b["permission_generations"]["alpha"] == int(control.permission_generation) - 1

    synced_a = host_a.sync()
    assert synced_a["reloaded"] == ["alpha"]
    assert synced_a["activated"] == []
    assert _count("alpha", "on_activate") == 1
    assert _count("beta", "on_activate") == 1


@pytest.mark.django_db
def test_disable_then_enable_claims_new_activation_once_per_manager(tmp_path):
    write_plugin(tmp_path, "alpha", source=_activation_source("alpha-v1"))
    manager_a = _isolated_manager()
    host_a = RuntimePluginHost(tmp_path, manager=manager_a, state_backend="db")

    assert host_a.enable("alpha")["ok"] is True
    assert _count("alpha", "on_activate") == 1
    disabled = host_a.disable("alpha")
    assert disabled["ok"] is True
    assert _count("alpha", "on_deactivate") == 1

    # 重新启用会推进激活代次；DB 激活申领已随停用重置，能再激活一次。
    assert host_a.enable("alpha")["ok"] is True
    assert _count("alpha", "on_activate") == 2
    assert host_a.manager.get("alpha").state.name == "ENABLED"


@pytest.mark.django_db
def test_upgrade_after_permission_bump_keeps_activation_and_uses_new_code(tmp_path):
    staging = tmp_path / "staging"
    v1 = write_plugin(staging, "alpha", version="0.1.0", source=_activation_source("v1"))
    host = RuntimePluginHost(tmp_path / "runtime", manager=_isolated_manager(), state_backend="db")
    grant_permissions("alpha", ["service.register"])
    installed = host.install_archive(
        build_plugin_archive(v1, tmp_path / "archives" / "alpha-0.1.0.xadminpkg"), enable=True
    )
    assert installed["ok"] is True, installed
    assert _count("alpha", "on_activate") == 1

    grant_permissions("alpha", ["service.register"])
    synced = host.sync()
    assert synced["reloaded"] == ["alpha"]
    assert _count("alpha", "on_activate") == 1

    v2 = write_plugin(staging, "alpha-v2", version="0.2.0", source=_activation_source("v2"))
    manifest_path = v2 / "xadmin.json"
    manifest_path.write_text(
        manifest_path.read_text(encoding="utf-8").replace('"alpha-v2"', '"alpha"'), encoding="utf-8"
    )
    upgraded = host.upgrade_archive(build_plugin_archive(v2, tmp_path / "archives" / "alpha-0.2.0.xadminpkg"))
    assert upgraded["ok"] is True, upgraded
    assert host.manager.get("alpha").version == "0.2.0"
    assert records_for("alpha", "on_enable")[-1]["value"] == "v2"
    assert _count("alpha", "on_activate") == 2
    assert records_for("alpha", "on_activate")[-1]["value"] == "v2"


@pytest.mark.django_db
def test_force_install_new_version_claims_activation_once(tmp_path):
    staging = tmp_path / "staging"
    v1 = write_plugin(staging, "alpha", version="0.1.0", source=_activation_source("v1"))
    host = RuntimePluginHost(tmp_path / "runtime", manager=_isolated_manager(), state_backend="db")
    grant_permissions("alpha", ["service.register"])
    installed = host.install_archive(
        build_plugin_archive(v1, tmp_path / "archives" / "alpha-0.1.0.xadminpkg"), enable=True
    )
    assert installed["ok"] is True, installed
    assert _count("alpha", "on_activate") == 1

    v2 = write_plugin(staging, "alpha-v2", version="0.2.0", source=_activation_source("v2"))
    manifest_path = v2 / "xadmin.json"
    manifest_path.write_text(
        manifest_path.read_text(encoding="utf-8").replace('"alpha-v2"', '"alpha"'), encoding="utf-8"
    )
    archive_v2 = build_plugin_archive(v2, tmp_path / "archives" / "alpha-0.2.0.xadminpkg")
    forced = host.install_archive(archive_v2, overwrite=True, enable=True)
    assert forced["ok"] is True, forced
    assert host.manager.get("alpha").version == "0.2.0"
    assert _count("alpha", "on_activate") == 2
    assert records_for("alpha", "on_activate")[-1]["value"] == "v2"

    same_version = host.install_archive(archive_v2, overwrite=True, enable=True)
    assert same_version["ok"] is True, same_version
    assert _count("alpha", "on_activate") == 2


@pytest.mark.django_db
@pytest.mark.parametrize("action", ["upgrade", "force"])
def test_fresh_manager_archive_upgrade_claims_new_activation_and_runs_v2(tmp_path, action):
    """新进程没有内存中的 previous_status，也必须从持久化版本判断升级并推进激活代次."""

    staging = tmp_path / "staging"
    runtime_root = tmp_path / "runtime"
    v1 = write_plugin(staging, "alpha", version="0.1.0", source=_activation_source("v1"))
    host_a = RuntimePluginHost(runtime_root, manager=_isolated_manager(), state_backend="db")
    grant_permissions("alpha", ["service.register"])
    first = host_a.install_archive(
        build_plugin_archive(v1, tmp_path / "archives" / "alpha-0.1.0.xadminpkg"), enable=True
    )
    assert first["ok"] is True, first
    assert _count("alpha", "on_activate") == 1

    v2 = write_plugin(staging, "alpha-v2", version="0.2.0", source=_activation_source("v2"))
    manifest_path = v2 / "xadmin.json"
    manifest_path.write_text(
        manifest_path.read_text(encoding="utf-8").replace('"alpha-v2"', '"alpha"'), encoding="utf-8"
    )
    archive_v2 = build_plugin_archive(v2, tmp_path / "archives" / "alpha-0.2.0.xadminpkg")
    before = int(RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).generation)

    drop_runtime_modules()
    host_b = RuntimePluginHost(runtime_root, manager=_isolated_manager(), state_backend="db")
    if action == "upgrade":
        installed = host_b.upgrade_archive(archive_v2)
    else:
        installed = host_b.install_archive(archive_v2, overwrite=True, enable=True)
    assert installed["ok"] is True, installed
    assert int(RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).generation) == before + 1
    assert host_b.manager.get("alpha").version == "0.2.0"
    assert host_b.manager.get("alpha").state.name == "ENABLED"
    assert _count("alpha", "on_activate") == 2
    assert records_for("alpha", "on_activate")[-1]["value"] == "v2"


@pytest.mark.django_db(transaction=True)
def test_enable_reload_disable_wait_for_control_plane_lock(tmp_path, monkeypatch):
    write_plugin(tmp_path, "alpha", source=_activation_source("alpha-v1"))
    host = RuntimePluginHost(tmp_path, manager=_isolated_manager(), state_backend="db")
    real_lock = runtime_ops.control_plane_lock
    owners: list[str] = []

    def _short_lock(owner: str, **kwargs):
        owners.append(owner)
        kwargs.setdefault("timeout", 0.2)
        return real_lock(owner, **kwargs)

    monkeypatch.setattr(runtime_ops, "control_plane_lock", _short_lock)

    def _contended(action):
        entered = threading.Event()
        finish = threading.Event()

        def _hold():
            try:
                with real_lock("contender", lease_seconds=30):
                    entered.set()
                    finish.wait(10)
            finally:
                connections.close_all()

        thread = threading.Thread(target=_hold)
        thread.start()
        assert entered.wait(5)
        try:
            return action()
        finally:
            finish.set()
            thread.join(10)

    blocked = _contended(lambda: host.enable("alpha"))
    assert blocked["ok"] is False, blocked
    assert blocked["problems"][0]["code"] == "XADM-PKG-409"
    assert not host.manager.get("alpha")
    enabled = host.enable("alpha")
    assert enabled["ok"] is True, enabled
    assert owners[-1] == "enable:alpha"

    before_reload = host.manager.get("alpha").restart_count
    blocked = _contended(lambda: host.reload("alpha"))
    assert blocked["ok"] is False and blocked["problems"][0]["code"] == "XADM-PKG-409"
    assert host.manager.get("alpha").restart_count == before_reload
    reloaded = host.reload("alpha")
    assert reloaded["ok"] is True, reloaded
    assert host.manager.get("alpha").restart_count == before_reload + 1
    assert owners[-1] == "reload:alpha"

    blocked = _contended(lambda: host.disable("alpha"))
    assert blocked["ok"] is False and blocked["problems"][0]["code"] == "XADM-PKG-409"
    disabled = host.disable("alpha")
    assert disabled["ok"] is True, disabled
    assert host.manager.get("alpha").state.value != "enabled"
    assert owners[-1] == "disable:alpha"


@pytest.mark.django_db(transaction=True)
def test_concurrent_enable_serializes_and_keeps_both_packages(tmp_path):
    write_plugin(tmp_path, "alpha", source=_activation_source("alpha-v1"))
    write_plugin(tmp_path, "beta", source=_activation_source("beta-v1"))
    host_a = RuntimePluginHost(tmp_path, manager=_isolated_manager(), state_backend="db")
    host_b = RuntimePluginHost(tmp_path, manager=_isolated_manager(), state_backend="db")
    barrier = threading.Barrier(2)
    results: dict[str, dict] = {}

    def _enable(host: RuntimePluginHost, package_id: str):
        try:
            barrier.wait(10)
            results[package_id] = host.enable(package_id)
        finally:
            connections.close_all()

    threads = [
        threading.Thread(target=_enable, args=(host_a, "alpha")),
        threading.Thread(target=_enable, args=(host_b, "beta")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert results["alpha"]["ok"] is True, results
    assert results["beta"]["ok"] is True, results
    summary = host_a.sync()
    assert summary["ok"] is True, summary
    enabled = set(RuntimePluginState.objects.filter(enabled=True).values_list("package_id", flat=True))
    assert enabled == {"alpha", "beta"}
    assert all(host_a.manager.get(package_id).state.value == "enabled" for package_id in ("alpha", "beta"))
