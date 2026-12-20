# -*- coding: utf-8 -*-
"""进程级导入锁超时守护（XADMIN_PLUGIN_IMPORT_LOCK_TIMEOUT_SECONDS）。"""

import threading
import time

import pytest

from common.core.plugin.lifecycle_errors import PluginLoadError
from common.core.plugin.lifecycle_loader import (
    _IMPORT_LOCK,
    IMPORT_LOCK_TIMEOUT_ENV,
    load_plugin_module,
    unload_plugin_module,
)


def _write_plugin(root):
    path = root / "plugin.py"
    path.write_text("VALUE = 1\n", encoding="utf-8")
    return path


def test_import_lock_timeout_raises_clear_error(tmp_path, monkeypatch):
    plugin = _write_plugin(tmp_path)
    monkeypatch.setenv(IMPORT_LOCK_TIMEOUT_ENV, "0.1")
    acquired = threading.Event()
    release = threading.Event()

    def holder():
        with _IMPORT_LOCK:
            acquired.set()
            release.wait(2)

    thread = threading.Thread(target=holder, daemon=True)
    thread.start()
    assert acquired.wait(1)
    try:
        with pytest.raises(PluginLoadError, match="获取插件导入锁超时"):
            load_plugin_module(plugin, "lock_timeout", 1, plugin_root=tmp_path)
    finally:
        release.set()
        thread.join(timeout=2)


def test_import_lock_timeout_zero_waits_indefinitely(tmp_path, monkeypatch):
    plugin = _write_plugin(tmp_path)
    monkeypatch.setenv(IMPORT_LOCK_TIMEOUT_ENV, "0")
    acquired = threading.Event()
    release = threading.Event()
    result = {}

    def holder():
        with _IMPORT_LOCK:
            acquired.set()
            release.wait(2)

    def loader():
        try:
            result["module"] = load_plugin_module(plugin, "lock_unlimited", 1, plugin_root=tmp_path)
        except BaseException as exc:  # noqa: BLE001 测试线程收集任意失败
            result["error"] = exc

    holder_thread = threading.Thread(target=holder, daemon=True)
    holder_thread.start()
    assert acquired.wait(1)
    loader_thread = threading.Thread(target=loader, daemon=True)
    loader_thread.start()
    time.sleep(0.15)
    assert loader_thread.is_alive()
    release.set()
    holder_thread.join(timeout=2)
    loader_thread.join(timeout=2)
    assert "error" not in result, result.get("error")
    assert unload_plugin_module(result["module"].__name__) >= 1
