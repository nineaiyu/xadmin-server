# -*- coding: utf-8 -*-
"""统一扩展门面（common.core.plugin.hub）单元测试。"""

import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from common.core.capability import get_capability, unregister_capability
from common.core.plugin.extension_points import (
    ExtensionPointError,
    ExtensionPointRegistry,
    get_extension_registry,
)
from common.core.plugin.hub import ExtensionHub, get_extension_hub
from common.core.plugin.standard_points import (
    AUTH_POLICY_POINT,
    SEARCH_PROVIDER_POINT,
    STANDARD_EXTENSION_POINTS,
)

POINT = "unit.hub.point"


@pytest.fixture
def registry():
    reg = ExtensionPointRegistry()
    reg.define(POINT, category="demo", description="hub unit test point")
    return reg


class _FakeResult:
    def __init__(self, ok, value=None, error=""):
        self.ok = ok
        self.value = value
        self.error = error


class _FakeSandboxManager:
    def __init__(self):
        self.calls = []

    def execute(self, key, fn, *args, **kwargs):
        self.calls.append(key)
        kwargs.pop("policy", None)
        if getattr(fn, "__name__", "") == "boom":
            return _FakeResult(False, error="sandbox failed")
        return _FakeResult(True, fn(*args, **kwargs))


class _ElapsedResult(_FakeResult):
    def __init__(self, ok, value=None, error="", elapsed_ms=0.0):
        super().__init__(ok, value=value, error=error)
        self.elapsed_ms = elapsed_ms


class _TimedSandboxManager:
    def __init__(self, elapsed_ms=0.0):
        self.elapsed_ms = elapsed_ms
        self.calls = []

    def execute(self, key, fn, *args, **kwargs):
        self.calls.append(key)
        kwargs.pop("policy", None)
        return _ElapsedResult(True, fn(*args, **kwargs), elapsed_ms=self.elapsed_ms)


class TestRegisterAndCall:
    def test_register_call_unregister(self, registry):
        hub = ExtensionHub(registry=registry)
        contribution = hub.register(POINT, "hub.one", lambda value: value * 2, priority=1)
        assert contribution.contribution_id == "hub.one"
        report = hub.call(POINT, 2)
        assert report.results == (4,)
        assert hub.describe(POINT)["contributions"][0]["contribution_id"] == "hub.one"
        assert hub.unregister(POINT, "hub.one") is True
        assert hub.unregister(POINT, "hub.one") is False
        assert hub.call(POINT, 2).results == ()

    def test_register_duplicate_and_replace(self, registry):
        hub = ExtensionHub(registry=registry)
        hub.register(POINT, "hub.one", lambda: "first")
        with pytest.raises(ExtensionPointError, match="already registered"):
            hub.register(POINT, "hub.one", lambda: "second")
        hub.register(POINT, "hub.one", lambda: "second", replace=True)
        assert hub.call(POINT).results == ("second",)

    def test_call_first_and_chain_forward_context_and_executor(self, registry):
        hub = ExtensionHub(registry=registry)
        seen = []

        def first(value, context=None):
            seen.append(context)
            return None if context == "skip" else value + 1

        def second(value, context=None):
            seen.append(context)
            return value * 10

        hub.register(POINT, "first", first, priority=2)
        hub.register(POINT, "second", second, priority=1)
        calls = []

        def executor(provider, *args, **kwargs):
            calls.append(provider.__name__)
            return provider(*args, **kwargs)

        assert hub.call_first(POINT, 1, context="hit", executor=executor) == 2
        value, report = hub.chain(POINT, 1, context="hit", executor=executor)
        assert value == 20
        assert report.degraded is False
        assert seen == ["hit", "hit", "hit"]
        assert calls == ["first", "first", "second"]


class TestSandboxManager:
    def test_sandbox_manager_builds_default_executor(self, registry):
        manager = _FakeSandboxManager()
        hub = ExtensionHub(registry=registry, sandbox_manager=manager)
        hub.register(POINT, "ok", lambda value: f"ok:{value}")
        report = hub.call(POINT, "v")
        assert report.results == ("ok:v",)
        assert manager.calls == ["extension.unit.hub.point.ok"]

    def test_sandbox_failure_is_isolated(self, registry):
        manager = _FakeSandboxManager()
        hub = ExtensionHub(registry=registry, sandbox_manager=manager)

        def boom():
            return "never"

        hub.register(POINT, "boom", boom, priority=1)
        hub.register(POINT, "ok", lambda: "ok", priority=0)
        report = hub.call(POINT)
        assert report.results == ("ok",)
        assert report.degraded is True
        assert report.failures[0].contribution_id == "boom"
        assert "sandbox failed" in report.failures[0].message

    def test_explicit_executor_overrides_sandbox_manager(self, registry):
        manager = _FakeSandboxManager()
        hub = ExtensionHub(registry=registry, sandbox_manager=manager)
        hub.register(POINT, "ok", lambda: "ok")
        calls = []

        def executor(provider, *args, **kwargs):
            calls.append(provider)
            return provider(*args, **kwargs)

        assert hub.call(POINT, executor=executor).results == ("ok",)
        assert len(calls) == 1
        assert manager.calls == []


class TestExecutionPolicy:
    def test_circuit_breaker_is_isolated_per_contribution(self, registry):
        from common.core.plugin.sandbox import SandboxManager, SandboxPolicy

        manager = SandboxManager(SandboxPolicy(timeout_ms=1000, circuit_breaker_threshold=2))
        hub = ExtensionHub(registry=registry, sandbox_manager=manager)

        def broken():
            raise RuntimeError("provider boom")

        hub.register(POINT, "bad", broken)
        hub.register(POINT, "good", lambda: "ok")
        for _ in range(3):
            report = hub.call(POINT)
            assert report.results == ("ok",)
        assert manager.breaker.state(f"extension.{POINT}.bad") == "open"
        assert manager.breaker.state(f"extension.{POINT}.good") == "closed"

    def test_inline_execution_bypasses_sandbox(self):
        registry = ExtensionPointRegistry()
        registry.define(POINT, metadata={"execution": {"executor": "inline", "timeoutMs": 100}})

        class _ExplodingManager:
            def execute(self, *args, **kwargs):
                raise AssertionError("inline 点不应走沙箱")

        hub = ExtensionHub(registry=registry, sandbox_manager=_ExplodingManager())
        assert hub._resolve_executor(None, POINT) is None  # noqa: SLF001 核验 inline 点直连执行
        hub.register(POINT, "direct", lambda value: f"inline:{value}")
        assert hub.call(POINT, "v").results == ("inline:v",)
        assert hub.call_first(POINT, "v") == "inline:v"
        assert hub.call_contribution(POINT, "direct", "v") == "inline:v"

    def test_point_policy_timeout_is_enforced(self):
        from common.core.plugin.sandbox import SandboxManager

        registry = ExtensionPointRegistry()
        registry.define(
            POINT,
            metadata={
                "execution": {
                    "executor": "hub",
                    "timeoutMs": 30,
                    "maxConcurrency": 2,
                    "circuitBreaker": 5,
                    "breakerScope": "contribution",
                }
            },
        )
        manager = SandboxManager()
        hub = ExtensionHub(registry=registry, sandbox_manager=manager)
        policy = hub._policy_for_point(POINT)  # noqa: SLF001 核验按点策略解析
        assert policy.timeout_ms == 30
        assert policy.max_concurrency == 2

        def slow():
            time.sleep(0.2)
            return "late"

        hub.register(POINT, "slow", slow)
        try:
            report = hub.call(POINT)
            assert report.failures
            assert "超时" in report.failures[0].message
        finally:
            manager.shutdown(wait=False)

    def test_standard_points_policy_comes_from_metadata(self):
        hub = ExtensionHub(sandbox_manager=None)
        assert hub._policy_for_point(SEARCH_PROVIDER_POINT).timeout_ms == 800  # noqa: SLF001
        auth_policy = hub._policy_for_point(AUTH_POLICY_POINT)  # noqa: SLF001
        assert auth_policy.timeout_ms == 1000
        assert auth_policy.max_concurrency == 8
        for point_id in STANDARD_EXTENSION_POINTS:
            execution = STANDARD_EXTENSION_POINTS[point_id].metadata["execution"]
            assert hub._policy_for_point(point_id).timeout_ms == execution["timeoutMs"]  # noqa: SLF001

    def test_point_metadata_circuit_breaker_threshold_is_enforced(self):
        from common.core.plugin.sandbox import SandboxManager

        registry = ExtensionPointRegistry()
        registry.define(
            POINT,
            metadata={"execution": {"executor": "hub", "timeoutMs": 1000, "circuitBreaker": 1, "resetMs": 100}},
        )
        manager = SandboxManager()  # 管理器默认 threshold=5：点级 metadata 的 1 必须生效
        hub = ExtensionHub(registry=registry, sandbox_manager=manager)
        calls = []

        def broken():
            calls.append(1)
            raise RuntimeError("provider boom")

        hub.register(POINT, "bad", broken)
        try:
            first = hub.call(POINT)
            assert first.failures
            assert manager.breaker.state(f"extension.{POINT}.bad") == "open"

            second = hub.call(POINT)
            assert second.failures
            assert len(calls) == 1
            assert "熔断" in second.failures[0].message
        finally:
            manager.shutdown(wait=False)

    def test_custom_executor_receives_contribution_id(self, registry):
        hub = ExtensionHub(registry=registry, sandbox_manager=None)
        hub.register(POINT, "alpha", lambda value: value + 1, priority=2)
        hub.register(POINT, "beta", lambda value: value * 2, priority=1)
        seen = []

        def executor(provider, *args, contribution_id="", **kwargs):
            seen.append(contribution_id)
            return provider(*args, **kwargs)

        assert hub.call(POINT, 1, executor=executor).results == (2, 2)
        assert seen == ["alpha", "beta"]
        seen.clear()
        assert hub.call_first(POINT, 1, executor=executor) == 2
        assert seen == ["alpha"]
        seen.clear()
        value, _report = hub.chain(POINT, 1, executor=executor)
        assert value == 4
        assert seen == ["alpha", "beta"]
        seen.clear()
        assert hub.call_contribution(POINT, "beta", 3, executor=executor) == 6
        assert seen == ["beta"]

    def test_legacy_executor_without_contribution_id_still_works(self, registry):
        hub = ExtensionHub(registry=registry, sandbox_manager=None)
        hub.register(POINT, "plain", lambda value: value * 3)
        calls = []

        def legacy_executor(provider, *args, **kwargs):
            value = provider(*args, **kwargs)
            calls.append(value)
            return value

        assert hub.call(POINT, 2, executor=legacy_executor).results == (6,)
        assert hub.call_contribution(POINT, "plain", 4, executor=legacy_executor) == 12
        assert calls == [6, 12]

    def test_slow_call_logs_warning(self, registry, caplog):
        manager = _TimedSandboxManager(elapsed_ms=1500.0)
        hub = ExtensionHub(registry=registry, sandbox_manager=manager)
        hub.register(POINT, "slowish", lambda: "ok")
        with caplog.at_level("WARNING"):
            report = hub.call(POINT)
        assert report.results == ("ok",)
        assert manager.calls == [f"extension.{POINT}.slowish"]
        assert any("slowish" in record.getMessage() and "1500" in record.getMessage() for record in caplog.records)


class TestExecutionStateCleanup:
    KEY = f"extension.{POINT}"

    def test_unregister_discards_contribution_execution_state(self, registry):
        from common.core.plugin.sandbox import SandboxManager, SandboxPolicy

        manager = SandboxManager(SandboxPolicy(timeout_ms=1000, circuit_breaker_threshold=1, reset_ms=60000))
        hub = ExtensionHub(registry=registry, sandbox_manager=manager)
        try:

            def broken():
                raise RuntimeError("provider boom")

            hub.register(POINT, "bad", broken)
            assert hub.call(POINT).failures
            key = f"{self.KEY}.bad"
            assert manager.breaker.state(key) == "open"

            assert hub.unregister(POINT, "bad") is True
            snapshot = manager.health_snapshot()
            assert key not in snapshot["circuits"]
            assert snapshot["inprocess"]["executed"] == 0
            assert snapshot["inprocess"]["failed"] == 0
            assert all(bucket != key for bucket, _limit in manager._inprocess._gate._semaphores)  # noqa: SLF001
        finally:
            manager.shutdown(wait=False)

    def test_register_replace_clears_old_execution_state(self, registry):
        from common.core.plugin.sandbox import SandboxManager, SandboxPolicy

        manager = SandboxManager(SandboxPolicy(timeout_ms=1000, circuit_breaker_threshold=1, reset_ms=60000))
        hub = ExtensionHub(registry=registry, sandbox_manager=manager)
        try:

            def broken():
                raise RuntimeError("provider boom")

            hub.register(POINT, "replace_me", broken)
            assert hub.call(POINT).failures
            key = f"{self.KEY}.replace_me"
            assert manager.breaker.state(key) == "open"

            hub.register(POINT, "replace_me", lambda: "fresh", replace=True)
            assert manager.breaker.state(key) == "closed"
            assert key not in manager.breaker.snapshot()
            assert hub.call(POINT).results == ("fresh",)
        finally:
            manager.shutdown(wait=False)

    def test_discard_extension_execution_state_clears_global_manager_state(self):
        from common.core.plugin.hub import discard_extension_execution_state
        from common.core.plugin.sandbox import get_sandbox_manager, reset_sandbox_manager

        reset_sandbox_manager()
        try:
            manager = get_sandbox_manager()
            key = f"{self.KEY}.global"
            assert manager.execute(key, lambda: 1).ok is True
            manager.breaker.configure(key, threshold=1, reset_ms=60000)
            manager.breaker.record_failure(key)
            assert manager.breaker.state(key) == "open"
            assert manager.health_snapshot()["inprocess"]["executed"] == 1

            assert discard_extension_execution_state(POINT, "global") is True
            snapshot = manager.health_snapshot()
            assert snapshot["circuits"] == {}
            assert snapshot["inprocess"]["executed"] == 0
            assert all(bucket != key for bucket, _limit in manager._inprocess._gate._semaphores)  # noqa: SLF001
        finally:
            reset_sandbox_manager()


class TestCapabilities:
    def test_provide_and_get_capability(self, registry):
        hub = ExtensionHub(registry=registry)
        name = "unit.hub.capability"
        provider = lambda: "cap"  # noqa: E731
        try:
            assert (
                hub.provide_capability(name, provider, version="1", package="unit.hub", metadata={"k": "v"}) is provider
            )
            assert hub.get_capability(name) is provider
            assert get_capability(name) is provider
            assert hub.get_capability("unit.hub.missing", default="fallback") == "fallback"
        finally:
            unregister_capability(name)


class TestSingletonAndSdk:
    def test_get_extension_hub_is_singleton(self):
        hub = get_extension_hub()
        assert get_extension_hub() is hub
        assert isinstance(hub, ExtensionHub)
        assert hub.registry is get_extension_registry()

    def test_get_extension_hub_is_thread_safe(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            hubs = list(pool.map(lambda _: get_extension_hub(), range(16)))
        assert all(item is hubs[0] for item in hubs)

    def test_sdk_exports_same_objects(self):
        import xadmin.sdk as sdk

        import common.core.plugin.hub as hub_module
        import common.plugin_sdk as plugin_sdk

        for name in ("ExtensionHub", "get_extension_hub", "STABLE_EXTENSION_POINTS"):
            assert getattr(sdk, name) is getattr(plugin_sdk, name)
        assert sdk.ExtensionHub is hub_module.ExtensionHub
        assert sdk.get_extension_hub is hub_module.get_extension_hub
