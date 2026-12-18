# -*- coding: utf-8 -*-
"""``xadmin runtime routes`` 只读 CLI 动作单测（直接调用函数，无需 parser 接线）。"""

from __future__ import annotations

import pytest

from common.core.plugin.routes import get_runtime_route_registry, reset_runtime_routes
from devtools.services.xadmin_cli.runtime_routes import run_runtime_routes


@pytest.fixture(autouse=True)
def _clean_routes():
    reset_runtime_routes()
    yield
    reset_runtime_routes()


def _register_routes():
    registry = get_runtime_route_registry()
    registry.register(
        r"^/api/xadmin-ext/acme/public$",
        lambda request: None,
        methods=("GET",),
        package_id="acme",
        name="public",
        metadata={"public": True, "requires_auth": False},
    )
    registry.register(
        r"^/api/xadmin-ext/acme/secret$",
        lambda request: None,
        methods=("GET", "POST"),
        package_id="acme",
        name="secret",
        metadata={"permission": "view:SystemCodeGen", "requires_auth": True},
    )


class TestRuntimeRoutesCli:
    def test_json_output_returns_single_payload(self):
        _register_routes()

        result = run_runtime_routes({"json_output": True})

        assert result.exit_code == 0
        assert result.lines == []
        assert result.payload["ok"] is True
        routes = result.payload["routes"]
        assert [item["name"] for item in routes] == ["public", "secret"]
        assert routes[0]["public"] is True
        assert routes[0]["requires_auth"] is False
        assert routes[1]["permission"] == "view:SystemCodeGen"
        assert routes[1]["methods"] == ["GET", "POST"]

    def test_text_output_renders_table(self):
        _register_routes()

        result = run_runtime_routes({})

        assert result.exit_code == 0
        text = "\n".join(result.lines)
        assert "[xadmin runtime routes] 共 2 条" in text
        assert "PATTERN" in text and "权限点" in text
        assert "view:SystemCodeGen" in text
        assert "/api/xadmin-ext/acme/public" in text

    def test_empty_registry_text_hint(self):
        result = run_runtime_routes({})

        assert result.exit_code == 0
        assert result.payload == {"ok": True, "routes": []}
        assert any("未登记任何 runtime 路由" in line for line in result.lines)
