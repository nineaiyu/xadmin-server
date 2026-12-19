# -*- coding: utf-8 -*-
"""运行时查询观察面（desired / actual 分列、代次、生效隔离与错误）守护测试。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_runtime_store import write_state
from tests.unit.devtools._plugin_runtime_helpers import (
    clean_runtime_globals,  # noqa: F401 自动清理插件进程级单例
    plugin_source,
    write_plugin,
)

pytestmark = pytest.mark.django_db


def _host(root: Path) -> RuntimePluginHost:
    return RuntimePluginHost(root, state_backend="file")


class TestObservedEntry:
    def test_desired_enabled_without_manager_status_is_pending_not_active(self, tmp_path):
        write_plugin(tmp_path, "acme_obs", source=plugin_source())
        write_state(tmp_path, ["acme_obs"])
        host = _host(tmp_path)

        plugins = host.list_plugins()

        entry = next(item for item in plugins if item["id"] == "acme_obs")
        assert entry["state"] == "pending"
        assert entry["enabled"] is False
        assert entry["active"] is False
        assert entry["desired_enabled"] is True
        assert entry["observed"]["active"] is False
        assert entry["observed"]["effective_backend"] == "inactive"
        assert entry["observed"]["generation"] == {"applied": 0, "desired": None, "in_sync": None}
        assert entry["drift"]["mismatch"] is True
        assert "manager 状态" in entry["drift"]["reason"]

    def test_health_separates_desired_and_actual_counts(self, tmp_path):
        write_plugin(tmp_path, "acme_obs", source=plugin_source())
        write_state(tmp_path, ["acme_obs"])
        host = _host(tmp_path)

        payload = host.health()

        assert payload["counts"]["enabled"] == 0
        assert payload["desired"] == {"enabled": 1, "generation": 0}
        assert payload["actual"] == {"active": 0, "generation": 0}
        assert len(payload["drift"]) == 1
        assert payload["drift"][0]["id"] == "acme_obs"
        assert payload["drift"][0]["desired_enabled"] is True
        assert payload["drift"][0]["active"] is False
        assert payload["observed"]["generation_in_sync"] is True
        assert payload["plugins"][0]["observed"]["generation"] == {"applied": 0, "desired": 0, "in_sync": True}
        assert payload["observed"]["worker_isolation"]["effective"] in {"wrapper", "bwrap", "none", "unknown"}
        assert payload["observed"]["inprocess_opt_in"] == []

    def test_after_sync_actual_active_matches_desired(self, tmp_path):
        write_plugin(tmp_path, "acme_obs", source=plugin_source())
        write_state(tmp_path, ["acme_obs"])
        host = _host(tmp_path)

        summary = host.sync()

        entry = next(item for item in summary["plugins"] if item["id"] == "acme_obs")
        assert entry["state"] == "enabled"
        assert entry["enabled"] is True
        assert entry["active"] is True
        assert entry["drift"]["mismatch"] is False
        assert entry["observed"]["active"] is True
        assert entry["observed"]["sandbox_mode"] == "inprocess"
        assert entry["observed"]["effective_backend"] == "inprocess"
        assert entry["observed"]["generation"] == {"applied": 0, "desired": None, "in_sync": None}
        health = host.health()
        assert health["counts"]["enabled"] == 1
        assert health["desired"]["enabled"] == 1
        assert health["actual"]["active"] == 1
        assert health["drift"] == []

    def test_status_carries_observed_and_drift(self, tmp_path):
        write_plugin(tmp_path, "acme_obs", source=plugin_source())
        write_state(tmp_path, ["acme_obs"])
        host = _host(tmp_path)

        payload = host.status("acme_obs")

        assert payload["active"] is False
        assert payload["desired_enabled"] is True
        assert payload["drift"] == {
            "mismatch": True,
            "reason": "desired enabled 但节点没有 manager 状态（未激活）",
        }
        assert payload["observed"]["active"] is False

    def test_effective_backend_for_active_subprocess_mode(self, tmp_path, monkeypatch):
        write_plugin(tmp_path, "acme_obs", source=plugin_source())
        host = _host(tmp_path)
        monkeypatch.setattr(
            "common.core.plugin.lifecycle_worker_env.worker_isolation_status",
            lambda: {"configured": "bwrap", "effective": "bwrap", "available": True},
        )
        observation = host._runtime_observation_locked()

        observed = host._observed_entry(
            "acme_obs",
            SimpleNamespace(last_error="boom"),
            active=True,
            sandbox_mode="subprocess",
            observation=observation,
        )

        assert observed["effective_backend"] == "bwrap"
        assert observed["worker_isolation"] == {"configured": "bwrap", "effective": "bwrap", "available": True}
        assert observed["last_error"] == "boom"

    def test_failed_plugin_exposes_last_error(self, tmp_path):
        write_plugin(tmp_path, "acme_bad", source=plugin_source(raise_in="on_enable"))
        write_state(tmp_path, ["acme_bad"])
        host = _host(tmp_path)

        host.sync()

        entry = host.status("acme_bad")
        status = host._manager.get("acme_bad")
        assert entry["active"] is False
        assert entry["observed"]["active"] is False
        assert status is not None and status.last_error
        assert entry["observed"]["last_error"] == status.last_error
        assert entry["drift"]["mismatch"] is True
        assert "desired enabled" in entry["drift"]["reason"]
        assert entry["error_details"] == entry["plugin"]["error_details"]
        manager_detail = next(item for item in entry["error_details"] if item["source"] == "manager")
        assert manager_detail["message"] == status.last_error

    def test_invalid_and_health_payloads_expose_structured_error_details(self, tmp_path):
        broken = tmp_path / "broken"
        broken.mkdir()
        (broken / "xadmin.json").write_text("{not json", encoding="utf-8")
        host = _host(tmp_path)

        entry = next(item for item in host.list_plugins() if item["id"] == "broken")

        assert entry["state"] == "invalid"
        assert "XADM-PKG-101" in entry["error"]
        assert entry["error_details"]
        assert all(item["source"] == "host" for item in entry["error_details"])
        assert entry["error_details"][0]["code"] == "XADM-PKG-101"

        health = host.health()
        exposed = [item for item in health["error_details"] if item["package"] == "broken"]
        assert exposed
        assert exposed[0]["source"] == "host"
        assert exposed[0]["code"] == "XADM-PKG-101"
