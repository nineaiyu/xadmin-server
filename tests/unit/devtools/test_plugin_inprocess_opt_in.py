# -*- coding: utf-8 -*-
"""第三方插件 inprocess 管理员授权（DB 事件账本 + 审计 + CLI + 策略接线）单测."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest
from django.core.management import call_command

from common.core.package import SandboxDeclaration, TrustResolver
from common.core.plugin.container import ServiceContainer
from common.core.plugin.extension_points import ExtensionPointRegistry
from common.core.plugin.lifecycle import PluginRuntimeManager
from common.core.plugin.permissions import PermissionPolicy
from common.core.plugin.sandbox import SandboxManager
from devtools.models import PackageLifecycleEvent, RuntimeInprocessOptIn, RuntimePluginControl
from devtools.services.plugin_control_plane import grant_permissions, upsert_installation
from devtools.services.plugin_inprocess_opt_in import (
    INPROCESS_OPT_IN_ACTION,
    INPROCESS_OPT_IN_REVOKE_ACTION,
    grant_inprocess_opt_in,
    inprocess_opt_in_events,
    inprocess_opt_in_ids,
    is_inprocess_opted_in,
    revoke_inprocess_opt_in,
)
from devtools.services.plugin_runtime_control import CONTROL_ROW_PK
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_trust_policy import build_runtime_permission_policy
from tests.unit.devtools._plugin_runtime_helpers import (
    clean_runtime_globals,  # noqa: F401  autouse 清理进程级单例
    events_for,
    plugin_source,
    write_plugin,
)


def _run(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _manifest(package_id: str = "acme", mode: str = "inprocess") -> SimpleNamespace:
    return SimpleNamespace(
        id=package_id,
        kind="third-party",
        permissions=(),
        sandbox=SandboxDeclaration(mode=mode),
    )


class TestOptInLedger:
    @pytest.mark.django_db
    def test_grant_writes_audit_event_and_marks_package(self):
        upsert_installation("acme", version="1.0.0")
        assert is_inprocess_opted_in("acme") is False
        assert inprocess_opt_in_ids() == frozenset()

        assert grant_inprocess_opt_in("acme", actor="admin", reason="reviewed source") is True
        assert is_inprocess_opted_in("acme") is True
        assert inprocess_opt_in_ids() == frozenset({"acme"})
        assert is_inprocess_opted_in("other") is False

        event = PackageLifecycleEvent.objects.get(package_id="acme", action=INPROCESS_OPT_IN_ACTION)
        assert event.actor == "admin"
        assert event.payload["reason"] == "reviewed source"
        events = inprocess_opt_in_events("acme")
        assert len(events) == 1
        assert events[0]["action"] == INPROCESS_OPT_IN_ACTION
        assert events[0]["actor"] == "admin"
        assert events[0]["reason"] == "reviewed source"

    @pytest.mark.django_db
    def test_revoke_and_regrant_latest_event_wins(self):
        upsert_installation("acme", version="1.0.0")
        grant_inprocess_opt_in("acme", actor="admin", reason="first")
        revoke_inprocess_opt_in("acme", actor="admin", reason="no longer needed")
        assert is_inprocess_opted_in("acme") is False
        assert inprocess_opt_in_ids() == frozenset()
        assert PackageLifecycleEvent.objects.filter(package_id="acme", action=INPROCESS_OPT_IN_REVOKE_ACTION).exists()

        grant_inprocess_opt_in("acme", actor="admin2", reason="second")
        assert is_inprocess_opted_in("acme") is True
        actions = [item["action"] for item in inprocess_opt_in_events("acme")]
        assert actions == [INPROCESS_OPT_IN_ACTION, INPROCESS_OPT_IN_REVOKE_ACTION, INPROCESS_OPT_IN_ACTION]

    @pytest.mark.django_db
    def test_policy_uses_db_opt_in_only_for_third_party_inprocess(self):
        policy = PermissionPolicy(
            trust_resolver=TrustResolver(verified_ids={"acme"}),
            enforce_trust=True,
            worker_isolation_resolver=lambda: "bwrap",
            inprocess_opt_in_resolver=is_inprocess_opted_in,
        )
        assert policy.execution_denial(_manifest()) is not None

        upsert_installation("acme", version="1.0.0")
        grant_inprocess_opt_in("acme", actor="admin", reason="reviewed source")
        assert policy.execution_denial(_manifest()) is None
        assert policy.execution_denial(_manifest("other")) is not None

        revoke_inprocess_opt_in("acme", actor="admin", reason="rollback")
        assert policy.execution_denial(_manifest()) is not None

    @pytest.mark.django_db
    def test_posture_summary_lists_opted_in_packages(self, monkeypatch):
        from devtools.services import plugin_trust_policy

        monkeypatch.setenv("XADMIN_PLUGIN_STRICT_SECURITY", "1")
        upsert_installation("acme", version="1.0.0")
        assert plugin_trust_policy.security_posture_summary()["inprocess_opt_in"] == []

        grant_inprocess_opt_in("acme", actor="admin", reason="reviewed source")
        summary = plugin_trust_policy.security_posture_summary()
        assert summary["inprocess_opt_in"] == ["acme"]
        findings = plugin_trust_policy.runtime_security_findings()
        assert "inprocess 管理员授权：acme" in findings[0]["detail"]


class TestOptInCli:
    @pytest.mark.django_db
    def test_cli_opt_in_opt_out_and_list(self):
        upsert_installation("acme", version="1.0.0")
        code, stdout, stderr = _run(
            "package", "inprocess-opt-in", "acme", "--actor", "admin", "--reason", "review", "--json"
        )
        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["opted_in"] is True
        assert payload["inprocess_opt_in"] == ["acme"]
        assert is_inprocess_opted_in("acme") is True

        code, stdout, _ = _run("package", "inprocess-opt-ins", "acme", "--json")
        assert code == 0
        payload = json.loads(stdout)
        assert payload["inprocess_opt_in"] == ["acme"]
        assert [item["action"] for item in payload["events"]] == [INPROCESS_OPT_IN_ACTION]
        assert payload["events"][0]["actor"] == "admin"
        assert payload["events"][0]["reason"] == "review"

        code, stdout, _ = _run("package", "inprocess-opt-out", "acme", "--actor", "admin", "--reason", "done", "--json")
        assert code == 0
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["opted_in"] is False
        assert payload["inprocess_opt_in"] == []
        assert is_inprocess_opted_in("acme") is False

    @pytest.mark.django_db
    def test_cli_opt_in_rejects_unknown_package(self):
        code, stdout, _ = _run("package", "inprocess-opt-in", "missing_pkg", "--json")
        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-301"
        assert not PackageLifecycleEvent.objects.filter(package_id="missing_pkg").exists()


def _strict_isolated_manager() -> PluginRuntimeManager:
    """严格策略 + 独立容器，模拟只靠 DB 账本判断 inprocess 授权的运行时进程."""

    return PluginRuntimeManager(
        container=ServiceContainer(),
        extension_registry=ExtensionPointRegistry(),
        sandbox_manager=SandboxManager(),
        permission_policy=build_runtime_permission_policy(),
    )


def _inprocess_activation_source() -> str:
    return plugin_source("inprocess-v1") + (
        "\ndef on_activate(ctx):\n"
        "    record_event(ctx.package_id, 'on_activate')\n"
        "\ndef on_disable(ctx):\n"
        "    record_event(ctx.package_id, 'on_disable')\n"
    )


@pytest.mark.django_db
def test_revoke_inprocess_opt_in_deactivates_enabled_plugin_on_sync(tmp_path, monkeypatch):
    """已启用的 inprocess 插件撤销授权后，权限代次推进且 sync 停用 / 拒绝重载."""

    monkeypatch.setenv("XADMIN_PLUGIN_STRICT_SECURITY", "1")
    write_plugin(
        tmp_path,
        "alpha",
        source=_inprocess_activation_source(),
        permissions=("service.register",),
        sandbox={"mode": "inprocess"},
    )
    host = RuntimePluginHost(tmp_path, manager=_strict_isolated_manager(), state_backend="db")
    upsert_installation("alpha", version="1.0.0")
    grant_permissions("alpha", ["service.register"])
    grant_inprocess_opt_in("alpha", actor="admin", reason="reviewed source")
    enabled = host.enable("alpha")
    assert enabled["ok"] is True, enabled
    assert host.manager.get("alpha").state.name == "ENABLED"
    assert events_for("alpha").count("on_activate") == 1
    control = RuntimePluginControl.objects.get(pk=CONTROL_ROW_PK)
    activation_generation = int(control.generation)
    before_permission = int(control.permission_generation)

    # 普通权限变更仍应走热重载，不触发重新激活。
    grant_permissions("alpha", ["service.register"])
    control.refresh_from_db()
    assert int(control.generation) == activation_generation
    assert int(control.permission_generation) == before_permission + 1
    reloaded = host.sync()
    assert reloaded["ok"] is True, reloaded
    assert reloaded["reloaded"] == ["alpha"]
    assert host.manager.get("alpha").state.name == "ENABLED"
    assert events_for("alpha").count("on_activate") == 1
    disables_before_revoke = events_for("alpha").count("on_disable")

    before_revoke = int(control.permission_generation)
    revoke_inprocess_opt_in("alpha", actor="admin", reason="rollback")
    control.refresh_from_db()
    assert int(control.generation) == activation_generation
    assert int(control.permission_generation) == before_revoke + 1

    synced = host.sync()
    assert synced["ok"] is False, synced
    plugin = next(item for item in synced["plugins"] if item["id"] == "alpha")
    assert plugin["enabled"] is False
    assert host.manager.get("alpha").state.name == "FAILED"
    assert events_for("alpha").count("on_disable") == disables_before_revoke + 1
    assert events_for("alpha").count("on_activate") == 1
    assert synced["reloaded"] == []
    assert synced["activated"] == []
    assert any("inprocess" in str(item.get("message") or "") for item in synced["problems"])

    # 没有新授权时再次 sync 仍拒绝，不回到 enabled。
    again = host.sync()
    assert again["ok"] is False
    assert host.manager.get("alpha").state.name != "ENABLED"
    assert events_for("alpha").count("on_activate") == 1

    # 重新授权（新的权限代次）后能够恢复启用。
    grant_inprocess_opt_in("alpha", actor="admin", reason="reviewed again")
    restored = host.sync()
    assert restored["ok"] is True, restored
    assert host.manager.get("alpha").state.name == "ENABLED"


@pytest.mark.django_db
def test_inprocess_opt_in_ids_cache_by_permission_generation():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from devtools.services.plugin_inprocess_opt_in import reset_inprocess_opt_in_cache

    reset_inprocess_opt_in_cache()
    upsert_installation("acme", version="1.0.0")
    grant_inprocess_opt_in("acme", actor="admin", reason="reviewed")
    assert inprocess_opt_in_ids() == frozenset({"acme"})

    with CaptureQueriesContext(connection) as context:
        assert inprocess_opt_in_ids() == frozenset({"acme"})
        assert inprocess_opt_in_ids() == frozenset({"acme"})
        assert is_inprocess_opted_in("acme") is True
    event_queries = [
        query["sql"] for query in context.captured_queries if "devtools_package_lifecycle_event" in query["sql"]
    ]
    assert event_queries == []

    grant_inprocess_opt_in("beta", actor="admin", reason="reviewed")
    assert inprocess_opt_in_ids() == frozenset({"acme", "beta"})
    revoke_inprocess_opt_in("acme", actor="admin", reason="rollback")
    assert inprocess_opt_in_ids() == frozenset({"beta"})


@pytest.mark.django_db
def test_grant_and_revoke_materialize_current_row():
    upsert_installation("acme", version="1.0.0")
    grant_inprocess_opt_in("acme", actor="admin", reason="first")
    row = RuntimeInprocessOptIn.objects.get(package_id="acme")
    assert row.enabled is True and row.actor == "admin" and row.reason == "first"

    revoke_inprocess_opt_in("acme", actor="admin2", reason="rollback")
    row.refresh_from_db()
    assert row.enabled is False and row.actor == "admin2" and row.reason == "rollback"
    assert inprocess_opt_in_ids() == frozenset()


@pytest.mark.django_db
def test_backfill_materializes_latest_event_state():
    import importlib

    from django.apps import apps as django_apps

    from devtools.services.plugin_control_plane import record_lifecycle_event
    from devtools.services.plugin_inprocess_opt_in import reset_inprocess_opt_in_cache

    record_lifecycle_event("alpha", INPROCESS_OPT_IN_ACTION, actor="admin1", payload={"reason": "first"})
    record_lifecycle_event("alpha", INPROCESS_OPT_IN_REVOKE_ACTION, actor="admin2", payload={"reason": "rollback"})
    record_lifecycle_event("beta", INPROCESS_OPT_IN_ACTION, actor="admin3", payload={"reason": "reviewed"})
    RuntimeInprocessOptIn.objects.all().delete()
    reset_inprocess_opt_in_cache()

    migration = importlib.import_module("devtools.migrations.0011_runtime_inprocess_opt_in")
    migration.backfill_runtime_inprocess_opt_in(django_apps, None)

    rows = {row.package_id: row for row in RuntimeInprocessOptIn.objects.all()}
    assert rows["alpha"].enabled is False and rows["alpha"].actor == "admin2" and rows["alpha"].reason == "rollback"
    assert rows["beta"].enabled is True and rows["beta"].actor == "admin3" and rows["beta"].reason == "reviewed"
    assert inprocess_opt_in_ids() == frozenset({"beta"})


@pytest.mark.django_db
def test_prune_lifecycle_events_keeps_materialized_opt_in_state():
    from datetime import timedelta

    from django.utils import timezone

    from devtools.services.plugin_control_plane import record_lifecycle_event
    from devtools.services.plugin_lifecycle_retention import prune_lifecycle_events

    upsert_installation("acme", version="1.0.0")
    grant_inprocess_opt_in("acme", actor="admin", reason="old")
    record_lifecycle_event("acme", "activate", payload={"ok": True})
    PackageLifecycleEvent.objects.filter(package_id="acme").update(created_at=timezone.now() - timedelta(days=10))
    record_lifecycle_event("beta", "activate", payload={"ok": True})

    deleted = prune_lifecycle_events(older_than_days=5)

    assert deleted == 2
    assert not PackageLifecycleEvent.objects.filter(package_id="acme").exists()
    assert PackageLifecycleEvent.objects.filter(package_id="beta", action="activate").exists()
    assert is_inprocess_opted_in("acme") is True
    assert inprocess_opt_in_ids() == frozenset({"acme"})
