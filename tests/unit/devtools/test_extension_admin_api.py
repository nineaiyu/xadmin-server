# -*- coding: utf-8 -*-
"""runtime 扩展托管 HTTP 管理端点（``/api/xadmin/extensions-admin``）守护测试.

覆盖：鉴权（未登录 401 / 无权限点 403 / 授权后 200）、列表、zip 上传安装
（版本化布局 / 根布局 / 冲突与强制覆盖 / 哈希与签名失败 / 路径穿越与非法归档 /
超限 / 临时目录清理）、移除（指定版本 / 全部 / 不存在 404）与模块裁剪。
"""

from __future__ import annotations

import hashlib
import json
import stat
import tempfile
import zipfile
from pathlib import Path
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from devtools.services.extensions_store import EXTENSION_MANIFEST_FILENAME
from devtools.views.plugin_runtime_upload import UPLOAD_MAX_BYTES_ENV

pytestmark = pytest.mark.django_db

BASE = "/api/xadmin/extensions-admin"
DEFAULT_ASSETS: dict[str, bytes] = {
    "entry.js": b"export default {};",
    "style.css": b".acme { color: red; }",
    "locales/zh-CN.json": b'{"acmeDemo": {}}',
}


@pytest.fixture(autouse=True)
def extension_base(tmp_path: Path, settings: Any) -> Path:
    """隔离扩展根目录：``settings.BASE_DIR`` 指向临时目录（信任库为空、策略按测试环境）。"""

    settings.BASE_DIR = str(tmp_path)
    return tmp_path


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_built(
    base: Path,
    *,
    extension_id: str = "acme-demo",
    version: str = "1.0.0",
    assets: dict[str, bytes] | None = None,
    manifest_overrides: dict[str, Any] | None = None,
    files_override: dict[str, Any] | None = None,
) -> Path:
    version_dir = base / extension_id / version
    version_dir.mkdir(parents=True, exist_ok=True)
    contents = dict(assets if assets is not None else DEFAULT_ASSETS)
    for relative, content in contents.items():
        target = version_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    files_map = files_override if files_override is not None else {rel: _sha256(data) for rel, data in contents.items()}
    manifest: dict[str, Any] = {
        "schemaVersion": 1,
        "id": extension_id,
        "name": "Acme Demo",
        "version": version,
        "entry": "entry.js",
        "styles": ["style.css"],
        "locales": {"zh-CN": "locales/zh-CN.json"},
        "files": files_map,
    }
    if manifest_overrides:
        manifest.update(manifest_overrides)
    (version_dir / EXTENSION_MANIFEST_FILENAME).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return version_dir


def _zip_dir(built_dir: Path, output: Path, *, prefix: str = "", extra: dict[str, bytes] | None = None) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(built_dir.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(built_dir).as_posix()
            archive.writestr(f"{prefix}{relative}", path.read_bytes())
        for name, data in (extra or {}).items():
            archive.writestr(name, data)
    return output


def _archive(
    tmp_path: Path,
    extension_id: str = "acme-demo",
    *,
    version: str = "1.0.0",
    value: str = "v1",
    prefix_layout: bool = True,
    extra: dict[str, bytes] | None = None,
) -> Path:
    staging = tmp_path / f"build-{extension_id}-{version}-{value}"
    assets = {**DEFAULT_ASSETS, "entry.js": f"export default {value!r};".encode()}
    built = _write_built(staging, extension_id=extension_id, version=version, assets=assets)
    prefix = f"{extension_id}/{version}/" if prefix_layout else ""
    return _zip_dir(built, tmp_path / "archives" / f"{extension_id}-{version}-{value}.zip", prefix=prefix, extra=extra)


def _upload(data: bytes, name: str = "acme-demo-1.0.0.zip") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, data, content_type="application/zip")


class TestAuth:
    def test_unauthenticated_requests_return_401(self, api_client):
        response = api_client.get(BASE)
        assert response.status_code == 401
        assert response.data["code"] == 401

        upload = api_client.post(f"{BASE}/install", {"file": _upload(b"x")}, format="multipart")
        assert upload.status_code == 401

        remove = api_client.post(f"{BASE}/remove", {"id": "acme-demo"}, format="json")
        assert remove.status_code == 401

    def test_user_without_permission_point_gets_403(self, api_client, normal_user):
        api_client.force_authenticate(user=normal_user)
        response = api_client.get(BASE)
        assert response.status_code == 403
        assert response.data["code"] == 403

    def test_granted_list_permission_allows_list(self, api_client, normal_user, role, menu_factory):
        permission = menu_factory("list:ExtensionAdmin", path="api/xadmin/extensions-admin$", method="GET")
        role.menu.add(permission)
        api_client.force_authenticate(user=normal_user)

        response = api_client.get(BASE)

        assert response.status_code == 200
        assert response.data["code"] == 1000
        assert response.data["data"]["extensions"] == []

    def test_granted_list_permission_rejects_install(self, api_client, normal_user, role, menu_factory):
        permission = menu_factory("list:ExtensionAdmin", path="api/xadmin/extensions-admin$", method="GET")
        role.menu.add(permission)
        api_client.force_authenticate(user=normal_user)

        response = api_client.post(f"{BASE}/install", {}, format="multipart")

        assert response.status_code == 403

    def test_granted_install_permission_reaches_endpoint(self, api_client, normal_user, role, menu_factory):
        permission = menu_factory("install:ExtensionAdmin", path="api/xadmin/extensions-admin/install$", method="POST")
        role.menu.add(permission)
        api_client.force_authenticate(user=normal_user)

        response = api_client.post(f"{BASE}/install", {}, format="multipart")

        assert response.status_code == 400
        assert response.data["data"]["problems"][0]["code"] == "XADM-PKG-001"

    def test_granted_remove_permission_reaches_endpoint(self, api_client, normal_user, role, menu_factory):
        permission = menu_factory("remove:ExtensionAdmin", path="api/xadmin/extensions-admin/remove$", method="POST")
        role.menu.add(permission)
        api_client.force_authenticate(user=normal_user)

        response = api_client.post(f"{BASE}/remove", {"id": "ghost"}, format="json")

        assert response.status_code == 404
        assert response.data["data"]["problems"][0]["code"] == "XADM-PKG-301"


class TestQueryAndInstall:
    def test_install_versioned_layout_and_list(self, auth_client, extension_base: Path, tmp_path: Path):
        archive = _archive(tmp_path, "acme-demo", version="1.0.0")

        response = auth_client.post(f"{BASE}/install", {"file": _upload(archive.read_bytes())}, format="multipart")

        assert response.status_code == 200, response.data
        payload = response.data["data"]
        assert payload["ok"] is True
        assert payload["action"] == "install"
        assert payload["id"] == "acme-demo"
        assert payload["version"] == "1.0.0"
        assert payload["path"] == str(extension_base / "extensions" / "acme-demo" / "1.0.0")
        assert (extension_base / "extensions" / "acme-demo" / "1.0.0" / "entry.js").is_file()

        listed = auth_client.get(BASE)
        assert listed.status_code == 200
        data = listed.data["data"]
        assert data["ok"] is True
        assert data["count"] == 1
        entry = data["extensions"][0]
        assert entry["id"] == "acme-demo"
        assert entry["version"] == "1.0.0"
        assert entry["layout"] == "versioned"
        assert entry["signed"] is False
        # 无有效可信公钥的开发模式：未签名清单视为可信（trust 仍为 unsigned）
        assert entry["trust"] == "unsigned"
        assert entry["trusted"] is True

    def test_install_root_layout_archive(self, auth_client, extension_base: Path, tmp_path: Path):
        archive = _archive(tmp_path, "beta-ext", version="2.1.0", prefix_layout=False)

        response = auth_client.post(f"{BASE}/install", {"file": _upload(archive.read_bytes())}, format="multipart")

        assert response.status_code == 200, response.data
        assert (extension_base / "extensions" / "beta-ext" / "2.1.0" / "entry.js").is_file()

    def test_install_same_version_conflict_and_force(self, auth_client, extension_base: Path, tmp_path: Path):
        v1 = _archive(tmp_path, "acme-demo", version="1.0.0", value="v1")
        first = auth_client.post(f"{BASE}/install", {"file": _upload(v1.read_bytes())}, format="multipart")
        assert first.status_code == 200, first.data

        v2 = _archive(tmp_path, "acme-demo", version="1.0.0", value="v2")
        conflict = auth_client.post(f"{BASE}/install", {"file": _upload(v2.read_bytes())}, format="multipart")
        assert conflict.status_code == 409
        assert conflict.data["code"] == 1001
        assert conflict.data["data"]["problems"][0]["code"] == "XADM-PKG-409"
        installed = extension_base / "extensions" / "acme-demo" / "1.0.0" / "entry.js"
        assert installed.read_bytes() == b"export default 'v1';"

        forced = auth_client.post(
            f"{BASE}/install",
            {"file": _upload(v2.read_bytes()), "force": "true"},
            format="multipart",
        )
        assert forced.status_code == 200, forced.data
        assert installed.read_bytes() == b"export default 'v2';"

    def test_install_tampered_file_fails_checksum_402(self, auth_client, tmp_path: Path):
        staging = tmp_path / "build-tampered"
        files_override = {rel: _sha256(data) for rel, data in DEFAULT_ASSETS.items()}
        files_override["entry.js"] = "0" * 64
        built = _write_built(staging, files_override=files_override)
        archive = _zip_dir(built, tmp_path / "archives" / "tampered.zip", prefix="acme-demo/1.0.0/")

        response = auth_client.post(f"{BASE}/install", {"file": _upload(archive.read_bytes())}, format="multipart")

        assert response.status_code == 400
        assert any(problem["code"] == "XADM-PKG-402" for problem in response.data["data"]["problems"])

    def test_install_unsigned_signed_only_fails_403(
        self, auth_client, extension_base: Path, tmp_path: Path, monkeypatch
    ):
        monkeypatch.setenv("XADMIN_PACKAGE_SIGNATURE_POLICY", "signed-only")
        archive = _archive(tmp_path, "acme-demo", version="1.0.0")

        response = auth_client.post(f"{BASE}/install", {"file": _upload(archive.read_bytes())}, format="multipart")

        assert response.status_code == 400
        assert response.data["data"]["problems"][0]["code"] == "XADM-PKG-403"
        assert not (extension_base / "extensions" / "acme-demo").exists()

    def test_install_traversal_archive_rejected(self, auth_client, extension_base: Path, tmp_path: Path):
        archive = _archive(tmp_path, "acme-demo", version="1.0.0", extra={"../evil.txt": b"evil"})

        response = auth_client.post(f"{BASE}/install", {"file": _upload(archive.read_bytes())}, format="multipart")

        assert response.status_code == 400
        assert response.data["data"]["problems"][0]["code"] == "XADM-PKG-401"
        assert not (extension_base / "evil.txt").exists()

    def test_install_absolute_and_symlink_entries_rejected(self, auth_client, tmp_path: Path):
        absolute = _archive(tmp_path, "acme-demo", version="1.0.0", extra={"/etc/evil.txt": b"evil"})
        response = auth_client.post(f"{BASE}/install", {"file": _upload(absolute.read_bytes())}, format="multipart")
        assert response.status_code == 400
        assert response.data["data"]["problems"][0]["code"] == "XADM-PKG-401"

        symlink_zip = tmp_path / "archives" / "symlink.zip"
        symlink_zip.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(symlink_zip, "w") as archive:
            info = zipfile.ZipInfo("acme-demo/1.0.0/link.js")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "/etc/passwd")
        response = auth_client.post(f"{BASE}/install", {"file": _upload(symlink_zip.read_bytes())}, format="multipart")
        assert response.status_code == 400
        assert response.data["data"]["problems"][0]["code"] == "XADM-PKG-401"

    def test_install_invalid_and_manifest_missing_archives_rejected(self, auth_client, tmp_path: Path):
        bad = auth_client.post(f"{BASE}/install", {"file": _upload(b"not a zip")}, format="multipart")
        assert bad.status_code == 400
        assert bad.data["data"]["problems"][0]["code"] == "XADM-PKG-401"

        empty_zip = tmp_path / "archives" / "empty.zip"
        empty_zip.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(empty_zip, "w") as archive:
            archive.writestr("acme-demo/1.0.0/entry.js", b"export default {};")
        missing = auth_client.post(f"{BASE}/install", {"file": _upload(empty_zip.read_bytes())}, format="multipart")
        assert missing.status_code == 400
        assert missing.data["data"]["problems"][0]["code"] == "XADM-PKG-401"

    def test_install_missing_empty_and_oversize_upload(self, auth_client, tmp_path: Path, monkeypatch):
        missing = auth_client.post(f"{BASE}/install", {}, format="multipart")
        assert missing.status_code == 400
        assert missing.data["data"]["problems"][0]["code"] == "XADM-PKG-001"

        empty = auth_client.post(f"{BASE}/install", {"file": _upload(b"")}, format="multipart")
        assert empty.status_code == 400
        assert empty.data["data"]["problems"][0]["code"] == "XADM-PKG-001"

        archive = _archive(tmp_path, "acme-demo", version="1.0.0")
        monkeypatch.setenv(UPLOAD_MAX_BYTES_ENV, "16")
        oversize = auth_client.post(f"{BASE}/install", {"file": _upload(archive.read_bytes())}, format="multipart")
        assert oversize.status_code == 413
        assert oversize.data["code"] == 1001
        assert oversize.data["data"]["problems"][0]["code"] == "XADM-PKG-001"

    def test_install_cleans_up_upload_temp_directory(self, auth_client, tmp_path: Path, monkeypatch):
        upload_root = tmp_path / "uploads"
        upload_root.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(upload_root))
        archive = _archive(tmp_path, "acme-demo", version="1.0.0")

        response = auth_client.post(f"{BASE}/install", {"file": _upload(archive.read_bytes())}, format="multipart")

        assert response.status_code == 200, response.data
        assert list(upload_root.iterdir()) == []


class TestRemove:
    def _install(self, auth_client, tmp_path: Path, version: str) -> None:
        archive = _archive(tmp_path, "acme-demo", version=version, value=f"v-{version}")
        response = auth_client.post(f"{BASE}/install", {"file": _upload(archive.read_bytes())}, format="multipart")
        assert response.status_code == 200, response.data

    def test_remove_specific_version_then_all(self, auth_client, extension_base: Path, tmp_path: Path):
        self._install(auth_client, tmp_path, "1.0.0")
        self._install(auth_client, tmp_path, "2.0.0")

        removed = auth_client.post(f"{BASE}/remove", {"id": "acme-demo", "version": "1.0.0"}, format="json")
        assert removed.status_code == 200, removed.data
        payload = removed.data["data"]
        assert payload["ok"] is True
        assert payload["version"] == "1.0.0"
        assert payload["removed"] == [str(extension_base / "extensions" / "acme-demo" / "1.0.0")]
        assert not (extension_base / "extensions" / "acme-demo" / "1.0.0").exists()
        assert (extension_base / "extensions" / "acme-demo" / "2.0.0").is_dir()

        removed_all = auth_client.post(f"{BASE}/remove", {"id": "acme-demo"}, format="json")
        assert removed_all.status_code == 200, removed_all.data
        assert removed_all.data["data"]["removed"] == [str(extension_base / "extensions" / "acme-demo")]
        assert not (extension_base / "extensions" / "acme-demo").exists()

    def test_remove_missing_and_invalid_id(self, auth_client, extension_base: Path):
        missing = auth_client.post(f"{BASE}/remove", {"id": "ghost"}, format="json")
        assert missing.status_code == 404
        assert missing.data["code"] == 1001
        assert missing.data["data"]["problems"][0]["code"] == "XADM-PKG-301"

        invalid = auth_client.post(f"{BASE}/remove", {"id": "../evil"}, format="json")
        assert invalid.status_code == 400
        assert invalid.data["data"]["problems"][0]["code"] == "XADM-PKG-401"


class TestModuleTrim:
    def test_devtools_module_declares_extension_admin_route(self, module_config):
        from common.core.modules import match_disabled_module, module_index

        module_config()
        spec = module_index()["devtools"]
        assert "^/api/xadmin/extensions-admin" in spec.routes

        module_config(disable=["devtools"])
        assert match_disabled_module("/api/xadmin/extensions-admin") == "devtools"
        response = Client().get(BASE)
        assert response.status_code == 404
        assert response.json()["code"] == 1001
        assert response.json()["module"] == "devtools"
