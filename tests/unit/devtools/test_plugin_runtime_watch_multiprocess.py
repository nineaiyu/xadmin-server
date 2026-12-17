# -*- coding: utf-8 -*-
"""多进程共享运行时根 watcher 竞态测试（独立进程 / 并发启停 / 更新收敛 / 线程回收）."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from devtools.services.plugin_runtime_store import read_state, write_state
from tests.unit.devtools._plugin_runtime_helpers import (
    clean_runtime_globals,  # noqa: F401 自动清理插件进程级单例
    write_plugin,
)

PLUGIN_ID = "mp_plugin"
REPO_ROOT = Path(__file__).resolve().parents[3]

_WORKER_SOURCE = r"""
import json, os, sys, threading, time
from pathlib import Path

root = Path(sys.argv[1]); control = Path(sys.argv[2]); worker_id = int(sys.argv[3]); repo = Path(sys.argv[4])
for path in reversed([repo, *sorted((repo / "packages").glob("*"))]):
    text = str(path)
    if path.is_dir() and text not in sys.path:
        sys.path.insert(0, text)
os.environ["XADMIN_PLUGIN_RUNTIME_WATCH"] = "0"
os.environ["XADMIN_PLUGIN_RUNTIME_DIR"] = str(root)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "server.settings")
import django
django.setup()

from devtools.services.plugin_runtime_host import RuntimePluginHost

PLUGIN_ID = "mp_plugin"

def search_values(host):
    report = host.manager.extension_registry.call("core.search.provider", "q")
    values = []
    for batch in report.results:
        for item in batch:
            if isinstance(item, dict):
                values.append(str(item.get("value", "")))
    return values

def wait_until(predicate, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())

def module_count():
    return sum(1 for name in sys.modules if name.startswith("_xadmin_runtime_plugin_"))

def watcher_threads():
    return sum(1 for thread in threading.enumerate()
               if thread.name == "xadmin-plugin-runtime-watcher" and thread.is_alive())

stats = {"worker_id": worker_id, "ok": False, "converged": False, "failures": 0,
         "failure_samples": [], "toggles": []}
started = time.monotonic()
host = None
try:
    host = RuntimePluginHost(root)
    summary = host.sync()
    if not summary.get("ok"):
        stats["failures"] += 1
        stats["failure_samples"].append(f"initial sync failed: {summary.get('problems')}")
    if not wait_until(lambda: search_values(host) == ["v0:q"], 5.0):
        stats["failures"] += 1
        stats["failure_samples"].append(f"initial not v0: {search_values(host)}")
    stats["module_count_initial"] = module_count()
    if not host.start_watcher(interval=0.02, jitter_ratio=0.0):
        stats["failures"] += 1
        stats["failure_samples"].append("watcher not started")
    (control / f"ready-{worker_id}").write_text(str(os.getpid()), encoding="utf-8")
    time.sleep(0.15 + worker_id * 0.05)
    disabled = host.disable(PLUGIN_ID)
    stats["toggles"].append({"action": "disable", "ok": bool(disabled.get("ok"))})
    time.sleep(0.12)
    enabled = host.enable(PLUGIN_ID)
    stats["toggles"].append({"action": "enable", "ok": bool(enabled.get("ok"))})
    (control / f"toggled-{worker_id}").write_text("done", encoding="utf-8")
    stop_file = control / "stop"
    while not stop_file.exists():
        time.sleep(0.02)
    expected = json.loads((control / "expect.json").read_text(encoding="utf-8"))
    version = str(expected["version"])
    converged = wait_until(
        lambda: host.manager.get(PLUGIN_ID) is not None
        and str(host.manager.get(PLUGIN_ID).state) == "enabled"
        and search_values(host) == [f"{version}:q"],
        8.0,
    )
    stats["converged"] = bool(converged)
    if not converged:
        stats["failures"] += 1
        current = host.manager.get(PLUGIN_ID)
        stats["failure_samples"].append(
            f"not converged: expected={version} values={search_values(host)} "
            f"state={getattr(current, 'state', None)}"
        )
    current = host.manager.get(PLUGIN_ID)
    stats["final_values"] = search_values(host)
    stats["final_state"] = str(current.state) if current is not None else "missing"
except Exception as exc:
    stats["failures"] += 1
    stats["failure_samples"].append(f"fatal: {type(exc).__name__}: {exc}")
finally:
    stats["watch_stats"] = host.watch_stats() if host is not None else {}
    ws = stats["watch_stats"]
    stats["polls"] = int(ws.get("polls", 0))
    stats["changes"] = int(ws.get("changes", 0))
    stats["reloads"] = int(ws.get("reloads", 0))
    stats["syncs"] = int(ws.get("syncs", 0))
    stats["last_error"] = str(ws.get("last_error") or "")
    stats["failures"] += int(ws.get("failures", 0))
    stats["watcher_alive"] = bool(host.is_watching()) if host is not None else False
    stats["watcher_threads"] = watcher_threads()
    if host is not None:
        try:
            host.stop_watcher()
        except Exception as exc:
            stats["failures"] += 1
            stats["failure_samples"].append(f"stop failed: {exc}")
    stats["watcher_threads_after_stop"] = watcher_threads()
    stats["module_count"] = module_count()
    stats["module_growth"] = stats["module_count"] - int(stats.get("module_count_initial", 0))
    stats["elapsed"] = round(time.monotonic() - started, 3)
    stats["ok"] = (
        stats["failures"] == 0
        and stats["converged"]
        and stats["watcher_alive"]
        and stats["module_count"] == 1
        and stats["module_growth"] == 0
        and stats["watcher_threads_after_stop"] == 0
    )
    (control / f"result-{worker_id}.json").write_text(json.dumps(stats, ensure_ascii=False), encoding="utf-8")
raise SystemExit(0 if stats["ok"] else 1)
"""


def _mp_plugin_source(value: str) -> str:
    return (
        "\n".join(
            [
                f"VALUE = {value!r}",
                "",
                "def register(ctx):",
                "    ctx.register_extension(",
                "        'core.search.provider',",
                "        f'{ctx.package_id}.search',",
                "        lambda query, context=None: [{'value': f'{VALUE}:{query}'}],",
                "        priority=0,",
                "        replace=True,",
                "    )",
                "",
                "def on_enable(ctx):",
                "    pass",
            ]
        )
        + "\n"
    )


def _atomic_write_source(root: Path, plugin_dir: Path, value: str) -> None:
    tmp = root / ".mp-plugin.tmp"
    tmp.write_text(_mp_plugin_source(value), encoding="utf-8")
    os.replace(tmp, plugin_dir / "plugin.py")


def _wait_for_files(paths: list[Path], procs: list[subprocess.Popen[str]], timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if any(proc.poll() is not None for proc in procs):
            return False
        if all(path.exists() for path in paths):
            return True
        time.sleep(0.02)
    return all(path.exists() for path in paths)


def _proc_diag(procs: list[subprocess.Popen[str]], control: Path) -> str:
    parts: list[str] = []
    for index, proc in enumerate(procs):
        result = control / f"result-{index}.json"
        text = result.read_text(encoding="utf-8") if result.exists() else "-"
        parts.append(f"worker {index} rc={proc.poll()} result={text[:400]}")
    return "; ".join(parts)


class TestMultiprocessWatcher:
    def test_three_processes_share_root_converge_under_updates_and_state_toggles(self, tmp_path: Path):
        root = tmp_path / "runtime"
        plugin_dir = write_plugin(root, PLUGIN_ID, source=_mp_plugin_source("v0"))
        write_state(root, [PLUGIN_ID])
        control = tmp_path / "control"
        control.mkdir()
        script = tmp_path / "mp_worker.py"
        script.write_text(_WORKER_SOURCE, encoding="utf-8")
        procs: list[subprocess.Popen[str]] = []
        try:
            for index in range(3):
                procs.append(
                    subprocess.Popen(
                        [sys.executable, str(script), str(root), str(control), str(index), str(REPO_ROOT)],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                )
            ready_files = [control / f"ready-{index}" for index in range(3)]
            assert _wait_for_files(ready_files, procs, 25.0), _proc_diag(procs, control)

            for cycle in range(1, 16):
                _atomic_write_source(root, plugin_dir, f"v{cycle}")
                if cycle == 8:
                    write_state(root, [])
                    time.sleep(0.05)
                    write_state(root, [PLUGIN_ID])
                time.sleep(0.12)

            toggled_files = [control / f"toggled-{index}" for index in range(3)]
            assert _wait_for_files(toggled_files, procs, 10.0), _proc_diag(procs, control)

            final_version = "v16"
            _atomic_write_source(root, plugin_dir, final_version)
            write_state(root, [PLUGIN_ID])
            (control / "expect.json").write_text(
                json.dumps({"version": final_version, "enabled": True}),
                encoding="utf-8",
            )
            (control / "stop").write_text(final_version, encoding="utf-8")
            for proc in procs:
                proc.wait(timeout=20.0)
            for index, proc in enumerate(procs):
                stdout, stderr = proc.communicate(timeout=2.0)
                assert proc.returncode == 0, f"worker {index} rc={proc.returncode} out={stdout} err={stderr}"
                result: dict[str, Any] = json.loads((control / f"result-{index}.json").read_text(encoding="utf-8"))
                assert result["ok"] is True, result
                assert result["failures"] == 0, result
                assert result["failure_samples"] == [], result
                assert result["converged"] is True
                assert result["final_values"] == [f"{final_version}:q"]
                assert result["final_state"] == "enabled"
                assert result["polls"] > 0 and result["changes"] > 0 and result["reloads"] > 0
                assert result["syncs"] > 0
                assert result["last_error"] == ""
                assert result["watcher_alive"] is True
                assert result["watcher_threads"] == 1
                assert result["watcher_threads_after_stop"] == 0
                assert result["module_count"] == 1 and result["module_growth"] == 0
                assert result["watch_stats"]["interval"] == 0.02
        finally:
            for proc in procs:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5.0)

        assert read_state(root) == {"enabled": [PLUGIN_ID]}
        assert list(root.glob(".runtime-state-*.tmp")) == []
