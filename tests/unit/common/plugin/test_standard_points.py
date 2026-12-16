# -*- coding: utf-8 -*-
"""标准扩展点目录（common.core.plugin.standard_points）单元测试。"""

import json
import re

import pytest

from common.core.plugin.extension_points import (
    ExtensionPointError,
    ExtensionPointRegistry,
    ExtensionPointSpec,
    get_extension_registry,
)
from common.core.plugin.standard_points import (
    AI_ACTION_POINT,
    APPROVAL_BIZ_RENDERER_POINT,
    AUTH_POLICY_POINT,
    EXPORT_FORMATTER_POINT,
    HTTP_INTERCEPTOR_POINT,
    LIFECYCLE_HOOK_POINT,
    MENU_PROVIDER_POINT,
    NOTIFICATION_CHANNEL_POINT,
    SEARCH_PROVIDER_POINT,
    STANDARD_EXTENSION_POINTS,
    describe_standard_points,
    register_standard_points,
    restore_standard_point,
)

REQUIRED_POINTS = {
    LIFECYCLE_HOOK_POINT: ("core.lifecycle.hook", "isolate"),
    AUTH_POLICY_POINT: ("core.auth.policy", "collect"),
    SEARCH_PROVIDER_POINT: ("core.search.provider", "isolate"),
    EXPORT_FORMATTER_POINT: ("core.data.export_formatter", "isolate"),
    NOTIFICATION_CHANNEL_POINT: ("core.notification.channel", "isolate"),
    AI_ACTION_POINT: ("core.ai.action", "isolate"),
    APPROVAL_BIZ_RENDERER_POINT: ("core.approval.biz_renderer", "isolate"),
}
VERSION_RE = re.compile(r"^\d+(?:\.\d+)*$")


class TestStandardCatalog:
    def test_required_constants_and_mapping(self):
        assert len(STANDARD_EXTENSION_POINTS) >= 7
        for constant, (point_id, policy) in REQUIRED_POINTS.items():
            assert constant == point_id
            spec = STANDARD_EXTENSION_POINTS[point_id]
            assert isinstance(spec, ExtensionPointSpec)
            assert spec.point_id == point_id
            assert spec.error_policy == policy
            assert VERSION_RE.match(spec.version)
            assert spec.category
            assert spec.description
            json.dumps(dict(spec.metadata))

    def test_additional_standard_points(self):
        assert MENU_PROVIDER_POINT in STANDARD_EXTENSION_POINTS
        assert HTTP_INTERCEPTOR_POINT in STANDARD_EXTENSION_POINTS

    def test_standard_point_ids_are_unique_and_valid(self):
        ids = list(STANDARD_EXTENSION_POINTS)
        assert len(ids) == len(set(ids))
        for point_id in ids:
            assert re.match(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$", point_id)

    def test_standard_points_registered_in_default_registry_on_import(self):
        default = get_extension_registry()
        for point_id in STANDARD_EXTENSION_POINTS:
            assert default.get(point_id) == STANDARD_EXTENSION_POINTS[point_id]


class TestRegisterStandardPoints:
    def test_register_into_custom_registry_is_idempotent(self):
        reg = ExtensionPointRegistry()
        first = register_standard_points(reg)
        assert set(first) == set(STANDARD_EXTENSION_POINTS)
        assert [spec.point_id for spec in reg.list_points()] == sorted(STANDARD_EXTENSION_POINTS)
        for point_id, spec in STANDARD_EXTENSION_POINTS.items():
            assert reg.get(point_id) == spec

        reg.register(LIFECYCLE_HOOK_POINT, "unit.hook", lambda: "hook")
        register_standard_points(reg)
        register_standard_points(reg)
        assert [item.contribution_id for item in reg.list_contributions(LIFECYCLE_HOOK_POINT)] == ["unit.hook"]
        assert reg.get(LIFECYCLE_HOOK_POINT) == STANDARD_EXTENSION_POINTS[LIFECYCLE_HOOK_POINT]

    def test_register_preserves_contribution_when_restoring_definition(self):
        reg = ExtensionPointRegistry()
        register_standard_points(reg)
        reg.register(LIFECYCLE_HOOK_POINT, "unit.hook", lambda: "hook")
        reg.define(LIFECYCLE_HOOK_POINT, description="custom description", replace=True)
        summary = register_standard_points(reg)
        assert summary[LIFECYCLE_HOOK_POINT] == STANDARD_EXTENSION_POINTS[LIFECYCLE_HOOK_POINT]
        assert reg.get(LIFECYCLE_HOOK_POINT) == STANDARD_EXTENSION_POINTS[LIFECYCLE_HOOK_POINT]
        assert [item.contribution_id for item in reg.list_contributions(LIFECYCLE_HOOK_POINT)] == ["unit.hook"]

    def test_register_rejects_incompatible_restore_atomically(self):
        reg = ExtensionPointRegistry()
        register_standard_points(reg)
        reg.define(LIFECYCLE_HOOK_POINT, version="2", replace=True)
        reg.register(LIFECYCLE_HOOK_POINT, "unit.hook.v2", lambda: "hook", version="2")
        with pytest.raises(ExtensionPointError) as excinfo:
            register_standard_points(reg)
        assert excinfo.value.code == "version_incompatible"
        assert reg.get(LIFECYCLE_HOOK_POINT).version == "2"
        assert reg.list_contributions(LIFECYCLE_HOOK_POINT)[0].contribution_id == "unit.hook.v2"

    def test_restore_standard_point_unknown_and_idempotent(self):
        reg = ExtensionPointRegistry()
        assert restore_standard_point(reg, "core.unknown.point") is False
        assert restore_standard_point(reg, SEARCH_PROVIDER_POINT) is True
        assert restore_standard_point(reg, SEARCH_PROVIDER_POINT) is True
        assert reg.get(SEARCH_PROVIDER_POINT) == STANDARD_EXTENSION_POINTS[SEARCH_PROVIDER_POINT]

    def test_reset_to_builtins_restores_standard_points(self):
        reg = ExtensionPointRegistry()
        reg.define("unit.custom.point")
        reg.reset_to_builtins()
        assert reg.get("unit.custom.point") is None
        for point_id, spec in STANDARD_EXTENSION_POINTS.items():
            assert reg.get(point_id) == spec


class TestDescribeStandardPoints:
    def test_describe_is_json_friendly(self):
        summary = describe_standard_points()
        json.dumps(summary)
        assert set(summary) == set(STANDARD_EXTENSION_POINTS)
        assert list(summary) == sorted(summary)
        for point_id, item in summary.items():
            spec = STANDARD_EXTENSION_POINTS[point_id]
            assert item["version"] == spec.version
            assert item["category"] == spec.category
            assert item["description"] == spec.description
            assert item["error_policy"] == spec.error_policy
            assert item["metadata"] == dict(spec.metadata)

    def test_auth_policy_convention_documented(self):
        summary = describe_standard_points()[AUTH_POLICY_POINT]
        assert summary["error_policy"] == "collect"
        assert "decision_values" in summary["metadata"]
        assert "deny" in summary["metadata"]["decision_values"]
        assert "allow" in summary["metadata"]["decision_values"]
