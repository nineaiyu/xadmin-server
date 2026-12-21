# -*- coding: utf-8 -*-
"""系统配置页「插件配置 Schema」端点：按 Schema 列出包配置并校验保存。"""

import json

import pytest

from common.core.auth.credentials import MASK, decrypt_setting_value, encrypt_setting_value
from common.core.config import SysConfig
from system.models import SystemConfig

pytestmark = pytest.mark.django_db

SYSTEM_URL = "/api/system/config/system"
USER_URL = "/api/system/config/user"
SCHEMAS_URL = f"{SYSTEM_URL}/package-schemas"
SETTINGS_URL = f"{SYSTEM_URL}/package-settings"

USED_KEYS = ("CSP_MODE", "BACKUP_ALERT_TOKEN", "MONITOR_RETENTION_DAYS", "SCIM_TOKEN")


@pytest.fixture
def admin_client(api_client, superuser):
    api_client.force_authenticate(user=superuser)
    return api_client


@pytest.fixture(autouse=True)
def clean_config_rows():
    """用例前后的配置行与缓存清理：避免 --keepdb 残留或缓存串味。"""
    for key in USED_KEYS:
        SystemConfig.objects.filter(key=key).delete()
        SysConfig.invalid_config_cache(key)
    yield
    for key in USED_KEYS:
        SystemConfig.objects.filter(key=key).delete()
        SysConfig.invalid_config_cache(key)


def _packages(resp):
    assert resp.status_code == 200 and resp.data["code"] == 1000, resp.data
    return {item["package_id"]: item for item in resp.data["data"]["packages"]}


def _entry(package, key):
    return next(item for item in package["entries"] if item["key"] == key)


class TestPackageSchemasEndpoint:
    def test_lists_declared_packages_entries_and_current_values(self, admin_client):
        SystemConfig.objects.create(key="CSP_MODE", value="enforce", inherit=True, is_active=True)
        SystemConfig.objects.create(
            key="BACKUP_ALERT_TOKEN",
            value=encrypt_setting_value("BACKUP_ALERT_TOKEN", "plain-token-123"),
            inherit=True,
            is_active=True,
        )

        packages = _packages(admin_client.get(SCHEMAS_URL))

        assert {"system", "file", "identity", "ops_monitor"} <= set(packages)
        system = packages["system"]
        ops_monitor = packages["ops_monitor"]
        assert system["id"] == "system"
        assert system["path"] == "settings.schema.json"
        assert system["version"]
        assert system["schema_error"] is None
        csp = _entry(system, "CSP_MODE")
        assert csp["storage_key"] == "CSP_MODE"
        assert csp["type"] == "string"
        assert csp["default"] == "report-only"
        assert csp["enum"] == ["disabled", "report-only", "enforce"]
        assert csp["secret"] is False
        assert csp["requires_restart"] is False
        assert csp["value"] == "enforce"
        assert _entry(ops_monitor, "MONITOR_RETENTION_DAYS")["value"] == 30
        token = _entry(ops_monitor, "BACKUP_ALERT_TOKEN")
        assert token["secret"] is True
        assert token["value"] == MASK
        assert "plain-token-123" not in json.dumps(admin_client.get(SCHEMAS_URL).data, default=str)

    def test_packages_without_schema_are_not_listed(self, admin_client):
        packages = _packages(admin_client.get(SCHEMAS_URL))

        assert "demo" not in packages
        assert all(item["path"] for item in packages.values())

    def test_user_config_endpoint_does_not_inherit_package_endpoints(self, admin_client):
        assert admin_client.get(f"{USER_URL}/package-schemas").data["code"] == 1001
        resp = admin_client.post(
            f"{USER_URL}/package-settings",
            {"package_id": "system", "key": "CSP_MODE", "value": "enforce"},
            format="json",
        )
        assert resp.data["code"] == 1001
        assert not SystemConfig.objects.filter(key="CSP_MODE").exists()


class TestPackageSettingsEndpoint:
    def test_saves_valid_value_to_storage_key_and_invalidates_cache(self, admin_client):
        # 先读一次建立缓存（默认值），保存后必须读到新值
        assert _entry(_packages(admin_client.get(SCHEMAS_URL))["system"], "CSP_MODE")["value"] == "report-only"

        resp = admin_client.post(
            SETTINGS_URL,
            {"package_id": "system", "key": "CSP_MODE", "value": "enforce"},
            format="json",
        )

        assert resp.status_code == 200 and resp.data["code"] == 1000
        assert resp.data["data"] == {"key": "CSP_MODE", "value": "enforce", "restart_required": False}
        row = SystemConfig.objects.get(key="CSP_MODE")
        assert row.value == "enforce"
        assert row.is_active is True
        assert SysConfig.get_value("CSP_MODE") == "enforce"
        assert _entry(_packages(admin_client.get(SCHEMAS_URL))["system"], "CSP_MODE")["value"] == "enforce"

    def test_save_response_reports_restart_required_when_schema_entry_requires_restart(self, admin_client, monkeypatch):
        import system.views.admin.config as config_view
        from common.core.package import parse_settings_schema

        schema = parse_settings_schema(
            {
                "version": 1,
                "entries": [
                    {
                        "key": "CSP_MODE",
                        "type": "string",
                        "default": "report-only",
                        "enum": ["disabled", "report-only", "enforce"],
                        "requiresRestart": True,
                    }
                ],
            }
        )
        monkeypatch.setattr(config_view, "find_package_settings_schema", lambda package_id: schema)

        resp = admin_client.post(
            SETTINGS_URL,
            {"package_id": "system", "key": "CSP_MODE", "value": "enforce"},
            format="json",
        )

        assert resp.status_code == 200 and resp.data["code"] == 1000
        assert resp.data["data"] == {"key": "CSP_MODE", "value": "enforce", "restart_required": True}

    def test_saves_secret_encrypted_and_returns_mask(self, admin_client):
        resp = admin_client.post(
            SETTINGS_URL,
            {"package_id": "ops_monitor", "key": "BACKUP_ALERT_TOKEN", "value": "plain-token-123"},
            format="json",
        )

        assert resp.status_code == 200 and resp.data["code"] == 1000
        assert resp.data["data"] == {"key": "BACKUP_ALERT_TOKEN", "value": MASK, "restart_required": False}
        row = SystemConfig.objects.get(key="BACKUP_ALERT_TOKEN")
        assert row.value != "plain-token-123"
        assert decrypt_setting_value("BACKUP_ALERT_TOKEN", row.value) == "plain-token-123"

    def test_mask_secret_keeps_existing_value(self, admin_client):
        SystemConfig.objects.create(
            key="BACKUP_ALERT_TOKEN",
            value=encrypt_setting_value("BACKUP_ALERT_TOKEN", "keep-me"),
            inherit=True,
            is_active=True,
        )

        resp = admin_client.post(
            SETTINGS_URL,
            {"package_id": "ops_monitor", "key": "BACKUP_ALERT_TOKEN", "value": MASK},
            format="json",
        )

        assert resp.status_code == 200 and resp.data["code"] == 1000
        assert resp.data["data"]["value"] == MASK
        row = SystemConfig.objects.get(key="BACKUP_ALERT_TOKEN")
        assert decrypt_setting_value("BACKUP_ALERT_TOKEN", row.value) == "keep-me"

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"package_id": "system", "key": "CSP_MODE"},
            {"package_id": "", "key": "CSP_MODE", "value": "enforce"},
            {"package_id": "system", "key": "  ", "value": "enforce"},
            {"key": "CSP_MODE", "value": "enforce"},
        ],
    )
    def test_missing_fields_return_code_1001(self, admin_client, payload):
        resp = admin_client.post(SETTINGS_URL, payload, format="json")

        assert resp.status_code == 200 and resp.data["code"] == 1001
        assert resp.data["detail"]

    @pytest.mark.parametrize("body", [["system"], "text", 123, None])
    def test_non_object_payload_returns_code_1001(self, admin_client, body):
        resp = admin_client.post(SETTINGS_URL, body, format="json")

        assert resp.status_code == 200 and resp.data["code"] == 1001
        assert resp.data["detail"]

    def test_unknown_package_returns_code_1001(self, admin_client):
        resp = admin_client.post(
            SETTINGS_URL,
            {"package_id": "no_such_package", "key": "CSP_MODE", "value": "enforce"},
            format="json",
        )

        assert resp.status_code == 200 and resp.data["code"] == 1001
        assert "no_such_package" in str(resp.data["detail"])

    def test_unknown_key_returns_code_1001(self, admin_client):
        resp = admin_client.post(
            SETTINGS_URL,
            {"package_id": "system", "key": "NO_SUCH_KEY", "value": "x"},
            format="json",
        )

        assert resp.status_code == 200 and resp.data["code"] == 1001
        assert "NO_SUCH_KEY" in str(resp.data["detail"])

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("MONITOR_RETENTION_DAYS", "not-an-int"),
            ("CSP_MODE", "bogus-mode"),
            ("CSP_MODE", 123),
        ],
    )
    def test_invalid_type_or_enum_returns_code_1001(self, admin_client, key, value):
        resp = admin_client.post(
            SETTINGS_URL,
            {"package_id": "ops_monitor" if key == "MONITOR_RETENTION_DAYS" else "system", "key": key, "value": value},
            format="json",
        )

        assert resp.status_code == 200 and resp.data["code"] == 1001
        assert resp.data["detail"]
        assert not SystemConfig.objects.filter(key=key).exists()


class TestPackageSettingsPermissions:
    @staticmethod
    def _grant(role, *menus):
        from django.core.cache import cache as django_cache

        role.menu.add(*menus)
        django_cache.clear()

    def test_routes_registered_as_shared_list_and_parent_fallback(self):
        from common.core import permission_meta
        from system.views.admin.config import SystemConfigViewSet  # noqa: F401

        assert "package-schemas" in permission_meta.SHARED_LIST_SUFFIXES
        assert "package-settings" in permission_meta.PARENT_FALLBACK_SUFFIXES

    def test_unauthenticated_denied(self, api_client):
        assert api_client.get(SCHEMAS_URL).status_code == 401
        assert api_client.post(SETTINGS_URL, {}, format="json").status_code == 401

    def test_normal_user_without_permission_denied(self, api_client, normal_user):
        api_client.force_authenticate(user=normal_user)

        assert api_client.get(SCHEMAS_URL).status_code == 403
        assert api_client.post(SETTINGS_URL, {}, format="json").status_code == 403

    def test_parent_list_permission_allows_reading_schemas(self, api_client, normal_user, role, menu_factory):
        menu = menu_factory("list:SystemConfig", path="api/system/config/system$", method="GET")
        self._grant(role, menu)
        api_client.force_authenticate(user=normal_user)

        resp = api_client.get(SCHEMAS_URL)

        assert resp.status_code == 200 and resp.data["code"] == 1000

    def test_read_permission_cannot_write_package_setting(self, api_client, normal_user, role, menu_factory):
        menu = menu_factory("list:SystemConfig", path="api/system/config/system$", method="GET")
        self._grant(role, menu)
        api_client.force_authenticate(user=normal_user)

        resp = api_client.post(
            SETTINGS_URL,
            {"package_id": "system", "key": "CSP_MODE", "value": "enforce"},
            format="json",
        )

        assert resp.status_code == 403
        assert not SystemConfig.objects.filter(key="CSP_MODE").exists()

    def test_own_permission_point_without_model_falls_back_to_parent_create(
        self, api_client, normal_user, role, menu_factory
    ):
        own = menu_factory(
            "savePackageSetting:SystemConfig",
            path="api/system/config/system/package-settings$",
            method="POST",
        )
        parent = menu_factory("create:SystemConfig", path="api/system/config/system$", method="POST")
        self._grant(role, own, parent)
        api_client.force_authenticate(user=normal_user)

        # 用枚举非法值验证权限层已放行（业务校验返回 1001，而非 403）；
        # 非超管写入仍受字段权限收敛约束（未授权字段时序列化器按 fail-closed 裁剪）
        resp = api_client.post(
            SETTINGS_URL,
            {"package_id": "system", "key": "CSP_MODE", "value": "bogus-mode"},
            format="json",
        )

        assert resp.status_code == 200 and resp.data["code"] == 1001
        assert not SystemConfig.objects.filter(key="CSP_MODE").exists()
