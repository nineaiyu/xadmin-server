# -*- coding: utf-8 -*-
"""运行时查询降级面（授权账本 / 本地完整性 / worker 隔离）守护测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from devtools.services import plugin_runtime_integrity, plugin_runtime_query
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_runtime_integrity import LOCAL_VERIFY_ENV
from devtools.services.plugin_runtime_integrity_cache import invalidate_integrity_cache
from devtools.services.plugin_runtime_store import (
    grant_ledger_read_token,
    record_grant_ledger_failure,
    record_grant_ledger_success,
    reset_grant_ledger_health,
)
from tests.unit.devtools._plugin_runtime_helpers import (  # noqa: F401 自动清理插件进程级单例
    build_plugin_archive,
    clean_runtime_globals,
    plugin_source,
    write_plugin,
)

pytestmark = pytest.mark.django_db

LEDGER_KEYS = {"active", "message", "since", "failures", "last_success_at"}


def _set_isolation(
    monkeypatch: pytest.MonkeyPatch, *, configured: str, effective: str, available: bool = False
) -> None:
    monkeypatch.setattr(
        "common.core.plugin.lifecycle_worker_env.worker_isolation_status",
        lambda: {"configured": configured, "effective": effective, "available": available},
    )


def _set_integrity_map(monkeypatch: pytest.MonkeyPatch, statuses: dict[str, str]) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake(package_ids: list[str], install_root: Any, *, fail_closed: bool = True) -> dict[str, str]:
        calls.append(list(package_ids))
        return {package_id: statuses.get(package_id, "skipped") for package_id in package_ids}

    monkeypatch.setattr(plugin_runtime_query, "integrity_status_map", fake)
    return calls


@pytest.fixture(autouse=True)
def _deterministic_degraded_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(LOCAL_VERIFY_ENV, raising=False)
    invalidate_integrity_cache()
    reset_grant_ledger_health()
    _set_isolation(monkeypatch, configured="off", effective="none")
    yield
    invalidate_integrity_cache()
    reset_grant_ledger_health()


def _host(root: Path) -> RuntimePluginHost:
    return RuntimePluginHost(root, state_backend="file")


class TestDegradedCleanState:
    def test_strict_integrity_ok_and_isolated_worker_are_not_degraded(self, tmp_path, monkeypatch):
        write_plugin(tmp_path, "alpha", source=plugin_source())
        _set_integrity_map(monkeypatch, {"alpha": "ok"})
        _set_isolation(monkeypatch, configured="bwrap", effective="bwrap", available=True)
        host = _host(tmp_path)

        health = host.health()
        degraded = health["degraded"]

        assert set(degraded) == {"permission_ledger", "integrity", "worker_isolation"}
        assert degraded["permission_ledger"]["active"] is False
        assert set(degraded["permission_ledger"]) == LEDGER_KEYS
        assert degraded["integrity"] == {
            "active": False,
            "mode": "strict",
            "unavailable": 0,
            "mismatch": 0,
            "message": "",
        }
        assert degraded["worker_isolation"] == {
            "active": False,
            "configured": "bwrap",
            "effective": "bwrap",
            "available": True,
            "message": "",
        }
        assert health["ok"] is True

        status = host.status("alpha")
        assert status["degraded"]["integrity"]["active"] is False
        assert status["degraded"]["worker_isolation"]["active"] is False

        entry = host.list_plugins()[0]
        assert "degraded" not in entry

    @pytest.mark.parametrize(
        ("configured", "effective"),
        [("wrapper", "wrapper"), ("bwrap", "bwrap"), ("auto", "bwrap")],
    )
    def test_effective_isolation_modes_are_not_degraded(self, tmp_path, monkeypatch, configured, effective):
        write_plugin(tmp_path, "alpha", source=plugin_source())
        _set_integrity_map(monkeypatch, {"alpha": "skipped"})
        _set_isolation(monkeypatch, configured=configured, effective=effective, available=True)
        host = _host(tmp_path)

        isolation = host.health()["degraded"]["worker_isolation"]

        assert isolation["active"] is False
        assert isolation["configured"] == configured
        assert isolation["effective"] == effective
        assert isolation["message"] == ""


class TestIntegrityDegraded:
    @pytest.mark.parametrize("mode", ["warn", "off"])
    def test_non_strict_mode_marks_degraded(self, tmp_path, monkeypatch, mode):
        write_plugin(tmp_path, "alpha", source=plugin_source())
        _set_integrity_map(monkeypatch, {"alpha": "ok"})
        monkeypatch.setenv(LOCAL_VERIFY_ENV, mode)
        host = _host(tmp_path)

        integrity = host.health()["degraded"]["integrity"]

        assert integrity["active"] is True
        assert integrity["mode"] == mode
        assert integrity["unavailable"] == 0
        assert integrity["mismatch"] == 0
        assert mode in integrity["message"]
        assert host.status("alpha")["degraded"]["integrity"]["active"] is True

    def test_unreadable_mode_falls_back_to_unknown_degraded(self, tmp_path, monkeypatch):
        write_plugin(tmp_path, "alpha", source=plugin_source())
        _set_integrity_map(monkeypatch, {"alpha": "ok"})

        def boom() -> str:
            raise RuntimeError("mode unavailable")

        monkeypatch.setattr(plugin_runtime_query, "local_verify_mode", boom)
        host = _host(tmp_path)

        integrity = host.health()["degraded"]["integrity"]

        assert integrity["active"] is True
        assert integrity["mode"] == "unknown"
        assert "unknown" in integrity["message"]

    @pytest.mark.parametrize(("value", "field"), [("unavailable", "unavailable"), ("mismatch", "mismatch")])
    def test_single_plugin_status_counts_unavailable_or_mismatch(self, tmp_path, monkeypatch, value, field):
        write_plugin(tmp_path, "alpha", source=plugin_source())
        _set_integrity_map(monkeypatch, {"alpha": value})
        host = _host(tmp_path)

        integrity = host.status("alpha")["degraded"]["integrity"]

        assert integrity["active"] is True
        assert integrity["mode"] == "strict"
        assert integrity[field] == 1
        assert sum(integrity[key] for key in ("unavailable", "mismatch")) == 1
        expected = "不匹配" if value == "mismatch" else value
        assert expected in integrity["message"]

    def test_health_aggregates_unavailable_and_mismatch_across_plugins(self, tmp_path, monkeypatch):
        write_plugin(tmp_path, "alpha", source=plugin_source())
        write_plugin(tmp_path, "beta", source=plugin_source())
        _set_integrity_map(monkeypatch, {"alpha": "unavailable", "beta": "mismatch"})
        host = _host(tmp_path)

        integrity = host.health()["degraded"]["integrity"]

        assert integrity["active"] is True
        assert integrity["unavailable"] == 1
        assert integrity["mismatch"] == 1
        assert "1 个插件完整性状态为 unavailable" in integrity["message"]
        assert "1 个插件本地完整性不匹配" in integrity["message"]


class TestWorkerIsolationDegraded:
    @pytest.mark.parametrize("configured", ["auto", "bwrap"])
    def test_configured_but_effective_none_is_degraded(self, tmp_path, monkeypatch, configured):
        write_plugin(tmp_path, "alpha", source=plugin_source())
        _set_integrity_map(monkeypatch, {"alpha": "ok"})
        _set_isolation(monkeypatch, configured=configured, effective="none")
        host = _host(tmp_path)

        isolation = host.health()["degraded"]["worker_isolation"]

        assert isolation["active"] is True
        assert isolation["configured"] == configured
        assert isolation["effective"] == "none"
        assert isolation["available"] is False
        assert "未生效" in isolation["message"]

    def test_configured_off_is_not_degraded_and_explains_in_message(self, tmp_path, monkeypatch):
        write_plugin(tmp_path, "alpha", source=plugin_source())
        _set_integrity_map(monkeypatch, {"alpha": "ok"})
        _set_isolation(monkeypatch, configured="off", effective="none")
        host = _host(tmp_path)

        isolation = host.health()["degraded"]["worker_isolation"]

        assert isolation["active"] is False
        assert isolation["configured"] == "off"
        assert isolation["effective"] == "none"
        assert "off" in isolation["message"]

    def test_unknown_effective_value_is_degraded(self, tmp_path, monkeypatch):
        write_plugin(tmp_path, "alpha", source=plugin_source())
        _set_integrity_map(monkeypatch, {"alpha": "ok"})
        _set_isolation(monkeypatch, configured="unknown", effective="unknown")
        host = _host(tmp_path)

        isolation = host.health()["degraded"]["worker_isolation"]

        assert isolation["active"] is True
        assert isolation["configured"] == "unknown"
        assert isolation["effective"] == "unknown"
        assert "worker 隔离探测失败" in isolation["message"]

    def test_probe_exception_falls_back_to_unknown_degraded(self, tmp_path, monkeypatch):
        write_plugin(tmp_path, "alpha", source=plugin_source())
        _set_integrity_map(monkeypatch, {"alpha": "ok"})

        def boom() -> dict[str, Any]:
            raise RuntimeError("probe crashed")

        monkeypatch.setattr("common.core.plugin.lifecycle_worker_env.worker_isolation_status", boom)
        host = _host(tmp_path)

        isolation = host.status("alpha")["degraded"]["worker_isolation"]

        assert isolation["active"] is True
        assert isolation["configured"] == "unknown"
        assert isolation["effective"] == "unknown"
        assert isolation["available"] is False

    def test_degraded_does_not_flip_health_ok(self, tmp_path, monkeypatch):
        write_plugin(tmp_path, "alpha", source=plugin_source())
        _set_integrity_map(monkeypatch, {"alpha": "mismatch"})
        _set_isolation(monkeypatch, configured="auto", effective="none")
        monkeypatch.setenv(LOCAL_VERIFY_ENV, "warn")
        host = _host(tmp_path)

        health = host.health()

        assert health["ok"] is True
        assert health["degraded"]["integrity"]["active"] is True
        assert health["degraded"]["worker_isolation"]["active"] is True


class TestPermissionLedgerCompatibility:
    def test_permission_ledger_fields_and_recovery_unchanged(self, tmp_path, monkeypatch):
        write_plugin(tmp_path, "alpha", source=plugin_source())
        _set_integrity_map(monkeypatch, {"alpha": "ok"})
        _set_isolation(monkeypatch, configured="bwrap", effective="bwrap", available=True)
        host = _host(tmp_path)

        token = grant_ledger_read_token()
        record_grant_ledger_failure("alpha", RuntimeError("ledger unavailable"))
        failed = host.health()["degraded"]
        assert set(failed["permission_ledger"]) == LEDGER_KEYS
        assert failed["permission_ledger"]["active"] is True
        assert "ledger unavailable" in failed["permission_ledger"]["message"]
        assert failed["permission_ledger"]["failures"] == 1
        assert failed["permission_ledger"]["since"]
        assert failed["integrity"]["active"] is False
        assert failed["worker_isolation"]["active"] is False

        record_grant_ledger_success(token + 1.0)
        recovered = host.health()["degraded"]["permission_ledger"]
        assert recovered["active"] is False
        assert recovered["message"] == ""
        assert recovered["since"] == ""
        assert recovered["failures"] == 0
        assert recovered["last_success_at"]

    def test_unknown_plugin_status_contains_all_degraded_sections(self, tmp_path, monkeypatch):
        _set_integrity_map(monkeypatch, {})
        host = _host(tmp_path)

        missing = host.status("ghost")

        assert missing["ok"] is False
        assert missing["error_details"][0]["code"] == "XADM-PKG-301"
        degraded = missing["degraded"]
        assert set(degraded) == {"permission_ledger", "integrity", "worker_isolation"}
        assert degraded["integrity"] == {
            "active": False,
            "mode": "strict",
            "unavailable": 0,
            "mismatch": 0,
            "message": "",
        }
        assert degraded["worker_isolation"]["configured"] == "off"
        assert degraded["worker_isolation"]["effective"] == "none"


class TestIntegrityNotRecomputed:
    def test_health_status_and_list_do_not_add_integrity_calls(self, tmp_path, monkeypatch):
        write_plugin(tmp_path, "alpha", source=plugin_source())
        write_plugin(tmp_path, "beta", source=plugin_source())
        calls = _set_integrity_map(monkeypatch, {"alpha": "unavailable", "beta": "mismatch"})
        host = _host(tmp_path)

        health = host.health()
        assert len(calls) == 1
        assert health["degraded"]["integrity"]["unavailable"] == 1
        assert health["degraded"]["integrity"]["mismatch"] == 1

        status = host.status("alpha")
        assert len(calls) == 2
        assert status["degraded"]["integrity"]["unavailable"] == 1

        host.list_plugins()
        assert len(calls) == 3

    def test_repeated_health_reuses_cached_integrity_report(self, tmp_path, monkeypatch):
        staging = write_plugin(tmp_path / "staging", "acme_cache", version="0.1.0", source=plugin_source("v1"))
        archive = build_plugin_archive(staging, tmp_path / "archives" / "acme_cache.xadminpkg")
        root = tmp_path / "runtime"
        host = RuntimePluginHost(root)
        assert host.install_archive(archive, enable=False)["ok"] is True
        invalidate_integrity_cache()
        calls: list[str] = []
        original = plugin_runtime_integrity.load_trusted_installation

        def wrapped(package_id: str, installation: Any, *, install_dir: Any = None) -> Any:
            calls.append(package_id)
            return original(package_id, installation, install_dir=install_dir)

        monkeypatch.setattr(plugin_runtime_integrity, "load_trusted_installation", wrapped)

        first = host.health()
        second = host.health()
        status = host.status("acme_cache")
        listed = host.list_plugins()

        assert first["degraded"]["integrity"]["active"] is False
        assert second["degraded"]["integrity"]["active"] is False
        assert status["degraded"]["integrity"]["active"] is False
        assert listed[0]["integrity"] == "ok"
        assert calls == ["acme_cache"]
