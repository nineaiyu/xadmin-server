# -*- coding: utf-8 -*-
"""依赖注入容器（common.core.plugin.container）单元测试。

覆盖注册 / 解析 / 生命周期 / 自动与显式注入 / 循环依赖 / 作用域与释放 /
覆盖管理器 / 标签查询 / 线程安全 / 全局默认容器。
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from common.core.plugin.container import (
    CircularDependencyError,
    ServiceContainer,
    ServiceDescriptor,
    ServiceError,
    ServiceLifetime,
    ServiceNotRegisteredError,
    ServiceResolutionError,
    get_container,
    reset_container,
)


class Dep:
    pass


class Other:
    pass


class TestRegistration:
    def test_register_resolve_and_metadata_snapshot(self):
        container = ServiceContainer()
        meta = {"tag": "unit"}
        container.register("svc", lambda: Dep(), metadata=meta)
        meta["tag"] = "changed"
        assert container.has("svc")
        assert isinstance(container.resolve("svc"), Dep)
        descriptor = container._descriptors["svc"]  # noqa: SLF001 校验描述符快照
        assert isinstance(descriptor, ServiceDescriptor)
        assert descriptor.lifetime is ServiceLifetime.SINGLETON
        assert descriptor.metadata["tag"] == "unit"

    def test_duplicate_registration_fails_fast(self):
        container = ServiceContainer()
        container.register("svc", lambda: 1)
        with pytest.raises(ServiceError, match="already registered"):
            container.register("svc", lambda: 2)
        assert container.resolve("svc") == 1

    def test_replace_registration_disposes_old_singleton(self):
        disposed = []
        container = ServiceContainer()
        container.register("svc", lambda: "old", dispose=disposed.append)
        assert container.resolve("svc") == "old"
        container.register("svc", lambda: "new", replace=True)
        assert container.resolve("svc") == "new"
        assert disposed == ["old"]

    def test_register_instance_and_dispose(self):
        disposed = []
        instance = Dep()
        container = ServiceContainer()
        container.register_instance("dep", instance, dispose=disposed.append)
        assert container.resolve("dep") is instance
        assert container.resolve("dep") is instance
        container.clear()
        assert disposed == [instance]

    def test_register_instance_duplicate_and_replace(self):
        container = ServiceContainer()
        first, second = Dep(), Other()
        container.register_instance("dep", first)
        with pytest.raises(ServiceError, match="already registered"):
            container.register_instance("dep", second)
        container.register_instance("dep", second, replace=True)
        assert container.resolve("dep") is second

    def test_convenience_register_methods(self):
        container = ServiceContainer()
        counter = {"value": 0}

        def make():
            counter["value"] += 1
            return counter["value"]

        container.register_singleton("single", make)
        container.register_transient("transient", make)
        container.register_scoped("scoped", make)
        assert container.resolve("single") == container.resolve("single")
        assert container.resolve("transient") != container.resolve("transient")
        with container.create_scope() as scope:
            assert scope.resolve("scoped") == scope.resolve("scoped")

    def test_invalid_registration_inputs_rejected(self):
        container = ServiceContainer()
        for bad in ("", "   ", None, 123, object()):
            with pytest.raises(ServiceError):
                container.register(bad, lambda: None)
        with pytest.raises(TypeError, match="callable"):
            container.register("svc", "not-callable")
        with pytest.raises(TypeError, match="dispose"):
            container.register("svc", lambda: None, dispose="nope")
        with pytest.raises(ServiceError, match="lifetime"):
            container.register("svc", lambda: None, lifetime="weird")
        with pytest.raises(TypeError, match="mapping"):
            container.register("svc", lambda: None, metadata=[("k", "v")])  # type: ignore[arg-type]
        with pytest.raises(ServiceError, match="dependencies"):
            container.register("svc", lambda: None, dependencies="dep")
        assert not container.has("svc")

    def test_class_token_and_string_token(self):
        container = ServiceContainer()
        container.register_instance(Dep, Dep())
        container.register_instance("other", Other())
        assert isinstance(container.resolve(Dep), Dep)
        assert isinstance(container.resolve("other"), Other)


class TestResolution:
    def test_singleton_cached_and_transient_recreated(self):
        container = ServiceContainer()
        container.register("single", Dep)
        container.register("transient", Dep, lifetime="transient")
        assert container.resolve("single") is container.resolve("single")
        assert container.resolve("transient") is not container.resolve("transient")

    def test_missing_token_default_and_try_resolve(self):
        container = ServiceContainer()
        with pytest.raises(ServiceNotRegisteredError) as excinfo:
            container.resolve("missing")
        assert excinfo.value.token == "missing"
        sentinel = object()
        assert container.resolve("missing", default=sentinel) is sentinel
        assert container.try_resolve("missing") is None
        assert container.try_resolve("missing", default=1) == 1

    def test_factory_error_wrapped_with_chain(self):
        container = ServiceContainer()

        def boom():
            raise RuntimeError("kaboom")

        container.register("boom", boom)
        with pytest.raises(ServiceResolutionError, match="kaboom") as excinfo:
            container.resolve("boom")
        assert isinstance(excinfo.value.__cause__, RuntimeError)
        assert excinfo.value.chain == ("boom",)

    def test_resolve_all_by_tag_is_stable(self):
        container = ServiceContainer()
        container.register("a", lambda: ("a",), metadata={"tag": "group"})
        container.register("b", lambda: ("b",), metadata={"tags": ["group"]})
        container.register("c", lambda: ("c",), metadata={"tag": "other"})
        container.register("d", lambda: ("d",), metadata={"tag": "group"})
        assert container.resolve_all("group") == [("a",), ("b",), ("d",)]
        with pytest.raises(ServiceError, match="tag"):
            container.resolve_all("")


class TestDependencies:
    def test_explicit_dependencies_in_order(self):
        container = ServiceContainer()
        container.register_instance("left", "L")
        container.register_instance("right", "R")
        container.register("pair", lambda left, right: f"{left}{right}", dependencies=("left", "right"))
        assert container.resolve("pair") == "LR"

    def test_explicit_missing_dependency_raises(self):
        container = ServiceContainer()
        container.register("svc", lambda dep: dep, dependencies=("missing",))
        with pytest.raises(ServiceNotRegisteredError):
            container.resolve("svc")

    def test_auto_injection_by_annotation_and_param_name(self):
        container = ServiceContainer()
        dep = Dep()
        container.register_instance(Dep, dep)
        container.register_instance("other", "named")

        def factory(dep: Dep, other):
            return (dep, other)

        container.register("svc", factory)
        assert container.resolve("svc") == (dep, "named")

    def test_auto_injection_skips_defaults_and_varargs(self):
        container = ServiceContainer()
        container.register_instance("dep", "D")

        def factory(dep, optional="x", *args, **kwargs):
            return (dep, optional, args, kwargs)

        container.register("svc", factory)
        assert container.resolve("svc") == ("D", "x", (), {})

    def test_auto_injection_unresolved_raises_with_chain(self):
        container = ServiceContainer()

        def factory(missing):
            return missing

        container.register("svc", factory)
        with pytest.raises(ServiceResolutionError) as excinfo:
            container.resolve("svc")
        assert "missing" in str(excinfo.value)
        assert excinfo.value.chain == ("svc", "<param:missing>")

    def test_auto_injection_nested_error_keeps_chain(self):
        container = ServiceContainer()

        def outer(inner):
            return inner

        def inner(missing):
            return missing

        container.register("inner", inner)
        container.register("outer", outer)
        with pytest.raises(ServiceResolutionError) as excinfo:
            container.resolve("outer")
        assert excinfo.value.chain == ("outer", "inner", "<param:missing>")

    def test_direct_circular_dependency_detected(self):
        container = ServiceContainer()
        container.register("a", lambda b: b, dependencies=("b",))
        container.register("b", lambda a: a, dependencies=("a",))
        with pytest.raises(CircularDependencyError) as excinfo:
            container.resolve("a")
        assert excinfo.value.chain == ("a", "b", "a")
        assert "a -> b -> a" in str(excinfo.value)

    def test_self_circular_dependency_detected(self):
        container = ServiceContainer()
        container.register("self", lambda self_: self_, dependencies=("self",))
        with pytest.raises(CircularDependencyError) as excinfo:
            container.resolve("self")
        assert excinfo.value.chain == ("self", "self")


class TestOverrideAndScopes:
    def test_override_restores_descriptor_and_cached_singleton(self):
        container = ServiceContainer()
        container.register("svc", lambda: "original")
        assert container.resolve("svc") == "original"
        with container.override("svc", lambda: "patched") as ctx:
            assert ctx is container
            assert container.resolve("svc") == "patched"
        assert container.resolve("svc") == "original"

    def test_override_unregistered_token_removed_on_exit(self):
        container = ServiceContainer()
        with container.override("temp", lambda: 1):
            assert container.resolve("temp") == 1
        assert not container.has("temp")
        with pytest.raises(ServiceNotRegisteredError):
            container.resolve("temp")

    def test_override_restores_on_exception(self):
        container = ServiceContainer()
        container.register("svc", lambda: "original")
        with pytest.raises(RuntimeError):
            with container.override("svc", lambda: "patched"):
                assert container.resolve("svc") == "patched"
                raise RuntimeError("boom")
        assert container.resolve("svc") == "original"

    def test_scope_shares_singletons_and_isolates_scoped(self):
        container = ServiceContainer()
        container.register("single", Dep)
        container.register("scoped", Dep, lifetime="scoped")
        with container.create_scope() as scope:
            single = scope.resolve("single")
            scoped = scope.resolve("scoped")
            assert scope.resolve("single") is single
            assert scope.resolve("scoped") is scoped
            assert container.resolve("single") is single
        with container.create_scope() as other:
            assert other.resolve("single") is single
            assert other.resolve("scoped") is not scoped

    def test_nested_scope_has_own_scoped_cache(self):
        container = ServiceContainer()
        container.register("single", Dep)
        container.register("scoped", Dep, lifetime="scoped")
        with container.create_scope() as outer:
            outer_scoped = outer.resolve("scoped")
            single = outer.resolve("single")
            with outer.create_scope() as inner:
                inner_scoped = inner.resolve("scoped")
                assert inner_scoped is not outer_scoped
                assert inner.resolve("single") is single
            assert outer.resolve("scoped") is outer_scoped

    def test_scope_disposes_in_reverse_creation_order(self):
        disposed = []
        container = ServiceContainer()
        container.register_scoped("a", lambda: "A", dispose=lambda value: disposed.append(value))
        container.register_scoped("b", lambda: "B", dispose=lambda value: disposed.append(value))
        with container.create_scope() as scope:
            scope.resolve("a")
            scope.resolve("b")
        assert disposed == ["B", "A"]
        assert scope.closed
        with pytest.raises(ServiceError, match="closed"):
            scope.resolve("a")

    def test_scope_dispose_errors_are_isolated(self):
        disposed = []

        def failing_dispose(_value):
            disposed.append("failed")
            raise RuntimeError("dispose boom")

        container = ServiceContainer()
        container.register_scoped("a", lambda: 1, dispose=failing_dispose)
        container.register_scoped("b", lambda: 2, dispose=lambda value: disposed.append(value))
        with container.create_scope() as scope:
            scope.resolve("a")
            scope.resolve("b")
        assert disposed == [2, "failed"]

    def test_scope_try_resolve_and_helpers(self):
        container = ServiceContainer()
        container.register_scoped("tagged", Dep, metadata={"tag": "t"})
        with container.create_scope() as scope:
            assert scope.has("tagged")
            assert scope.try_resolve("missing") is None
            assert len(scope.resolve_all("t")) == 1
        scope.dispose()
        assert scope.closed

    def test_unscoped_scoped_resolve_is_transient_across_threads(self):
        container = ServiceContainer()
        container.register_scoped("scoped", object)
        results: dict[str, object] = {}

        def resolve(name: str) -> None:
            results[name] = container.resolve("scoped")

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(resolve, ("a", "b")))
        assert results["a"] is not results["b"]
        assert container.resolve("scoped") is not results["a"]

    def test_unscoped_scoped_resolve_is_not_cached_or_disposed_on_clear(self):
        disposed = []
        container = ServiceContainer()
        container.register_scoped("scoped", object, dispose=disposed.append)
        first = container.resolve("scoped")
        second = container.resolve("scoped")
        assert first is not second
        container.clear()
        assert disposed == []

    def test_scope_reuses_scoped_instance_and_disposes_on_exit(self):
        disposed = []
        container = ServiceContainer()
        container.register_scoped("scoped", object, dispose=disposed.append)
        with container.create_scope() as scope:
            first = scope.resolve("scoped")
            assert scope.resolve("scoped") is first
            assert container.resolve("scoped") is not first
        assert disposed == [first]
        with pytest.raises(ServiceError, match="closed"):
            scope.resolve("scoped")


class TestClearAndGlobals:
    def test_clear_disposes_singletons_reverse_order_with_error_isolation(self):
        events = []

        def bad_dispose(_value):
            events.append("bad")
            raise RuntimeError("x")

        container = ServiceContainer()
        container.register("a", lambda: "A", dispose=lambda value: events.append(value))
        container.register("b", lambda: "B", dispose=bad_dispose)
        container.register("c", lambda: "C", dispose=lambda value: events.append(value))
        container.resolve("a")
        container.resolve("b")
        container.resolve("c")
        container.clear()
        assert events == ["C", "bad", "A"]
        assert not container.has("a")
        with pytest.raises(ServiceNotRegisteredError):
            container.resolve("a")

    def test_reset_is_alias_of_clear(self):
        container = ServiceContainer()
        container.register("a", lambda: 1)
        container.resolve("a")
        container.reset()
        assert not container.has("a")

    def test_global_container_and_reset(self):
        reset_container()
        try:
            first = get_container()
            assert get_container() is first
            first.register_instance("global.dep", object())
            reset_container()
            reset_container()  # 幂等
            second = get_container()
            assert second is not first
            assert not second.has("global.dep")
        finally:
            reset_container()


class TestThreadSafety:
    def test_concurrent_singleton_resolution_creates_once(self):
        container = ServiceContainer()
        lock = threading.Lock()
        created = []

        def make():
            with lock:
                created.append(1)
            time.sleep(0.01)
            return object()

        container.register("slow", make)

        def resolve(_index):
            return container.resolve("slow")

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(resolve, range(16)))
        assert len(created) == 1
        assert all(item is results[0] for item in results)

    def test_factory_execution_does_not_hold_container_lock(self):
        container = ServiceContainer()
        container.register_instance("cached", "value")
        entered = threading.Event()
        release = threading.Event()

        def slow():
            entered.set()
            release.wait(2)
            return "slow"

        container.register("slow", slow)
        results = []
        worker = threading.Thread(target=lambda: results.append(container.resolve("slow")))
        worker.start()
        probe = []
        probe_thread = threading.Thread(target=lambda: probe.append(container.resolve("cached")))
        try:
            assert entered.wait(2)
            probe_thread.start()
            probe_thread.join(1.0)
            assert not probe_thread.is_alive(), "工厂执行期间全局锁不应阻塞其他线程解析"
            assert probe == ["value"]
        finally:
            release.set()
            worker.join(2)
            if probe_thread.ident is not None:
                probe_thread.join(2)
        assert results == ["slow"]

    def test_concurrent_duplicate_registration_only_one_wins(self):
        container = ServiceContainer()
        outcomes = []

        def try_register(index):
            try:
                container.register("race", lambda value=index: value)
                outcomes.append(True)
            except ServiceError:
                outcomes.append(False)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(try_register, range(16)))
        assert outcomes.count(True) == 1
