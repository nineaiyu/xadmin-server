# -*- coding: utf-8 -*-
"""runtime 扩展索引端点（``GET /api/xadmin/extensions/index.json``）守护。"""

import json
from pathlib import Path

import pytest
from django.test import Client, RequestFactory

from devtools.views.extensions import (
    EXTENSION_MANIFEST_FILENAME,
    load_runtime_extension_manifests,
    runtime_extension_index,
)


def _write_manifest(manifest_path: Path, payload: object) -> None:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _valid_manifest(extension_id: str, version: str = "1.0.0", **extra: object) -> dict:
    payload = {
        "schemaVersion": 1,
        "id": extension_id,
        "name": extension_id,
        "version": version,
        "entry": "entry.js",
        "files": {"entry.js": "0" * 64},
    }
    payload.update(extra)
    return payload


def test_load_manifests_returns_empty_when_directory_missing(tmp_path: Path):
    assert load_runtime_extension_manifests(tmp_path) == []


def test_load_manifests_scans_sorted_and_skips_broken_entries(tmp_path: Path):
    for ext_id, payload in (
        ("beta", _valid_manifest("beta")),
        ("alpha", _valid_manifest("alpha")),
    ):
        ext_dir = tmp_path / "extensions" / ext_id
        ext_dir.mkdir(parents=True)
        (ext_dir / EXTENSION_MANIFEST_FILENAME).write_text(json.dumps(payload), encoding="utf-8")
    broken = tmp_path / "extensions" / "broken"
    broken.mkdir()
    (broken / EXTENSION_MANIFEST_FILENAME).write_text("{not json", encoding="utf-8")

    assert load_runtime_extension_manifests(tmp_path) == [
        _valid_manifest("alpha"),
        _valid_manifest("beta"),
    ]


def test_load_manifests_skips_non_object_flat_entries(tmp_path: Path):
    ext_dir = tmp_path / "extensions" / "nonobject"
    ext_dir.mkdir(parents=True)
    (ext_dir / EXTENSION_MANIFEST_FILENAME).write_text("[1, 2, 3]", encoding="utf-8")

    assert load_runtime_extension_manifests(tmp_path) == []


def test_load_manifests_supports_versioned_layout_and_stable_sort(tmp_path: Path):
    root = tmp_path / "extensions"
    for version in ("1.1.0", "1.0.0"):
        _write_manifest(
            root / "acme-demo" / version / EXTENSION_MANIFEST_FILENAME, _valid_manifest("acme-demo", version)
        )
    _write_manifest(root / "beta" / EXTENSION_MANIFEST_FILENAME, _valid_manifest("beta"))
    # 清单缺 version 时按版本目录段排序，返回内容保持原样
    gamma = {"schemaVersion": 1, "id": "gamma", "entry": "entry.js", "files": {"entry.js": "0" * 64}}
    _write_manifest(root / "gamma" / "2.0.0" / EXTENSION_MANIFEST_FILENAME, gamma)

    assert load_runtime_extension_manifests(tmp_path) == [
        _valid_manifest("acme-demo", "1.0.0"),
        _valid_manifest("acme-demo", "1.1.0"),
        _valid_manifest("beta"),
        gamma,
    ]


def test_load_manifests_skips_broken_versioned_entries(tmp_path: Path):
    root = tmp_path / "extensions"
    _write_manifest(root / "acme-demo" / "1.0.0" / EXTENSION_MANIFEST_FILENAME, _valid_manifest("acme-demo"))
    bad_json = root / "broken" / "1.0.0" / EXTENSION_MANIFEST_FILENAME
    bad_json.parent.mkdir(parents=True)
    bad_json.write_text("{oops", encoding="utf-8")
    _write_manifest(root / "nonobject" / "1.0.0" / EXTENSION_MANIFEST_FILENAME, ["not", "an", "object"])

    assert load_runtime_extension_manifests(tmp_path) == [_valid_manifest("acme-demo")]


@pytest.mark.django_db
def test_index_endpoint_returns_extensions_payload(settings, tmp_path: Path):
    ext_dir = tmp_path / "extensions" / "acme-crm"
    ext_dir.mkdir(parents=True)
    manifest = _valid_manifest("acme-crm")
    (ext_dir / EXTENSION_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    settings.BASE_DIR = str(tmp_path)

    response = Client().get("/api/xadmin/extensions/index.json")

    assert response.status_code == 200
    assert response.json() == {"extensions": [manifest]}


@pytest.mark.django_db
def test_index_endpoint_empty_when_no_extensions_directory(settings, tmp_path: Path):
    settings.BASE_DIR = str(tmp_path)

    response = Client().get("/api/xadmin/extensions/index.json")

    assert response.status_code == 200
    assert response.json() == {"extensions": []}


def test_index_includes_versioned_and_flat_layouts(settings, tmp_path: Path):
    root = tmp_path / "extensions"
    versioned = _valid_manifest("acme-demo")
    legacy = _valid_manifest("legacy-ext", "0.9.0")
    _write_manifest(root / "acme-demo" / "1.0.0" / EXTENSION_MANIFEST_FILENAME, versioned)
    _write_manifest(root / "legacy-ext" / EXTENSION_MANIFEST_FILENAME, legacy)
    settings.BASE_DIR = str(tmp_path)

    request = RequestFactory().get("/api/xadmin/extensions/index.json")
    response = runtime_extension_index(request)

    assert response.status_code == 200
    assert json.loads(response.content) == {"extensions": [versioned, legacy]}


def test_load_manifests_skips_missing_files_entry_and_logs_flat_deprecation(tmp_path, caplog):
    from devtools.services.extensions_layout import reset_layout_warnings

    reset_layout_warnings()
    root = tmp_path / "extensions"
    _write_manifest(root / "missing-files" / "1.0.0" / EXTENSION_MANIFEST_FILENAME, {"id": "missing-files"})
    _write_manifest(
        root / "flat-ext" / EXTENSION_MANIFEST_FILENAME,
        _valid_manifest("flat-ext"),
    )

    manifests = load_runtime_extension_manifests(tmp_path)

    assert [item["id"] for item in manifests] == ["flat-ext"]
    messages = [record.getMessage() for record in caplog.records]
    assert any("结构非法" in message and "missing-files" in message for message in messages)
    assert any("一级平铺布局" in message for message in messages)
    reset_layout_warnings()
