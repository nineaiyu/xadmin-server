# -*- coding: utf-8 -*-
"""数据权限反查绑定角色（``DataPermissionSerializer.roles``）守护测试。

覆盖：序列化形状与空值、绑定/解绑、软删角色不出现、停用角色口径、
列表/详情接口输出、未登录与无权用户行为、列表预取无 N+1。
"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from identity.models import UserRole
from system.models import DataPermission
from system.serializers.permission import DataPermissionSerializer

pytestmark = pytest.mark.django_db

LIST_URL = "/api/system/permission"


def make_rule():
    return {"table": "*", "field": "creator", "type": "value.user.id", "value": "", "match": "exact"}


def make_permission(name="绑定角色规则"):
    return DataPermission.objects.create(name=name, rules=[make_rule()])


def make_role(name, code, is_active=True):
    return UserRole.objects.create(name=name, code=code, is_active=is_active)


def role_row(role):
    return {"pk": str(role.pk), "name": role.name, "code": role.code}


class TestDataPermissionRolesSerializer:
    def test_unbound_permission_returns_empty_roles(self):
        permission = make_permission()

        data = DataPermissionSerializer(permission, ignore_field_permission=True).data

        assert data["roles"] == []
        assert "roles" in DataPermissionSerializer.Meta.table_fields

    def test_bound_roles_shape(self):
        permission = make_permission()
        role_a = make_role("规则角色A", "rule_role_a")
        role_b = make_role("规则角色B", "rule_role_b")
        role_a.rules.add(permission)
        role_b.rules.add(permission)

        data = DataPermissionSerializer(permission, ignore_field_permission=True).data

        assert isinstance(data["roles"], list)
        assert {tuple(sorted(item.items())) for item in data["roles"]} == {
            tuple(sorted(role_row(role_a).items())),
            tuple(sorted(role_row(role_b).items())),
        }
        assert {item["pk"] for item in data["roles"]} == {str(role_a.pk), str(role_b.pk)}

    def test_soft_deleted_role_is_excluded(self):
        permission = make_permission()
        kept = make_role("保留角色", "kept_role")
        removed = make_role("删除角色", "removed_role")
        kept.rules.add(permission)
        removed.rules.add(permission)

        removed.delete()

        data = DataPermissionSerializer(permission, ignore_field_permission=True).data
        assert data["roles"] == [role_row(kept)]

    def test_inactive_role_is_still_listed(self):
        """停用角色仍保留绑定关系，反查列表按未软删口径展示（含停用）。"""
        permission = make_permission()
        inactive = make_role("停用角色", "inactive_role", is_active=False)
        inactive.rules.add(permission)

        data = DataPermissionSerializer(permission, ignore_field_permission=True).data
        assert data["roles"] == [role_row(inactive)]


class TestDataPermissionRolesApi:
    def test_list_and_detail_reflect_bind_and_unbind(self, auth_client):
        permission = make_permission("接口反查规则")
        role = make_role("接口角色", "api_role")

        list_resp = auth_client.get(LIST_URL, {"page": 1, "size": 10})
        assert list_resp.status_code == 200, list_resp.data
        row = next(item for item in list_resp.data["data"]["results"] if item["pk"] == str(permission.pk))
        assert row["roles"] == []

        role.rules.add(permission)
        detail_resp = auth_client.get(f"{LIST_URL}/{permission.pk}")
        assert detail_resp.status_code == 200, detail_resp.data
        assert detail_resp.data["data"]["roles"] == [role_row(role)]

        list_resp = auth_client.get(LIST_URL, {"page": 1, "size": 10})
        row = next(item for item in list_resp.data["data"]["results"] if item["pk"] == str(permission.pk))
        assert row["roles"] == [role_row(role)]

        role.rules.remove(permission)
        detail_resp = auth_client.get(f"{LIST_URL}/{permission.pk}")
        assert detail_resp.status_code == 200, detail_resp.data
        assert detail_resp.data["data"]["roles"] == []

    def test_requires_auth(self, api_client):
        assert api_client.get(LIST_URL).status_code == 401

    def test_normal_user_without_permission_forbidden(self, normal_user):
        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=normal_user)
        assert client.get(LIST_URL).status_code == 403


class TestDataPermissionRolesQueries:
    @staticmethod
    def _seed(count):
        """count 条数据权限，每条绑定一个独立角色。"""
        seeded = []
        for index in range(count):
            permission = make_permission(f"查询计数规则{index}")
            role = make_role(f"查询计数角色{index}", f"query_role_{index}")
            role.rules.add(permission)
            seeded.append((permission, role))
        return seeded

    @staticmethod
    def _list_queries(client, size):
        with CaptureQueriesContext(connection) as ctx:
            response = client.get(LIST_URL, {"page": 1, "size": size})
        assert response.status_code == 200, response.data
        rows = response.data["data"]["results"]
        assert len(rows) == size, "列表应返回整页行，避免查询计数平凡通过"
        return ctx.captured_queries, rows

    def test_roles_prefetch_does_not_scale_with_rows(self, auth_client):
        """1 行与多行查询数一致（角色关系按页预取一次，不随行数线性增长）。"""
        seeded = self._seed(5)
        # 预热权限/元数据缓存，避免首请求的一次性开销干扰查询数对比
        assert auth_client.get(LIST_URL, {"page": 1, "size": 1}).status_code == 200
        assert auth_client.get(LIST_URL, {"page": 1, "size": 5}).status_code == 200

        queries_one, rows_one = self._list_queries(auth_client, 1)
        queries_many, rows_many = self._list_queries(auth_client, 5)

        assert len(rows_many) == 5
        expected = {str(permission.pk): [role_row(role)] for permission, role in seeded}
        for row in rows_many:
            assert row["roles"] == expected[row["pk"]]
        assert rows_one[0]["roles"] == expected[rows_one[0]["pk"]]
        assert len(queries_many) == len(queries_one), (
            f"角色反查疑似 N+1：1 行 {len(queries_one)} 条查询，5 行 {len(queries_many)} 条查询"
        )
