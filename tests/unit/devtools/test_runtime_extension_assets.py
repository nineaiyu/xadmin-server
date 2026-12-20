# -*- coding: utf-8 -*-
"""runtime 扩展资产托管端点（``GET/HEAD /api/xadmin/extensions/<id>/<version>/<path>``）守护。"""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from django.test import Client, RequestFactory
from django.urls import resolve

from devtools.views.extensions import runtime_extension_asset

MANIFEST_FILENAME = "xadmin.extension.json"
ASSET_CONTENTS: dict[str, bytes] = {
    "entry.js": b"export default {};",
    "style.css": b".acme { color: red; }",
    "locales/zh-CN.json": b'{"acmeDemo": {}}',
    "locales/en.json": b'{"acmeDemo": {}}',
    "data/config.yaml": b"key: value\n",
    "assets/raw.bin": b"\x00\x01",
    "README.txt": b"unlisted file",
    "secret.txt": b"top secret",
}
ALLOWED_PATH_CASES = [
    (MANIFEST_FILENAME, "application/json; charset=utf-8"),
    ("entry.js", "text/javascript; charset=utf-8"),
    ("style.css", "text/css; charset=utf-8"),
    ("locales/zh-CN.json", "application/json; charset=utf-8"),
    ("data/config.yaml", "application/yaml; charset=utf-8"),
    ("assets/raw.bin", "application/octet-stream"),
]


_DECLARED_ASSETS = (
    "entry.js",
    "style.css",
    "locales/zh-CN.json",
    "locales/en.json",
    "data/config.yaml",
    "assets/raw.bin",
)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _manifest(**overrides: Any) -> dict[str, Any]:
    manifest: dict[str, Any] = {
        "schemaVersion": 1,
        "id": "acme-demo",
        "name": "Acme Demo",
        "version": "1.0.0",
        "entry": "entry.js",
        "styles": ["style.css"],
        "locales": {"zh-CN": "locales/zh-CN.json", "en": "locales/en.json"},
        "files": {rel: _sha(ASSET_CONTENTS[rel]) for rel in _DECLARED_ASSETS},
    }
    manifest.update(overrides)
    return manifest


def _versioned_dir(base: Path, extension_id: str = "acme-demo", version: str = "1.0.0") -> Path:
    return base / "extensions" / extension_id / version


def _write_manifest(ext_dir: Path, manifest: dict[str, Any]) -> None:
    ext_dir.mkdir(parents=True, exist_ok=True)
    (ext_dir / MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")


def _write_asset_files(ext_dir: Path) -> None:
    for relative_path, content in ASSET_CONTENTS.items():
        target = ext_dir / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def _create_versioned_extension(base: Path, manifest: dict[str, Any] | None = None) -> Path:
    ext_dir = _versioned_dir(base)
    _write_manifest(ext_dir, manifest or _manifest())
    _write_asset_files(ext_dir)
    return ext_dir


def _request_asset(
    path: str,
    *,
    extension_id: str = "acme-demo",
    version: str = "1.0.0",
    method: str = "get",
    request_path: str | None = None,
) -> Any:
    factory = RequestFactory()
    url = request_path or f"/api/xadmin/extensions/{extension_id}/{version}/{path}"
    request = getattr(factory, method)(url)
    return runtime_extension_asset(request, extension_id=extension_id, version=version, path=path)


def _body(response: Any) -> bytes:
    if getattr(response, "streaming", False):
        return b"".join(response.streaming_content)
    return bytes(response.content)


@pytest.fixture
def extension_base(tmp_path: Path, settings: Any) -> Path:
    settings.BASE_DIR = str(tmp_path)
    _create_versioned_extension(tmp_path)
    return tmp_path


@pytest.mark.parametrize(("relative_path", "expected_content_type"), ALLOWED_PATH_CASES)
def test_versioned_asset_get_serves_allowed_paths_with_headers(
    extension_base: Path, relative_path: str, expected_content_type: str
):
    expected_body = (extension_base / "extensions" / "acme-demo" / "1.0.0" / relative_path).read_bytes()

    response = _request_asset(relative_path)

    assert response.status_code == 200
    assert response["Content-Type"] == expected_content_type
    assert response["Content-Length"] == str(len(expected_body))
    assert response["Cache-Control"] == "public, max-age=31536000, immutable"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert _body(response) == expected_body


def test_head_returns_empty_body_with_same_headers(extension_base: Path):
    get_response = _request_asset("entry.js", method="get")
    expected_body = _body(get_response)
    head_response = _request_asset("entry.js", method="head")

    assert head_response.status_code == 200
    assert _body(head_response) == b""
    assert head_response["Content-Type"] == get_response["Content-Type"]
    assert head_response["Content-Length"] == get_response["Content-Length"]
    assert head_response["Content-Length"] == str(len(expected_body))
    assert head_response["Cache-Control"] == "public, max-age=31536000, immutable"
    assert head_response["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize("relative_path", ["README.txt", "secret.txt", "locales/secret.txt", "unknown.js"])
def test_unlisted_files_return_404(extension_base: Path, relative_path: str):
    response = _request_asset(relative_path)

    assert response.status_code == 404


def test_declared_but_missing_file_returns_404(tmp_path: Path, settings: Any):
    settings.BASE_DIR = str(tmp_path)
    ext_dir = _versioned_dir(tmp_path)
    manifest = _manifest(
        entry="missing.js",
        styles=[],
        locales={"zh-CN": "locales/zh-CN.json"},
        files={**_manifest()["files"], "missing.js": "0" * 64},
    )
    _write_manifest(ext_dir, manifest)

    assert _request_asset("missing.js").status_code == 404
    assert _request_asset("locales/zh-CN.json").status_code == 404
    assert _request_asset(MANIFEST_FILENAME).status_code == 200


@pytest.mark.parametrize(
    "path",
    [
        "../secret.txt",
        "../../secret.txt",
        "locales/../secret.txt",
        "./entry.js",
        "/etc/passwd",
        "entry.js\x00.txt",
        "..\\secret.txt",
        "locales//zh-CN.json",
        "%2e%2e/secret.txt",
        "..%2fsecret.txt",
    ],
)
def test_traversal_paths_return_404(extension_base: Path, path: str):
    response = _request_asset(path)

    assert response.status_code == 404


def test_encoded_traversal_in_request_path_info_returns_404(extension_base: Path):
    response = _request_asset(
        "entry.js",
        request_path="/api/xadmin/extensions/acme-demo/1.0.0/..%2fentry.js",
    )

    assert response.status_code == 404


def test_symlink_outside_extension_root_returns_404(tmp_path: Path, settings: Any):
    base = tmp_path / "base"
    settings.BASE_DIR = str(base)
    ext_dir = _versioned_dir(base)
    ext_dir.mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside secret", encoding="utf-8")
    try:
        (ext_dir / "linked.txt").symlink_to(outside)
    except OSError:
        pytest.skip("当前文件系统不支持符号链接")
    entry_bytes = b"export default {};"
    manifest = _manifest(files={"entry.js": _sha(entry_bytes), "linked.txt": "0" * 64})
    _write_manifest(ext_dir, manifest)
    (ext_dir / "entry.js").write_bytes(entry_bytes)

    assert _request_asset("linked.txt").status_code == 404
    assert _request_asset("entry.js").status_code == 200


def test_manifest_id_or_version_mismatch_returns_404(tmp_path: Path, settings: Any):
    settings.BASE_DIR = str(tmp_path)
    ext_dir = _versioned_dir(tmp_path)
    _write_manifest(ext_dir, _manifest(version="2.0.0"))
    _write_asset_files(ext_dir)

    assert _request_asset("entry.js", version="1.0.0").status_code == 404

    other_dir = _versioned_dir(tmp_path, extension_id="beta")
    _write_manifest(other_dir, _manifest(extension_id="alpha"))
    _write_asset_files(other_dir)

    assert _request_asset("entry.js", extension_id="beta").status_code == 404


@pytest.mark.parametrize(
    ("extension_id", "version"),
    [
        ("unknown", "1.0.0"),
        ("acme-demo", "9.9.9"),
        ("Acme-Demo", "1.0.0"),
        ("../acme-demo", "1.0.0"),
        ("acme-demo", "1.0"),
        ("acme-demo", "v1.0.0"),
    ],
)
def test_unknown_or_invalid_id_version_returns_404(extension_base: Path, extension_id: str, version: str):
    response = _request_asset("entry.js", extension_id=extension_id, version=version)

    assert response.status_code == 404


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_non_get_head_methods_return_405_with_allow_header(extension_base: Path, method: str):
    response = _request_asset("entry.js", method=method)

    assert response.status_code == 405
    allow = response["Allow"]
    assert "GET" in allow
    assert "HEAD" in allow


def test_flat_layout_fallback_serves_matching_version(tmp_path: Path, settings: Any):
    settings.BASE_DIR = str(tmp_path)
    ext_dir = tmp_path / "extensions" / "acme-demo"
    _write_manifest(ext_dir, _manifest(version="1.0.0"))
    _write_asset_files(ext_dir)

    response = _request_asset("entry.js")

    assert response.status_code == 200
    assert _body(response) == ASSET_CONTENTS["entry.js"]
    assert _request_asset(MANIFEST_FILENAME).status_code == 200
    # 一级目录清单版本与 URL 不一致时不回退
    assert _request_asset("entry.js", version="2.0.0").status_code == 404


def test_asset_url_pattern_resolves_to_view():
    match = resolve("/api/xadmin/extensions/acme-demo/1.0.0/locales/zh-CN.json")

    assert match.func is runtime_extension_asset
    assert match.url_name == "xadmin-extensions-asset"
    assert match.kwargs == {
        "extension_id": "acme-demo",
        "version": "1.0.0",
        "path": "locales/zh-CN.json",
    }
    assert resolve("/api/xadmin/extensions/index.json").url_name == "xadmin-extensions-index"


@pytest.mark.django_db
def test_asset_endpoint_through_urlconf(settings: Any, tmp_path: Path):
    settings.BASE_DIR = str(tmp_path)
    _create_versioned_extension(tmp_path)
    client = Client()
    url = "/api/xadmin/extensions/acme-demo/1.0.0/entry.js"

    get_response = client.get(url)
    assert get_response.status_code == 200
    assert _body(get_response) == ASSET_CONTENTS["entry.js"]
    assert get_response["Cache-Control"] == "public, max-age=31536000, immutable"
    assert get_response["X-Content-Type-Options"] == "nosniff"

    head_response = client.head(url)
    assert head_response.status_code == 200
    assert _body(head_response) == b""
    assert head_response["Content-Type"] == "text/javascript; charset=utf-8"
    assert head_response["Content-Length"] == str(len(ASSET_CONTENTS["entry.js"]))

    post_response = client.post(url)
    assert post_response.status_code == 405
    assert "GET" in post_response["Allow"]
    assert "HEAD" in post_response["Allow"]


def test_tampered_asset_bytes_return_404_and_log(extension_base: Path, caplog):
    target = extension_base / "extensions" / "acme-demo" / "1.0.0" / "entry.js"
    target.write_bytes(b"export default { tampered: true };")

    response = _request_asset("entry.js")

    assert response.status_code == 404
    assert any("摘要不一致" in record.getMessage() for record in caplog.records)


def test_same_version_overwrite_emits_warning(extension_base: Path, tmp_path: Path):
    from devtools.services.extensions_install import install_built_extension

    built_staging = tmp_path / "built"
    for rel, content in {k: v for k, v in ASSET_CONTENTS.items() if rel_is_declared(k)}.items():
        target = built_staging / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    manifest = _manifest()
    (built_staging / MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    extensions_dir = extension_base / "extensions"
    first = install_built_extension(built_staging, extensions_dir=extensions_dir, force=True, policy="allow-unsigned")
    assert first.ok is True
    second = install_built_extension(built_staging, extensions_dir=extensions_dir, force=True, policy="allow-unsigned")
    assert second.ok is True
    assert any("建议升级版本号" in warning for warning in second.warnings)


def rel_is_declared(name: str) -> bool:
    return name in _DECLARED_ASSETS
