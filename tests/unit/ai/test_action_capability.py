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


class TestExtensionActionPoint:
    """标准扩展点 core.ai.action 的宿主消费点（action_specs 合并与执行）。"""

    @pytest.fixture(autouse=True)
    def _reset_extensions(self):
        from common.core.plugin.extension_points import reset_extension_points

        reset_extension_points()
        yield
        reset_extension_points()

    @staticmethod
    def _register(cid, provider, metadata, **kwargs):
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import AI_ACTION_POINT

        return get_extension_hub().register(AI_ACTION_POINT, cid, provider, metadata=metadata, **kwargs)

    def test_registered_action_is_merged_and_executable(self):
        seen = {}

        def handler(params, context=None):
            seen.update(params=params, context=context)
            return {"ok": True, "detail": "done", "data": {"echo": params}}

        self._register(
            "unit.plugin_action",
            handler,
            {
                "key": "plugin.echo",
                "label": "回显",
                "description": "扩展动作",
                "params": {"text": {"type": "string", "required": True}, "fixed": {"const": 1}},
            },
        )
        specs = action_specs()
        assert "plugin.echo" in specs
        spec = specs["plugin.echo"]
        assert spec.label == "回显"
        assert spec.required_visits == ()

        clean, error = spec.validate(None, {"text": "hi", "extra": "drop"})
        assert error is None
        assert clean == {"text": "hi", "fixed": 1}

        result = spec.execute(None, clean)
        assert result == {"ok": True, "detail": "done", "data": {"echo": {"text": "hi", "fixed": 1}}}
        assert seen["context"]["key"] == "plugin.echo"
        assert seen["context"]["contribution_id"] == "unit.plugin_action"

    def test_missing_required_param_is_reported(self):
        self._register(
            "unit.required_action",
            lambda params, context=None: None,
            {"key": "plugin.required", "params": {"name": {"required": True}}},
        )
        spec = action_specs()["plugin.required"]
        clean, error = spec.validate(None, {})
        assert clean == {}
        assert error and "name" in error

    def test_unregister_removes_action_immediately(self):
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import AI_ACTION_POINT

        self._register("unit.toggle_action", lambda params, context=None: None, {"key": "plugin.toggle"})
        assert "plugin.toggle" in action_specs()
        get_extension_hub().unregister(AI_ACTION_POINT, "unit.toggle_action")
        assert "plugin.toggle" not in action_specs()

    def test_conflict_with_declared_key_fails_fast(self):
        from django.core.exceptions import ImproperlyConfigured

        self._register("unit.conflict_action", lambda params, context=None: None, {"key": "leave.submit"})
        with pytest.raises(ImproperlyConfigured, match="冲突"):
            action_specs()

    def test_provider_exception_isolated_as_failure_result(self):
        def broken(params, context=None):
            raise RuntimeError("action boom")

        self._register("unit.broken_action", broken, {"key": "plugin.broken"})
        spec = action_specs()["plugin.broken"]
        result = spec.execute(None, {})
        assert result["ok"] is False
        assert result["detail"]
        assert "action boom" not in result["detail"]

    def test_invalid_result_is_failure_not_silent_success(self):
        self._register("unit.bad_result", lambda params, context=None: 42, {"key": "plugin.bad_result"})
        spec = action_specs()["plugin.bad_result"]
        assert spec.execute(None, {})["ok"] is False

    def test_no_contribution_keeps_builtin_registry(self):
        specs = action_specs()
        assert "leave.submit" in specs
        assert not any(key.startswith("plugin.") for key in specs)


class TestExtensionActionSandbox:
    @pytest.fixture(autouse=True)
    def _reset(self):
        from common.core.plugin.extension_points import reset_extension_points

        reset_extension_points()
        yield
        reset_extension_points()

    @staticmethod
    def _register(cid, provider, metadata, **kwargs):
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import AI_ACTION_POINT

        return get_extension_hub().register(AI_ACTION_POINT, cid, provider, metadata=metadata, **kwargs)

    def test_register_action_conflicts_with_extension_contribution(self):
        from django.core.exceptions import ImproperlyConfigured

        self._register("unit.runtime_conflict_action", lambda params, context=None: None, {"key": "plugin.rt_conflict"})
        with pytest.raises(ImproperlyConfigured, match="扩展点 core.ai.action"):
            register_action(type("Spec", (), {"key": "plugin.rt_conflict"})())

    def test_extension_action_sandbox_timeout_returns_failure(self, monkeypatch):
        import time

        from common.core.plugin.sandbox import SandboxManager, SandboxPolicy

        entered = []

        def slow(params, context=None):
            entered.append(1)
            time.sleep(0.2)
            return {"ok": True, "detail": "late"}

        self._register("unit.slow_action", slow, {"key": "plugin.slow"})
        manager = SandboxManager(SandboxPolicy(timeout_ms=20, circuit_breaker_threshold=5))
        monkeypatch.setattr("common.core.plugin.sandbox.get_sandbox_manager", lambda: manager)
        monkeypatch.setattr(
            "common.core.plugin.hub.ExtensionHub._policy_for_point",
            lambda self, point_id: SandboxPolicy(timeout_ms=20, circuit_breaker_threshold=5),
        )
        try:
            result = action_specs()["plugin.slow"].execute(None, {})
            assert result["ok"] is False
            assert entered == [1]
        finally:
            manager.shutdown(wait=False)

    def test_extension_action_circuit_breaker_stops_repeated_broken_calls(self, monkeypatch):
        from common.core.plugin.sandbox import SandboxManager, SandboxPolicy

        calls = []

        def broken(params, context=None):
            calls.append(1)
            raise RuntimeError("action boom")

        self._register("unit.circuit_action", broken, {"key": "plugin.circuit"})
        manager = SandboxManager(SandboxPolicy(timeout_ms=1000, circuit_breaker_threshold=1, reset_ms=60000))
        monkeypatch.setattr("common.core.plugin.sandbox.get_sandbox_manager", lambda: manager)
        monkeypatch.setattr(
            "common.core.plugin.hub.ExtensionHub._policy_for_point",
            lambda self, point_id: SandboxPolicy(timeout_ms=1000, circuit_breaker_threshold=1, reset_ms=60000),
        )
        try:
            spec = action_specs()["plugin.circuit"]
            assert spec.execute(None, {})["ok"] is False
            assert spec.execute(None, {})["ok"] is False
            assert len(calls) == 1
        finally:
            manager.shutdown(wait=False)
