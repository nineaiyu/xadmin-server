# -*- coding: utf-8 -*-
"""SCIM 用户写入：开通 / 替换 / PATCH / 停用 / 审计。

约束沿用门面文档：
- **用户名策略与后台一致**：唯一性按 `UserInfo.all_objects`（含回收站占用）校验；
- **凭据不下发**：payload 无 password 时置不可用密码（登录走 OAuth2/OIDC 联邦）；
- **停用即失效**：active=false / DELETE 复用 `force_logout_user`（令牌失效时间戳 +
  refresh 拉黑 + WS 踢线 + 会话置离线），与在线用户管理同一套链路；
- **治理面护栏（fail-closed）**：内置角色与超管账号不接受 SCIM 写操作；
- **审计**：写操作落 OperationLog（auth_type=scim，changes 记字段级 diff，
  绝不落 password 原文）。

依赖单向：本模块只消费 ``identity.scim.scim_protocol``，门面再导出本模块的名字。
"""

import json
from typing import Any

from django.utils.translation import gettext_lazy as _

from common.utils import get_logger
from identity.scim.errors import ScimApiError
from identity.scim.guards import ensure_user_writable
from identity.scim.scim_protocol import _ensure_contact_unique, _first_value, _parse_scim_bool

logger = get_logger(__name__)


# ---------------------------------------------------------------- Users


def _resolve_username(payload: dict[str, Any]) -> str:
    username = str(payload.get("userName") or "").strip()
    if not username:
        email = _first_value(payload.get("emails"))
        username = email.split("@")[0] if email else ""
    if not username:
        raise ScimApiError(400, str(_("userName is required")), scim_type="invalidValue")
    return username[:150]


def _display_name(payload: dict[str, Any], fallback: str) -> str:
    name = payload.get("displayName")
    if not name and isinstance(payload.get("name"), dict):
        name = payload["name"].get("formatted")
    return str(name or fallback).strip()[:150]


def _apply_payload(user: Any, payload: dict[str, Any], *, creating: bool) -> list[Any]:
    """把 SCIM payload 写入用户对象（不 save），返回变更字段列表。"""
    from identity.models import UserInfo

    changed = []
    username = str(payload.get("userName") or "").strip()
    if username and username != user.username:
        if UserInfo.all_objects.filter(username=username).exclude(pk=user.pk).exists():
            raise ScimApiError(409, str(_("userName already exists")), scim_type="uniqueness")
        user.username = username[:150]
        changed.append("username")

    if creating or "displayName" in payload or isinstance(payload.get("name"), dict):
        display = _display_name(payload, user.nickname or user.username)
        if display != (user.nickname or ""):
            user.nickname = display
            changed.append("nickname")

    if creating or "emails" in payload:
        if payload.get("emails") is not None and not isinstance(payload.get("emails"), list):
            raise ScimApiError(400, str(_("emails must be a list")), scim_type="invalidValue")
        email = _first_value(payload.get("emails"))
        if email != (user.email or ""):
            _ensure_contact_unique(user, "email", email[:254])
            user.email = email[:254]
            changed.append("email")

    if creating or "phoneNumbers" in payload:
        if payload.get("phoneNumbers") is not None and not isinstance(payload.get("phoneNumbers"), list):
            raise ScimApiError(400, str(_("phoneNumbers must be a list")), scim_type="invalidValue")
        phone = _first_value(payload.get("phoneNumbers"))
        if phone != (user.phone or ""):
            _ensure_contact_unique(user, "phone", phone[:16])
            user.phone = phone[:16]
            changed.append("phone")

    if "active" in payload:
        active = _parse_scim_bool(payload.get("active"))
        if active != bool(user.is_active):
            user.is_active = active
            changed.append("is_active")
    return changed


def create_user(payload: dict[str, Any]) -> Any:
    """创建用户：无 password 时置不可用密码（只能经身份联邦登录）。"""
    from common.core.config import SysConfig
    from identity.models import UserInfo, UserRole

    username = _resolve_username(payload)
    if UserInfo.all_objects.filter(username=username).exists():
        raise ScimApiError(409, str(_("userName already exists")), scim_type="uniqueness")

    user = UserInfo(username=username, is_active=True)
    _apply_payload(user, payload, creating=True)
    # 新建账号必然没有目录绑定（绑定只能挂在已存在的用户上），故口令无需让位 LDAP；
    # 对未保存实例做关系过滤会抛 ValueError（Django 禁止未保存实例进相关过滤），
    # 表现为带 password 的建号请求 500
    password = payload.get("password")
    if password:
        # 与本地建号同口径：IdP 传入的口令同样受强度规则与泄露库约束。
        from settings.services import check_leak_password, check_password_rules

        plain = str(password)
        if not check_password_rules(plain):
            raise ScimApiError(400, str(_("Password does not match security rules")), scim_type="invalidValue")
        if check_leak_password(plain):
            raise ScimApiError(
                400, str(_("Password has been leaked, please change to another one")), scim_type="invalidValue"
            )
        user.set_password(plain)
    else:
        user.set_unusable_password()
    user.save()
    if password:
        # 与建号链路统一：留存首条密码历史，防止立即改回初始密码
        from settings.utils.password import record_password_hash

        record_password_hash(user, user.password)

    role_code = str(SysConfig.SCIM_DEFAULT_ROLE_CODE or "").strip()
    if role_code:
        role = UserRole.objects.filter(code=role_code, is_active=True).first()
        if role:
            user.roles.add(role)
        else:
            logger.warning("SCIM default role not found: %s", role_code)
    return user


def update_user(user: Any, payload: dict[str, Any]) -> list[Any]:
    """PUT：整体替换（未提供字段按 SCIM 语义置空/默认；username 不可空）。"""
    from identity.models import UserInfo

    ensure_user_writable(user)
    if "userName" not in payload:
        raise ScimApiError(400, str(_("userName is required")), scim_type="invalidValue")
    username = str(payload.get("userName") or "").strip()
    if not username:
        raise ScimApiError(400, str(_("userName is required")), scim_type="invalidValue")
    if UserInfo.all_objects.filter(username=username).exclude(pk=user.pk).exists():
        raise ScimApiError(409, str(_("userName already exists")), scim_type="uniqueness")

    user.username = username[:150]
    user.nickname = _display_name(payload, username)
    # 多值属性必须是数组：字符串形态会让 _first_value 返回空串，把邮箱/手机静默清空
    if payload.get("emails") is not None and not isinstance(payload.get("emails"), list):
        raise ScimApiError(400, str(_("emails must be a list")), scim_type="invalidValue")
    if payload.get("phoneNumbers") is not None and not isinstance(payload.get("phoneNumbers"), list):
        raise ScimApiError(400, str(_("phoneNumbers must be a list")), scim_type="invalidValue")
    email = _first_value(payload.get("emails"))[:254]
    phone = _first_value(payload.get("phoneNumbers"))[:16]
    _ensure_contact_unique(user, "email", email)
    _ensure_contact_unique(user, "phone", phone)
    user.email = email
    user.phone = phone
    # 严格布尔解析：字符串 "false" 不能被当成启用（PUT 与建号/PATCH 同口径）
    user.is_active = _parse_scim_bool(payload["active"]) if "active" in payload else True
    user.save()
    return ["username", "nickname", "email", "phone", "is_active"]


def patch_user(user: Any, operations: list[Any]) -> list[Any]:
    """PATCH：支持 replace/add active/displayName/name.formatted/emails/phoneNumbers/userName。

    remove 操作按"置空"处理（SCIM 的 remove 语义为删除属性）。
    """
    from identity.models import UserInfo

    ensure_user_writable(user)
    changed: list[Any] = []
    for operation in operations or []:
        if not isinstance(operation, dict):
            raise ScimApiError(400, str(_("Invalid patch operation")), scim_type="invalidValue")
        op = str(operation.get("op") or "").lower()
        path = str(operation.get("path") or "").strip()
        value = operation.get("value")
        if op not in ("add", "replace", "remove"):
            raise ScimApiError(400, str(_("Unsupported patch op: {}").format(op)), scim_type="invalidSyntax")
        if op == "remove":
            value = "" if path in ("displayName", "name.formatted") else None
        # 无 path 的 value 为属性包（RFC 7644 §3.5.2）
        if not path and isinstance(value, dict):
            for key, item in value.items():
                changed += _apply_patch_path(user, key, item)
            continue
        changed += _apply_patch_path(user, path, value)

    if "username" in changed:
        if not user.username or UserInfo.all_objects.filter(username=user.username).exclude(pk=user.pk).exists():
            raise ScimApiError(409, str(_("userName already exists")), scim_type="uniqueness")
    user.save()
    return sorted(set(changed))


def _apply_patch_path(user: Any, path: str, value: Any) -> list[Any]:
    if path in ("active", "urn:ietf:params:scim:schemas:core:2.0:User:active"):
        user.is_active = _parse_scim_bool(value)
        return ["is_active"]
    if path in ("displayName", "name.formatted", "name"):
        if isinstance(value, dict):
            value = value.get("formatted") or value.get("displayName")
        user.nickname = str(value or "")[:150]
        return ["nickname"]
    if path == "userName":
        user.username = str(value or "").strip()[:150] or user.username
        return ["username"]
    if path == "emails":
        email = _first_value(value if isinstance(value, list) else [value])[:254]
        _ensure_contact_unique(user, "email", email)
        user.email = email
        return ["email"]
    if path == "phoneNumbers":
        phone = _first_value(value if isinstance(value, list) else [value])[:16]
        _ensure_contact_unique(user, "phone", phone)
        user.phone = phone
        return ["phone"]
    logger.info("SCIM patch: unsupported path ignored: %s", path)
    return []


def deactivate_user(user: Any, operator: str = "scim") -> int:
    """停用用户并踢掉全部会话（与在线用户强制下线同一链路）。"""
    from identity.utils.session import force_logout_user

    ensure_user_writable(user)
    if user.is_active:
        user.is_active = False
        user.save(update_fields=["is_active", "updated_time"])
    typed_value: int = force_logout_user(user.pk, operator=operator)
    return typed_value


# ---------------------------------------------------------------- 审计


def write_audit(
    request: Any, *, action: str, object_pk: str = "", changes: dict[str, Any] | None = None, status_code: int = 1000
) -> None:
    """SCIM 操作审计：落 OperationLog（auth_type=scim），changes 记字段级 diff。

    刻意不记录请求体（可能含 password / 敏感属性）；审计失败不影响业务响应。
    """
    from audit.services import OperationLog
    from common.utils.request import get_request_ip

    try:
        OperationLog.objects.create(
            module=f"SCIM:{action}",
            path=(request.path or "")[:400],
            method=(request.method or "")[:8],
            object_pk=str(object_pk or "")[:64],
            ipaddress=get_request_ip(request),
            status_code=status_code,
            response_code=status_code,
            auth_type=OperationLog.AuthType.SCIM,
            changes=json.dumps(changes, ensure_ascii=False, default=str)[:4096] if changes else None,
        )
    except Exception:  # noqa: BLE001 审计链路故障不影响同步结果
        logger.warning("write scim audit failed", exc_info=True)
