# -*- coding: utf-8 -*-
"""授权策略扩展点（``core.auth.policy``）的 fail-closed 单元测试。

覆盖真实扩展点报告（``report.failures`` / ``degraded``）与沙箱超时、熔断、
并发满路径：任一评估失败都必须拒绝，而不是静默放行。
"""

import threading
import time
from types import SimpleNamespace

import pytest
from django.test import RequestFactory
from rest_framework.exceptions import PermissionDenied

from common.core.permission import enforce_auth_policy
from common.core.plugin.extension_point_models import ExtensionCallReport, ExtensionFailure
from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.hub import get_extension_hub
from common.core.plugin.sandbox import SandboxManager, SandboxPolicy, reset_sandbox_manager
from common.core.plugin.standard_points import AUTH_POLICY_POINT


@pytest.fixture(autouse=True)
def _reset_extensions():
    reset_extension_points()
    reset_sandbox_manager()
    yield
    reset_extension_points()
    reset_sandbox_manager()


@pytest.fixture
def request_obj():
    request = RequestFactory().get("/api/demo/book")
    request.user = SimpleNamespace(pk=1, is_authenticated=True, is_superuser=True, username="policy-tester")
    return request


@pytest.fixture
def sandbox_policy(monkeypatch):
    """安装独立沙箱管理器并覆盖策略解析，保证各用例互不污染。"""
    managers = []

    def install(**kwargs):
        hub = get_extension_hub()
        policy = SandboxPolicy(**kwargs)
        manager = SandboxManager(policy)
        managers.append(manager)
        monkeypatch.setattr(hub, "_sandbox_manager", manager)
        monkeypatch.setattr(type(hub), "_policy_for_point", lambda self, point_id: policy)
        return hub

    yield install
    for manager in managers:
        manager.shutdown(wait=True)


def _register(cid, provider):
    return get_extension_hub().register(AUTH_POLICY_POINT, cid, provider)


def _call_hub(request_obj, hub=None):
    hub = hub or get_extension_hub()
    return hub.call(
        AUTH_POLICY_POINT,
        request_obj.user,
        request_obj.method,
        request_obj.path,
        context={"request": request_obj},
    )


def test_provider_exception_real_report_failures_denies(request_obj):
    def broken(subject, action, resource, context=None):
        raise RuntimeError("policy boom")

    _register("unit.policy_broken_real", broken)
    report = _call_hub(request_obj)
    assert report.degraded is True
    assert [failure.error_type for failure in report.failures] == ["RuntimeError"]
    with pytest.raises(PermissionDenied):
        enforce_auth_policy(request_obj)


@pytest.mark.parametrize(
    "report",
    [
        ExtensionCallReport(
            AUTH_POLICY_POINT,
            results=(True,),
            failures=(ExtensionFailure("unit.policy", "TimeoutError", "执行超时"),),
            degraded=True,
        ),
        ExtensionCallReport(
            AUTH_POLICY_POINT,
            results=(True,),
            failures=(ExtensionFailure("unit.policy", "TimeoutError", "执行超时"),),
            degraded=False,
        ),
        ExtensionCallReport(AUTH_POLICY_POINT, results=(), failures=(), degraded=True),
    ],
    ids=["failures+degraded", "failures-only", "degraded-only"],
)
def test_report_failures_or_degraded_denies(monkeypatch, request_obj, report):
    _register("unit.policy_report", lambda *args, **kwargs: True)
    hub = get_extension_hub()
    monkeypatch.setattr(hub, "call", lambda *args, **kwargs: report)
    with pytest.raises(PermissionDenied):
        enforce_auth_policy(request_obj)


def test_hub_call_exception_denies(monkeypatch, request_obj):
    _register("unit.policy_hub_error", lambda *args, **kwargs: True)
    hub = get_extension_hub()

    def broken_call(*args, **kwargs):
        raise RuntimeError("hub boom")

    monkeypatch.setattr(hub, "call", broken_call)
    with pytest.raises(PermissionDenied):
        enforce_auth_policy(request_obj)


def test_sandbox_timeout_fails_closed(request_obj, sandbox_policy):
    def slow(subject, action, resource, context=None):
        time.sleep(0.25)
        return True

    hub = sandbox_policy(timeout_ms=30, max_concurrency=2, circuit_breaker_threshold=5, reset_ms=60000)
    _register("unit.policy_slow", slow)
    report = _call_hub(request_obj, hub)
    assert report.failures, "超时应产生真实 report.failures"
    assert "执行超时" in report.failures[0].message
    with pytest.raises(PermissionDenied):
        enforce_auth_policy(request_obj)


def test_sandbox_circuit_open_fails_closed(request_obj, sandbox_policy):
    def boom(subject, action, resource, context=None):
        raise RuntimeError("policy boom")

    hub = sandbox_policy(timeout_ms=500, max_concurrency=2, circuit_breaker_threshold=2, reset_ms=60000)
    _register("unit.policy_breaker", boom)
    first = _call_hub(request_obj, hub)
    second = _call_hub(request_obj, hub)
    assert first.failures and second.failures
    key = f"extension.{AUTH_POLICY_POINT}.unit.policy_breaker"
    assert hub._get_sandbox_manager().breaker.state(key) == "open"
    third = _call_hub(request_obj, hub)
    assert third.failures, "熔断打开应产生真实 report.failures"
    assert "熔断器已打开" in third.failures[0].message
    with pytest.raises(PermissionDenied):
        enforce_auth_policy(request_obj)


def test_sandbox_concurrency_limit_fails_closed(request_obj, sandbox_policy):
    started = threading.Event()
    release = threading.Event()

    def blocking(subject, action, resource, context=None):
        started.set()
        release.wait(2)
        return True

    hub = sandbox_policy(timeout_ms=2000, max_concurrency=1, circuit_breaker_threshold=5, reset_ms=60000)
    _register("unit.policy_busy", blocking)
    worker = threading.Thread(target=lambda: _call_hub(request_obj, hub), daemon=True)
    worker.start()
    try:
        assert started.wait(2), "并发占位请求未进入提供方"
        busy = _call_hub(request_obj, hub)
        assert busy.failures, "并发满应产生真实 report.failures"
        assert "并发已满" in busy.failures[0].message
        with pytest.raises(PermissionDenied):
            enforce_auth_policy(request_obj)
    finally:
        release.set()
        worker.join(2)
