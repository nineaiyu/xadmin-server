# -*- coding: utf-8 -*-
"""SCIM 资源映射与读写（RFC 7644 子集：Users / Groups 核心操作）。

设计约束：
- **用户名策略与后台一致**：唯一性按 `UserInfo.all_objects`（含回收站占用）校验，
  避免"后台改不了的名字被 SCIM 建出来"；
- **凭据不下发**：payload 无 password 时置不可用密码（登录走 OAuth2/OIDC 联邦）；
- **停用即失效**：active=false / DELETE 复用 `force_logout_user`（令牌失效时间戳 +
  refresh 拉黑 + WS 踢线 + 会话置离线），与在线用户管理同一套链路；
- **治理面护栏（fail-closed）**：内置角色（builtin / 内置 code）与超管账号不接受
  SCIM 写操作——单一全局 SCIM_TOKEN 泄露或 IdP 误操作不得摧毁治理配置与超管账号；
- **组 → 角色**：Group 映射 `UserRole`（displayName → name，externalId → code，
  缺省 code 由 displayName 规范化生成），成员即 `UserInfo.roles` 关系；
- **审计**：所有写操作落 OperationLog（auth_type=scim，changes 记字段级 diff，
  绝不落 password 原文）。

模块布局（行数门禁）：资源表示与协议细节在 ``scim_protocol``，用户写入与审计在
``scim_user_ops``，Groups 读写在 ``resources_group``；本模块只做再导出，既有导入面
（``identity.scim.resources``）保持不变。依赖单向：``scim_user_ops`` → ``scim_protocol``。
"""

from identity.scim.errors import ScimApiError
from identity.scim.resources_group import (
    _group_code,
    _remove_group_members,
    _resolve_member,
    _sync_group_members,
    create_group,
    delete_group,
    patch_group,
    update_group,
)
from identity.scim.scim_protocol import (
    LIST_COUNT_DEFAULT,
    LIST_COUNT_MAX,
    SCHEMA_ERROR,
    SCHEMA_GROUP,
    SCHEMA_LIST,
    SCHEMA_PATCH,
    SCHEMA_RESOURCE_TYPE,
    SCHEMA_SCHEMA,
    SCHEMA_SERVICE_PROVIDER,
    SCHEMA_USER,
    _ensure_contact_unique,
    _first_value,
    _iso,
    _meta,
    _parse_scim_bool,
    error_response,
    group_resource,
    list_response,
    parse_filter,
    parse_paging,
    user_resource,
)
from identity.scim.scim_user_ops import (
    _apply_patch_path,
    _apply_payload,
    _display_name,
    _resolve_username,
    create_user,
    deactivate_user,
    patch_user,
    update_user,
    write_audit,
)

__all__ = [
    "LIST_COUNT_DEFAULT",
    "LIST_COUNT_MAX",
    "SCHEMA_ERROR",
    "SCHEMA_GROUP",
    "SCHEMA_LIST",
    "SCHEMA_PATCH",
    "SCHEMA_RESOURCE_TYPE",
    "SCHEMA_SCHEMA",
    "SCHEMA_SERVICE_PROVIDER",
    "SCHEMA_USER",
    "ScimApiError",
    "_apply_patch_path",
    "_apply_payload",
    "_display_name",
    "_ensure_contact_unique",
    "_first_value",
    "_group_code",
    "_iso",
    "_meta",
    "_parse_scim_bool",
    "_remove_group_members",
    "_resolve_member",
    "_resolve_username",
    "_sync_group_members",
    "create_group",
    "create_user",
    "deactivate_user",
    "delete_group",
    "error_response",
    "group_resource",
    "list_response",
    "parse_filter",
    "parse_paging",
    "patch_group",
    "patch_user",
    "update_group",
    "update_user",
    "user_resource",
    "write_audit",
]
