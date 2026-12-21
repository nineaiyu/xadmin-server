# -*- coding: utf-8 -*-
"""AI 动作标准扩展点注册（声明 / 运行期 / 插件贡献）守护。"""

import pytest

from ai.services.actions.ai_registry import (
    action_specs,
    register_action,
    reset_action_specs_cache,
)
from common.core.plugin.extension_points import get_extension_registry, reset_extension_points
from common.core.plugin.host_contributions import (
    HOST_ORIGIN_DECLARATION,
    HOST_ORIGIN_RUNTIME,
    host_contribution_id,
    host_contribution_origin,
)
from common.core.plugin.standard_points import AI_ACTION_POINT


class TestAiActionExtensionPointRegistry:
    def teardown_method(self):
        reset_action_specs_cache()

    def test_declared_actions_are_host_contributions_on_standard_point(self):
        specs = action_specs()
        key = "leave.submit"
        assert key in specs
        cid = host_contribution_id("ai.action", HOST_ORIGIN_DECLARATION, key)
        contribution = get_extension_registry().get(AI_ACTION_POINT, cid)
        assert contribution is not None
        assert host_contribution_origin(contribution) == HOST_ORIGIN_DECLARATION
        assert contribution.package == "ai"
        assert contribution.version == "1"
        assert contribution.metadata["kind"] == "ai.action"
        assert contribution.metadata["key"] == key
        assert contribution.metadata["origin"] == HOST_ORIGIN_DECLARATION
        assert contribution.provider is specs[key]

    def test_declared_actions_survive_extension_point_reset(self):
        specs = action_specs()
        reset_extension_points()
        assert "leave.submit" in action_specs()
        assert action_specs()["leave.submit"] is specs["leave.submit"]

    def test_runtime_action_is_host_contribution_and_removed_by_reset(self):
        spec = {"key": "unit.cap.ping", "label": "ping"}
        register_action(spec)
        cid = host_contribution_id("ai.action", HOST_ORIGIN_RUNTIME, "unit.cap.ping")
        contribution = get_extension_registry().get(AI_ACTION_POINT, cid)
        assert contribution is not None
        assert host_contribution_origin(contribution) == HOST_ORIGIN_RUNTIME
        assert contribution.metadata["origin"] == HOST_ORIGIN_RUNTIME
        assert action_specs()["unit.cap.ping"] is spec

        reset_action_specs_cache()
        assert get_extension_registry().get(AI_ACTION_POINT, cid) is None
        assert "unit.cap.ping" not in action_specs()
        # 重置后声明仍由内置安装器保留
        assert "leave.submit" in action_specs()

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
