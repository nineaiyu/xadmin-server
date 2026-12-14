#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""健康探测：并行化与总超时预算（故障依赖不得拖挂容器 healthcheck）。

背景（故障演练实测）：Redis 被冻结时串行探测累计超过 8 秒，超过 compose
healthcheck 的 5 秒超时，健康状态会被误判——probe_all 以并行 + 预算收敛。
"""

import time


class TestProbeAll:
    def test_returns_all_probes(self):
        from common.utils import health

        results = health.probe_all()
        # storage 为新增的可观测项（不参与 health 的 status 判定）
        assert set(results.keys()) == {"db", "redis", "celery", "storage"}
        for value in results.values():
            assert isinstance(value, tuple) and len(value) == 2

    def test_storage_probe_local_writable(self):
        """本地后端：MEDIA_ROOT 可写即视为可达。"""
        from common.utils import health

        ok, cost = health.probe_storage()
        assert ok is True
        assert isinstance(cost, float)

    def test_storage_probe_path_is_unique_per_call(self):
        """并发安全：探针文件必须按调用唯一命名。

        回归背景（2026-09-25 全量 -n auto 实测偶发）：固定名 `.storage_probe` 下，
        healthcheck / 多 worker 并发「先写后删」互相踩踏——后到者 os.remove 抛
        FileNotFoundError → 探测被误判为不可达（隔离复跑必过，易当作负载瞬态）。
        """
        from common.storage.utils import _storage_probe_path

        paths = {_storage_probe_path("/tmp/media") for _ in range(5)}
        assert len(paths) == 5

    def test_storage_probe_concurrent_calls_all_succeed(self):
        """8 路并发探测互不影响（固定文件名会让其中一部分误判不可达）。"""
        from concurrent.futures import ThreadPoolExecutor

        from common.storage.utils import storage_probe

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _index: storage_probe(), range(8)))
        assert all(ok for ok, _ in results), results

    def test_slow_probe_times_out_without_blocking(self, monkeypatch):
        """单项超预算：该项判失败，且总耗时不被慢探测拖长。"""
        from common.utils import health

        def slow():
            time.sleep(1.2)
            return True, 1.2

        monkeypatch.setattr(health, "probe_redis", slow)
        monkeypatch.setattr(health, "probe_db", lambda: (True, 0.001))
        monkeypatch.setattr(health, "probe_celery", lambda: (True, 0.001))

        started = time.time()
        results = health.probe_all(timeout=0.2)
        elapsed = time.time() - started

        assert results["redis"] == (False, "probe timeout")
        assert results["db"] == (True, 0.001)
        assert results["celery"] == (True, 0.001)
        assert elapsed < 0.8, f"总耗时应受预算约束，实际 {elapsed:.2f}s"

    def test_probe_exception_returns_failure(self, monkeypatch):
        """探测函数抛异常：按失败返回，不中断整体探测。"""
        from common.utils import health

        def boom():
            raise RuntimeError("redis down")

        monkeypatch.setattr(health, "probe_redis", boom)
        # 本用例只验证「异常按失败返回」，不验证预算：xdist 满载时线程调度可能
        # 超过 1s，超时分支会先返回 `probe timeout`，让断言变成对机器负载的依赖
        results = health.probe_all(timeout=10)
        ok, cost = results["redis"]
        assert ok is False
        assert "redis down" in cost


class TestProbeCeleryCache:
    """celery 探测缓存（2030-04）：TTL 内复用、过期返回旧值 + 后台刷新、跳过配置。"""

    def test_cache_hit_returns_last_value(self, monkeypatch):
        import time

        import common.utils.health as health

        monkeypatch.setattr(health, "_celery_probe_cache", {"at": time.time(), "value": (True, 0.5)})
        assert health.probe_celery() == (True, 0.5)

    def test_expired_cache_returns_stale_and_refreshes_in_background(self, monkeypatch):
        """过期时立即返回旧值（不阻塞），后台线程刷新出真实结果。"""
        import time
        import types

        import common.utils.health as health

        cache = {"at": 0.0, "value": (False, 0.0)}
        monkeypatch.setattr(health, "_celery_probe_cache", cache)
        monkeypatch.setattr(health, "_CELERY_PROBE_TIMEOUT", 0.05)

        class _FakeInspect:
            @staticmethod
            def ping():
                time.sleep(0.1)  # 模拟真实收集窗口耗时：确保本次调用先返回旧值
                return {"celery@w1": {"ok": "pong"}}

        class _FakeControl:
            @staticmethod
            def inspect(timeout=None):
                return _FakeInspect()

        # health 经 celery.current_app 取 app（不再 import server.celery），
        # 桩替换 celery 模块命名空间里的 current_app 绑定，monkeypatch 自动还原
        monkeypatch.setattr("celery.current_app", types.SimpleNamespace(control=_FakeControl()))

        # 前序测试可能触发过真实后台刷新：等其释放锁（避免本次刷新被防重入锁跳过），
        # 且该线程可能横跨 monkeypatch 时刻写入了本 dict——等锁后再重置一次缓存状态
        for _ in range(300):
            if health._celery_probe_refreshing.acquire(blocking=False):
                health._celery_probe_refreshing.release()
                break
            time.sleep(0.02)
        cache["at"] = 0.0
        cache["value"] = (False, 0.0)

        assert health.probe_celery() == (False, 0.0)  # 首次返回旧值（毫秒级）
        for _ in range(100):  # 等后台刷新写入
            if cache["value"][0] is True:
                break
            time.sleep(0.01)
        assert cache["value"][0] is True
        assert cache["at"] > 0

    def test_skip_setting_short_circuits(self, settings):
        import common.utils.health as health

        settings.HEALTH_CHECK_SKIP_CELERY = True
        assert health.probe_celery() == (False, 0.0)


import pytest


@pytest.mark.django_db
class TestProbePoolIsolation:
    """每项探测独立单槽池：挂起的 storage 不会把 db/redis 的调度挤掉。"""

    def test_each_probe_has_own_pool(self):
        from common.utils import health

        pools = [health._probe_pools[name] for name in ("db", "redis", "celery", "storage")]
        assert len({id(pool) for pool in pools}) == 4

    def test_hung_storage_does_not_block_db(self, monkeypatch):
        import threading

        from common.utils import health

        release = threading.Event()

        def hung():
            release.wait(timeout=5)
            return False, "storage down"

        monkeypatch.setattr(health, "probe_storage", hung)
        try:
            first = health.probe_all(timeout=0.2)
            second = health.probe_all(timeout=0.2)
        finally:
            release.set()

        assert first["storage"] == (False, "probe timeout")
        assert second["db"][0] is True, second
        assert second["redis"][0] is True, second
