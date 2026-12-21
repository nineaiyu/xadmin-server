# -*- coding: utf-8 -*-
"""插件市场 HTTP 端点守护：权限点校验、模块停用网关与周期任务跳过."""

from __future__ import annotations

import pytest
from django.test import Client
from plugin_market.tasks import refresh_plugin_market_sources_job

pytestmark = pytest.mark.django_db


class TestPluginMarketAPI:
    def test_catalog_requires_permission_and_returns_builtin_projection(
        self, api_client, normal_user, role, menu_factory
    ):
        api_client.force_authenticate(user=normal_user)
        path = "/api/xadmin/plugin-market/catalog"

        forbidden = api_client.get(path)
        assert forbidden.status_code == 403

        role.menu.add(menu_factory("catalog:PluginMarket", path="api/xadmin/plugin-market/catalog$", method="GET"))
        allowed = api_client.get(path)
        assert allowed.status_code == 200
        assert allowed.data["code"] == 1000
        payload = allowed.data["data"]
        assert payload["total"] >= 19
        assert any(item["id"] == "plugin_market" and item["origin"] == "builtin" for item in payload["items"])
        assert any(source["is_system"] for source in payload["sources"])


class TestPluginMarketModuleGate:
    def test_module_disabled_returns_404(self, module_config):
        module_config(disable=["plugin_market", "plugin_runtime"])
        response = Client().get("/api/xadmin/plugin-market/catalog")
        assert response.status_code == 404
        assert response.json()["module"] == "plugin_market"

    def test_module_enabled_route_is_not_gated(self, module_config):
        module_config()
        response = Client().get("/api/xadmin/plugin-market/catalog")
        assert response.status_code != 404


class TestPluginMarketRefreshTask:
    def test_task_skips_when_module_disabled(self, module_config):
        module_config(disable=["plugin_market", "plugin_runtime"])
        assert refresh_plugin_market_sources_job() == {
            "ok": True,
            "skipped": True,
            "reason": "module_disabled",
        }

    def test_task_skips_when_refresh_disabled(self, module_config, monkeypatch):
        module_config()
        monkeypatch.setenv("XADMIN_PLUGIN_MARKET_REFRESH_SECONDS", "0")
        assert refresh_plugin_market_sources_job() == {
            "ok": True,
            "skipped": True,
            "reason": "refresh_disabled",
        }
