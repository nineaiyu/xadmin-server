# -*- coding: utf-8 -*-
"""AI 动作 SPI 与统一能力注册表的一致性守护。"""

import pytest

from ai.services.actions.ai_registry import (
    AI_ACTION_CAPABILITY_PREFIX,
    action_specs,
    register_action,
    reset_action_specs_cache,
)
from common.core.capability import get_capability, get_capability_record, reset_capabilities


class TestAiActionCapabilityRegistry:
    def teardown_method(self):
        reset_action_specs_cache()

    def test_declared_actions_visible_in_capability_registry(self):
        specs = action_specs()
        key = "leave.submit"
        assert key in specs
        name = f"{AI_ACTION_CAPABILITY_PREFIX}{key}"
        assert get_capability(name) is specs[key]
        record = get_capability_record(name)
        assert record is not None
        assert record.version == "1"
        assert record.package == "ai"
        assert record.metadata["origin"] == "declaration"
        assert record.metadata["key"] == key

    def test_declared_actions_survive_global_runtime_reset(self):
        specs = action_specs()
        name = f"{AI_ACTION_CAPABILITY_PREFIX}leave.submit"
        reset_capabilities()
        assert get_capability(name) is specs["leave.submit"]

    def test_runtime_action_visible_and_removed_by_reset(self):
        spec = {"key": "unit.cap.ping", "label": "ping"}
        register_action(spec)
        name = f"{AI_ACTION_CAPABILITY_PREFIX}unit.cap.ping"
        assert get_capability(name) is spec
        record = get_capability_record(name)
        assert record is not None and record.metadata["origin"] == "runtime"
        assert "unit.cap.ping" in action_specs()

        reset_action_specs_cache()
        assert get_capability(name) is None
        assert "unit.cap.ping" not in action_specs()
        # 重置后声明镜像仍会按声明重建
        assert get_capability(f"{AI_ACTION_CAPABILITY_PREFIX}leave.submit") is not None

    def test_declared_duplicate_conflict_still_fails_fast(self):
        from django.core.exceptions import ImproperlyConfigured

        with pytest.raises(ImproperlyConfigured, match="声明文件"):
            register_action(type("Spec", (), {"key": "leave.submit"})())
