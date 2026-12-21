# -*- coding: utf-8 -*-
"""运行时插件托管 HTTP 管理端点（``/api/xadmin/plugins``）守护测试。

覆盖：鉴权（未登录 401 / 无权限点 403 / 授权后 200）、列表 / 健康 / 详情、
启停与热重载、上传安装 / 冲突 / 强制覆盖 / 升级、缺文件 / 超限 / 坏归档、
上传辅助清理与模块裁剪；全程使用临时 runtime root 与临时归档，不碰真实目录。
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from devtools.services.plugin_runtime_host import reset_runtime_host
from devtools.views.plugin_runtime_upload import (
    DEFAULT_UPLOAD_MAX_BYTES,
    UPLOAD_MAX_BYTES_ENV,
    UploadRejected,
    save_uploaded_archive,
    upload_max_bytes,
)
from tests.unit.devtools._plugin_runtime_helpers import (
    build_plugin_archive,
    clean_runtime_globals,  # noqa: F401 自动清理插件进程级单例
    plugin_source,
    write_plugin,
)

pytestmark = pytest.mark.django_db

BASE = "/api/xadmin/plugins"


@pytest.fixture(autouse=True)
def runtime_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """隔离运行时根：每次用例指向独立临时目录并重置进程级宿主。"""

    root = tmp_path / "runtime"
    monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(root))
    reset_runtime_host()
    yield root
    reset_runtime_host()


def _archive(tmp_path: Path, package_id: str, *, version: str = "1.0.0", value: str = "v1") -> Path:
    staging = tmp_path / f"staging-{package_id}-{version}-{value}"
    plugin_dir = write_plugin(staging, package_id, version=version, source=plugin_source(value))
    return build_plugin_archive(plugin_dir, tmp_path / "archives" / f"{package_id}-{version}-{value}.xadminpkg")


def _upload(data: bytes, name: str = "acme.xadminpkg") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, data, content_type="application/zip")


class TestAuth:
    def test_unauthenticated_requests_return_401(self, api_client):
        response = api_client.get(BASE)
        assert response.status_code == 401
        assert response.data["code"] == 401

        upload = api_client.post(f"{BASE}/install", {"file": _upload(b"x")}, format="multipart")
        assert upload.status_code == 401

    def test_user_without_permission_point_gets_403(self, api_client, normal_user):
        api_client.force_authenticate(user=normal_user)
        response = api_client.get(BASE)
        assert response.status_code == 403
        assert response.data["code"] == 403

    def test_granted_permission_point_allows_list(self, api_client, normal_user, role, menu_factory):
        permission = menu_factory("list:SystemPlugin", path="api/xadmin/plugins$", method="GET")
        role.menu.add(permission)
        api_client.force_authenticate(user=normal_user)

        response = api_client.get(BASE)

        assert response.status_code == 200
        assert response.data["code"] == 1000
        assert response.data["data"]["plugins"] == []

    def test_granted_action_point_requires_matching_method(self, api_client, normal_user, role, menu_factory):
        permission = menu_factory("list:SystemPlugin", path="api/xadmin/plugins$", method="GET")
        role.menu.add(permission)
        api_client.force_authenticate(user=normal_user)

        response = api_client.post(f"{BASE}/missing/enable")

        assert response.status_code == 403

    def test_granted_detail_permission_allows_retrieve(
        self, api_client, normal_user, role, menu_factory, runtime_dir: Path
    ):
        write_plugin(runtime_dir, "acme_api", source=plugin_source("v1"))
        permission = menu_factory(
            "retrieve:SystemPlugin",
            path="api/xadmin/plugins/(?P<pk>[^/.]+)$",
            method="GET",
        )
        role.menu.add(permission)
        api_client.force_authenticate(user=normal_user)

        response = api_client.get(f"{BASE}/acme_api")

        assert response.status_code == 200
        assert response.data["data"]["id"] == "acme_api"

    def test_granted_action_permission_reaches_host(self, api_client, normal_user, role, menu_factory):
        permission = menu_factory(
            "enable:SystemPlugin",
            path="api/xadmin/plugins/(?P<pk>[^/.]+)/enable$",
            method="POST",
        )
        role.menu.add(permission)
        api_client.force_authenticate(user=normal_user)

        response = api_client.post(f"{BASE}/ghost/enable")

        assert response.status_code == 404
        assert response.data["data"]["problems"][0]["code"] == "XADM-PKG-301"


class TestQueryEndpoints:
    def test_list_returns_plugins_order_and_problems(self, auth_client, runtime_dir: Path):
        write_plugin(runtime_dir, "acme_api", version="1.2.0", source=plugin_source("v1"))
        broken = runtime_dir / "broken"
        broken.mkdir()
        (broken / "xadmin.json").write_text("{not json", encoding="utf-8")

        response = auth_client.get(BASE)

        assert response.status_code == 200
        assert response.data["code"] == 1000
        payload = response.data["data"]
        assert Path(payload["dir"]).resolve() == runtime_dir.resolve()
        assert payload["order"] == ["acme_api"]
        by_id = {item["id"]: item for item in payload["plugins"]}
        assert by_id["acme_api"]["version"] == "1.2.0"
        assert by_id["acme_api"]["state"] == "discovered"
        assert by_id["acme_api"]["enabled"] is False
        assert by_id["broken"]["state"] == "invalid"
        assert any(problem["code"] == "XADM-PKG-101" for problem in payload["problems"])

    def test_health_reports_counts(self, auth_client, runtime_dir: Path):
        write_plugin(runtime_dir, "acme_api", source=plugin_source("v1"))

        response = auth_client.get(f"{BASE}/health")

        assert response.status_code == 200
        payload = response.data["data"]
        assert payload["ok"] is True
        assert payload["watching"] is False
        assert payload["counts"] == {"total": 1, "available": 1, "enabled": 0, "errors": 0}
        assert payload["order"] == ["acme_api"]

    def test_detail_and_unknown_plugin(self, auth_client, runtime_dir: Path):
        write_plugin(runtime_dir, "acme_api", version="1.0.0", source=plugin_source("v1"))

        response = auth_client.get(f"{BASE}/acme_api")
        assert response.status_code == 200
        payload = response.data["data"]
        assert payload["ok"] is True
        assert payload["id"] == "acme_api"
        assert payload["version"] == "1.0.0"
        assert payload["state"] == "discovered"
        assert payload["extensions"] == []

        missing = auth_client.get(f"{BASE}/ghost")
        assert missing.status_code == 404
        assert missing.data["code"] == 1001
        assert missing.data["data"]["problems"][0]["code"] == "XADM-PKG-301"


class TestLifecycleEndpoints:
    def test_enable_reload_disable_flow(self, auth_client, runtime_dir: Path):
        write_plugin(runtime_dir, "acme_api", source=plugin_source("v1"))

        enabled = auth_client.post(f"{BASE}/acme_api/enable")
        assert enabled.status_code == 200
        assert enabled.data["data"]["ok"] is True
        assert enabled.data["data"]["action"] == "enable"
        assert enabled.data["data"]["plugin"]["enabled"] is True

        detail = auth_client.get(f"{BASE}/acme_api")
        assert detail.data["data"]["state"] == "enabled"

        reloaded = auth_client.post(f"{BASE}/acme_api/reload")
        assert reloaded.status_code == 200
        assert reloaded.data["data"]["action"] == "reload"
        assert reloaded.data["data"]["plugin"]["enabled"] is True

        disabled = auth_client.post(f"{BASE}/acme_api/disable")
        assert disabled.status_code == 200
        assert disabled.data["data"]["action"] == "disable"
        assert disabled.data["data"]["plugin"]["enabled"] is False

    def test_lifecycle_unknown_plugin_returns_404(self, auth_client):
        for action in ("enable", "disable", "reload", "rollback"):
            response = auth_client.post(f"{BASE}/ghost/{action}")
            assert response.status_code == 404, action
            assert response.data["data"]["problems"][0]["code"] == "XADM-PKG-301"


class TestArchiveEndpoints:
    def test_install_enable_conflict_force_and_upgrade(self, auth_client, tmp_path: Path):
        v1 = _archive(tmp_path, "acme_api", version="0.1.0", value="v1")
        installed = auth_client.post(
            f"{BASE}/install",
            {"file": _upload(v1.read_bytes()), "enable": "true"},
            format="multipart",
        )
        assert installed.status_code == 200, installed.data
        assert installed.data["data"]["ok"] is True
        assert installed.data["data"]["package_id"] == "acme_api"
        assert installed.data["data"]["version"] == "0.1.0"
        assert installed.data["data"]["enabled"] is True

        detail = auth_client.get(f"{BASE}/acme_api")
        assert detail.data["data"]["state"] == "enabled"
        assert detail.data["data"]["version"] == "0.1.0"

        conflict = auth_client.post(
            f"{BASE}/install",
            {"file": _upload(v1.read_bytes())},
            format="multipart",
        )
        assert conflict.status_code == 409
        assert conflict.data["code"] == 1001
        assert conflict.data["data"]["problems"][0]["code"] == "XADM-PKG-409"

        forced = auth_client.post(
            f"{BASE}/install",
            {"file": _upload(v1.read_bytes()), "force": "true"},
            format="multipart",
        )
        assert forced.status_code == 200, forced.data

        v2 = _archive(tmp_path, "acme_api", version="0.2.0", value="v2")
        upgraded = auth_client.post(
            f"{BASE}/upgrade",
            {"file": _upload(v2.read_bytes())},
            format="multipart",
        )
        assert upgraded.status_code == 200, upgraded.data
        assert upgraded.data["data"]["action"] == "upgrade"
        assert upgraded.data["data"]["version"] == "0.2.0"
        assert upgraded.data["data"]["enabled"] is True

        detail = auth_client.get(f"{BASE}/acme_api")
        assert detail.data["data"]["version"] == "0.2.0"
        assert detail.data["data"]["state"] == "enabled"

        rolled = auth_client.post(f"{BASE}/acme_api/rollback")
        assert rolled.status_code == 200, rolled.data
        assert rolled.data["data"]["action"] == "rollback"
        assert rolled.data["data"]["plugin"]["version"] == "0.1.0"
        assert rolled.data["data"]["plugin"]["enabled"] is True

        detail = auth_client.get(f"{BASE}/acme_api")
        assert detail.data["data"]["version"] == "0.1.0"
        assert detail.data["data"]["state"] == "enabled"

    def test_rollback_without_history_returns_409(self, auth_client, runtime_dir: Path):
        write_plugin(runtime_dir, "acme_api", version="1.0.0", source=plugin_source("v1"))

        response = auth_client.post(f"{BASE}/acme_api/rollback")

        assert response.status_code == 409
        assert response.data["code"] == 1001
        assert response.data["data"]["problems"][0]["code"] == "XADM-PKG-409"

    def test_remove_requires_confirm_and_deletes_plugin(self, auth_client, runtime_dir: Path):
        write_plugin(runtime_dir, "acme_api", version="1.0.0", source=plugin_source("v1"))

        rejected = auth_client.post(f"{BASE}/acme_api/remove", {}, format="json")
        assert rejected.status_code == 409
        assert rejected.data["code"] == 1001
        assert rejected.data["data"]["problems"][0]["code"] == "XADM-PKG-407"
        assert (runtime_dir / "acme_api").is_dir()

        removed = auth_client.post(f"{BASE}/acme_api/remove", {"confirm": "acme_api"}, format="json")
        assert removed.status_code == 200, removed.data
        payload = removed.data["data"]
        assert payload["ok"] is True
        assert payload["action"] == "remove"
        assert payload["package_id"] == "acme_api"
        assert not (runtime_dir / "acme_api").exists()

    def test_install_missing_file_rejected(self, auth_client):
        response = auth_client.post(f"{BASE}/install", {}, format="multipart")

        assert response.status_code == 400
        assert response.data["code"] == 1001
        assert response.data["data"]["problems"][0]["code"] == "XADM-PKG-001"

    def test_install_empty_archive_rejected(self, auth_client):
        response = auth_client.post(f"{BASE}/install", {"file": _upload(b"")}, format="multipart")

        assert response.status_code == 400
        assert response.data["data"]["problems"][0]["code"] == "XADM-PKG-001"

    def test_install_oversize_upload_returns_413(self, auth_client, tmp_path: Path, monkeypatch):
        archive = _archive(tmp_path, "acme_api")
        monkeypatch.setenv(UPLOAD_MAX_BYTES_ENV, "16")

        response = auth_client.post(
            f"{BASE}/install",
            {"file": _upload(archive.read_bytes())},
            format="multipart",
        )

        assert response.status_code == 413
        assert response.data["code"] == 1001
        assert response.data["data"]["problems"][0]["code"] == "XADM-PKG-001"

    def test_install_bad_archive_rejected(self, auth_client):
        response = auth_client.post(
            f"{BASE}/install",
            {"file": _upload(b"not a zip archive")},
            format="multipart",
        )

        assert response.status_code == 400
        assert response.data["data"]["problems"][0]["code"] == "XADM-PKG-401"

    def test_upgrade_bad_archive_rejected(self, auth_client):
        response = auth_client.post(
            f"{BASE}/upgrade",
            {"file": _upload(b"not a zip archive")},
            format="multipart",
        )

        assert response.status_code == 400
        assert response.data["data"]["problems"][0]["code"] == "XADM-PKG-401"

    def test_install_cleans_up_upload_temp_directory(self, auth_client, tmp_path: Path, monkeypatch):
        upload_root = tmp_path / "uploads"
        upload_root.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(upload_root))
        archive = _archive(tmp_path, "acme_api")

        response = auth_client.post(
            f"{BASE}/install",
            {"file": _upload(archive.read_bytes())},
            format="multipart",
        )

        assert response.status_code == 200, response.data
        assert list(upload_root.iterdir()) == []


class TestUploadHelper:
    def test_oversize_upload_leaves_no_partial_file(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv(UPLOAD_MAX_BYTES_ENV, "8")

        with pytest.raises(UploadRejected) as exc_info:
            save_uploaded_archive(_upload(b"0123456789"), tmp_path)

        assert exc_info.value.status == 413
        assert not (tmp_path / "archive.xadminpkg").exists()

    def test_invalid_env_falls_back_to_default(self, monkeypatch):
        monkeypatch.setenv(UPLOAD_MAX_BYTES_ENV, "not-a-number")
        assert upload_max_bytes() == DEFAULT_UPLOAD_MAX_BYTES


class TestModuleTrim:
    def test_plugin_runtime_module_declares_runtime_routes(self, module_config):
        from common.core.modules import match_disabled_module, module_index

        module_config()
        spec = module_index()["plugin_runtime"]
        assert "^/api/xadmin/plugins" in spec.routes
        assert "^/api/xadmin/plugins" not in module_index()["devtools"].routes

        module_config(disable=["plugin_market", "plugin_runtime"])
        assert match_disabled_module("/api/xadmin/plugins") == "plugin_runtime"
        assert match_disabled_module("/api/xadmin/plugins/health") == "plugin_runtime"
        response = Client().get(BASE)
        assert response.status_code == 404
        assert response.json()["code"] == 1001
        assert response.json()["module"] == "plugin_runtime"


def test_http_lifecycle_operation_audits_request_user(auth_client, superuser, runtime_dir: Path):
    from audit.models import OperationLog
    from devtools.models import PackageLifecycleEvent

    write_plugin(runtime_dir, "acme_api", source=plugin_source("v1"))
    response = auth_client.post(f"{BASE}/acme_api/enable")
    assert response.status_code == 200, response.data
    log = OperationLog.objects.filter(module="plugin:lifecycle", object_pk="acme_api").latest("created_time")
    assert log.creator_id == superuser.pk
    assert "enable" in str(log.changes)
    lifecycle_logs = [
        item
        for item in OperationLog.objects.filter(module="plugin:lifecycle", object_pk="acme_api")
        if "lifecycle" in str(item.changes)
    ]
    assert lifecycle_logs and any(str(superuser.username) in str(item.changes) for item in lifecycle_logs)
    event = PackageLifecycleEvent.objects.filter(package_id="acme_api", action="enable").first()
    assert event is not None and event.actor == str(superuser.username)
