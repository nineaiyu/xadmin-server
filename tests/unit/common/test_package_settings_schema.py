# -*- coding: utf-8 -*-
"""包配置 Schema（settings.schema.json）解析 / 清单校验 / 运行期读取与试点包守护。"""

import json
from pathlib import Path

import pytest

from common.core.auth.credentials import MASK, SENSITIVE_SETTING_KEYS
from common.core.package import (
    PackageManifestError,
    SettingsSchemaError,
    SettingValueError,
    get_package_setting,
    load_package_manifest,
    load_package_settings_schema,
    package_settings_schema_summary,
    parse_settings_schema,
    validate_package_manifest,
    validate_setting_value,
)
from server.conf import Config

REPO_ROOT = Path(__file__).resolve().parents[3]

VALID_SCHEMA = {
    "version": 1,
    "entries": [
        {
            "key": "FILE_UPLOAD_SIZE",
            "type": "integer",
            "title": "文件上传大小限制",
            "description": "单文件上传大小上限（字节）",
            "default": 10485760,
            "enum": [10485760, 20971520],
            "secret": False,
            "requiresRestart": True,
            "env": "FILE_UPLOAD_SIZE",
            "module": "core_file",
        },
        {
            "key": "acme.crm.token",
            "type": "string",
            "default": "",
            "secret": True,
        },
    ],
}


def _minimal_manifest(schema_path="settings.schema.json", *, modules=()):
    return {
        "schemaVersion": 2,
        "id": "acme-crm",
        "name": "Acme CRM",
        "version": "0.1.0",
        "kind": "third-party",
        "modules": list(modules),
        "backend": {"apps": ["acme_crm"], "settingsSchema": schema_path},
        "seeds": ["seeds"],
    }


def _write_package(
    tmp_path, manifest_payload=None, *, schema=None, config_keys=None, schema_path="settings.schema.json"
):
    root = tmp_path / "acme_crm"
    root.mkdir(parents=True, exist_ok=True)
    if manifest_payload is None:
        manifest_payload = _minimal_manifest(schema_path)
    (root / "xadmin.json").write_text(json.dumps(manifest_payload, ensure_ascii=False), encoding="utf-8")
    if schema is not None:
        target = root / schema_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            schema if isinstance(schema, str) else json.dumps(schema, ensure_ascii=False),
            encoding="utf-8",
        )
    if config_keys is not None:
        seeds = root / "seeds"
        seeds.mkdir(parents=True, exist_ok=True)
        (seeds / "manifest.json").write_text(
            json.dumps({"version": 1, "app": "acme_crm", "config_keys": list(config_keys)}),
            encoding="utf-8",
        )
    return root


class TestParseSettingsSchema:
    def test_parses_valid_schema_and_summary(self):
        schema = parse_settings_schema(VALID_SCHEMA, source="settings.schema.json")

        assert schema.version == 1
        assert len(schema.entries) == 2
        entry = schema.get("FILE_UPLOAD_SIZE")
        assert entry is not None
        assert (entry.type, entry.title, entry.default, entry.secret) == (
            "integer",
            "文件上传大小限制",
            10485760,
            False,
        )
        assert entry.requires_restart is True
        assert entry.env == "FILE_UPLOAD_SIZE"
        assert entry.module == "core_file"
        assert entry.enum == (10485760, 20971520)
        assert schema.get("acme.crm.token").secret is True
        summary = schema.summary()
        assert summary["version"] == 1
        assert summary["count"] == 2
        assert summary["entries"][0]["requiresRestart"] is True
        assert summary["entries"][1]["secret"] is True

    def test_dotted_key_without_module_and_default_is_accepted(self):
        payload = {"version": 1, "entries": [{"key": "acme.crm.flag", "type": "boolean"}]}
        entry = parse_settings_schema(payload).entries[0]

        assert entry.has_default is False
        assert entry.default is None
        assert entry.secret is False
        assert entry.requires_restart is False

    @pytest.mark.parametrize(
        "payload",
        [
            [],
            {"version": 1},
            {"version": 1, "entries": []},
            {"version": 1, "entries": {}, "extra": 1},
            {"version": 2, "entries": [{"key": "DEMO_KEY", "type": "string"}]},
            {"version": "1", "entries": [{"key": "DEMO_KEY", "type": "string"}]},
            {"version": True, "entries": [{"key": "DEMO_KEY", "type": "string"}]},
            {"version": 1, "entries": ["not-object"]},
            {"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string", "extra": 1}]},
            {"version": 1, "entries": [{"type": "string"}]},
            {"version": 1, "entries": [{"key": "lower_key", "type": "string"}]},
            {"version": 1, "entries": [{"key": "acme.crm", "type": "string"}]},
            {"version": 1, "entries": [{"key": "acme.crm.key", "type": "unknown"}]},
            {"version": 1, "entries": [{"key": "acme.crm.key", "type": "string", "default": 1}]},
            {"version": 1, "entries": [{"key": "DEMO_KEY", "type": "integer", "default": True}]},
            {"version": 1, "entries": [{"key": "DEMO_KEY", "type": "number", "default": float("nan")}]},
            {"version": 1, "entries": [{"key": "DEMO_KEY", "type": "array", "default": {}}]},
            {"version": 1, "entries": [{"key": "DEMO_KEY", "type": "object", "default": []}]},
            {"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string", "enum": []}]},
            {"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string", "enum": ["a", "a"]}]},
            {"version": 1, "entries": [{"key": "DEMO_KEY", "type": "integer", "enum": ["1"]}]},
            {"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string", "default": "x", "enum": ["a"]}]},
            {"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string", "secret": "yes"}]},
            {"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string", "requiresRestart": 1}]},
            {"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string", "env": "lower"}]},
            {"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string", "module": "Bad-Module"}]},
            {
                "version": 1,
                "entries": [
                    {"key": "DEMO_KEY", "type": "string"},
                    {"key": "DEMO_KEY", "type": "integer"},
                ],
            },
        ],
    )
    def test_invalid_schema_rejected(self, payload):
        with pytest.raises(SettingsSchemaError) as exc_info:
            parse_settings_schema(payload)

        assert exc_info.value.code == "XADM-PKG-102"


class TestManifestSettingsSchemaValidation:
    def test_valid_schema_and_declared_key_passes(self, tmp_path):
        root = _write_package(
            tmp_path,
            schema={"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string", "default": ""}]},
            config_keys=["DEMO_KEY"],
        )
        manifest = load_package_manifest(root)

        assert validate_package_manifest(manifest) == []

    def test_missing_schema_file_reports_101(self, tmp_path):
        root = _write_package(tmp_path, schema=None)
        manifest = load_package_manifest(root)

        codes = [problem.code for problem in validate_package_manifest(manifest)]

        assert codes == ["XADM-PKG-101"]

    def test_unsafe_schema_path_reports_105(self, tmp_path):
        manifest_payload = _minimal_manifest("../escape.json")
        root = _write_package(tmp_path, manifest_payload, schema=None)
        manifest = load_package_manifest(root)

        codes = [problem.code for problem in validate_package_manifest(manifest)]

        assert "XADM-PKG-105" in codes

    def test_bad_json_schema_reports_101(self, tmp_path):
        root = _write_package(tmp_path, schema="{not json")
        manifest = load_package_manifest(root)

        codes = [problem.code for problem in validate_package_manifest(manifest)]

        assert codes == ["XADM-PKG-101"]

    def test_unknown_schema_field_reports_102(self, tmp_path):
        root = _write_package(
            tmp_path,
            schema={"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string"}], "extra": 1},
            config_keys=["DEMO_KEY"],
        )
        manifest = load_package_manifest(root)

        codes = [problem.code for problem in validate_package_manifest(manifest)]

        assert codes == ["XADM-PKG-102"]

    def test_undeclared_config_key_reports_102(self, tmp_path):
        root = _write_package(
            tmp_path,
            schema={"version": 1, "entries": [{"key": "FABRICATED_KEY", "type": "string"}]},
            config_keys=["DEMO_KEY"],
        )
        manifest = load_package_manifest(root)

        problems = validate_package_manifest(manifest)

        assert [problem.code for problem in problems] == ["XADM-PKG-102"]
        assert "FABRICATED_KEY" in problems[0].message

    def test_kernel_contract_key_passes_without_seed_config_keys(self, tmp_path):
        root = _write_package(
            tmp_path,
            schema={"version": 1, "entries": [{"key": "FILE_UPLOAD_SIZE", "type": "integer"}]},
            config_keys=None,
        )
        manifest = load_package_manifest(root)

        assert validate_package_manifest(manifest) == []

    def test_undeclared_module_reports_102(self, tmp_path):
        root = _write_package(
            tmp_path,
            schema={"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string", "module": "ghost_mod"}]},
            config_keys=["DEMO_KEY"],
        )
        manifest = load_package_manifest(root)

        problems = validate_package_manifest(manifest)

        assert [problem.code for problem in problems] == ["XADM-PKG-102"]
        assert "ghost_mod" in problems[0].message

    def test_declared_module_passes(self, tmp_path):
        manifest_payload = _minimal_manifest(modules=[{"id": "acme_core", "owner": "acme_crm"}])
        root = _write_package(
            tmp_path,
            manifest_payload,
            schema={"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string", "module": "acme_core"}]},
            config_keys=["DEMO_KEY"],
        )
        manifest = load_package_manifest(root)

        assert validate_package_manifest(manifest) == []

    def test_summary_exposes_relative_path_and_entries(self, tmp_path):
        root = _write_package(
            tmp_path,
            schema={"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string", "default": "x"}]},
            config_keys=["DEMO_KEY"],
        )
        summary = package_settings_schema_summary(load_package_manifest(root))

        assert summary["path"] == "settings.schema.json"
        assert summary["count"] == 1
        assert summary["entries"][0]["key"] == "DEMO_KEY"

    def test_load_via_missing_manifest_path_raises_manifest_error(self, tmp_path):
        with pytest.raises(PackageManifestError):
            load_package_manifest(tmp_path / "missing")


class TestFilePilotSettingsSchema:
    """试点包 file：schema 条目与既有配置默认值 / 敏感键 / 种子 config_keys 一致。"""

    @pytest.fixture(scope="class")
    def manifest(self):
        return load_package_manifest(REPO_ROOT / "file")

    def test_manifest_declares_schema_and_validates(self, manifest):
        assert manifest.backend.settings_schema == "settings.schema.json"
        assert validate_package_manifest(manifest, host_version="6.0.0", sdk_backend_version="1") == []

    def test_entries_cover_declared_config_keys(self, manifest):
        schema = load_package_settings_schema(manifest)
        seed_manifest = json.loads((REPO_ROOT / "file" / "seeds" / "manifest.json").read_text(encoding="utf-8"))
        declared = set(seed_manifest["config_keys"])

        assert {entry.key for entry in schema.entries} == declared

    def test_defaults_types_secret_restart_env_match_runtime_facts(self, manifest):
        schema = load_package_settings_schema(manifest)
        type_names = {bool: "boolean", int: "integer", float: "number", str: "string", list: "array", dict: "object"}
        for entry in schema.entries:
            assert entry.has_default, entry.key
            expected_default = Config.defaults[entry.key]
            assert entry.default == expected_default, entry.key
            assert entry.type == type_names[type(expected_default)], entry.key
            assert entry.secret == (entry.key in SENSITIVE_SETTING_KEYS), entry.key
            assert entry.requires_restart is False, entry.key
            assert entry.env == entry.key
            assert entry.module == "core_file"

    def test_storage_backend_enum_matches_declared_values(self, manifest):
        entry = load_package_settings_schema(manifest).get("FILE_STORAGE_BACKEND")

        assert entry is not None
        assert entry.enum == ("local", "s3", "mirror")


class _FakeConfig:
    def __init__(self, values=None):
        self.values = values or {}

    def get_value(self, key, default=None):
        return self.values.get(key, default)


AND_COERCION_SCHEMA = {
    "version": 1,
    "entries": [
        {"key": "ACME_ITEM_LIMIT", "type": "integer", "default": 10},
        {"key": "ACME_RATIO", "type": "number", "default": 0.5},
        {"key": "ACME_ENABLED", "type": "boolean", "default": False},
        {"key": "ACME_BACKEND", "type": "string", "default": "local", "enum": ["local", "s3"]},
        {"key": "ACME_NAMES", "type": "array", "default": []},
        {"key": "ACME_OPTIONS", "type": "object", "default": {}},
        {"key": "ACME_API_SECRET", "type": "string", "default": "", "secret": True},
        {"key": "FILE_S3_SECRET_KEY", "type": "string", "default": "", "secret": True},
    ],
}


class TestRuntimeSettingHelpers:
    @pytest.fixture(scope="class")
    def schema(self):
        return parse_settings_schema(AND_COERCION_SCHEMA)

    def test_typed_read_coerces_values(self, schema):
        config = _FakeConfig(
            {
                "ACME_ITEM_LIMIT": "42",
                "ACME_RATIO": "1.5",
                "ACME_ENABLED": "yes",
                "ACME_BACKEND": "s3",
            }
        )

        assert get_package_setting(schema, "ACME_ITEM_LIMIT", config=config) == 42
        assert get_package_setting(schema, "ACME_RATIO", config=config) == 1.5
        assert get_package_setting(schema, "ACME_ENABLED", config=config) is True
        assert get_package_setting(schema, "ACME_BACKEND", config=config) == "s3"

    def test_missing_row_returns_schema_default(self, schema):
        config = _FakeConfig()

        assert get_package_setting(schema, "ACME_ITEM_LIMIT", config=config) == 10
        assert get_package_setting(schema, "ACME_NAMES", config=config) == []
        assert get_package_setting(schema, "ACME_OPTIONS", config=config) == {}

    def test_invalid_value_falls_back_or_raises_in_strict_mode(self, schema):
        config = _FakeConfig({"ACME_ITEM_LIMIT": "not-a-number", "ACME_BACKEND": "ftp"})

        assert get_package_setting(schema, "ACME_ITEM_LIMIT", config=config) == 10
        assert get_package_setting(schema, "ACME_BACKEND", config=config) == "local"
        with pytest.raises(SettingValueError):
            get_package_setting(schema, "ACME_ITEM_LIMIT", config=config, strict=True)
        with pytest.raises(SettingValueError):
            get_package_setting(schema, "ACME_BACKEND", config=config, strict=True)

    def test_undeclared_key_raises_key_error(self, schema):
        with pytest.raises(KeyError):
            get_package_setting(schema, "UNKNOWN_KEY", config=_FakeConfig())

    def test_secret_values_are_masked(self, schema):
        config = _FakeConfig(
            {
                "ACME_API_SECRET": "schema-only-secret",
                "FILE_S3_SECRET_KEY": "registered-secret",
            }
        )

        assert get_package_setting(schema, "ACME_API_SECRET", config=config, mask_secret=True) == MASK
        assert get_package_setting(schema, "FILE_S3_SECRET_KEY", config=config, mask_secret=True) == MASK
        assert get_package_setting(schema, "ACME_BACKEND", config=config, mask_secret=True) == "local"
        assert get_package_setting(schema, "ACME_API_SECRET", config=_FakeConfig(), mask_secret=True) == ""

    def test_validate_setting_value_normalizes_types(self, schema):
        entry = schema.get("ACME_ENABLED")
        assert validate_setting_value(entry, "1") is True
        assert validate_setting_value(entry, 0) is False
        with pytest.raises(SettingValueError):
            validate_setting_value(entry, "maybe")

    def test_default_source_uses_sys_config_cache(self, schema, monkeypatch):
        fake = _FakeConfig({"ACME_ITEM_LIMIT": 77, "ACME_BACKEND": "s3"})
        monkeypatch.setattr("common.core.config.SysConfig", fake)

        assert get_package_setting(schema, "ACME_ITEM_LIMIT") == 77
        assert get_package_setting(schema, "ACME_BACKEND") == "s3"
