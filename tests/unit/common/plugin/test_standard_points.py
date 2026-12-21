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
    STABLE_EXTENSION_POINTS,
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

    def test_stability_grades(self):
        stable = {
            LIFECYCLE_HOOK_POINT,
            SEARCH_PROVIDER_POINT,
            MENU_PROVIDER_POINT,
            APPROVAL_BIZ_RENDERER_POINT,
            HTTP_INTERCEPTOR_POINT,
            AUTH_POLICY_POINT,
            EXPORT_FORMATTER_POINT,
            AI_ACTION_POINT,
            NOTIFICATION_CHANNEL_POINT,
        }
        for point_id in stable:
            assert STANDARD_EXTENSION_POINTS[point_id].stability == "stable"
        experimental = set(STANDARD_EXTENSION_POINTS) - stable
        assert experimental == set()
        for point_id in experimental:
            assert STANDARD_EXTENSION_POINTS[point_id].stability == "experimental"
        assert STABLE_EXTENSION_POINTS == stable

    def test_lifecycle_hook_registers_consumer(self):
        consumers = STANDARD_EXTENSION_POINTS[LIFECYCLE_HOOK_POINT].metadata["consumers"]
        assert consumers == ["common.core.plugin.lifecycle_events"]

    def test_wired_standard_points_register_consumers(self):
        assert STANDARD_EXTENSION_POINTS[SEARCH_PROVIDER_POINT].metadata["consumers"] == [
            "system.search.run_global_search"
        ]
        assert STANDARD_EXTENSION_POINTS[MENU_PROVIDER_POINT].metadata["consumers"] == [
            "system.views.user.routes.UserRoutesAPIView"
        ]
        assert STANDARD_EXTENSION_POINTS[APPROVAL_BIZ_RENDERER_POINT].metadata["consumers"] == [
            "approval.services.approval_flow.biz.biz_summary"
        ]
        assert STANDARD_EXTENSION_POINTS[HTTP_INTERCEPTOR_POINT].metadata["consumers"] == [
            "server.middleware.RuntimePluginHttpInterceptorMiddleware"
        ]
        assert STANDARD_EXTENSION_POINTS[AUTH_POLICY_POINT].metadata["consumers"] == [
            "common.core.permission.IsAuthenticated"
        ]
        assert STANDARD_EXTENSION_POINTS[AI_ACTION_POINT].metadata["consumers"] == [
            "ai.services.actions.ai_registry.action_specs"
        ]
        export_consumers = STANDARD_EXTENSION_POINTS[EXPORT_FORMATTER_POINT].metadata["consumers"]
        assert "common.core.modelset.import_export.streaming.render_custom_export_response" in export_consumers
        assert "task.services._export.export_file_suffix" in export_consumers
        assert "task.services._export.mime_type_for" in export_consumers

    def test_newly_wired_points_contract_metadata(self):
        http_meta = STANDARD_EXTENSION_POINTS[HTTP_INTERCEPTOR_POINT].metadata
        assert http_meta["context_keys"] == ["phase", "response"]
        assert http_meta["phase_values"] == ["request", "response"]

        auth_meta = STANDARD_EXTENSION_POINTS[AUTH_POLICY_POINT].metadata
        assert auth_meta["context_keys"] == ["request", "view"]

        export_meta = STANDARD_EXTENSION_POINTS[EXPORT_FORMATTER_POINT].metadata
        assert export_meta["metadata_keys"] == ["format", "mime", "suffix"]
        assert "rows" in export_meta["dataset_schema"]

        ai_meta = STANDARD_EXTENSION_POINTS[AI_ACTION_POINT].metadata
        assert "key" in ai_meta["metadata_keys"]
        assert "params" in ai_meta["metadata_keys"]
        assert "result" in ai_meta["result_schema"]

    def test_approval_biz_renderer_contract_metadata(self):
        metadata = STANDARD_EXTENSION_POINTS[APPROVAL_BIZ_RENDERER_POINT].metadata
        assert metadata["metadata_keys"] == ["biz_type"]
        assert metadata["context_keys"] == ["biz_type"]
        assert "summary" in metadata["result_schema"]

    def test_notification_channel_contract_metadata(self):
        metadata = STANDARD_EXTENSION_POINTS[NOTIFICATION_CHANNEL_POINT].metadata
        assert metadata["contract"] == "provider(notice, context=None)"
        assert metadata["metadata_keys"] == [
            "code",
            "label",
            "renderer",
            "html",
            "account_field",
            "enable_setting",
            "user_selectable",
        ]
        assert metadata["context_keys"] == ["code", "message_type", "contribution_id"]
        assert set(metadata["notice_schema"]) == {"users", "message_type", "msg", "code"}
        consumers = metadata["consumers"]
        assert "notifications.backends.specs.all_channel_specs" in consumers
        assert "notifications.backends.resolve_backend" in consumers
        assert "notifications.notifications.Message.get_backend_msg_mapper" in consumers
        assert "notifications.notifications.Message.send_msg" in consumers

    def test_standard_point_ids_are_unique_and_valid(self):
        ids = list(STANDARD_EXTENSION_POINTS)
        assert len(ids) == len(set(ids))
        for point_id in ids:
            assert re.match(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$", point_id)

    def test_standard_points_registered_in_default_registry_on_import(self):
        default = get_extension_registry()
        for point_id in STANDARD_EXTENSION_POINTS:
            assert default.get(point_id) == STANDARD_EXTENSION_POINTS[point_id]

    def test_all_standard_points_declare_execution_policy(self):
        expected = {
            LIFECYCLE_HOOK_POINT: (5000, 4),
            AUTH_POLICY_POINT: (1000, 8),
            SEARCH_PROVIDER_POINT: (800, 4),
            EXPORT_FORMATTER_POINT: (60000, 2),
            NOTIFICATION_CHANNEL_POINT: (10000, 4),
            AI_ACTION_POINT: (30000, 4),
            APPROVAL_BIZ_RENDERER_POINT: (3000, 4),
            MENU_PROVIDER_POINT: (3000, 4),
            HTTP_INTERCEPTOR_POINT: (2000, 4),
        }
        assert set(expected) == set(STANDARD_EXTENSION_POINTS)
        for point_id, (timeout_ms, max_concurrency) in expected.items():
            execution = STANDARD_EXTENSION_POINTS[point_id].metadata["execution"]
            assert execution["executor"] == "hub"
            assert set(execution) == {
                "executor",
                "timeout_ms",
                "max_concurrency",
                "circuit_breaker_threshold",
                "breaker_scope",
            }
            assert execution["timeout_ms"] == timeout_ms
            assert execution["max_concurrency"] == max_concurrency
            assert execution["circuit_breaker_threshold"] == 5
            assert execution["breaker_scope"] == "contribution"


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

    def test_restore_standard_point_carries_stability(self):
        reg = ExtensionPointRegistry()
        register_standard_points(reg)
        reg.define(LIFECYCLE_HOOK_POINT, stability="experimental", replace=True)
        assert reg.get(LIFECYCLE_HOOK_POINT).stability == "experimental"
        assert restore_standard_point(reg, LIFECYCLE_HOOK_POINT) is True
        assert reg.get(LIFECYCLE_HOOK_POINT).stability == "stable"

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
            assert item["stability"] == spec.stability
            assert item["metadata"] == dict(spec.metadata)

    def test_auth_policy_convention_documented(self):
        summary = describe_standard_points()[AUTH_POLICY_POINT]
        assert summary["error_policy"] == "collect"
        assert "decision_values" in summary["metadata"]
        assert "deny" in summary["metadata"]["decision_values"]
        assert "allow" in summary["metadata"]["decision_values"]
