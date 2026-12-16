# -*- coding: utf-8 -*-
"""数据集与仪表盘集成测试。

覆盖：白名单（越权模型/字段/op 拒绝）、fail-closed（无授权空结果、
value.user.id 规则只见本人）、共享语义（personal 不可见 / shared 只读、
非创建者改布局被拒）、越权（匿名/普通用户）、聚合（trend 与分布、桶上限内）。
"""

import pytest
from django.conf import settings as dj_settings

from dataset.models import Dataset
from dataset.models.dataset import Dashboard
from identity.models import UserInfo, UserRole
from system.models import DataPermission, ModelLabelField

pytestmark = pytest.mark.django_db

DATASET_URL = "/api/dataset/datasets"
DASHBOARD_URL = "/api/dataset/dashboards"


@pytest.fixture(autouse=True)
def _data_permission_on(settings):
    dj_settings.PERMISSION_DATA_ENABLED = True


@pytest.fixture
def model_registry(db):
    """字段注册表：identity.userinfo 三个字段（白名单源）。"""
    root, _ = ModelLabelField.objects.get_or_create(
        name="identity.userinfo",
        defaults={"field_type": ModelLabelField.FieldChoices.DATA, "label": "用户"},
    )
    for name in ("username", "nickname", "email", "is_active"):
        ModelLabelField.objects.get_or_create(
            name=name,
            parent=root,
            defaults={"field_type": ModelLabelField.FieldChoices.DATA, "label": name},
        )
    return root


@pytest.fixture
def dataset(model_registry, superuser):
    return Dataset.objects.create(
        name="用户清单",
        bound_model="identity.userinfo",
        columns=["username", "nickname", "email"],
        filters=[],
        row_limit=1000,
        visibility="shared",
        creator=superuser,
    )


@pytest.fixture
def grant_dataset_menus(normal_user):
    """普通用户的角色授予数据集/仪表盘权限菜单（自定义 API 非超管必须有菜单节点）。"""
    from system.models import Menu, MenuMeta

    def _make(name, path, method):
        meta = MenuMeta.objects.create(title=name)
        return Menu.objects.create(
            name=name, path=path, method=method, menu_type=Menu.MenuChoices.PERMISSION, meta=meta
        )

    detail = "api/dataset/datasets/(?P<pk>[^/.]+)"
    dash_detail = "api/dataset/dashboards/(?P<pk>[^/.]+)"
    menus = [
        _make("list:Dataset", "api/dataset/datasets$", "GET"),
        _make("create:Dataset", "api/dataset/datasets$", "POST"),
        _make("retrieve:Dataset", detail + "$", "GET"),
        _make("partialUpdate:Dataset", detail + "$", "PATCH"),
        _make("update:Dataset", detail + "$", "PUT"),
        _make("destroy:Dataset", detail + "$", "DELETE"),
        _make("execute:Dataset", detail + "/execute$", "POST"),
        _make("aggregate:Dataset", detail + "/aggregate$", "POST"),
        _make("list:DataDashboard", "api/dataset/dashboards$", "GET"),
        _make("create:DataDashboard", "api/dataset/dashboards$", "POST"),
        _make("partialUpdate:DataDashboard", dash_detail, "PATCH"),
    ]

    def _grant(user):
        role = user.roles.first() or UserRole.objects.create(name=f"role-{user.username}", code=user.username)
        user.roles.add(role)
        role.menu.set(menus)
        return role

    _grant(normal_user)
    return _grant


def make_permission(user, table="identity.userinfo", field="id", value_type="value.user.id", value=""):
    dp = DataPermission.objects.create(
        name=f"dp-{user.username}-{field}",
        rules=[
            {"table": table, "field": field, "type": value_type, "match": "exact", "value": value, "exclude": False}
        ],
    )
    user.rules.add(dp)
    return dp


class TestFilterTypeValidation:
    """filter 的 op / 取值必须与字段类型匹配（否则执行期 DB 报错变 500）。"""

    @staticmethod
    def _payload(filters):
        return {
            "name": "过滤类型校验",
            "bound_model": "identity.userinfo",
            "columns": ["username"],
            "filters": filters,
        }

    def test_text_op_on_boolean_field_rejected(self, auth_client, model_registry):
        response = auth_client.post(
            DATASET_URL,
            self._payload([{"field": "is_active", "op": "contains", "value": "true"}]),
            format="json",
        )

        assert response.status_code == 400
        assert not Dataset.objects.filter(name="过滤类型校验").exists()

    def test_value_type_mismatch_rejected(self, auth_client, model_registry):
        response = auth_client.post(
            DATASET_URL,
            self._payload([{"field": "is_active", "op": "exact", "value": "not-a-bool"}]),
            format="json",
        )

        assert response.status_code == 400
        assert not Dataset.objects.filter(name="过滤类型校验").exists()

    def test_text_op_on_text_field_allowed(self, auth_client, model_registry):
        response = auth_client.post(
            DATASET_URL,
            self._payload([{"field": "username", "op": "contains", "value": "ad"}]),
            format="json",
        )

        assert response.status_code == 200, response.data
        assert Dataset.objects.filter(name="过滤类型校验").exists()

    def test_legacy_bad_filter_executes_with_readable_error(self, auth_client, dataset):
        """本校验上线前保存的脏配置：执行返回 1001 可读原因，不再 500。"""
        Dataset.objects.filter(pk=dataset.pk).update(
            filters=[{"field": "is_active", "op": "contains", "value": "true"}]
        )

        response = auth_client.post(f"{DATASET_URL}/{dataset.pk}/execute", {}, format="json")

        assert response.json()["code"] == 1001
        assert any(k in str(response.json()["detail"]) for k in ("text field", "文本字段"))


class TestDatasetCrud:
    def test_anonymous_rejected(self, api_client):
        assert api_client.get(DATASET_URL).status_code == 401

    def test_create_with_whitelist(self, auth_client, model_registry):
        payload = {
            "name": "活跃用户",
            "bound_model": "identity.userinfo",
            "columns": ["username", "is_active"],
            "filters": [{"field": "is_active", "op": "exact", "value": True}],
            "visibility": "personal",
        }
        response = auth_client.post(DATASET_URL, payload, format="json")
        assert response.status_code == 200, response.data
        assert response.json()["code"] == 1000
        dataset = Dataset.objects.get(name="活跃用户")
        assert dataset.creator.username == "admin"

    def test_shared_dataset_defaults_to_strict_field_permission(self, auth_client, model_registry):
        payload = {
            "name": "共享严格字段",
            "bound_model": "identity.userinfo",
            "columns": ["username"],
            "visibility": "shared",
        }
        response = auth_client.post(DATASET_URL, payload, format="json")
        assert response.json()["code"] == 1000, response.data
        assert Dataset.objects.get(name="共享严格字段").field_permission_mode == "strict"

    def test_personal_dataset_defaults_to_inherit(self, auth_client, model_registry):
        payload = {
            "name": "个人继承字段",
            "bound_model": "identity.userinfo",
            "columns": ["username"],
        }
        response = auth_client.post(DATASET_URL, payload, format="json")
        assert response.json()["code"] == 1000, response.data
        assert Dataset.objects.get(name="个人继承字段").field_permission_mode == "inherit"

    def test_create_rejects_out_of_whitelist_model(self, auth_client, model_registry):
        payload = {"name": "坏模型", "bound_model": "demo.book", "columns": ["id"]}
        response = auth_client.post(DATASET_URL, payload, format="json")
        assert response.status_code == 400

    def test_create_rejects_out_of_whitelist_field(self, auth_client, model_registry):
        payload = {"name": "坏字段", "bound_model": "identity.userinfo", "columns": ["password"]}
        response = auth_client.post(DATASET_URL, payload, format="json")
        assert response.status_code == 400

    def test_create_rejects_bad_op(self, auth_client, model_registry):
        payload = {
            "name": "坏op",
            "bound_model": "identity.userinfo",
            "columns": ["username"],
            "filters": [{"field": "username", "op": "regex", "value": ".*"}],
        }
        response = auth_client.post(DATASET_URL, payload, format="json")
        assert response.status_code == 400

    def test_row_limit_capped(self, auth_client, model_registry):
        payload = {"name": "超大", "bound_model": "identity.userinfo", "columns": ["username"], "row_limit": 99999}
        response = auth_client.post(DATASET_URL, payload, format="json")
        assert response.status_code == 400

    def test_meta_lists_registry(self, auth_client, model_registry):
        body = auth_client.get(f"{DATASET_URL}/meta").json()
        assert "identity.userinfo" in body["data"]["models"]
        assert "username" in body["data"]["fields"]["identity.userinfo"]

    def test_meta_short_ttl_cache(self, auth_client, model_registry):
        """meta 载荷带短 TTL 缓存：TTL 内白名单变更滞后，清缓存后立即可见。"""
        from django.core.cache import cache

        from dataset.utils.dataset import DATASET_META_CACHE_KEY

        first = auth_client.get(f"{DATASET_URL}/meta").json()["data"]
        assert "username" in first["fields"]["identity.userinfo"]

        # 白名单收窄（删除字段节点）：TTL 内响应读到旧载荷
        ModelLabelField.objects.filter(name="username", parent=model_registry).delete()
        cached = auth_client.get(f"{DATASET_URL}/meta").json()["data"]
        assert "username" in cached["fields"]["identity.userinfo"]

        # 清空缓存入口：立即反映最新白名单
        cache.delete(DATASET_META_CACHE_KEY)
        fresh = auth_client.get(f"{DATASET_URL}/meta").json()["data"]
        assert "username" not in fresh["fields"]["identity.userinfo"]

    def test_meta_requires_editor_permission(self, normal_user, model_registry, menu_factory, role, api_client):
        """设计器元数据是 schema 面：只有 list 权限的用户不得枚举全部模型/字段。"""
        role.menu.add(menu_factory("list:Dataset", path="api/dataset/datasets$", method="GET"))
        api_client.force_authenticate(user=normal_user)
        body = api_client.get(f"{DATASET_URL}/meta").json()
        assert body["code"] == 1003, body


class TestDatasetExecute:
    def test_fail_closed_without_grant(self, dataset, normal_user, grant_dataset_menus):
        """核心验收：无任何数据权限授权的用户执行 → 空结果（fail-closed）。"""
        from rest_framework.test import APIClient

        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=normal_user)
        # 模拟菜单上下文：数据集执行接口自身的菜单（测试环境无菜单则跳过上下文）
        body = client.post(f"{DATASET_URL}/{dataset.pk}/execute", {}, format="json").json()
        assert body["code"] == 1000
        assert body["data"]["rows"] == []
        assert body["data"]["total"] == 0

    def test_user_id_grant_sees_only_self(self, auth_client, dataset, normal_user, superuser, grant_dataset_menus):
        """value.user.id 规则：普通用户执行 → 只见本人行。"""
        make_permission(normal_user)
        from rest_framework.test import APIClient

        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=normal_user)
        body = client.post(f"{DATASET_URL}/{dataset.pk}/execute", {}, format="json").json()
        usernames = [row["username"] for row in body["data"]["rows"]]
        assert usernames == ["zhangsan"]

    def test_superuser_sees_all(self, auth_client, dataset):
        body = auth_client.post(f"{DATASET_URL}/{dataset.pk}/execute", {}, format="json").json()
        assert body["data"]["total"] >= 1

    def test_filters_applied(self, auth_client, dataset):
        dataset.filters = [{"field": "username", "op": "exact", "value": "admin"}]
        dataset.save()
        body = auth_client.post(f"{DATASET_URL}/{dataset.pk}/execute", {}, format="json").json()
        assert [row["username"] for row in body["data"]["rows"]] == ["admin"]

    def test_execute_request_filters_drilldown(self, auth_client, dataset):
        """请求级 filters（卡片下钻）：与数据集定义 filters 叠加，同口径过滤。"""
        body = auth_client.post(
            f"{DATASET_URL}/{dataset.pk}/execute",
            {"filters": [{"field": "username", "op": "exact", "value": "admin"}]},
            format="json",
        ).json()
        assert body["code"] == 1000
        assert [row["username"] for row in body["data"]["rows"]] == ["admin"]

    def test_execute_max_rows_validated_and_limited(self, auth_client, dataset):
        """max_rows 是外部输入：非法/负数按 1001 拒绝，合法值下推为 SQL 上限。"""
        for invalid in (-1, "abc", 1.5):
            body = auth_client.post(f"{DATASET_URL}/{dataset.pk}/execute", {"max_rows": invalid}, format="json").json()
            assert body["code"] == 1001, body
        body = auth_client.post(f"{DATASET_URL}/{dataset.pk}/execute", {"max_rows": 1}, format="json").json()
        assert body["code"] == 1000, body
        assert body["data"]["limit"] == 1
        assert len(body["data"]["rows"]) <= 1

    def test_execute_request_filters_validated(self, auth_client, dataset):
        """非法请求级 filters 拒绝（白名单外字段 / 非法 op），口径同保存侧。"""
        body = auth_client.post(
            f"{DATASET_URL}/{dataset.pk}/execute",
            {"filters": [{"field": "password", "op": "exact", "value": "x"}]},
            format="json",
        ).json()
        assert body["code"] == 1001
        body = auth_client.post(
            f"{DATASET_URL}/{dataset.pk}/execute",
            {"filters": [{"field": "username", "op": "regex", "value": "x"}]},
            format="json",
        ).json()
        assert body["code"] == 1001

    def test_aggregate_series_carries_raw_value(self, auth_client, dataset, model_registry):
        """分组序列带 raw 原始值（卡片下钻过滤依据）：label 走元数据映射，raw 保持原值，
        且 raw 可直接回灌 execute 的请求级 filters（下钻闭环）。"""
        root = ModelLabelField.objects.get(name="identity.userinfo")
        ModelLabelField.objects.get_or_create(
            name="gender",
            parent=root,
            defaults={"field_type": ModelLabelField.FieldChoices.DATA, "label": "性别"},
        )
        UserInfo.objects.update(gender=1)
        body = auth_client.post(
            f"{DATASET_URL}/{dataset.pk}/aggregate",
            {"group_by": "gender", "metric": "count"},
            format="json",
        ).json()
        assert body["code"] == 1000
        series = body["data"]["series"]
        assert len(series) == 1
        assert series[0]["raw"] == 1, "raw 必须是分组原始值（下钻过滤用）"
        assert series[0]["name"] != "1", "label 走元数据映射，与 raw 分离"
        drill = auth_client.post(
            f"{DATASET_URL}/{dataset.pk}/execute",
            {"filters": [{"field": "gender", "op": "exact", "value": series[0]["raw"]}]},
            format="json",
        ).json()
        assert drill["code"] == 1000
        assert drill["data"]["total"] >= 1

    def test_aggregate_request_filters(self, auth_client, dataset, normal_user):
        """请求级 filters（卡片联动）：聚合序列随过滤收敛，口径同 execute。"""
        all_rows = auth_client.post(
            f"{DATASET_URL}/{dataset.pk}/aggregate",
            {"group_by": "username", "metric": "count"},
            format="json",
        ).json()
        assert all_rows["code"] == 1000
        assert len(all_rows["data"]["series"]) >= 2, "至少超管与普通用户两桶，过滤收敛才有对照"
        filtered = auth_client.post(
            f"{DATASET_URL}/{dataset.pk}/aggregate",
            {
                "group_by": "username",
                "metric": "count",
                "filters": [{"field": "username", "op": "exact", "value": normal_user.username}],
            },
            format="json",
        ).json()
        assert filtered["code"] == 1000
        assert [row["name"] for row in filtered["data"]["series"]] == [normal_user.username]
        assert filtered["data"]["series"][0]["value"] == 1

    def test_aggregate_request_filters_validated(self, auth_client, dataset):
        """非法请求级 filters 拒绝（白名单外字段 / 非法 op），口径同 execute。"""
        body = auth_client.post(
            f"{DATASET_URL}/{dataset.pk}/aggregate",
            {"group_by": "username", "filters": [{"field": "password", "op": "exact", "value": "x"}]},
            format="json",
        ).json()
        assert body["code"] == 1001
        body = auth_client.post(
            f"{DATASET_URL}/{dataset.pk}/aggregate",
            {"group_by": "username", "filters": [{"field": "username", "op": "regex", "value": "x"}]},
            format="json",
        ).json()
        assert body["code"] == 1001

    def test_aggregate_raw_filters_linkage(self, auth_client, dataset, model_registry):
        """raw 原值回灌 aggregate 请求级 filters（卡片联动闭环）：布尔分组
        label 经元数据映射（≠raw），过滤必须用 raw 才能命中同桶。"""
        body = auth_client.post(
            f"{DATASET_URL}/{dataset.pk}/aggregate",
            {"group_by": "is_active", "metric": "count"},
            format="json",
        ).json()
        assert body["code"] == 1000
        target = body["data"]["series"][0]
        assert isinstance(target["raw"], bool), "raw 必须是分组原始布尔值"
        assert target["name"] != str(target["raw"]), "label 走元数据映射，与 raw 分离"
        linked = auth_client.post(
            f"{DATASET_URL}/{dataset.pk}/aggregate",
            {
                "group_by": "is_active",
                "metric": "count",
                "filters": [{"field": "is_active", "op": "exact", "value": target["raw"]}],
            },
            format="json",
        ).json()
        assert linked["code"] == 1000
        assert len(linked["data"]["series"]) == 1
        assert linked["data"]["series"][0]["value"] == target["value"]

    def test_aggregate_trend(self, auth_client, dataset, model_registry):
        root = ModelLabelField.objects.get(name="identity.userinfo")
        ModelLabelField.objects.get_or_create(
            name="created_time",
            parent=root,
            defaults={"field_type": ModelLabelField.FieldChoices.DATA, "label": "创建时间"},
        )
        dataset.config = {"date_field": "created_time"}
        dataset.save()
        body = auth_client.post(
            f"{DATASET_URL}/{dataset.pk}/aggregate",
            {"group_by": "created_time", "metric": "count", "date_trunc": "day"},
            format="json",
        ).json()
        assert body["code"] == 1000
        assert isinstance(body["data"]["series"], list)
        assert sum(item["value"] for item in body["data"]["series"]) >= 1

    def test_aggregate_trend_groups_by_bucket(self, auth_client, dataset, model_registry):
        """趋势聚合必须按时间桶分组：同桶多行不能裂开（annotate/values 顺序回归守护）。"""
        from django.utils import timezone

        root = ModelLabelField.objects.get(name="identity.userinfo")
        ModelLabelField.objects.get_or_create(
            name="date_joined",
            parent=root,
            defaults={"field_type": ModelLabelField.FieldChoices.DATA, "label": "加入时间"},
        )
        UserInfo.objects.create_user(username="zhaoliu", password="Test@123456")
        # 全部用户 date_joined 压到同一时刻：聚合正确时只允许一个桶
        fixed = timezone.now().replace(day=1, hour=12, minute=0, second=0, microsecond=0)
        UserInfo.objects.update(date_joined=fixed)
        body = auth_client.post(
            f"{DATASET_URL}/{dataset.pk}/aggregate",
            {"group_by": "date_joined", "metric": "count", "date_trunc": "month"},
            format="json",
        ).json()
        assert body["code"] == 1000
        series = body["data"]["series"]
        total_users = UserInfo.objects.count()
        assert sum(item["value"] for item in series) == total_users
        assert len(series) == 1, f"同一时刻的行必须聚进一个桶，实际裂成 {len(series)} 桶"
        assert series[0]["name"] == fixed.strftime("%Y-%m")
        assert series[0]["value"] == total_users

    def test_aggregate_group_label_keeps_falsy_values(self, auth_client, dataset, model_registry):
        """布尔分组走可读文案（False → 禁用/Disabled）：桶名不得为原始 "False"/空串。"""
        UserInfo.objects.update(is_active=False)
        body = auth_client.post(
            f"{DATASET_URL}/{dataset.pk}/aggregate",
            {"group_by": "is_active", "metric": "count"},
            format="json",
        ).json()
        assert body["code"] == 1000
        series = body["data"]["series"]
        assert len(series) == 1
        # 本机 .mo 为中文、CI 无 .mo 回退英文（同源 gettext 两种落点都接受）
        assert series[0]["name"] in {"禁用", "Disabled"}
        assert series[0]["value"] == UserInfo.objects.count()

    def test_aggregate_group_label_maps_choice_codes(self, auth_client, dataset, model_registry):
        """枚举码分组走 display 文案（gender 1 → 男/Male），不再输出裸码 "1"。"""
        root = ModelLabelField.objects.get(name="identity.userinfo")
        ModelLabelField.objects.get_or_create(
            name="gender",
            parent=root,
            defaults={"field_type": ModelLabelField.FieldChoices.DATA, "label": "性别"},
        )
        UserInfo.objects.update(gender=1)
        body = auth_client.post(
            f"{DATASET_URL}/{dataset.pk}/aggregate",
            {"group_by": "gender", "metric": "count"},
            format="json",
        ).json()
        assert body["code"] == 1000
        series = body["data"]["series"]
        assert len(series) == 1
        label = series[0]["name"]
        assert label not in {"0", "1", "2"}, "枚举码必须映射为可读文案"
        # 模型 choices 的 gettext 文案（本机中文为「男性」，CI 无 .mo 回退英文）
        assert label in {"男性", "Male"}

    def test_aggregate_rejects_non_numeric_sum(self, auth_client, dataset):
        body = auth_client.post(
            f"{DATASET_URL}/{dataset.pk}/aggregate",
            {"group_by": "username", "metric": "sum", "value_field": "username"},
            format="json",
        ).json()
        assert body["code"] == 1001


class TestDatasetVisibility:
    def test_personal_hidden_from_others(self, normal_user, model_registry, grant_dataset_menus):
        """personal 仅创建者可见（superuser 绕过可见性是既定语义，用第二个普通用户断言）。"""
        from rest_framework.test import APIClient

        other = UserInfo.objects.create_user(username="lisi", password="Test@123456")
        grant_dataset_menus(other)
        dataset = Dataset.objects.create(
            name="私人数据集", bound_model="identity.userinfo", columns=["username"], creator=normal_user
        )
        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=other)
        body = client.get(DATASET_URL).json()
        pks = [item["pk"] for item in body["data"]["results"]]
        assert str(dataset.pk) not in pks

    def test_shared_visible_but_readonly(self, auth_client, normal_user, dataset, grant_dataset_menus):
        """shared：他人可见；修改/删除被拒。"""
        body = auth_client.get(DATASET_URL).json()
        pks = [item["pk"] for item in body["data"]["results"]]
        assert str(dataset.pk) in pks

        from rest_framework.test import APIClient

        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=normal_user)
        response = client.patch(f"{DATASET_URL}/{dataset.pk}", {"name": "改"}, format="json")
        assert response.status_code == 200
        assert response.json()["code"] == 1003  # 共享只读

    def test_creator_can_update(self, normal_user, model_registry, grant_dataset_menus):
        dataset = Dataset.objects.create(
            name="我的数据集", bound_model="identity.userinfo", columns=["username"], creator=normal_user
        )
        from rest_framework.test import APIClient

        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=normal_user)
        response = client.patch(f"{DATASET_URL}/{dataset.pk}", {"description": "自用"}, format="json")
        assert response.status_code == 200
        assert response.json()["code"] == 1000


class TestDashboard:
    def test_crud_and_visibility(self, auth_client, normal_user, dataset, grant_dataset_menus):
        payload = {
            "name": "运营看板",
            "visibility": "shared",
            "layout": [
                {
                    "id": "card-1",
                    "dataset": str(dataset.pk),
                    "title": "用户总数",
                    "chart_type": "number",
                    "span": 6,
                }
            ],
        }
        response = auth_client.post(DASHBOARD_URL, payload, format="json")
        assert response.status_code == 200, response.data
        assert response.json()["code"] == 1000
        dashboard = Dashboard.objects.get(name="运营看板")
        assert dashboard.creator.username == "admin"

        # personal 不可见 / shared 可见
        Dashboard.objects.create(name="私人看板", creator=normal_user, visibility="personal")
        from rest_framework.test import APIClient

        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=normal_user)
        visible = {item["name"] for item in client.get(DASHBOARD_URL).json()["data"]["results"]}
        assert "运营看板" in visible and "私人看板" in visible
        # superuser 绕过可见性是既定语义；personal 对其他普通用户不可见
        other = UserInfo.objects.create_user(username="lisi", password="Test@123456")
        grant_dataset_menus(other)
        other_client = APIClient(HTTP_USER_AGENT="pytest-agent")
        other_client.force_authenticate(user=other)
        other_view = {item["name"] for item in other_client.get(DASHBOARD_URL).json()["data"]["results"]}
        assert "运营看板" in other_view and "私人看板" not in other_view

        # 共享只读：非创建者改布局被拒
        response = client.patch(f"{DASHBOARD_URL}/{dashboard.pk}", {"name": "改"}, format="json")
        assert response.json()["code"] == 1003

    def test_layout_rejects_unknown_dataset(self, auth_client):
        payload = {"name": "坏卡片", "layout": [{"id": "c1", "dataset": "00000000-0000-0000-0000-000000000000"}]}
        response = auth_client.post(DASHBOARD_URL, payload, format="json")
        assert response.status_code == 400

    def test_layout_rejects_bad_chart_type(self, auth_client, dataset):
        payload = {
            "name": "坏图表",
            "layout": [{"id": "c1", "dataset": str(dataset.pk), "chart_type": "3d"}],
        }
        response = auth_client.post(DASHBOARD_URL, payload, format="json")
        assert response.status_code == 400


class TestRowOwnerFlag:
    """行级归属标记（is_owner）约定：写守卫域下发该标记（creator/超管为真），
    供前端行内按钮按行显隐；未开启守卫的域不下发，行数据保持原状。"""

    @staticmethod
    def _client(user):
        from rest_framework.test import APIClient

        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=user)
        return client

    def test_creator_sees_is_owner_true(self, dataset, superuser):
        rows = {row["pk"]: row for row in self._client(superuser).get(DATASET_URL).json()["data"]["results"]}
        assert rows[str(dataset.pk)]["is_owner"] is True

    def test_non_creator_sees_is_owner_false(self, dataset, normal_user, grant_dataset_menus):
        rows = {row["pk"]: row for row in self._client(normal_user).get(DATASET_URL).json()["data"]["results"]}
        assert rows[str(dataset.pk)]["is_owner"] is False

    def test_retrieve_includes_flag(self, dataset, normal_user, grant_dataset_menus):
        body = self._client(normal_user).get(f"{DATASET_URL}/{dataset.pk}").json()
        assert body["data"]["is_owner"] is False

    def test_flag_absent_without_guard(self, superuser):
        """未声明 row_owner_guard 的序列化器（demo Book）不下发 is_owner。"""
        from demo.models import Book
        from file.models import UploadFile

        upload = UploadFile.objects.create(
            filename="c.png", filesize=1, mime_type="image/png", md5sum="b" * 32, creator=superuser
        )
        Book.objects.create(name="无守卫书", isbn="isbn-x", author="a", admin=superuser, admin2=superuser, file=upload)
        rows = self._client(superuser).get("/api/demo/book").json()["data"]["results"]
        assert rows and all("is_owner" not in row for row in rows)


class TestBatchDestroyCreatorGuard:
    """批量删除与单条删除同口径：非创建者不得批删他人（含共享）分析资产。"""

    def _grant(self, user, menu_factory, label):
        from identity.models import UserRole

        menus = [
            menu_factory(f"batchDestroy:{label}", path=f"api/dataset/{self._slug(label)}/batch-destroy$", method="POST")
        ]
        role = UserRole.objects.create(name=f"bd-{label}-{user.pk}", code=f"bd-{label}-{user.pk}")
        role.menu.set(menus)
        user.roles.add(role)

    @staticmethod
    def _slug(label):
        return {"Dataset": "datasets", "DataDashboard": "dashboards", "DataScreen": "screens"}[label]

    def test_non_creator_cannot_batch_delete_shared_dataset(self, api_client, normal_user, dataset, menu_factory):
        self._grant(normal_user, menu_factory, "Dataset")
        api_client.force_authenticate(user=normal_user)

        resp = api_client.post(f"{DATASET_URL}/batch-destroy", [str(dataset.pk)], format="json")

        assert resp.status_code == 200
        assert Dataset.objects.filter(pk=dataset.pk).exists()

    def test_non_creator_cannot_batch_delete_shared_dashboard(self, api_client, normal_user, superuser, menu_factory):
        dashboard = Dashboard.objects.create(name="共享仪表盘", layout=[], visibility="shared", creator=superuser)
        self._grant(normal_user, menu_factory, "DataDashboard")
        api_client.force_authenticate(user=normal_user)

        resp = api_client.post(f"{DASHBOARD_URL}/batch-destroy", [str(dashboard.pk)], format="json")

        assert resp.status_code == 200
        assert Dashboard.objects.filter(pk=dashboard.pk).exists()


class TestDatasetListPayloadSplit:
    """列表载荷裁剪：filters / ordering 只服务编辑弹窗，列表与预览都不读。

    弹窗改为按 pk 取详情回填（列表行不含定义明细），详情 / 写入仍走完整序列化器；
    预览与看板 / 报表直读的 columns / config / numeric_columns 必须留在列表里。
    """

    @pytest.fixture
    def defined_dataset(self, dataset):
        dataset.filters = [{"field": "is_active", "op": "exact", "value": True}]
        dataset.ordering = "-username"
        dataset.config = {"date_field": "created_time"}
        dataset.save()
        return dataset

    @staticmethod
    def _row(auth_client, pk):
        body = auth_client.get(DATASET_URL).json()
        assert body["code"] == 1000
        rows = [item for item in body["data"]["results"] if str(item["pk"]) == str(pk)]
        assert rows, "列表未返回刚创建的数据集"
        return rows[0]

    @staticmethod
    def _detail(auth_client, pk):
        body = auth_client.get(f"{DATASET_URL}/{pk}").json()
        assert body["code"] == 1000
        return body["data"]

    def test_list_drops_definition_details(self, auth_client, defined_dataset):
        row = self._row(auth_client, defined_dataset.pk)
        assert "filters" not in row, "列表不裁 filters 会让列表响应被条件数组撑大"
        assert "ordering" not in row

    def test_list_keeps_list_and_preview_fields(self, auth_client, defined_dataset):
        """列表列 + 执行预览（分组首列 / 数值列）+ 看板折线判据（config）都依赖这些字段。"""
        row = self._row(auth_client, defined_dataset.pk)
        assert row["columns"] == ["username", "nickname", "email"]
        assert row["bound_model"] == "identity.userinfo"
        assert row["row_limit"] == 1000
        assert row["config"] == {"date_field": "created_time"}
        assert "numeric_columns" in row
        assert row["report_count"] == 0

    def test_retrieve_keeps_definition_details(self, auth_client, defined_dataset):
        detail = self._detail(auth_client, defined_dataset.pk)
        assert detail["filters"] == [{"field": "is_active", "op": "exact", "value": True}]
        assert detail["ordering"] == "-username"
        assert detail["columns"] == ["username", "nickname", "email"]
        assert detail["config"] == {"date_field": "created_time"}
