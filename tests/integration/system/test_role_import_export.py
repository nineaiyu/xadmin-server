# -*- coding: utf-8 -*-
"""角色导入导出对增量 6 字段（rules / readonly_fields / field_readonly）的守护测试。"""

import csv
import io
import json

import openpyxl
import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIRequestFactory, force_authenticate

from common.core.filter import get_filter_queryset
from common.core.permission_field import get_user_readonly_fields_for_menus
from demo.models import Book
from identity.models import UserRole
from identity.views.admin.role import RoleViewSet
from system.models import DataPermission, FieldPermission, Menu, ModelLabelField
from task.models.import_ import ImportRecord

pytestmark = pytest.mark.django_db

ROLE_URL = "/api/identity/role"
EXPORT_URL = f"{ROLE_URL}/export-data"


@pytest.fixture
def field_tree():
    parent = ModelLabelField.objects.create(
        name="demo.book", label="书籍", field_type=ModelLabelField.FieldChoices.ROLE
    )
    fields = {
        name: ModelLabelField.objects.create(
            name=name, label=name, parent=parent, field_type=ModelLabelField.FieldChoices.ROLE
        )
        for name in ("pk", "name", "isbn", "author")
    }
    return parent, fields


def _grant(name, rules):
    return DataPermission.objects.create(name=name, rules=rules)


def _own_rule():
    return {"table": "demo.book", "field": "admin", "type": "value.user.id", "value": "*", "match": "exact"}


def _all_rule():
    return {"table": "demo.book", "field": "admin", "type": "value.all", "value": "*", "match": "all"}


def _create_role(auth_client, name, code, **kwargs):
    payload = {"name": name, "code": code, "fields": {}}
    payload.update(kwargs)
    resp = auth_client.post(ROLE_URL, payload, format="json")
    assert resp.status_code == 200, resp.data
    assert resp.data["code"] == 1000, resp.data
    return resp.data["data"]["pk"]


def _body(resp):
    cached = getattr(resp, "_probe_body", None)
    if cached is not None:
        return cached
    raw = b"".join(resp.streaming_content) if getattr(resp, "streaming", False) else resp.content
    resp._probe_body = raw
    return raw


def _csv_body(headers, rows):
    stream = io.StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(headers)
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8")


def _post_import(user, action_name, body, query=""):
    request = APIRequestFactory().post(f"{ROLE_URL}/{action_name}{query}", body, content_type="text/csv")
    force_authenticate(request, user=user)
    view_action = action_name.rsplit("/", 1)[-1].replace("-", "_")
    return RoleViewSet.as_view({"post": view_action})(request)


def _export_rows(resp):
    reader = csv.reader(io.StringIO(_body(resp).decode("utf-8-sig")))
    headers = next(reader)
    field_names = [header.rsplit("(", 1)[-1].rstrip(")") for header in headers]
    rows = [dict(zip(field_names, row, strict=True)) for row in reader]
    return field_names, rows


def _export_request(user, params):
    request = APIRequestFactory().get(EXPORT_URL, params)
    force_authenticate(request, user=user)
    response = RoleViewSet.as_view({"get": "export_data"})(request)
    _body(response)
    return response


class TestRoleExportIncrement6:
    def test_export_includes_rules_and_readonly_fields(self, auth_client, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("list:Book", path="api/demo/book$", method="GET")
        grant = _grant("导出规则", [_own_rule()])
        _create_role(
            auth_client,
            "导出角色",
            "export_inc6",
            rules=[str(grant.pk)],
            fields={str(menu.pk): [str(fields["name"].pk), str(fields["isbn"].pk)]},
            readonly_fields={str(menu.pk): [str(fields["name"].pk)]},
        )

        resp = auth_client.get(EXPORT_URL, {"type": "csv", "name": "导出角色"})
        assert resp.status_code == 200
        field_names, rows = _export_rows(resp)
        assert {"rules", "field", "field_readonly"} <= set(field_names)
        assert len(rows) == 1
        row = rows[0]
        assert json.loads(row["rules"]) == [f"导出规则({grant.pk})"]
        assert set(json.loads(row["field"])[str(menu.pk)]) == {
            str(fields["name"].pk),
            str(fields["isbn"].pk),
        }
        assert json.loads(row["field_readonly"]) == {str(menu.pk): [str(fields["name"].pk)]}

    def test_import_template_lists_writable_increment6_columns(self, auth_client):
        resp = auth_client.get(EXPORT_URL, {"type": "xlsx", "template": "import"})
        assert resp.status_code == 200
        sheet = openpyxl.load_workbook(io.BytesIO(_body(resp))).active
        headers = [str(cell.value) for cell in sheet[1]]
        assert any(header.endswith("(rules)") for header in headers)
        assert any(header.endswith("(fields)") for header in headers)
        assert any(header.endswith("(readonly_fields)") for header in headers)

    def test_export_query_count_is_constant_with_rows(self, superuser, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("list:Book", path="api/demo/book$", method="GET")
        grant = _grant("导出计数规则", [_own_rule()])

        def seed(index):
            role = UserRole.objects.create(name=f"nplus-{index}", code=f"nplus_{index}")
            role.menu.add(menu)
            role.rules.add(grant)
            fp = FieldPermission.objects.create(role=role, menu=menu)
            fp.field.add(fields["name"], fields["isbn"])
            fp.readonly_field.add(fields["name"])
            return role

        seed(0)
        _export_request(superuser, {"type": "csv", "name": "nplus-"})
        with CaptureQueriesContext(connection) as single:
            resp = _export_request(superuser, {"type": "csv", "name": "nplus-"})
            assert resp.status_code == 200
        for index in range(1, 6):
            seed(index)
        with CaptureQueriesContext(connection) as many:
            resp = _export_request(superuser, {"type": "csv", "name": "nplus-"})
            assert resp.status_code == 200
        assert len(many) == len(single)


class TestRoleImportIncrement6:
    def test_import_create_writes_rules_fields_readonly(self, superuser, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("menu-create", menu_type=Menu.MenuChoices.MENU)
        grant = _grant("导入创建规则", [_own_rule()])
        body = _csv_body(
            ["name", "code", "rules", "fields", "readonly_fields"],
            [
                [
                    "导入创建角色",
                    "import_create",
                    json.dumps([f"导入创建规则({grant.pk})"]),
                    json.dumps({str(menu.pk): [str(fields["name"].pk), str(fields["isbn"].pk)]}),
                    json.dumps({str(menu.pk): [str(fields["isbn"].pk)]}),
                ]
            ],
        )
        resp = _post_import(superuser, "import-data", body, "?action=create&task=false")
        assert resp.data["code"] == 1000, resp.data

        role = UserRole.objects.get(code="import_create")
        assert list(role.rules.values_list("pk", flat=True)) == [grant.pk]
        fp = FieldPermission.objects.get(role=role, menu=menu)
        assert set(fp.field.values_list("pk", flat=True)) == {fields["name"].pk, fields["isbn"].pk}
        assert set(fp.readonly_field.values_list("pk", flat=True)) == {fields["isbn"].pk}

    def test_import_update_fields_keeps_readonly_and_vice_versa(self, superuser, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("menu-update", menu_type=Menu.MenuChoices.MENU)
        role = UserRole.objects.create(name="导入更新角色", code="import_update")
        fp = FieldPermission.objects.create(role=role, menu=menu)
        fp.field.add(fields["name"], fields["isbn"])
        fp.readonly_field.add(fields["name"])

        resp = _post_import(
            superuser,
            "import-data",
            _csv_body(
                ["pk", "fields"],
                [
                    [
                        role.pk,
                        json.dumps(
                            {str(menu.pk): [str(fields["name"].pk), str(fields["isbn"].pk), str(fields["author"].pk)]}
                        ),
                    ]
                ],
            ),
            "?action=update&task=false",
        )
        assert resp.data["code"] == 1000, resp.data
        fp.refresh_from_db()
        assert set(fp.field.values_list("pk", flat=True)) == {
            fields["name"].pk,
            fields["isbn"].pk,
            fields["author"].pk,
        }
        assert set(fp.readonly_field.values_list("pk", flat=True)) == {fields["name"].pk}

        resp = _post_import(
            superuser,
            "import-data",
            _csv_body(["pk", "readonly_fields"], [[role.pk, json.dumps({str(menu.pk): [str(fields["isbn"].pk)]})]]),
            "?action=update&task=false",
        )
        assert resp.data["code"] == 1000, resp.data
        assert set(fp.field.values_list("pk", flat=True)) == {
            fields["name"].pk,
            fields["isbn"].pk,
            fields["author"].pk,
        }
        assert set(fp.readonly_field.values_list("pk", flat=True)) == {fields["isbn"].pk}

        # 只改 fields 且移除只读字段的可见性：只读集合随之收敛（与懒加载一致）
        resp = _post_import(
            superuser,
            "import-data",
            _csv_body(["pk", "fields"], [[role.pk, json.dumps({str(menu.pk): [str(fields["name"].pk)]})]]),
            "?action=update&task=false",
        )
        assert resp.data["code"] == 1000, resp.data
        assert set(fp.field.values_list("pk", flat=True)) == {fields["name"].pk}
        assert not fp.readonly_field.exists()

    def test_import_field_grants_query_count_is_constant_with_field_count(self, superuser, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("menu-import-count", menu_type=Menu.MenuChoices.MENU)
        names = ("name", "isbn", "author", "pk")
        small = UserRole.objects.create(name="导入计数小角色", code="import_count_small")
        big = UserRole.objects.create(name="导入计数大角色", code="import_count_big")
        small_fp = FieldPermission.objects.create(role=small, menu=menu)
        small_fp.field.add(fields["name"])
        big_fp = FieldPermission.objects.create(role=big, menu=menu)
        big_fp.field.add(*(fields[name] for name in names))

        def submit(role, selected):
            body = _csv_body(
                ["pk", "fields"],
                [[role.pk, json.dumps({str(menu.pk): [str(fields[name].pk) for name in selected]})]],
            )
            resp = _post_import(superuser, "import-data", body, "?action=update&task=false")
            assert resp.data["code"] == 1000, resp.data

        submit(small, names[:1])
        with CaptureQueriesContext(connection) as single:
            submit(small, names[:1])
        with CaptureQueriesContext(connection) as many:
            submit(big, names)

        def grant_queries(context):
            return [
                query["sql"]
                for query in context.captured_queries
                if "system_fieldpermission" in query["sql"] or "system_modellabelfield" in query["sql"]
            ]

        assert len(grant_queries(single)) > 0
        assert len(grant_queries(many)) == len(grant_queries(single))

    def test_import_update_blank_cells_clear_and_missing_columns_keep(self, superuser, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("menu-clear", menu_type=Menu.MenuChoices.MENU)
        grant = _grant("导入清空规则", [_own_rule()])
        role = UserRole.objects.create(name="导入清空角色", code="import_clear")
        role.rules.add(grant)
        fp = FieldPermission.objects.create(role=role, menu=menu)
        fp.field.add(fields["name"], fields["isbn"])
        fp.readonly_field.add(fields["name"])

        # 缺列 = 不改（只改名称）
        resp = _post_import(
            superuser,
            "import-data",
            _csv_body(["pk", "name"], [[role.pk, "导入清空角色改名"]]),
            "?action=update&task=false",
        )
        assert resp.data["code"] == 1000, resp.data
        assert role.rules.filter(pk=grant.pk).exists()
        assert set(fp.field.values_list("pk", flat=True)) == {fields["name"].pk, fields["isbn"].pk}
        assert set(fp.readonly_field.values_list("pk", flat=True)) == {fields["name"].pk}

        # readonly_fields 空单元 = 清空只读，保留可见授权
        resp = _post_import(
            superuser,
            "import-data",
            _csv_body(["pk", "readonly_fields"], [[role.pk, ""]]),
            "?action=update&task=false",
        )
        assert resp.data["code"] == 1000, resp.data
        assert not fp.readonly_field.exists()
        assert set(fp.field.values_list("pk", flat=True)) == {fields["name"].pk, fields["isbn"].pk}

        # fields 空单元 = 清空字段授权
        resp = _post_import(
            superuser,
            "import-data",
            _csv_body(["pk", "fields"], [[role.pk, ""]]),
            "?action=update&task=false",
        )
        assert resp.data["code"] == 1000, resp.data
        assert not FieldPermission.objects.filter(role=role).exists()

        # rules 空单元 = 清空规则
        resp = _post_import(
            superuser,
            "import-data",
            _csv_body(["pk", "rules"], [[role.pk, ""]]),
            "?action=update&task=false",
        )
        assert resp.data["code"] == 1000, resp.data
        assert not role.rules.exists()

    def test_import_update_sets_rules_and_invalidates_bundle_immediately(
        self, superuser, normal_user, menu_factory, field_tree
    ):
        _, fields = field_tree
        menu = menu_factory("list:Book", path="api/demo/book$", method="GET")
        own_grant = _grant("个人规则", [_own_rule()])
        all_grant = _grant("全部规则", [_all_rule()])
        role = UserRole.objects.create(name="权限束角色", code="bundle_role")
        role.menu.add(menu)
        role.rules.add(own_grant)
        fp = FieldPermission.objects.create(role=role, menu=menu)
        fp.field.add(fields["name"])
        fp.readonly_field.add(fields["name"])
        normal_user.roles.add(role)
        Book.objects.create(name="A", isbn="i1", author="a", admin=superuser, admin2=superuser)
        Book.objects.create(name="B", isbn="i2", author="b", admin=normal_user, admin2=normal_user)

        assert {book.name for book in get_filter_queryset(Book.objects.all(), normal_user)} == {"B"}
        assert get_user_readonly_fields_for_menus(normal_user, [menu.pk]) == {"demo.book": {"name"}}

        resp = _post_import(
            superuser,
            "import-data",
            _csv_body(
                ["pk", "rules", "fields", "readonly_fields"],
                [
                    [
                        role.pk,
                        json.dumps([f"全部规则({all_grant.pk})"]),
                        json.dumps({str(menu.pk): [str(fields["name"].pk), str(fields["isbn"].pk)]}),
                        json.dumps({str(menu.pk): [str(fields["isbn"].pk)]}),
                    ]
                ],
            ),
            "?action=update&task=false",
        )
        assert resp.data["code"] == 1000, resp.data
        assert list(role.rules.values_list("pk", flat=True)) == [all_grant.pk]
        assert {book.name for book in get_filter_queryset(Book.objects.all(), normal_user)} == {"A", "B"}
        assert get_user_readonly_fields_for_menus(normal_user, [menu.pk]) == {"demo.book": {"isbn"}}

    @pytest.mark.django_db(transaction=True)
    def test_import_invalid_rule_and_field_refs_are_readable_and_not_persisted(
        self, superuser, menu_factory, field_tree
    ):
        _, fields = field_tree
        menu = menu_factory("menu-invalid", menu_type=Menu.MenuChoices.MENU)
        role = UserRole.objects.create(name="校验失败角色", code="invalid_import_role")
        fp = FieldPermission.objects.create(role=role, menu=menu)
        fp.field.add(fields["name"])
        fp.readonly_field.add(fields["name"])

        bad_rule = json.dumps(["不存在(00000000-0000-0000-0000-000000000000)"])
        resp = _post_import(
            superuser,
            "import-data",
            _csv_body(["pk", "rules", "name"], [[role.pk, bad_rule, "不应写入"]]),
            "?action=update&task=false",
        )
        assert resp.status_code == 400, resp.data
        assert "rules" in str(resp.data)
        role.refresh_from_db()
        assert role.name == "校验失败角色"
        assert set(fp.field.values_list("pk", flat=True)) == {fields["name"].pk}

        body = _csv_body(
            ["name", "code", "rules", "fields"],
            [
                ["合法导入行", "valid_import_row", json.dumps([]), json.dumps({})],
                ["非法导入行", "invalid_import_row", "[bad(00000000-0000-0000-0000-000000000000)]", "{}"],
            ],
        )
        validate = _post_import(superuser, "import-validate", body, "?action=create")
        data = validate.data["data"]
        assert data["total"] == 2
        assert data["valid_count"] == 1
        assert data["invalid_count"] == 1
        assert data["errors"][0]["row"] == 2
        assert data["errors"][0]["field"] == "rules"
        assert not UserRole.objects.filter(code__in=["valid_import_row", "invalid_import_row"]).exists()

    def test_import_async_failed_row_does_not_persist_or_affect_valid_row(self, superuser, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("menu-async", menu_type=Menu.MenuChoices.MENU)
        good = UserRole.objects.create(name="异步合法角色", code="async_good")
        bad = UserRole.objects.create(name="异步非法角色", code="async_bad")
        fp = FieldPermission.objects.create(role=good, menu=menu)
        fp.field.add(fields["name"])

        body = _csv_body(
            ["pk", "fields", "readonly_fields"],
            [
                [
                    good.pk,
                    json.dumps({str(menu.pk): [str(fields["name"].pk), str(fields["isbn"].pk)]}),
                    json.dumps({str(menu.pk): [str(fields["isbn"].pk)]}),
                ],
                [
                    bad.pk,
                    json.dumps({str(menu.pk): ["00000000-0000-0000-0000-000000000000"]}),
                    json.dumps({}),
                ],
            ],
        )
        resp = _post_import(superuser, "import-async", body, "?action=update")
        assert resp.data["code"] == 1000, resp.data
        record = ImportRecord.objects.get(pk=resp.data["data"]["record_id"])
        record.refresh_from_db()
        assert record.status == record.Status.SUCCESS
        assert record.total == 2
        assert record.success_rows == 1
        assert record.failed_rows == 1
        assert record.error_report_id is not None

        fp.refresh_from_db()
        assert set(fp.field.values_list("pk", flat=True)) == {fields["name"].pk, fields["isbn"].pk}
        assert set(fp.readonly_field.values_list("pk", flat=True)) == {fields["isbn"].pk}
        assert not FieldPermission.objects.filter(role=bad).exists()
