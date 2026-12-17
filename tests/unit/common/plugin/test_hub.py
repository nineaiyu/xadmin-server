# -*- coding: utf-8 -*-
"""统一扩展门面（common.core.plugin.hub）单元测试。"""

from concurrent.futures import ThreadPoolExecutor

import pytest

from common.core.capability import get_capability, unregister_capability
from common.core.plugin.extension_points import (
    ExtensionPointError,
    ExtensionPointRegistry,
    get_extension_registry,
)
from common.core.plugin.hub import ExtensionHub, get_extension_hub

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
        if getattr(fn, "__name__", "") == "boom":
            return _FakeResult(False, error="sandbox failed")
        return _FakeResult(True, fn(*args, **kwargs))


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
        assert manager.calls == ["extension.hub"]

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
