# -*- coding: utf-8 -*-
"""运行时插件控制面 / 完整性 / 审计补漏守护用例."""

from __future__ import annotations

import logging
import time
from pathlib import Path

import pytest

from common.core.plugin.container import ServiceContainer
from common.core.plugin.extension_points import ExtensionPointRegistry
from common.core.plugin.lifecycle import PluginRuntimeManager, PluginState
from common.core.plugin.permissions import PermissionPolicy
from common.core.plugin.sandbox import SandboxManager
from devtools.models import (
    PackageInstallation,
    PackageLifecycleEvent,
    PackagePermissionGrant,
    RuntimePluginState,
)
from devtools.services import plugin_runtime_activation as activation_mod
from devtools.services import plugin_runtime_archive_io
from devtools.services import plugin_runtime_integrity_trust as trust
from devtools.services.plugin_control_plane import (
    grant_permissions,
    package_granted_permissions,
    upsert_installation,
)
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_runtime_integrity_cache import invalidate_integrity_cache
from devtools.services.plugin_runtime_store import (
    grant_ledger_health,
    grant_ledger_read_token,
    record_grant_ledger_failure,
    record_grant_ledger_success,
    reset_grant_ledger_health,
    write_state,
)
from tests.unit.devtools._plugin_runtime_helpers import (  # noqa: F401 自动清理插件进程级单例
    build_plugin_archive,
    clean_runtime_globals,
    plugin_source,
    records_for,
    write_plugin,
)


@pytest.fixture(autouse=True)
def _reset_process_state():
    reset_grant_ledger_health()
    invalidate_integrity_cache()
    yield
    reset_grant_ledger_health()
    invalidate_integrity_cache()


def _isolated_manager() -> PluginRuntimeManager:
    return PluginRuntimeManager(
        container=ServiceContainer(),
        extension_registry=ExtensionPointRegistry(),
        sandbox_manager=SandboxManager(),
        permission_policy=PermissionPolicy(),
    )


def _flaky_source(attempt: Path, success: Path, fail_flag: Path) -> str:
    return (
        "from pathlib import Path\n"
        "def on_activate(ctx):\n"
        f"    attempt = Path({str(attempt)!r})\n"
        "    count = int(attempt.read_text(encoding='utf-8')) if attempt.exists() else 0\n"
        "    attempt.write_text(str(count + 1), encoding='utf-8')\n"
        f"    if Path({str(fail_flag)!r}).exists():\n"
        "        raise RuntimeError('same activate boom')\n"
        f"    Path({str(success)!r}).write_text('1', encoding='utf-8')\n"
    )


class _BrokenInstallationManager:
    def filter(self, *args, **kwargs):
        raise RuntimeError("control plane database unavailable")


@pytest.mark.django_db
def test_permission_generation_read_failure_keeps_applied_and_skips_reload(tmp_path, monkeypatch):
    write_plugin(tmp_path, "alpha", source=plugin_source("v1"))
    host = RuntimePluginHost(tmp_path, manager=_isolated_manager(), state_backend="db")
    upsert_installation("alpha", version="1.0.0")
    grant_permissions("alpha", ["service.register"])
    grant_permissions("alpha", ["data.read"])
    assert host.enable("alpha")["ok"] is True
    applied_before = host.state.applied_permission_generations["alpha"]
    assert applied_before == 2
    reloads: list[str] = []
    original = host.manager.reload

    def _reload(package_id: str):
        reloads.append(package_id)
        return original(package_id)

    host.manager.reload = _reload  # type: ignore[method-assign]

    def _boom() -> dict[str, int]:
        raise RuntimeError("permission generation read failed")

    monkeypatch.setattr("devtools.services.plugin_runtime_control.db_permission_generations", _boom)
    summary = host.sync()

    assert reloads == []
    assert summary["reloaded"] == []
    assert summary["permission_reload_failed"] == []
    assert host.state.applied_permission_generations["alpha"] == applied_before
    assert summary["permission_generations"]["alpha"] == applied_before
    assert host.manager.get("alpha").state is PluginState.ENABLED


def test_deactivate_falls_back_to_unload_when_disable_fails(tmp_path, monkeypatch):
    write_plugin(tmp_path, "alpha", source=plugin_source("v1"))
    write_state(tmp_path, ["alpha"])
    host = RuntimePluginHost(tmp_path, manager=_isolated_manager())
    assert host.sync()["plugins"][0]["enabled"] is True
    calls: list[str] = []
    original_unload = host.manager.unload

    def _bad_disable(package_id: str):
        calls.append("disable")
        raise RuntimeError("disable boom")

    def _spy_unload(package_id: str):
        calls.append("unload")
        return original_unload(package_id)

    monkeypatch.setattr(host.manager, "disable", _bad_disable)
    monkeypatch.setattr(host.manager, "unload", _spy_unload)
    with pytest.raises(RuntimeError, match="disable boom"):
        host._deactivate_locked("alpha")

    assert calls == ["disable", "unload"]
    assert host.manager.get("alpha").state is PluginState.DISCOVERED


def test_fail_close_revokes_running_context_when_deactivate_fails(tmp_path, monkeypatch):
    write_plugin(tmp_path, "alpha", source=plugin_source("v1"))
    write_state(tmp_path, ["alpha"])
    host = RuntimePluginHost(tmp_path, manager=_isolated_manager())
    assert host.sync()["plugins"][0]["enabled"] is True
    record = host.manager._records["alpha"]
    assert record.context.security_context.permissions

    def _boom(package_id: str) -> None:
        raise RuntimeError("deactivate failed")

    monkeypatch.setattr(host, "_deactivate_locked", _boom)
    host._fail_close_permission_locked("alpha")

    security = record.context.security_context
    assert security.permissions == frozenset()
    assert security.metadata.get("revoked") is True
    assert host.manager.get("alpha").state is PluginState.ENABLED


@pytest.mark.django_db
def test_activation_identical_failure_retries_and_recovers(tmp_path):
    attempt = tmp_path / "attempt.count"
    success = tmp_path / "success.count"
    fail_flag = tmp_path / "fail.flag"
    fail_flag.write_text("1", encoding="utf-8")
    write_plugin(tmp_path, "alpha", source=_flaky_source(attempt, success, fail_flag))
    host = RuntimePluginHost(tmp_path, manager=_isolated_manager(), state_backend="db")

    assert host.enable("alpha")["ok"] is True
    assert attempt.read_text(encoding="utf-8") == "1"
    state = RuntimePluginState.objects.get(package_id="alpha")
    assert state.activated_generation == -1
    second = host.sync()
    assert second["activated"] == []
    assert attempt.read_text(encoding="utf-8") == "2"
    assert "alpha" not in host.state.activation_checked
    assert "alpha" not in host.state.activated_ids
    state.refresh_from_db()
    assert state.activated_generation == -1

    fail_flag.unlink()
    recovered = host.sync()
    assert recovered["activated"] == ["alpha"]
    assert success.read_text(encoding="utf-8") == "1"
    state.refresh_from_db()
    assert state.activated_generation == 1
    assert "alpha" in host.state.activated_ids
    payloads = list(
        PackageLifecycleEvent.objects.filter(package_id="alpha", action="activate")
        .order_by("created_at", "id")
        .values_list("payload", flat=True)
    )
    assert [item["ok"] for item in payloads] == [False, False, True]


@pytest.mark.django_db
def test_activation_failure_backoff_skips_rapid_retries_and_recovers(tmp_path):
    attempt = tmp_path / "attempt.count"
    success = tmp_path / "success.count"
    fail_flag = tmp_path / "never.flag"
    write_plugin(tmp_path, "alpha", source=_flaky_source(attempt, success, fail_flag))
    fail_flag.write_text("1", encoding="utf-8")
    write_state(tmp_path, ["alpha"])
    host = RuntimePluginHost(tmp_path, manager=_isolated_manager())

    for _ in range(3):
        host.sync()
    assert attempt.read_text(encoding="utf-8") == "3"
    key = ("alpha", 0)
    failures, retry_at = host.state.activation_failures[key]
    assert failures == 3 and retry_at > time.monotonic()

    settled = host.sync()
    assert settled["activated"] == []
    assert attempt.read_text(encoding="utf-8") == "3"

    host.state.activation_failures[key] = (3, time.monotonic() - 1.0)
    host.sync()
    assert attempt.read_text(encoding="utf-8") == "4"


@pytest.mark.django_db
def test_plugin_without_activate_callback_is_cached_without_event(tmp_path):
    write_plugin(tmp_path, "alpha", source="VALUE = 'v1'\n")
    host = RuntimePluginHost(tmp_path, manager=_isolated_manager(), state_backend="db")

    assert host.enable("alpha")["ok"] is True
    generation = host.state.activation_checked.get("alpha")
    assert generation is not None
    state = RuntimePluginState.objects.get(package_id="alpha")
    assert state.activated_generation == generation
    assert state.activation_claim_generation == -1
    assert state.activation_claim_owner == ""
    assert state.activation_claim_at is None
    assert "alpha" not in host.state.activated_ids
    assert not PackageLifecycleEvent.objects.filter(package_id="alpha", action="activate").exists()
    settled = host.sync()
    assert settled["activated"] == []
    assert not PackageLifecycleEvent.objects.filter(package_id="alpha", action="activate").exists()


@pytest.mark.django_db
def test_activation_claim_release_failure_is_retried_on_next_sync(tmp_path, monkeypatch):
    attempt = tmp_path / "attempt.count"
    success = tmp_path / "success.count"
    fail_flag = tmp_path / "fail.flag"
    fail_flag.write_text("1", encoding="utf-8")
    write_plugin(tmp_path, "alpha", source=_flaky_source(attempt, success, fail_flag))
    host = RuntimePluginHost(tmp_path, manager=_isolated_manager(), state_backend="db")
    real_release = activation_mod._release_activation_claim
    releases: list[str] = []

    def _flaky_release(package_id: str, generation: int, previous: int = -1, *, owner: str = "") -> bool:
        releases.append(package_id)
        if len(releases) == 1:
            return False
        return real_release(package_id, generation, previous, owner=owner)

    monkeypatch.setattr(activation_mod, "_release_activation_claim", _flaky_release)
    assert host.enable("alpha")["ok"] is True
    key = ("alpha", 1)
    assert key in host.state.pending_activation_rollbacks
    assert not success.exists()

    fail_flag.unlink()
    recovered = host.sync()
    assert releases == ["alpha", "alpha"]
    assert recovered["activated"] == ["alpha"]
    assert success.exists()
    assert key not in host.state.pending_activation_rollbacks


@pytest.mark.django_db
def test_grant_ledger_degraded_is_exposed_and_recovers(tmp_path, monkeypatch, caplog):
    upsert_installation("alpha", version="1.0.0")
    write_plugin(tmp_path, "alpha", source=plugin_source("v1"))
    host = RuntimePluginHost(tmp_path, manager=_isolated_manager())

    class _BrokenManager:
        def filter(self, *args, **kwargs):
            raise RuntimeError("ledger unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(PackagePermissionGrant, "objects", _BrokenManager())
        with caplog.at_level(logging.WARNING):
            assert package_granted_permissions("alpha") is None
    assert "ledger unavailable" in caplog.text

    health = host.health()
    ledger = health["degraded"]["permission_ledger"]
    assert ledger["active"] is True
    assert "ledger unavailable" in ledger["message"]
    assert ledger["since"] and ledger["failures"] == 1
    assert host.status("alpha")["degraded"]["permission_ledger"]["active"] is True
    missing = host.status("ghost")
    assert missing["degraded"]["permission_ledger"]["active"] is True
    assert set(missing["error_details"][0]) == {"source", "code", "message"}

    assert package_granted_permissions("alpha") == frozenset()
    recovered = host.health()["degraded"]["permission_ledger"]
    assert recovered["active"] is False
    assert recovered["message"] == ""
    assert recovered["last_success_at"]


def test_grant_ledger_success_does_not_clear_newer_failure():
    token = grant_ledger_read_token()
    record_grant_ledger_failure("alpha", RuntimeError("boom"))
    record_grant_ledger_success(token - 1.0)
    assert grant_ledger_health()["active"] is True
    record_grant_ledger_success(grant_ledger_read_token())
    assert grant_ledger_health()["active"] is False


@pytest.mark.django_db
def test_file_backend_exempts_unavailable_control_plane_from_remote_check(tmp_path, monkeypatch):
    write_plugin(tmp_path, "alpha", source=plugin_source("v1"))
    monkeypatch.setattr(PackageInstallation, "objects", _BrokenInstallationManager())
    file_host = RuntimePluginHost(tmp_path, manager=_isolated_manager(), state_backend="file")
    file_host._discover_locked()
    reports = file_host._integrity_reports_locked()
    assert reports["alpha"].status == "skipped" and reports["alpha"].ok is True
    assert file_host._apply_integrity_locked("alpha", reports["alpha"]) is True

    db_host = RuntimePluginHost(tmp_path, manager=_isolated_manager(), state_backend="db")
    db_host._discover_locked()
    db_report = db_host._integrity_reports_locked()["alpha"]
    assert db_report.status == "unavailable" and db_report.blocking is True
    assert db_host._apply_integrity_locked("alpha", db_report) is False


@pytest.mark.django_db
def test_install_archive_invalidates_integrity_cache(tmp_path, monkeypatch):
    staging = write_plugin(tmp_path / "staging", "alpha", source=plugin_source("v1"))
    archive = build_plugin_archive(staging, tmp_path / "archives" / "alpha.xadminpkg")
    captured: list[str | None] = []
    monkeypatch.setattr(plugin_runtime_archive_io, "invalidate_integrity_cache", lambda pid=None: captured.append(pid))
    host = RuntimePluginHost(tmp_path / "runtime", manager=_isolated_manager())

    assert host.install_archive(archive)["ok"] is True
    assert captured == ["alpha"]


def _zip_entries(path: Path, entries: list[tuple[str, bytes]]) -> Path:
    import zipfile

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return path


def test_scan_archive_rejects_duplicate_directory_entries(tmp_path):
    archive = _zip_entries(tmp_path / "dup-dir.zip", [("manifest.json", b"{}"), ("files/", b""), ("files/", b"")])
    content = archive.read_bytes()

    result, problem = trust._scan_archive(content, "alpha")

    assert result is None and problem is not None
    assert "重复成员" in problem.message


def test_frontend_context_rejects_traversal_identifiers(tmp_path):
    problem = trust._frontend_context(
        {"frontend_id": "../evil", "frontend_version": "1.0.0", "extensions_dir": str(tmp_path)},
        "alpha",
        {"xadmin.extension.json": "digest"},
    )

    root, problems = problem
    assert root is None
    assert any("非法路径" in item.message for item in problems)


def test_reload_changed_keeps_snapshot_when_sync_fails_and_retries(tmp_path, monkeypatch):
    plugin_dir = write_plugin(tmp_path, "alpha", source=plugin_source("v1"))
    write_state(tmp_path, ["alpha"])
    host = RuntimePluginHost(tmp_path, manager=_isolated_manager())
    assert host.sync()["plugins"][0]["enabled"] is True
    host.scan_changes()
    (plugin_dir / "plugin.py").write_text(plugin_source("v2"), encoding="utf-8")
    real_sync = host.sync
    failed = {"done": False}

    def _flaky_sync():
        if not failed["done"]:
            failed["done"] = True
            raise RuntimeError("sync boom")
        return real_sync()

    monkeypatch.setattr(host, "sync", _flaky_sync)
    with pytest.raises(RuntimeError, match="sync boom"):
        host.reload_changed()

    retried = host.reload_changed()
    assert retried["changed"] is True
    assert retried["reloaded"] == ["alpha"]
    assert host.manager.get("alpha").state is PluginState.ENABLED
    assert [item["value"] for item in records_for("alpha", "on_enable")] == ["v1", "v2"]


@pytest.mark.django_db
def test_reload_changed_does_not_double_reload_when_sync_already_reloaded(tmp_path):
    plugin_dir = write_plugin(
        tmp_path,
        "alpha",
        source=plugin_source("v1"),
        permissions=("service.register", "data.read"),
    )
    host = RuntimePluginHost(tmp_path, manager=_isolated_manager(), state_backend="db")
    upsert_installation("alpha", version="1.0.0")
    grant_permissions("alpha", ["service.register"])
    assert host.enable("alpha")["ok"] is True
    host.scan_changes()
    before_restart = host.manager.get("alpha").restart_count

    (plugin_dir / "plugin.py").write_text(plugin_source("v2"), encoding="utf-8")
    grant_permissions("alpha", ["data.read"])
    result = host.reload_changed()

    assert result["changed"] is True
    assert result["reloaded"] == []
    assert host.manager.get("alpha").restart_count == before_restart + 1
    assert [item["value"] for item in records_for("alpha", "on_enable")] == ["v1", "v2"]


def test_poll_once_skips_tree_scan_on_idle_watchdog_tick(tmp_path, monkeypatch):
    write_plugin(tmp_path, "alpha", source=plugin_source("v1"))
    host = RuntimePluginHost(tmp_path, manager=_isolated_manager())
    calls: list[str] = []

    class _StubWatcher:
        driver = "watchdog"
        last_tick_event = False
        watch_events = 0

        def is_alive(self) -> bool:
            return True

    stub_watcher = _StubWatcher()
    host.state.watcher = stub_watcher
    monkeypatch.setattr(host, "reload_changed", lambda: calls.append("scan"))
    monkeypatch.setattr(host, "_dispatch_outbox_once", lambda: calls.append("outbox"))

    host._poll_once()
    assert calls == ["outbox"]
    assert host.watch_stats()["polls"] == 1

    stub_watcher.last_tick_event = True
    host._poll_once()
    assert calls == ["outbox", "scan", "outbox"]


@pytest.mark.django_db
def test_activation_retry_capped_at_max_attempts(tmp_path):
    import math

    from devtools.services.plugin_runtime_activation import MAX_ACTIVATION_ATTEMPTS

    attempt = tmp_path / "attempt.count"
    success = tmp_path / "success.count"
    fail_flag = tmp_path / "never.flag"
    write_plugin(tmp_path, "alpha", source=_flaky_source(attempt, success, fail_flag))
    fail_flag.write_text("1", encoding="utf-8")
    write_state(tmp_path, ["alpha"])
    host = RuntimePluginHost(tmp_path, manager=_isolated_manager())

    host.state.activation_failures[("alpha", 0)] = (MAX_ACTIVATION_ATTEMPTS - 1, time.monotonic() - 1.0)
    host.sync()
    key = ("alpha", 0)
    failures, retry_at = host.state.activation_failures[key]
    assert failures == MAX_ACTIVATION_ATTEMPTS
    assert math.isinf(retry_at)
    seen = attempt.read_text(encoding="utf-8")

    host.sync()
    assert attempt.read_text(encoding="utf-8") == seen
