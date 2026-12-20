# -*- coding: utf-8 -*-
"""插件全文件快照测试：非 Python 资源捕获 / 物化 / 回滚恢复 / 子进程快照目录资源读取。"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import pytest

from common.core.capability import get_capability, reset_capabilities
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
from common.core.plugin.lifecycle_snapshot import (
    capture_plugin_snapshot,
    collect_plugin_files,
    collect_plugin_sources,
)
from common.core.plugin.lifecycle_snapshot_store import cleanup_snapshot_dir, materialize_snapshot
from common.core.plugin.lifecycle_subprocess import stop_record_worker
from common.core.plugin.permissions import reset_permission_audit_hooks
from common.core.plugin.sandbox import reset_sandbox_manager
from tests.unit.common.plugin._runtime_plugin_fixtures import (
    DEFAULT_CAPABILITY,
    DEFAULT_PERMISSIONS,
    write_manifest,
    write_plugin_source,
)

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


def _resource_plugin_source() -> str:
    return (
        "import json\n"
        "from pathlib import Path\n"
        f"CAPABILITY = {DEFAULT_CAPABILITY!r}\n"
        "BASE = Path(__file__).parent\n\n\n"
        "def register(ctx):\n"
        "    data = json.loads((BASE / 'data.json').read_text(encoding='utf-8'))['value']\n"
        "    page = (BASE / 'templates' / 'page.html').read_text(encoding='utf-8')\n"
        "    value = data + ':' + page\n"
        "    ctx.provide_capability(CAPABILITY, lambda: value, replace=True)\n"
    )


def _write_resource_plugin(root: Path, package_id: str, value: str) -> Path:
    write_manifest(root, package_id, permissions=DEFAULT_PERMISSIONS)
    (root / "data.json").write_text(json.dumps({"value": value}), encoding="utf-8")
    (root / "templates").mkdir(parents=True, exist_ok=True)
    (root / "templates" / "page.html").write_text(f"<p>{value}</p>", encoding="utf-8")
    write_plugin_source(root, _resource_plugin_source(), rel="plugin.py")
    return root


def test_collect_plugin_files_includes_resources_skips_cache_and_materializes(tmp_path):
    root = tmp_path / "pkg"
    write_plugin_source(root, "from .helper import VALUE\nTOTAL = VALUE\n", rel="plugin.py")
    (root / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "data.json").write_text('{"v": 1}', encoding="utf-8")
    (root / "templates").mkdir()
    (root / "templates" / "page.html").write_text("<p>hi</p>", encoding="utf-8")
    (root / "locales").mkdir()
    (root / "locales" / "zh.json").write_text('{"k": "中文"}', encoding="utf-8")
    (root / "blob.bin").write_bytes(b"\x00\x01\xffbinary")
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "junk.pyc").write_bytes(b"\x00")
    (root / "stale.pyc").write_bytes(b"\x00")
    (root / ".hidden").mkdir()
    (root / ".hidden" / "secret.txt").write_text("x", encoding="utf-8")
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    snapshot_dir_inside = root / "xadmin_plugin_snapshot_old"
    snapshot_dir_inside.mkdir()
    (snapshot_dir_inside / "data.json").write_text("{}", encoding="utf-8")

    files = collect_plugin_files(root)
    assert set(files) == {
        "plugin.py",
        "helper.py",
        "data.json",
        "templates/page.html",
        "locales/zh.json",
        "blob.bin",
    }
    assert isinstance(files["plugin.py"], str)
    assert isinstance(files["data.json"], bytes)
    assert files["blob.bin"] == b"\x00\x01\xffbinary"
    assert set(collect_plugin_sources(root)) == {"plugin.py", "helper.py"}

    snapshot = capture_plugin_snapshot("snap_files", root, root / "plugin.py")
    assert snapshot is not None
    assert snapshot.entry == "plugin.py"
    assert set(snapshot.files) == set(files)
    materialized = materialize_snapshot(snapshot)
    try:
        assert (materialized / "data.json").read_text(encoding="utf-8") == '{"v": 1}'
        assert (materialized / "templates" / "page.html").read_text(encoding="utf-8") == "<p>hi</p>"
        assert (materialized / "locales" / "zh.json").read_text(encoding="utf-8") == '{"k": "中文"}'
        assert (materialized / "blob.bin").read_bytes() == b"\x00\x01\xffbinary"
        assert (materialized / "plugin.py").read_text(encoding="utf-8").startswith("from .helper")
        assert not (materialized / "__pycache__").exists()
        assert not (materialized / ".hidden").exists()
        assert not (materialized / "xadmin_plugin_snapshot_old").exists()
    finally:
        cleanup_snapshot_dir(materialized)
    assert not materialized.exists()


def test_snapshot_skips_oversized_files(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr("common.core.plugin.lifecycle_snapshot._MAX_SNAPSHOT_FILE_BYTES", 8)
    root = tmp_path / "size"
    write_plugin_source(root, "VALUE = 1\n")
    (root / "small.txt").write_text("abc", encoding="utf-8")
    (root / "big.txt").write_text("0123456789", encoding="utf-8")
    with caplog.at_level("WARNING"):
        snapshot = capture_plugin_snapshot("snap_size", root, root / "plugin.py")
    assert snapshot is not None
    assert "small.txt" in snapshot.files
    assert "big.txt" not in snapshot.files
    assert snapshot.skipped == {"big.txt": "file_too_large"}
    assert any("big.txt" in record.getMessage() and "跳过" in record.getMessage() for record in caplog.records)


def test_snapshot_records_file_count_and_total_bytes_skips(tmp_path, monkeypatch, caplog):
    root = tmp_path / "count"
    write_plugin_source(root, "VALUE = 1\n")
    for name in ("a.txt", "b.txt", "c.txt"):
        (root / name).write_text(name, encoding="utf-8")
    monkeypatch.setattr("common.core.plugin.lifecycle_snapshot._MAX_SNAPSHOT_FILES", 2)
    with caplog.at_level("WARNING"):
        snapshot = capture_plugin_snapshot("snap_count", root, root / "plugin.py")
    assert snapshot is not None
    assert snapshot.skipped == {"c.txt": "file_count_exceeded"}
    assert any("c.txt" in record.getMessage() for record in caplog.records)

    caplog.clear()
    monkeypatch.setattr("common.core.plugin.lifecycle_snapshot._MAX_SNAPSHOT_FILES", 1000)
    monkeypatch.setattr("common.core.plugin.lifecycle_snapshot._MAX_SNAPSHOT_TOTAL_BYTES", 10)
    with caplog.at_level("WARNING"):
        limited = capture_plugin_snapshot("snap_total", root, root / "plugin.py")
    assert limited is not None
    assert limited.skipped
    assert all(reason == "total_bytes_exceeded" for reason in limited.skipped.values())
    assert any(
        "total_bytes_exceeded" in record.getMessage() or "跳过" in record.getMessage() for record in caplog.records
    )


def test_snapshot_temp_dir_registered_for_atexit_cleanup(tmp_path, monkeypatch):
    from common.core.plugin import lifecycle_snapshot_store as store

    snapshot_root = tmp_path / "snaps"
    snapshot_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(snapshot_root))
    root = tmp_path / "pkg"
    write_plugin_source(root, "VALUE = 1\n")
    snapshot = capture_plugin_snapshot("snap_atexit", root, root / "plugin.py")
    assert snapshot is not None
    materialized = materialize_snapshot(snapshot)
    assert materialized in store._ACTIVE_SNAPSHOT_DIRS  # noqa: SLF001 测试核验 atexit 兜底登记
    store._cleanup_active_snapshot_dirs()  # noqa: SLF001 测试核验进程退出清理入口
    assert not materialized.exists()
    assert materialized not in store._ACTIVE_SNAPSHOT_DIRS  # noqa: SLF001


@pytest.mark.parametrize("damage", ["corrupt", "delete"])
def test_reload_rollback_restores_resource_files_and_recovers(tmp_path, monkeypatch, damage):
    snapshot_root = tmp_path / "snaps"
    snapshot_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(snapshot_root))
    package_id = "snap_res"
    root = _write_resource_plugin(tmp_path / "pkg", package_id, "v1")
    manager = _manager()
    manager.register(root)
    manager.enable(package_id)
    assert get_capability(DEFAULT_CAPABILITY)() == "v1:<p>v1</p>"

    data_file = root / "data.json"
    page_file = root / "templates" / "page.html"
    if damage == "corrupt":
        data_file.write_text("{broken", encoding="utf-8")
        page_file.write_text("<p>broken</p>", encoding="utf-8")
    else:
        data_file.unlink()
        page_file.unlink()
    write_plugin_source(root, _resource_plugin_source(), rel="plugin.py")
    with pytest.raises(PluginLoadError) as exc_info:
        manager.reload(package_id)
    message = str(exc_info.value)
    assert any(token in message for token in ("JSONDecodeError", "FileNotFoundError", "No such file"))
    status = manager.get(package_id)
    assert status is not None
    assert status.state is PluginState.ENABLED
    assert status.last_error
    assert get_capability(DEFAULT_CAPABILITY)() == "v1:<p>v1</p>"
    snapshot_dirs = [item for item in snapshot_root.iterdir() if item.is_dir()]
    assert len(snapshot_dirs) == 1
    assert json.loads((snapshot_dirs[0] / "data.json").read_text(encoding="utf-8"))["value"] == "v1"
    assert (snapshot_dirs[0] / "templates" / "page.html").read_text(encoding="utf-8") == "<p>v1</p>"

    _write_resource_plugin(root, package_id, "v2")
    reloaded = manager.reload(package_id)
    assert reloaded.state is PluginState.ENABLED
    assert reloaded.last_error == ""
    assert get_capability(DEFAULT_CAPABILITY)() == "v2:<p>v2</p>"
    assert list(snapshot_root.iterdir()) == []
    manager.unload(package_id)
    assert list(snapshot_root.iterdir()) == []


def test_rollback_failure_cleans_snapshot_temp_dir(tmp_path, monkeypatch):
    snapshot_root = tmp_path / "snaps"
    snapshot_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(snapshot_root))
    package_id = "snap_fail_clean"
    log = tmp_path / "fail.jsonl"
    root = _write_subprocess_resource_plugin(tmp_path / "pkg", package_id, log, "v1")
    manager = _manager()
    manager.register(root)
    manager.enable(package_id)

    def broken_worker(*args, **kwargs):
        raise RuntimeError("worker start boom")

    monkeypatch.setattr("common.core.plugin.lifecycle_subprocess.ensure_record_worker", broken_worker)
    with pytest.raises(PluginLoadError) as exc_info:
        manager.reload(package_id)
    assert "旧版本回滚失败" in str(exc_info.value)
    status = manager.get(package_id)
    assert status is not None and status.state is PluginState.FAILED
    assert "worker start boom" in status.last_error
    assert list(snapshot_root.iterdir()) == []


def _subprocess_resource_source(log_path: Path, *, raise_in: str = "") -> str:
    lines = [
        "import json",
        "import os",
        "from pathlib import Path",
        "from .helper import MESSAGE",
        f"LOG = {str(log_path)!r}",
        "BASE = Path(__file__).parent",
        "",
        "",
        "def _record(kind, ctx=None, *, read=True):",
        "    record = {",
        "        'kind': kind,",
        "        'pid': os.getpid(),",
        "        'message': MESSAGE,",
        "        'file': __file__,",
        "        'cwd': os.getcwd(),",
        "        'context_path': (ctx or {}).get('path'),",
        "    }",
        "    if read:",
        "        record['data'] = json.loads((BASE / 'data.json').read_text(encoding='utf-8'))['value']",
        "        record['page'] = (BASE / 'templates' / 'page.html').read_text(encoding='utf-8')",
        "        record['relative'] = (Path('data.json')).read_text(encoding='utf-8')",
        "    with open(LOG, 'a', encoding='utf-8') as stream:",
        "        stream.write(json.dumps(record, ensure_ascii=False) + '\\n')",
        "",
        "",
        "def on_load(ctx):",
        "    _record('on_load', ctx)",
        f"    if {raise_in!r} == 'on_load':",
        "        raise RuntimeError('on_load boom')",
        "",
        "",
        "def on_enable(ctx):",
        "    _record('on_enable', ctx)",
        f"    if {raise_in!r} == 'on_enable':",
        "        raise RuntimeError('on_enable boom')",
        "",
        "",
        "def on_disable(ctx):",
        "    _record('on_disable', ctx, read=False)",
        "",
        "",
        "def on_unload(ctx):",
        "    _record('on_unload', ctx, read=False)",
        "",
    ]
    return "\n".join(lines)


def _write_subprocess_resource_plugin(root: Path, package_id: str, log: Path, value: str) -> Path:
    write_manifest(root, package_id, permissions=(), sandbox={"mode": "subprocess"})
    (root / "helper.py").write_text("MESSAGE = 'helper'\n", encoding="utf-8")
    (root / "data.json").write_text(json.dumps({"value": value}), encoding="utf-8")
    (root / "templates").mkdir(parents=True, exist_ok=True)
    (root / "templates" / "page.html").write_text(f"<p>{value}</p>", encoding="utf-8")
    write_plugin_source(root, _subprocess_resource_source(log), rel="plugin.py")
    return root


def _read_log(log: Path) -> list[dict[str, object]]:
    if not log.is_file():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_subprocess_worker_reads_resources_from_snapshot_dir_after_rollback(tmp_path, monkeypatch):
    snapshot_root = tmp_path / "snaps"
    snapshot_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(snapshot_root))
    package_id = "snap_sub_res"
    log = tmp_path / "sub.jsonl"
    root = _write_subprocess_resource_plugin(tmp_path / "pkg", package_id, log, "v1")
    manager = _manager()
    manager.register(root)
    manager.enable(package_id)
    first = _read_log(log)
    assert first[-1]["kind"] == "on_enable"
    assert first[-1]["data"] == "v1"
    assert first[-1]["page"] == "<p>v1</p>"
    assert json.loads(str(first[-1]["relative"]))["value"] == "v1"
    assert Path(str(first[-1]["file"])).resolve() == (root / "plugin.py").resolve()
    assert Path(str(first[-1]["cwd"])).resolve() == root.resolve()
    assert Path(str(first[-1]["context_path"])).resolve() == root.resolve()

    (root / "data.json").write_text("{broken", encoding="utf-8")
    (root / "templates" / "page.html").write_text("<p>broken</p>", encoding="utf-8")
    write_plugin_source(root, _subprocess_resource_source(log, raise_in="on_enable"), rel="plugin.py")
    with pytest.raises(PluginLoadError) as exc_info:
        manager.reload(package_id)
    assert "JSONDecodeError" in str(exc_info.value)
    status = manager.get(package_id)
    assert status is not None and status.state is PluginState.ENABLED
    snapshot_dirs = [item for item in snapshot_root.iterdir() if item.is_dir()]
    assert len(snapshot_dirs) == 1
    snapshot_dir = snapshot_dirs[0]
    records = _read_log(log)
    rollback_enable = [item for item in records if item["kind"] == "on_enable"][-1]
    assert rollback_enable["data"] == "v1"
    assert rollback_enable["page"] == "<p>v1</p>"
    assert Path(str(rollback_enable["file"])).resolve().is_relative_to(snapshot_dir.resolve())
    assert Path(str(rollback_enable["cwd"])).resolve() == snapshot_dir.resolve()
    assert Path(str(rollback_enable["context_path"])).resolve() == snapshot_dir.resolve()

    _write_subprocess_resource_plugin(root, package_id, log, "v2")
    reloaded = manager.reload(package_id)
    assert reloaded.state is PluginState.ENABLED
    assert reloaded.last_error == ""
    assert list(snapshot_root.iterdir()) == []
    records = _read_log(log)
    latest_enable = [item for item in records if item["kind"] == "on_enable"][-1]
    assert latest_enable["data"] == "v2"
    assert latest_enable["page"] == "<p>v2</p>"
    manager.unload(package_id)
    assert list(snapshot_root.iterdir()) == []


def test_snapshot_capture_failure_cleans_partial_temp_dir(tmp_path, monkeypatch):
    snapshot_root = tmp_path / "snaps"
    snapshot_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(snapshot_root))
    root = _write_resource_plugin(tmp_path / "pkg", "snap_partial", "v1")
    snapshot = capture_plugin_snapshot("snap_partial", root, root / "plugin.py")
    assert snapshot is not None

    def broken_exec(*args, **kwargs):
        raise RuntimeError("exec boom")

    monkeypatch.setattr("common.core.plugin.lifecycle_snapshot.load_plugin_module", broken_exec)
    from common.core.plugin.lifecycle_snapshot import load_snapshot_module

    with pytest.raises(RuntimeError, match="exec boom"):
        load_snapshot_module(snapshot, 1)
    assert list(snapshot_root.iterdir()) == []
