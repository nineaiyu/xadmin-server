# -*- coding: utf-8 -*-
"""数据字典读取的请求级 memo 与 usage 观测批量回写。

背景：`DictChoiceField.bind → resolve_choices → get_dict_items` 位于列表接口的逐请求
热路径上，每次序列化器实例化都会读一次 Redis 并连写两次消费观测（次数/最近使用），
单次构建实测约 1.5ms / 3 次 Redis 往返。本模块钉住两条优化后的语义边界：

- **请求级 memo**：同一请求内同字典（同语言）只读一次缓存；跨请求不共享（失效信号
  与 TTL 仍是唯一正确性来源），无请求上下文（celery / WS / 脚本）不启用 memo；
- **usage 批量回写**：消费计数进程内累计后按间隔回写，加载失败立即回写；
  `dict_usage` 取值前先回写，因此对外读数不因批量而少计；回写失败要把增量放回队列。
"""

import pytest
from django.test import RequestFactory

from common.local import set_current_request
from system.models.dict import DataDict
from system.utils.platform import dict as dict_utils
from system.utils.platform.dict import (
    DICT_USAGE_PREFIX,
    dict_usage,
    get_dict_items,
    record_dict_usage,
)

pytestmark = pytest.mark.django_db


class _CountingCache:
    """计数代理：记录 get/add/incr/set 的键（真实读写仍走 Redis）。"""

    def __init__(self, real):
        self._real = real
        self.gets: list[str] = []
        self.writes: list[str] = []

    def get(self, key, *args, **kwargs):
        self.gets.append(key)
        return self._real.get(key, *args, **kwargs)

    def add(self, key, *args, **kwargs):
        self.writes.append(key)
        return self._real.add(key, *args, **kwargs)

    def incr(self, key, *args, **kwargs):
        self.writes.append(key)
        return self._real.incr(key, *args, **kwargs)

    def set(self, key, *args, **kwargs):
        self.writes.append(key)
        return self._real.set(key, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.fixture
def counting_cache(monkeypatch):
    from django.core.cache import cache

    proxy = _CountingCache(cache)
    monkeypatch.setattr(dict_utils, "cache", proxy)
    return proxy


@pytest.fixture
def request_context(superuser):
    """绑定一个请求到 thread-local（序列化器与字典 memo 都读它），测试后自动清理。

    用户按超管形态构造：本模块只关心字典读取，不引入字段白名单收窄；
    用真实 superuser 是为了让 DataDict 的自动 creator 落库可赋值。
    """
    request = RequestFactory().get("/api/system/dict/items")
    request.user = superuser
    set_current_request(request)
    yield
    set_current_request(None)


@pytest.fixture
def fresh_usage_state(monkeypatch):
    """隔离进程内 usage 累计状态，避免用例之间互相影响。"""
    monkeypatch.setattr(dict_utils, "_usage_pending", {})
    monkeypatch.setattr(dict_utils, "_usage_failed_pending", {})
    monkeypatch.setattr(dict_utils, "_usage_last_flush", {})


def _make_dict(code: str, label: str, items: list[tuple[str, str]]) -> None:
    parent = DataDict.objects.create(code=code, label=label)
    for index, (value, item_label) in enumerate(items):
        DataDict.objects.create(parent=parent, code=value, label=item_label, value=value, sort=index)


class TestDictRequestMemo:
    def test_same_request_reads_dict_once(self, request_context, counting_cache):
        _make_dict("memo_same", "同请求一次", [("a", "A"), ("b", "B")])
        for _ in range(3):
            assert [item["value"] for item in get_dict_items("memo_same")] == ["a", "b"]
        reads = [key for key in counting_cache.gets if key == "data_dict_memo_same"]
        assert len(reads) == 1, "同一请求内同字典只应读一次缓存"

    def test_three_serializer_builds_read_dict_once(self, request_context, counting_cache):
        """列表热路径实证：同请求内三次序列化器构建（每次都会绑定字典字段）只读一次缓存。"""
        from identity.serializers.user import UserSerializer

        for _ in range(3):
            fields = UserSerializer().fields
            assert "gender" in fields
        reads = [key for key in counting_cache.gets if key == "data_dict_user_gender"]
        assert len(reads) == 1, f"三次构建应只读一次字典，实际 {len(reads)} 次"

    def test_different_codes_not_mixed(self, request_context, counting_cache):
        _make_dict("memo_first", "第一本", [("a", "A")])
        _make_dict("memo_second", "第二本", [("b", "B")])
        assert [item["value"] for item in get_dict_items("memo_first")] == ["a"]
        assert [item["value"] for item in get_dict_items("memo_second")] == ["b"]
        assert [item["value"] for item in get_dict_items("memo_first")] == ["a"]
        assert len([key for key in counting_cache.gets if key.startswith("data_dict_memo_f")]) == 1
        assert len([key for key in counting_cache.gets if key.startswith("data_dict_memo_s")]) == 1

    def test_language_scoped_within_request(self, request_context):
        """同请求不同语言不共用 memo（label 按语言本地化）。"""
        from django.utils import translation

        parent = DataDict.objects.create(code="memo_lang", label="语言")
        DataDict.objects.create(parent=parent, code="on", label="启用中", label_en="Enabled", value="on")

        with translation.override("zh-hans"):
            assert get_dict_items("memo_lang")[0]["label"] == "启用中"
        with translation.override("en"):
            assert get_dict_items("memo_lang")[0]["label"] == "Enabled"

    def test_no_request_context_reads_cache_each_time(self, counting_cache):
        set_current_request(None)
        _make_dict("memo_norequest", "无请求", [("a", "A")])
        for _ in range(2):
            get_dict_items("memo_norequest")
        reads = [key for key in counting_cache.gets if key == "data_dict_memo_norequest"]
        assert len(reads) == 2, "无请求上下文不启用 memo（行为与原先逐次读缓存一致）"

    def test_invalidation_signal_clears_memo_in_same_request(self, request_context):
        """缓存失效信号对请求内 memo 同样生效：同一请求内建项后立即可见。"""
        parent = DataDict.objects.create(code="memo_invalid", label="失效")
        assert get_dict_items("memo_invalid") == []
        DataDict.objects.create(parent=parent, code="new", label="新项", value="new")
        assert [item["value"] for item in get_dict_items("memo_invalid")] == ["new"]

    def test_memo_not_shared_across_requests(self):
        parent = DataDict.objects.create(code="memo_cross", label="跨请求")
        assert get_dict_items("memo_cross") == []
        DataDict.objects.filter(code="memo_cross").update(label="改名")
        DataDict.objects.create(parent=parent, code="item", label="项", value="item")
        # 新请求（thread-local 已清理）重新读缓存：信号已使缓存与代际失效
        set_current_request(None)
        assert [item["value"] for item in get_dict_items("memo_cross")] == ["item"]


@pytest.fixture
def unique_usage_code():
    """usage 计数在 Redis 有 7 天 TTL：用唯一 code 隔离跨轮次残留。"""
    import uuid

    return f"usage_probe_{uuid.uuid4().hex[:10]}"


class TestDictUsageBatching:
    def test_usage_counts_preserved_with_batched_writes(
        self, fresh_usage_state, counting_cache, monkeypatch, unique_usage_code
    ):
        monkeypatch.setattr(dict_utils, "DICT_USAGE_FLUSH_INTERVAL", 3600.0)
        code = unique_usage_code
        for _ in range(10):
            record_dict_usage(code)
        count_key = f"{DICT_USAGE_PREFIX}count_{code}"
        # 一次回写最多两条命令（add 探测 + incr 累加）：10 次消费只应回写一轮
        writes_before_read = len([key for key in counting_cache.writes if key == count_key])
        assert writes_before_read <= 2, "间隔内的消费应合并回写（不得逐次写 Redis）"
        assert dict_usage(code)["usage_count"] == 10, "批量回写不得让观测读数变少"

    def test_usage_flushed_again_after_interval(self, fresh_usage_state, monkeypatch, unique_usage_code):
        monkeypatch.setattr(dict_utils, "DICT_USAGE_FLUSH_INTERVAL", 0.0)
        code = unique_usage_code
        assert dict_usage(code)["usage_count"] == 0
        record_dict_usage(code)
        record_dict_usage(code)
        # 间隔为 0 → 逐次回写（等价原语义）
        assert dict_usage(code)["usage_count"] == 2

    def test_usage_failure_recorded_immediately(self, fresh_usage_state, monkeypatch, unique_usage_code):
        monkeypatch.setattr(dict_utils, "DICT_USAGE_FLUSH_INTERVAL", 3600.0)
        record_dict_usage(unique_usage_code, failed=True)
        usage = dict_usage(unique_usage_code)
        assert usage["load_failure_count"] == 1, "加载失败是稀疏事件，需立即回写"
        assert usage["usage_count"] == 1

    def test_usage_write_failure_keeps_counts(self, fresh_usage_state, monkeypatch, unique_usage_code):
        """回写失败不得丢计数：增量放回队列，下次回写补齐。"""
        from django.core.cache import cache

        code = unique_usage_code
        count_key = f"{DICT_USAGE_PREFIX}count_{code}"
        cache.set(count_key, 1, 600)  # 已存在 → 走 incr 分支

        class _FlakyCache(_CountingCache):
            def incr(self, key, *args, **kwargs):
                if key == count_key:
                    raise RuntimeError("redis blip")
                return super().incr(key, *args, **kwargs)

        monkeypatch.setattr(dict_utils, "cache", _FlakyCache(cache))
        monkeypatch.setattr(dict_utils, "DICT_USAGE_FLUSH_INTERVAL", 3600.0)
        record_dict_usage(code)
        assert dict_utils._usage_pending.get(code) == 1, "失败增量应放回待回写队列"

        # 恢复真实缓存后回写：累计值补齐（原有 1 + 补写 1）
        monkeypatch.setattr(dict_utils, "cache", cache)
        assert dict_usage(code)["usage_count"] == 2
