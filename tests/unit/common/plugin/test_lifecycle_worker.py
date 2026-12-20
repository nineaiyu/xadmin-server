# -*- coding: utf-8 -*-
"""subprocess 模式持久 worker 测试：跨回调状态、启停语义、钩子、超时硬杀、崩溃与回滚。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

from common.core.capability import reset_capabilities
from common.core.events import reset_event_handlers
from common.core.plugin.container import reset_container
from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.lifecycle import (
    PluginLoadError,
    PluginRuntimeManager,
    PluginState,
    reset_plugin_manager,
)
from common.core.plugin.lifecycle_loader import unload_plugin_module
from common.core.plugin.lifecycle_subprocess import stop_record_worker
from common.core.plugin.lifecycle_worker import PersistentWorkerError
from common.core.plugin.permissions import reset_permission_audit_hooks
from common.core.plugin.sandbox import reset_sandbox_manager
from tests.unit.common.plugin._runtime_plugin_fixtures import write_manifest, write_plugin_source

_MANAGERS: list[PluginRuntimeManager] = []


def _manager() -> PluginRuntimeManager:
    manager = PluginRuntimeManager()
    _MANAGERS.append(manager)
    return manager


def _drop_runtime_modules() -> None:
    for name in [item for item in list(sys.modules) if item.startswith("_xadmin_runtime_plugin_")]:
        unload_plugin_module(name)


def _stop_all_workers() -> None:
    for manager in _MANAGERS:
        for record in manager._records.values():  # noqa: SLF001 测试收尾显式停止持久 worker
            stop_record_worker(record, drop=True)
    _MANAGERS.clear()


@pytest.fixture(autouse=True)
def _clean_globals():
    _drop_runtime_modules()
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    reset_plugin_manager()
    yield
    _stop_all_workers()
    _drop_runtime_modules()
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    reset_plugin_manager()


def _worker_source(
    log_path: Path, *, raise_in: str = "", sleep_in: str = "", crash_in: str = "", noise_in: str = ""
) -> str:
    lines = [
        "import json",
        "import os",
        "import time",
        "from pathlib import Path",
        "from .helper import MESSAGE",
        f"LOG = {str(log_path)!r}",
        "STATE = []",
        "",
        "",
        "def _record(kind, extra=None, ctx=None):",
        "    STATE.append(kind)",
        "    record = {",
        "        'kind': kind,",
        "        'pid': os.getpid(),",
        "        'state': list(STATE),",
        "        'helper': MESSAGE,",
        "        'hook': (extra or {}).get('hook'),",
        "        'package_id': (ctx or {}).get('package_id'),",
        "        'path': (ctx or {}).get('path'),",
        "    }",
        "    with open(LOG, 'a', encoding='utf-8') as stream:",
        "        stream.write(json.dumps(record, ensure_ascii=False) + '\\n')",
        "",
    ]
    for name in ("on_load", "on_enable", "on_disable", "on_unload"):
        lines.extend(
            [
                f"def {name}(ctx):",
                f"    _record('{name}', ctx=ctx)",
                f"    if {raise_in!r} == '{name}':",
                f"        raise RuntimeError('{name} boom')",
                f"    if {sleep_in!r} == '{name}':",
                "        time.sleep(30)",
                f"    if {crash_in!r} == '{name}':",
                "        os._exit(7)",
                f"    if {noise_in!r} == '{name}':",
                "        os.write(1, b'not-json\\n')",
                "",
            ]
        )
    lines.extend(
        [
            "def handle_hook(event, payload):",
            "    _record('handle_hook', {'hook': event})",
            "",
        ]
    )
    return "\n".join(lines)


def _write_plugin_root(
    root: Path,
    package_id: str,
    log_path: Path,
    *,
    helper_message: str = "v1",
    version: str = "1.0.0",
    timeout_ms: int | None = None,
    source: str | None = None,
) -> Path:
    sandbox: dict[str, object] = {"mode": "subprocess"}
    if timeout_ms is not None:
        sandbox["timeoutMs"] = timeout_ms
    write_manifest(root, package_id, version=version, permissions=(), sandbox=sandbox)
    (root / "helper.py").write_text(f"MESSAGE = {helper_message!r}\n", encoding="utf-8")
    write_plugin_source(root, source if source is not None else _worker_source(log_path), rel="plugin.py")
    return root


def _read_log(log_path: Path) -> list[dict[str, object]]:
    if not log_path.is_file():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _assert_no_worker_process() -> None:
    psutil = pytest.importorskip("psutil")
    leftovers = [
        child
        for child in psutil.Process(os.getpid()).children(recursive=True)
        if "lifecycle_worker_server" in " ".join(child.cmdline())
    ]
    assert leftovers == []


def test_persistent_worker_keeps_state_across_callbacks_and_exposes_status(tmp_path):
    package_id = "worker_state"
    log = tmp_path / "events.jsonl"
    root = _write_plugin_root(tmp_path / "pkg", package_id, log)
    manager = _manager()
    manager.register(root)
    assert manager.load(package_id).state is PluginState.LOADED
    loaded = manager.describe(package_id)
    assert loaded["worker"]["alive"] is True
    worker_pid = loaded["worker"]["pid"]
    assert worker_pid != os.getpid()
    assert loaded["worker"]["generation"] == 1
    assert loaded["worker"]["restarts"] == 0
    assert manager.enable(package_id).state is PluginState.ENABLED

    enabled = manager.describe(package_id)
    assert enabled["worker"]["alive"] is True
    assert enabled["worker"]["pid"] == worker_pid
    health = manager.health()
    entry = next(item for item in health["plugins"] if item["package_id"] == package_id)
    assert entry["worker"]["pid"] == worker_pid
    assert entry["worker"]["alive"] is True
    json.dumps(health)

    records = _read_log(log)
    assert records
    assert all(item["pid"] != os.getpid() for item in records)
    assert {item["pid"] for item in records} == {worker_pid}
    assert [item["kind"] for item in records[:4]] == ["on_load", "handle_hook", "on_enable", "handle_hook"]
    assert [item["hook"] for item in records[:4]] == [None, "load", None, "enable"]
    assert [len(item["state"]) for item in records[:4]] == [1, 2, 3, 4]  # type: ignore[arg-type]

    disabled = manager.disable(package_id)
    assert disabled.state is PluginState.DISABLED
    assert disabled.worker["alive"] is False
    records = _read_log(log)
    disable_records = [item for item in records if item["kind"] in {"on_disable", "handle_hook"}][-2:]
    assert [item["kind"] for item in disable_records] == ["on_disable", "handle_hook"]
    assert [item["hook"] for item in disable_records] == [None, "disable"]
    assert all(item["pid"] == worker_pid for item in disable_records)
    assert len(disable_records[0]["state"]) == 5  # type: ignore[arg-type]
    assert len(disable_records[1]["state"]) == 6  # type: ignore[arg-type]
    with pytest.raises(ProcessLookupError):
        os.kill(worker_pid, 0)

    enabled_again = manager.enable(package_id)
    assert enabled_again.state is PluginState.ENABLED
    assert enabled_again.worker["alive"] is True
    assert enabled_again.worker["generation"] == 2
    assert enabled_again.worker["restarts"] == 1
    new_pid = enabled_again.worker["pid"]
    assert new_pid != worker_pid
    records = _read_log(log)
    new_cycle = [item for item in records if item["pid"] == new_pid]
    assert [item["kind"] for item in new_cycle] == ["on_enable", "handle_hook"]
    # 新 worker 进程重新加载模块：模块级状态从空开始
    assert new_cycle[0]["state"] == ["on_enable"]

    unloaded = manager.unload(package_id)
    assert unloaded.state is PluginState.DISCOVERED
    assert unloaded.worker["alive"] is False
    records = _read_log(log)
    unload_record = [item for item in records if item["kind"] == "on_unload"][-1]
    assert unload_record["pid"] == new_pid
    assert unload_record["state"] == ["on_enable", "handle_hook", "on_disable", "on_unload"]
    _assert_no_worker_process()


def test_worker_timeout_kills_process_marks_failed_and_recovers_on_load(tmp_path):
    package_id = "worker_timeout"
    log = tmp_path / "timeout.jsonl"
    root = _write_plugin_root(
        tmp_path / "pkg",
        package_id,
        log,
        timeout_ms=150,
        source=_worker_source(log, sleep_in="on_enable"),
    )
    manager = _manager()
    manager.register(root)
    loaded = manager.load(package_id)
    assert loaded.state is PluginState.LOADED
    old_pid = loaded.worker["pid"]
    started = time.perf_counter()
    with pytest.raises(PluginLoadError) as exc_info:
        manager.enable(package_id)
    assert time.perf_counter() - started < 3.0
    assert "超时" in str(exc_info.value)
    status = manager.get(package_id)
    assert status is not None
    assert status.state is PluginState.FAILED
    assert "超时" in status.last_error
    assert status.module_path == ""
    assert status.callbacks == ()
    assert status.worker["alive"] is False
    with pytest.raises(ProcessLookupError):
        os.kill(old_pid, 0)
    _assert_no_worker_process()

    write_plugin_source(root, _worker_source(log), rel="plugin.py")
    recovered = manager.load(package_id)
    assert recovered.state is PluginState.LOADED
    assert recovered.worker["alive"] is True
    assert recovered.worker["pid"] != old_pid
    assert manager.enable(package_id).state is PluginState.ENABLED
    manager.unload(package_id)
    _assert_no_worker_process()


def test_worker_crash_and_protocol_noise_fail_gracefully_without_leftovers(tmp_path):
    package_id = "worker_crash"
    log = tmp_path / "crash.jsonl"
    crash_root = _write_plugin_root(
        tmp_path / "crash",
        package_id,
        log,
        source=_worker_source(log, crash_in="on_enable"),
    )
    manager = _manager()
    manager.register(crash_root)
    assert manager.load(package_id).state is PluginState.LOADED
    with pytest.raises(PluginLoadError) as crash_exc:
        manager.enable(package_id)
    assert "异常退出" in str(crash_exc.value) or "returncode" in str(crash_exc.value)
    crashed = manager.get(package_id)
    assert crashed is not None and crashed.state is PluginState.FAILED
    assert crashed.worker["alive"] is False
    _assert_no_worker_process()

    noise_id = "worker_noise"
    noise_log = tmp_path / "noise.jsonl"
    noise_root = _write_plugin_root(
        tmp_path / "noise",
        noise_id,
        noise_log,
        source=_worker_source(noise_log, noise_in="on_enable"),
    )
    manager.register(noise_root)
    assert manager.load(noise_id).state is PluginState.LOADED
    with pytest.raises(PluginLoadError) as noise_exc:
        manager.enable(noise_id)
    assert "非法" in str(noise_exc.value) or "协议" in str(noise_exc.value)
    noisy = manager.get(noise_id)
    assert noisy is not None and noisy.state is PluginState.FAILED
    assert noisy.worker["alive"] is False
    _assert_no_worker_process()

    import_id = "worker_import_fail"
    import_log = tmp_path / "import.jsonl"
    import_root = _write_plugin_root(tmp_path / "import_fail", import_id, import_log)
    write_plugin_source(
        import_root,
        "raise RuntimeError('import boom')\n\n\ndef on_load(ctx):\n    pass\n",
        rel="plugin.py",
    )
    manager.register(import_root)
    with pytest.raises(PluginLoadError) as import_exc:
        manager.load(import_id)
    assert "import boom" in str(import_exc.value)
    failed_import = manager.get(import_id)
    assert failed_import is not None and failed_import.state is PluginState.FAILED
    assert failed_import.worker["alive"] is False
    _assert_no_worker_process()


def test_worker_invoke_calls_exported_function_and_raises_on_errors(tmp_path):
    package_id = "worker_invoke"
    log = tmp_path / "invoke.jsonl"
    extra = "\n".join(
        [
            "",
            "def echo(value, suffix='!'):",
            "    return {'value': value, 'suffix': suffix}",
            "",
            "def fail():",
            "    raise ValueError('invoke boom')",
            "",
        ]
    )
    source = _worker_source(log) + extra
    root = _write_plugin_root(tmp_path / "pkg", package_id, log, source=source)
    manager = _manager()
    manager.register(root)
    manager.load(package_id)
    record = manager._records[package_id]  # noqa: SLF001 测试直接取持久 worker 校验 invoke
    worker = record.worker
    assert worker is not None
    assert worker.invoke("echo", ["hi"], {"suffix": "?"}) == {"value": "hi", "suffix": "?"}
    assert worker.invoke("echo", ["hi"]) == {"value": "hi", "suffix": "!"}
    assert worker.invoke("echo", kwargs={"value": "kw"}) == {"value": "kw", "suffix": "!"}

    with pytest.raises(PersistentWorkerError) as exc_info:
        worker.invoke("fail")
    assert "invoke boom" in str(exc_info.value)
    with pytest.raises(PersistentWorkerError):
        worker.invoke("missing")
    assert worker.alive
    assert worker.invoke("echo", ["ok"]) == {"value": "ok", "suffix": "!"}
    manager.unload(package_id)
    _assert_no_worker_process()


def test_worker_plugin_root_does_not_shadow_stdlib_modules(tmp_path):
    package_id = "worker_stdlib_shadow"
    log = tmp_path / "shadow.jsonl"
    root = tmp_path / "pkg"
    source = (
        _worker_source(log)
        + """
import json
import csv


def probe_modules():
    return {"json_file": json.__file__, "csv_file": csv.__file__, "dump": json.dumps({"ok": True})}
"""
    )
    _write_plugin_root(root, package_id, log, source=source)
    (root / "json.py").write_text("raise RuntimeError('plugin json shadowed stdlib')\n", encoding="utf-8")
    (root / "csv.py").write_text("raise RuntimeError('plugin csv shadowed stdlib')\n", encoding="utf-8")
    manager = _manager()
    manager.register(root)
    assert manager.load(package_id).state is PluginState.LOADED
    record = manager._records[package_id]  # noqa: SLF001 测试核验标准库未被插件根遮蔽
    assert record.worker is not None
    value = record.worker.invoke("probe_modules")
    assert value["dump"] == '{"ok": true}'
    assert Path(value["csv_file"]).resolve() != (root / "csv.py").resolve()
    assert Path(value["json_file"]).resolve() != (root / "json.py").resolve()
    manager.unload(package_id)
    _assert_no_worker_process()


def test_worker_allows_thirdparty_generic_names_but_blocks_host_core(tmp_path):
    package_id = "worker_generic_names"
    log = tmp_path / "generic.jsonl"
    root = tmp_path / "pkg"
    source = (
        _worker_source(log)
        + """
def probe_generic():
    import dataset
    import ai
    result = {"dataset": dataset.VALUE, "ai": ai.VALUE}
    try:
        import common
        result["common"] = "imported"
    except ImportError as exc:
        result["common"] = f"blocked: {exc}"
    try:
        import server
        result["server"] = "imported"
    except ImportError as exc:
        result["server"] = f"blocked: {exc}"
    return result
"""
    )
    _write_plugin_root(root, package_id, log, source=source)
    (root / "dataset.py").write_text("VALUE = 'third-party-dataset'\n", encoding="utf-8")
    (root / "ai.py").write_text("VALUE = 'third-party-ai'\n", encoding="utf-8")
    manager = _manager()
    manager.register(root)
    assert manager.load(package_id).state is PluginState.LOADED
    record = manager._records[package_id]  # noqa: SLF001 测试核验宿主导入边界
    assert record.worker is not None
    value = record.worker.invoke("probe_generic")
    assert value["dataset"] == "third-party-dataset"
    assert value["ai"] == "third-party-ai"
    assert value["common"].startswith("blocked:")
    assert value["server"].startswith("blocked:")
    manager.unload(package_id)
    _assert_no_worker_process()


def test_worker_killed_by_resource_signal_reports_quota_hint(tmp_path):
    package_id = "worker_sigxcpu"
    log = tmp_path / "sigxcpu.jsonl"
    root = tmp_path / "pkg"
    crash_source = """
import os
import signal

def on_enable(ctx):
    os.kill(os.getpid(), signal.SIGXCPU)
"""
    _write_plugin_root(root, package_id, log, source=crash_source)
    manager = _manager()
    manager.register(root)
    assert manager.load(package_id).state is PluginState.LOADED
    with pytest.raises(PluginLoadError) as exc_info:
        manager.enable(package_id)
    message = str(exc_info.value)
    assert "-24" in message or "24" in message
    assert "CPU/内存配额" in message
    assert "memoryMb" in message
    _assert_no_worker_process()


def test_update_failure_rolls_back_old_worker_and_snapshot(tmp_path, monkeypatch):
    snapshot_root = tmp_path / "snaps"
    snapshot_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(snapshot_root))
    package_id = "worker_update"
    log = tmp_path / "update.jsonl"
    old_root = _write_plugin_root(tmp_path / "v1", package_id, log, helper_message="v1", version="1.0.0")
    manager = _manager()
    manager.register(old_root)
    manager.enable(package_id)
    old_pid = manager.describe(package_id)["worker"]["pid"]

    new_root = tmp_path / "v2"
    new_root.mkdir()
    write_manifest(new_root, package_id, version="2.0.0", permissions=(), sandbox={"mode": "subprocess"})
    (new_root / "helper.py").write_text("MESSAGE = 'v2'\n", encoding="utf-8")
    write_plugin_source(new_root, _worker_source(log, raise_in="on_enable"), rel="plugin.py")
    with pytest.raises(PluginLoadError) as exc_info:
        manager.update(package_id, new_root)
    assert "on_enable boom" in str(exc_info.value)
    status = manager.get(package_id)
    assert status is not None
    assert status.state is PluginState.ENABLED
    assert status.version == "1.0.0"
    assert status.path == str(old_root)
    assert status.worker["alive"] is True
    assert status.worker["pid"] != old_pid
    snapshot_dirs = [item for item in snapshot_root.iterdir() if item.is_dir()]
    assert len(snapshot_dirs) == 1
    record = manager._records[package_id]  # noqa: SLF001 测试校验 update 回滚快照目录
    assert record.snapshot_dir == snapshot_dirs[0]
    records = _read_log(log)
    latest_enable = [item for item in records if item["kind"] == "on_enable"][-1]
    assert latest_enable["helper"] == "v1"
    assert latest_enable["pid"] == status.worker["pid"]
    manager.unload(package_id)
    _assert_no_worker_process()


def test_reload_rolls_back_to_snapshot_worker_when_new_worker_load_fails(tmp_path, monkeypatch):
    snapshot_root = tmp_path / "snaps"
    snapshot_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(snapshot_root))
    package_id = "worker_rollback"
    log = tmp_path / "rollback.jsonl"
    root = _write_plugin_root(tmp_path / "pkg", package_id, log, helper_message="v1")
    manager = _manager()
    manager.register(root)
    manager.enable(package_id)
    enabled = manager.describe(package_id)
    old_pid = enabled["worker"]["pid"]

    (root / "helper.py").write_text("MESSAGE = 'v2'\n", encoding="utf-8")
    write_plugin_source(
        root,
        "raise RuntimeError('import boom')\n\n\ndef on_load(ctx):\n    pass\n",
        rel="plugin.py",
    )
    with pytest.raises(PluginLoadError) as exc_info:
        manager.reload(package_id)
    assert "装配失败" in str(exc_info.value) and "import boom" in str(exc_info.value)
    status = manager.get(package_id)
    assert status is not None
    assert status.state is PluginState.ENABLED
    assert "import boom" in status.last_error
    assert status.worker["alive"] is True
    assert status.worker["pid"] != old_pid
    snapshot_dirs = [item for item in snapshot_root.iterdir() if item.is_dir()]
    assert len(snapshot_dirs) == 1
    record = manager._records[package_id]  # noqa: SLF001 测试校验快照目录与回滚 worker
    assert record.snapshot_dir == snapshot_dirs[0]
    assert Path(record.module_file or "").resolve().is_relative_to(snapshot_dirs[0].resolve())
    records = _read_log(log)
    rollback_cycle = [item for item in records if item["kind"] == "on_enable"][-1]
    assert rollback_cycle["helper"] == "v1"
    assert rollback_cycle["pid"] == status.worker["pid"]

    (root / "helper.py").write_text("MESSAGE = 'v3'\n", encoding="utf-8")
    write_plugin_source(root, _worker_source(log), rel="plugin.py")
    reloaded = manager.reload(package_id)
    assert reloaded.state is PluginState.ENABLED
    assert reloaded.last_error == ""
    assert reloaded.worker["alive"] is True
    assert list(snapshot_root.iterdir()) == []
    records = _read_log(log)
    assert [item["helper"] for item in records if item["kind"] == "on_enable"][-1] == "v3"
    manager.unload(package_id)
    assert list(snapshot_root.iterdir()) == []
    _assert_no_worker_process()
