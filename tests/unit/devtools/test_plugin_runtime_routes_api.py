# -*- coding: utf-8 -*-
"""只读视图 ``GET /api/xadmin/plugins/routes`` 守护测试。

覆盖：鉴权（未登录 401 / 无权限点 403 / 授权后 200）与路由表快照载荷
（pattern / methods / package / requires_auth / public / permission）。
"""

from __future__ import annotations

import pytest

from common.core.plugin.routes import get_runtime_route_registry, reset_runtime_routes

pytestmark = pytest.mark.django_db

BASE = "/api/xadmin/plugins"


@pytest.fixture(autouse=True)
def _clean_routes():
    reset_runtime_routes()
    yield
    reset_runtime_routes()


class TestRuntimeRoutesEndpoint:
    def test_unauthenticated_returns_401(self, api_client):
        response = api_client.get(f"{BASE}/routes")
        assert response.status_code == 401

    def test_user_without_permission_point_gets_403(self, api_client, normal_user):
        api_client.force_authenticate(user=normal_user)
        response = api_client.get(f"{BASE}/routes")
        assert response.status_code == 403

    def test_granted_permission_point_returns_routes(self, api_client, normal_user, role, menu_factory):
        permission = menu_factory("routes:SystemCodeGen", path="api/xadmin/plugins/routes$", method="GET")
        role.menu.add(permission)
        get_runtime_route_registry().register(
            r"^/api/xadmin-ext/acme/public$",
            lambda request: None,
            methods=("GET",),
            package_id="acme",
            name="public",
            metadata={"public": True, "requires_auth": False},
        )
        get_runtime_route_registry().register(
            r"^/api/xadmin-ext/acme/secret$",
            lambda request: None,
            methods=("POST",),
            package_id="acme",
            name="secret",
            metadata={"permission": "view:SystemCodeGen", "requires_auth": True},
        )
        api_client.force_authenticate(user=normal_user)

        response = api_client.get(f"{BASE}/routes")

        assert response.status_code == 200
        assert response.data["code"] == 1000
        routes = response.data["data"]["routes"]
        assert [item["name"] for item in routes] == ["public", "secret"]
        assert routes[0]["public"] is True
        assert routes[0]["requires_auth"] is False
        assert routes[0]["permission"] == ""
        assert routes[1]["public"] is False
        assert routes[1]["requires_auth"] is True
        assert routes[1]["permission"] == "view:SystemCodeGen"
        assert routes[1]["methods"] == ["POST"]

    def test_superuser_sees_empty_routes_when_none_registered(self, auth_client):
        response = auth_client.get(f"{BASE}/routes")

        assert response.status_code == 200
        assert response.data["code"] == 1000
        assert response.data["data"] == {"routes": []}
