# -*- coding: utf-8 -*-
"""运行时插件多进程治理单测：角色识别 / watcher 门控 / 状态锁合并写 / 持久化审计."""

from __future__ import annotations

import threading
import time

import pytest

from common.core.plugin.lifecycle import get_plugin_manager
from devtools.services import plugin_audit, plugin_runtime_ops, plugin_runtime_startup
from devtools.services.plugin_audit import record_plugin_audit, register_plugin_audit_hooks
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_runtime_store import (
    STATE_LOCK_FILENAME,
    read_state,
    state_lock,
    update_state,
    write_state,
)
from tests.unit.devtools._plugin_runtime_helpers import (
    clean_runtime_globals,  # noqa: F401 自动清理插件进程级单例
    plugin_source,
    write_plugin,
)


@pytest.fixture
def clean_role(monkeypatch):
    """清除显式角色环境变量，并让进程内角色识别不因 pytest 自身而恒为 test。"""

    monkeypatch.delenv(plugin_runtime_startup.PROCESS_ROLE_ENV, raising=False)
    monkeypatch.setattr(plugin_runtime_startup, "_running_under_pytest", lambda: False)


class TestProcessRole:
    @pytest.mark.parametrize(
        ("argv", "expected"),
        [
            (["manage.py", "runserver"], "web"),
            (["gunicorn", "server.wsgi:application", "--bind", "0.0.0.0:8000"], "web"),
            (["celery", "-A", "server", "worker", "-l", "INFO"], "worker"),
            (["celery", "-A", "server", "beat", "-l", "INFO"], "beat"),
            (["celerybeat", "-A", "server"], "beat"),
            (["manage.py", "start", "celery_default"], "worker"),
            (["manage.py", "start", "celery_heavy"], "worker"),
            (["manage.py", "start", "beat"], "beat"),
            (["manage.py", "migrate"], "cli"),
            (["manage.py", "xadmin", "package", "list"], "cli"),
            (["manage.py", "test"], "test"),
            (["pytest", "tests/unit/devtools"], "test"),
            (["python", "-m", "pytest"], "test"),
            (["xadmin", "runtime", "list"], "cli"),
        ],
    )
    def test_identifies_role_from_argv(self, clean_role, argv, expected):
        assert plugin_runtime_startup.process_role(argv) == expected

    def test_env_role_takes_priority_and_invalid_value_is_ignored(self, clean_role, monkeypatch):
        monkeypatch.setenv(plugin_runtime_startup.PROCESS_ROLE_ENV, "worker")
        assert plugin_runtime_startup.process_role(["manage.py", "runserver"]) == "worker"
        monkeypatch.setenv(plugin_runtime_startup.PROCESS_ROLE_ENV, "not-a-role")
        assert plugin_runtime_startup.process_role(["manage.py", "runserver"]) == "web"

    def test_python_manage_py_prefix_is_normalized(self, clean_role):
        assert plugin_runtime_startup.process_role(["python", "manage.py", "migrate"]) == "cli"
        assert plugin_runtime_startup.process_role(["python3", "manage.py", "runserver"]) == "web"


class TestWatchGating:
    @pytest.mark.parametrize("role", ["worker", "beat", "cli", "test"])
    def test_non_web_role_does_not_start_host_or_watcher(self, tmp_path, monkeypatch, clean_role, role):
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_WATCH", "1")
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(tmp_path))
        monkeypatch.setenv(plugin_runtime_startup.PROCESS_ROLE_ENV, role)

        def _forbidden(*args, **kwargs):
            raise AssertionError("非 web 角色不应获取运行时宿主")

        monkeypatch.setattr(plugin_runtime_startup, "get_runtime_host", _forbidden)
        assert plugin_runtime_startup.maybe_start_runtime_watch(["manage.py", "runserver"]) is None
        assert plugin_runtime_startup._HOST is None

    @pytest.mark.parametrize(
        "argv",
        [
            ["celery", "-A", "server", "worker", "-l", "INFO"],
            ["celery", "-A", "server", "beat", "-l", "INFO"],
            ["manage.py", "start", "celery_default"],
        ],
    )
    def test_celery_argv_does_not_start_watcher(self, tmp_path, monkeypatch, clean_role, argv):
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_WATCH", "1")
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(tmp_path))
        monkeypatch.setattr(
            plugin_runtime_startup,
            "get_runtime_host",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("celery 进程不应启动 watcher")),
        )
        assert plugin_runtime_startup.maybe_start_runtime_watch(argv) is None
        assert plugin_runtime_startup._HOST is None

    def test_web_role_still_starts_watcher(self, tmp_path, monkeypatch, clean_role):
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_WATCH", "1")
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(tmp_path))
        host = None
        try:
            host = plugin_runtime_startup.maybe_start_runtime_watch(["manage.py", "runserver"])
            assert host is not None
            assert host.is_watching() is True
        finally:
            plugin_runtime_startup.reset_runtime_host()


class TestStateLock:
    def test_state_lock_creates_root_and_lock_file(self, tmp_path):
        root = tmp_path / "runtime"
        assert not root.exists()
        with state_lock(root):
            assert root.is_dir()
            assert (root / STATE_LOCK_FILENAME).exists()

    def test_state_lock_serializes_threads(self, tmp_path):
        root = tmp_path / "runtime"
        order: list[str] = []
        entered_first = threading.Event()
        release_first = threading.Event()

        def _first():
            with state_lock(root):
                order.append("first-enter")
                entered_first.set()
                release_first.wait(timeout=5)
                order.append("first-exit")

        def _second():
            assert entered_first.wait(timeout=5)
            with state_lock(root):
                order.append("second-enter")

        first = threading.Thread(target=_first)
        second = threading.Thread(target=_second)
        first.start()
        second.start()
        try:
            assert entered_first.wait(timeout=5)
            time.sleep(0.1)
            assert order == ["first-enter"]
            release_first.set()
            first.join(timeout=5)
            second.join(timeout=5)
        finally:
            release_first.set()
            first.join(timeout=5)
            second.join(timeout=5)
        assert order == ["first-enter", "first-exit", "second-enter"]

    def test_update_state_reads_and_merges_under_lock(self, tmp_path):
        root = tmp_path / "runtime"
        write_state(root, ["existing"])
        updated = update_state(root, lambda enabled: [*enabled, "added"])
        assert updated == ["existing", "added"]
        assert read_state(root)["enabled"] == ["existing", "added"]

    def test_enable_rereads_state_file_written_by_other_process(self, tmp_path):
        write_plugin(tmp_path, "plugin_a", source=plugin_source("a"))
        write_plugin(tmp_path, "plugin_b", source=plugin_source("b"))
        write_state(tmp_path, ["plugin_a"])
        host = RuntimePluginHost(tmp_path)
        result = host.enable("plugin_b")
        assert result["ok"] is True
        assert set(read_state(tmp_path)["enabled"]) == {"plugin_a", "plugin_b"}


class TestPluginAudit:
    def test_record_plugin_audit_writes_expected_fields(self, monkeypatch):
        import audit.contracts as audit_contracts

        captured: dict = {}

        def _fake_record(**kwargs):
            captured.update(kwargs)

        monkeypatch.setattr(audit_contracts, "record", _fake_record, raising=False)
        actor = object()
        record_plugin_audit(
            "enable",
            "acme_p",
            version="1.2.0",
            state="enabled",
            detail={"ok": True},
            actor=actor,
        )

        assert captured["module"] == plugin_audit.AUDIT_MODULE
        assert captured["object_pk"] == "acme_p"
        assert captured["creator"] is actor and captured["modifier"] is actor
        assert "enable" in captured["response_result"] and "acme_p" in captured["response_result"]
        changes = captured["changes"]
        assert changes["action"] == "enable"
        assert changes["package_id"] == "acme_p"
        assert changes["version"] == "1.2.0"
        assert changes["state"] == "enabled"
        assert changes["detail"] == {"ok": True}

    def test_record_plugin_audit_swallows_failures(self, monkeypatch):
        import audit.contracts as audit_contracts

        def _boom(**kwargs):
            raise RuntimeError("audit boom")

        monkeypatch.setattr(audit_contracts, "record", _boom, raising=False)
        record_plugin_audit("disable", "acme_p", error="boom")  # 不抛异常

    def test_ops_enable_and_failure_emit_audit_records(self, tmp_path, monkeypatch):
        calls: list[tuple[tuple, dict]] = []
        monkeypatch.setattr(
            plugin_runtime_ops,
            "record_plugin_audit",
            lambda *args, **kwargs: calls.append((args, kwargs)),
        )
        write_plugin(tmp_path, "acme_p", source=plugin_source("v1"))
        host = RuntimePluginHost(tmp_path)

        ok_result = host.enable("acme_p")
        assert ok_result["ok"] is True
        assert calls[-1][0][:2] == ("enable", "acme_p")
        assert calls[-1][1]["detail"]["ok"] is True

        missing = host.enable("missing_pkg")
        assert missing["ok"] is False
        assert calls[-1][0][:2] == ("enable", "missing_pkg")
        assert calls[-1][1]["detail"]["ok"] is False
        assert calls[-1][1]["error"]

        host.disable("acme_p")
        assert calls[-1][0][:2] == ("disable", "acme_p")

        host.reload("acme_p")
        assert calls[-1][0][:2] == ("reload", "acme_p")

    def test_register_hooks_is_idempotent_and_forwards_payload(self, monkeypatch):
        manager = get_plugin_manager()
        recorded: list[tuple[tuple, dict]] = []
        monkeypatch.setattr(
            plugin_audit,
            "record_plugin_audit",
            lambda *args, **kwargs: recorded.append((args, kwargs)),
        )
        assert register_plugin_audit_hooks(manager) is True
        assert register_plugin_audit_hooks(manager) is True
        assert len(manager._audit_hooks) == 1  # noqa: SLF001 断言幂等登记

        manager._audit_hooks[0](  # noqa: SLF001 直接触发回调验证载荷映射
            {"hook": "enable", "package_id": "acme_p", "version": "1.2.0", "state": "enabled"}
        )
        assert recorded[-1][0][:2] == ("enable", "acme_p")
        assert recorded[-1][1]["version"] == "1.2.0"
        assert recorded[-1][1]["state"] == "enabled"
        assert recorded[-1][1]["detail"] == {"source": "lifecycle"}

    def test_register_hooks_failure_returns_false(self):
        class _BrokenManager:
            def register_lifecycle_audit_hook(self, callback):
                raise RuntimeError("boom")

        assert register_plugin_audit_hooks(_BrokenManager()) is False
