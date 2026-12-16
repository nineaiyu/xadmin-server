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


def test_load_manifests_returns_empty_when_directory_missing(tmp_path: Path):
    assert load_runtime_extension_manifests(tmp_path) == []


def test_load_manifests_scans_sorted_and_skips_broken_entries(tmp_path: Path):
    for ext_id, payload in (("beta", {"id": "beta", "version": "1.0.0"}), ("alpha", {"id": "alpha"})):
        ext_dir = tmp_path / "extensions" / ext_id
        ext_dir.mkdir(parents=True)
        (ext_dir / EXTENSION_MANIFEST_FILENAME).write_text(json.dumps(payload), encoding="utf-8")
    broken = tmp_path / "extensions" / "broken"
    broken.mkdir()
    (broken / EXTENSION_MANIFEST_FILENAME).write_text("{not json", encoding="utf-8")

    assert load_runtime_extension_manifests(tmp_path) == [
        {"id": "alpha"},
        {"id": "beta", "version": "1.0.0"},
    ]


def test_load_manifests_skips_non_object_flat_entries(tmp_path: Path):
    ext_dir = tmp_path / "extensions" / "nonobject"
    ext_dir.mkdir(parents=True)
    (ext_dir / EXTENSION_MANIFEST_FILENAME).write_text("[1, 2, 3]", encoding="utf-8")

    assert load_runtime_extension_manifests(tmp_path) == []


def test_load_manifests_supports_versioned_layout_and_stable_sort(tmp_path: Path):
    root = tmp_path / "extensions"
    _write_manifest(root / "acme-demo" / "1.1.0" / EXTENSION_MANIFEST_FILENAME, {"id": "acme-demo", "version": "1.1.0"})
    _write_manifest(root / "acme-demo" / "1.0.0" / EXTENSION_MANIFEST_FILENAME, {"id": "acme-demo", "version": "1.0.0"})
    _write_manifest(root / "beta" / EXTENSION_MANIFEST_FILENAME, {"id": "beta", "version": "1.0.0"})
    # 清单缺 version 时按版本目录段排序，返回内容保持原样
    _write_manifest(root / "gamma" / "2.0.0" / EXTENSION_MANIFEST_FILENAME, {"id": "gamma"})

    assert load_runtime_extension_manifests(tmp_path) == [
        {"id": "acme-demo", "version": "1.0.0"},
        {"id": "acme-demo", "version": "1.1.0"},
        {"id": "beta", "version": "1.0.0"},
        {"id": "gamma"},
    ]


def test_load_manifests_skips_broken_versioned_entries(tmp_path: Path):
    root = tmp_path / "extensions"
    _write_manifest(root / "acme-demo" / "1.0.0" / EXTENSION_MANIFEST_FILENAME, {"id": "acme-demo", "version": "1.0.0"})
    bad_json = root / "broken" / "1.0.0" / EXTENSION_MANIFEST_FILENAME
    bad_json.parent.mkdir(parents=True)
    bad_json.write_text("{oops", encoding="utf-8")
    _write_manifest(root / "nonobject" / "1.0.0" / EXTENSION_MANIFEST_FILENAME, ["not", "an", "object"])

    assert load_runtime_extension_manifests(tmp_path) == [{"id": "acme-demo", "version": "1.0.0"}]


@pytest.mark.django_db
def test_index_endpoint_returns_extensions_payload(settings, tmp_path: Path):
    ext_dir = tmp_path / "extensions" / "acme-crm"
    ext_dir.mkdir(parents=True)
    (ext_dir / EXTENSION_MANIFEST_FILENAME).write_text(
        json.dumps({"schemaVersion": 1, "id": "acme-crm", "version": "1.0.0"}), encoding="utf-8"
    )
    settings.BASE_DIR = str(tmp_path)

    response = Client().get("/api/xadmin/extensions/index.json")

    assert response.status_code == 200
    assert response.json() == {"extensions": [{"schemaVersion": 1, "id": "acme-crm", "version": "1.0.0"}]}


@pytest.mark.django_db
def test_index_endpoint_empty_when_no_extensions_directory(settings, tmp_path: Path):
    settings.BASE_DIR = str(tmp_path)

    response = Client().get("/api/xadmin/extensions/index.json")

    assert response.status_code == 200
    assert response.json() == {"extensions": []}


def test_index_includes_versioned_and_flat_layouts(settings, tmp_path: Path):
    root = tmp_path / "extensions"
    _write_manifest(
        root / "acme-demo" / "1.0.0" / EXTENSION_MANIFEST_FILENAME,
        {"schemaVersion": 1, "id": "acme-demo", "version": "1.0.0"},
    )
    _write_manifest(
        root / "legacy-ext" / EXTENSION_MANIFEST_FILENAME,
        {"schemaVersion": 1, "id": "legacy-ext", "version": "0.9.0"},
    )
    settings.BASE_DIR = str(tmp_path)

    request = RequestFactory().get("/api/xadmin/extensions/index.json")
    response = runtime_extension_index(request)

    assert response.status_code == 200
    assert json.loads(response.content) == {
        "extensions": [
            {"schemaVersion": 1, "id": "acme-demo", "version": "1.0.0"},
            {"schemaVersion": 1, "id": "legacy-ext", "version": "0.9.0"},
        ]
    }
