# -*- coding: utf-8 -*-
"""动态扩展点注册表（common.core.plugin.extension_points）单元测试。

覆盖声明 / 校验 / 别名 / 贡献登记与替换 / 版本适配 / 批量清理 / 优先级 /
故障隔离 / fail_fast / executor / context / call_first / chain / reset。
"""

import gc
import json
import weakref
from concurrent.futures import ThreadPoolExecutor

import pytest

from common.core.plugin.extension_point_models import _accepts_context
from common.core.plugin.extension_points import (
    ExtensionCallReport,
    ExtensionContribution,
    ExtensionFailure,
    ExtensionPointError,
    ExtensionPointRegistry,
    ExtensionPointSpec,
    _accepts_contribution_id,
    get_extension_registry,
    reset_extension_points,
)

POINT = "unit.demo.point"
OTHER_POINT = "unit.demo.other"


@pytest.fixture
def registry():
    reg = ExtensionPointRegistry()
    reg.define(POINT, category="demo", description="unit test point")
    return reg


class TestDefine:
    def test_define_and_get(self, registry):
        assert registry.resolve_point_id(POINT) == POINT
        spec = registry.get(POINT)
        assert isinstance(spec, ExtensionPointSpec)
        assert spec.version == "1" and spec.error_policy == "isolate"
        assert registry.get(POINT, "missing") is None
        assert registry.get("unit.unknown.point") is None

    def test_define_validation(self):
        reg = ExtensionPointRegistry()
        for bad in ("nodot", "Upper.point", "a..b", "a.b.", ".a.b", "1a.b", "", None, 123):
            with pytest.raises(ExtensionPointError, match="invalid"):
                reg.define(bad)
        with pytest.raises(ExtensionPointError, match="invalid"):
            reg.define(POINT, version="v1")
        with pytest.raises(ExtensionPointError, match="error_policy"):
            reg.define(POINT, error_policy="explode")
        with pytest.raises(TypeError, match="mapping"):
            reg.define(POINT, metadata=[("k", "v")])  # type: ignore[arg-type]
        assert reg.list_points() == []

    def test_duplicate_define_fails_fast_and_replace_preserves_contributions(self, registry):
        registry.register(POINT, "contrib.one", lambda: 1)
        with pytest.raises(ExtensionPointError, match="already defined") as excinfo:
            registry.define(POINT, version="2")
        assert excinfo.value.code == "point_exists"
        spec = registry.define(POINT, version="1", description="updated", replace=True)
        assert spec.description == "updated"
        assert [item.contribution_id for item in registry.list_contributions(POINT)] == ["contrib.one"]

    def test_replace_with_incompatible_version_is_rejected_atomically(self, registry):
        registry.register(POINT, "contrib.one", lambda: 1, version="1")
        with pytest.raises(ExtensionPointError) as excinfo:
            registry.define(POINT, version="2", replace=True)
        assert excinfo.value.code == "version_incompatible"
        assert registry.get(POINT).version == "1"
        assert registry.get(POINT, "contrib.one") is not None

    def test_stability_defaults_and_validation(self):
        reg = ExtensionPointRegistry()
        assert reg.define(POINT).stability == "experimental"
        assert reg.define(OTHER_POINT, stability="stable").stability == "stable"
        assert reg.define("unit.demo.internal", stability="internal").stability == "internal"
        for bad in ("beta", "", None, 1):
            with pytest.raises(ExtensionPointError) as excinfo:
                reg.define("unit.demo.bad", stability=bad)  # type: ignore[arg-type]
            assert excinfo.value.code == "invalid_stability"
        with pytest.raises(ExtensionPointError) as excinfo:
            ExtensionPointSpec("unit.demo.direct", stability="beta")
        assert excinfo.value.code == "invalid_stability"
        assert reg.get("unit.demo.bad") is None


class TestAliases:
    def test_alias_resolves_for_registry_queries(self, registry):
        assert registry.define_alias("unit.legacy.point", POINT) == POINT
        assert registry.resolve_point_id("unit.legacy.point") == POINT
        assert registry.list_aliases() == {"unit.legacy.point": POINT}
        assert registry.list_points() == [registry.get(POINT)]

    def test_alias_chain_and_registration_routes_to_canonical(self, registry):
        registry.define_alias("unit.legacy.one", POINT)
        registry.define_alias("unit.legacy.two", "unit.legacy.one")
        assert registry.resolve_point_id("unit.legacy.two") == POINT
        contribution = registry.register("unit.legacy.two", "contrib.alias", lambda: "ok")
        assert contribution.point_id == POINT
        assert registry.get(POINT, "contrib.alias") is not None
        assert registry.get("unit.legacy.two", "contrib.alias") is not None
        assert registry.call("unit.legacy.one").results == ("ok",)
        assert registry.list_points() == [registry.get(POINT)]

    def test_alias_conflicts_and_missing_target(self, registry):
        with pytest.raises(ExtensionPointError) as excinfo:
            registry.define_alias(POINT, POINT)
        assert excinfo.value.code == "alias_conflict"
        with pytest.raises(ExtensionPointError) as excinfo:
            registry.define_alias("unit.legacy.point", "unit.missing.point")
        assert excinfo.value.code == "unknown_point"
        registry.define_alias("unit.legacy.point", POINT)
        with pytest.raises(ExtensionPointError) as excinfo:
            registry.define_alias("unit.legacy.point", POINT)
        assert excinfo.value.code == "alias_exists"
        with pytest.raises(ExtensionPointError) as excinfo:
            registry.define("unit.legacy.point")
        assert excinfo.value.code == "alias_conflict"

    def test_resolve_unknown_point_raises(self, registry):
        with pytest.raises(ExtensionPointError) as excinfo:
            registry.resolve_point_id("unit.missing.point")
        assert excinfo.value.code == "unknown_point"


class TestRegister:
    def test_register_requires_defined_point(self):
        reg = ExtensionPointRegistry()
        with pytest.raises(ExtensionPointError) as excinfo:
            reg.register(POINT, "contrib", lambda: 1)
        assert excinfo.value.code == "unknown_point"

    def test_register_validation(self, registry):
        for bad in ("", "Bad", "-bad", "bad id", None):
            with pytest.raises(ExtensionPointError, match="invalid"):
                registry.register(POINT, bad, lambda: 1)
        with pytest.raises(TypeError, match="callable"):
            registry.register(POINT, "contrib", "not-callable")  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="priority"):
            registry.register(POINT, "contrib", lambda: 1, priority="high")  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="priority"):
            registry.register(POINT, "contrib", lambda: 1, priority=True)
        with pytest.raises(TypeError, match="package"):
            registry.register(POINT, "contrib", lambda: 1, package=123)  # type: ignore[arg-type]
        with pytest.raises(ExtensionPointError, match="invalid"):
            registry.register(POINT, "contrib", lambda: 1, version="v1")
        with pytest.raises(TypeError, match="mapping"):
            registry.register(POINT, "contrib", lambda: 1, metadata=["x"])  # type: ignore[arg-type]

    def test_duplicate_contribution_and_replace(self, registry):
        first = registry.register(POINT, "contrib.one", lambda: "first", priority=1)
        assert isinstance(first, ExtensionContribution)
        with pytest.raises(ExtensionPointError) as excinfo:
            registry.register(POINT, "contrib.one", lambda: "second")
        assert excinfo.value.code == "duplicate_contribution"
        second = registry.register(POINT, "contrib.one", lambda: "second", priority=5, replace=True)
        assert second.provider() == "second"
        assert registry.call(POINT).results == ("second",)

    def test_register_many_supports_mappings_contributions_and_pairs(self, registry):
        registered = registry.register_many(
            POINT,
            [
                {"contribution_id": "map.one", "provider": lambda: "map", "priority": 2},
                ExtensionContribution(point_id=POINT, contribution_id="obj.one", provider=lambda: "obj", priority=1),
                ("tuple.one", lambda: "tuple"),
            ],
        )
        assert {item.contribution_id for item in registered} == {"map.one", "obj.one", "tuple.one"}
        with pytest.raises(TypeError, match="requires"):
            registry.register_many(POINT, [{"contributor": "x"}])
        with pytest.raises(TypeError, match="unsupported"):
            registry.register_many(POINT, [123])

    def test_unregister_and_package_cleanup(self, registry):
        registry.define(OTHER_POINT)
        registry.register(POINT, "contrib.one", lambda: 1, package="pkg.alpha")
        registry.register(POINT, "contrib.two", lambda: 2, package="pkg.beta")
        registry.register(OTHER_POINT, "contrib.three", lambda: 3, package="pkg.alpha")
        assert registry.unregister(POINT, "contrib.one") is True
        assert registry.unregister(POINT, "contrib.one") is False
        assert registry.unregister("unit.missing.point", "contrib.x") is False
        assert registry.unregister_package("pkg.alpha") == 1
        assert [c.contribution_id for c in registry.list_contributions(POINT)] == ["contrib.two"]
        assert registry.list_contributions(OTHER_POINT) == []
        with pytest.raises(ExtensionPointError):
            registry.unregister_package("")

    def test_ordering_priority_desc_then_registration(self, registry):
        registry.register(POINT, "low.first", lambda: "low.first", priority=0)
        registry.register(POINT, "high.one", lambda: "high.one", priority=10)
        registry.register(POINT, "mid.first", lambda: "mid.first", priority=5)
        registry.register(POINT, "high.two", lambda: "high.two", priority=10)
        registry.register(POINT, "mid.second", lambda: "mid.second", priority=5)
        ids = [item.contribution_id for item in registry.list_contributions(POINT)]
        assert ids == ["high.one", "high.two", "mid.first", "mid.second", "low.first"]
        assert registry.call(POINT).results == tuple(ids)
        # 未知点返回空列表，非法点 id 也安全
        assert registry.list_contributions("unit.missing.point") == []
        assert registry.list_contributions("invalid") == []


class TestVersionAdapter:
    def test_old_major_requires_adapter(self):
        reg = ExtensionPointRegistry()
        reg.define(POINT, version="2")
        with pytest.raises(ExtensionPointError) as excinfo:
            reg.register(POINT, "contrib.v1", lambda value: value, version="1")
        assert excinfo.value.code == "version_incompatible"

    def test_adapter_wraps_old_major_contribution(self):
        reg = ExtensionPointRegistry()
        reg.define(POINT, version="2")

        def adapter(provider, value, *args, **kwargs):
            return f"v2({provider(value)})"

        assert callable(adapter)
        reg.register_adapter(POINT, 1, adapter)
        contribution = reg.register(POINT, "contrib.v1", lambda value: value.upper(), version="1")
        assert contribution.provider("abc") == "v2(ABC)"
        report = reg.call(POINT, "abc")
        assert report.results == ("v2(ABC)",)

    def test_adapter_validation_and_duplicate(self, registry):
        with pytest.raises(ExtensionPointError) as excinfo:
            registry.register_adapter(POINT, -1, lambda provider, *a, **kw: provider(*a, **kw))
        assert excinfo.value.code == "invalid_version"
        with pytest.raises(TypeError, match="callable"):
            registry.register_adapter(POINT, 1, "nope")  # type: ignore[arg-type]
        adapter = lambda provider, *args, **kwargs: provider(*args, **kwargs)  # noqa: E731
        registry.register_adapter(POINT, 1, adapter)
        with pytest.raises(ExtensionPointError) as excinfo:
            registry.register_adapter(POINT, 1, adapter)
        assert excinfo.value.code == "adapter_exists"

    def test_point_upgrade_rewraps_existing_contributions(self):
        reg = ExtensionPointRegistry()
        reg.define(POINT, version="1")
        reg.register(POINT, "contrib.v1", lambda text: text.upper(), version="1")
        assert reg.call(POINT, "abc").results == ("ABC",)
        with pytest.raises(ExtensionPointError):
            reg.define(POINT, version="2", replace=True)

        reg.register_adapter(POINT, 1, lambda provider, value, **kwargs: f"v2:{provider(value)}")
        reg.define(POINT, version="2", replace=True)
        assert reg.call(POINT, "abc").results == ("v2:ABC",)
        assert reg.describe(POINT)["adapters"] == [1]


class TestDescribeAndReset:
    def test_describe_is_json_serializable(self, registry):
        registry.define_alias("unit.legacy.point", POINT)
        registry.register(POINT, "contrib.one", lambda: 1, package="pkg.a", metadata={"k": "v"})
        summary = registry.describe(POINT)
        json.dumps(summary)
        assert summary["point_id"] == POINT
        assert summary["stability"] == "experimental"
        assert summary["aliases"] == ["unit.legacy.point"]
        assert summary["contributions"][0]["contribution_id"] == "contrib.one"
        assert summary["contributions"][0]["metadata"] == {"k": "v"}
        overall = registry.describe()
        json.dumps(overall)
        assert [item["point_id"] for item in overall["points"]] == [POINT]
        assert overall["aliases"] == {"unit.legacy.point": POINT}
        with pytest.raises(ExtensionPointError):
            registry.describe("unit.missing.point")

    def test_list_points_sorted(self):
        reg = ExtensionPointRegistry()
        reg.define("z.point")
        reg.define("a.point")
        assert [spec.point_id for spec in reg.list_points()] == ["a.point", "z.point"]

    def test_clear_all_and_reset_to_builtins(self):
        reg = ExtensionPointRegistry()
        reg.define(POINT)
        reg.register(POINT, "contrib", lambda: 1)
        reg.define_alias("unit.legacy.point", POINT)
        reg.clear_all()
        assert reg.list_points() == []
        assert reg.list_aliases() == {}
        assert reg.get(POINT) is None

        reg.define(POINT)
        reg.register(POINT, "contrib", lambda: 1)
        reg.reset_to_builtins()
        assert reg.get(POINT) is None
        assert reg.get("core.lifecycle.hook") is not None
        assert reg.list_contributions(POINT) == []

    def test_reset_point_clears_contributions_and_aliases(self):
        from common.core.plugin import standard_points

        reg = ExtensionPointRegistry()
        reg.define(POINT)
        reg.register(POINT, "contrib", lambda: 1)
        reg.define_alias("unit.legacy.point", POINT)
        reg.register_adapter(POINT, 1, lambda provider, *args, **kwargs: provider(*args, **kwargs))
        reg.reset_point(POINT)
        assert reg.get(POINT) is not None
        assert reg.list_contributions(POINT) == []
        assert reg.list_aliases() == {}
        assert reg.describe(POINT)["adapters"] == []

        standard = standard_points.LIFECYCLE_HOOK_POINT
        reg.reset_to_builtins()
        reg.register_adapter(standard, 1, lambda provider, *args, **kwargs: provider(*args, **kwargs))
        reg.register(standard, "unit.contrib", lambda: 1, version="1")
        reg.define(standard, version="2", replace=True)
        reg.define_alias("unit.legacy.hook", standard)
        reg.reset_point(standard)
        assert reg.get(standard) == standard_points.STANDARD_EXTENSION_POINTS[standard]
        assert reg.list_contributions(standard) == []
        assert reg.list_aliases() == {}


class TestCall:
    def test_call_isolates_failures_and_keeps_results(self, registry):
        def failing(_value):
            raise RuntimeError("provider boom")

        registry.register(POINT, "ok.one", lambda value: f"one:{value}", priority=2)
        registry.register(POINT, "bad.one", failing, priority=1)
        registry.register(POINT, "ok.two", lambda value: f"two:{value}", priority=0)
        report = registry.call(POINT, "x")
        assert isinstance(report, ExtensionCallReport)
        assert report.point_id == POINT
        assert report.results == ("one:x", "two:x")
        assert report.degraded is True
        assert len(report.failures) == 1
        failure = report.failures[0]
        assert isinstance(failure, ExtensionFailure)
        assert failure.contribution_id == "bad.one"
        assert failure.error_type == "RuntimeError"
        assert "provider boom" in failure.message
        assert report.skipped == 0

    def test_call_error_policy_collect_continues(self):
        reg = ExtensionPointRegistry()
        reg.define(POINT, error_policy="collect")
        reg.register(POINT, "bad", lambda: 1 / 0)
        reg.register(POINT, "good", lambda: "ok")
        report = reg.call(POINT)
        assert report.results == ("ok",)
        assert report.failures[0].error_type == "ZeroDivisionError"
        assert report.degraded

    def test_call_fail_fast_stops_and_counts_skipped(self, registry):
        registry.register(POINT, "one", lambda: "one", priority=3)
        registry.register(POINT, "bad", lambda: 1 / 0, priority=2)
        registry.register(POINT, "two", lambda: "two", priority=1)
        registry.register(POINT, "three", lambda: "three", priority=0)
        report = registry.call(POINT, fail_fast=True)
        assert report.results == ("one",)
        assert [item.contribution_id for item in report.failures] == ["bad"]
        assert report.skipped == 2
        assert report.degraded is True

    def test_call_error_policy_fail_stops(self):
        reg = ExtensionPointRegistry()
        reg.define(POINT, error_policy="fail")
        reg.register(POINT, "bad", lambda: 1 / 0, priority=1)
        reg.register(POINT, "later", lambda: "later", priority=0)
        report = reg.call(POINT)
        assert report.results == ()
        assert report.skipped == 1

    def test_call_unknown_point_raises(self, registry):
        with pytest.raises(ExtensionPointError) as excinfo:
            registry.call("unit.missing.point")
        assert excinfo.value.code == "unknown_point"

    def test_call_passes_args_kwargs_and_context(self, registry):
        seen = {}

        def provider(value, *, keyword=None, context=None):
            seen.update(value=value, keyword=keyword, context=context)
            return "ok"

        registry.register(POINT, "ctx.provider", provider)
        report = registry.call(POINT, "v", keyword="kw", context={"user": "u1"})
        assert report.results == ("ok",)
        assert seen == {"value": "v", "keyword": "kw", "context": {"user": "u1"}}

        flat = registry.register(POINT, "flat.provider", lambda value: value)
        assert flat.provider("z") == "z"
        assert registry.call(POINT, "z", context={"user": "u1"}).failures == ()

    def test_call_var_kwargs_provider_receives_context(self, registry):
        captured = []
        registry.register(POINT, "var.provider", lambda value, **kwargs: captured.append(kwargs) or value)
        assert registry.call(POINT, "v", context="ctx").results == ("v",)
        assert captured == [{"context": "ctx"}]

    def test_call_uses_executor_and_converts_failures(self, registry):
        calls = []

        def executor(provider, *args, **kwargs):
            calls.append(provider)
            if getattr(provider, "__name__", "") == "slow":
                raise TimeoutError("sandbox timeout")
            return provider(*args, **kwargs)

        def slow():
            return "never"

        registry.register(POINT, "sandbox.slow", slow)
        registry.register(POINT, "fast", lambda: "fast", priority=-1)
        report = registry.call(POINT, executor=executor)
        assert len(calls) == 2
        assert report.results == ("fast",)
        assert report.failures[0].error_type == "TimeoutError"
        assert report.failures[0].contribution_id == "sandbox.slow"

    def test_executor_receives_contribution_id_only_when_accepted(self, registry):
        registry.register(POINT, "alpha", lambda value: value + 1, priority=2)
        registry.register(POINT, "beta", lambda value: value * 2, priority=1)
        seen = []

        def executor(provider, *args, contribution_id="", **kwargs):
            seen.append(contribution_id)
            return provider(*args, **kwargs)

        assert registry.call(POINT, 1, executor=executor).results == (2, 2)
        assert seen == ["alpha", "beta"]
        seen.clear()
        assert registry.call_first(POINT, 1, executor=executor) == 2
        assert seen == ["alpha"]
        seen.clear()
        value, _report = registry.chain(POINT, 1, executor=executor)
        assert value == 4
        assert seen == ["alpha", "beta"]

        legacy_calls = []

        def legacy_executor(provider, *args, **kwargs):
            legacy_calls.append(provider(*args, **kwargs))
            return legacy_calls[-1]

        assert registry.call(POINT, 2, executor=legacy_executor).results == (3, 4)
        assert legacy_calls == [3, 4]

    def test_call_or_raise(self, registry):
        registry.register(POINT, "good", lambda: "ok")
        report = registry.call_or_raise(POINT)
        assert report.results == ("ok",)
        registry.register(POINT, "bad", lambda: 1 / 0, priority=-1)
        with pytest.raises(ExtensionPointError) as excinfo:
            registry.call_or_raise(POINT)
        assert excinfo.value.code == "provider_failed"
        assert "bad" in str(excinfo.value)


class TestBaseExceptionIsolation:
    def test_call_isolates_system_exit(self, registry):
        def exiting():
            raise SystemExit(3)

        registry.register(POINT, "exit.one", exiting, priority=2)
        registry.register(POINT, "ok.one", lambda: "ok", priority=1)
        report = registry.call(POINT)
        assert report.results == ("ok",)
        assert report.failures[0].contribution_id == "exit.one"
        assert report.failures[0].error_type == "SystemExit"
        assert report.degraded is True

        fail_fast = registry.call(POINT, fail_fast=True)
        assert fail_fast.results == ()
        assert fail_fast.skipped == 1

    def test_call_first_and_chain_isolate_system_exit(self):
        reg = ExtensionPointRegistry()
        reg.define(POINT)
        reg.register(POINT, "none.one", lambda: None, priority=3)

        def exit_first():
            raise SystemExit(2)

        reg.register(POINT, "exit.first", exit_first, priority=2)
        reg.register(POINT, "hit.one", lambda: "hit", priority=1)
        assert reg.call_first(POINT) == "hit"

        chain_point = OTHER_POINT
        reg.define(chain_point)
        reg.register(chain_point, "step.one", lambda value: value + 1, priority=3)
        reg.register(chain_point, "exit.step", lambda value: (_ for _ in ()).throw(SystemExit(4)), priority=2)
        reg.register(chain_point, "step.two", lambda value: value * 10, priority=1)
        value, report = reg.chain(chain_point, 1)
        assert value == 20
        assert report.failures[0].contribution_id == "exit.step"
        assert report.failures[0].error_type == "SystemExit"


class TestSignatureCacheWeakness:
    def test_signature_cache_does_not_keep_provider_alive(self):
        class _Executor:
            def __call__(self, provider, *args, contribution_id=""):
                return provider(*args)

        executor = _Executor()
        assert _accepts_contribution_id(executor) is True
        reference = weakref.ref(executor)
        del executor
        gc.collect()
        assert reference() is None

    def test_signature_cache_handles_unweakrefable_callables(self):
        class _SlotsProvider:
            __slots__ = ()

            def __call__(self, value, context=None, contribution_id=""):
                return value

        provider = _SlotsProvider()
        with pytest.raises(TypeError):
            weakref.ref(provider)
        assert _accepts_context(provider) is True
        assert _accepts_contribution_id(provider) is True


class TestCallFirstAndChain:
    def test_call_first_skips_none_and_failures(self, registry):
        registry.register(POINT, "none", lambda: None, priority=3)
        registry.register(POINT, "bad", lambda: 1 / 0, priority=2)
        registry.register(POINT, "hit", lambda: "found", priority=1)
        registry.register(POINT, "later", lambda: "later", priority=0)
        assert registry.call_first(POINT) == "found"

    def test_call_first_default(self, registry):
        registry.register(POINT, "none", lambda: None)
        assert registry.call_first(POINT, default="fallback") == "fallback"

    def test_call_first_passes_args_and_kwargs(self, registry):
        registry.register(POINT, "calc", lambda value, *, add=0: value + add)
        assert registry.call_first(POINT, 1, add=2) == 3

    def test_chain_transforms_in_order(self, registry):
        registry.register(POINT, "strip", lambda value, **_: value.strip(), priority=2)
        registry.register(POINT, "upper", lambda value, **_: value.upper(), priority=1)
        registry.register(POINT, "suffix", lambda value, suffix: value + suffix, priority=0)
        value, report = registry.chain(POINT, "  abc  ", suffix="!")
        assert value == "ABC!"
        assert report.results == ("abc", "ABC", "ABC!")
        assert report.degraded is False
        assert report.failures == ()

    def test_chain_skips_failure_and_keeps_last_value(self, registry):
        registry.register(POINT, "first", lambda value: value + 1, priority=3)
        registry.register(POINT, "bad", lambda value: 1 / 0, priority=2)
        registry.register(POINT, "last", lambda value: value * 10, priority=1)
        value, report = registry.chain(POINT, 1)
        assert value == 20
        assert report.degraded is True
        assert [item.contribution_id for item in report.failures] == ["bad"]
        assert report.results == (2, 20)

    def test_chain_without_contributions_returns_initial(self, registry):
        value, report = registry.chain(POINT, "init")
        assert value == "init"
        assert report.results == () and report.failures == () and report.degraded is False

    def test_call_first_uses_executor_and_isolates_failures(self, registry):
        calls = []

        def bad(value):
            return value

        def hit(value):
            return f"hit:{value}"

        def executor(provider, *args, **kwargs):
            calls.append(provider)
            if provider is bad:
                raise TimeoutError("sandbox timeout")
            return provider(*args, **kwargs)

        registry.register(POINT, "bad", bad, priority=2)
        registry.register(POINT, "hit", hit, priority=1)
        assert registry.call_first(POINT, "v", executor=executor) == "hit:v"
        assert calls == [bad, hit]

    def test_call_first_passes_context_only_when_accepted(self, registry):
        seen = []
        registry.register(POINT, "ctx", lambda value, context=None: seen.append(context) or value)
        registry.register(POINT, "flat", lambda value: value, priority=-1)
        assert registry.call_first(POINT, "v", context={"user": "u1"}) == "v"
        assert seen == [{"user": "u1"}]

    def test_chain_uses_executor_and_passes_context(self, registry):
        calls = []

        def first(value, context=None):
            calls.append(("first", context))
            return value + 1

        def boom(value):
            raise ValueError("boom")

        def last(value):
            return value * 10

        def executor(provider, *args, **kwargs):
            calls.append(("executor", provider.__name__))
            return provider(*args, **kwargs)

        registry.register(POINT, "first", first, priority=2)
        registry.register(POINT, "boom", boom, priority=1)
        registry.register(POINT, "last", last, priority=0)
        value, report = registry.chain(POINT, 1, context="ctx", executor=executor)
        assert value == 20
        assert [item.contribution_id for item in report.failures] == ["boom"]
        assert report.degraded is True
        assert calls == [
            ("executor", "first"),
            ("first", "ctx"),
            ("executor", "boom"),
            ("executor", "last"),
        ]

    def test_call_first_and_chain_use_adapted_provider(self):
        reg = ExtensionPointRegistry()
        reg.define(POINT, version="2")
        reg.register_adapter(POINT, 1, lambda provider, value, **kwargs: f"v2({provider(value)})")
        reg.register(POINT, "contrib.v1", lambda value: value.upper(), version="1")
        assert reg.call_first(POINT, "abc") == "v2(ABC)"
        value, report = reg.chain(POINT, "abc")
        assert value == "v2(ABC)"
        assert report.degraded is False


class TestRemovePoint:
    def test_remove_custom_point_is_idempotent(self, registry):
        assert registry.remove_point(POINT) is True
        assert registry.get(POINT) is None
        assert registry.list_points() == []
        assert registry.remove_point(POINT) is False
        with pytest.raises(ExtensionPointError) as excinfo:
            registry.remove_point("invalid")
        assert excinfo.value.code == "invalid_point_id"

    def test_remove_point_with_contributions_requires_explicit_flag(self, registry):
        registry.register(POINT, "contrib.one", lambda: 1)
        with pytest.raises(ExtensionPointError) as excinfo:
            registry.remove_point(POINT)
        assert excinfo.value.code == "point_has_contributions"
        assert registry.get(POINT) is not None
        assert registry.get(POINT, "contrib.one") is not None
        assert registry.remove_point(POINT, remove_contributions=True) is True
        assert registry.get(POINT) is None
        assert registry.get(POINT, "contrib.one") is None
        assert registry.list_contributions(POINT) == []

    def test_standard_point_removal_is_protected(self):
        from common.core.plugin.standard_points import LIFECYCLE_HOOK_POINT, register_standard_points

        reg = ExtensionPointRegistry()
        register_standard_points(reg)
        with pytest.raises(ExtensionPointError) as excinfo:
            reg.remove_point(LIFECYCLE_HOOK_POINT)
        assert excinfo.value.code == "standard_point"
        assert reg.get(LIFECYCLE_HOOK_POINT) is not None
        assert reg.remove_point(LIFECYCLE_HOOK_POINT, allow_standard=True) is True
        assert reg.get(LIFECYCLE_HOOK_POINT) is None

    def test_remove_point_cleans_aliases_and_adapters(self):
        reg = ExtensionPointRegistry()
        reg.define(POINT, version="2")
        reg.define_alias("unit.legacy.point", POINT)
        reg.register_adapter(POINT, 1, lambda provider, *args, **kwargs: provider(*args, **kwargs))
        reg.register(POINT, "contrib.v1", lambda value: value, version="1")
        assert reg.remove_point("unit.legacy.point", remove_contributions=True) is True
        assert reg.get(POINT) is None
        assert reg.get("unit.legacy.point") is None
        assert reg.list_aliases() == {}
        assert reg.list_points() == []
        assert reg.list_contributions(POINT) == []
        # 同名点可重新定义且不再携带旧别名 / 适配器
        reg.define(POINT, version="2")
        assert reg.describe(POINT)["aliases"] == []
        assert reg.describe(POINT)["adapters"] == []
        contribution = reg.register(POINT, "contrib.v2", lambda value: value, version="2")
        assert contribution.contribution_id == "contrib.v2"

    def test_remove_point_does_not_break_in_flight_call_snapshot(self, registry):
        calls = []

        def first():
            calls.append("first")
            assert registry.remove_point(POINT, remove_contributions=True) is True
            return "first"

        registry.register(POINT, "one", first, priority=1)
        registry.register(POINT, "two", lambda: calls.append("two") or "two", priority=0)
        report = registry.call(POINT)
        assert report.results == ("first", "two")
        assert calls == ["first", "two"]
        assert registry.get(POINT) is None

    def test_concurrent_remove_point_returns_single_winner(self, registry):
        registry.register(POINT, "contrib.one", lambda: 1)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: registry.remove_point(POINT, remove_contributions=True), range(8)))
        assert results.count(True) == 1
        assert results.count(False) == 7


class TestRevision:
    def test_revision_starts_at_zero(self):
        assert ExtensionPointRegistry().revision == 0

    def test_revision_bumps_on_register_unregister_and_package_cleanup(self, registry):
        before = registry.revision
        registry.register(POINT, "contrib.one", lambda: 1, package="pkg.alpha")
        assert registry.revision == before + 1
        registry.register_many(POINT, [("contrib.two", lambda: 2)])
        after_register = registry.revision
        assert after_register == before + 2

        assert registry.unregister(POINT, "contrib.one") is True
        assert registry.revision == after_register + 1
        after_unregister = registry.revision
        assert registry.unregister(POINT, "contrib.one") is False
        assert registry.revision == after_unregister

        registry.register(POINT, "contrib.three", lambda: 3, package="pkg.beta")
        before_package = registry.revision
        assert registry.unregister_package("pkg.beta") == 1
        assert registry.revision == before_package + 1
        assert registry.unregister_package("pkg.missing") == 0
        assert registry.revision == before_package + 1

    def test_revision_bumps_on_adapter_and_clear(self, registry):
        before_adapter = registry.revision
        registry.register_adapter(POINT, 1, lambda provider, *args, **kwargs: provider(*args, **kwargs))
        assert registry.revision == before_adapter + 1

        registry.register(POINT, "contrib.one", lambda: 1)
        before_clear = registry.revision
        registry.clear_all()
        assert registry.revision == before_clear + 1
        assert registry.revision > 0


class TestGlobalRegistryAndThreads:
    def test_global_registry_identity_and_reset(self):
        registry = get_extension_registry()
        assert get_extension_registry() is registry
        try:
            registry.define(POINT)
            registry.register(POINT, "unit.contrib", lambda: 1)
            reset_extension_points()
            assert registry.get(POINT) is None
            assert registry.get("core.lifecycle.hook") is not None
            reset_extension_points()  # 幂等
            assert registry.get("core.lifecycle.hook") is not None
        finally:
            reset_extension_points()

    def test_concurrent_registration_is_thread_safe(self, registry):
        def add(index):
            registry.register(POINT, f"contrib.{index}", lambda: index)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(add, range(24)))
        assert len(registry.list_contributions(POINT)) == 24
