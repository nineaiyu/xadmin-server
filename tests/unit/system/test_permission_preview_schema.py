# -*- coding: utf-8 -*-
"""权限预览端点 OpenAPI 响应 schema 守护。"""

import json

import pytest

from system.services.permission_preview.schemas import (
    dept_preview_schema,
    post_preview_schema,
    preview_trial_schema,
    role_preview_schema,
    user_preview_schema,
)

ENVELOPE_KEYS = {"code", "detail", "requestId", "timestamp"}
DECODED_GRANT_KEYS = {"pk", "name", "is_active", "mode_type", "menus", "menu_scoped", "rules", "rule_text"}
DECODED_RULE_KEYS = {
    "table",
    "table_label",
    "field",
    "field_label",
    "type",
    "type_text",
    "match",
    "match_text",
    "value",
    "value_text",
    "exclude",
}
FIELD_GROUP_KEYS = {"model", "model_label", "fields", "field_labels", "readonly_fields"}
ALL_BUILDERS = [
    user_preview_schema,
    preview_trial_schema,
    dept_preview_schema,
    role_preview_schema,
    post_preview_schema,
]


def _schema_of(builder):
    responses = builder()
    assert set(responses) == {200}
    schema = responses[200].response
    assert schema["type"] == "object"
    return schema


def _data_schema(builder):
    schema = _schema_of(builder)
    props = schema["properties"]
    assert ENVELOPE_KEYS <= set(props)
    data = props["data"]
    assert data["type"] == "object"
    return data


@pytest.mark.parametrize("builder", ALL_BUILDERS)
def test_builders_share_envelope_and_are_json_serializable(builder):
    schema = _schema_of(builder)
    assert ENVELOPE_KEYS <= set(schema["properties"])
    assert schema["properties"]["data"]["type"] == "object"
    json.dumps(schema, ensure_ascii=False)


def test_user_preview_schema_declares_all_sections():
    data = _data_schema(user_preview_schema)
    props = data["properties"]
    assert {
        "user",
        "menu_tree",
        "api_permissions",
        "data_permissions",
        "field_permissions",
        "field_permission_enabled",
        "trial_candidates",
        "summary",
    } <= set(props)

    user = props["user"]["properties"]
    assert {"pk", "username", "nickname", "is_active", "is_superuser", "dept", "roles"} <= set(user)
    assert user["dept"]["nullable"] is True
    role_item = user["roles"]["items"]["properties"]
    assert {"pk", "name", "code", "is_active"} == set(role_item)

    summary = props["summary"]["properties"]
    assert {"menu_count", "api_code_count", "data_permission_count", "field_permission_count"} == set(summary)

    menu_tree = props["menu_tree"]["items"]["properties"]
    assert {"pk", "name", "rank", "path", "menu_type", "parent", "title", "children", "count"} <= set(menu_tree)
    assert menu_tree["parent"]["nullable"] is True
    assert menu_tree["children"]["items"]["type"] == "object"
    assert "递归" in menu_tree["children"]["description"]

    assert {"menu_pk", "code", "method", "path", "title"} == set(props["api_permissions"]["items"]["properties"])
    assert {"label", "display", "has_rules"} == set(props["trial_candidates"]["items"]["properties"])


def test_user_preview_data_permissions_nested_shapes():
    data = _data_schema(user_preview_schema)
    data_permissions = data["properties"]["data_permissions"]["properties"]
    assert {
        "enabled",
        "superuser_bypass",
        "has_any_grant",
        "personal",
        "dept_chain",
        "role_grants",
        "semantic_note",
    } <= set(data_permissions)

    personal_item = data_permissions["personal"]["items"]["properties"]
    assert set(personal_item) == DECODED_GRANT_KEYS
    assert {"pk", "title"} == set(personal_item["menus"]["items"]["properties"])
    rule_item = personal_item["rules"]["items"]["properties"]
    assert set(rule_item) == DECODED_RULE_KEYS
    assert rule_item["exclude"]["type"] == "boolean"
    assert "任意" in rule_item["value"].get("description", "")

    dept_chain_item = data_permissions["dept_chain"]["items"]["properties"]
    assert {"dept", "relation", "is_active", "effective", "permissions"} == set(dept_chain_item)
    assert {"pk", "name"} == set(dept_chain_item["dept"]["properties"])
    assert set(dept_chain_item["permissions"]["items"]["properties"]) == DECODED_GRANT_KEYS

    role_grant_item = data_permissions["role_grants"]["items"]["properties"]
    assert {"role", "effective", "permissions"} == set(role_grant_item)
    assert {"pk", "name", "code"} == set(role_grant_item["role"]["properties"])
    assert role_grant_item["effective"]["type"] == "boolean"
    assert set(role_grant_item["permissions"]["items"]["properties"]) == DECODED_GRANT_KEYS


def test_user_preview_field_matrix_declares_readonly_fields():
    data = _data_schema(user_preview_schema)
    row = data["properties"]["field_permissions"]["items"]["properties"]
    assert {"menu", "role"} | FIELD_GROUP_KEYS == set(row)
    assert row["readonly_fields"]["type"] == "array"
    assert row["readonly_fields"]["items"]["type"] == "string"
    assert row["fields"]["items"]["type"] == "string"
    assert row["field_labels"]["items"]["type"] == "string"


def test_dept_preview_schema_declares_sections_and_nullables():
    data = _data_schema(dept_preview_schema)
    props = data["properties"]
    assert {
        "dept",
        "roles",
        "menu_tree",
        "data_permissions",
        "field_permissions",
        "field_permission_enabled",
        "users",
        "notes",
    } <= set(props)

    dept = props["dept"]["properties"]
    assert {"pk", "name", "code", "is_active", "rank", "parent", "leader", "child_count", "active_child_count"} <= set(
        dept
    )
    assert dept["parent"]["nullable"] is True
    assert dept["leader"]["nullable"] is True
    assert {"pk", "username", "nickname"} == set(dept["leader"]["properties"])
    assert {"pk", "name", "code", "is_active"} == set(props["roles"]["items"]["properties"])

    data_permissions = props["data_permissions"]["properties"]
    assert {"enabled", "has_any_grant", "rules"} == set(data_permissions)
    assert set(data_permissions["rules"]["items"]["properties"]) == DECODED_GRANT_KEYS

    field_permission_item = props["field_permissions"]["items"]["properties"]
    assert {"menu", "role", "models"} == set(field_permission_item)
    assert set(field_permission_item["models"]["items"]["properties"]) == FIELD_GROUP_KEYS
    assert "readonly_fields" in field_permission_item["models"]["items"]["properties"]

    users = props["users"]["properties"]
    assert {"total", "truncated", "sample_limit", "list"} == set(users)
    assert {"pk", "username", "nickname", "is_active"} == set(users["list"]["items"]["properties"])
    assert props["notes"]["items"]["type"] == "string"


def test_role_preview_schema_declares_sections():
    data = _data_schema(role_preview_schema)
    props = data["properties"]
    assert {"role", "menu_tree", "data_permissions", "field_permissions", "users"} == set(props)
    assert {"pk", "name", "code", "is_active"} == set(props["role"]["properties"])
    assert set(props["data_permissions"]["items"]["properties"]) == DECODED_GRANT_KEYS

    field_permission_item = props["field_permissions"]["items"]["properties"]
    assert {"menu", "models"} == set(field_permission_item)
    assert set(field_permission_item["models"]["items"]["properties"]) == FIELD_GROUP_KEYS

    user_item = props["users"]["properties"]["list"]["items"]["properties"]
    assert {"pk", "username", "nickname", "dept", "is_active"} == set(user_item)
    assert user_item["dept"]["nullable"] is True


def test_post_preview_schema_declares_sections():
    data = _data_schema(post_preview_schema)
    props = data["properties"]
    assert {"post", "users", "notes"} == set(props)
    post = props["post"]["properties"]
    assert {"pk", "name", "code", "rank", "is_active", "description", "dept"} == set(post)
    assert post["dept"]["nullable"] is True
    user_item = props["users"]["properties"]["list"]["items"]["properties"]
    assert {"pk", "username", "nickname", "dept", "is_active"} == set(user_item)
    assert user_item["dept"]["nullable"] is True
    assert props["notes"]["items"]["type"] == "string"


def test_preview_trial_schema_unions_data_and_field_scopes():
    data = _data_schema(preview_trial_schema)
    props = data["properties"]
    assert "required" not in data
    assert {
        "scope",
        "menu",
        "draft_applied",
        "note",
        "model",
        "scope_mode",
        "count",
        "sql",
        "sample",
        "sample_limit",
        "grants",
        "elapsed_ms",
        "is_superuser",
        "data_enabled",
        "enabled",
        "superuser_bypass",
        "models",
    } <= set(props)
    assert props["scope"]["type"] == "string"
    assert props["note"]["nullable"] is True

    menu_branches = props["menu"]["oneOf"]
    assert len(menu_branches) == 2
    assert menu_branches[0]["type"] == "string"
    assert menu_branches[0]["nullable"] is True
    assert {"pk", "title"} == set(menu_branches[1]["properties"])

    assert {"pk", "label"} == set(props["sample"]["items"]["properties"])
    grant_item = props["grants"]["items"]["properties"]
    assert {"source", "name", "dept_name", "applied", "selected", "kind"} == set(grant_item)
    assert grant_item["dept_name"]["nullable"] is True

    model_item = props["models"]["items"]["properties"]
    assert {
        "model",
        "model_label",
        "configured",
        "fields",
        "field_labels",
        "readonly_fields",
        "draft_fields",
        "total_fields",
        "total_field_labels",
    } == set(model_item)
    assert model_item["readonly_fields"]["type"] == "array"
    assert model_item["readonly_fields"]["items"]["type"] == "string"
