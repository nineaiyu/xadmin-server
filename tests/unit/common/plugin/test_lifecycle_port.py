# -*- coding: utf-8 -*-
"""生命周期内部端口（lifecycle_port）守护：热更新协作者不再直触管理器私有成员。"""

import contextlib
from pathlib import Path

from common.core.plugin.lifecycle_port import LifecycleHostPort


def test_hotswap_has_no_private_manager_access():
    from common.core.plugin import lifecycle_hotswap

    source = Path(lifecycle_hotswap.__file__).read_text(encoding="utf-8")
    assert "SLF001" not in source
    assert "manager._" not in source


class _FakeManager:
    """记录端口转发的管理器替身（私有方法名与 `PluginRuntimeManager` 一致）。"""

    def __init__(self):
        self.calls = []
        self.permission_policy = self

    def execution_denial(self, manifest):
        self.calls.append(("execution_denial", manifest))
        return ""

    @contextlib.contextmanager
    def _plugin_scope(self, package_id):
        self.calls.append(("plugin_scope", package_id))
        yield "record"

    def _validate_manifest(self, manifest):
        self.calls.append(("validate_manifest", manifest))

    def _manifest_root_for(self, manifest, fallback=None):
        self.calls.append(("manifest_root_for", manifest, fallback))
        return Path("/resolved")

    def _load_manifest(self, source):
        self.calls.append(("load_manifest", source))
        return "manifest", Path("/fallback")

    def _next_generation(self):
        self.calls.append(("next_generation",))
        return 7

    def _notify(self, record, action, state, *, error="", actor=None):
        self.calls.append(("notify", record, action, state, error, actor))
        return {"ok": True}

    def _run_callback(self, descriptor, context, module, name, *args, **kwargs):
        self.calls.append(("run_callback", descriptor, context, module, name, args, kwargs))
        return "result"

    def _stage_module(self, descriptor, *, require_module):
        self.calls.append(("stage_module", descriptor, require_module))
        return None, Path("/mod.py")

    def _teardown(self, record, *, call_disable, run_callbacks):
        self.calls.append(("teardown", record, call_disable, run_callbacks))
        return ["err"]

    def _create_context(self, descriptor):
        self.calls.append(("create_context", descriptor))
        return "ctx"

    def _commit_status(self, record, **changes):
        self.calls.append(("commit_status", record, changes))

    def _mark_failed(self, record, message, *, actor=None):
        self.calls.append(("mark_failed", record, message, actor))

    def _fail_with_cleanup(self, record, exc):
        self.calls.append(("fail_with_cleanup", record, exc))
        return "failed"

    def now(self):
        self.calls.append(("now",))
        return "2026-01-01T00:00:00+00:00"


def test_port_forwards_manager_internals():
    manager = _FakeManager()
    port = LifecycleHostPort(manager)
    manifest = object()
    record = object()
    assert port.execution_denial(manifest) == ""
    with port.plugin_scope("pkg") as record_in_scope:
        assert record_in_scope == "record"
    port.validate_manifest(manifest)
    assert port.manifest_root_for(manifest, Path("/fallback")) == Path("/resolved")
    assert port.load_manifest("/tmp/src") == ("manifest", Path("/fallback"))
    assert port.next_generation() == 7
    assert port.notify(record, "reload", "enabled", error="oops", actor="bot") == {"ok": True}
    assert port.run_callback("desc", "ctx", None, "on_load", module_file=Path("/m.py"), record=record) == "result"
    assert port.stage_module("desc", require_module=True) == (None, Path("/mod.py"))
    assert port.teardown(record, call_disable=True, run_callbacks=True) == ["err"]
    assert port.create_context("desc") == "ctx"
    port.commit_status(record, state="loaded")
    port.mark_failed(record, "boom")
    assert port.fail_with_cleanup(record, RuntimeError("x")) == "failed"
    assert port.now() == "2026-01-01T00:00:00+00:00"
    assert ("execution_denial", manifest) in manager.calls
    assert ("teardown", record, True, True) in manager.calls
    assert (
        "run_callback",
        "desc",
        "ctx",
        None,
        "on_load",
        (),
        {"module_file": Path("/m.py"), "module_root": None, "record": record},
    ) in manager.calls
    assert manager.calls[-1] == ("now",)
