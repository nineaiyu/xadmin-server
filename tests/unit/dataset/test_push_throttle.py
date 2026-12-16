# -*- coding: utf-8 -*-
"""beat 推送节流：单次 Redis 往返的原子占位（Lua），以及后端不支持时的回退路径。

守护点：
- 一次推送只有 1 次缓存往返（原子脚本），不再走 get / add / set 三步；
- 首次推送同时落占位键与时间戳键，时间戳照旧可被既有观测读成 int epoch 秒；
- 窗口内跳过、时间戳到期放行、脏时间戳视同未推送；
- 并发两方只有一个赢者；缓存后端不支持 Lua 时回退路径语义一致。
"""

import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from django.core.cache import caches

import dataset.utils.push_throttle as throttle
from dataset.utils.push_throttle import push_due
from dataset.ws_dashboard import (
    MIN_DATA_PUSH_INTERVAL,
    claim_dashboard_push,
    dashboard_push_claim_key,
    dashboard_push_ts_key,
)
from dataset.ws_screen import (
    claim_screen_push,
    data_push_interval,
    screen_push_claim_key,
    screen_push_ts_key,
)

cache = caches["default"]


def _skip_without_lua() -> None:
    """非 Redis 缓存后端（sqlite/in-memory 档之外的自定义后端）无原子脚本：跳过 Lua 专属断言。"""
    if throttle._redis_pair() is None:
        pytest.skip("缓存后端不支持原子脚本（走回退路径）")


@pytest.fixture
def screen():
    """虚拟大屏：claim 只用到 pk / refresh，无需建表。"""
    item = SimpleNamespace(pk=f"push-throttle-{uuid.uuid4().hex[:8]}", refresh=60)
    yield item
    for key in (screen_push_ts_key(item.pk), screen_push_claim_key(item.pk)):
        cache.delete(key)


@pytest.fixture
def dashboard_pk():
    pk = f"push-throttle-dash-{uuid.uuid4().hex[:8]}"
    yield pk
    for key in (dashboard_push_ts_key(pk), dashboard_push_claim_key(pk)):
        cache.delete(key)


class TestAtomicClaim:
    def test_single_round_trip_and_no_legacy_calls(self, monkeypatch, screen):
        """一次推送 = 1 次原子脚本往返，且不再发生 get / add / set。"""
        pair = throttle._redis_pair()
        if pair is None:
            pytest.skip("缓存后端不支持原子脚本（走回退路径）")
        client, raw = pair
        evals: list = []

        class CountingRaw:
            def eval(self, *args, **kwargs):
                evals.append(args)
                return raw.eval(*args, **kwargs)

        legacy: list[str] = []
        for name in ("get", "set", "add"):
            monkeypatch.setattr(cache, name, lambda *args, _name=name, **kwargs: legacy.append(_name))
        monkeypatch.setattr(throttle, "_redis_pair", lambda: (client, CountingRaw()))

        assert claim_screen_push(screen) is True
        assert len(evals) == 1  # 单次往返
        assert legacy == []  # 三步旧路径一次都没走

    def test_first_push_writes_claim_and_timestamp(self, screen):
        """首次推送落占位键 + 时间戳键，时间戳可被既有观测读成 int。"""
        _skip_without_lua()
        now = int(time.time())
        assert claim_screen_push(screen, now=now) is True
        assert cache.get(screen_push_ts_key(screen.pk)) == now
        assert cache.get(screen_push_claim_key(screen.pk)) == now
        assert cache.ttl(screen_push_claim_key(screen.pk)) <= data_push_interval(screen)

    def test_window_blocks_then_stale_timestamp_allows(self, screen):
        """窗口内跳过；时间戳到期（占位键也随之到期）后放行。"""
        _skip_without_lua()
        now = int(time.time())
        interval = data_push_interval(screen)
        assert claim_screen_push(screen, now=now) is True
        assert claim_screen_push(screen, now=now + interval - 1) is False
        # 占位键到期释放，但时间戳未满一个周期仍拦住本轮
        cache.delete(screen_push_claim_key(screen.pk))
        assert claim_screen_push(screen, now=now) is False
        assert claim_screen_push(screen, now=now + interval) is True

    def test_dirty_timestamp_treated_as_unpushed(self, screen):
        """脏时间戳（历史值 / 非数字）视同未推送，与 Python 侧判定同口径。"""
        _skip_without_lua()
        pair = throttle._redis_pair()
        assert pair is not None
        client, raw = pair
        raw.set(client.make_key(screen_push_ts_key(screen.pk)), "not-a-number")
        assert claim_screen_push(screen) is True

    def test_concurrent_claims_have_single_winner(self, screen):
        """并发两方只有一个赢者（SET NX 在脚本内原子）。"""
        _skip_without_lua()
        now = int(time.time())
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [future.result() for future in [pool.submit(claim_screen_push, screen, now) for _ in range(2)]]
        assert sorted(results) == [False, True]

    def test_dashboard_shares_atomic_path(self, dashboard_pk):
        """仪表盘与大屏同一实现：单次往返 + 同样的键语义。"""
        _skip_without_lua()
        now = int(time.time())
        assert claim_dashboard_push(dashboard_pk, now=now) is True
        assert cache.get(dashboard_push_ts_key(dashboard_pk)) == now
        assert claim_dashboard_push(dashboard_pk, now=now) is False
        assert cache.ttl(dashboard_push_claim_key(dashboard_pk)) <= MIN_DATA_PUSH_INTERVAL


class TestLegacyFallback:
    def test_fallback_keeps_semantics_without_lua(self, monkeypatch, screen):
        """后端不支持原子脚本时回退三步旧路径：判定 / 占位 / 时间戳语义一致。"""
        monkeypatch.setattr(throttle, "_redis_pair", lambda: None)
        now = int(time.time())
        assert claim_screen_push(screen, now=now) is True
        assert cache.get(screen_push_ts_key(screen.pk)) == now
        assert cache.get(screen_push_claim_key(screen.pk)) == now
        assert claim_screen_push(screen, now=now + 1) is False  # 窗口内
        cache.delete(screen_push_claim_key(screen.pk))
        assert claim_screen_push(screen, now=now) is False  # 时间戳仍拦住
        assert claim_screen_push(screen, now=now + data_push_interval(screen)) is True

    def test_fallback_uses_three_cache_calls(self, monkeypatch, screen):
        """回退路径每次推送 3 次缓存调用（判定 + 占位 + 时间戳），不静默退化成无节流。"""
        monkeypatch.setattr(throttle, "_redis_pair", lambda: None)
        calls: list[str] = []
        # 运行时取当前后端：模块级 cache 引用在其它用例 override_settings 后会变陈旧，
        # 打补丁打不到 claim 内部 ``from django.core.cache import cache`` 的实际实例。
        backend = caches["default"]
        originals = {name: getattr(backend, name) for name in ("get", "add", "set")}

        def record(name):
            def wrapper(*args, **kwargs):
                calls.append(name)
                return originals[name](*args, **kwargs)

            return wrapper

        for name in ("get", "add", "set"):
            monkeypatch.setattr(backend, name, record(name))

        assert claim_screen_push(screen) is True
        assert calls == ["get", "add", "set"]
        # 二次推送只做判定（窗口内直接返回），不写任何键
        calls.clear()
        assert claim_screen_push(screen) is False
        assert calls == ["get"]

    def test_push_due_helper_semantics(self, screen):
        """回退路径共用的判定入口：无键即到期、窗口内未到期、脏值视同未推送。"""
        now = int(time.time())
        assert push_due(screen_push_ts_key(screen.pk), 60, now) is True
        cache.set(screen_push_ts_key(screen.pk), now - 5, 7200)
        assert push_due(screen_push_ts_key(screen.pk), 60, now) is False
        cache.set(screen_push_ts_key(screen.pk), now - 60, 7200)
        assert push_due(screen_push_ts_key(screen.pk), 60, now) is True
        cache.set(screen_push_ts_key(screen.pk), "dirty", 7200)
        assert push_due(screen_push_ts_key(screen.pk), 60, now) is True
