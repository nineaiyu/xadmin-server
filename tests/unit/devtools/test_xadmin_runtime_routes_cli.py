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
        assert result.payload["perspective"] == "current-cli-process"
        assert "当前 CLI 进程视角" in result.payload["note"]
        assert "/api/xadmin/plugins/routes" in result.payload["note"]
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
        assert "当前 CLI 进程视角" in text
        assert "/api/xadmin/plugins/routes" in text
        assert "PATTERN" in text and "权限点" in text
        assert "view:SystemCodeGen" in text
        assert "/api/xadmin-ext/acme/public" in text

    def test_empty_registry_text_hint(self):
        result = run_runtime_routes({})

        assert result.exit_code == 0
        assert result.payload["ok"] is True
        assert result.payload["routes"] == []
        assert result.payload["perspective"] == "current-cli-process"
        assert "当前 CLI 进程视角" in result.payload["note"]
        assert any("未登记任何 runtime 路由" in line for line in result.lines)
        assert any("GET /api/xadmin/plugins/routes" in line for line in result.lines)


class _RemoteResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def getcode(self):
        return self.status

    def read(self):
        return self._body


class TestRuntimeRoutesRemote:
    def test_url_json_success_unwraps_envelope_and_sends_pat(self, monkeypatch):
        import json
        import urllib.request

        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["request"] = request
            captured["timeout"] = timeout
            body = json.dumps(
                {
                    "code": 1000,
                    "detail": "ok",
                    "data": {
                        "routes": [
                            {
                                "pattern": r"^/api/xadmin-ext/acme/x$",
                                "methods": ["GET"],
                                "package_id": "acme",
                                "name": "x",
                                "requires_auth": True,
                                "public": False,
                                "permission": "",
                            }
                        ]
                    },
                }
            ).encode()
            return _RemoteResponse(body)

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        result = run_runtime_routes({"url": "http://127.0.0.1:8896/", "token": "pat-token", "json_output": True})

        assert result.exit_code == 0
        assert result.lines == []
        request = captured["request"]
        assert request.full_url == "http://127.0.0.1:8896/api/xadmin/plugins/routes"
        assert request.get_header("Authorization") == "Pat pat-token"
        assert captured["timeout"] == 10.0
        payload = result.payload
        assert payload["ok"] is True
        assert payload["perspective"] == "server"
        assert payload["source_url"] == "http://127.0.0.1:8896"
        assert payload["endpoint"] == "/api/xadmin/plugins/routes"
        assert "运行中服务视角" in payload["note"]
        assert payload["routes"][0]["name"] == "x"

    def test_url_human_uses_env_token_and_renders_table(self, monkeypatch):
        import json
        import urllib.request

        captured = {}
        monkeypatch.setenv("XADMIN_API_TOKEN", "env-pat")

        def fake_urlopen(request, timeout=None):
            captured["request"] = request
            body = json.dumps({"code": 1000, "data": {"routes": []}}).encode()
            return _RemoteResponse(body)

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        result = run_runtime_routes({"url": "http://127.0.0.1:8896"})

        assert result.exit_code == 0
        assert captured["request"].get_header("Authorization") == "Pat env-pat"
        text = "\n".join(result.lines)
        assert "[xadmin runtime routes] 共 0 条（远端：http://127.0.0.1:8896/api/xadmin/plugins/routes）" in text
        assert "远端服务未登记任何 runtime 路由" in text

    def test_url_401_returns_439_with_clear_message(self, monkeypatch):
        import io
        import urllib.error
        import urllib.request

        def fake_urlopen(request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url,
                401,
                "Unauthorized",
                hdrs=None,
                fp=io.BytesIO(b'{"detail":"Authentication credentials were not provided."}'),
            )

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        result = run_runtime_routes({"url": "http://127.0.0.1:8896", "json_output": True})

        assert result.exit_code == 1
        assert result.payload["ok"] is False
        assert result.payload["perspective"] == "server"
        assert result.payload["source_url"] == "http://127.0.0.1:8896"
        assert result.payload["endpoint"] == "/api/xadmin/plugins/routes"
        problem = result.payload["problems"][0]
        assert problem["code"] == "XADM-PKG-439"
        assert "HTTP 401" in problem["message"]
        assert "XADMIN_API_TOKEN" in problem["message"]
        assert any("XADM-PKG-439" in line for line in result.error_lines)

    def test_url_connection_refused_returns_439(self, monkeypatch):
        import urllib.error
        import urllib.request

        def fake_urlopen(request, timeout=None):
            raise urllib.error.URLError("connection refused")

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        result = run_runtime_routes({"url": "http://127.0.0.1:1"})

        assert result.exit_code == 1
        problem = result.payload["problems"][0]
        assert problem["code"] == "XADM-PKG-439"
        assert "无法连接远端服务" in problem["message"]
        assert result.lines == []

    def test_cli_parser_wires_url_and_token(self, monkeypatch):
        import io
        import json
        import urllib.request

        from django.core.management import call_command

        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["request"] = request
            return _RemoteResponse(json.dumps({"code": 1000, "data": {"routes": []}}).encode())

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        out, err = io.StringIO(), io.StringIO()
        code = 0
        try:
            call_command(
                "xadmin",
                "runtime",
                "routes",
                "--url",
                "http://127.0.0.1:8896",
                "--token",
                "cli-pat",
                "--json",
                stdout=out,
                stderr=err,
            )
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1

        assert code == 0, err.getvalue()
        assert captured["request"].get_header("Authorization") == "Pat cli-pat"
        payload = json.loads(out.getvalue())
        assert payload["perspective"] == "server"
        assert payload["source_url"] == "http://127.0.0.1:8896"
