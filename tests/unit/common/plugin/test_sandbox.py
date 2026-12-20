# -*- coding: utf-8 -*-
"""插件沙箱守护：策略校验、熔断器、进程内 / 子进程沙箱与降级语义。"""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import common
from common.core.plugin.sandbox import (
    STAT_KEYS,
    CircuitBreaker,
    InProcessSandbox,
    SandboxError,
    SandboxManager,
    SandboxPolicy,
    SandboxResult,
    SubprocessSandbox,
    get_sandbox_manager,
    reset_sandbox_manager,
)

TARGET_MODULE = "tests.unit.common.plugin._sandbox_targets"
PACKAGES_ROOT = str(Path(common.__file__).resolve().parents[1])


def _target(name):
    return f"{TARGET_MODULE}:{name}"


class FakeClock:
    """可推进的假时钟（秒）。"""

    def __init__(self, start=1000.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@pytest.fixture(autouse=True)
def _reset_manager():
    reset_sandbox_manager()
    yield
    reset_sandbox_manager()


@pytest.fixture
def inprocess_factory():
    created = []

    def _factory(policy=None, clock=None):
        sandbox = InProcessSandbox(policy, clock=clock)
        created.append(sandbox)
        return sandbox

    yield _factory
    for sandbox in created:
        sandbox.shutdown(wait=False)


class TestSandboxPolicy:
    def test_defaults(self):
        policy = SandboxPolicy()
        assert policy.mode == "inprocess"
        assert policy.timeout_ms == 5000
        assert policy.max_concurrency == 4
        assert policy.circuit_breaker_threshold == 5
        assert policy.reset_ms == 30000
        assert (policy.memory_mb, policy.cpu_seconds) == (0, 0)

    def test_from_mapping_accepts_camel_and_snake_case(self):
        camel = SandboxPolicy.from_mapping({"mode": "subprocess", "timeoutMs": 100, "maxConcurrency": 2})
        snake = SandboxPolicy.from_mapping({"mode": "subprocess", "timeout_ms": 100, "max_concurrency": 2})
        assert camel == snake
        assert camel.mode == "subprocess"
        assert camel.timeout_ms == 100
        assert camel.max_concurrency == 2

    def test_from_mapping_rejects_unknown_key_and_non_mapping(self):
        with pytest.raises(ValueError, match="未知字段"):
            SandboxPolicy.from_mapping({"timeoutMs": 100, "bogus": 1})
        with pytest.raises(ValueError, match="映射"):
            SandboxPolicy.from_mapping([])

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("mode", "thread"),
            ("mode", 1),
            ("timeout_ms", 0),
            ("timeout_ms", -1),
            ("timeout_ms", "100"),
            ("timeout_ms", True),
            ("max_concurrency", 0),
            ("circuit_breaker_threshold", 0),
            ("reset_ms", 0),
            ("memory_mb", -1),
            ("cpu_seconds", -1),
            ("cpu_seconds", False),
        ],
    )
    def test_invalid_values_raise_value_error(self, field, value):
        with pytest.raises(ValueError):
            SandboxPolicy(**{field: value})

    def test_zero_resource_limits_allowed(self):
        policy = SandboxPolicy(memory_mb=0, cpu_seconds=0)
        assert (policy.memory_mb, policy.cpu_seconds) == (0, 0)
        assert SandboxPolicy(memory_mb=64, cpu_seconds=1).memory_mb == 64

    def test_from_mapping_accepts_manifest_sandbox_declaration(self):
        from common.core.package import SandboxDeclaration

        declaration = SandboxDeclaration(
            mode="subprocess",
            timeout_ms=800,
            max_concurrency=2,
            circuit_breaker_threshold=3,
            reset_ms=1500,
            memory_mb=128,
            cpu_seconds=2,
        )
        policy = SandboxPolicy.from_mapping(declaration.to_dict())
        assert policy == SandboxPolicy(
            mode="subprocess",
            timeout_ms=800,
            max_concurrency=2,
            circuit_breaker_threshold=3,
            reset_ms=1500,
            memory_mb=128,
            cpu_seconds=2,
        )
        assert SandboxPolicy.from_mapping(SandboxDeclaration().to_dict()) == SandboxPolicy()


class TestCircuitBreaker:
    def test_invalid_arguments(self):
        with pytest.raises(ValueError):
            CircuitBreaker(threshold=0)
        with pytest.raises(ValueError):
            CircuitBreaker(reset_ms=0)
        with pytest.raises(ValueError):
            CircuitBreaker(threshold=True)

    def test_opens_after_threshold_and_allows_probe_after_reset(self):
        clock = FakeClock()
        breaker = CircuitBreaker(threshold=2, reset_ms=1000, clock=clock)
        assert breaker.state("k") == "closed"
        assert breaker.allow("k") is True

        breaker.record_failure("k")
        assert breaker.state("k") == "closed"
        assert breaker.allow("k") is True

        breaker.record_failure("k")
        assert breaker.state("k") == "open"
        assert breaker.allow("k") is False

        clock.advance(1.0)
        assert breaker.state("k") == "half_open"
        assert breaker.allow("k") is True
        # 试探期间其余调用仍被拒绝（只放行一次）
        assert breaker.allow("k") is False

        breaker.record_success("k")
        assert breaker.state("k") == "closed"
        assert breaker.allow("k") is True
        assert breaker.snapshot()["k"]["failures"] == 0

    def test_half_open_failure_reopens_immediately(self):
        clock = FakeClock()
        breaker = CircuitBreaker(threshold=1, reset_ms=500, clock=clock)
        breaker.record_failure("k")
        assert breaker.allow("k") is False

        clock.advance(0.5)
        assert breaker.allow("k") is True
        breaker.record_failure("k")
        assert breaker.state("k") == "open"
        assert breaker.allow("k") is False

    def test_keys_are_isolated(self):
        breaker = CircuitBreaker(threshold=1, reset_ms=1000, clock=FakeClock())
        breaker.record_failure("a")
        assert breaker.allow("a") is False
        assert breaker.allow("b") is True
        assert breaker.state("b") == "closed"

    def test_snapshot_and_reset(self):
        breaker = CircuitBreaker(threshold=1, reset_ms=1000, clock=FakeClock())
        breaker.record_failure("a")
        breaker.record_failure("b")
        snapshot = breaker.snapshot()
        assert set(snapshot) == {"a", "b"}
        assert snapshot["a"]["state"] == "open"
        assert snapshot["a"]["failures"] == 1
        assert snapshot["a"]["opened_at"] == 1000.0

        breaker.reset("a")
        assert set(breaker.snapshot()) == {"b"}
        assert breaker.state("a") == "closed"
        breaker.reset()
        assert breaker.snapshot() == {}


class TestInProcessSandbox:
    def test_success_result_and_stats(self, inprocess_factory):
        sandbox = inprocess_factory()

        result = sandbox.execute(lambda left, right=1: left + right, 2, right=3, key="demo")

        assert result == SandboxResult(ok=True, value=5, elapsed_ms=result.elapsed_ms, runner="inprocess")
        assert result.elapsed_ms >= 0
        assert sandbox.stats("demo") == {
            "executed": 1,
            "succeeded": 1,
            "failed": 0,
            "timed_out": 0,
            "circuit_open": 0,
            "busy": 0,
            "degraded": 0,
        }
        assert set(sandbox.stats()) == set(STAT_KEYS)

    def test_exception_returns_failure_result(self, inprocess_factory):
        sandbox = inprocess_factory()

        def boom():
            raise ValueError("bad input")

        result = sandbox.execute(boom, key="demo")

        assert result.ok is False
        assert result.value is None
        assert "ValueError: bad input" in result.error
        assert result.error_type == "ValueError"
        assert (result.timed_out, result.degraded, result.circuit_open) == (False, False, False)
        assert sandbox.stats("demo")["failed"] == 1
        assert sandbox.stats("demo")["succeeded"] == 0

    def test_base_exception_is_normalized_to_failure_result(self, inprocess_factory):
        sandbox = inprocess_factory(policy=SandboxPolicy(circuit_breaker_threshold=1, reset_ms=1000))

        def exits():
            raise SystemExit(7)

        result = sandbox.execute(exits, key="exit")
        assert result.ok is False
        assert result.value is None
        assert result.error_type == "SystemExit"
        assert "SystemExit: 7" in result.error
        assert (result.timed_out, result.degraded, result.circuit_open) == (False, False, False)
        assert sandbox.stats("exit")["failed"] == 1
        assert sandbox.breaker.state("exit") == "open"

        def interrupts():
            raise KeyboardInterrupt()

        result = sandbox.execute(interrupts, key="interrupt")
        assert result.ok is False
        assert result.error_type == "KeyboardInterrupt"
        assert sandbox.breaker.state("interrupt") == "open"

    def test_cleanup_execution_bypasses_open_breaker(self, inprocess_factory):
        sandbox = inprocess_factory(policy=SandboxPolicy(circuit_breaker_threshold=1, reset_ms=60000))

        def boom():
            raise RuntimeError("fail")

        assert sandbox.execute(boom, key="demo").ok is False
        assert sandbox.breaker.state("demo") == "open"

        cleaned = sandbox.execute(lambda: "cleaned", key="demo", bypass_breaker=True)
        assert cleaned.ok is True
        assert cleaned.value == "cleaned"
        assert sandbox.breaker.state("demo") == "open"

        refused = sandbox.execute(lambda: "never", key="demo")
        assert refused.ok is False
        assert refused.circuit_open is True

    def test_discard_clears_stats_breaker_and_concurrency_bucket(self, inprocess_factory):
        sandbox = inprocess_factory(policy=SandboxPolicy(circuit_breaker_threshold=1, reset_ms=60000))
        sandbox.execute(lambda: 1, key="plugin.a")
        sandbox.execute(lambda: 1, key="plugin.a2")
        sandbox.breaker.record_failure("plugin.a")
        assert sandbox.breaker.state("plugin.a") == "open"

        sandbox.discard("plugin.a")
        assert sandbox.breaker.state("plugin.a") == "closed"
        assert "plugin.a" not in sandbox.breaker.snapshot()
        assert "plugin.a2" in sandbox.breaker.snapshot()
        assert sandbox.stats()["executed"] == 1
        assert all(bucket != "plugin.a" for bucket, _limit in sandbox._gate._semaphores)  # noqa: SLF001

        sandbox.discard()
        assert sandbox.breaker.snapshot() == {}
        assert sandbox.stats()["executed"] == 0
        assert sandbox._gate._semaphores == {}  # noqa: SLF001

    def test_pool_saturation_rejects_immediately_with_concurrency_limit(self, inprocess_factory, monkeypatch):
        from common.core.plugin.sandbox_inprocess import _DaemonWorkerPool

        monkeypatch.setattr(_DaemonWorkerPool, "MAX_WORKERS", 2)
        sandbox = inprocess_factory()
        policy = SandboxPolicy(max_concurrency=1, timeout_ms=30)
        release = threading.Event()

        def blocker():
            release.wait(5)
            return "late"

        try:
            first = sandbox.execute(blocker, policy=policy, key="demo")
            second = sandbox.execute(blocker, policy=policy, key="demo")
            assert first.timed_out is True
            assert second.timed_out is True
            # 池已达硬上限且两个工作线程仍被超时任务占用：新任务立即以「并发已满」拒绝，而不是等超时
            called = []
            third = sandbox.execute(lambda: called.append(1), policy=policy, key="demo")
            assert third.ok is False
            assert third.timed_out is False
            assert third.error_type == "ConcurrencyLimit"
            assert "并发已满" in third.error
            assert "未进入排队" in third.error
            assert called == []
            assert sandbox.stats("demo")["busy"] >= 1
        finally:
            release.set()

    def test_timed_out_queued_task_is_cancelled_and_has_no_delayed_side_effect(self, inprocess_factory, monkeypatch):
        sandbox = inprocess_factory()
        captured: list[object] = []

        def capture_submit(job, *, workers):
            captured.append(job)

        monkeypatch.setattr(sandbox._pool, "submit", capture_submit)  # noqa: SLF001 测试捕获排队任务
        calls = []
        result = sandbox.execute(lambda: calls.append(1), policy=SandboxPolicy(timeout_ms=20), key="demo")
        assert result.ok is False
        assert result.timed_out is True
        assert len(captured) == 1
        assert calls == []
        # 调用方已按超时返回：之后工作线程拿到这个任务时不得再执行副作用
        captured[0]()
        assert calls == []
        assert sandbox.stats("demo")["timed_out"] == 1

    def test_discard_supports_prefix(self, inprocess_factory):
        sandbox = inprocess_factory()
        sandbox.execute(lambda: 1, key="extension.point.a")
        sandbox.execute(lambda: 1, key="extension.point.b")
        sandbox.execute(lambda: 1, key="other")
        sandbox.discard("extension.", prefix=True)
        assert sandbox.stats()["executed"] == 1
        assert list(sandbox._gate._semaphores) == [("other", 4)]  # noqa: SLF001
        assert set(sandbox.breaker.snapshot()) == {"other"}

    def test_gate_evicts_only_idle_buckets_and_does_not_evict_active(self):
        from common.core.plugin.sandbox_core import _ConcurrencyGate

        gate = _ConcurrencyGate(max_buckets=2)
        permit_a = gate.acquire(1, "a")
        permit_b = gate.acquire(1, "b")
        assert permit_a is not None and permit_b is not None
        assert gate.acquire(1, "c") is None  # 两个桶都有在途名额：不得抢占
        permit_a.release()
        permit_c = gate.acquire(1, "c")
        assert permit_c is not None
        assert set(gate._semaphores) == {("b", 1), ("c", 1)}  # noqa: SLF001
        permit_b.release()
        permit_c.release()

    def test_state_tables_are_bounded(self):
        from common.core.plugin.sandbox_core import MAX_TRACKED_KEYS, _ConcurrencyGate, _Stats
        from common.core.plugin.sandbox_core import CircuitBreaker as CoreBreaker

        stats = _Stats(max_keys=2)
        for key in ("a", "b", "c"):
            stats.incr(key, "executed")
        assert list(stats._entries) == ["b", "c"]  # noqa: SLF001

        breaker = CoreBreaker(max_keys=2)
        for key in ("a", "b", "c"):
            breaker.record_failure(key)
        assert set(breaker.snapshot()) == {"b", "c"}

        gate = _ConcurrencyGate(max_buckets=2)
        for bucket in ("a", "b", "c"):
            semaphore = gate.acquire(1, bucket)
            assert semaphore is not None
            semaphore.release()
        assert len(gate._semaphores) <= 2  # noqa: SLF001
        assert MAX_TRACKED_KEYS >= 2

    def test_fallback_on_exception(self, inprocess_factory):
        sandbox = inprocess_factory()

        def boom():
            raise RuntimeError("kaput")

        result = sandbox.execute(boom, key="demo", fallback="cached")

        assert result.ok is True
        assert result.value == "cached"
        assert result.degraded is True
        assert result.error_type == "RuntimeError"
        assert "kaput" in result.error
        assert sandbox.stats("demo")["failed"] == 1
        assert sandbox.stats("demo")["degraded"] == 1

    def test_timeout_returns_without_blocking_caller(self, inprocess_factory):
        sandbox = inprocess_factory()
        policy = SandboxPolicy(timeout_ms=80)
        started = time.perf_counter()

        result = sandbox.execute(time.sleep, 0.5, policy=policy, key="demo")

        elapsed = time.perf_counter() - started
        assert result.ok is False
        assert result.timed_out is True
        assert result.error_type == "TimeoutError"
        assert result.degraded is False
        assert elapsed < 0.4
        assert sandbox.stats("demo")["timed_out"] == 1

    def test_timeout_with_fallback(self, inprocess_factory):
        sandbox = inprocess_factory()
        policy = SandboxPolicy(timeout_ms=50)

        result = sandbox.execute(time.sleep, 0.4, policy=policy, key="demo", fallback="stale")

        assert result.ok is True
        assert result.value == "stale"
        assert result.degraded is True
        assert result.timed_out is True

    def test_circuit_opens_and_skips_fn(self, inprocess_factory):
        clock = FakeClock()
        policy = SandboxPolicy(circuit_breaker_threshold=2, reset_ms=500, timeout_ms=1000)
        sandbox = inprocess_factory(policy=policy, clock=clock)
        calls = []

        def boom():
            calls.append(1)
            raise RuntimeError("fail")

        assert sandbox.execute(boom, key="plugin").ok is False
        assert sandbox.execute(boom, key="plugin").ok is False
        assert sandbox.breaker.state("plugin") == "open"

        refused = sandbox.execute(boom, key="plugin")
        assert len(calls) == 2
        assert refused.ok is False
        assert refused.circuit_open is True
        assert refused.degraded is True
        assert refused.error_type == "CircuitOpen"
        assert sandbox.stats("plugin")["circuit_open"] == 1

        degraded = sandbox.execute(boom, key="plugin", fallback="fallback")
        assert degraded.ok is True
        assert degraded.value == "fallback"
        assert degraded.degraded is True
        assert degraded.circuit_open is True

        # 冷却期后放行一次试探，成功即关闭熔断
        clock.advance(0.5)
        assert sandbox.breaker.state("plugin") == "half_open"
        recovered = sandbox.execute(lambda: "ok", key="plugin")
        assert recovered.ok is True
        assert recovered.value == "ok"
        assert sandbox.breaker.state("plugin") == "closed"

    def test_busy_when_concurrency_limit_reached(self, inprocess_factory):
        sandbox = inprocess_factory()
        policy = SandboxPolicy(max_concurrency=1, timeout_ms=2000)
        entered = threading.Event()
        release = threading.Event()

        def blocker():
            entered.set()
            release.wait(2)
            return "done"

        results = []

        def run_first():
            results.append(sandbox.execute(blocker, policy=policy, key="demo"))

        worker = threading.Thread(target=run_first)
        worker.start()
        try:
            assert entered.wait(2)
            busy = sandbox.execute(lambda: "second", policy=policy, key="demo")
            assert busy.ok is False
            assert busy.degraded is True
            assert busy.error_type == "ConcurrencyLimit"
            assert sandbox.stats("demo")["busy"] == 1
        finally:
            release.set()
            worker.join(2)
        assert results[0].ok is True
        assert results[0].value == "done"
        assert sandbox.execute(lambda: "third", policy=policy, key="demo").value == "third"

    def test_stats_reset_by_key_and_all(self, inprocess_factory):
        sandbox = inprocess_factory()

        sandbox.execute(lambda: 1, key="a")
        sandbox.execute(lambda: 1, key="b")
        assert sandbox.stats()["succeeded"] == 2
        assert sandbox.stats("a")["succeeded"] == 1
        assert sandbox.stats("missing")["executed"] == 0

        sandbox.breaker.record_failure("a")
        sandbox.reset("a")
        assert sandbox.stats("a")["succeeded"] == 0
        assert sandbox.breaker.state("a") == "closed"
        assert sandbox.stats("b")["succeeded"] == 1

        sandbox.reset()
        assert sandbox.stats()["executed"] == 0

    def test_executor_restarts_after_shutdown(self, inprocess_factory):
        sandbox = inprocess_factory()
        assert sandbox.execute(lambda: 1).value == 1
        sandbox.shutdown(wait=True)
        assert sandbox.execute(lambda: 2).value == 2

    def test_runs_in_background_daemon_thread(self, inprocess_factory):
        sandbox = inprocess_factory()

        result = sandbox.execute(
            lambda: (
                threading.current_thread().daemon,
                threading.current_thread() is not threading.main_thread(),
            )
        )

        assert result.ok is True
        assert result.value == (True, True)

    def test_timeout_thread_is_daemon_and_does_not_block_process_exit(self):
        script = (
            "import time\n"
            "from common.core.plugin.sandbox import InProcessSandbox, SandboxPolicy\n"
            "sandbox = InProcessSandbox()\n"
            "result = sandbox.execute(time.sleep, 30, policy=SandboxPolicy(timeout_ms=50))\n"
            "assert result.timed_out, result\n"
            "print('exited')\n"
        )
        env = os.environ.copy()
        env["PYTHONPATH"] = PACKAGES_ROOT + os.pathsep + env.get("PYTHONPATH", "")
        started = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
        )
        elapsed = time.perf_counter() - started
        assert proc.returncode == 0, proc.stderr
        assert "exited" in proc.stdout
        assert elapsed < 5.0

    def test_timeout_releases_concurrency_slot_immediately(self, inprocess_factory):
        sandbox = inprocess_factory()
        policy = SandboxPolicy(max_concurrency=1, timeout_ms=50)
        release = threading.Event()

        def blocker():
            release.wait(5)
            return "late"

        timed_out = sandbox.execute(blocker, policy=policy, key="demo")
        assert timed_out.ok is False
        assert timed_out.timed_out is True
        assert "不可强杀" in timed_out.error

        # 超时即归还名额：下一次调用不再被 ConcurrencyLimit 拒绝，补位线程立即可执行。
        second = sandbox.execute(lambda: "second", policy=policy, key="demo")
        assert second.ok is True
        assert second.value == "second"
        assert second.error_type != "ConcurrencyLimit"
        assert sandbox.stats("demo")["busy"] == 0
        release.set()

    def test_concurrency_limit_is_bucketed_per_key(self, inprocess_factory):
        sandbox = inprocess_factory()
        policy = SandboxPolicy(max_concurrency=1, timeout_ms=2000)
        entered = threading.Event()
        release = threading.Event()

        def blocker():
            entered.set()
            release.wait(2)
            return "done"

        results = []
        worker = threading.Thread(target=lambda: results.append(sandbox.execute(blocker, policy=policy, key="point.a")))
        worker.start()
        try:
            assert entered.wait(2)
            same = sandbox.execute(lambda: "same", policy=policy, key="point.a")
            assert same.error_type == "ConcurrencyLimit"
            other = sandbox.execute(lambda: "other", policy=policy, key="point.b")
            assert other.ok is True
            assert other.value == "other"
        finally:
            release.set()
            worker.join(2)
        assert results[0].ok is True

    def test_per_call_policy_breaker_threshold_and_reset_apply(self, inprocess_factory):
        clock = FakeClock()
        sandbox = inprocess_factory(policy=SandboxPolicy(circuit_breaker_threshold=5, reset_ms=30000), clock=clock)
        strict = SandboxPolicy(circuit_breaker_threshold=1, reset_ms=100, timeout_ms=1000)
        calls = []

        def boom():
            calls.append(1)
            raise RuntimeError("fail")

        assert sandbox.execute(boom, policy=strict, key="point.x").ok is False
        assert sandbox.breaker.state("point.x") == "open"

        refused = sandbox.execute(boom, policy=strict, key="point.x")
        assert refused.circuit_open is True
        assert len(calls) == 1

        clock.advance(0.1)
        assert sandbox.breaker.state("point.x") == "half_open"
        recovered = sandbox.execute(lambda: "ok", policy=strict, key="point.x")
        assert recovered.ok is True
        assert sandbox.breaker.state("point.x") == "closed"

        # 另一个键未单独配置：仍按默认阈值 5，一次失败不打开
        sandbox.execute(boom, policy=SandboxPolicy(), key="point.y")
        assert sandbox.breaker.state("point.y") == "closed"

    def test_timeout_tasks_do_not_grow_worker_threads(self, inprocess_factory):
        sandbox = inprocess_factory()
        policy = SandboxPolicy(max_concurrency=2, timeout_ms=20)

        def sandbox_workers():
            return [thread for thread in threading.enumerate() if thread.name.startswith("xadmin-sandbox-")]

        baseline = len(sandbox_workers())

        def slow():
            time.sleep(0.1)
            return "late"

        for _ in range(4):
            first = sandbox.execute(slow, policy=policy, key="demo")
            second = sandbox.execute(slow, policy=policy, key="demo")
            assert first.timed_out is True
            assert second.timed_out is True
            # 超时泄漏时在 2 × max_concurrency 的硬上限内补位线程（此处 2 × 2 = 4）
            assert len(sandbox_workers()) <= baseline + 2 * policy.max_concurrency
            deadline = time.monotonic() + 2.0
            recovered = None
            while time.monotonic() < deadline:
                recovered = sandbox.execute(lambda: "recovered", policy=policy, key="demo")
                if recovered.ok:
                    break
                time.sleep(0.02)
            assert recovered is not None and recovered.ok is True
            # 等上一轮两个慢任务真正结束，避免下一轮在并发槽位归还竞态下误判为并发已满
            time.sleep(0.15)
        assert len(sandbox_workers()) <= baseline + 2 * policy.max_concurrency

    def test_shutdown_wait_true_waits_for_running_task(self, inprocess_factory):
        sandbox = inprocess_factory()
        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()

        def blocker():
            started.set()
            release.wait(5)
            finished.set()
            return "done"

        results = []
        caller = threading.Thread(
            target=lambda: results.append(sandbox.execute(blocker, policy=SandboxPolicy(timeout_ms=5000), key="demo"))
        )
        caller.start()
        assert started.wait(2)
        releaser = threading.Timer(0.1, release.set)
        releaser.start()
        try:
            sandbox.shutdown(wait=True)
            assert finished.is_set()
        finally:
            release.set()
            releaser.cancel()
            caller.join(2)
        assert results and results[0].ok is True
        assert results[0].value == "done"

    def test_shutdown_wait_false_returns_immediately(self, inprocess_factory):
        sandbox = inprocess_factory()
        started = threading.Event()
        release = threading.Event()

        def blocker():
            started.set()
            release.wait(5)
            return "done"

        results = []
        caller = threading.Thread(
            target=lambda: results.append(sandbox.execute(blocker, policy=SandboxPolicy(timeout_ms=5000), key="demo"))
        )
        caller.start()
        try:
            assert started.wait(2)
            started_at = time.perf_counter()
            sandbox.shutdown(wait=False)
            assert time.perf_counter() - started_at < 0.2
        finally:
            release.set()
            caller.join(2)
        assert results and results[0].value == "done"


class TestSubprocessSandbox:
    def test_json_round_trip_and_no_payload(self):
        sandbox = SubprocessSandbox()

        echoed = sandbox.execute(_target("echo"), {"name": "中文", "items": [1, 2]}, key="demo")
        assert echoed.ok is True
        assert echoed.value == {"name": "中文", "items": [1, 2]}
        assert echoed.runner == "subprocess"
        assert echoed.elapsed_ms >= 0

        no_payload = sandbox.execute(_target("no_payload"), key="demo")
        assert no_payload.ok is True
        assert no_payload.value == "no-args"

        added = sandbox.execute(_target("add_one"), 41, key="demo")
        assert added.value == {"value": 42}
        assert sandbox.stats("demo")["succeeded"] == 3
        assert sandbox.stats("demo")["failed"] == 0

    def test_class_method_target(self):
        sandbox = SubprocessSandbox()
        result = sandbox.execute(_target("Calculator.double"), 21, key="demo")
        assert result.ok is True
        assert result.value == 42

    def test_multiple_positional_args(self):
        sandbox = SubprocessSandbox()
        result = sandbox.execute(_target("sum_values"), args=[1, 2, 3, 4], key="demo")
        assert result.ok is True
        assert result.value == {"total": 10, "count": 4}

        empty = sandbox.execute(_target("sum_values"), args=[], key="demo")
        assert empty.ok is True
        assert empty.value == {"total": 0, "count": 0}

    def test_keyword_args(self):
        sandbox = SubprocessSandbox()
        result = sandbox.execute(_target("keyword_sum"), kwargs={"first": 4, "second": 5}, key="demo")
        assert result.ok is True
        assert result.value == 9

    def test_positional_and_keyword_args_together(self):
        sandbox = SubprocessSandbox()
        result = sandbox.execute(
            _target("join_parts"),
            args=["left"],
            kwargs={"right": "right", "sep": "+"},
            key="demo",
        )
        assert result.ok is True
        assert result.value == "left+right"

        implicit_none = sandbox.execute(_target("join_parts"), None, args=["a"], kwargs={"right": "b"})
        assert implicit_none.ok is True
        assert implicit_none.value == "a-b"

    def test_class_method_with_args_and_kwargs(self):
        sandbox = SubprocessSandbox()
        result = sandbox.execute(
            _target("Calculator.combine"),
            args=[2],
            kwargs={"addend": 3, "factor": 4},
            key="demo",
        )
        assert result.ok is True
        assert result.value == 20

    def test_payload_conflicts_with_args_or_kwargs(self):
        sandbox = SubprocessSandbox()
        with pytest.raises(SandboxError, match="不能同时"):
            sandbox.execute(_target("echo"), {"a": 1}, args=[{"a": 1}])
        with pytest.raises(SandboxError, match="不能同时"):
            sandbox.execute(_target("echo"), {"a": 1}, kwargs={"payload": {"a": 1}})

    def test_invalid_args_or_kwargs_shape_raises_sandbox_error(self):
        sandbox = SubprocessSandbox()
        with pytest.raises(SandboxError, match="args"):
            sandbox.execute(_target("echo"), args="abc")
        with pytest.raises(SandboxError, match="kwargs"):
            sandbox.execute(_target("echo"), kwargs=[("first", 1)])
        with pytest.raises(SandboxError, match="字符串"):
            sandbox.execute(_target("echo"), kwargs={1: "value"})

    def test_non_json_args_and_kwargs_raise_sandbox_error(self):
        sandbox = SubprocessSandbox()
        with pytest.raises(SandboxError, match="JSON"):
            sandbox.execute(_target("echo"), args=[object()])
        with pytest.raises(SandboxError, match="JSON"):
            sandbox.execute(_target("echo"), kwargs={"value": object()})

    def test_non_json_return_value_is_stringified(self):
        sandbox = SubprocessSandbox()
        result = sandbox.execute(_target("non_json"), None, key="demo")
        assert result.ok is True
        assert isinstance(result.value, str)
        assert "object object at" in result.value

    def test_extra_env_is_forwarded(self):
        sandbox = SubprocessSandbox()
        result = sandbox.execute(
            _target("env_value"),
            "XADMIN_SANDBOX_TEST_ENV",
            key="demo",
            extra_env={"XADMIN_SANDBOX_TEST_ENV": "hello"},
        )
        assert result.ok is True
        assert result.value == "hello"

    def test_target_exception_returns_failure_result(self):
        sandbox = SubprocessSandbox()
        result = sandbox.execute(_target("always_fail"), "x", key="demo")
        assert result.ok is False
        assert result.error_type == "ValueError"
        assert "boom: x" in result.error
        assert result.degraded is False
        assert sandbox.stats("demo")["failed"] == 1

    def test_fallback_on_target_failure(self):
        sandbox = SubprocessSandbox()
        result = sandbox.execute(_target("always_fail"), "x", key="demo", fallback="safe")
        assert result.ok is True
        assert result.value == "safe"
        assert result.degraded is True
        assert result.error_type == "ValueError"

    def test_timeout_kills_subprocess_and_leaves_no_child(self):
        psutil = pytest.importorskip("psutil")
        sandbox = SubprocessSandbox()
        policy = SandboxPolicy(timeout_ms=250)
        started = time.perf_counter()

        result = sandbox.execute(_target("slow"), None, policy=policy, key="demo")

        elapsed = time.perf_counter() - started
        assert result.ok is False
        assert result.timed_out is True
        assert result.error_type == "TimeoutError"
        assert elapsed < 3.0
        assert sandbox.stats("demo")["timed_out"] == 1
        leftovers = [
            child
            for child in psutil.Process(os.getpid()).children(recursive=True)
            if "sandbox_worker" in " ".join(child.cmdline())
        ]
        assert leftovers == []

    def test_crash_reports_protocol_failure(self):
        sandbox = SubprocessSandbox()
        result = sandbox.execute(_target("crash"), None, key="demo")
        assert result.ok is False
        assert result.error_type == "SubprocessProtocolError"
        assert "returncode=3" in result.error
        assert result.degraded is False

    def test_circuit_breaker_blocks_subsequent_calls(self):
        policy = SandboxPolicy(circuit_breaker_threshold=1, reset_ms=1000, timeout_ms=3000)
        sandbox = SubprocessSandbox(policy=policy, clock=FakeClock())

        first = sandbox.execute(_target("always_fail"), None, key="demo")
        assert first.ok is False
        assert sandbox.breaker.state("demo") == "open"

        started = time.perf_counter()
        second = sandbox.execute(_target("echo"), "never", key="demo")
        assert second.ok is False
        assert second.circuit_open is True
        assert second.degraded is True
        assert time.perf_counter() - started < 0.5
        assert sandbox.stats("demo")["circuit_open"] == 1

        with_fallback = sandbox.execute(_target("echo"), "never", key="demo", fallback="fb")
        assert with_fallback.value == "fb"
        assert with_fallback.circuit_open is True

    @pytest.mark.parametrize("target", ["", "nocolon", "mod:", ":func", "bad module:func", "mod:bad attr"])
    def test_invalid_target_raises_sandbox_error(self, target):
        sandbox = SubprocessSandbox()
        with pytest.raises(SandboxError):
            sandbox.execute(target, None)

    def test_non_json_payload_raises_sandbox_error(self):
        sandbox = SubprocessSandbox()
        with pytest.raises(SandboxError, match="JSON"):
            sandbox.execute(_target("echo"), object())

    def test_module_file_target_supports_helpers_and_adapt_arity(self, tmp_path):
        root = tmp_path / "plugin_root"
        root.mkdir()
        (root / "helper.py").write_text("VALUE = 'helper'\n", encoding="utf-8")
        entry = root / "plugin.py"
        entry.write_text(
            "from .helper import VALUE\n\n"
            "def with_ctx(ctx):\n"
            "    return {'value': VALUE, 'ctx': ctx}\n\n"
            "def no_args():\n"
            "    return VALUE\n",
            encoding="utf-8",
        )
        sandbox = SubprocessSandbox()
        with_ctx = sandbox.execute(
            "with_ctx",
            module_file=entry,
            module_root=root,
            args=[{"k": 1}],
            adapt_arity=True,
            key="quote",
        )
        assert with_ctx.ok is True
        assert with_ctx.value == {"value": "helper", "ctx": {"k": 1}}
        no_args = sandbox.execute(
            "no_args",
            module_file=entry,
            module_root=root,
            args=[{"ignored": True}],
            adapt_arity=True,
            key="quote",
        )
        assert no_args.ok is True
        assert no_args.value == "helper"

        inline = sandbox.execute(
            "inline",
            module_file=str(entry),
            module_source="from .helper import VALUE\n\ndef inline(ctx):\n    return VALUE + ':' + str(ctx['x'])\n",
            module_root=str(root),
            args=[{"x": 9}],
            key="quote",
        )
        assert inline.ok is True
        assert inline.value == "helper:9"

    def test_module_file_invalid_types_raise_sandbox_error(self):
        sandbox = SubprocessSandbox()
        with pytest.raises(SandboxError, match="module_file"):
            sandbox.execute("func", module_file=123)  # type: ignore[arg-type]
        with pytest.raises(SandboxError, match="module_source"):
            sandbox.execute("func", module_file="plugin.py", module_source=123)  # type: ignore[arg-type]
        with pytest.raises(SandboxError, match="目标属性"):
            sandbox.execute("mod:func", module_file="plugin.py")


class TestSandboxManager:
    def test_execute_and_health_snapshot(self):
        policy = SandboxPolicy(circuit_breaker_threshold=2, reset_ms=1000)
        manager = SandboxManager(policy)
        try:
            result = manager.execute("plugin.a", lambda value: value * 2, 21)
            assert result.ok is True
            assert result.value == 42

            sub = manager.execute_subprocess("plugin.b", _target("echo"), {"ok": True})
            assert sub.ok is True
            assert sub.value == {"ok": True}

            snapshot = manager.health_snapshot()
            assert snapshot["policy"]["timeout_ms"] == policy.timeout_ms
            assert snapshot["inprocess"]["succeeded"] == 1
            assert snapshot["subprocess"]["succeeded"] == 1
            assert snapshot["circuits"]["plugin.a"]["state"] == "closed"
        finally:
            manager.shutdown(wait=False)

    def test_execute_subprocess_forwards_args_and_kwargs(self):
        manager = SandboxManager()
        try:
            joined = manager.execute_subprocess(
                "plugin.multi", _target("join_parts"), args=("a", "b"), kwargs={"sep": "/"}
            )
            assert joined.ok is True
            assert joined.value == "a/b"
        finally:
            manager.shutdown(wait=False)

    def test_breaker_is_shared_across_runners_by_plugin_id(self):
        policy = SandboxPolicy(circuit_breaker_threshold=1, reset_ms=1000)
        manager = SandboxManager(policy)
        try:
            failed = manager.execute_subprocess("plugin.shared", _target("always_fail"), None)
            assert failed.ok is False
            assert manager.breaker.state("plugin.shared") == "open"

            blocked = manager.execute("plugin.shared", lambda: "never")
            assert blocked.ok is False
            assert blocked.circuit_open is True

            manager.reset("plugin.shared")
            assert manager.execute("plugin.shared", lambda: "again").value == "again"
        finally:
            manager.shutdown(wait=False)

    def test_reset_all_clears_stats_and_circuits(self):
        manager = SandboxManager()
        try:
            manager.execute("plugin.a", lambda: 1)
            manager.breaker.record_failure("plugin.a")
            manager.reset()
            snapshot = manager.health_snapshot()
            assert snapshot["circuits"] == {}
            assert snapshot["inprocess"]["executed"] == 0
        finally:
            manager.shutdown(wait=False)

    def test_execute_cleanup_bypasses_open_breaker(self):
        manager = SandboxManager(SandboxPolicy(circuit_breaker_threshold=1, reset_ms=60000))
        try:

            def boom():
                raise RuntimeError("fail")

            assert manager.execute("plugin.a", boom).ok is False
            assert manager.breaker.state("plugin.a") == "open"

            cleaned = manager.execute_cleanup("plugin.a", lambda: "cleaned")
            assert cleaned.ok is True
            assert cleaned.value == "cleaned"
            assert manager.breaker.state("plugin.a") == "open"
            assert manager.execute("plugin.a", lambda: "never").circuit_open is True
        finally:
            manager.shutdown(wait=False)

    def test_execute_cleanup_not_blocked_by_business_bucket_and_skips_stats(self):
        import threading

        manager = SandboxManager(SandboxPolicy(max_concurrency=1, timeout_ms=1000))
        started = threading.Event()
        release = threading.Event()

        def busy():
            started.set()
            assert release.wait(2.0)
            return "busy"

        try:
            worker = threading.Thread(target=lambda: manager.execute("plugin.a", busy), daemon=True)
            worker.start()
            assert started.wait(1.0)
            cleaned = manager.execute_cleanup("plugin.a", lambda: "cleaned")
            assert cleaned.ok is True
            assert cleaned.value == "cleaned"
            release.set()
            worker.join(timeout=2.0)
            stats = manager.health_snapshot()["inprocess"]
            assert stats["executed"] == 1
            assert stats["succeeded"] == 1
        finally:
            release.set()
            manager.shutdown(wait=False)

    def test_subprocess_sandbox_discard_clears_own_state(self):
        manager = SandboxManager(SandboxPolicy(circuit_breaker_threshold=1, reset_ms=60000))
        try:
            subprocess_sandbox = manager._subprocess  # noqa: SLF001 验证对齐的 discard API
            result = subprocess_sandbox.execute(_target("echo"), {"ok": True}, key="plugin.sub")
            assert result.ok is True
            subprocess_sandbox.discard("plugin.sub")
            assert subprocess_sandbox.stats()["executed"] == 0
            assert subprocess_sandbox.breaker.snapshot() == {}
            assert subprocess_sandbox._gate._semaphores == {}  # noqa: SLF001
        finally:
            manager.shutdown(wait=False)

    def test_discard_clears_runner_state_and_respects_exact_key(self):
        manager = SandboxManager(SandboxPolicy(circuit_breaker_threshold=1, reset_ms=60000))
        try:
            manager.execute("plugin.a", lambda: 1)
            manager.execute("plugin.a2", lambda: 1)
            manager.breaker.record_failure("plugin.a")
            assert manager.breaker.state("plugin.a") == "open"

            manager.discard("plugin.a")
            snapshot = manager.health_snapshot()
            assert "plugin.a" not in snapshot["circuits"]
            assert "plugin.a2" in snapshot["circuits"]
            assert snapshot["inprocess"]["executed"] == 1
            assert all(bucket != "plugin.a" for bucket, _limit in manager._inprocess._gate._semaphores)  # noqa: SLF001

            sub = manager.execute_subprocess("plugin.b", _target("echo"), {"ok": True})
            assert sub.ok is True
            assert manager.health_snapshot()["subprocess"]["executed"] == 1
            manager.discard("plugin.b")
            snapshot = manager.health_snapshot()
            assert snapshot["subprocess"]["executed"] == 0
            assert "plugin.b" not in snapshot["circuits"]
            assert all(bucket != "plugin.b" for bucket, _limit in manager._subprocess._gate._semaphores)  # noqa: SLF001

            manager.discard()
            snapshot = manager.health_snapshot()
            assert snapshot["circuits"] == {}
            assert snapshot["inprocess"]["executed"] == 0
            assert snapshot["subprocess"]["executed"] == 0
        finally:
            manager.shutdown(wait=False)

    def test_module_singleton_and_reset(self):
        first = get_sandbox_manager()
        assert get_sandbox_manager() is first
        assert get_sandbox_manager(SandboxPolicy(timeout_ms=10)) is first
        reset_sandbox_manager()
        second = get_sandbox_manager(SandboxPolicy(timeout_ms=10))
        assert second is not first
        assert second.policy.timeout_ms == 10
        reset_sandbox_manager()
