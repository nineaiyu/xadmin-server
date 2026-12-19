# -*- coding: utf-8 -*-
"""插件生命周期并发测试：单插件串行锁与全局锁解耦（回调阻塞不阻塞其他插件）。"""

from __future__ import annotations

import sys
import threading
from typing import Any

import pytest

from common.core.capability import get_capability, reset_capabilities
from common.core.events import reset_event_handlers
from common.core.plugin.container import reset_container
from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.lifecycle import PluginRuntimeManager, PluginState, reset_plugin_manager
from common.core.plugin.lifecycle_loader import unload_plugin_module
from common.core.plugin.permissions import reset_permission_audit_hooks
from common.core.plugin.sandbox import reset_sandbox_manager
from tests.unit.common.plugin._runtime_plugin_fixtures import (
    DEFAULT_CAPABILITY,
    DEFAULT_PERMISSIONS,
    lifecycle_source,
    reset_recorded,
    write_plugin,
)

#: 在 ``on_enable`` 中阻塞等待测试信号的插件源码（模块级 Event 供测试取用）
BLOCKING_SOURCE = """import threading

ENTERED = threading.Event()
RELEASE = threading.Event()


def on_enable(ctx):
    ENTERED.set()
    RELEASE.wait(timeout=5)
"""


def _serial_source() -> str:
    return (
        "import time\n"
        "\n"
        "from tests.unit.common.plugin._runtime_plugin_fixtures import record_event\n"
        f"CAPABILITY = {DEFAULT_CAPABILITY!r}\n"
        "VALUE = 'v1'\n"
        "\n"
        "def register(ctx):\n"
        "    record_event(ctx.package_id, 'register')\n"
        "    ctx.provide_capability(CAPABILITY, lambda: VALUE, replace=True)\n"
        "\n"
        "def on_enable(ctx):\n"
        "    time.sleep(0.01)\n"
        "    record_event(ctx.package_id, 'on_enable')\n"
        "\n"
        "def on_disable(ctx):\n"
        "    time.sleep(0.01)\n"
        "    record_event(ctx.package_id, 'on_disable')\n"
    )


def _drop_runtime_modules() -> None:
    for name in [item for item in list(sys.modules) if item.startswith("_xadmin_runtime_plugin_")]:
        unload_plugin_module(name)


@pytest.fixture(autouse=True)
def _clean_globals():
    _drop_runtime_modules()
    reset_recorded()
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    reset_plugin_manager()
    yield
    _drop_runtime_modules()
    reset_recorded()
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    reset_plugin_manager()


def _start_call(func: Any) -> tuple[threading.Thread, dict[str, Any]]:
    outcome: dict[str, Any] = {}

    def runner() -> None:
        try:
            outcome["result"] = func()
        except Exception as exc:  # noqa: BLE001 测试线程捕获异常供主线程断言
            outcome["error"] = exc

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    return thread, outcome


def test_blocked_callback_does_not_block_other_plugins(tmp_path):
    manager = PluginRuntimeManager()
    root_a = write_plugin(tmp_path / "a", "pkg_a", BLOCKING_SOURCE, permissions=DEFAULT_PERMISSIONS)
    root_b = write_plugin(tmp_path / "b", "pkg_b", lifecycle_source("b"), permissions=DEFAULT_PERMISSIONS)
    root_c = write_plugin(tmp_path / "c", "pkg_c", lifecycle_source("c"), permissions=DEFAULT_PERMISSIONS)
    manager.register(root_a)
    manager.register(root_b)
    manager.load("pkg_a")
    module = sys.modules[manager.get("pkg_a").module_name]

    enable_a = threading.Thread(target=manager.enable, args=("pkg_a",), daemon=True)
    enable_a.start()
    try:
        assert module.ENTERED.wait(timeout=2.0), "插件 A 的 on_enable 未进入阻塞回调"
        probe, outcome = _start_call(
            lambda: (
                manager.get("pkg_b"),
                manager.register(root_c),
                manager.enable("pkg_b"),
                sorted(manager.status_map()),
            )
        )
        probe.join(timeout=2.0)
        assert not probe.is_alive(), "插件 A 回调阻塞期间，其他插件查询 / 操作被管理器全局锁阻塞"
        assert "error" not in outcome, f"其他插件操作异常：{outcome.get('error')!r}"
        get_b, registered_c, enabled_b, keys = outcome["result"]
        assert get_b.state is PluginState.DISCOVERED
        assert registered_c.state is PluginState.DISCOVERED
        assert enabled_b.state is PluginState.ENABLED
        assert keys == ["pkg_a", "pkg_b", "pkg_c"]
    finally:
        module.RELEASE.set()
        enable_a.join(timeout=5.0)
    assert not enable_a.is_alive()
    assert manager.get("pkg_a").state is PluginState.ENABLED


def test_concurrent_enable_disable_same_plugin_serialized(tmp_path):
    manager = PluginRuntimeManager()
    root = write_plugin(tmp_path / "serial", "pkg_serial", _serial_source(), permissions=DEFAULT_PERMISSIONS)
    manager.register(root)
    assert manager.enable("pkg_serial").state is PluginState.ENABLED
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            for _ in range(4):
                assert manager.disable("pkg_serial").state is PluginState.DISABLED
                assert manager.enable("pkg_serial").state is PluginState.ENABLED
        except BaseException as exc:  # noqa: BLE001 汇总线程内断言 / 异常供主线程断言
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20.0)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    status = manager.get("pkg_serial")
    assert status is not None
    assert status.state is PluginState.ENABLED
    assert status.last_error == ""
    assert get_capability(DEFAULT_CAPABILITY)() == "v1"
    assert manager._plugin_locks == {}  # noqa: SLF001


def test_plugin_locks_removed_after_concurrent_operations(tmp_path):
    manager = PluginRuntimeManager()
    root = write_plugin(tmp_path / "locks", "pkg_locks", _serial_source(), permissions=DEFAULT_PERMISSIONS)
    manager.register(root)
    assert manager.enable("pkg_locks").state is PluginState.ENABLED
    errors: list[BaseException] = []
    barrier = threading.Barrier(4)

    def worker() -> None:
        try:
            barrier.wait(timeout=5.0)
            for _ in range(3):
                assert manager.disable("pkg_locks").state is PluginState.DISABLED
                assert manager.enable("pkg_locks").state is PluginState.ENABLED
        except BaseException as exc:  # noqa: BLE001 汇总线程内断言 / 异常供主线程断言
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30.0)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert manager._plugin_locks == {}  # noqa: SLF001
    assert manager.remove("pkg_locks") is True
    assert manager._plugin_locks == {}  # noqa: SLF001
