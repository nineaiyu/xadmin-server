# -*- coding: utf-8 -*-
"""统一能力注册表（common.core.capability）单元测试。

覆盖注册 / 查询 / 元数据 / 重复注册 fail-fast / 显式替换 / 装饰器 /
名称与版本校验 / 内置与运行期扩展分层及重置 / 幂等注销 / 并发语义。
"""

from concurrent.futures import ThreadPoolExecutor

import pytest

from common.core.capability import (
    CapabilityRecord,
    capability,
    get_capability,
    get_capability_record,
    list_capabilities,
    register_builtin_capability,
    register_capability,
    reset_capabilities,
    unregister_capability,
)


def _cleanup(*names):
    for name in names:
        while unregister_capability(name):
            pass


class TestCapabilityRegistry:
    def test_register_get_and_metadata(self):
        name = "unit.cap.demo"
        provider = object()
        try:
            assert (
                register_capability(name, provider, version="2.1", package="unit.pkg", metadata={"k": "v"}) is provider
            )
            assert get_capability(name) is provider
            record = get_capability_record(name)
            assert isinstance(record, CapabilityRecord)
            assert record.name == name and record.version == "2.1" and record.package == "unit.pkg"
            assert record.metadata == {"k": "v"}
            snapshot = list_capabilities(prefix="unit.cap.")
            assert snapshot[name] is record
            snapshot[name] = None  # 返回副本，不影响注册表
            assert get_capability(name) is provider
        finally:
            _cleanup(name)

    def test_get_unknown_returns_default(self):
        assert get_capability("unit.cap.missing") is None
        sentinel = object()
        assert get_capability("unit.cap.missing", sentinel) is sentinel
        assert get_capability_record("unit.cap.missing") is None

    def test_duplicate_registration_fails_fast(self):
        name = "unit.cap.dupe"
        first = object()
        try:
            register_capability(name, first)
            with pytest.raises(ValueError, match="already registered"):
                register_capability(name, object())
            assert get_capability(name) is first
        finally:
            _cleanup(name)

    def test_replace_overrides_and_restores(self):
        name = "unit.cap.replace"
        first, second = object(), object()
        try:
            register_capability(name, first, version="1")
            register_capability(name, second, version="2", replace=True)
            assert get_capability(name) is second
            assert get_capability_record(name).version == "2"
        finally:
            _cleanup(name)

    def test_unregister_idempotent(self):
        name = "unit.cap.remove"
        register_capability(name, object())
        assert unregister_capability(name) is True
        assert unregister_capability(name) is False
        assert get_capability(name) is None

    def test_invalid_names_rejected(self):
        for bad in ("nodot", "Unit.cap", "unit..cap", "unit.cap.", ".unit.cap", "1unit.cap", ""):
            with pytest.raises(ValueError, match="invalid"):
                register_capability(bad, object())

    def test_invalid_version_and_metadata_rejected(self):
        name = "unit.cap.invalid"
        try:
            for bad in ("", "v1", "1.a", "1..2"):
                with pytest.raises(ValueError, match="version"):
                    register_capability(name, object(), version=bad)
            with pytest.raises(ValueError, match="package"):
                register_capability(name, object(), package="BadPkg")
            with pytest.raises(TypeError, match="mapping"):
                register_capability(name, object(), metadata=[("k", "v")])  # type: ignore[arg-type]
            assert get_capability(name) is None
        finally:
            _cleanup(name)

    def test_capability_decorator_registers_and_returns_object(self):
        name = "unit.cap.decorated"

        @capability(name, version="1.1", package="unit")
        def provider():
            return "ok"

        try:
            assert provider() == "ok"
            assert get_capability(name) is provider
            assert get_capability_record(name).version == "1.1"
            with pytest.raises(ValueError, match="already registered"):

                @capability(name)
                def _duplicate():
                    return None
        finally:
            _cleanup(name)

    def test_decorator_replace_true_allows_replacement(self):
        name = "unit.cap.decorated.replace"
        try:

            @capability(name)
            def first():
                return 1

            @capability(name, replace=True)
            def second():
                return 2

            assert get_capability(name) is second
            assert first() == 1 and second() == 2
        finally:
            _cleanup(name)

    def test_reset_discards_extras_and_keeps_builtins(self):
        builtin_name = "unit.cap.builtin"
        extra_name = "unit.cap.extra"
        builtin_provider, override_provider = object(), object()
        try:
            register_builtin_capability(builtin_name, builtin_provider)
            register_capability(extra_name, object())
            register_capability(builtin_name, override_provider, replace=True)
            assert get_capability(builtin_name) is override_provider

            reset_capabilities(prefix="unit.cap.")
            assert get_capability(extra_name) is None
            assert get_capability(builtin_name) is builtin_provider
        finally:
            _cleanup(builtin_name, extra_name)

    def test_reset_prefix_only_clears_matching(self):
        kept, dropped = "unit.cap.keep.a", "unit.cap.drop.b"
        try:
            register_capability(kept, object())
            register_capability(dropped, object())
            reset_capabilities(prefix="unit.cap.drop.")
            assert get_capability(kept) is not None
            assert get_capability(dropped) is None
        finally:
            _cleanup(kept, dropped)

    def test_builtin_duplicate_declaration_fails_fast(self):
        name = "unit.cap.builtin.dupe"
        try:
            register_builtin_capability(name, object())
            with pytest.raises(ValueError, match="already declared"):
                register_builtin_capability(name, object())
        finally:
            _cleanup(name)

    def test_concurrent_register_and_duplicate_semantics(self):
        names = [f"unit.cap.concurrent.item{i}" for i in range(20)]
        try:
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(lambda n: register_capability(n, n), names))
            for name in names:
                assert get_capability(name) == name

            race_name = "unit.cap.concurrent.race"
            results = []

            def _try_register(_i):
                try:
                    register_capability(race_name, object())
                    results.append(True)
                except ValueError:
                    results.append(False)

            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(_try_register, range(16)))
            assert results.count(True) == 1
            _cleanup(race_name)
        finally:
            _cleanup(*names)

    def test_list_capabilities_preserves_registration_order(self):
        first, second = "unit.cap.order.a", "unit.cap.order.b"
        try:
            register_capability(first, 1)
            register_capability(second, 2)
            assert list(list_capabilities(prefix="unit.cap.order.")) == [first, second]
        finally:
            _cleanup(first, second)
