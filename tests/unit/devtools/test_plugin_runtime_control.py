# -*- coding: utf-8 -*-
"""运行时插件 DB 控制面单测：后端解析 / 状态与代次 / 单写者租约锁 / 宿主与 CLI 接入."""

from __future__ import annotations

import io
import json
import threading
import time
from datetime import timedelta
from typing import Any

import pytest
from django.core.management import call_command
from django.db import connections
from django.utils import timezone

from common.core.plugin.lifecycle import PluginState
from devtools.models import RuntimePluginControl, RuntimePluginState
from devtools.services import plugin_runtime_archive
from devtools.services import plugin_runtime_control as control
from devtools.services.plugin_runtime_control import (
    CONTROL_ROW_PK,
    LEASE_RENEW_THREAD_NAME,
    ControlPlaneBusyError,
    control_plane_lock,
    db_enabled_map,
    db_generation,
    db_read_state,
    db_update_state,
    db_write_state,
    import_file_state,
    resolve_state_backend,
)
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_runtime_store import STATE_BACKEND_ENV, write_state
from tests.unit.devtools._plugin_runtime_helpers import (
    build_plugin_archive,
    clean_runtime_globals,  # noqa: F401 自动清理插件进程级单例
    plugin_source,
    write_plugin,
)

PACKAGE_MANIFEST = {
    "schemaVersion": 2,
    "id": "my_package",
    "name": "我的包",
    "version": "1.0.0",
    "host": ">=5.0",
    "backend": {"apps": ["my_package"]},
    "frontend": {"mode": "bundled", "extensions": "my-package"},
    "contracts": {"provides": [], "requires": []},
    "modules": [{"id": "my_package"}],
    "seeds": ["seeds"],
}


def _run(*args):
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _package_record(package_id: str, version: str = "1.0.0", apps: tuple[str, ...] = ("acme_demo",)):
    from common.core.package import BackendDeclaration, PackageManifest, PackageRecord

    manifest = PackageManifest(
        id=package_id,
        name=package_id,
        version=version,
        kind="third-party",
        backend=BackendDeclaration(apps=apps),
    )
    return PackageRecord(
        manifest=manifest,
        source="xadmin.json",
        entry=package_id,
        manifest_path=f"/tmp/installed/{package_id}/xadmin.json",
        registered=True,
    )


class TestResolveStateBackend:
    def test_explicit_file_wins_over_env(self, monkeypatch):
        monkeypatch.setenv(STATE_BACKEND_ENV, "db")
        assert resolve_state_backend("file") == "file"

    @pytest.mark.django_db
    def test_auto_and_db_resolve_to_db_when_table_exists(self, monkeypatch):
        monkeypatch.delenv(STATE_BACKEND_ENV, raising=False)
        assert resolve_state_backend("auto") == "db"
        assert resolve_state_backend("db") == "db"

    @pytest.mark.django_db
    def test_env_override_and_invalid_env_falls_back_to_auto(self, monkeypatch):
        monkeypatch.setenv(STATE_BACKEND_ENV, "file")
        assert resolve_state_backend("auto") == "file"
        monkeypatch.setenv(STATE_BACKEND_ENV, "not-a-backend")
        assert resolve_state_backend("auto") == "db"

    def test_auto_falls_back_to_file_when_db_unavailable(self, monkeypatch):
        monkeypatch.delenv(STATE_BACKEND_ENV, raising=False)
        monkeypatch.setattr(control, "_db_unavailable_reason", lambda: "缺少控制面数据表")
        assert resolve_state_backend("auto") == "file"
        assert resolve_state_backend("bogus") == "file"
        with pytest.raises(RuntimeError, match="不可用"):
            resolve_state_backend("db")

    @pytest.mark.django_db
    def test_app_config_ready_phase_uses_models_ready_for_startup_guards(self, monkeypatch):
        """AppConfig.ready() 期间 apps.ready=False 但 models_ready=True：托管启动 DB 门禁必须放行。"""

        from django.apps import apps as django_apps

        from devtools.services import (
            event_outbox,
            plugin_artifact_store,
            plugin_control_plane,
            plugin_runtime_integrity,
            plugin_runtime_integrity_trust,
            plugin_trust_policy,
        )

        monkeypatch.setattr(django_apps, "ready", False)
        monkeypatch.setattr(django_apps, "models_ready", True)

        assert control._db_unavailable_reason() == ""
        assert resolve_state_backend("auto") == "db"
        assert resolve_state_backend("db") == "db"
        assert plugin_control_plane._django_ready() is True
        assert plugin_trust_policy._django_ready() is True
        assert plugin_artifact_store._django_ready() is True
        assert event_outbox._get_outbox_model() is not None

        records, error = plugin_runtime_integrity._load_installation_records(["x4_not_installed"])
        assert records == {} and error == ""
        _content, missing, problem = plugin_runtime_integrity_trust._load_artifact_bytes("x4_not_installed", "0" * 64)
        assert _content is None and missing is True and problem is not None
        assert "控制面未就绪" not in problem.message

        monkeypatch.setattr(django_apps, "models_ready", False)
        assert control._db_unavailable_reason() == "Django 尚未完成初始化"
        assert resolve_state_backend("auto") == "file"
        with pytest.raises(RuntimeError, match="不可用"):
            resolve_state_backend("db")
        assert plugin_control_plane._django_ready() is False
        assert event_outbox._get_outbox_model() is None


@pytest.mark.django_db
class TestDbState:
    def test_read_write_update_and_generation(self):
        assert db_read_state() == {"enabled": []}
        assert db_generation() == 0

        first = db_write_state(["b", "a", "b"])
        assert first == {"enabled": ["a", "b"], "generation": 1}
        assert db_read_state() == {"enabled": ["a", "b"]}
        assert db_generation() == 1
        row = RuntimePluginState.objects.get(package_id="a")
        assert row.enabled is True and row.generation == 1

        second = db_update_state(lambda current: [*current, "c"])
        assert second == {"enabled": ["a", "b", "c"], "generation": 2}
        assert RuntimePluginState.objects.get(package_id="c").generation == 2

        third = db_update_state(lambda current: [item for item in current if item != "a"])
        assert third == {"enabled": ["b", "c"], "generation": 3}
        disabled = RuntimePluginState.objects.get(package_id="a")
        assert disabled.enabled is False and disabled.generation == 3
        assert RuntimePluginState.objects.filter(package_id="a").exists(), "停用保留行以便审计 / 代次追踪"


@pytest.mark.django_db
class TestDbEnabledMap:
    def test_enabled_map_returns_all_rows_in_one_query(self, django_assert_num_queries):
        db_write_state(["b", "a"])
        db_update_state(lambda current: [item for item in current if item != "a"])
        with django_assert_num_queries(1):
            mapping = db_enabled_map()
        assert mapping == {"a": False, "b": True}
        with django_assert_num_queries(1):
            assert db_read_state() == {"enabled": ["b"]}


@pytest.mark.django_db
class TestFileStateImport:
    def test_sync_imports_file_state_into_db_once(self, tmp_path):
        write_plugin(tmp_path, "a", source=plugin_source("a"))
        write_plugin(tmp_path, "b", source=plugin_source("b"))
        write_state(tmp_path, ["a", "b"])
        host = RuntimePluginHost(tmp_path, state_backend="db")

        first = host.sync()

        assert first["migrated_from_file"] is True
        assert first["state_imported"] is True
        assert db_read_state() == {"enabled": ["a", "b"]}
        assert db_generation() == 1
        assert RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).state_imported is True
        assert host.manager.get("a").state is PluginState.ENABLED
        assert host.manager.get("b").state is PluginState.ENABLED

        # 后续 DB 修改不被文件状态覆盖，再次 sync 不重复递增代次
        db_write_state(["a"])
        second = host.sync()
        assert second["migrated_from_file"] is False
        assert db_generation() == 2
        assert db_read_state() == {"enabled": ["a"]}
        assert host.manager.get("b").state is not PluginState.ENABLED
        assert import_file_state(tmp_path)["migrated"] is False
        assert db_generation() == 2

    def test_missing_file_marks_imported_without_generation_bump(self, tmp_path):
        host = RuntimePluginHost(tmp_path, state_backend="db")
        summary = host.sync()
        assert summary["migrated_from_file"] is True
        assert db_generation() == 0
        assert RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).state_imported is True
        assert import_file_state(tmp_path)["migrated"] is False

    def test_corrupt_file_marks_imported(self, tmp_path):
        (tmp_path / ".runtime-state.json").write_text("{broken", encoding="utf-8")
        result = import_file_state(tmp_path)
        assert result["migrated"] is True
        assert result["enabled"] == []
        assert db_generation() == 0
        assert RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).state_imported is True

    def test_existing_db_state_is_not_overwritten(self, tmp_path):
        write_state(tmp_path, ["from_file"])
        db_write_state(["from_db"])
        result = import_file_state(tmp_path)
        assert result["migrated"] is True
        assert result["enabled"] == ["from_db"]
        assert db_read_state() == {"enabled": ["from_db"]}
        assert db_generation() == 1
        assert RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).state_imported is True

    def test_force_import_replaces_existing_state(self, tmp_path):
        write_state(tmp_path, ["from_file"])
        db_write_state(["from_db"])
        result = import_file_state(tmp_path, force=True)
        assert result["enabled"] == ["from_file"]
        assert db_read_state() == {"enabled": ["from_file"]}
        assert db_generation() == 2


@pytest.mark.django_db(transaction=True)
class TestDbStateConcurrency:
    def test_concurrent_updates_do_not_lose_writes(self):
        errors: list[BaseException] = []

        def _update(package_id: str):
            try:
                db_update_state(lambda current: [*current, package_id])
            except BaseException as exc:  # noqa: BLE001 线程内收集异常供断言
                errors.append(exc)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=_update, args=(f"pkg_{index}",)) for index in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)

        assert not errors
        assert db_read_state() == {"enabled": ["pkg_0", "pkg_1"]}
        assert db_generation() == 2


@pytest.mark.django_db
class TestControlPlaneLock:
    def test_acquire_and_release_lease(self):
        with control_plane_lock("owner-a", lease_seconds=60):
            row = RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK)
            assert row.leader_id == "owner-a"
            assert row.lease_expires_at is not None
        row = RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK)
        assert row.leader_id == ""
        assert row.lease_expires_at is None

    def test_acquire_returns_fencing_token_and_monotonic_epoch(self):
        with control_plane_lock("owner-token", lease_seconds=30) as lease:
            assert lease is not None
            assert lease.owner == "owner-token"
            assert len(lease.token) == 32
            assert lease.epoch == 1
            row = RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK)
            assert row.leader_id == "owner-token"
            assert row.lease_token == lease.token
            assert row.lease_epoch == lease.epoch
        row.refresh_from_db()
        assert row.lease_token == ""
        assert row.lease_epoch == 1

    def test_old_token_cannot_renew_or_release_new_lease(self):
        first, _holder = control._try_acquire_lease_once("owner-a", 0.05)
        assert first is not None
        RuntimePluginControl.objects.filter(pk=CONTROL_ROW_PK).update(
            lease_expires_at=timezone.now() - timedelta(seconds=1)
        )
        second, _holder = control._try_acquire_lease_once("owner-a", 60)
        assert second is not None
        assert second.token != first.token
        assert second.epoch == first.epoch + 1

        assert control._renew_lease_once(first, 60) is False
        control._release_lease(first)
        row = RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK)
        assert row.leader_id == "owner-a"
        assert row.lease_token == second.token
        assert row.lease_expires_at is not None

        control._release_lease(second)
        row.refresh_from_db()
        assert row.leader_id == ""
        assert row.lease_token == ""

    def test_busy_owner_raises_after_timeout(self):
        RuntimePluginControl.objects.create(
            pk=CONTROL_ROW_PK,
            leader_id="holder",
            lease_expires_at=timezone.now() + timedelta(seconds=60),
        )
        started = time.monotonic()
        with pytest.raises(ControlPlaneBusyError) as excinfo:
            with control_plane_lock("contender", timeout=0.2):
                pass
        assert excinfo.value.code == "XADM-PKG-409"
        assert excinfo.value.holder == "holder"
        assert time.monotonic() - started >= 0.15
        assert RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).leader_id == "holder"

    def test_expired_lease_can_be_taken_over(self):
        RuntimePluginControl.objects.create(
            pk=CONTROL_ROW_PK,
            leader_id="stale",
            lease_expires_at=timezone.now() - timedelta(seconds=5),
        )
        with control_plane_lock("new-owner", timeout=0.2):
            assert RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).leader_id == "new-owner"
        assert RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).leader_id == ""

    def test_same_owner_reentrant_keeps_lease_until_outer_exit(self):
        with control_plane_lock("nested-owner"):
            with control_plane_lock("nested-owner"):
                assert RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).leader_id == "nested-owner"
            assert RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).leader_id == "nested-owner"
        assert RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).leader_id == ""

    def test_release_does_not_clear_lease_taken_over_by_other(self):
        with control_plane_lock("owner-a"):
            RuntimePluginControl.objects.filter(pk=CONTROL_ROW_PK).update(leader_id="owner-b")
        assert RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).leader_id == "owner-b"

    def test_unavailable_db_degrades_to_noop_unless_required(self, monkeypatch):
        monkeypatch.setattr(control, "_db_unavailable_reason", lambda: "db down")
        with control_plane_lock("owner-x"):
            pass
        with pytest.raises(RuntimeError):
            with control_plane_lock("owner-x", required=True):
                pass


@pytest.mark.django_db(transaction=True)
class TestLeaseRenewal:
    def test_renew_keeps_lease_alive_and_stops_cleanly(self):
        with control_plane_lock("holder", lease_seconds=0.2, renew_interval=0.05, timeout=0.2):
            first_expiry = RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).lease_expires_at
            time.sleep(0.15)
            renewed_expiry = RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).lease_expires_at
            assert first_expiry is not None and renewed_expiry is not None
            assert renewed_expiry > first_expiry
            assert any(t.name == LEASE_RENEW_THREAD_NAME and t.is_alive() for t in threading.enumerate())
            started = time.monotonic()
            with pytest.raises(ControlPlaneBusyError):
                with control_plane_lock("contender", lease_seconds=0.2, timeout=0.2):
                    pass
            assert time.monotonic() - started >= 0.15

        assert not any(t.name == LEASE_RENEW_THREAD_NAME and t.is_alive() for t in threading.enumerate())
        assert RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).leader_id == ""
        with control_plane_lock("contender", lease_seconds=0.2, timeout=0.5):
            assert RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK).leader_id == "contender"


@pytest.mark.django_db(transaction=True)
class TestControlPlaneLockAcrossConnections:
    def test_same_owner_on_another_connection_is_excluded(self):
        entered = threading.Event()
        release = threading.Event()
        results: list[str] = []

        def _same_owner_contender():
            try:
                entered.wait(timeout=5)
                try:
                    with control_plane_lock("same-owner", timeout=0.2):
                        results.append("acquired")
                except ControlPlaneBusyError:
                    results.append("busy")
            finally:
                connections.close_all()

        with control_plane_lock("same-owner", lease_seconds=30) as lease:
            assert lease is not None
            token = lease.token
            contender = threading.Thread(target=_same_owner_contender)
            contender.start()
            entered.set()
            try:
                contender.join(timeout=5)
                assert results == ["busy"]
                row = RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK)
                assert row.leader_id == "same-owner"
                assert row.lease_token == token
            finally:
                release.set()
                contender.join(timeout=5)
        assert not contender.is_alive()

    def test_expired_lease_race_has_single_winner(self):
        RuntimePluginControl.objects.create(
            pk=CONTROL_ROW_PK,
            leader_id="stale",
            lease_token="stale-token",
            lease_epoch=7,
            lease_expires_at=timezone.now() - timedelta(seconds=5),
        )
        barrier = threading.Barrier(2)
        winners: list[Any] = []
        errors: list[BaseException] = []

        def _racer():
            try:
                barrier.wait(timeout=5)
                lease, _holder = control._try_acquire_lease_once("racer", 30)
                if lease is not None:
                    winners.append(lease)
            except BaseException as exc:  # noqa: BLE001 线程内异常带回主线程断言
                errors.append(exc)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=_racer) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        assert not errors
        assert len(winners) == 1
        winner = winners[0]
        assert winner.epoch == 8
        row = RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK)
        assert row.leader_id == "racer"
        assert row.lease_token == winner.token
        assert row.lease_epoch == 8
        control._release_lease(winner)

    def test_lock_serializes_across_connections_and_releases(self):
        entered = threading.Event()
        release = threading.Event()
        results: list[str] = []

        def _holder():
            try:
                with control_plane_lock("holder", lease_seconds=60):
                    entered.set()
                    release.wait(timeout=5)
            finally:
                connections.close_all()

        def _contender():
            try:
                entered.wait(timeout=5)
                try:
                    with control_plane_lock("contender", timeout=0.3):
                        results.append("acquired")
                except ControlPlaneBusyError:
                    results.append("busy")
            finally:
                connections.close_all()

        first = threading.Thread(target=_holder)
        second = threading.Thread(target=_contender)
        first.start()
        second.start()
        try:
            assert entered.wait(timeout=5)
            second.join(timeout=5)
            assert results == ["busy"]
            release.set()
            first.join(timeout=5)
        finally:
            release.set()
            first.join(timeout=5)
            second.join(timeout=5)

        with control_plane_lock("contender", timeout=0.5):
            results.append("after-release")
        assert results == ["busy", "after-release"]


class TestHostDbBackend:
    def test_default_host_stays_file_backend(self, tmp_path):
        host = RuntimePluginHost(tmp_path)
        assert host.state_backend == "file"
        assert host.applied_generation == 0

    @pytest.mark.django_db
    def test_enable_disable_persists_to_db_and_lists_state(self, tmp_path):
        write_plugin(tmp_path, "acme_p", source=plugin_source("v1"))
        host = RuntimePluginHost(tmp_path, state_backend="db")
        assert host.state_backend == "db"

        enabled = host.enable("acme_p")
        assert enabled["ok"] is True
        assert db_read_state() == {"enabled": ["acme_p"]}
        assert not (tmp_path / ".runtime-state.json").exists()
        entry = next(item for item in host.list_plugins() if item["id"] == "acme_p")
        assert entry["enabled"] is True and entry["desired_enabled"] is True
        assert host.status("acme_p")["desired_enabled"] is True

        disabled = host.disable("acme_p")
        assert disabled["ok"] is True
        assert db_read_state() == {"enabled": []}
        entry = next(item for item in host.list_plugins() if item["id"] == "acme_p")
        assert entry["enabled"] is False and entry["desired_enabled"] is False

    @pytest.mark.django_db
    def test_list_and_status_batch_state_and_integrity_queries(self, tmp_path, django_assert_num_queries):
        write_plugin(tmp_path, "a", source=plugin_source("a"))
        write_plugin(tmp_path, "b", source=plugin_source("b"))
        write_plugin(tmp_path, "c", source=plugin_source("c"))
        host = RuntimePluginHost(tmp_path, state_backend="db")
        db_write_state(["a", "c"])

        # 两条固定查询：一次启用状态批量读取 + 一次可信制品锚点批量读取（完整性状态）。
        with django_assert_num_queries(2):
            plugins = host.list_plugins()
        by_id = {item["id"]: item for item in plugins}
        assert by_id["a"]["desired_enabled"] is True
        assert by_id["b"]["desired_enabled"] is False
        assert by_id["c"]["desired_enabled"] is True
        with django_assert_num_queries(2):
            status = host.status("a")
        assert status["desired_enabled"] is True

    @pytest.mark.django_db
    def test_enable_failure_rolls_back_db_state(self, tmp_path):
        write_plugin(tmp_path, "bad_p", source=plugin_source(raise_in="register"))
        host = RuntimePluginHost(tmp_path, state_backend="db")
        result = host.enable("bad_p")
        assert result["ok"] is False
        assert db_read_state() == {"enabled": []}

    @pytest.mark.django_db
    def test_sync_picks_up_db_written_by_other_process(self, tmp_path):
        write_plugin(tmp_path, "acme_p", source=plugin_source("v1"))
        host = RuntimePluginHost(tmp_path, state_backend="db")
        first = host.sync()
        assert first["state_backend"] == "db"
        assert first["generation"] == 0
        assert host.applied_generation == 0

        db_write_state(["acme_p"])
        summary = host.sync()

        assert summary["generation"] == db_generation() == 1
        assert host.applied_generation == 1
        assert host.manager.get("acme_p").state is PluginState.ENABLED

    @pytest.mark.django_db
    def test_reload_changed_converges_on_db_generation_change(self, tmp_path):
        write_plugin(tmp_path, "first_p", source=plugin_source("v1"))
        write_plugin(tmp_path, "second_p", source=plugin_source("v2"))
        host = RuntimePluginHost(tmp_path, state_backend="db")
        host.sync()
        host.scan_changes()

        db_write_state(["first_p", "second_p"])
        result = host.reload_changed()

        assert result["changed"] is True
        assert result["diff"]["state_changed"] is True
        assert host.applied_generation == db_generation()
        assert host.manager.get("first_p").state is PluginState.ENABLED
        assert host.manager.get("second_p").state is PluginState.ENABLED
        assert host.reload_changed()["changed"] is False

    @pytest.mark.django_db
    def test_archive_install_acquires_and_releases_control_plane_lease(self, tmp_path):
        staging = write_plugin(tmp_path / "staging", "acme_p", source=plugin_source("v1"))
        archive = build_plugin_archive(staging, tmp_path / "acme_p.xadminpkg")
        host = RuntimePluginHost(tmp_path / "runtime", state_backend="db")

        result = host.install_archive(archive)

        assert result["ok"] is True
        row = RuntimePluginControl.objects.filter(pk=CONTROL_ROW_PK).first()
        assert row is None or row.leader_id == ""

    @pytest.mark.django_db
    def test_archive_install_busy_returns_409(self, tmp_path, monkeypatch):
        staging = write_plugin(tmp_path / "staging", "acme_p", source=plugin_source("v1"))
        archive = build_plugin_archive(staging, tmp_path / "acme_p.xadminpkg")
        host = RuntimePluginHost(tmp_path / "runtime", state_backend="db")

        def _busy(*args, **kwargs):
            raise ControlPlaneBusyError("other-owner", "other-owner")

        monkeypatch.setattr(plugin_runtime_archive, "control_plane_lock", _busy)
        result = host.install_archive(archive)

        assert result["ok"] is False
        assert result["problems"][0]["code"] == "XADM-PKG-409"
        assert not (tmp_path / "runtime" / "acme_p").exists()

    @pytest.mark.django_db
    def test_runtime_cli_host_uses_auto_backend(self, tmp_path):
        from devtools.services.xadmin_cli.runtime import _host

        assert _host({"dir": str(tmp_path)}).state_backend == "db"


class TestCliControlPlaneLock:
    def test_package_install_busy_returns_409_step(self, tmp_path, monkeypatch):
        from devtools.services.xadmin_cli import package_install as install_module

        package_dir = tmp_path / "my-package"
        package_dir.mkdir()
        (package_dir / "xadmin.json").write_text(json.dumps(PACKAGE_MANIFEST, ensure_ascii=False), encoding="utf-8")
        config = tmp_path / "config.yml"
        config.write_text("XADMIN_APPS: []\n", encoding="utf-8")
        monkeypatch.setattr(install_module, "find_config", lambda: config)
        monkeypatch.setattr(install_module, "call_command", lambda *a, **k: pytest.fail("忙时不应执行后续步骤"))

        def _busy(*args, **kwargs):
            raise ControlPlaneBusyError("other", "other")

        monkeypatch.setattr(install_module, "control_plane_lock", _busy)
        code, stdout, stderr = _run(
            "package", "install", str(package_dir), "--no-install", "--skip-migrate", "--skip-seeds", "--json"
        )

        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-409"
        assert any(step["step"] == "lock" and step["status"] == "failed" for step in payload["steps"])
        assert "XADM-PKG-409" in stderr

    def test_package_upgrade_busy_returns_409(self, tmp_path, monkeypatch):
        from devtools.services.xadmin_cli import package_lifecycle as lifecycle

        root = tmp_path / "acme"
        root.mkdir()
        manifest = {**PACKAGE_MANIFEST, "id": "acme-demo", "name": "Acme Demo", "backend": {"apps": ["acme_demo"]}}
        (root / "xadmin.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_package_record("acme-demo")])
        monkeypatch.setattr(lifecycle, "call_command", lambda *a, **k: pytest.fail("忙时不应执行升级步骤"))

        def _busy(*args, **kwargs):
            raise ControlPlaneBusyError("other", "other")

        monkeypatch.setattr(lifecycle, "control_plane_lock", _busy)
        code, stdout, stderr = _run("package", "upgrade", str(root), "--json")

        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-409"
        assert "XADM-PKG-409" in stderr

    def test_package_remove_busy_returns_409_and_keeps_config(self, tmp_path, monkeypatch):
        from devtools.services.xadmin_cli import package_lifecycle as lifecycle

        config = tmp_path / "config.yml"
        config.write_text("XADMIN_APPS: [acme_demo, ext_a]\nDEBUG: false\n", encoding="utf-8")
        before = config.read_text(encoding="utf-8")
        monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_package_record("acme-demo")])

        def _busy(*args, **kwargs):
            raise ControlPlaneBusyError("other", "other")

        monkeypatch.setattr(lifecycle, "control_plane_lock", _busy)
        code, stdout, stderr = _run(
            "package", "remove", "acme-demo", "--confirm", "acme-demo", "--config", str(config), "--json"
        )

        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-409"
        assert "XADM-PKG-409" in stderr
        assert config.read_text(encoding="utf-8") == before

    def test_package_purge_busy_returns_409(self, tmp_path, monkeypatch):
        from devtools.services.xadmin_cli import package_purge as purge

        monkeypatch.setattr(purge, "discover_package_records", lambda: [_package_record("demo", apps=("demo",))])

        def _busy(*args, **kwargs):
            raise ControlPlaneBusyError("other", "other")

        monkeypatch.setattr(purge, "control_plane_lock", _busy)
        backup = tmp_path / "backups"
        code, stdout, stderr = _run("package", "purge", "demo", "--backup", str(backup), "--confirm", "demo", "--json")

        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-409"
        assert "XADM-PKG-409" in stderr
        assert not backup.exists()
