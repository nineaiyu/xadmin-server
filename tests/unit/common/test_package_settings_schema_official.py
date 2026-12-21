# -*- coding: utf-8 -*-
"""官方包配置 Schema 全量覆盖守卫 + 键别名映射 / 写入服务测试。"""

import json
from pathlib import Path

import pytest

from common.core.auth.credentials import MASK, SENSITIVE_SETTING_KEYS
from common.core.package import (
    SettingsSchemaError,
    SettingValueError,
    diagnose_setting_key_mappings,
    get_package_setting,
    list_package_settings_schemas,
    load_official_packages,
    load_package_manifest,
    load_package_settings_schema,
    parse_settings_schema,
    validate_package_manifest,
)
from common.core.package.settings_schema import known_package_config_keys
from server.conf import Config

REPO_ROOT = Path(__file__).resolve().parents[3]

#: 未声明任何包级 SystemConfig 配置键的官方包（seeds/manifest.json config_keys 为空）
PACKAGES_WITHOUT_CONFIG_KEYS = {
    "ai": "seeds/manifest.json 未声明 config_keys（AI 配置走 Setting / AiProfile 体系）",
    "captcha": "seeds/manifest.json 未声明 config_keys（验证码策略走 Setting 体系）",
    "dataset": "seeds/manifest.json 未声明 config_keys",
    "demo": "seeds/manifest.json 未声明 config_keys",
    "demo_seed": "seeds/manifest.json 未声明 config_keys",
    "devtools": "seeds/manifest.json 未声明 config_keys",
    "datamask": "seeds/manifest.json 未声明 config_keys",
    "integrations": "seeds/manifest.json 未声明 config_keys",
    "ldap": "seeds/manifest.json 未声明 config_keys",
    "mfa": "seeds/manifest.json 未声明 config_keys",
    "notifications": "seeds/manifest.json 未声明 config_keys",
    "open_platform": "seeds/manifest.json 未声明 config_keys",
    "plugin_market": "seeds/manifest.json 未声明 config_keys",
}

TYPE_NAMES = {bool: "boolean", int: "integer", float: "number", str: "string", list: "array", dict: "object"}


def _official_packages():
    return {package.id: package for package in load_official_packages(REPO_ROOT)}


def _seed_config_keys(package):
    manifest_file = package.root / "seeds" / "manifest.json"
    payload = json.loads(manifest_file.read_text(encoding="utf-8"))
    return list(payload.get("config_keys") or [])


def _seed_system_config_value(app_id: str, key: str):
    rows = json.loads((REPO_ROOT / app_id / "seeds" / "systemconfig.json").read_text(encoding="utf-8"))
    for row in rows:
        if row["fields"]["key"] == key:
            return row["fields"]["value"]
    raise AssertionError(f"{app_id} systemconfig.json 缺少 {key}")


class TestOfficialPackageSettingsSchemas:
    def test_every_config_key_package_declares_valid_schema_covering_keys(self):
        packages = _official_packages()
        with_keys = {pid for pid, package in packages.items() if _seed_config_keys(package)}
        without_keys = set(packages) - with_keys

        assert without_keys == set(PACKAGES_WITHOUT_CONFIG_KEYS)
        assert len(with_keys) == 9
        for package_id in sorted(with_keys):
            package = packages[package_id]
            assert package.backend.settings_schema == "settings.schema.json", package_id
            assert validate_package_manifest(package, host_version="6.0.0", sdk_backend_version="2") == []
            schema = load_package_settings_schema(package)
            assert {entry.key for entry in schema.entries} == set(_seed_config_keys(package)), package_id

    def test_packages_without_config_keys_do_not_declare_schema(self):
        packages = _official_packages()
        for package_id in sorted(PACKAGES_WITHOUT_CONFIG_KEYS):
            assert packages[package_id].backend.settings_schema == "", package_id

    @pytest.mark.parametrize("package_id", sorted(set(_official_packages()) - set(PACKAGES_WITHOUT_CONFIG_KEYS)))
    def test_schema_facts_match_runtime_defaults_types_secret_and_module(self, package_id):
        package = _official_packages()[package_id]
        schema = load_package_settings_schema(package)
        declared_modules = {module.id for module in package.modules}
        for entry in schema.entries:
            assert entry.has_default, entry.key
            expected_default = (
                Config.defaults[entry.key]
                if entry.key in Config.defaults
                else _seed_system_config_value("settings", entry.key)
            )
            assert entry.default == expected_default, entry.key
            assert entry.type == TYPE_NAMES[type(expected_default)], entry.key
            assert entry.secret == (entry.key in SENSITIVE_SETTING_KEYS), entry.key
            assert entry.requires_restart is False, entry.key
            if entry.key == "WEB_SITE_CONFIG":
                assert entry.env == ""
            else:
                assert entry.env == entry.key
            if declared_modules:
                assert entry.module in declared_modules, entry.key
            else:
                assert entry.module == "", entry.key

    def test_list_package_settings_schemas_exposes_official_schemas(self):
        items = list_package_settings_schemas()
        ids = {item["package_id"] for item in items}

        assert ids == set(_official_packages()) - set(PACKAGES_WITHOUT_CONFIG_KEYS)
        for item in items:
            assert item["settings_schema"]["version"] == 1
            assert item["settings_schema"]["path"] == "settings.schema.json"
            assert item["settings_schema"]["count"] == len(item["settings_schema"]["entries"])

    def test_diagnose_official_key_mappings_is_clean(self):
        diagnostics = diagnose_setting_key_mappings()

        assert diagnostics["ok"] is True
        assert diagnostics["conflicts"] == []
        assert len(diagnostics["packages"]) == 9
        assert len(diagnostics["mappings"]) == 68
        assert all(item["key"].count(".") == 2 for item in diagnostics["mappings"])
        assert all(item["configKey"] == item["storageKey"] for item in diagnostics["mappings"])
        assert diagnostics["new_keys"] == []
        assert diagnostics["legacy_without_alias"] == []

    def test_official_entries_declare_dotted_key_alias(self):
        for package in _official_packages().values():
            if not package.backend.settings_schema:
                continue
            schema = load_package_settings_schema(package)
            for entry in schema.entries:
                assert entry.dotted_key
                assert schema.get(entry.dotted_key) is entry
                assert schema.get(entry.key) is entry


ALIAS_SCHEMA = {
    "version": 1,
    "entries": [
        {
            "key": "acme.crm.token",
            "type": "string",
            "default": "",
            "secret": True,
            "configKey": "ACME_LEGACY_TOKEN",
        },
        {
            "key": "acme.crm.mode",
            "type": "string",
            "default": "local",
            "enum": ["local", "remote"],
            "configKey": "ACME_LEGACY_MODE",
        },
        {
            "key": "acme.crm.new_flag",
            "type": "boolean",
            "default": False,
        },
    ],
}


class _FakeConfig:
    def __init__(self, values=None):
        self.values = values or {}

    def get_value(self, key, default=None):
        return self.values.get(key, default)


class TestSettingsKeyAliasSupport:
    def test_dotted_key_declares_config_key_alias_and_resolves_both_names(self):
        schema = parse_settings_schema(ALIAS_SCHEMA)
        entry = schema.get("acme.crm.token")

        assert entry is not None
        assert entry.storage_key == "ACME_LEGACY_TOKEN"
        assert schema.get("ACME_LEGACY_TOKEN") is entry
        assert schema.get("acme.crm.new_flag").storage_key == "acme.crm.new_flag"
        summary = schema.summary()
        assert summary["entries"][0]["configKey"] == "ACME_LEGACY_TOKEN"

    def test_get_package_setting_reads_storage_key_by_dotted_or_legacy_name(self):
        schema = parse_settings_schema(ALIAS_SCHEMA)
        config = _FakeConfig({"ACME_LEGACY_TOKEN": "secret-value", "ACME_LEGACY_MODE": "remote"})

        assert get_package_setting(schema, "acme.crm.token", config=config) == "secret-value"
        assert get_package_setting(schema, "ACME_LEGACY_TOKEN", config=config) == "secret-value"
        assert get_package_setting(schema, "ACME_LEGACY_MODE", config=config) == "remote"
        assert get_package_setting(schema, "acme.crm.new_flag", config=config) is False

    def test_mask_setting_value_uses_storage_key_for_sensitive_alias(self, monkeypatch):
        schema = parse_settings_schema(
            {
                "version": 1,
                "entries": [
                    {
                        "key": "file.s3.secret_key",
                        "type": "string",
                        "default": "",
                        "secret": True,
                        "configKey": "FILE_S3_SECRET_KEY",
                    }
                ],
            }
        )
        entry = schema.get("file.s3.secret_key")
        config = _FakeConfig({"FILE_S3_SECRET_KEY": "top-secret"})

        assert get_package_setting(schema, "file.s3.secret_key", config=config, mask_secret=True) == MASK
        assert entry is not None and entry.config_key == "FILE_S3_SECRET_KEY"

    def test_duplicate_storage_key_mapping_is_rejected(self):
        payload = {
            "version": 1,
            "entries": [
                {"key": "ACME_KEY", "type": "string", "default": ""},
                {"key": "acme.crm.key", "type": "string", "default": "", "configKey": "ACME_KEY"},
            ],
        }
        with pytest.raises(SettingsSchemaError, match="映射重复"):
            parse_settings_schema(payload)

    def test_legacy_key_cannot_point_to_other_config_key(self):
        payload = {
            "version": 1,
            "entries": [
                {"key": "ACME_KEY", "type": "string", "default": "", "configKey": "OTHER_KEY"},
            ],
        }
        with pytest.raises(SettingsSchemaError):
            parse_settings_schema(payload)

    def test_config_key_must_be_legacy_pattern(self):
        payload = {
            "version": 1,
            "entries": [{"key": "acme.crm.key", "type": "string", "default": "", "configKey": "bad.alias"}],
        }
        with pytest.raises(SettingsSchemaError):
            parse_settings_schema(payload)

    def test_manifest_validation_reports_unknown_legacy_alias(self, tmp_path):
        package_dir = tmp_path / "acme"
        seeds = package_dir / "seeds"
        seeds.mkdir(parents=True)
        (package_dir / "xadmin.json").write_text(
            json.dumps(
                {
                    "schemaVersion": 2,
                    "id": "acme",
                    "name": "Acme",
                    "version": "0.1.0",
                    "backend": {"apps": ["acme"], "settingsSchema": "settings.schema.json"},
                    "seeds": ["seeds"],
                }
            ),
            encoding="utf-8",
        )
        (seeds / "manifest.json").write_text(
            json.dumps({"version": 1, "app": "acme", "config_keys": ["acme.crm.mode"]}),
            encoding="utf-8",
        )
        (package_dir / "settings.schema.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "entries": [
                        {
                            "key": "acme.crm.mode",
                            "type": "string",
                            "default": "local",
                            "configKey": "ACME_LEGACY_MODE",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        manifest = load_package_manifest(package_dir)

        assert "ACME_LEGACY_MODE" not in known_package_config_keys(manifest)
        problems = validate_package_manifest(manifest)
        assert [problem.code for problem in problems] == ["XADM-PKG-102"]
        assert "ACME_LEGACY_MODE" in problems[0].message

    def test_diagnose_reports_unknown_alias_conflict_and_new_key(self, tmp_path):
        package_dir = tmp_path / "acme"
        seeds = package_dir / "seeds"
        seeds.mkdir(parents=True)
        (package_dir / "xadmin.json").write_text(
            json.dumps(
                {
                    "schemaVersion": 2,
                    "id": "acme",
                    "name": "Acme",
                    "version": "0.1.0",
                    "backend": {"apps": ["acme"], "settingsSchema": "settings.schema.json"},
                    "seeds": ["seeds"],
                }
            ),
            encoding="utf-8",
        )
        (seeds / "manifest.json").write_text(
            json.dumps({"version": 1, "app": "acme", "config_keys": ["ACME_LEGACY_MODE"]}),
            encoding="utf-8",
        )
        (package_dir / "settings.schema.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "entries": [
                        {
                            "key": "acme.crm.mode",
                            "type": "string",
                            "default": "local",
                            "configKey": "MISSING_ALIAS",
                        },
                        {"key": "acme.crm.flag", "type": "boolean", "default": False},
                    ],
                }
            ),
            encoding="utf-8",
        )
        from common.core.package import PackageRecord

        record = PackageRecord(
            manifest=load_package_manifest(package_dir),
            source="xadmin.json",
            entry="acme",
            manifest_path=str(package_dir / "xadmin.json"),
        )
        diagnostics = diagnose_setting_key_mappings([record])

        assert diagnostics["ok"] is False
        assert [item["code"] for item in diagnostics["conflicts"]] == ["SETTINGS_LEGACY_ALIAS_UNKNOWN"]
        assert diagnostics["conflicts"][0]["configKey"] == "MISSING_ALIAS"
        assert diagnostics["mappings"] == [
            {
                "package": "acme",
                "key": "acme.crm.mode",
                "configKey": "MISSING_ALIAS",
                "storageKey": "MISSING_ALIAS",
            }
        ]
        assert diagnostics["new_keys"] == [{"package": "acme", "key": "acme.crm.flag", "storageKey": "acme.crm.flag"}]


class TestPackageSettingWriteService:
    def test_save_package_setting_validates_and_writes_storage_key(self, monkeypatch):
        from system.services import config as config_service

        schema = parse_settings_schema(ALIAS_SCHEMA)
        calls = []

        def fake_save(key, value, *, user=None, request=None):
            calls.append((key, value, user, request))

        monkeypatch.setattr(config_service, "save_system_config_value", fake_save)

        assert config_service.save_package_setting(schema, "acme.crm.mode", "remote", user="u") == "remote"
        assert calls == [("ACME_LEGACY_MODE", "remote", "u", None)]

    def test_save_package_setting_rejects_invalid_value_and_unknown_key(self, monkeypatch):
        from system.services import config as config_service

        schema = parse_settings_schema(ALIAS_SCHEMA)
        called = []
        monkeypatch.setattr(config_service, "save_system_config_value", lambda *a, **k: called.append((a, k)))
        with pytest.raises(SettingValueError):
            config_service.save_package_setting(schema, "ACME_LEGACY_MODE", "ftp")
        with pytest.raises(KeyError):
            config_service.save_package_setting(schema, "UNKNOWN_KEY", "x")
        assert called == []

    def test_save_package_setting_masks_secret_response(self, monkeypatch):
        from system.services import config as config_service

        schema = parse_settings_schema(ALIAS_SCHEMA)
        monkeypatch.setattr(config_service, "save_system_config_value", lambda *a, **k: None)
        assert config_service.save_package_setting(schema, "acme.crm.token", "abc", mask_secret=True) == MASK

    def test_read_package_setting_uses_schema_defaults(self, monkeypatch):
        from system.services import config as config_service

        schema = parse_settings_schema(ALIAS_SCHEMA)
        monkeypatch.setattr("common.core.config.SysConfig", _FakeConfig({"ACME_LEGACY_MODE": "remote"}))

        assert config_service.read_package_setting(schema, "ACME_LEGACY_MODE") == "remote"
        assert config_service.read_package_setting(schema, "acme.crm.new_flag") is False
