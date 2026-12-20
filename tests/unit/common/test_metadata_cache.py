# -*- coding: utf-8 -*-
"""元数据载荷缓存。

search-columns / search-fields 每次都由视图集现场重建 filterset + 逐字段求值，
前端每个列表页都会取（首开还经 with_meta=1 内联进列表响应）。缓存键必须含用户
（字段权限按用户不同）与 ?fields=（收窄序列化器字段），且缓存命中时响应仍是普通
ApiResponse —— 内联路径依赖 result.data。
"""

import pytest
from django.core.cache import cache
from rest_framework.test import APIClient

import common.core.cache_version as cache_version
import common.core.modelset.metadata as metadata_module
import common.core.modelset.metadata_cache as metadata_cache
import common.core.modelset.metadata_columns as metadata_columns_module

pytestmark = pytest.mark.django_db

COLUMNS_URL = "/api/demo/book/search-columns"
FIELDS_URL = "/api/demo/book/search-fields"


def _spy_build(monkeypatch):
    """记录元数据「逐字段求值」真实发生的次数（命中缓存时不应再执行）。

    search-fields 与 search-columns 的构建体分处 metadata / metadata_columns
    两个模块（拆分仅保调用面），探针须同时挂钩两侧的绑定。
    """
    calls = []

    def make_spy(original):
        def spy(*args, **kwargs):
            calls.append(args)
            return original(*args, **kwargs)

        return spy

    for mod in (metadata_module, metadata_columns_module):
        monkeypatch.setattr(mod, "get_format_intput_type", make_spy(mod.get_format_intput_type))
    return calls


def test_second_request_served_from_cache(superuser, monkeypatch):
    client = APIClient()
    client.force_authenticate(superuser)

    calls = _spy_build(monkeypatch)
    first = client.get(COLUMNS_URL)
    assert first.status_code == 200
    assert first.data["code"] == 1000
    built = len(calls)
    assert built > 0

    second = client.get(COLUMNS_URL)
    assert second.status_code == 200
    assert second.data["data"] == first.data["data"]
    # 命中缓存：不再逐字段求值
    assert len(calls) == built


def test_search_fields_cached(superuser, monkeypatch):
    client = APIClient()
    client.force_authenticate(superuser)

    calls = _spy_build(monkeypatch)
    first = client.get(FIELDS_URL)
    assert first.data["code"] == 1000
    built = len(calls)

    second = client.get(FIELDS_URL)
    assert second.data["data"] == first.data["data"]
    assert len(calls) == built


def test_no_cache_query_bypasses(superuser, monkeypatch):
    client = APIClient()
    client.force_authenticate(superuser)

    calls = _spy_build(monkeypatch)
    assert client.get(COLUMNS_URL).data["code"] == 1000
    built = len(calls)

    # 旁路读：重新求值；且不回写缓存
    assert client.get(f"{COLUMNS_URL}?no_cache=1").data["code"] == 1000
    assert len(calls) == built * 2


def test_cache_key_is_user_scoped(superuser):
    """键必须区分用户：字段权限按用户不同，共用键会串号。"""
    from django.test import RequestFactory

    from common.core.modelset.metadata import metadata_cache_key

    class BookViewSet:
        pass

    view = BookViewSet()

    def _request(user):
        request = RequestFactory().get(COLUMNS_URL)
        request.user = user
        return request

    other = type("U", (), {"pk": superuser.pk + 1})()
    assert metadata_cache_key(view, "search_columns", _request(superuser)) != metadata_cache_key(
        view, "search_columns", _request(other)
    )


def test_cache_key_is_application_scoped(superuser):
    """键必须区分应用凭证：同一 owner 的不同应用共享 user_pk，缺凭证维度会串味。"""
    from django.test import RequestFactory

    from common.core.modelset.metadata import metadata_cache_key

    class BookViewSet:
        pass

    view = BookViewSet()

    def _request(application):
        request = RequestFactory().get(COLUMNS_URL)
        request.user = superuser
        # application_of_request 按 request.auth（绑定应用的 PAT）解析——按同一入口打桩
        request.auth = (
            None
            if application is None
            else type("Auth", (), {"api_application_id": application.pk, "api_application": application})()
        )
        return request

    app_a = type("AppA", (), {"pk": "aaa-1"})()
    app_b = type("AppB", (), {"pk": "bbb-2"})()
    keys = {
        metadata_cache_key(view, "search_columns", _request(app_a)),
        metadata_cache_key(view, "search_columns", _request(app_b)),
        metadata_cache_key(view, "search_columns", _request(None)),
    }
    assert len(keys) == 3, "会话与应用凭证（两枚不同凭证）必须得到三个不同缓存键"


def test_fields_param_has_separate_key(superuser, monkeypatch):
    client = APIClient()
    client.force_authenticate(superuser)

    calls = _spy_build(monkeypatch)
    client.get(COLUMNS_URL)
    built = len(calls)
    # ?fields= 收窄序列化器字段：必须独立建键（否则受限响应污染默认键）
    client.get(f"{COLUMNS_URL}?fields=name")
    assert len(calls) > built


def test_with_meta_inline_reuses_metadata_cache(superuser, monkeypatch):
    """列表 with_meta=1 内联元数据：命中缓存时仍能拿到 data 载荷（响应对象语义不变）。"""
    client = APIClient()
    client.force_authenticate(superuser)

    # 先填充两个载荷缓存（独立元数据接口）
    assert client.get(COLUMNS_URL).data["code"] == 1000
    assert client.get(FIELDS_URL).data["code"] == 1000

    calls = _spy_build(monkeypatch)
    response = client.get("/api/demo/book?with_meta=1&page=1&size=10")
    assert response.status_code == 200
    payload = response.data["data"]
    assert isinstance(payload.get("search_columns"), list) and payload["search_columns"]
    assert "search_fields" in payload
    # 内联路径同样命中缓存（未重新逐字段求值）
    assert calls == []


class _CountingCache:
    """转发真实缓存的代理：记录 get / get_many，用于断言「一次往返取多段」。"""

    def __init__(self, inner):
        self._inner = inner
        self.gets = []
        self.get_manys = []

    def get(self, key):
        self.gets.append(key)
        return self._inner.get(key)

    def get_many(self, keys):
        keys = list(keys)
        self.get_manys.append(keys)
        return self._inner.get_many(keys)

    def __getattr__(self, item):
        return getattr(self._inner, item)


def test_with_meta_reads_both_payloads_in_one_round_trip(superuser, monkeypatch):
    """with_meta 内联两段元数据：一次 MGET 取回，且内容与独立接口逐字段一致。"""
    from common.core.modelset import metadata_cache

    client = APIClient()
    client.force_authenticate(superuser)
    columns = client.get(COLUMNS_URL).data["data"]
    fields = client.get(FIELDS_URL).data["data"]

    proxy = _CountingCache(cache)
    monkeypatch.setattr(metadata_cache, "cache", proxy)
    response = client.get("/api/demo/book?with_meta=1&page=1&size=10")

    assert response.status_code == 200
    payload = response.data["data"]
    assert payload["search_columns"] == columns
    assert payload["search_fields"] == fields
    # 两段载荷与当前版本合并成一次 MGET；命中后不再逐键读取
    assert len(proxy.get_manys) == 1
    assert sorted(proxy.get_manys[0]) == sorted(
        [
            _metadata_key(superuser, "search_columns"),
            _metadata_key(superuser, "search_fields"),
            metadata_cache.METADATA_VERSION_KEY,
        ]
    )
    assert proxy.gets == []


def _metadata_key(user, method_name):
    """按视图集 / 用户复算元数据缓存键（与 metadata_cache_key 同口径）。"""
    from django.test import RequestFactory

    from common.core.modelset.metadata import metadata_cache_key

    class BookViewSet:
        pass

    request = RequestFactory().get(COLUMNS_URL)
    request.user = user
    return metadata_cache_key(BookViewSet(), method_name, request)


def test_with_meta_inline_respects_field_narrowing(superuser):
    """合并读取仍按 ?fields= 分键：收窄请求不得复用完整字段面载荷。"""
    client = APIClient()
    client.force_authenticate(superuser)

    full = client.get(COLUMNS_URL).data["data"]
    narrowed = client.get(f"{COLUMNS_URL}?fields=contact_phone").data["data"]
    assert narrowed and len(narrowed) < len(full)

    response = client.get("/api/demo/book?with_meta=1&page=1&size=10&fields=contact_phone")
    assert response.data["data"]["search_columns"] == narrowed


def test_with_meta_inline_rebuilds_after_invalidation(superuser, monkeypatch):
    """整族失效后内联路径必须重建两段载荷，且重建结果与独立接口共用同一份缓存。

    只比对稳定投影（列 key 序列 + 失效后独立接口读到的载荷）：日期类字段的
    ``default`` 是构建时刻的时间戳，两次构建本就不同，不能整包比对。
    """
    from common.core.modelset.metadata import invalidate_metadata_payload_cache

    client = APIClient()
    client.force_authenticate(superuser)
    before_keys = [column["key"] for column in client.get(COLUMNS_URL).data["data"]]

    invalidate_metadata_payload_cache()
    calls = _spy_build(monkeypatch)
    inline = client.get("/api/demo/book?with_meta=1&page=1&size=10").data["data"]

    assert calls, "失效后两段载荷都必须真实重建"
    assert [column["key"] for column in inline["search_columns"]] == before_keys
    # 重建后的载荷写回同一批缓存键：独立接口读到的是同一份内容
    assert client.get(COLUMNS_URL).data["data"] == inline["search_columns"]
    assert client.get(FIELDS_URL).data["data"] == inline["search_fields"]


def test_cache_entry_written_with_ttl(superuser, monkeypatch):
    from common.core.modelset import metadata_cache
    from common.core.modelset.metadata import METADATA_CACHE_TIMEOUT

    writes = []
    original_set = cache.set
    monkeypatch.setattr(
        "django.core.cache.cache.set",
        lambda key, value, timeout=None, **kwargs: (
            writes.append((key, timeout)),
            original_set(key, value, timeout, **kwargs),
        )[1],
    )

    client = APIClient()
    client.force_authenticate(superuser)
    assert client.get(COLUMNS_URL).data["code"] == 1000

    assert METADATA_CACHE_TIMEOUT == 60 * 5
    assert any(
        key.startswith(f"{metadata_cache.PAYLOAD_KEY_PREFIX}BookViewSet_search_columns")
        and timeout == METADATA_CACHE_TIMEOUT
        for key, timeout in writes
    )


NOTIFY_IM_URL = "/api/settings/notify/im/search-columns"


def test_extra_cache_key_hook_separates_channel_scoped_metadata(superuser, monkeypatch):
    """序列化器字段面依赖 ?channel=（get_serializer_class 收敛）的视图集：

    metadata_extra_cache_key 必须并入缓存键——否则首个渠道的元数据被跨渠道
    复用（回归：设置页飞书/钉钉页签互相拿到对方的字段面，飞书页签渲染空白）。
    """
    client = APIClient()
    client.force_authenticate(superuser)

    calls = _spy_build(monkeypatch)
    feishu = client.get(f"{NOTIFY_IM_URL}?channel=feishu")
    assert feishu.status_code == 200
    keys_feishu = [col["key"] for col in feishu.data["data"]]
    assert keys_feishu and all(key.startswith("FEISHU") for key in keys_feishu)

    # 换渠道：不得命中飞书的缓存（修复前返回飞书字段面），须真实重建
    dingtalk = client.get(f"{NOTIFY_IM_URL}?channel=dingtalk")
    keys_dingtalk = [col["key"] for col in dingtalk.data["data"]]
    assert keys_dingtalk and all(key.startswith("DINGTALK") for key in keys_dingtalk)
    assert len(calls) > 0

    # 同渠道再次请求：仍命中缓存
    built = len(calls)
    again = client.get(f"{NOTIFY_IM_URL}?channel=dingtalk")
    assert [col["key"] for col in again.data["data"]] == keys_dingtalk
    assert len(calls) == built


def test_tag_creation_invalidates_embedded_options(superuser):
    """嵌入元数据的引用数据（标签选项）变更须整族失效载荷缓存。

    回归（e2e 并行实测）：先预热用户列表元数据（选项不含新标签）→ ORM 新建
    标签（内置同步等 ORM 直改路径同样要触发，故失效挂模型信号）→ 再取元数据
    必须看到新标签，而非命中 TTL 内的旧载荷。
    """
    from system.models.tag import Tag

    client = APIClient()
    client.force_authenticate(superuser)

    def _tag_options():
        data = client.get("/api/identity/user/search-fields").data["data"]
        tag_col = next(col for col in data if col["key"] == "tag")
        return [item["value"] for item in (tag_col.get("choices") or [])]

    assert "回归标签e2e" not in _tag_options()
    Tag.objects.create(name="回归标签e2e")
    assert "回归标签e2e" in _tag_options()


class _FakeLock:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _RecordingCache:
    """可编排的缓存替身：按序返回 get 结果、记录 set 与锁获取。

    ``get_many`` 与真实后端同形——一次取回条目与当前版本（版本键固定返回
    :data:`_VERSION`，不消耗编排序列）；编排的条目值须是 ``(版本, 载荷)`` 形态。
    """

    def __init__(self, gets=None, lock_error=None):
        self._gets = list(gets or [])
        self.get_calls = 0
        self.set_calls = []
        self.locked = 0
        self._lock_error = lock_error

    def get(self, key):
        self.get_calls += 1
        if self._gets:
            return self._gets.pop(0)
        return None

    def get_many(self, keys):
        result = {}
        for key in keys:
            if key == metadata_cache.METADATA_VERSION_KEY:
                result[key] = _VERSION
                continue
            value = self.get(key)
            if value is not None:
                result[key] = value
        return result

    def set(self, key, value, timeout):
        self.set_calls.append((key, value, timeout))

    def lock(self, *args, **kwargs):
        if self._lock_error:
            raise self._lock_error
        self.locked += 1
        return _FakeLock()


_VERSION = 1


class TestSingleFlight:
    """单飞重建（与 MagicCacheResponse 同范式）：冷缓存击穿只回源一次。"""

    def test_lock_second_check_reuses_winner(self, monkeypatch):
        """进入锁前未命中、锁内命中（并发对手已完成重建）时不再重建、不回写。"""
        fake = _RecordingCache(gets=[None, (_VERSION, ["cached"])])
        monkeypatch.setattr(metadata_cache, "cache", fake)
        built = []

        def builder():
            built.append(1)
            return ["built"]

        result = metadata_cache.cached_payload("k", 60, builder)
        assert result == ["cached"]
        assert built == []
        assert fake.locked == 1
        assert fake.set_calls == []

    def test_miss_builds_and_writes_once(self, monkeypatch):
        fake = _RecordingCache()
        monkeypatch.setattr(metadata_cache, "cache", fake)
        result = metadata_cache.cached_payload("k", 60, lambda: ["built"])
        assert result == ["built"]
        assert fake.set_calls == [("k", (_VERSION, ["built"]), 60)]

    def test_lock_timeout_falls_back_to_direct_build(self, monkeypatch):
        """等锁超时（生产 redis LockError）：降级直接重建，不把争用升级为错误。"""
        from redis.exceptions import LockError

        fake = _RecordingCache(lock_error=LockError("timeout"))
        monkeypatch.setattr(metadata_cache, "cache", fake)
        assert metadata_cache.cached_payload("k", 60, lambda: ["direct"]) == ["direct"]
        assert fake.set_calls == []

    def test_none_build_result_not_cached(self, monkeypatch):
        """构建失败（None）不写缓存——避免把失败态缓存成「成功但残缺」。"""
        fake = _RecordingCache()
        monkeypatch.setattr(metadata_cache, "cache", fake)
        assert metadata_cache.cached_payload("k", 60, lambda: None) is None
        assert fake.set_calls == []

    def test_bypass_skips_cache(self, monkeypatch):
        fake = _RecordingCache(gets=[(_VERSION, ["stale"])])
        monkeypatch.setattr(metadata_cache, "cache", fake)
        assert metadata_cache.cached_payload("k", 60, lambda: ["fresh"], bypass=True) == ["fresh"]
        assert fake.get_calls == 0
        assert fake.set_calls == []


class _StoreCache:
    """进程内字典后端：只有 get_many / set / add / incr / lock——没有 delete_pattern，
    实现若退回按键删除会直接 AttributeError。"""

    def __init__(self):
        self.data: dict = {}

    def get_many(self, keys):
        return {key: self.data[key] for key in keys if key in self.data}

    def set(self, key, value, timeout):
        self.data[key] = value

    def add(self, key, value, timeout):
        if key in self.data:
            return False
        self.data[key] = value
        return True

    def incr(self, key, delta=1):
        self.data[key] += delta
        return self.data[key]

    def lock(self, *args, **kwargs):
        return _FakeLock()


class TestVersionedInvalidation:
    """整族失效 = 翻转版本：条目原地不动只是不再命中，开销与键空间大小无关。"""

    @pytest.fixture
    def store(self, monkeypatch):
        store = _StoreCache()
        # 载荷读写与版本翻转分处两个模块，各自持有后端引用：替身必须同时注入
        monkeypatch.setattr(metadata_cache, "cache", store)
        monkeypatch.setattr(cache_version, "cache", store)
        return store

    def test_invalidate_flips_version_without_touching_entries(self, store):
        version_key = metadata_cache.METADATA_VERSION_KEY
        assert metadata_cache.cached_payload("k", 60, lambda: ["v1"]) == ["v1"]
        first_version = store.data[version_key]

        metadata_cache.invalidate_payloads()

        assert store.data[version_key] == first_version + 1
        assert store.data["k"] == (first_version, ["v1"])  # 旧条目原地不动，等 TTL 回收
        assert metadata_cache.cached_payload("k", 60, lambda: ["v2"]) == ["v2"]
        assert store.data["k"] == (first_version + 1, ["v2"])

    def test_entry_built_during_invalidation_is_not_served(self, store):
        """构建期间发生失效：写回的条目带构建前的旧版本，下一次读取重新构建。"""

        def builder():
            metadata_cache.invalidate_payloads()
            return ["built-from-stale-source"]

        assert metadata_cache.cached_payload("k", 60, builder) == ["built-from-stale-source"]
        assert metadata_cache.cached_payload("k", 60, lambda: ["fresh"]) == ["fresh"]

    def test_legacy_plain_payload_is_treated_as_miss(self, store):
        """旧格式（裸载荷）条目与其它版本的条目都按未命中处理，不把整包当成载荷返回。"""
        store.data[metadata_cache.METADATA_VERSION_KEY] = 7
        store.data["legacy"] = ["legacy-payload"]
        store.data["other-version"] = (6, ["revoked"])
        assert metadata_cache.cached_payload("legacy", 60, lambda: ["fresh"]) == ["fresh"]
        assert metadata_cache.cached_payload("other-version", 60, lambda: ["fresh"]) == ["fresh"]

    def test_read_payloads_filters_stale_segments(self, store):
        store.data[metadata_cache.METADATA_VERSION_KEY] = 3
        store.data["hit"] = (3, ["a"])
        store.data["stale"] = (2, ["b"])
        assert metadata_cache.read_payloads(["hit", "stale", "missing"]) == {"hit": ["a"]}

    def test_missing_version_key_initializes_to_unpredictable_value(self, store):
        """版本键被驱逐后不得回到固定初值：否则失效前写入的同版本条目会重新可达。"""
        store.data["k"] = (1, ["revoked-before-eviction"])  # 假设历史版本曾是 1
        assert metadata_cache.cached_payload("k", 60, lambda: ["rebuilt"]) == ["rebuilt"]
        assert store.data[metadata_cache.METADATA_VERSION_KEY] > 1_000_000

    def test_unreadable_version_disables_caching_for_this_call(self, store):
        store.data[metadata_cache.METADATA_VERSION_KEY] = "corrupt"
        assert metadata_cache.cached_payload("k", 60, lambda: ["fresh"]) == ["fresh"]
        assert "k" not in store.data


class _BrokenCache:
    """缓存后端抖动替身：get / get_many / lock / set 抛连接异常。"""

    def get(self, key):
        raise ConnectionError("cache down")

    def get_many(self, keys):
        raise ConnectionError("cache down")

    def lock(self, *args, **kwargs):
        raise ConnectionError("cache down")

    def set(self, key, value, timeout):
        raise ConnectionError("cache down")


class TestCacheFailureFallback:
    """缓存后端不可用必须降级为直接构建：读缓存是优化，不是正确性要求。

    历史缺陷：只捕 LockError，连接抖动或无 lock() 的后端会让元数据端点直接 500。
    """

    def test_read_failure_falls_back_to_build(self, monkeypatch):
        from common.core.modelset import metadata_cache

        monkeypatch.setattr(metadata_cache, "cache", _BrokenCache())
        assert metadata_cache.cached_payload("k", 60, lambda: ["fresh"]) == ["fresh"]

    def test_lock_unavailable_falls_back_to_build(self, monkeypatch):
        from common.core.modelset import metadata_cache

        class _NoLockCache(_BrokenCache):
            def get_many(self, keys):
                return {metadata_cache.METADATA_VERSION_KEY: 1}  # 读正常但无锁能力（本地内存缓存）

        monkeypatch.setattr(metadata_cache, "cache", _NoLockCache())
        assert metadata_cache.cached_payload("k", 60, lambda: ["fresh"]) == ["fresh"]

    def test_builder_error_inside_lock_not_retried(self, monkeypatch):
        """builder 自身异常原样上抛且不二次构建（build_started 标记）。"""
        from common.core.modelset import metadata_cache

        calls = []

        class _WorkingCache:
            def get_many(self, keys):
                return {metadata_cache.METADATA_VERSION_KEY: 1}  # 读正常（未命中）

            def lock(self, *args, **kwargs):
                return _FakeLock()

            def set(self, key, value, timeout):
                pass

        def builder():
            calls.append(1)
            raise RuntimeError("build failed")

        monkeypatch.setattr(metadata_cache, "cache", _WorkingCache())
        with pytest.raises(RuntimeError):
            metadata_cache.cached_payload("k", 60, builder)
        assert len(calls) == 1
