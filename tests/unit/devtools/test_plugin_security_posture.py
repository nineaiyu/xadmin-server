# -*- coding: utf-8 -*-
"""运行时插件安全摘要（严格开关 / 签名策略 / worker 隔离）与启动告警单测。"""

from __future__ import annotations

import pytest

from devtools.services import plugin_runtime_startup, plugin_trust_policy


def _set_debug(monkeypatch, value: bool) -> None:
    monkeypatch.setattr(plugin_trust_policy, "_settings_debug_enabled", lambda: value)


class TestSecurityPostureSummary:
    def test_env_override_reports_strict_and_reason(self, monkeypatch):
        monkeypatch.setenv("XADMIN_PLUGIN_STRICT_SECURITY", "1")
        summary = plugin_trust_policy.security_posture_summary()
        assert summary["strict"] is True
        assert summary["strict_reason"] == "env:XADMIN_PLUGIN_STRICT_SECURITY"
        assert summary["signature_policy"]
        assert summary["worker_isolation"]

        monkeypatch.setenv("XADMIN_PLUGIN_STRICT_SECURITY", "0")
        summary = plugin_trust_policy.security_posture_summary()
        assert summary["strict"] is False
        assert summary["strict_reason"] == "env:XADMIN_PLUGIN_STRICT_SECURITY"

    def test_pytest_debug_and_default_reasons(self, monkeypatch):
        monkeypatch.delenv("XADMIN_PLUGIN_STRICT_SECURITY", raising=False)
        monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/demo.py::test_x")
        summary = plugin_trust_policy.security_posture_summary()
        assert summary["strict"] is False
        assert summary["strict_reason"] == "pytest"

        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        _set_debug(monkeypatch, True)
        summary = plugin_trust_policy.security_posture_summary()
        assert summary["strict"] is False
        assert summary["strict_reason"] == "debug"

        _set_debug(monkeypatch, False)
        summary = plugin_trust_policy.security_posture_summary()
        assert summary["strict"] is True
        assert summary["strict_reason"] == "default"

    def test_unknown_policy_and_isolation_on_import_errors(self, monkeypatch):
        from common.core.plugin import lifecycle_worker_env
        from devtools.services import trust_store

        def boom(*_args, **_kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(trust_store, "package_signature_policy", boom)
        monkeypatch.setattr(lifecycle_worker_env, "worker_isolation_mode", boom)
        summary = plugin_trust_policy.security_posture_summary()
        assert summary["signature_policy"] == "unknown"
        assert summary["worker_isolation"] == "unknown"


class TestStartupWarning:
    class _Logger:
        def __init__(self):
            self.records: list[str] = []

        def warning(self, message, *args):
            self.records.append(message % args if args else message)

    @staticmethod
    def _patch_summary(monkeypatch, summary):
        monkeypatch.setattr(plugin_trust_policy, "security_posture_summary", lambda: summary)
        monkeypatch.setattr(plugin_runtime_startup, "_running_under_pytest", lambda: False)

    def test_warns_with_reason_signature_isolation_and_fix(self, monkeypatch):
        self._patch_summary(
            monkeypatch,
            {
                "strict": False,
                "strict_reason": "debug",
                "signature_policy": "allow-unsigned",
                "worker_isolation": "off",
            },
        )
        logger = self._Logger()
        plugin_runtime_startup._warn_if_strict_security_disabled(logger)
        assert len(logger.records) == 1
        message = logger.records[0]
        assert "debug" in message
        assert "allow-unsigned" in message
        assert "off" in message
        assert "XADMIN_PLUGIN_STRICT_SECURITY" in message
        assert "DEBUG=false" in message

    def test_no_warning_when_strict_or_pytest(self, monkeypatch):
        logger = self._Logger()
        self._patch_summary(
            monkeypatch,
            {"strict": True, "strict_reason": "default", "signature_policy": "signed-only", "worker_isolation": "off"},
        )
        plugin_runtime_startup._warn_if_strict_security_disabled(logger)
        self._patch_summary(
            monkeypatch,
            {
                "strict": False,
                "strict_reason": "pytest",
                "signature_policy": "allow-unsigned",
                "worker_isolation": "off",
            },
        )
        plugin_runtime_startup._warn_if_strict_security_disabled(logger)
        assert logger.records == []

    def test_startup_still_returns_host_when_warning_triggered(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_WATCH", "1")
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(tmp_path))
        monkeypatch.setattr(plugin_runtime_startup, "_running_under_pytest", lambda: False)
        monkeypatch.setattr(
            plugin_trust_policy,
            "security_posture_summary",
            lambda: {
                "strict": False,
                "strict_reason": "debug",
                "signature_policy": "allow-unsigned",
                "worker_isolation": "off",
            },
        )
        host = None
        try:
            host = plugin_runtime_startup.maybe_start_runtime_watch(["manage.py", "runserver"])
            assert host is not None
            assert host.is_watching() is True
        finally:
            plugin_runtime_startup.reset_runtime_host()
        if host is not None:
            assert host.is_watching() is False


@pytest.fixture(autouse=True)
def _reset_host():
    yield
    plugin_runtime_startup.reset_runtime_host()
