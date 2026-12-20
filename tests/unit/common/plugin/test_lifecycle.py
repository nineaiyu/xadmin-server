# -*- coding: utf-8 -*-
"""插件生命周期管理器（common.core.plugin.lifecycle）单元测试。

覆盖状态机、回调顺序、失败隔离、生命周期钩子 / 事件 / 审计观测、热重载与热更新回滚、
subprocess 模式、树懒/声明式插件与运行时健康快照。
"""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from common.core.capability import get_capability, reset_capabilities
from common.core.events import reset_event_handlers
from common.core.package import PackageManifest
from common.core.plugin.container import ServiceContainer, reset_container
from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.lifecycle import (
    PLUGIN_MODULE_FILENAME,
    InvalidPluginTransitionError,
    PluginDescriptor,
    PluginLoadError,
    PluginNotFoundError,
    PluginRegistrationError,
    PluginRuntimeManager,
    PluginState,
    PluginStatus,
    PluginValidationError,
    can_transition,
    ensure_transition,
    get_plugin_manager,
    reset_default_plugin_manager,
    reset_plugin_manager,
    set_default_plugin_manager,
)
from common.core.plugin.lifecycle_loader import unload_plugin_module
from common.core.plugin.lifecycle_models import apply_descriptor_status, status_from_descriptor
from common.core.plugin.permissions import PermissionPolicy, reset_permission_audit_hooks
from common.core.plugin.sandbox import reset_sandbox_manager
from common.core.plugin.standard_points import LIFECYCLE_HOOK_POINT
from tests.unit.common.plugin._runtime_plugin_fixtures import (
    DEFAULT_CAPABILITY,
    DEFAULT_PERMISSIONS,
    HOOK_PERMISSIONS,
    events_for,
    lifecycle_source,
    records_for,
    reset_recorded,
    write_manifest,
    write_plugin,
    write_plugin_source,
)

PACKAGE_ID = "acme_rt"


def _drop_runtime_modules():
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


def _plugin_dir(tmp_path, package_id=PACKAGE_ID, *, sub="p1", value="v1", permissions=DEFAULT_PERMISSIONS, **kwargs):
    root = tmp_path / sub
    requires = kwargs.pop("requires", ())
    apps = kwargs.pop("apps", ())
    version = kwargs.pop("version", "1.0.0")
    sandbox = kwargs.pop("sandbox", None)
    if "source" in kwargs:
        source = kwargs.pop("source")
    else:
        source = lifecycle_source(value, **kwargs)
    return write_plugin(
        root,
        package_id,
        source,
        version=version,
        permissions=permissions,
        requires=requires,
        apps=apps,
        sandbox=sandbox,
    )


def _stateful_source(value, *, raise_in=""):
    raise_register = "raise RuntimeError('register boom')" if raise_in == "register" else ""
    raise_enable = "raise RuntimeError('on_enable boom')" if raise_in == "on_enable" else ""
    return f"""from tests.unit.common.plugin._runtime_plugin_fixtures import record_event

VALUE = {value!r}
STATE = []


def register(ctx):
    record_event(ctx.package_id, 'register', value=VALUE)
    {raise_register}
    STATE.append(VALUE)
    ctx.provide_capability({DEFAULT_CAPABILITY!r}, lambda: VALUE, replace=True)


def on_load(ctx):
    record_event(ctx.package_id, 'on_load', value=VALUE)


def on_enable(ctx):
    record_event(ctx.package_id, 'on_enable', value=VALUE)
    {raise_enable}


def on_disable(ctx):
    record_event(ctx.package_id, 'on_disable', value=VALUE)


def on_unload(ctx):
    record_event(ctx.package_id, 'on_unload', value=VALUE)
"""


def _system_exit_source(*, raise_in):
    lines = [
        "from tests.unit.common.plugin._runtime_plugin_fixtures import record_event",
        "",
        "def register(ctx):",
        "    record_event(ctx.package_id, 'register')",
    ]
    lines.append("    raise SystemExit(3)" if raise_in == "register" else "    pass")
    lines.extend(["", "def on_load(ctx):", "    record_event(ctx.package_id, 'on_load')"])
    lines.append("    raise SystemExit(3)" if raise_in == "on_load" else "    pass")
    lines.extend(["", "def on_enable(ctx):", "    record_event(ctx.package_id, 'on_enable')"])
    lines.append("    raise SystemExit(3)" if raise_in == "on_enable" else "    pass")
    return "\n".join(lines) + "\n"


def _callbacks(package_id=PACKAGE_ID):
    ignored = {"handle_hook", "hook"}
    return [event for event in events_for(package_id) if event not in ignored]


def _sys_module_names(package_id=PACKAGE_ID):
    prefix = f"_xadmin_runtime_plugin_{package_id}_"
    return sorted(name for name in sys.modules if name.startswith(prefix))


class TestStateMachine:
    def test_allowed_and_blocked_transitions(self):
        assert can_transition(PluginState.DISCOVERED, PluginState.LOADED) is True
        assert can_transition(PluginState.DISCOVERED, PluginState.DISABLED) is False
        assert can_transition(PluginState.LOADED, PluginState.ENABLED) is True
        assert can_transition(PluginState.LOADED, PluginState.DISABLED) is False
        assert can_transition(PluginState.ENABLED, PluginState.DISABLED) is True
        assert can_transition(PluginState.ENABLED, PluginState.LOADED) is False
        assert can_transition(PluginState.DISABLED, PluginState.ENABLED) is True
        assert can_transition(PluginState.DISABLED, PluginState.LOADED) is True
        assert can_transition(PluginState.FAILED, PluginState.LOADED) is True
        assert can_transition(PluginState.FAILED, PluginState.ENABLED) is False

    def test_ensure_transition_raises_with_context(self):
        ensure_transition("acme", PluginState.DISCOVERED, PluginState.LOADED)
        with pytest.raises(InvalidPluginTransitionError) as exc_info:
            ensure_transition("acme", PluginState.DISCOVERED, PluginState.DISABLED)
        exc = exc_info.value
        assert exc.package_id == "acme"
        assert exc.current is PluginState.DISCOVERED
        assert exc.target is PluginState.DISABLED
        assert "discovered -> disabled" in str(exc)

    def test_plugin_state_string_enum(self):
        assert PluginState.ENABLED == "enabled"
        assert str(PluginState.FAILED) == "failed"


class TestRegisterAndValidation:
    def test_register_creates_discovered_status(self, tmp_path):
        root = _plugin_dir(tmp_path)
        manager = PluginRuntimeManager()
        status = manager.register(root)
        assert isinstance(status, PluginStatus)
        assert status.package_id == PACKAGE_ID
        assert status.version == "1.0.0"
        assert status.state is PluginState.DISCOVERED
        assert status.path == str(root)
        assert status.mode == "inprocess"
        assert status.permissions == DEFAULT_PERMISSIONS
        assert status.sandbox["mode"] == "inprocess"
        assert status.loaded_at == ""
        assert status.last_error == ""
        assert manager.list_plugins() == [status]
        assert manager.get(PACKAGE_ID) == status
        status.version = "mutated"
        assert manager.get(PACKAGE_ID).version == "1.0.0"

    def test_register_accepts_manifest_object_with_metadata_module(self, tmp_path):
        write_manifest(tmp_path, PACKAGE_ID)
        manifest = PackageManifest(id=PACKAGE_ID, name="Acme", version="2.0.0", root=tmp_path)
        manager = PluginRuntimeManager()
        status = manager.register(manifest, module="custom.py", metadata={"origin": "test"})
        assert status.version == "2.0.0"
        assert status.path == str(tmp_path)
        assert status.metadata == {"origin": "test"}
        assert manager.describe(PACKAGE_ID)["metadata"] == {"origin": "test"}

    def test_register_validation_failure_raises_with_problem_codes(self, tmp_path):
        root = tmp_path / "bad"
        write_manifest(root, PACKAGE_ID, host=">=99")
        manager = PluginRuntimeManager()
        with pytest.raises(PluginValidationError) as exc_info:
            manager.register(root)
        exc = exc_info.value
        assert isinstance(exc, ValueError)
        assert "XADM-PKG-206" in exc.codes
        assert exc.code == "XADM-PKG-206"
        assert manager.get(PACKAGE_ID) is None

    def test_register_invalid_manifest_version_raises_validation_error(self, tmp_path):
        root = tmp_path / "badver"
        write_manifest(root, PACKAGE_ID, version="not-a-version")
        manager = PluginRuntimeManager()
        with pytest.raises(PluginValidationError) as exc_info:
            manager.register(root)
        assert "XADM-PKG-103" in exc_info.value.codes

    def test_duplicate_package_id_fails_fast(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path, sub="p1"))
        with pytest.raises(PluginRegistrationError) as exc_info:
            manager.register(_plugin_dir(tmp_path, sub="p2"))
        assert exc_info.value.code == "XADM-PKG-201"
        assert exc_info.value.package_id == PACKAGE_ID

    def test_missing_manifest_failure_has_manifest_problem_code(self, tmp_path):
        manager = PluginRuntimeManager()
        with pytest.raises(ValueError) as exc_info:
            manager.register(tmp_path / "absent")
        assert getattr(exc_info.value, "code", "") == "XADM-PKG-101"

    def test_unsupported_source_type_message_is_chinese_and_bilingual(self):
        manager = PluginRuntimeManager()
        with pytest.raises(TypeError) as exc_info:
            manager.register(123)  # type: ignore[arg-type]
        message = str(exc_info.value)
        assert "不支持的插件来源类型" in message
        assert "unsupported plugin source" in message

    def test_not_found_operations_raise(self):
        manager = PluginRuntimeManager()
        for operation in (manager.load, manager.enable, manager.disable, manager.unload, manager.reload):
            with pytest.raises(PluginNotFoundError):
                operation("absent")
        with pytest.raises(PluginNotFoundError):
            manager.update("absent", "nowhere")
        with pytest.raises(PluginNotFoundError):
            manager.describe("absent")
        assert manager.remove("absent") is False
        assert manager.unregister("absent") is False


class TestLifecycleFlow:
    def test_full_lifecycle_and_callback_order(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path))
        assert manager.load(PACKAGE_ID).state is PluginState.LOADED
        assert _callbacks() == ["on_load"]
        assert manager.enable(PACKAGE_ID).state is PluginState.ENABLED
        assert _callbacks() == ["on_load", "register", "on_enable"]
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"
        assert manager.disable(PACKAGE_ID).state is PluginState.DISABLED
        assert _callbacks()[-1] == "on_disable"
        assert get_capability(DEFAULT_CAPABILITY) is None
        assert manager.enable(PACKAGE_ID).state is PluginState.ENABLED
        assert _callbacks()[-2:] == ["register", "on_enable"]
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"
        assert manager.unload(PACKAGE_ID).state is PluginState.DISCOVERED
        assert _callbacks()[-1] == "on_unload"
        assert get_capability(DEFAULT_CAPABILITY) is None
        assert _sys_module_names() == []
        assert manager.remove(PACKAGE_ID) is True
        assert manager.get(PACKAGE_ID) is None
        assert manager.remove(PACKAGE_ID) is False

    def test_handle_hook_receives_transitions(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path))
        manager.load(PACKAGE_ID)
        manager.enable(PACKAGE_ID)
        hooks = [(item["hook"], item["state"]) for item in records_for(PACKAGE_ID, "handle_hook")]
        assert ("load", "loaded") in hooks
        assert ("enable", "enabled") in hooks

    def test_idempotent_operations(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path))
        assert manager.unload(PACKAGE_ID).state is PluginState.DISCOVERED
        manager.load(PACKAGE_ID)
        assert _callbacks() == ["on_load"]
        assert manager.load(PACKAGE_ID).state is PluginState.LOADED
        assert _callbacks() == ["on_load"]
        manager.enable(PACKAGE_ID)
        assert manager.enable(PACKAGE_ID).state is PluginState.ENABLED
        assert _callbacks() == ["on_load", "register", "on_enable"]
        manager.disable(PACKAGE_ID)
        assert manager.disable(PACKAGE_ID).state is PluginState.DISABLED

    def test_disable_clears_context_and_registered_counts_do_not_accumulate(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path))
        manager.enable(PACKAGE_ID)
        first_context = manager._records[PACKAGE_ID].context  # noqa: SLF001 测试核验上下文重建
        assert first_context is not None
        assert manager.describe(PACKAGE_ID)["registered"]["capabilities"] == 1

        manager.disable(PACKAGE_ID)
        assert manager._records[PACKAGE_ID].context is None  # noqa: SLF001 禁用后置空上下文
        assert "registered" not in manager.describe(PACKAGE_ID)
        manager.load(PACKAGE_ID)
        assert manager._records[PACKAGE_ID].context is None  # noqa: SLF001 disabled -> load 不重建上下文
        manager.enable(PACKAGE_ID)
        second_context = manager._records[PACKAGE_ID].context  # noqa: SLF001 下次启用新建上下文
        assert second_context is not None
        assert second_context is not first_context
        # 计数按单个启用周期归零重新累计，不跨启用周期叠加
        assert manager.describe(PACKAGE_ID)["registered"]["capabilities"] == 1
        manager.unload(PACKAGE_ID)

    def test_transition_error_exposes_canonical_and_alias_fields(self):
        with pytest.raises(InvalidPluginTransitionError) as exc_info:
            ensure_transition("acme", PluginState.DISCOVERED, PluginState.DISABLED)
        exc = exc_info.value
        assert exc.current_state is PluginState.DISCOVERED
        assert exc.target_state is PluginState.DISABLED
        assert exc.current is exc.current_state
        assert exc.target is exc.target_state
        assert "插件 acme 状态迁移非法" in str(exc)

    def test_enable_from_discovered_auto_loads(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path))
        status = manager.enable(PACKAGE_ID)
        assert status.state is PluginState.ENABLED
        assert _callbacks() == ["on_load", "register", "on_enable"]

    def test_invalid_transitions_raise(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path))
        with pytest.raises(InvalidPluginTransitionError):
            manager.disable(PACKAGE_ID)
        manager.load(PACKAGE_ID)
        with pytest.raises(InvalidPluginTransitionError):
            manager.disable(PACKAGE_ID)
        manager.enable(PACKAGE_ID)
        with pytest.raises(InvalidPluginTransitionError):
            manager.load(PACKAGE_ID)

    def test_disabled_to_loaded_and_failed_retry(self, tmp_path):
        manager = PluginRuntimeManager()
        root = _plugin_dir(tmp_path)
        manager.register(root)
        manager.enable(PACKAGE_ID)
        manager.disable(PACKAGE_ID)
        status = manager.load(PACKAGE_ID)
        assert status.state is PluginState.LOADED
        assert _callbacks() == ["on_load", "register", "on_enable", "on_disable"]

    def test_declarative_plugin_without_module_file(self, tmp_path):
        root = tmp_path / "declarative"
        write_manifest(root, "acme_declarative")
        manager = PluginRuntimeManager()
        manager.register(root)
        manager.load("acme_declarative")
        status = manager.enable("acme_declarative")
        assert status.state is PluginState.ENABLED
        assert status.module_name == ""
        assert status.module_path == ""
        assert manager.describe("acme_declarative")["registered"]["services"] == 0
        assert manager.unload("acme_declarative").state is PluginState.DISCOVERED

    def test_entry_module_discovery_order(self, tmp_path):
        manager = PluginRuntimeManager()
        # <root>/<package_id>/plugin.py
        nested = tmp_path / "nested"
        write_manifest(nested, "acme_nested")
        write_plugin_source(nested, lifecycle_source("nested"), rel="acme_nested/plugin.py")
        manager.register(nested)
        status = manager.load("acme_nested")
        assert status.module_path.endswith(str(Path("acme_nested") / "plugin.py"))

        # <root>/<backend.apps[0]>/plugin.py
        app_root = tmp_path / "appdir"
        write_manifest(app_root, "acme_appdir", apps=("demoapp",), permissions=DEFAULT_PERMISSIONS)
        write_plugin_source(app_root, lifecycle_source("app"), rel="demoapp/plugin.py")
        manager.register(app_root)
        status = manager.load("acme_appdir")
        assert status.module_path.endswith(str(Path("demoapp") / "plugin.py"))

        # 显式 module 优先于 plugin.py
        custom_root = tmp_path / "custom"
        write_manifest(custom_root, "acme_custom", permissions=DEFAULT_PERMISSIONS)
        write_plugin_source(custom_root, lifecycle_source("default"), rel="plugin.py")
        write_plugin_source(custom_root, lifecycle_source("custom"), rel="custom_entry.py")
        manager.register(custom_root, module="custom_entry.py")
        manager.enable("acme_custom")
        assert get_capability(DEFAULT_CAPABILITY)() == "custom"

    def test_explicit_missing_module_fails_load(self, tmp_path):
        root = tmp_path / "missing_entry"
        write_manifest(root, PACKAGE_ID)
        manager = PluginRuntimeManager()
        manager.register(root, module="missing.py")
        with pytest.raises(PluginLoadError) as exc_info:
            manager.load(PACKAGE_ID)
        assert exc_info.value.stage == "load"
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.FAILED
        assert "missing.py" in status.last_error


class TestFailureIsolation:
    def test_import_error_marks_failed_and_isolates_other_plugins(self, tmp_path):
        manager = PluginRuntimeManager()
        broken = _plugin_dir(tmp_path, package_id="acme_broken", sub="broken", source="def broken(:\n")
        healthy = _plugin_dir(tmp_path, package_id="acme_healthy", sub="healthy", value="healthy")
        manager.register(broken)
        manager.register(healthy)
        with pytest.raises(PluginLoadError):
            manager.load("acme_broken")
        broken_status = manager.get("acme_broken")
        assert broken_status.state is PluginState.FAILED
        assert broken_status.last_error
        assert _sys_module_names("acme_broken") == []
        with pytest.raises(InvalidPluginTransitionError):
            manager.enable("acme_broken")

        manager.enable("acme_healthy")
        assert manager.get("acme_healthy").state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() == "healthy"

        # failed 可经 load 重试 / unload 回 discovered
        assert manager.unload("acme_broken").state is PluginState.DISCOVERED
        write_plugin_source(broken, lifecycle_source("fixed"), rel=PLUGIN_MODULE_FILENAME)
        assert manager.load("acme_broken").state is PluginState.LOADED

    def test_failed_retry_can_recover(self, tmp_path):
        manager = PluginRuntimeManager()
        root = tmp_path / "retry"
        write_manifest(root, PACKAGE_ID)
        write_plugin_source(root, "syntax error here(")
        manager.register(root)
        with pytest.raises(PluginLoadError):
            manager.load(PACKAGE_ID)
        assert manager.get(PACKAGE_ID).state is PluginState.FAILED
        write_plugin_source(root, lifecycle_source("recovered"))
        status = manager.load(PACKAGE_ID)
        assert status.state is PluginState.LOADED
        assert _callbacks() == ["on_load"]

    def test_on_load_failure_cleans_context_and_module(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path, raise_in="on_load"))
        with pytest.raises(PluginLoadError) as exc_info:
            manager.load(PACKAGE_ID)
        assert "on_load" in str(exc_info.value)
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.FAILED
        assert "on_load boom" in status.last_error
        assert status.module_name == ""
        assert _sys_module_names() == []

    def test_register_callback_failure_rolls_back_enable(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path, package_id="acme_enable_fail", raise_in="register"))
        manager.register(_plugin_dir(tmp_path, package_id="acme_ok", sub="ok", value="ok"))
        with pytest.raises(PluginLoadError) as exc_info:
            manager.enable("acme_enable_fail")
        assert exc_info.value.stage == "enable"
        status = manager.get("acme_enable_fail")
        assert status.state is PluginState.FAILED
        assert "register boom" in status.last_error
        assert get_capability(DEFAULT_CAPABILITY) is None
        assert _sys_module_names("acme_enable_fail") == []

        assert manager.enable("acme_ok").state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() == "ok"

    def test_on_enable_failure_rolls_back(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path, raise_in="on_enable"))
        with pytest.raises(PluginLoadError):
            manager.enable(PACKAGE_ID)
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.FAILED
        assert get_capability(DEFAULT_CAPABILITY) is None
        assert _sys_module_names() == []

    def test_on_disable_failure_is_isolated_and_cleanup_still_runs(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path, raise_in="on_disable"))
        manager.enable(PACKAGE_ID)
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"
        status = manager.disable(PACKAGE_ID)
        assert status.state is PluginState.DISABLED
        assert "on_disable boom" in status.last_error
        assert get_capability(DEFAULT_CAPABILITY) is None
        assert manager.enable(PACKAGE_ID).state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"

    def test_on_unload_failure_is_isolated_and_cleanup_still_runs(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path, raise_in="on_unload"))
        manager.enable(PACKAGE_ID)
        status = manager.unload(PACKAGE_ID)
        assert status.state is PluginState.DISCOVERED
        assert "on_unload boom" in status.last_error
        assert get_capability(DEFAULT_CAPABILITY) is None
        assert _sys_module_names() == []

    def test_plugin_handle_hook_failure_is_isolated(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path, handle_hook_raises=True))
        assert manager.load(PACKAGE_ID).state is PluginState.LOADED
        assert manager.enable(PACKAGE_ID).state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"


class TestLifecycleObservations:
    def test_hooks_events_audit_and_last_transition(self, tmp_path):
        manager = PluginRuntimeManager()
        hook_payloads = []
        audit_payloads = []
        events = []
        manager.extension_registry.register(
            LIFECYCLE_HOOK_POINT,
            "host.lifecycle.audit",
            lambda payload: hook_payloads.append(payload),
            priority=10,
            package="host",
        )

        def audit_hook(payload):
            audit_payloads.append(payload)

        manager.register_lifecycle_audit_hook(audit_hook)
        from common.core.events import register_event_handler

        register_event_handler("core.plugin.lifecycle", events.append)

        manager.register(_plugin_dir(tmp_path))
        manager.load(PACKAGE_ID)
        manager.enable(PACKAGE_ID)
        manager.disable(PACKAGE_ID)
        manager.enable(PACKAGE_ID)
        manager.unload(PACKAGE_ID)

        actions = [payload["hook"] for payload in hook_payloads]
        assert actions == ["load", "enable", "disable", "enable", "unload"]
        assert [payload["state"] for payload in hook_payloads] == [
            "loaded",
            "enabled",
            "disabled",
            "enabled",
            "discovered",
        ]
        assert all(payload["package_id"] == PACKAGE_ID for payload in hook_payloads)
        assert all(payload["version"] == "1.0.0" for payload in hook_payloads)
        assert audit_payloads == hook_payloads
        assert len(events) == 5
        assert events[0].name == "core.plugin.lifecycle"
        assert events[0].source == "xadmin"
        assert events[0].version == "1"
        assert events[0].payload["hook"] == "load"
        assert manager.last_transition == {
            "hook": "unload",
            "package_id": PACKAGE_ID,
            "version": "1.0.0",
            "state": "discovered",
        }

        assert manager.unregister_lifecycle_audit_hook(audit_hook) is True
        assert manager.unregister_lifecycle_audit_hook(audit_hook) is False
        manager.register_lifecycle_audit_hook(audit_hook)
        with pytest.raises(ValueError) as exc_info:
            manager.register_lifecycle_audit_hook(audit_hook)
        assert "已登记" in str(exc_info.value)
        assert "already registered" in str(exc_info.value)

    def test_broken_hook_audit_event_handlers_do_not_block_transitions(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.extension_registry.register(
            LIFECYCLE_HOOK_POINT,
            "host.broken.hook",
            lambda payload: _boom("hook"),
            package="host",
        )

        def broken_audit(payload):
            raise RuntimeError("audit boom")

        def broken_event(event):
            raise RuntimeError("event boom")

        manager.register_lifecycle_audit_hook(broken_audit)
        from common.core.events import register_event_handler

        register_event_handler("core.plugin.lifecycle", broken_event)
        manager.register(_plugin_dir(tmp_path))
        assert manager.load(PACKAGE_ID).state is PluginState.LOADED
        assert manager.enable(PACKAGE_ID).state is PluginState.ENABLED
        assert manager.get(PACKAGE_ID).last_error == ""

    def test_plugin_registered_lifecycle_hook_receives_transitions(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path, permissions=HOOK_PERMISSIONS, register_hook=True))
        manager.enable(PACKAGE_ID)
        manager.disable(PACKAGE_ID)
        manager.unload(PACKAGE_ID)
        hook_records = records_for(PACKAGE_ID, "hook")
        assert [item["hook"] for item in hook_records] == ["enable"]

    def test_audit_hooks_are_copied_per_callback(self, tmp_path):
        manager = PluginRuntimeManager()
        received = []
        manager.register_lifecycle_audit_hook(received.append)
        manager.register(_plugin_dir(tmp_path))
        manager.load(PACKAGE_ID)
        received[0]["hook"] = "mutated"
        assert manager.last_transition["hook"] == "load"


class TestBaseExceptionIsolation:
    def test_on_load_system_exit_marks_failed_and_cleans_up(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path, source=_system_exit_source(raise_in="on_load")))
        with pytest.raises(PluginLoadError) as exc_info:
            manager.load(PACKAGE_ID)
        assert exc_info.value.stage == "load"
        assert "SystemExit" in str(exc_info.value)
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.FAILED
        assert status.module_name == ""
        assert status.module_path == ""
        assert status.last_error and "SystemExit" in status.last_error
        assert _sys_module_names() == []
        assert manager._plugin_locks == {}  # noqa: SLF001

    def test_register_system_exit_rolls_back_enable(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path, source=_system_exit_source(raise_in="register")))
        with pytest.raises(PluginLoadError) as exc_info:
            manager.enable(PACKAGE_ID)
        assert exc_info.value.stage == "enable"
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.FAILED
        assert status.module_name == ""
        assert status.module_path == ""
        assert status.last_error and "SystemExit" in status.last_error
        assert _sys_module_names() == []
        assert manager._plugin_locks == {}  # noqa: SLF001

    def test_on_enable_system_exit_rolls_back(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path, source=_system_exit_source(raise_in="on_enable")))
        with pytest.raises(PluginLoadError) as exc_info:
            manager.enable(PACKAGE_ID)
        assert exc_info.value.stage == "enable"
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.FAILED
        assert status.module_path == ""
        assert status.last_error and "SystemExit" in status.last_error
        assert _sys_module_names() == []
        assert manager._plugin_locks == {}  # noqa: SLF001

    def test_handle_hook_and_audit_hook_system_exit_do_not_escape(self, tmp_path):
        source = """from tests.unit.common.plugin._runtime_plugin_fixtures import record_event


def register(ctx):
    record_event(ctx.package_id, 'register')


def handle_hook(event, payload):
    record_event('hook', event)
    raise SystemExit(9)


def on_disable(ctx):
    record_event(ctx.package_id, 'on_disable')
"""
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path, source=source))

        def audit(payload: dict[str, object]) -> None:
            raise SystemExit(8)

        manager.register_lifecycle_audit_hook(audit)
        assert manager.enable(PACKAGE_ID).state is PluginState.ENABLED
        assert "load" in events_for("hook") and "enable" in events_for("hook")
        status = manager.disable(PACKAGE_ID)
        assert status.state is PluginState.DISABLED
        assert "on_disable" in _callbacks()
        manager.unload(PACKAGE_ID)
        assert _sys_module_names() == []
        assert manager._plugin_locks == {}  # noqa: SLF001


class TestCleanupCallbacks:
    def test_unload_from_enabled_runs_on_disable_then_on_unload(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path))
        manager.enable(PACKAGE_ID)
        assert _callbacks() == ["on_load", "register", "on_enable"]
        status = manager.unload(PACKAGE_ID)
        assert status.state is PluginState.DISCOVERED
        assert _callbacks()[-2:] == ["on_disable", "on_unload"]
        assert get_capability(DEFAULT_CAPABILITY) is None
        assert _sys_module_names() == []

    def test_cleanup_callbacks_run_when_breaker_open(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path))
        manager.enable(PACKAGE_ID)
        manager.sandbox_manager.breaker.configure(PACKAGE_ID, threshold=1, reset_ms=60000)
        manager.sandbox_manager.breaker.record_failure(PACKAGE_ID)
        assert manager.sandbox_manager.breaker.state(PACKAGE_ID) == "open"

        status = manager.disable(PACKAGE_ID)
        assert status.state is PluginState.DISABLED
        assert _callbacks()[-1] == "on_disable"
        assert get_capability(DEFAULT_CAPABILITY) is None
        assert manager.sandbox_manager.breaker.state(PACKAGE_ID) == "open"

        manager.sandbox_manager.breaker.reset(PACKAGE_ID)
        assert manager.enable(PACKAGE_ID).state is PluginState.ENABLED
        manager.sandbox_manager.breaker.configure(PACKAGE_ID, threshold=1, reset_ms=60000)
        manager.sandbox_manager.breaker.record_failure(PACKAGE_ID)
        assert manager.sandbox_manager.breaker.state(PACKAGE_ID) == "open"

        status = manager.unload(PACKAGE_ID)
        assert status.state is PluginState.DISCOVERED
        assert _callbacks()[-2:] == ["on_disable", "on_unload"]
        assert get_capability(DEFAULT_CAPABILITY) is None
        assert _sys_module_names() == []


class TestHotReload:
    def test_reload_picks_up_changed_plugin_file(self, tmp_path):
        manager = PluginRuntimeManager()
        root = _plugin_dir(tmp_path, value="v1")
        manager.register(root)
        manager.enable(PACKAGE_ID)
        old_status = manager.get(PACKAGE_ID)
        old_module_name = old_status.module_name
        assert old_module_name in sys.modules
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"

        write_plugin_source(root, lifecycle_source("v2"))
        status = manager.reload(PACKAGE_ID)
        assert status.state is PluginState.ENABLED
        assert status.restart_count == 1
        assert status.last_error == ""
        assert status.module_name != old_module_name
        assert old_module_name not in sys.modules
        assert status.module_name in sys.modules
        assert get_capability(DEFAULT_CAPABILITY)() == "v2"
        assert _callbacks() == [
            "on_load",
            "register",
            "on_enable",
            "on_disable",
            "on_unload",
            "on_load",
            "register",
            "on_enable",
        ]

    def test_reload_preserves_disabled_and_loaded_state(self, tmp_path):
        manager = PluginRuntimeManager()
        root = _plugin_dir(tmp_path, value="v1")
        manager.register(root)
        manager.enable(PACKAGE_ID)
        manager.disable(PACKAGE_ID)

        write_plugin_source(root, lifecycle_source("v3"))
        disabled_status = manager.reload(PACKAGE_ID)
        assert disabled_status.state is PluginState.DISABLED
        assert get_capability(DEFAULT_CAPABILITY) is None
        assert manager.enable(PACKAGE_ID).state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() == "v3"
        manager.disable(PACKAGE_ID)

        # 已处于 loaded：reload 后仍为 loaded 且未装配
        manager.unload(PACKAGE_ID)
        write_plugin_source(root, lifecycle_source("v4"))
        manager.load(PACKAGE_ID)
        write_plugin_source(root, lifecycle_source("v5"))
        loaded_status = manager.reload(PACKAGE_ID)
        assert loaded_status.state is PluginState.LOADED
        assert get_capability(DEFAULT_CAPABILITY) is None
        assert manager.enable(PACKAGE_ID).state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() == "v5"

    def test_reload_syntax_error_keeps_old_version_running(self, tmp_path):
        manager = PluginRuntimeManager()
        root = _plugin_dir(tmp_path, value="v1")
        manager.register(root)
        manager.enable(PACKAGE_ID)
        old_module_name = manager.get(PACKAGE_ID).module_name

        write_plugin_source(root, "def broken(:\n")
        with pytest.raises(PluginLoadError) as exc_info:
            manager.reload(PACKAGE_ID)
        assert exc_info.value.stage == "reload"
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.ENABLED
        assert status.last_error
        assert status.module_name == old_module_name
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"
        assert old_module_name in sys.modules

    def test_reload_import_error_keeps_old_version_running(self, tmp_path):
        manager = PluginRuntimeManager()
        root = _plugin_dir(tmp_path, value="v1")
        manager.register(root)
        manager.enable(PACKAGE_ID)
        write_plugin_source(root, "raise RuntimeError('module import boom')\n")
        with pytest.raises(PluginLoadError):
            manager.reload(PACKAGE_ID)
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.ENABLED
        assert "module import boom" in status.last_error
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"
        assert status.restart_count == 0

    def test_reload_callback_failure_rolls_back_old_version(self, tmp_path):
        manager = PluginRuntimeManager()
        root = _plugin_dir(tmp_path, value="v1")
        manager.register(root)
        manager.enable(PACKAGE_ID)
        old_status = manager.get(PACKAGE_ID)

        write_plugin_source(root, lifecycle_source("bad", raise_in="register"))
        with pytest.raises(PluginLoadError) as exc_info:
            manager.reload(PACKAGE_ID)
        assert "回滚" in str(exc_info.value) or "失败" in str(exc_info.value)
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.ENABLED
        assert status.version == old_status.version
        assert status.module_path == old_status.module_path
        assert status.last_error
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"
        assert _callbacks()[-3:] == ["on_load", "register", "on_enable"]

        write_plugin_source(root, lifecycle_source("v2"))
        reloaded = manager.reload(PACKAGE_ID)
        assert reloaded.state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() == "v2"

    def test_reload_missing_plugin_file_keeps_old_version(self, tmp_path):
        manager = PluginRuntimeManager()
        root = _plugin_dir(tmp_path, value="v1")
        manager.register(root)
        manager.enable(PACKAGE_ID)
        (root / PLUGIN_MODULE_FILENAME).unlink()
        with pytest.raises(PluginLoadError):
            manager.reload(PACKAGE_ID)
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"
        assert status.last_error

        write_plugin_source(root, lifecycle_source("v2"))
        assert manager.reload(PACKAGE_ID).state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() == "v2"

    def test_reload_invalid_manifest_keeps_old_version(self, tmp_path):
        manager = PluginRuntimeManager()
        root = _plugin_dir(tmp_path, value="v1")
        manager.register(root)
        manager.enable(PACKAGE_ID)
        (root / "xadmin.json").write_text("{not json", encoding="utf-8")
        with pytest.raises(PluginLoadError):
            manager.reload(PACKAGE_ID)
        assert manager.get(PACKAGE_ID).state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"

    def test_reload_other_plugin_unaffected_by_failed_reload(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path, sub="one", value="one"))
        manager.register(_plugin_dir(tmp_path, package_id="acme_other", sub="two", value="two"))
        manager.enable(PACKAGE_ID)
        manager.enable("acme_other")
        root = tmp_path / "one"
        write_plugin_source(root, "def broken(:\n")
        with pytest.raises(PluginLoadError):
            manager.reload(PACKAGE_ID)
        assert manager.get(PACKAGE_ID).state is PluginState.ENABLED
        assert manager.get("acme_other").state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() in {"one", "two"}


class TestHotSwapSnapshotRollback:
    @pytest.mark.parametrize("stage", ["register", "on_enable"])
    def test_reload_callback_failure_rebuilds_fresh_old_module(self, tmp_path, stage):
        manager = PluginRuntimeManager()
        root = _plugin_dir(tmp_path, value="v1", source=_stateful_source("v1"))
        manager.register(root)
        manager.enable(PACKAGE_ID)
        old_name = manager.get(PACKAGE_ID).module_name
        old_module = sys.modules[old_name]
        old_module.STATE.append("dirty")
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"

        write_plugin_source(root, _stateful_source("v2", raise_in=stage))
        with pytest.raises(PluginLoadError) as exc_info:
            manager.reload(PACKAGE_ID)
        assert exc_info.value.stage == "reload"
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.ENABLED
        assert status.version == "1.0.0"
        assert status.last_error
        assert status.module_name != old_name
        assert old_name not in sys.modules
        rebuilt = sys.modules[status.module_name]
        assert rebuilt is not old_module
        assert rebuilt.VALUE == "v1"
        assert rebuilt.STATE == ["v1"]
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"
        assert _sys_module_names() == [status.module_name]
        assert _callbacks()[-3:] == ["on_load", "register", "on_enable"]

    def test_reload_syntax_error_keeps_old_then_recovers_after_fix(self, tmp_path):
        manager = PluginRuntimeManager()
        root = _plugin_dir(tmp_path, value="v1")
        manager.register(root)
        manager.enable(PACKAGE_ID)
        old_name = manager.get(PACKAGE_ID).module_name

        write_plugin_source(root, "def broken(:\n")
        with pytest.raises(PluginLoadError):
            manager.reload(PACKAGE_ID)
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.ENABLED
        assert status.module_name == old_name
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"
        assert _sys_module_names() == [old_name]

        write_plugin_source(root, lifecycle_source("v2"))
        reloaded = manager.reload(PACKAGE_ID)
        assert reloaded.state is PluginState.ENABLED
        assert reloaded.module_name != old_name
        assert reloaded.last_error == ""
        assert get_capability(DEFAULT_CAPABILITY)() == "v2"
        assert _sys_module_names() == [reloaded.module_name]

    def test_reload_missing_file_keeps_old_and_recovers_after_restore(self, tmp_path):
        manager = PluginRuntimeManager()
        root = _plugin_dir(tmp_path, value="v1")
        manager.register(root)
        manager.enable(PACKAGE_ID)
        old_name = manager.get(PACKAGE_ID).module_name
        (root / PLUGIN_MODULE_FILENAME).unlink()

        with pytest.raises(PluginLoadError):
            manager.reload(PACKAGE_ID)
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.ENABLED
        assert status.module_name == old_name
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"
        assert _sys_module_names() == [old_name]

        write_plugin_source(root, lifecycle_source("v2"))
        reloaded = manager.reload(PACKAGE_ID)
        assert reloaded.state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() == "v2"
        assert _sys_module_names() == [reloaded.module_name]

    def test_alternating_reload_success_failure_has_no_module_leak(self, tmp_path):
        manager = PluginRuntimeManager()
        root = _plugin_dir(tmp_path, value="v0")
        manager.register(root)
        manager.enable(PACKAGE_ID)

        for index in range(1, 4):
            good_value = f"good{index}"
            write_plugin_source(root, lifecycle_source(good_value))
            status = manager.reload(PACKAGE_ID)
            assert status.state is PluginState.ENABLED
            assert get_capability(DEFAULT_CAPABILITY)() == good_value
            assert _sys_module_names() == [status.module_name]

            write_plugin_source(root, lifecycle_source(f"bad{index}", raise_in="register"))
            with pytest.raises(PluginLoadError):
                manager.reload(PACKAGE_ID)
            failed_status = manager.get(PACKAGE_ID)
            assert failed_status.state is PluginState.ENABLED
            assert get_capability(DEFAULT_CAPABILITY)() == good_value
            assert _sys_module_names() == [failed_status.module_name]
            assert failed_status.last_error

    def test_update_callback_failure_rolls_back_to_fresh_old_directory(self, tmp_path):
        manager = PluginRuntimeManager()
        old_root = _plugin_dir(tmp_path, sub="v1", value="v1", source=_stateful_source("v1"))
        manager.register(old_root)
        manager.enable(PACKAGE_ID)
        old_name = manager.get(PACKAGE_ID).module_name
        old_module = sys.modules[old_name]
        old_module.STATE.append("dirty")

        bad_root = tmp_path / "bad_callback"
        write_manifest(bad_root, PACKAGE_ID, version="2.0.0", permissions=DEFAULT_PERMISSIONS)
        write_plugin_source(bad_root, _stateful_source("bad", raise_in="on_enable"))
        with pytest.raises(PluginLoadError) as exc_info:
            manager.update(PACKAGE_ID, bad_root)
        assert exc_info.value.stage == "update"
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.ENABLED
        assert status.version == "1.0.0"
        assert status.path == str(old_root)
        assert status.module_path == str(old_root / PLUGIN_MODULE_FILENAME)
        assert status.restart_count == 0
        assert status.last_error
        assert status.module_name != old_name
        assert old_name not in sys.modules
        rebuilt = sys.modules[status.module_name]
        assert rebuilt is not old_module
        assert rebuilt.VALUE == "v1"
        assert rebuilt.STATE == ["v1"]
        assert _sys_module_names() == [status.module_name]
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"

    def test_rollback_rebuild_failure_marks_failed_with_clear_error(self, tmp_path, monkeypatch):
        manager = PluginRuntimeManager()
        root = _plugin_dir(tmp_path, value="v1")
        manager.register(root)
        manager.enable(PACKAGE_ID)
        write_plugin_source(root, lifecycle_source("bad", raise_in="register"))

        def broken_load(snapshot, generation):
            raise RuntimeError("snapshot rebuild boom")

        monkeypatch.setattr("common.core.plugin.lifecycle_hotswap.load_snapshot_module", broken_load)
        with pytest.raises(PluginLoadError) as exc_info:
            manager.reload(PACKAGE_ID)
        assert "旧版本回滚失败" in str(exc_info.value)
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.FAILED
        assert "snapshot rebuild boom" in status.last_error
        assert _sys_module_names() == []

    def test_rollback_without_source_snapshot_marks_failed(self, tmp_path, monkeypatch):
        manager = PluginRuntimeManager()
        root = _plugin_dir(tmp_path, value="v1")
        manager.register(root)
        manager.enable(PACKAGE_ID)
        write_plugin_source(root, lifecycle_source("bad", raise_in="register"))
        monkeypatch.setattr("common.core.plugin.lifecycle_hotswap.capture_module_snapshot", lambda record: None)
        with pytest.raises(PluginLoadError) as exc_info:
            manager.reload(PACKAGE_ID)
        assert "源码快照不可用" in str(exc_info.value)
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.FAILED
        assert "源码快照不可用" in status.last_error
        assert status.module_name == ""
        assert _sys_module_names() == []


class TestHotUpdate:
    def test_update_switches_to_new_version_and_directory(self, tmp_path):
        manager = PluginRuntimeManager()
        old_root = _plugin_dir(tmp_path, sub="v1", value="v1")
        new_root = _plugin_dir(tmp_path, sub="v2", value="v2")
        write_manifest(new_root, PACKAGE_ID, version="2.0.0", permissions=DEFAULT_PERMISSIONS)
        write_plugin_source(new_root, lifecycle_source("v2"))
        manager.register(old_root)
        manager.enable(PACKAGE_ID)
        old_module = manager.get(PACKAGE_ID).module_name

        status = manager.update(PACKAGE_ID, new_root)
        assert status.state is PluginState.ENABLED
        assert status.version == "2.0.0"
        assert status.path == str(new_root)
        assert status.module_path == str(new_root / PLUGIN_MODULE_FILENAME)
        assert status.restart_count == 1
        assert status.module_name != old_module
        assert old_module not in sys.modules
        assert get_capability(DEFAULT_CAPABILITY)() == "v2"
        assert manager.describe(PACKAGE_ID)["version"] == "2.0.0"

    def test_update_preserves_disabled_state(self, tmp_path):
        manager = PluginRuntimeManager()
        old_root = _plugin_dir(tmp_path, sub="v1", value="v1")
        new_root = _plugin_dir(tmp_path, sub="v2", value="v2")
        write_manifest(new_root, PACKAGE_ID, version="2.0.0", permissions=DEFAULT_PERMISSIONS)
        write_plugin_source(new_root, lifecycle_source("v2"))
        manager.register(old_root)
        manager.enable(PACKAGE_ID)
        manager.disable(PACKAGE_ID)
        status = manager.update(PACKAGE_ID, new_root, metadata={"channel": "stable"})
        assert status.state is PluginState.DISABLED
        assert status.version == "2.0.0"
        assert status.metadata == {"channel": "stable"}
        assert get_capability(DEFAULT_CAPABILITY) is None
        assert manager.enable(PACKAGE_ID).state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() == "v2"

    def test_update_id_mismatch_keeps_old_version(self, tmp_path):
        manager = PluginRuntimeManager()
        old_root = _plugin_dir(tmp_path, sub="v1", value="v1")
        other = _plugin_dir(tmp_path, package_id="acme_other", sub="other", value="other")
        manager.register(old_root)
        manager.enable(PACKAGE_ID)
        with pytest.raises(PluginLoadError) as exc_info:
            manager.update(PACKAGE_ID, other)
        assert "package id" in str(exc_info.value)
        status = manager.get(PACKAGE_ID)
        assert status.version == "1.0.0"
        assert status.state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"

    def test_update_invalid_new_manifest_keeps_old_version(self, tmp_path):
        manager = PluginRuntimeManager()
        old_root = _plugin_dir(tmp_path, sub="v1", value="v1")
        broken = tmp_path / "broken"
        write_manifest(broken, PACKAGE_ID, version="2.0.0", host=">=99")
        manager.register(old_root)
        manager.enable(PACKAGE_ID)
        with pytest.raises(PluginLoadError) as exc_info:
            manager.update(PACKAGE_ID, broken)
        assert "XADM-PKG-206" in str(exc_info.value)
        status = manager.get(PACKAGE_ID)
        assert status.version == "1.0.0"
        assert status.state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"

    def test_update_import_failure_keeps_old_version(self, tmp_path):
        manager = PluginRuntimeManager()
        old_root = _plugin_dir(tmp_path, sub="v1", value="v1")
        bad_root = tmp_path / "bad_new"
        write_manifest(bad_root, PACKAGE_ID, version="2.0.0", permissions=DEFAULT_PERMISSIONS)
        write_plugin_source(bad_root, "def broken(:\n")
        manager.register(old_root)
        manager.enable(PACKAGE_ID)
        with pytest.raises(PluginLoadError):
            manager.update(PACKAGE_ID, bad_root)
        status = manager.get(PACKAGE_ID)
        assert status.version == "1.0.0"
        assert status.path == str(old_root)
        assert status.state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"

    def test_update_callback_failure_rolls_back_old_directory(self, tmp_path):
        manager = PluginRuntimeManager()
        old_root = _plugin_dir(tmp_path, sub="v1", value="v1")
        bad_root = tmp_path / "bad_callback"
        write_manifest(bad_root, PACKAGE_ID, version="2.0.0", permissions=DEFAULT_PERMISSIONS)
        write_plugin_source(bad_root, lifecycle_source("bad", raise_in="on_enable"))
        manager.register(old_root)
        manager.enable(PACKAGE_ID)
        with pytest.raises(PluginLoadError):
            manager.update(PACKAGE_ID, bad_root)
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.ENABLED
        assert status.version == "1.0.0"
        assert status.path == str(old_root)
        assert status.module_path == str(old_root / PLUGIN_MODULE_FILENAME)
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"
        assert status.restart_count == 0
        assert status.last_error

    def test_update_failed_plugin_retries_load(self, tmp_path):
        manager = PluginRuntimeManager()
        bad = tmp_path / "bad_initial"
        write_manifest(bad, PACKAGE_ID)
        write_plugin_source(bad, "def broken(:\n")
        manager.register(bad)
        with pytest.raises(PluginLoadError):
            manager.load(PACKAGE_ID)
        assert manager.get(PACKAGE_ID).state is PluginState.FAILED

        good = tmp_path / "good_update"
        write_manifest(good, PACKAGE_ID, version="2.0.0", permissions=DEFAULT_PERMISSIONS)
        write_plugin_source(good, lifecycle_source("good"))
        status = manager.update(PACKAGE_ID, good)
        assert status.state is PluginState.LOADED
        assert status.version == "2.0.0"
        assert manager.enable(PACKAGE_ID).state is PluginState.ENABLED
        assert get_capability(DEFAULT_CAPABILITY)() == "good"


class TestSubprocessMode:
    def test_subprocess_mode_does_not_import_module_in_host(self, tmp_path):
        root = tmp_path / "subproc"
        write_manifest(root, PACKAGE_ID, sandbox={"mode": "subprocess"}, permissions=DEFAULT_PERMISSIONS)
        write_plugin_source(root, "raise RuntimeError('must not import in host')\n")
        manager = PluginRuntimeManager()
        manager.register(root)
        status = manager.load(PACKAGE_ID)
        assert status.state is PluginState.LOADED
        assert status.mode == "subprocess"
        assert status.module_name == ""
        assert status.module_path == str(root / PLUGIN_MODULE_FILENAME)
        assert _sys_module_names() == []
        assert manager.enable(PACKAGE_ID).state is PluginState.ENABLED
        assert _sys_module_names() == []
        assert manager.unload(PACKAGE_ID).state is PluginState.DISCOVERED

    def test_context_uses_manifest_sandbox_policy(self, tmp_path):
        root = tmp_path / "policy"
        write_manifest(
            root,
            PACKAGE_ID,
            sandbox={"mode": "inprocess", "timeoutMs": 123, "maxConcurrency": 3, "circuitBreakerThreshold": 4},
        )
        manager = PluginRuntimeManager()
        manager.register(root)
        status = manager.load(PACKAGE_ID)
        assert status.sandbox["timeout_ms"] == 123
        assert status.sandbox["max_concurrency"] == 3
        assert status.sandbox["circuit_breaker_threshold"] == 4
        assert status.mode == "inprocess"


class TestObservationAndQueries:
    def test_list_describe_status_map_and_health_are_json_friendly(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path, package_id="zeta", sub="zeta", value="z"))
        manager.register(_plugin_dir(tmp_path, package_id="alpha", sub="alpha", value="a"))
        manager.enable("alpha")
        manager.load("zeta")

        assert [item.package_id for item in manager.list_plugins()] == ["alpha", "zeta"]
        assert list(manager.status_map().keys()) == ["alpha", "zeta"]
        described = manager.describe("alpha")
        assert described["state"] == "enabled"
        assert described["registered"]["capabilities"] == 1
        health = manager.health()
        assert health["counts"]["total"] == 2
        assert health["counts"]["by_state"]["enabled"] == 1
        assert health["counts"]["by_state"]["loaded"] == 1
        assert health["errors"] == {}
        assert health["sandbox"]["inprocess"]["succeeded"] >= 1
        assert health["lifecycle_hooks"] == 0
        assert health["last_transition"]["hook"] == "load"
        json.dumps(health)

        manager.disable("alpha")
        manager.unload("zeta")
        health_after = manager.health()
        assert health_after["counts"]["by_state"]["disabled"] == 1
        assert health_after["counts"]["by_state"]["discovered"] == 1

    def test_health_reports_errors_for_failed_plugin(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path, source="def broken(:\n"))
        with pytest.raises(PluginLoadError):
            manager.load(PACKAGE_ID)
        health = manager.health()
        assert health["counts"]["by_state"]["failed"] == 1
        assert PACKAGE_ID in health["errors"]
        assert health["plugins"][0]["last_error"]

    def test_resolve_order_delegates_to_dependencies(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path, package_id="base_rt", sub="base", source=""))
        manager.register(_plugin_dir(tmp_path, package_id="app_rt", sub="app", requires=("base_rt>=1.0",)))
        resolution = manager.resolve_order()
        assert resolution.ok
        assert resolution.order == ("base_rt", "app_rt")
        delegated = manager.resolve_order(
            [{"id": "x", "version": "1.0.0", "requires": ["y"]}, {"id": "y", "version": "1.0.0"}]
        )
        assert delegated.order == ("y", "x")

    def test_descriptor_and_status_helpers(self, tmp_path):
        manifest = PackageManifest(id="demo", name="Demo", version="1.0.0", root=tmp_path)
        descriptor = PluginDescriptor(
            package_id="demo",
            version="1.0.0",
            path=str(tmp_path),
            manifest=manifest,
            metadata={"k": "v"},
        )
        assert isinstance(descriptor.path, Path)
        assert descriptor.metadata == {"k": "v"}
        status = status_from_descriptor(descriptor)
        assert status.state is PluginState.DISCOVERED
        assert status.metadata == {"k": "v"}
        new_manifest = PackageManifest(
            id="demo",
            name="Demo",
            version="2.0.0",
            permissions=("data.read",),
            root=tmp_path,
        )
        new_descriptor = PluginDescriptor(package_id="demo", version="2.0.0", path=tmp_path, manifest=new_manifest)
        apply_descriptor_status(status, new_descriptor)
        assert status.version == "2.0.0"
        assert status.permissions == ("data.read",)

    def test_global_singleton_and_reset(self):
        first = get_plugin_manager()
        assert get_plugin_manager() is first
        reset_plugin_manager()
        second = get_plugin_manager()
        assert second is not first
        reset_plugin_manager()
        reset_plugin_manager()

    def test_set_default_plugin_manager_registers_and_resets(self):
        lazy = get_plugin_manager()
        policy = PermissionPolicy(enforce_grants=True, enforce_trust=True)
        managed = PluginRuntimeManager(permission_policy=policy)

        set_default_plugin_manager(managed)
        set_default_plugin_manager(managed)
        assert get_plugin_manager() is managed
        assert get_plugin_manager().permission_policy is policy

        # 带 manager 参数的 reset 仅在仍为当前默认时清除
        reset_default_plugin_manager(lazy)
        assert get_plugin_manager() is managed
        reset_default_plugin_manager(managed)
        assert get_plugin_manager() is not managed

        # 清除后恢复懒创建语义；set_default_plugin_manager(None) 同样清除
        reset_plugin_manager()
        created = get_plugin_manager()
        assert created is not managed
        set_default_plugin_manager(managed)
        assert get_plugin_manager() is managed
        set_default_plugin_manager(None)
        assert get_plugin_manager() is not managed
        reset_default_plugin_manager()
        reset_default_plugin_manager()

    def test_manager_accepts_injected_components(self, tmp_path):
        container = ServiceContainer()
        container.register("host.token", lambda: "host-value")
        manager = PluginRuntimeManager(container=container)
        assert manager.container is container
        manager.register(_plugin_dir(tmp_path))
        manager.enable(PACKAGE_ID)
        assert manager.get(PACKAGE_ID).state is PluginState.ENABLED
        # 插件未声明 service.register：host 容器仍可被宿主使用且未污染
        assert container.resolve("host.token") == "host-value"


class TestConcurrency:
    def test_concurrent_enable_runs_assembly_once(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path))
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: manager.enable(PACKAGE_ID), range(4)))
        assert all(status.state is PluginState.ENABLED for status in results)
        assert records_for(PACKAGE_ID, "register") and len(records_for(PACKAGE_ID, "register")) == 1
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"
        assert manager.get(PACKAGE_ID).state is PluginState.ENABLED

    def test_plugin_locks_removed_after_operations(self, tmp_path):
        manager = PluginRuntimeManager()
        root = _plugin_dir(tmp_path)
        manager.register(root)
        assert manager._plugin_locks == {}  # noqa: SLF001
        manager.enable(PACKAGE_ID)
        assert manager._plugin_locks == {}  # noqa: SLF001
        manager.reload(PACKAGE_ID)
        assert manager._plugin_locks == {}  # noqa: SLF001
        manager.disable(PACKAGE_ID)
        manager.unload(PACKAGE_ID)
        assert manager._plugin_locks == {}  # noqa: SLF001
        assert manager.remove(PACKAGE_ID) is True
        assert manager._plugin_locks == {}  # noqa: SLF001

    def test_remove_discards_sandbox_execution_state(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin_dir(tmp_path))
        manager.enable(PACKAGE_ID)
        assert manager.sandbox_manager.health_snapshot()["inprocess"]["executed"] > 0
        assert manager.remove(PACKAGE_ID) is True
        snapshot = manager.sandbox_manager.health_snapshot()
        assert snapshot["inprocess"]["executed"] == 0
        assert PACKAGE_ID not in snapshot["circuits"]


def _boom(label):
    raise RuntimeError(f"{label} boom")


def test_lifecycle_actor_propagates_to_hook_event_and_audit_payloads(tmp_path):
    manager = PluginRuntimeManager()
    received = []
    manager.register_lifecycle_audit_hook(received.append)
    manager.register(_plugin_dir(tmp_path))
    manager.load(PACKAGE_ID, actor="ops-bot")
    manager.enable(PACKAGE_ID, actor="ops-bot")
    manager.disable(PACKAGE_ID, actor="ops-bot")
    assert [payload["hook"] for payload in received] == ["load", "enable", "disable"]
    assert [payload.get("actor") for payload in received] == ["ops-bot", "ops-bot", "ops-bot"]
    assert manager.last_transition.get("actor") == "ops-bot"
