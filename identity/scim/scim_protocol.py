# -*- coding: utf-8 -*-
"""SCIM 协议面：资源投影 / 响应文档 / filter 与分页解析。

承载 User / Group 资源序列化、ListResponse 与 Error 文档、`attr eq "value"` 过滤解析、
分页参数规范化、联系方式唯一性预检，以及 RFC 7643/7644 协议常量。

对外的既有导入面（identity.scim.resources）经该门面再导出保持不变。
"""

import re
from datetime import UTC
from typing import Any

from django.utils.translation import gettext_lazy as _

from identity.scim.errors import ScimApiError

#: SCIM 协议常量（RFC 7643/7644）
SCHEMA_USER = "urn:ietf:params:scim:schemas:core:2.0:User"
SCHEMA_GROUP = "urn:ietf:params:scim:schemas:core:2.0:Group"
SCHEMA_LIST = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
SCHEMA_ERROR = "urn:ietf:params:scim:api:messages:2.0:Error"
SCHEMA_PATCH = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
SCHEMA_SERVICE_PROVIDER = "urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"
SCHEMA_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:Schema"
SCHEMA_RESOURCE_TYPE = "urn:ietf:params:scim:schemas:core:2.0:ResourceType"

LIST_COUNT_DEFAULT = 100
LIST_COUNT_MAX = 500


def _iso(value: Any) -> str:
    """SCIM 时间格式：UTC ISO8601，秒级 + Z（Django 默认 isoformat 的 +00:00 不兼容部分 IdP）。"""

    if not value:
        return ""
    typed_value: str = value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return typed_value


def _meta(resource_type: str, obj: Any, path: str) -> dict[str, Any]:
    return {
        "resourceType": resource_type,
        "created": _iso(getattr(obj, "created_time", None)),
        "lastModified": _iso(getattr(obj, "updated_time", None)),
        "location": f"{path}/{obj.pk}",
    }


def _first_value(values: Any, key: Any = "value") -> Any:
    if isinstance(values, list):
        for item in values:
            if isinstance(item, dict) and item.get(key):
                return str(item[key]).strip()
    return ""


def _parse_scim_bool(value: Any, field: str = "active") -> bool:
    """SCIM 布尔严格解析：只接受 JSON 布尔，字符串 "false" 不再被 bool() 当成 True。"""
    if isinstance(value, bool):
        return value
    raise ScimApiError(400, str(_("Invalid boolean value: {}").format(field)), scim_type="invalidValue")


def _ensure_contact_unique(user: Any, field: str, value: str) -> None:
    """email/phone 是登录标识：重复值在库层被部分唯一索引拒绝，这里先给 SCIM 可读的 409。"""
    if not value:
        return
    from identity.models import UserInfo

    queryset = UserInfo.objects.filter(**{field: value})
    if user.pk:
        queryset = queryset.exclude(pk=user.pk)
    if queryset.exists():
        raise ScimApiError(409, str(_("%(field)s already exists") % {"field": field}), scim_type="uniqueness")


def user_resource(user: Any, base_path: str = "/api/scim/v2/Users") -> dict[str, Any]:
    """User 资源序列化（只读投影：不含密码等敏感字段）。"""
    display = user.nickname or user.username
    payload = {
        "schemas": [SCHEMA_USER],
        "id": str(user.pk),
        "userName": user.username,
        "name": {"formatted": display},
        "displayName": display,
        "active": bool(user.is_active),
        "emails": [{"value": user.email, "primary": True}] if user.email else [],
        "phoneNumbers": [{"value": user.phone, "primary": True}] if user.phone else [],
        "meta": _meta("User", user, base_path),
    }
    # 遍历关系而非 values_list：列表页已 prefetch roles，逐行走 values_list 会击穿预取（N+1）
    roles = [role.code for role in user.roles.all()]
    if roles:
        payload["groups"] = [{"value": code, "display": code} for code in roles]
    return payload


def group_resource(
    role: Any, base_path: str = "/api/scim/v2/Groups", members: list[Any] | None = None
) -> dict[str, Any]:
    """Group 资源序列化：成员 = 拥有该角色的用户。

    ``members`` 由列表页批量预取后传入；未传入（单查）时按本次角色查库。
    """
    if members is None:
        from identity.models import UserInfo

        members = list(UserInfo.objects.filter(roles=role, is_active=True).order_by("pk"))
    payload = {
        "schemas": [SCHEMA_GROUP],
        "id": str(role.pk),
        "displayName": role.name,
        "externalId": role.code,
        "members": [
            {"value": str(user.pk), "display": user.username, "$ref": f"/api/scim/v2/Users/{user.pk}"}
            for user in members
        ],
        "meta": _meta("Group", role, base_path),
    }
    return payload


def list_response(resources: list[Any], total: int, start_index: int) -> dict[str, Any]:
    return {
        "schemas": [SCHEMA_LIST],
        "totalResults": total,
        "startIndex": start_index,
        "itemsPerPage": len(resources),
        "Resources": resources,
    }


def error_response(status: int, detail: str, scim_type: str = "") -> dict[str, Any]:
    payload = {"schemas": [SCHEMA_ERROR], "detail": detail, "status": str(status)}
    if scim_type:
        payload["scimType"] = scim_type
    return payload


def parse_filter(filter_value: str) -> tuple[str, str]:
    """解析 `attr eq "value"`（RFC 7644 子集）；不支持的操作符 / 属性返回 400。"""
    if not filter_value:
        return "", ""
    match = re.match(r'^\s*([A-Za-z]+)\s+eq\s+"(.*)"\s*$', filter_value)
    if not match:
        raise ScimApiError(400, str(_("Unsupported filter expression")), scim_type="invalidFilter")
    attribute, value = match.group(1), match.group(2)
    if attribute not in ("userName", "externalId", "displayName", "id"):
        raise ScimApiError(400, str(_("Unsupported filter attribute")), scim_type="invalidFilter")
    return attribute, value


def parse_paging(query_params: Any) -> tuple[int, int]:
    try:
        start_index = int(query_params.get("startIndex") or 1)
        count = int(query_params.get("count") if query_params.get("count") is not None else LIST_COUNT_DEFAULT)
    except (TypeError, ValueError):
        raise ScimApiError(400, str(_("Invalid pagination parameters")), scim_type="invalidValue") from None
    start_index = max(start_index, 1)
    count = min(max(count, 0), LIST_COUNT_MAX)
    return start_index, count
