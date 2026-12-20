# -*- coding: utf-8 -*-
"""xadmin.json / settings.schema.json JSON Schema 产物守护。

- 顶层属性与清单 ``_TOP_LEVEL_KEYS`` 双向一致（含可选 ``$schema`` 与发布者元数据）；
- 用 jsonschema 校验 18 份官方清单、四套插件模板、示例清单与全部 settings.schema.json；
- 清单加载 / 校验接受可选 ``$schema`` 字符串 URI，不因 ``$schema`` 报未知字段。
"""

import json
from pathlib import Path

import jsonschema
import pytest

from common.core.package.manifest import _TOP_LEVEL_KEYS

REPO_ROOT = Path(__file__).resolve().parents[3]
SCHEMA_DIR = REPO_ROOT / "docs" / "schema"
PACKAGE_SCHEMA_PATH = SCHEMA_DIR / "xadmin-package.schema.json"
SETTINGS_SCHEMA_PATH = SCHEMA_DIR / "xadmin-settings.schema.json"


def _load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _validator(schema_path: Path):
    schema = _load_json(schema_path)
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def _manifest_paths() -> list[Path]:
    official = sorted(REPO_ROOT.glob("*/xadmin.json"))
    workspace = sorted(REPO_ROOT.glob("packages/*/*/xadmin.json"))
    templates = sorted((REPO_ROOT / "examples" / "plugin-templates").rglob("xadmin.json"))
    examples = sorted((REPO_ROOT / "examples" / "plugins").rglob("xadmin.json"))
    return [*official, *workspace, *templates, *examples]


def _settings_schema_paths() -> list[Path]:
    return sorted(
        {
            *REPO_ROOT.glob("*/settings.schema.json"),
            *REPO_ROOT.glob("packages/*/*/settings.schema.json"),
        }
    )


def test_package_schema_top_level_properties_match_manifest_top_level_keys():
    schema = _load_json(PACKAGE_SCHEMA_PATH)
    properties = set(schema["properties"])
    expected = set(_TOP_LEVEL_KEYS)

    assert properties == expected
    assert "$schema" in properties
    assert "authors" in properties
    assert "license" in properties
    assert "homepage" in properties
    assert "repository" in properties
    assert "tags" in properties
    assert "icon" in properties


def test_package_schema_validates_official_template_and_example_manifests():
    validator = _validator(PACKAGE_SCHEMA_PATH)
    paths = _manifest_paths()

    assert len(paths) == 24
    assert len({path.resolve() for path in paths}) == len(paths)
    errors = []
    for path in paths:
        for error in validator.iter_errors(_load_json(path)):
            errors.append(f"{path.relative_to(REPO_ROOT)}: {error.message}")
    assert errors == []


def test_package_schema_rejects_unknown_top_level_field():
    validator = _validator(PACKAGE_SCHEMA_PATH)
    payload = {
        "schemaVersion": 2,
        "id": "acme-crm",
        "name": "Acme CRM",
        "version": "0.1.0",
        "unknownField": True,
    }

    assert list(validator.iter_errors(payload))


def test_settings_schema_validates_official_settings_files():
    validator = _validator(SETTINGS_SCHEMA_PATH)
    paths = _settings_schema_paths()

    assert len(paths) == 8
    errors = []
    for path in paths:
        for error in validator.iter_errors(_load_json(path)):
            errors.append(f"{path.relative_to(REPO_ROOT)}: {error.message}")
    assert errors == []


def test_settings_schema_rejects_unknown_entry_field():
    validator = _validator(SETTINGS_SCHEMA_PATH)
    payload = {"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string", "unknown": 1}]}

    assert list(validator.iter_errors(payload))


def test_manifest_with_schema_uri_parses_and_validates(tmp_path):
    from common.core.package import load_package_manifest, manifest_to_dict, validate_package_manifest

    schema_uri = "https://xadmin.io/schema/xadmin-package.schema.json"
    payload = {
        "schemaVersion": 2,
        "id": "acme-crm",
        "name": "Acme CRM",
        "version": "0.1.0",
        "$schema": schema_uri,
    }
    directory = tmp_path / "acme_crm"
    directory.mkdir()
    (directory / "xadmin.json").write_text(json.dumps(payload), encoding="utf-8")

    manifest = load_package_manifest(directory)

    assert manifest.schema_ref == schema_uri
    assert validate_package_manifest(manifest) == []
    assert manifest_to_dict(manifest)["$schema"] == schema_uri
    validator = _validator(PACKAGE_SCHEMA_PATH)
    assert list(validator.iter_errors(payload)) == []


@pytest.mark.parametrize("schema_uri", [123, ["x"], {"x": 1}])
def test_non_string_schema_uri_raises_102(tmp_path, schema_uri):
    from common.core.package import PackageManifestError, load_package_manifest

    directory = tmp_path / "bad_schema_uri"
    directory.mkdir()
    payload = {
        "schemaVersion": 2,
        "id": "acme-crm",
        "name": "Acme CRM",
        "version": "0.1.0",
        "$schema": schema_uri,
    }
    (directory / "xadmin.json").write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(PackageManifestError) as exc_info:
        load_package_manifest(directory)

    assert exc_info.value.code == "XADM-PKG-102"
