# -*- coding: utf-8 -*-
"""审计日志增强：检索扩展、分层留存、敏感操作告警。"""

import json
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from audit.models.log import OperationLog
from audit.notifications import SensitiveOperationMessage
from audit.notifications_alert import maybe_alert_sensitive_operation
from audit.serializers.log import OPERATION_LOG_LIST_PREVIEW_MAX
from audit.views.admin.operationlog import OperationLogViewSet
from identity.models.user import UserInfo

pytestmark = pytest.mark.django_db

LIST_URL = "/api/audit/logs/operation"


def _make_user():
    return UserInfo.objects.create_superuser(username="auditadmin", password="x")


def _make_log(**kwargs):
    defaults = dict(
        module="用户管理",
        method="DELETE",
        path="/api/identity/user/1",
        ipaddress="10.0.0.1",
        status_code=1000,
        exec_time=0.5,
        creator=None,
    )
    defaults.update(kwargs)
    return OperationLog.objects.create(**defaults)


def _list(user, params=None):
    factory = APIRequestFactory()
    request = factory.get(LIST_URL, params or {})
    force_authenticate(request, user=user)
    return OperationLogViewSet.as_view({"get": "list"})(request)


def test_filter_by_method(superuser):
    _make_log()
    _make_log(method="POST")
    results = _list(superuser, {"method": "POST"}).data["data"]["results"]
    assert len(results) == 1
    assert results[0]["method"] == "POST"


def test_filter_by_exec_time_range(superuser):
    _make_log(exec_time=0.5)
    _make_log(exec_time=2.5)
    results = _list(superuser, {"exec_time_min": 2}).data["data"]["results"]
    assert len(results) == 1
    assert results[0]["exec_time"] == 2.5
    results = _list(superuser, {"exec_time_max": 1}).data["data"]["results"]
    assert len(results) == 1
    assert results[0]["exec_time"] == 0.5


def test_filter_by_has_changes(superuser):
    _make_log()
    _make_log(changes=json.dumps({"name": {"old": "a", "new": "b"}}))
    results = _list(superuser, {"has_changes": "true"}).data["data"]["results"]
    assert len(results) == 1
    assert json.loads(results[0]["changes"])["name"]["new"] == "b"
    results = _list(superuser, {"has_changes": "false"}).data["data"]["results"]
    assert len(results) == 1
    assert results[0]["changes"] in (None, "")


def test_filter_by_module_icontains(superuser):
    _make_log(module="用户管理")
    _make_log(module="部门管理")
    results = _list(superuser, {"module": "用户"}).data["data"]["results"]
    assert len(results) == 1


def test_changes_exported_in_serializer(superuser):
    _make_log(changes=json.dumps({"name": {"old": "a", "new": "b"}}))
    response = _list(superuser)
    fields = response.data["data"]["results"][0].keys()
    assert "changes" in fields


def test_list_carries_bounded_preview_with_marker(superuser):
    """列表行大 JSON 降为预览并附截断标记：changes 保留全量（变更历史弹窗逐行渲染）。"""
    big_body = json.dumps({"payload": "x" * 800})
    _make_log(
        body=big_body,
        response_result=json.dumps({"code": 1000}),
        changes=json.dumps({"name": {"old": "a", "new": "b"}}),
    )
    row = _list(superuser).data["data"]["results"][0]
    assert len(row["body"]) == OPERATION_LOG_LIST_PREVIEW_MAX
    assert row["body_truncated"] is True
    assert row["response_result_truncated"] is False
    assert json.loads(row["changes"])["name"]["new"] == "b"


def test_retrieve_bounded_preview(superuser):
    """详情接口正文与列表同级收敛（列表/详情同口径）：有界预览，不再提供全量正文出口
    （详情/导出曾是「全站请求/响应正文」的整包出口）。"""
    big_body = json.dumps({"payload": "x" * 800})
    log = _make_log(body=big_body, response_result=json.dumps({"code": 1000}))
    client = APIClient(HTTP_USER_AGENT="pytest-agent")
    client.force_authenticate(user=superuser)
    response = client.get(f"{LIST_URL}/{log.pk}")
    assert response.status_code == 200
    data = response.data["data"]
    from audit.serializers.log import OPERATION_LOG_LIST_PREVIEW_MAX

    assert len(data["body"]) <= OPERATION_LOG_LIST_PREVIEW_MAX
    assert data["body"].startswith(json.dumps({"payload": "x" * 800})[:50])
    assert len(data["response_result"]) <= OPERATION_LOG_LIST_PREVIEW_MAX


def test_layered_retention_keeps_recent_errors(superuser):
    user = _make_user()
    ok_log = _make_log(status_code=1000, creator=user)
    error_log = _make_log(status_code=500, creator=user)
    # 成功日志 400 天（超全量保留期）；错误日志 250 天（超全量但在错误保留期内）
    OperationLog.objects.filter(pk=ok_log.pk).update(created_time=timezone.now() - timedelta(days=400))
    OperationLog.objects.filter(pk=error_log.pk).update(created_time=timezone.now() - timedelta(days=250))

    removed = OperationLog.remove_expired(clean_day=180)
    # 成功日志（>180 天）被删，错误日志按错误保留期（365 天）仍在
    assert removed == 1
    assert not OperationLog.objects.filter(pk=ok_log.pk).exists()
    assert OperationLog.objects.filter(pk=error_log.pk).exists()

    # 错误日志超过 365 天后同样删除
    OperationLog.objects.filter(pk=error_log.pk).update(created_time=timezone.now() - timedelta(days=400))
    removed = OperationLog.remove_expired(clean_day=180)
    assert removed == 1
    assert not OperationLog.objects.filter(pk=error_log.pk).exists()


def test_layered_retention_error_days_follows_all_when_zero(superuser, monkeypatch):
    """守护：OPERATION_LOG_ERROR_RETENTION_DAYS=0 时跟随全量保留期（分层关闭）。"""
    from common.core.config import SysConfig

    user = _make_user()
    error_log = _make_log(status_code=500, creator=user)
    OperationLog.objects.filter(pk=error_log.pk).update(created_time=timezone.now() - timedelta(days=250))
    original_get_value = SysConfig.get_value

    def fake_get_value(key, default=None):
        if key == "OPERATION_LOG_ERROR_RETENTION_DAYS":
            return 0
        return original_get_value(key, default)

    monkeypatch.setattr(SysConfig, "get_value", fake_get_value)
    removed = OperationLog.remove_expired(clean_day=180)
    # 无分层：250 天的错误日志跟随全量保留期（180 天）一并删除
    assert removed == 1
    assert not OperationLog.objects.filter(pk=error_log.pk).exists()


def test_alert_triggered_for_delete(monkeypatch):
    _make_log(method="DELETE", path="/api/identity/user/1")
    info = {"method": "DELETE", "path": "/api/identity/user/1", "module": "用户管理", "ipaddress": "127.0.0.1"}
    published = []
    monkeypatch.setattr(SensitiveOperationMessage, "publish", lambda self, *a, **kw: published.append(self.operation))
    cache.clear()
    maybe_alert_sensitive_operation(info)
    assert len(published) == 1
    assert published[0]["path"] == "/api/identity/user/1"


def test_alert_throttled_and_method_filtered(monkeypatch):
    monkeypatch.setattr(SensitiveOperationMessage, "publish", lambda self, *a, **kw: published.append(1))
    published = []
    info = {"method": "GET", "path": "/api/identity/user", "module": "用户管理"}
    cache.clear()
    # 默认方法清单 ["DELETE"]：GET 不告警
    maybe_alert_sensitive_operation(info)
    assert published == []
    # DELETE 命中后 60s 内同路径只告警一次
    info["method"] = "DELETE"
    maybe_alert_sensitive_operation(info)
    maybe_alert_sensitive_operation(info)
    assert len(published) == 1


def test_alert_method_all_sentinel_in_array_config(monkeypatch):
    """``ALL`` 哨兵：配置项是 JSON 数组，实际形态 ``["ALL"]`` 必须等价于不按方法过滤。"""
    from common.core.config import SysConfig

    published = []
    monkeypatch.setattr(SensitiveOperationMessage, "publish", lambda self, *a, **kw: published.append(1))
    cache.clear()
    original_get_value = SysConfig.get_value

    def fake_get_value(key, default=None):
        if key == "SENSITIVE_OPERATION_METHODS":
            return ["ALL"]
        return original_get_value(key, default)

    monkeypatch.setattr(SysConfig, "get_value", fake_get_value)
    # 默认清单只放行 DELETE；ALL 生效时 GET 同样告警
    maybe_alert_sensitive_operation({"method": "GET", "path": "/api/identity/user"})
    assert len(published) == 1


def test_alert_path_regex_filter(monkeypatch):
    from common.core.config import SysConfig

    published = []
    monkeypatch.setattr(SensitiveOperationMessage, "publish", lambda self, *a, **kw: published.append(1))
    cache.clear()
    original_get_value = SysConfig.get_value

    def fake_get_value(key, default=None):
        if key == "SENSITIVE_OPERATION_PATHS":
            return [r"/api/identity/role"]
        return original_get_value(key, default)

    # SysConfig 属性为只读 property，改为打桩 get_value（缓存/DB 读取的唯一入口）
    monkeypatch.setattr(SysConfig, "get_value", fake_get_value)
    maybe_alert_sensitive_operation({"method": "DELETE", "path": "/api/identity/user/1"})
    assert published == []
    maybe_alert_sensitive_operation({"method": "DELETE", "path": "/api/identity/role/1"})
    assert len(published) == 1


# ---------------------------------------------------------------- 只读收口


class TestAuditLogReadOnly:
    """审计日志只读：删除能力已下线（防灭迹），清理走 log_archive 归档驱动。"""

    def test_delete_endpoints_removed(self, superuser):
        log = _make_log()
        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=superuser)
        assert client.delete(f"{LIST_URL}/{log.pk}").status_code in (404, 405)
        assert client.post(f"{LIST_URL}/batch-destroy", {"pks": [str(log.pk)]}, format="json").status_code in (404, 405)
        assert OperationLog.objects.filter(pk=log.pk).exists()


# ---------------------------------------------------------------- 慢请求阈值端点


class TestSlowThresholdEndpoint:
    """慢请求标红阈值轻量端点：操作日志域自持（权限与列表同口径）。

    前端标红慢请求需要阈值；走监控 slow 接口需要监控权限且携带大量样本，
    无监控权限的查看者在本页只能读到阈值本身——故阈值单独出轻量端点。
    """

    THRESHOLD_URL = f"{LIST_URL}/slow-threshold"

    def test_threshold_matches_sysconfig_for_list_permission(self, api_client, normal_user, role, menu_factory):
        role.menu.add(menu_factory(name="list:OperationLog", path="api/audit/logs/operation$", method="GET"))
        api_client.force_authenticate(user=normal_user)
        resp = api_client.get(self.THRESHOLD_URL)
        assert resp.status_code == 200, resp.data
        assert resp.data["code"] == 1000
        from common.core.config import SysConfig

        threshold = resp.data["data"]["threshold"]
        assert isinstance(threshold, (int, float))
        assert threshold == SysConfig.SLOW_REQUEST_THRESHOLD

    def test_threshold_denied_without_permission(self, api_client, normal_user):
        api_client.force_authenticate(user=normal_user)
        resp = api_client.get(self.THRESHOLD_URL)
        assert resp.status_code == 403


# ---------------------------------------------------------------- keyset 深分页


class TestOperationLogCursorPagination:
    """审计日志 keyset：顺序翻页不重复、不依赖 OFFSET；非法游标 400。"""

    PATH_PREFIX = "/api/cursor-test/"

    @staticmethod
    def _seed(superuser, count=5, same_time_count=0):
        base = timezone.now() - timedelta(minutes=10)
        logs = [_make_log(path=f"{TestOperationLogCursorPagination.PATH_PREFIX}{index}") for index in range(count)]
        for index, log in enumerate(logs):
            OperationLog.objects.filter(pk=log.pk).update(created_time=base + timedelta(seconds=index))
        tied = [
            _make_log(path=f"{TestOperationLogCursorPagination.PATH_PREFIX}tie-{index}")
            for index in range(same_time_count)
        ]
        tie_time = base + timedelta(seconds=count)
        for log in tied:
            OperationLog.objects.filter(pk=log.pk).update(created_time=tie_time)
        return logs + tied

    def test_cursor_pages_without_duplicates(self, superuser):
        self._seed(superuser, count=5)
        page1 = _list(superuser, {"path": self.PATH_PREFIX, "size": 2})
        first = page1.data["data"]
        assert first["total"] == 5
        assert len(first["results"]) == 2
        assert first["has_more"] is True
        assert first["next_cursor"]

        page2 = _list(superuser, {"path": self.PATH_PREFIX, "size": 2, "cursor": first["next_cursor"]})
        second = page2.data["data"]
        assert "total" not in second
        assert len(second["results"]) == 2
        assert second["has_more"] is True

        page3 = _list(superuser, {"path": self.PATH_PREFIX, "size": 2, "cursor": second["next_cursor"]})
        third = page3.data["data"]
        assert len(third["results"]) == 1
        assert third["has_more"] is False
        assert third["next_cursor"] is None

        paths = [row["path"] for page in (first, second, third) for row in page["results"]]
        assert len(paths) == len(set(paths)) == 5
        assert paths[0] == f"{self.PATH_PREFIX}4"

    def test_cursor_tiebreaker_keeps_same_timestamp_rows(self, superuser):
        self._seed(superuser, count=2, same_time_count=3)
        seen = []
        cursor = None
        while True:
            params = {"path": self.PATH_PREFIX, "size": 2}
            if cursor:
                params["cursor"] = cursor
            data = _list(superuser, params).data["data"]
            seen.extend(row["path"] for row in data["results"])
            cursor = data["next_cursor"]
            if not cursor:
                break
        assert len(seen) == len(set(seen)) == 5

    def test_invalid_cursor_returns_400(self, superuser):
        response = _list(superuser, {"cursor": "not-a-valid-cursor"})
        assert response.status_code == 400

    def test_custom_ordering_returns_page_mode_without_cursor(self, superuser):
        self._seed(superuser, count=3)
        data = _list(
            superuser,
            {"path": self.PATH_PREFIX, "size": 2, "ordering": "created_time"},
        ).data["data"]
        assert "total" in data
        assert data["next_cursor"] is None
