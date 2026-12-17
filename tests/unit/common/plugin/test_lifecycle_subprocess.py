# -*- coding: utf-8 -*-
"""子进程沙箱模式插件生命周期测试（回调子进程执行 / 硬超时 / 快照回滚 / 清理）。"""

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
from common.core.plugin.permissions import reset_permission_audit_hooks
from common.core.plugin.sandbox import reset_sandbox_manager
from tests.unit.common.plugin._runtime_plugin_fixtures import (
    write_manifest,
    write_plugin_source,
)


def _drop_runtime_modules() -> None:
    for name in [item for item in list(sys.modules) if item.startswith("_xadmin_runtime_plugin_")]:
        unload_plugin_module(name)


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
    _drop_runtime_modules()
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    reset_plugin_manager()


def _event_source(log_path: Path, *, raise_in: str = "", sleep_in: str = "") -> str:
    lines = [
        "import json",
        "import os",
        "import time",
        f"LOG = {str(log_path)!r}",
        "from .helper import MESSAGE",
        "import helper_abs",
        "",
        "",
        "def _log(kind, ctx=None):",
        "    record = {",
        "        'kind': kind,",
        "        'pid': os.getpid(),",
        "        'message': MESSAGE,",
        "        'absolute': helper_abs.VALUE,",
        "        'package_id': (ctx or {}).get('package_id'),",
        "        'version': (ctx or {}).get('version'),",
        "        'mode': (ctx or {}).get('mode'),",
        "        'permissions': (ctx or {}).get('permissions'),",
        "        'manifest_id': ((ctx or {}).get('manifest') or {}).get('id'),",
        "        'hook': (ctx or {}).get('hook'),",
        "    }",
        "    with open(LOG, 'a', encoding='utf-8') as stream:",
        "        stream.write(json.dumps(record, ensure_ascii=False) + '\\n')",
        "",
        "",
        "_log('import')",
        "",
    ]
    for name in ("on_load", "on_enable", "on_disable", "on_unload"):
        lines.extend([f"def {name}(ctx):", f"    _log('{name}', ctx)"])
        if raise_in == name:
            lines.append(f"    raise RuntimeError('{name} boom')")
        if sleep_in == name:
            lines.append("    time.sleep(30)")
        lines.append("")
    lines.extend(["def handle_hook(event, payload):", "    _log('handle_hook', payload)", ""])
    return "\n".join(lines)


def _write_plugin_files(
    root: Path,
    package_id: str,
    log_path: Path,
    *,
    helper_message: str = "v1",
    absolute_value: str = "abs1",
    version: str = "1.0.0",
    timeout_ms: int | None = None,
    source: str | None = None,
) -> Path:
    sandbox: dict[str, object] = {"mode": "subprocess"}
    if timeout_ms is not None:
        sandbox["timeoutMs"] = timeout_ms
    write_manifest(root, package_id, version=version, permissions=(), sandbox=sandbox)
    root.mkdir(parents=True, exist_ok=True)
    (root / "helper.py").write_text(f"MESSAGE = {helper_message!r}\n", encoding="utf-8")
    (root / "helper_abs.py").write_text(f"VALUE = {absolute_value!r}\n", encoding="utf-8")
    write_plugin_source(root, source if source is not None else _event_source(log_path), rel="plugin.py")
    return root


def _read_log(log_path: Path) -> list[dict[str, object]]:
    if not log_path.is_file():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _kinds(records: list[dict[str, object]]) -> list[str]:
    return [str(item["kind"]) for item in records]


def test_load_enable_callbacks_run_in_subprocess_with_context_and_helpers(tmp_path):
    package_id = "sub_rt"
    log = tmp_path / "events.jsonl"
    root = _write_plugin_files(
        tmp_path / "p1",
        package_id,
        log,
        helper_message="hello",
        absolute_value="abs-1",
    )
    manager = PluginRuntimeManager()
    manager.register(root)
    loaded = manager.load(package_id)
    assert loaded.state is PluginState.LOADED
    assert loaded.mode == "subprocess"
    assert loaded.module_name == ""
    assert loaded.module_path == str(root / "plugin.py")
    enabled = manager.enable(package_id)
    assert enabled.state is PluginState.ENABLED
    assert enabled.callbacks == ("on_load", "on_enable", "on_disable", "on_unload", "handle_hook")

    records = _read_log(log)
    assert records
    assert all(item["pid"] != os.getpid() for item in records)
    assert "import" in _kinds(records)
    load_record = [item for item in records if item["kind"] == "on_load"][-1]
    assert load_record["package_id"] == package_id
    assert load_record["version"] == "1.0.0"
    assert load_record["mode"] == "subprocess"
    assert load_record["permissions"] == []
    assert load_record["manifest_id"] == package_id
    assert load_record["message"] == "hello"
    assert load_record["absolute"] == "abs-1"
    hook_records = [item for item in records if item["kind"] == "handle_hook"]
    assert any(item["hook"] == "enable" for item in hook_records)
    assert _drop_host_imports(root) is False

    described = manager.describe(package_id)
    assert described["mode"] == "subprocess"
    assert described["callbacks"] == ["on_load", "on_enable", "on_disable", "on_unload", "handle_hook"]
    health = manager.health()
    plugin_entry = next(item for item in health["plugins"] if item["package_id"] == package_id)
    assert plugin_entry["mode"] == "subprocess"
    assert plugin_entry["callbacks"] == ["on_load", "on_enable", "on_disable", "on_unload", "handle_hook"]
    assert health["sandbox"]["subprocess"]["executed"] >= 1

    assert manager.disable(package_id).state is PluginState.DISABLED
    assert "on_disable" in _kinds(_read_log(log))
    assert manager.enable(package_id).state is PluginState.ENABLED
    assert "on_unload" not in _kinds(_read_log(log))
    result = manager.unload(package_id)
    assert result.state is PluginState.DISCOVERED
    assert result.callbacks == ()
    assert result.module_path == ""
    assert _kinds(_read_log(log)).count("on_unload") == 1
    assert _drop_host_imports(root) is False


def _drop_host_imports(root: Path) -> bool:
    """宿主进程是否加载了插件目录下的任何模块（返回 True 表示被污染）。"""

    for module in list(sys.modules.values()):
        file_value = getattr(module, "__file__", None)
        if isinstance(file_value, str) and file_value:
            try:
                if Path(file_value).resolve().is_relative_to(root.resolve()):
                    return True
            except OSError:
                continue
    return False


def test_no_arg_callback_is_adapted_in_subprocess(tmp_path):
    package_id = "sub_noarg"
    log = tmp_path / "noarg.jsonl"
    root = tmp_path / "pkg"
    source = "\n".join(
        [
            "import json",
            "import os",
            "from pathlib import Path",
            f"LOG = Path({str(log)!r})",
            "",
            "def on_load():",
            "    LOG.write_text(json.dumps({'pid': os.getpid()}), encoding='utf-8')",
            "",
        ]
    )
    write_manifest(root, package_id, sandbox={"mode": "subprocess"}, permissions=())
    write_plugin_source(root, source, rel="plugin.py")
    manager = PluginRuntimeManager()
    manager.register(root)
    status = manager.load(package_id)
    assert status.state is PluginState.LOADED
    payload = json.loads(log.read_text(encoding="utf-8"))
    assert payload["pid"] != os.getpid()
    manager.unload(package_id)


def test_callback_exception_marks_failed_and_isolates_host(tmp_path):
    manager = PluginRuntimeManager()
    log_load = tmp_path / "load.jsonl"
    root_load = _write_plugin_files(
        tmp_path / "load_fail",
        "sub_load_fail",
        log_load,
        source=_event_source(log_load, raise_in="on_load"),
    )
    manager.register(root_load)
    with pytest.raises(PluginLoadError) as load_exc:
        manager.load("sub_load_fail")
    assert load_exc.value.stage == "load"
    status = manager.get("sub_load_fail")
    assert status.state is PluginState.FAILED
    assert "on_load boom" in status.last_error
    assert status.module_name == ""
    assert status.module_path == ""
    assert status.callbacks == ()
    assert all(item["pid"] != os.getpid() for item in _read_log(log_load))

    log_enable = tmp_path / "enable.jsonl"
    root_enable = _write_plugin_files(
        tmp_path / "enable_fail",
        "sub_enable_fail",
        log_enable,
        source=_event_source(log_enable, raise_in="on_enable"),
    )
    manager.register(root_enable)
    with pytest.raises(PluginLoadError) as enable_exc:
        manager.enable("sub_enable_fail")
    assert enable_exc.value.stage == "enable"
    status = manager.get("sub_enable_fail")
    assert status.state is PluginState.FAILED
    assert "on_enable boom" in status.last_error
    assert status.callbacks == ()

    log_ok = tmp_path / "ok.jsonl"
    root_ok = _write_plugin_files(tmp_path / "ok", "sub_ok", log_ok)
    manager.register(root_ok)
    assert manager.enable("sub_ok").state is PluginState.ENABLED
    assert _kinds(_read_log(log_ok)).count("on_enable") == 1
    manager.unload("sub_ok")


def test_callback_timeout_kills_subprocess_and_marks_failed(tmp_path):
    try:
        import psutil
    except ImportError:  # pragma: no cover - 可选诊断依赖
        psutil = None
    manager = PluginRuntimeManager()
    log = tmp_path / "slow.jsonl"
    root = _write_plugin_files(
        tmp_path / "slow",
        "sub_slow",
        log,
        timeout_ms=100,
        source=_event_source(log, sleep_in="on_enable"),
    )
    manager.register(root)
    assert manager.load("sub_slow").state is PluginState.LOADED
    started = time.perf_counter()
    with pytest.raises(PluginLoadError) as exc_info:
        manager.enable("sub_slow")
    elapsed = time.perf_counter() - started
    assert elapsed < 3.0
    assert "超时" in str(exc_info.value)
    status = manager.get("sub_slow")
    assert status.state is PluginState.FAILED
    assert "超时" in status.last_error
    assert status.module_path == ""
    if psutil is not None:
        leftovers = [
            child
            for child in psutil.Process(os.getpid()).children(recursive=True)
            if "sandbox_worker" in " ".join(child.cmdline())
        ]
        assert leftovers == []

    log_load = tmp_path / "slow_load.jsonl"
    root_load = _write_plugin_files(
        tmp_path / "slow_load",
        "sub_slow_load",
        log_load,
        timeout_ms=100,
        source=_event_source(log_load, sleep_in="on_load"),
    )
    manager.register(root_load)
    started = time.perf_counter()
    with pytest.raises(PluginLoadError) as load_exc:
        manager.load("sub_slow_load")
    assert time.perf_counter() - started < 3.0
    assert "超时" in str(load_exc.value)
    assert manager.get("sub_slow_load").state is PluginState.FAILED

    log_ok = tmp_path / "healthy.jsonl"
    root_ok = _write_plugin_files(tmp_path / "healthy", "sub_healthy", log_ok)
    manager.register(root_ok)
    assert manager.enable("sub_healthy").state is PluginState.ENABLED
    assert "on_enable" in _kinds(_read_log(log_ok))
    manager.unload("sub_healthy")


def test_subprocess_lifecycle_callbacks_and_version_switch(tmp_path):
    package_id = "sub_switch"
    log = tmp_path / "switch.jsonl"
    root1 = _write_plugin_files(tmp_path / "v1", package_id, log, helper_message="v1", version="1.0.0")
    manager = PluginRuntimeManager()
    manager.register(root1)
    manager.enable(package_id)
    assert manager.disable(package_id).state is PluginState.DISABLED
    assert manager.enable(package_id).state is PluginState.ENABLED
    records = _read_log(log)
    assert [item["message"] for item in records if item["kind"] == "on_enable"] == ["v1", "v1"]

    root2 = _write_plugin_files(tmp_path / "v2", package_id, log, helper_message="v2", version="2.0.0")
    updated = manager.update(package_id, root2)
    assert updated.state is PluginState.ENABLED
    assert updated.version == "2.0.0"
    assert updated.path == str(root2)
    assert updated.restart_count == 1
    assert updated.last_error == ""
    records = _read_log(log)
    assert any(item["kind"] == "on_disable" and item["message"] == "v1" for item in records)
    assert [item["message"] for item in records if item["kind"] == "on_enable"][-1] == "v2"

    (root2 / "helper.py").write_text("MESSAGE = 'v3'\n", encoding="utf-8")
    write_plugin_source(root2, _event_source(log), rel="plugin.py")
    reloaded = manager.reload(package_id)
    assert reloaded.state is PluginState.ENABLED
    assert reloaded.version == "2.0.0"
    assert reloaded.restart_count == 2
    records = _read_log(log)
    assert any(item["kind"] == "on_disable" and item["message"] == "v2" for item in records)
    assert [item["message"] for item in records if item["kind"] == "on_enable"][-1] == "v3"

    assert manager.disable(package_id).state is PluginState.DISABLED
    unloaded = manager.unload(package_id)
    assert unloaded.state is PluginState.DISCOVERED
    assert unloaded.callbacks == ()
    records = _read_log(log)
    assert any(item["kind"] == "on_disable" and item["message"] == "v3" for item in records)
    assert any(item["kind"] == "on_unload" and item["message"] == "v3" for item in records)
    assert _drop_host_imports(root2) is False


def test_subprocess_hot_reload_failure_rolls_back_old_helper_and_recovers(tmp_path, monkeypatch):
    snapshot_root = tmp_path / "snaps"
    snapshot_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(snapshot_root))
    package_id = "sub_rollback"
    log = tmp_path / "rollback.jsonl"
    root = _write_plugin_files(tmp_path / "pkg", package_id, log, helper_message="v1")
    manager = PluginRuntimeManager()
    manager.register(root)
    manager.enable(package_id)

    (root / "helper.py").write_text("MESSAGE = 'v2'\n", encoding="utf-8")
    write_plugin_source(root, _event_source(log, raise_in="on_enable"), rel="plugin.py")
    with pytest.raises(PluginLoadError) as exc_info:
        manager.reload(package_id)
    assert "装配失败" in str(exc_info.value) and "on_enable boom" in str(exc_info.value)
    status = manager.get(package_id)
    assert status.state is PluginState.ENABLED
    assert status.version == "1.0.0"
    assert "on_enable boom" in status.last_error
    assert status.mode == "subprocess"
    assert "on_enable" in status.callbacks
    snapshot_dirs = [item for item in snapshot_root.iterdir() if item.is_dir()]
    assert len(snapshot_dirs) == 1
    record = manager._records[package_id]  # noqa: SLF001 测试直接校验快照回退目录与记录状态
    assert record.snapshot_dir == snapshot_dirs[0]
    assert Path(record.module_file).resolve().is_relative_to(snapshot_dirs[0].resolve())

    records = _read_log(log)
    assert any(item["kind"] == "on_disable" and item["message"] == "v1" for item in records)
    assert not any(item["kind"] == "on_disable" and item["message"] == "v2" for item in records)
    lifecycle = [item for item in records if item["kind"] in {"on_load", "on_enable"}]
    assert [item["message"] for item in lifecycle[-2:]] == ["v1", "v1"]

    # 磁盘仍是新坏版本时，旧版本仍可禁用 / 重新启用并保持旧 helper 行为
    assert manager.disable(package_id).state is PluginState.DISABLED
    records = _read_log(log)
    assert [item["message"] for item in records if item["kind"] == "on_disable"][-1] == "v1"
    assert manager.enable(package_id).state is PluginState.ENABLED
    records = _read_log(log)
    assert [item["message"] for item in records if item["kind"] == "on_enable"][-1] == "v1"

    # 修好磁盘后 reload 成功切到新版本，快照临时目录清理
    (root / "helper.py").write_text("MESSAGE = 'v3'\n", encoding="utf-8")
    (root / "helper_abs.py").write_text("VALUE = 'abs3'\n", encoding="utf-8")
    write_plugin_source(root, _event_source(log), rel="plugin.py")
    reloaded = manager.reload(package_id)
    assert reloaded.state is PluginState.ENABLED
    assert reloaded.last_error == ""
    assert reloaded.restart_count == 1
    records = _read_log(log)
    assert any(item["kind"] == "on_disable" and item["message"] == "v1" for item in records)
    assert [item["message"] for item in records if item["kind"] == "on_enable"][-1] == "v3"
    assert list(snapshot_root.iterdir()) == []
    assert record.snapshot_dir is None
    assert record.module_file == root / "plugin.py"
    manager.unload(package_id)


def test_subprocess_reload_failure_for_syntax_or_manifest_keeps_old_version(tmp_path):
    package_id = "sub_broken"
    log = tmp_path / "broken.jsonl"
    root = _write_plugin_files(tmp_path / "pkg", package_id, log, helper_message="v1")
    manager = PluginRuntimeManager()
    manager.register(root)
    manager.enable(package_id)

    write_plugin_source(root, "def broken(:\n", rel="plugin.py")
    with pytest.raises(PluginLoadError):
        manager.reload(package_id)
    status = manager.get(package_id)
    assert status.state is PluginState.ENABLED
    assert status.last_error
    assert manager.disable(package_id).state is PluginState.DISABLED
    assert [item["message"] for item in _read_log(log) if item["kind"] == "on_disable"][-1] == "v1"
    assert manager.enable(package_id).state is PluginState.ENABLED
    assert [item["message"] for item in _read_log(log) if item["kind"] == "on_enable"][-1] == "v1"

    (root / "xadmin.json").write_text("{bad json", encoding="utf-8")
    with pytest.raises(PluginLoadError):
        manager.reload(package_id)
    status = manager.get(package_id)
    assert status.state is PluginState.ENABLED
    assert status.last_error
    assert manager.disable(package_id).state is PluginState.DISABLED
    assert [item["message"] for item in _read_log(log) if item["kind"] == "on_disable"][-1] == "v1"

    write_manifest(root, package_id, version="2.0.0", permissions=(), sandbox={"mode": "subprocess"})
    (root / "helper.py").write_text("MESSAGE = 'v2'\n", encoding="utf-8")
    write_plugin_source(root, _event_source(log), rel="plugin.py")
    reloaded = manager.reload(package_id)
    assert reloaded.state is PluginState.DISABLED
    assert reloaded.version == "2.0.0"
    enabled = manager.enable(package_id)
    assert enabled.state is PluginState.ENABLED
    assert [item["message"] for item in _read_log(log) if item["kind"] == "on_enable"][-1] == "v2"
    record = manager._records[package_id]  # noqa: SLF001 测试直接校验卸载清理
    manager.unload(package_id)
    assert record.snapshot_dir is None
