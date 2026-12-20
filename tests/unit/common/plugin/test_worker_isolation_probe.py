# -*- coding:utf-8 -*-
"""worker 内置 bwrap 探测守护：有可执行文件不等于隔离可用（userns / mount proc 被拒不得报绿）。"""

from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace

import pytest

from common.core.plugin import lifecycle_worker_env
from common.core.plugin.lifecycle_worker_env import (
    WORKER_ISOLATION_ENV,
    WORKER_SCRIPT,
    WORKER_WRAPPER_ENV,
    _bwrap_probe,
    _worker_command,
    _wrapper_probe,
    worker_isolation_status,
)

_BWRAP = "/usr/bin/bwrap"


@pytest.fixture(autouse=True)
def _clear_probe_cache():
    """每个用例清掉 per-path 缓存，避免 fake bwrap 路径的缓存贯通测试。"""
    _bwrap_probe.cache_clear()
    _wrapper_probe.cache_clear()
    yield
    _bwrap_probe.cache_clear()
    _wrapper_probe.cache_clear()


def _patch_which(monkeypatch, found: bool) -> None:
    monkeypatch.setattr(
        lifecycle_worker_env.shutil,
        "which",
        lambda name: _BWRAP if (found and name == "bwrap") else None,
    )


def test_probe_uses_worker_wrapper_flags_and_true(monkeypatch):
    _patch_which(monkeypatch, True)
    calls: list[tuple[list[str], dict]] = []

    def fake_run(argv, **kwargs):
        calls.append((list(argv), kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(lifecycle_worker_env.subprocess, "run", fake_run)
    assert _bwrap_probe(_BWRAP) is True
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv[0] == _BWRAP
    assert argv[-1] == "/bin/true"
    assert "--die-with-parent" in argv
    assert "--new-session" in argv
    assert "--unshare-all" in argv
    assert ("--proc", "/proc") in list(zip(argv, argv[1:], strict=False))
    assert ("--tmpfs", "/") in list(zip(argv, argv[1:], strict=False))
    assert kwargs["timeout"] == lifecycle_worker_env._BWRAP_PROBE_TIMEOUT_SECONDS
    assert kwargs["check"] is False


def test_probe_false_on_nonzero_exit(monkeypatch):
    _patch_which(monkeypatch, True)
    monkeypatch.setattr(
        lifecycle_worker_env.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=1),
    )
    assert _bwrap_probe(_BWRAP) is False


@pytest.mark.parametrize("exc", [FileNotFoundError("bwrap"), subprocess.TimeoutExpired("bwrap", 5.0)])
def test_probe_false_on_launch_error_or_timeout(monkeypatch, exc):
    _patch_which(monkeypatch, True)

    def fail(*args, **kwargs):
        raise exc

    monkeypatch.setattr(lifecycle_worker_env.subprocess, "run", fail)
    assert _bwrap_probe(_BWRAP) is False


def test_probe_result_cached_per_bwrap_path(monkeypatch):
    _patch_which(monkeypatch, True)
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(lifecycle_worker_env.subprocess, "run", fake_run)
    assert lifecycle_worker_env.bwrap_available() is True
    assert lifecycle_worker_env.bwrap_available() is True
    assert len(calls) == 1


def test_bwrap_available_does_not_probe_when_missing(monkeypatch):
    _patch_which(monkeypatch, False)

    def fail(path):
        raise AssertionError("未找到 bwrap 时不应启动探测进程")

    monkeypatch.setattr(lifecycle_worker_env, "_bwrap_probe", fail)
    assert lifecycle_worker_env.bwrap_available() is False


def test_worker_command_falls_back_when_installed_but_probe_fails(monkeypatch, tmp_path, caplog):
    module_root = tmp_path / "pkg"
    module_root.mkdir()
    _patch_which(monkeypatch, True)
    monkeypatch.setattr(lifecycle_worker_env, "_bwrap_probe", lambda path: False)
    monkeypatch.setenv(WORKER_ISOLATION_ENV, "auto")
    with caplog.at_level("WARNING"):
        auto_command = _worker_command(module_root, "acme_unusable")
    assert auto_command == [sys.executable, str(WORKER_SCRIPT)]
    assert any("seccomp" in record.getMessage() and "命名空间" in record.getMessage() for record in caplog.records)

    caplog.clear()
    monkeypatch.setenv(WORKER_ISOLATION_ENV, "bwrap")
    with caplog.at_level("WARNING"):
        bwrap_command = _worker_command(module_root, "acme_unusable")
    assert bwrap_command == [sys.executable, str(WORKER_SCRIPT)]
    assert any("回退为无 OS 隔离" in record.getMessage() for record in caplog.records)


def test_worker_command_uses_bwrap_when_probe_passes(monkeypatch, tmp_path):
    module_root = tmp_path / "pkg"
    module_root.mkdir()
    _patch_which(monkeypatch, True)
    monkeypatch.setattr(lifecycle_worker_env, "_bwrap_probe", lambda path: True)
    monkeypatch.delenv(WORKER_ISOLATION_ENV, raising=False)
    command = _worker_command(module_root, "acme_usable")
    assert command[0] == _BWRAP
    assert command[-2:] == [sys.executable, str(WORKER_SCRIPT)]


def test_worker_command_off_skips_probe(monkeypatch, tmp_path):
    module_root = tmp_path / "pkg"
    module_root.mkdir()
    _patch_which(monkeypatch, True)
    monkeypatch.setenv(WORKER_ISOLATION_ENV, "off")

    def fail(path):
        raise AssertionError("显式关闭隔离时不应启动探测进程")

    monkeypatch.setattr(lifecycle_worker_env, "_bwrap_probe", fail)
    assert _worker_command(module_root, "acme_off") == [sys.executable, str(WORKER_SCRIPT)]


def test_nonexistent_wrapper_is_not_effective_and_warns(monkeypatch, tmp_path, caplog):
    missing = tmp_path / "no-such-wrapper"
    monkeypatch.setenv(WORKER_WRAPPER_ENV, str(missing))
    monkeypatch.setenv(WORKER_ISOLATION_ENV, "off")
    _patch_which(monkeypatch, False)
    with caplog.at_level("WARNING"):
        status = worker_isolation_status()
    assert status["configured"] == "wrapper"
    assert status["probed"] is False
    assert status["effective"] == "none"
    assert status["probe_error"]
    assert any("隔离包装" in record.getMessage() for record in caplog.records)
    with caplog.at_level("WARNING"):
        command = _worker_command(tmp_path / "pkg", "acme_bad_wrapper")
    assert command == [sys.executable, str(WORKER_SCRIPT)]
    assert any("探测失败" in record.getMessage() for record in caplog.records)


def test_executable_wrapper_passes_probe_and_is_effective(monkeypatch, tmp_path):
    script = tmp_path / "isolate.sh"
    script.write_text('#!/bin/sh\nexec "$@"\n', encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv(WORKER_WRAPPER_ENV, str(script))
    monkeypatch.setenv(WORKER_ISOLATION_ENV, "off")
    _patch_which(monkeypatch, False)
    status = worker_isolation_status()
    assert status["configured"] == "wrapper"
    assert status["probed"] is True
    assert status["effective"] == "wrapper"
    assert status["probe_error"] == ""
    module_root = tmp_path / "pkg"
    module_root.mkdir()
    command = _worker_command(module_root, "acme_good_wrapper")
    assert command[:2] == [str(script), sys.executable]
    assert command[-1] == str(WORKER_SCRIPT)


def test_wrapper_probe_failure_falls_back_to_bwrap_when_available(monkeypatch, tmp_path):
    missing = tmp_path / "missing-wrapper"
    monkeypatch.setenv(WORKER_WRAPPER_ENV, str(missing))
    monkeypatch.setenv(WORKER_ISOLATION_ENV, "auto")
    _patch_which(monkeypatch, True)
    monkeypatch.setattr(lifecycle_worker_env, "_bwrap_probe", lambda path: True)
    status = worker_isolation_status()
    assert status["configured"] == "wrapper"
    assert status["probed"] is False
    assert status["effective"] == "bwrap"


def test_bwrap_binds_worker_sibling_modules(monkeypatch, tmp_path):
    """bwrap 空根下 worker 以脚本模式导入的同目录模块必须被只读绑定（否则真实 worker 启动即失败）."""
    import ast
    from pathlib import Path

    module_root = tmp_path / "pkg"
    module_root.mkdir()
    _patch_which(monkeypatch, True)
    monkeypatch.setattr(lifecycle_worker_env, "_bwrap_probe", lambda path: True)
    monkeypatch.delenv(WORKER_ISOLATION_ENV, raising=False)
    command = _worker_command(module_root, "acme_siblings")
    ro_binds = [(command[index + 1], command[index + 2]) for index, token in enumerate(command) if token == "--ro-bind"]

    tree = ast.parse(WORKER_SCRIPT.read_text(encoding="utf-8"))
    sibling_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level > 0:
            sibling_names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            sibling_names.add(node.module.split(".")[0])
        elif isinstance(node, ast.Import):
            sibling_names.update(alias.name.split(".")[0] for alias in node.names)
    expected = {
        WORKER_SCRIPT.parent / f"{name}.py" for name in sibling_names if (WORKER_SCRIPT.parent / f"{name}.py").is_file()
    }
    assert {path.name for path in expected} >= {"host_import_boundary.py", "lifecycle_worker_host.py"}
    for path in expected:
        text = str(path)
        assert any(source == text or path.is_relative_to(Path(source)) for source, _dest in ro_binds), (
            f"worker 依赖的同目录模块未绑定：{path}"
        )
