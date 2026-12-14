# -*- coding: utf-8 -*-
"""SCIM Groups 写操作原子性 + 列表查询预算。

原子性背景：``ScimView.handle_exception`` 自行渲染 RFC 7644 Error 文档并就地吞掉异常，
DRF 统一异常处理器里的 ``set_rollback()`` 不会执行（``ATOMIC_REQUESTS`` 下异常被吞掉
等于「无异常提交」）。因此建组 / 改组 / 批量 PATCH 必须在自身事务内完成，否则 400
响应会伴随已落库的角色行或已生效的成员变更。

查询预算背景：User 资源投影含 ``groups``、Group 资源投影含 ``members``，逐行查关系
会随分页条数线性放大查询数。
"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from identity.models import UserInfo, UserRole

pytestmark = pytest.mark.django_db

SCIM_BASE = "/api/scim/v2"
TOKEN = "scim-integrity-token"
AUTH = {"HTTP_AUTHORIZATION": f"Bearer {TOKEN}"}


class TestExceptionRollback:
    """已处理异常必须自行标记回滚：异常被就地渲染成响应后，DRF 基类不会再调 set_rollback。"""

    @staticmethod
    def _view():
        from identity.scim.views import ScimView

        return ScimView()

    def test_scim_api_error_marks_rollback(self, monkeypatch):
        from identity.scim.resources import ScimApiError

        calls = []
        monkeypatch.setattr("identity.scim.views.set_rollback", lambda: calls.append(True))
        response = self._view().handle_exception(ScimApiError(400, "bad payload"))
        assert response.status_code == 400
        assert calls

    def test_throttled_marks_rollback(self, monkeypatch):
        from rest_framework.exceptions import Throttled

        calls = []
        monkeypatch.setattr("identity.scim.views.set_rollback", lambda: calls.append(True))
        response = self._view().handle_exception(Throttled())
        assert response.status_code == 429
        assert calls

    def test_not_found_marks_rollback(self, monkeypatch):
        from rest_framework.exceptions import NotFound

        calls = []
        monkeypatch.setattr("identity.scim.views.set_rollback", lambda: calls.append(True))
        response = self._view().handle_exception(NotFound())
        assert response.status_code == 404
        assert calls

    def test_scim_throttle_fails_open_on_cache_error(self, monkeypatch):
        """SCIM 凭证限流缓存故障放行：IdP 同步不因 Redis 抖动整体 500。"""
        from types import SimpleNamespace

        from identity.scim.auth import ScimPrincipal, ScimThrottle

        throttle = ScimThrottle.__new__(ScimThrottle)
        throttle.rate = "10/m"
        throttle.num_requests, throttle.duration = throttle.parse_rate(throttle.rate)
        request = SimpleNamespace(auth=ScimPrincipal(), META={})

        def _boom(*args, **kwargs):
            raise RuntimeError("redis down")

        monkeypatch.setattr("django.core.cache.cache.get", _boom)
        assert throttle.allow_request(request, view=None) is True


@pytest.fixture
def scim_enabled():
    from common.core.config import SysConfig

    SysConfig.set_value("SCIM_ENABLED", True)
    SysConfig.set_value("SCIM_TOKEN", TOKEN)
    return TOKEN


def _member(value):
    return {"value": str(value)}


class TestGroupWriteAtomicity:
    def test_create_group_with_unknown_member_leaves_no_role(self, api_client, scim_enabled):
        """成员解析失败（400）不得留下「无成员的空组」。"""
        response = api_client.post(
            f"{SCIM_BASE}/Groups",
            {"displayName": "Atomic Team", "externalId": "atomic_team", "members": [_member("ghost-user")]},
            format="json",
            **AUTH,
        )
        assert response.status_code == 400
        assert response.json()["scimType"] == "invalidValue"
        assert not UserRole.objects.filter(code="atomic_team").exists()

    def test_put_group_with_unknown_member_keeps_previous_state(self, api_client, scim_enabled):
        """PUT 的成员装配失败时，改名与改 code 同样不得落库。"""
        role = UserRole.objects.create(name="Old Name", code="atomic_put")
        response = api_client.put(
            f"{SCIM_BASE}/Groups/{role.pk}",
            {"displayName": "New Name", "externalId": "atomic_put_new", "members": [_member("ghost-user")]},
            format="json",
            **AUTH,
        )
        assert response.status_code == 400
        role.refresh_from_db()
        assert role.name == "Old Name"
        assert role.code == "atomic_put"

    def test_patch_group_partial_member_add_rolls_back(self, api_client, scim_enabled):
        """多 operation 中途失败：前面已应用的成员追加必须一并回滚。"""
        role = UserRole.objects.create(name="Patch Team", code="atomic_patch")
        member = UserInfo.objects.create_user(username="scim_atomic_member")
        response = api_client.patch(
            f"{SCIM_BASE}/Groups/{role.pk}",
            {
                "Operations": [
                    {"op": "add", "path": "members", "value": [_member(member.pk)]},
                    {"op": "add", "path": "members", "value": [_member("ghost-user")]},
                ]
            },
            format="json",
            **AUTH,
        )
        assert response.status_code == 400
        assert not member.roles.filter(pk=role.pk).exists()


class TestListQueryBudget:
    @staticmethod
    def _queries(api_client, url):
        with CaptureQueriesContext(connection) as captured:
            response = api_client.get(url, **AUTH)
        assert response.status_code == 200
        return len(captured)

    def test_groups_list_query_count_is_page_size_independent(self, api_client, scim_enabled):
        """分页条数翻倍不应带来逐组的成员查询。"""
        for index in range(5):
            UserRole.objects.create(name=f"grp{index}", code=f"grp_{index}")
        api_client.get(f"{SCIM_BASE}/Groups?count=1", **AUTH)  # 预热：配置/菜单等一次性读
        single = self._queries(api_client, f"{SCIM_BASE}/Groups?count=1")
        many = self._queries(api_client, f"{SCIM_BASE}/Groups?count=6")
        assert many <= single + 1

    def test_users_list_query_count_is_page_size_independent(self, api_client, scim_enabled):
        """用户列表的角色投影走预取，不随条数线性增长。"""
        role = UserRole.objects.create(name="预算角色", code="budget_role")
        for index in range(5):
            user = UserInfo.objects.create_user(username=f"scim_budget_{index}")
            user.roles.add(role)
        api_client.get(f"{SCIM_BASE}/Users?count=1", **AUTH)  # 预热
        single = self._queries(api_client, f"{SCIM_BASE}/Users?count=1")
        many = self._queries(api_client, f"{SCIM_BASE}/Users?count=6")
        assert many <= single + 1
