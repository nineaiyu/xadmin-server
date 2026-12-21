# -*- coding: utf-8 -*-
"""运行时插件 watcher 浸泡 / 泄漏 / 异常隔离测试."""

from __future__ import annotations

import gc
import json
import os
import subprocess
import sys
import threading
import time
import weakref
from pathlib import Path
from typing import Any

from common.core.plugin.lifecycle import PluginState
from devtools.services import plugin_runtime_watch
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_runtime_store import read_state, state_file, write_state
from devtools.services.plugin_runtime_watch import RuntimeWatcher
from tests.unit.devtools._plugin_runtime_helpers import (
    clean_runtime_globals,  # noqa: F401 自动清理插件进程级单例
    plugin_source,
    write_plugin,
)

PLUGIN_ID = "acme_p"
WATCHER_NAME = "xadmin-plugin-runtime-watcher"
MODULE_PREFIX = "_xadmin_runtime_plugin_"
REPO_ROOT = Path(__file__).resolve().parents[3]
SOAK_SCRIPT = REPO_ROOT / "scripts" / "plugin_runtime_watch_soak.py"


def _wait_until(predicate: Any, timeout: float = 3.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def _watcher_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == WATCHER_NAME and thread.is_alive()]


def _runtime_modules() -> list[str]:
    return [name for name in sys.modules if name.startswith(MODULE_PREFIX)]


def _search_values(host: RuntimePluginHost, query: str = "q") -> list[str]:
    report = host.manager.extension_registry.call("core.search.provider", query)
    values: list[str] = []
    for batch in report.results:
        for item in batch:
            if isinstance(item, dict):
                values.append(str(item.get("value", "")))
    return values


def _atomic_write_plugin(root: Path, plugin_dir: Path, source: str) -> None:
    tmp = root / ".soak-write.tmp"
    tmp.write_text(source, encoding="utf-8")
    os.replace(tmp, plugin_dir / "plugin.py")


class TestWatcherSoak:
    def test_direct_reload_changed_30_cycles_without_module_or_record_leak(self, tmp_path):
        plugin_dir = write_plugin(tmp_path, PLUGIN_ID, source=plugin_source("v0", search=True))
        write_state(tmp_path, [PLUGIN_ID])
        host = RuntimePluginHost(tmp_path)
        host.sync()
        host.scan_changes()
        base_threads = len(_watcher_threads())
        refs: list[weakref.ReferenceType[Any]] = []

        for cycle in range(1, 31):
            version = f"v{cycle}"
            modules_before = _runtime_modules()
            assert len(modules_before) == 1
            refs.append(weakref.ref(sys.modules[modules_before[0]]))
            _atomic_write_plugin(tmp_path, plugin_dir, plugin_source(version, search=True))
            result = host.reload_changed()

            assert result["changed"] is True
            assert result["reloaded"] == [PLUGIN_ID]
            assert _search_values(host) == [f"{version}:q"]
            assert host.manager.get(PLUGIN_ID).state is PluginState.ENABLED
            modules_after = _runtime_modules()
            assert len(modules_after) == 1 and modules_after != modules_before

            if cycle % 5 == 0:
                write_state(tmp_path, [])
                host.reload_changed()
                assert host.manager.get(PLUGIN_ID).state is PluginState.DISCOVERED
                assert _search_values(host) == []
                assert _runtime_modules() == []
                write_state(tmp_path, [PLUGIN_ID])
                host.reload_changed()
                assert host.manager.get(PLUGIN_ID).state is PluginState.ENABLED
                assert _search_values(host) == [f"{version}:q"]
                assert len(_runtime_modules()) == 1

            if cycle % 10 == 0:
                write_plugin(tmp_path, "extra_p", source=plugin_source(f"ex{cycle}"))
                write_state(tmp_path, [PLUGIN_ID, "extra_p"])
                added = host.reload_changed()
                assert added["changed"] is True
                assert host.manager.get("extra_p").state is PluginState.ENABLED
                assert len(_runtime_modules()) == 2

                (tmp_path / "extra_p").rename(tmp_path / f".extra-removed-{cycle}")
                removed = host.reload_changed()
                assert "extra_p" in removed["removed_ids"]
                assert host.manager.get("extra_p") is None
                write_state(tmp_path, [PLUGIN_ID])
                host.reload_changed()
                assert read_state(tmp_path)["enabled"] == [PLUGIN_ID]
                assert len(_runtime_modules()) == 1

        del host
        host = RuntimePluginHost(tmp_path)
        host.sync()
        assert set(host.manifests) == {PLUGIN_ID}
        assert set(host.manager.status_map()) == {PLUGIN_ID}
        assert host.errors == [] and host.problems == []
        assert len(host.state.manifests) == 1
        assert len(_runtime_modules()) == 1
        assert len(_watcher_threads()) == base_threads
        gc.collect()
        assert all(ref() is None for ref in refs)

    def test_watcher_20_cycles_single_thread_and_no_module_growth(self, tmp_path):
        plugin_dir = write_plugin(tmp_path, PLUGIN_ID, source=plugin_source("v0", search=True))
        write_state(tmp_path, [PLUGIN_ID])
        host = RuntimePluginHost(tmp_path)
        host.sync()
        assert len(_watcher_threads()) == 0
        try:
            assert host.start_watcher(interval=0.01) is True
            assert len(_watcher_threads()) == 1
            for cycle in range(1, 21):
                version = f"v{cycle}"
                _atomic_write_plugin(tmp_path, plugin_dir, plugin_source(version, search=True))
                assert _wait_until(lambda expected=version: _search_values(host) == [f"{expected}:q"])
                assert host.manager.get(PLUGIN_ID).state is PluginState.ENABLED
                assert len(_watcher_threads()) == 1
                assert len(_runtime_modules()) == 1
                if cycle % 5 == 0:
                    write_state(tmp_path, [])
                    assert _wait_until(lambda: host.manager.get(PLUGIN_ID).state is PluginState.DISCOVERED)
                    write_state(tmp_path, [PLUGIN_ID])
                    assert _wait_until(
                        lambda expected=version: (
                            host.manager.get(PLUGIN_ID).state is PluginState.ENABLED
                            and _search_values(host) == [f"{expected}:q"]
                        )
                    )
                    assert len(_runtime_modules()) == 1
        finally:
            assert host.stop_watcher() is True
        assert host.is_watching() is False
        assert _watcher_threads() == []
        assert len(_runtime_modules()) == 1

    def test_watcher_callback_exception_and_corrupt_inputs_recover(self, tmp_path, monkeypatch):
        plugin_dir = write_plugin(tmp_path, PLUGIN_ID, source=plugin_source("v1", search=True))
        write_state(tmp_path, [PLUGIN_ID])
        host = RuntimePluginHost(tmp_path)
        host.sync()
        original_snapshot = plugin_runtime_watch.snapshot_root
        remaining = {"errors": 2}

        def flaky_snapshot(root: Path) -> dict[str, Any]:
            if remaining["errors"] > 0:
                remaining["errors"] -= 1
                raise PermissionError("simulated snapshot failure")
            return original_snapshot(root)

        try:
            assert host.start_watcher(interval=0.01) is True
            monkeypatch.setattr(plugin_runtime_watch, "snapshot_root", flaky_snapshot)
            assert _wait_until(lambda: remaining["errors"] == 0)
            assert host.is_watching() is True

            _atomic_write_plugin(tmp_path, plugin_dir, plugin_source("v2", search=True))
            assert _wait_until(lambda: _search_values(host) == ["v2:q"])
            assert host.is_watching() is True

            (plugin_dir / "xadmin.json").write_text("{broken", encoding="utf-8")
            assert _wait_until(lambda: any(item.code == "XADM-PKG-101" for item in host.errors))
            assert host.is_watching() is True
            write_plugin(tmp_path, PLUGIN_ID, version="1.1.0", source=plugin_source("v3", search=True))
            assert _wait_until(
                lambda: (
                    host.manager.get(PLUGIN_ID) is not None
                    and host.manager.get(PLUGIN_ID).state is PluginState.ENABLED
                    and _search_values(host) == ["v3:q"]
                )
            )
            assert _wait_until(lambda: not host.errors)

            state_file(tmp_path).write_text("{broken", encoding="utf-8")
            assert _wait_until(lambda: host.manager.get(PLUGIN_ID).state is PluginState.DISCOVERED)
            assert host.is_watching() is True
            write_state(tmp_path, [PLUGIN_ID])
            assert _wait_until(
                lambda: host.manager.get(PLUGIN_ID).state is PluginState.ENABLED and _search_values(host) == ["v3:q"]
            )
            _atomic_write_plugin(tmp_path, plugin_dir, plugin_source("v4", search=True))
            assert _wait_until(lambda: _search_values(host) == ["v4:q"])
            assert host.is_watching() is True
        finally:
            host.stop_watcher()
        assert _watcher_threads() == []
        assert len(_runtime_modules()) == 1

    def test_runtime_watcher_isolates_repeated_callback_exceptions(self):
        calls: list[int] = []

        def callback() -> None:
            calls.append(len(calls) + 1)
            if len(calls) <= 3:
                raise RuntimeError("boom")

        watcher = RuntimeWatcher(callback, interval=0.01)
        try:
            watcher.start()
            assert _wait_until(lambda: len(calls) >= 5)
            assert watcher.is_alive() is True
        finally:
            watcher.stop()
        assert watcher.is_alive() is False

    def test_watcher_start_stop_cycles_leave_no_threads(self, tmp_path):
        write_plugin(tmp_path, PLUGIN_ID, source=plugin_source("v0", search=True))
        write_state(tmp_path, [PLUGIN_ID])
        host = RuntimePluginHost(tmp_path)
        host.sync()
        baseline = len(_watcher_threads())
        for _ in range(8):
            assert host.start_watcher(interval=0.01) is True
            assert host.start_watcher(interval=0.01) is False
            assert len(_watcher_threads()) == baseline + 1
            assert host.stop_watcher() is True
            assert host.stop_watcher() is False
            assert len(_watcher_threads()) == baseline
        assert host.is_watching() is False
        assert _search_values(host) == ["v0:q"]
        assert len(_runtime_modules()) == 1


class TestSoakScript:
    def _run(self, *args: str, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SOAK_SCRIPT), *args],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def test_script_json_soak_cleans_auto_temp_root(self):
        result = self._run("--duration", "2", "--cycles", "8", "--interval", "0.02", "--json")
        assert result.returncode == 0, result.stderr
        payload = json.loads(result.stdout)
        assert payload["ok"] is True
        assert payload["cycles"] == 8
        assert payload["failures"] == 0
        assert payload["reloads"] >= 8
        assert payload["watcher_alive"] is True
        assert payload["watcher_threads_after_stop"] == 0
        assert payload["module_count"] == 1
        assert payload["module_growth"] == 0
        assert payload["cleanup"] is True
        assert not Path(payload["root"]).exists()

    def test_script_explicit_dir_cleans_artifacts_only(self, tmp_path):
        root = tmp_path / "soak-root"
        root.mkdir()
        result = self._run(
            "--dir",
            str(root),
            "--duration",
            "1",
            "--cycles",
            "3",
            "--interval",
            "0.02",
            "--json",
        )
        assert result.returncode == 0, result.stderr
        payload = json.loads(result.stdout)
        assert payload["ok"] is True
        assert payload["cycles"] == 3
        assert payload["cleanup"] is True
        assert root.is_dir()
        assert not (root / PLUGIN_ID).exists()
        assert not state_file(root).exists()

    def test_script_help_and_invalid_workers(self):
        helped = self._run("--help")
        assert helped.returncode == 0
        assert "--workers" in helped.stdout
        invalid = self._run("--workers", "0")
        assert invalid.returncode == 2

    def test_script_workers_multiprocess_json_summary(self):
        result = self._run(
            "--workers",
            "2",
            "--cycles",
            "6",
            "--interval",
            "0.02",
            "--json",
            timeout=90.0,
        )
        assert result.returncode == 0, result.stderr
        payload = json.loads(result.stdout)
        assert payload["ok"] is True
        assert payload["workers"] == 2
        assert payload["cycles"] == 6
        assert payload["failures"] == 0
        assert payload["watcher_alive"] is True
        assert payload["watcher_threads_after_stop"] == 0
        assert payload["module_count"] == 1
        assert payload["module_growth"] == 0
        assert payload["cleanup"] is True
        assert not Path(payload["root"]).exists()
        assert len(payload["worker_results"]) == 2
        for item in payload["worker_results"]:
            assert item["ok"] is True
            assert item["converged"] is True
            assert item["failures"] == 0
            assert item["polls"] > 0 and item["changes"] > 0 and item["reloads"] > 0
            assert item["module_count"] == 1 and item["module_growth"] == 0
            assert item["watcher_threads_after_stop"] == 0
        assert payload["worker_summary"]["min_reloads"] >= 1


class TestSoakGenerationCycle:
    def test_generation_cycle_waits_for_slow_enable_before_counting_reload(self, tmp_path, monkeypatch):
        monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts"))
        import plugin_runtime_watch_soak as soak_script
        from plugin_runtime_watch_soak_common import PLUGIN_ID as SOAK_PLUGIN_ID
        from plugin_runtime_watch_soak_common import plugin_source as soak_plugin_source
        from plugin_runtime_watch_soak_common import prepare_root as prepare_soak_root

        plugin_dir = prepare_soak_root(tmp_path)

        def slow_write(root: Path, target_dir: Path, version: str) -> None:
            source = soak_plugin_source(version).replace(
                "def on_enable(ctx):\n    pass",
                "def on_enable(ctx):\n    import time\n    time.sleep(0.2)",
            )
            tmp = root / ".soak-slow.tmp"
            tmp.write_text(source, encoding="utf-8")
            os.replace(tmp, target_dir / "plugin.py")

        monkeypatch.setattr(soak_script, "_write_plugin_source", slow_write)
        host = RuntimePluginHost(tmp_path)
        assert host.sync().get("ok") is True
        assert _search_values(host) == ["v0:q"]
        try:
            assert host.start_watcher(interval=0.01) is True
            stats = soak_script._new_stats()
            assert soak_script._run_generation_cycle(host, tmp_path, plugin_dir, 1, 2.0, stats) is True
            assert stats["reloads"] == 1
            assert stats["failures"] == 0
            status = host.manager.get(SOAK_PLUGIN_ID)
            assert status is not None and status.restart_count == 1
        finally:
            host.stop_watcher()
