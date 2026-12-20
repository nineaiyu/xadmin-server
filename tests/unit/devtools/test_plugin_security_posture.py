# -*- coding: utf-8 -*-
"""运行时插件安全摘要（严格开关 / 签名策略 / worker 隔离）与启动告警单测。"""

from __future__ import annotations

from types import SimpleNamespace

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


class TestIsolationMeasurement:
    """worker 隔离必须按真实探测（which + 建命名空间）实测：配置了不等于生效，不可用不能报绿。"""

    @staticmethod
    def _patch_which(monkeypatch, found: bool) -> None:
        from common.core.plugin import lifecycle_worker_env

        monkeypatch.setattr(
            lifecycle_worker_env.shutil,
            "which",
            lambda name: "/usr/bin/bwrap" if (found and name == "bwrap") else None,
        )
        monkeypatch.setattr(lifecycle_worker_env, "_bwrap_probe", lambda path: found)

    def test_summary_reports_measured_bwrap(self, monkeypatch):
        monkeypatch.delenv("XADMIN_PLUGIN_WORKER_WRAPPER", raising=False)
        monkeypatch.setenv("XADMIN_PLUGIN_WORKER_ISOLATION", "auto")
        self._patch_which(monkeypatch, True)
        summary = plugin_trust_policy.security_posture_summary()
        assert summary["isolation"] == {"configured": "auto", "effective": "bwrap", "available": True}
        assert summary["worker_isolation"] == "bwrap"

    def test_summary_reports_missing_bwrap_as_not_effective(self, monkeypatch):
        monkeypatch.delenv("XADMIN_PLUGIN_WORKER_WRAPPER", raising=False)
        monkeypatch.setenv("XADMIN_PLUGIN_WORKER_ISOLATION", "auto")
        self._patch_which(monkeypatch, False)
        summary = plugin_trust_policy.security_posture_summary()
        assert summary["isolation"] == {"configured": "auto", "effective": "none", "available": False}
        assert summary["worker_isolation"] == "none"

    def test_installed_but_unusable_bwrap_is_not_effective(self, monkeypatch):
        monkeypatch.delenv("XADMIN_PLUGIN_WORKER_WRAPPER", raising=False)
        monkeypatch.setenv("XADMIN_PLUGIN_WORKER_ISOLATION", "auto")
        self._patch_which(monkeypatch, True)
        from common.core.plugin import lifecycle_worker_env

        monkeypatch.setattr(lifecycle_worker_env, "_bwrap_probe", lambda path: False)
        summary = plugin_trust_policy.security_posture_summary()
        assert summary["isolation"] == {"configured": "auto", "effective": "none", "available": False}
        assert summary["worker_isolation"] == "none"

        monkeypatch.setenv("XADMIN_PLUGIN_STRICT_SECURITY", "1")
        findings = plugin_trust_policy.runtime_security_findings()
        assert findings[0]["level"] == "fail"
        assert "拒绝加载" in findings[0]["detail"]
        assert "XADMIN_PLUGIN_WORKER_WRAPPER" in findings[0]["fix"]
        assert "kernel.apparmor_restrict_unprivileged_userns" in findings[0]["fix"]
        assert "xadmin package inprocess-opt-in" in findings[0]["fix"]

    def test_fake_path_without_bwrap_is_not_effective(self, monkeypatch, tmp_path):
        monkeypatch.delenv("XADMIN_PLUGIN_WORKER_WRAPPER", raising=False)
        monkeypatch.setenv("XADMIN_PLUGIN_WORKER_ISOLATION", "auto")
        monkeypatch.setenv("PATH", str(tmp_path))
        summary = plugin_trust_policy.security_posture_summary()
        assert summary["isolation"]["available"] is False
        assert summary["isolation"]["effective"] == "none"
        assert summary["worker_isolation"] == "none"

    def test_configured_wrapper_is_effective(self, monkeypatch):
        monkeypatch.setenv("XADMIN_PLUGIN_WORKER_WRAPPER", "/usr/bin/env ISOLATED=1")
        self._patch_which(monkeypatch, False)
        summary = plugin_trust_policy.security_posture_summary()
        assert summary["isolation"] == {
            "configured": "wrapper",
            "effective": "wrapper",
            "available": False,
            "probed": True,
        }
        assert summary["worker_isolation"] == "wrapper"

    def test_nonexistent_wrapper_is_not_effective(self, monkeypatch, tmp_path):
        missing = tmp_path / "missing-isolation-wrapper"
        monkeypatch.setenv("XADMIN_PLUGIN_WORKER_WRAPPER", str(missing))
        monkeypatch.setenv("XADMIN_PLUGIN_WORKER_ISOLATION", "auto")
        monkeypatch.delenv("XADMIN_PLUGIN_STRICT_SECURITY", raising=False)
        self._patch_which(monkeypatch, False)
        summary = plugin_trust_policy.security_posture_summary()
        assert summary["isolation"]["configured"] == "wrapper"
        assert summary["isolation"]["effective"] == "none"
        assert summary["isolation"]["probed"] is False
        assert "不存在" in summary["isolation"]["probe_error"] or "不可执行" in summary["isolation"]["probe_error"]
        assert summary["worker_isolation"] == "none"

        monkeypatch.setenv("XADMIN_PLUGIN_STRICT_SECURITY", "1")
        manifest = SimpleNamespace(
            id="thirdparty_wrapper_bad",
            kind="third-party",
            permissions=(),
            sandbox=SimpleNamespace(mode="subprocess"),
        )
        policy = plugin_trust_policy.build_runtime_permission_policy()
        denial = policy.execution_denial(manifest)
        assert denial and "OS 隔离" in denial
        assert "XADMIN_PLUGIN_WORKER_WRAPPER" in denial
        assert "inprocess-opt-in" in denial

    def test_strict_findings_fail_when_isolation_not_effective(self, monkeypatch):
        monkeypatch.setenv("XADMIN_PLUGIN_STRICT_SECURITY", "1")
        monkeypatch.delenv("XADMIN_PLUGIN_WORKER_WRAPPER", raising=False)
        monkeypatch.setenv("XADMIN_PLUGIN_WORKER_ISOLATION", "auto")
        self._patch_which(monkeypatch, False)
        findings = plugin_trust_policy.runtime_security_findings()
        assert len(findings) == 1
        assert findings[0]["level"] == "fail"
        assert "available=no" in findings[0]["detail"]
        assert "拒绝加载" in findings[0]["detail"]
        assert "bwrap" in findings[0]["fix"]

    def test_strict_findings_pass_when_bwrap_available(self, monkeypatch):
        monkeypatch.setenv("XADMIN_PLUGIN_STRICT_SECURITY", "1")
        monkeypatch.delenv("XADMIN_PLUGIN_WORKER_WRAPPER", raising=False)
        monkeypatch.setenv("XADMIN_PLUGIN_WORKER_ISOLATION", "auto")
        self._patch_which(monkeypatch, True)
        findings = plugin_trust_policy.runtime_security_findings()
        assert findings[0]["level"] == "pass"

    def test_built_runtime_policy_denies_third_party_subprocess_without_isolation(self, monkeypatch):
        monkeypatch.setenv("XADMIN_PLUGIN_STRICT_SECURITY", "1")
        monkeypatch.delenv("XADMIN_PLUGIN_WORKER_WRAPPER", raising=False)
        monkeypatch.setenv("XADMIN_PLUGIN_WORKER_ISOLATION", "auto")
        self._patch_which(monkeypatch, False)
        manifest = SimpleNamespace(
            id="thirdparty_demo",
            kind="third-party",
            permissions=(),
            sandbox=SimpleNamespace(mode="subprocess"),
        )
        policy = plugin_trust_policy.build_runtime_permission_policy()
        denial = policy.execution_denial(manifest)
        assert denial and "OS 隔离" in denial

        self._patch_which(monkeypatch, True)
        assert plugin_trust_policy.build_runtime_permission_policy().execution_denial(manifest) is None


@pytest.fixture(autouse=True)
def _reset_host():
    yield
    plugin_runtime_startup.reset_runtime_host()
