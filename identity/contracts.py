#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""身份域对外契约门面（``identity.contracts``）。

ai 等业务域此前直读 ``identity.models``（用户/角色的自由文本解析、按主键取展示值、
审计行用户名映射），经此收敛成显式契约面：调用方只见稳定入口，身份域内部演进
（如更换自定义用户模型）不再需要逐 app 排查引用。

契约分组：

- 用户解析：``resolve_user``（用户名/昵称/主键宽容三段式）、``get_user``（主键）；
- 角色解析：``resolve_role``（uuid/名称）、``get_role``（主键）；
- 批量映射：``username_map``（主键 → 用户名，审计/观测面板行定位用）。
"""

from typing import TYPE_CHECKING, Any

__all__ = [
    "ApiApplication",  # noqa: F822
    "ApiApplicationGrant",  # noqa: F822
    "DeptInfo",  # noqa: F822
    "DeptManagerAssignment",  # noqa: F822
    "FLAVOR_PRESETS",  # noqa: F822
    "FLAVOR_REQUIRED_KEYS",  # noqa: F822
    "OAuthError",  # noqa: F822
    "OAuthRefreshToken",  # noqa: F822
    "PersonalAccessToken",  # noqa: F822
    "Post",  # noqa: F822
    "REQUIRED_KEYS",  # noqa: F822
    "UserInfo",  # noqa: F822
    "UserRole",  # noqa: F822
    "action_of_code",  # noqa: F822
    "apply_grant_fields",  # noqa: F822
    "apply_grant_row_scope",  # noqa: F822
    "build_login_capabilities",  # noqa: F822
    "clean_expired_sessions",  # noqa: F822
    "clean_ip_allowlist",  # noqa: F822
    "clean_scope_entries",  # noqa: F822
    "disable_expired_accounts",  # noqa: F822
    "discovery_metadata",  # noqa: F822
    "expire_stale_sessions",  # noqa: F822
    "grant_options_for_user",  # noqa: F822
    "force_logout_user",  # noqa: F822
    "get_active_superuser_queryset",  # noqa: F822
    "get_active_user_pk_by_username",  # noqa: F822
    "get_providers",  # noqa: F822
    "get_role",
    "get_superusers",  # noqa: F822
    "get_user",
    "get_users_by_perms",  # noqa: F822
    "get_users_by_pks",  # noqa: F822
    "get_users_by_role_codes",  # noqa: F822
    "invalid_user_cache_signal",  # noqa: F822
    "invalidate_menu_user_caches",  # noqa: F822
    "invalidate_role_user_caches",  # noqa: F822
    "login_success",  # noqa: F822
    "mask_providers",  # noqa: F822
    "notify_expiring_accounts",  # noqa: F822
    "probe_authorize_endpoint",  # noqa: F822
    "publish_api_quota_warning",  # noqa: F822
    "register_user_session",  # noqa: F822
    "resolve_role",
    "resolve_user",
    "rp_id_and_origin",  # noqa: F822
    "scan_account_risks",  # noqa: F822
    "scope_display_value",  # noqa: F822
    "scope_entry",  # noqa: F822
    "scope_options_for_user",  # noqa: F822
    "search_user_options",  # noqa: F822
    "serialize_user_info",  # noqa: F822
    "username_map",
    "validate_grant_payload",  # noqa: F822
    "validate_providers",  # noqa: F822
    "verify_assertion",  # noqa: F822
    "websocket_session_logout",  # noqa: F822
]

# 惰性再导出表：契约名 -> 提供方模块（身份服务面与身份工具面）
_LAZY_EXPORTS = {
    "ApiApplication": "identity.models.token",
    "ApiApplicationGrant": "identity.models.token",
    "DeptInfo": "identity.models",
    "DeptManagerAssignment": "identity.models",
    "OAuthRefreshToken": "identity.models.token",
    "PersonalAccessToken": "identity.models.token",
    "Post": "identity.models",
    "UserInfo": "identity.models",
    "UserRole": "identity.models",
    "action_of_code": "identity.utils.api_grant_catalog",
    "apply_grant_fields": "identity.services",
    "apply_grant_row_scope": "identity.services",
    "publish_api_quota_warning": "identity.services",
    "build_login_capabilities": "identity.services.auth_capabilities",
    "clean_ip_allowlist": "identity.utils.ip_allowlist",
    "clean_scope_entries": "identity.serializers.token",
    "grant_options_for_user": "identity.utils.api_grant_catalog",
    "scope_display_value": "identity.utils.pat_scope",
    "scope_entry": "identity.utils.pat_scope",
    "scope_options_for_user": "identity.utils.pat_scope",
    "validate_grant_payload": "identity.utils.api_grant_catalog",
    "get_active_superuser_queryset": "identity.services",
    "get_active_user_pk_by_username": "identity.services",
    "get_superusers": "identity.services",
    "get_users_by_perms": "identity.services",
    "get_users_by_pks": "identity.services",
    "get_users_by_role_codes": "identity.services.roles",
    "invalid_user_cache_signal": "identity.signal",
    "invalidate_menu_user_caches": "identity.signal_handler",
    "invalidate_role_user_caches": "identity.signal_handler",
    "login_success": "identity.services.auth_login",
    "register_user_session": "identity.services",
    "serialize_user_info": "identity.services",
    "websocket_session_logout": "identity.services",
    "FLAVOR_PRESETS": "identity.utils.oauth_flavors",
    "FLAVOR_REQUIRED_KEYS": "identity.utils.oauth_flavors",
    "OAuthError": "identity.utils.oauth",
    "REQUIRED_KEYS": "identity.utils.oauth",
    "get_providers": "identity.utils.oauth",
    "mask_providers": "identity.utils.oauth",
    "probe_authorize_endpoint": "identity.utils.oauth",
    "validate_providers": "identity.utils.oauth",
    "clean_expired_sessions": "identity.utils.session",
    "expire_stale_sessions": "identity.utils.session",
    "force_logout_user": "identity.utils.session",
    "disable_expired_accounts": "identity.utils.account_expiry",
    "notify_expiring_accounts": "identity.utils.account_expiry",
    "discovery_metadata": "identity.utils.oidc",
    "rp_id_and_origin": "identity.utils.webauthn",
    "verify_assertion": "identity.utils.webauthn",
    "scan_account_risks": "identity.utils.account_risk",
    "search_user_options": "identity.utils.user_options",
}


if TYPE_CHECKING:
    # 静态类型面显式声明（运行期仍走 PEP 562 惰性解析，避免跨 app 循环导入）
    from identity.models import DeptInfo as DeptInfo  # noqa: F401
    from identity.models import DeptManagerAssignment as DeptManagerAssignment  # noqa: F401
    from identity.models import Post as Post  # noqa: F401
    from identity.models import UserInfo as UserInfo  # noqa: F401
    from identity.models import UserRole as UserRole  # noqa: F401
    from identity.models.token import ApiApplication as ApiApplication  # noqa: F401
    from identity.models.token import ApiApplicationGrant as ApiApplicationGrant  # noqa: F401
    from identity.models.token import OAuthRefreshToken as OAuthRefreshToken  # noqa: F401
    from identity.models.token import PersonalAccessToken as PersonalAccessToken  # noqa: F401
    from identity.serializers.token import clean_scope_entries as clean_scope_entries  # noqa: F401
    from identity.services import apply_grant_fields as apply_grant_fields  # noqa: F401
    from identity.services import apply_grant_row_scope as apply_grant_row_scope  # noqa: F401
    from identity.services import get_active_superuser_queryset as get_active_superuser_queryset  # noqa: F401
    from identity.services import get_active_user_pk_by_username as get_active_user_pk_by_username  # noqa: F401
    from identity.services import get_superusers as get_superusers  # noqa: F401
    from identity.services import get_users_by_perms as get_users_by_perms  # noqa: F401
    from identity.services import get_users_by_pks as get_users_by_pks  # noqa: F401
    from identity.services import publish_api_quota_warning as publish_api_quota_warning  # noqa: F401
    from identity.services import register_user_session as register_user_session  # noqa: F401
    from identity.services import serialize_user_info as serialize_user_info  # noqa: F401
    from identity.services import websocket_session_logout as websocket_session_logout  # noqa: F401
    from identity.services.auth_capabilities import build_login_capabilities as build_login_capabilities  # noqa: F401
    from identity.services.auth_login import login_success as login_success  # noqa: F401
    from identity.services.roles import get_users_by_role_codes as get_users_by_role_codes  # noqa: F401
    from identity.signal import invalid_user_cache_signal as invalid_user_cache_signal  # noqa: F401
    from identity.signal_handler import invalidate_menu_user_caches as invalidate_menu_user_caches  # noqa: F401
    from identity.signal_handler import invalidate_role_user_caches as invalidate_role_user_caches  # noqa: F401
    from identity.utils.account_expiry import disable_expired_accounts as disable_expired_accounts  # noqa: F401
    from identity.utils.account_expiry import notify_expiring_accounts as notify_expiring_accounts  # noqa: F401
    from identity.utils.account_risk import scan_account_risks as scan_account_risks  # noqa: F401
    from identity.utils.api_grant_catalog import action_of_code as action_of_code  # noqa: F401
    from identity.utils.api_grant_catalog import grant_options_for_user as grant_options_for_user  # noqa: F401
    from identity.utils.api_grant_catalog import validate_grant_payload as validate_grant_payload  # noqa: F401
    from identity.utils.ip_allowlist import clean_ip_allowlist as clean_ip_allowlist  # noqa: F401
    from identity.utils.oauth import REQUIRED_KEYS as REQUIRED_KEYS  # noqa: F401
    from identity.utils.oauth import OAuthError as OAuthError  # noqa: F401
    from identity.utils.oauth import get_providers as get_providers  # noqa: F401
    from identity.utils.oauth import mask_providers as mask_providers  # noqa: F401
    from identity.utils.oauth import probe_authorize_endpoint as probe_authorize_endpoint  # noqa: F401
    from identity.utils.oauth import validate_providers as validate_providers  # noqa: F401
    from identity.utils.oauth_flavors import FLAVOR_PRESETS as FLAVOR_PRESETS  # noqa: F401
    from identity.utils.oauth_flavors import FLAVOR_REQUIRED_KEYS as FLAVOR_REQUIRED_KEYS  # noqa: F401
    from identity.utils.oidc import discovery_metadata as discovery_metadata  # noqa: F401
    from identity.utils.pat_scope import scope_display_value as scope_display_value  # noqa: F401
    from identity.utils.pat_scope import scope_entry as scope_entry  # noqa: F401
    from identity.utils.pat_scope import scope_options_for_user as scope_options_for_user  # noqa: F401
    from identity.utils.session import clean_expired_sessions as clean_expired_sessions  # noqa: F401
    from identity.utils.session import expire_stale_sessions as expire_stale_sessions  # noqa: F401
    from identity.utils.session import force_logout_user as force_logout_user  # noqa: F401
    from identity.utils.user_options import search_user_options as search_user_options  # noqa: F401
    from identity.utils.webauthn import rp_id_and_origin as rp_id_and_origin  # noqa: F401
    from identity.utils.webauthn import verify_assertion as verify_assertion  # noqa: F401


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is not None:
        from importlib import import_module

        return getattr(import_module(module_path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


def resolve_user(text: Any) -> Any | None:
    """自由文本 → 用户对象（用户名 → 昵称 → 主键三段式），解析不到返回 None。

    消费方（如 AI 动作参数）自行决定错误文案；非法主键形态静默跳过。
    """
    from django.core.exceptions import ValidationError as DjangoValidationError

    from identity.models import UserInfo

    value = str(text or "").strip()
    if not value:
        return None
    user = UserInfo.objects.filter(username=value).first() or UserInfo.objects.filter(nickname=value).first()
    if user is None:
        try:
            user = UserInfo.objects.filter(pk=value).first()
        except (DjangoValidationError, ValueError, TypeError):
            user = None
    return user


def get_user(pk: Any) -> Any | None:
    """主键 → 用户对象；非法形态 / 不存在返回 None（展示场景不抛错）。"""
    from django.core.exceptions import ValidationError as DjangoValidationError

    from identity.models import UserInfo

    try:
        return UserInfo.objects.filter(pk=pk).first()
    except (DjangoValidationError, ValueError, TypeError):
        return None


def resolve_role(text: Any) -> Any | None:
    """自由文本 → 角色对象（uuid 形态优先，回落角色名），解析不到返回 None。"""
    import re

    from identity.models import UserRole

    value = str(text or "").strip()
    if not value:
        return None
    role = None
    if re.fullmatch(r"[0-9a-fA-F-]{32,36}", value):
        role = UserRole.objects.filter(pk=value).first()
    if role is None:
        role = UserRole.objects.filter(name=value).first()
    return role


def get_role(pk: Any) -> Any | None:
    """主键 → 角色对象；非法形态 / 不存在返回 None。"""
    from django.core.exceptions import ValidationError as DjangoValidationError

    from identity.models import UserRole

    try:
        return UserRole.objects.filter(pk=pk).first()
    except (DjangoValidationError, ValueError, TypeError):
        return None


def username_map(pks: Any) -> dict[str, str]:
    """用户主键列表 → {pk: username} 映射（观测面板把审计行 object_pk 定位到人）。"""
    from identity.models import UserInfo

    rows = UserInfo.objects.filter(pk__in=[pk for pk in pks if pk]).values_list("pk", "username")
    return {str(pk): str(username) for pk, username in rows}
