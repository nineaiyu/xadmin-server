#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""PAT 作用域（scope）解析与校验。

自 ``common.core.permission`` 按职责拆出（该模块保留同名再导出，导入路径与对象身份
不变）。``IsAuthenticated`` 在认证成功后统一调用 ``check_pat_scope``——action 级
``permission_classes`` 会整体替换默认权限链，校验放在默认链里会被漏，故 scope 判定
必须由本模块与 ``IsAuthenticated`` 共用同一实现。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework.permissions import BasePermission

# 双 header 兜底路径的 scope 短缓存（秒）：正常请求永不触发该路径（认证链首个成功
# 认证器即短路），异常构造才会走到；缓存按 token 哈希取值，凭证被停用/删除后最迟
# 一个 TTL 失效——只影响「是否继续施加 scope 限制」，不构成放行面扩大（该请求的
# 有效凭证始终是 JWT 自身）。
PAT_SCOPE_FALLBACK_CACHE_SECONDS = 60


def resolve_pat_scopes(request: Any) -> Any:
    """解析本次请求的 PAT scope 清单，非 PAT 请求返回 None。

    - PAT 认证胜出：PersonalAccessTokenAuthentication 已把 scopes 挂 request.pat_scopes；
    - JWT 胜出但同请求携带 Pat 头（双 header）：认证链在首个成功认证器处短路，
      pat_scopes 缺失——此处从原始 Authorization 头解析凭证补校验（只取未过期且
      启用的凭证），防绕过 scope；结果按 token 哈希短缓存（60s），避免每请求一次
      查库，缓存故障降级直查；
    - 凭证无效时按无 scope 处理（该请求的有效凭证是 JWT，PAT 头本身认证不过）。
    """
    scopes = getattr(request, "pat_scopes", None)
    if scopes is not None:
        return scopes
    header = request.META.get("HTTP_AUTHORIZATION", "")
    parts = header.split()
    if len(parts) != 2 or parts[0].lower() != "pat":
        return None
    from django.apps import apps
    from django.core.cache import cache
    from django.utils import timezone

    from common.core.auth import hash_pat_token

    cache_key = f"pat_scope_fallback_{hash_pat_token(parts[1])}"
    cached = None
    try:
        cached = cache.get(cache_key)
    except Exception:  # noqa: BLE001 缓存故障降级直查
        cached = None
    if cached is not None:
        scopes = cached
    else:
        token_model = apps.get_model("identity", "PersonalAccessToken")
        pat = (
            token_model.objects.filter(token_hash=hash_pat_token(parts[1]), is_active=True)
            .only("scopes", "expired_at")
            .first()
        )
        if pat is None or (pat.expired_at and pat.expired_at <= timezone.now()):
            scopes = []
        else:
            scopes = pat.scopes or []
        try:
            cache.set(cache_key, scopes, PAT_SCOPE_FALLBACK_CACHE_SECONDS)
        except Exception:  # noqa: BLE001 缓存故障不影响本次判定
            pass
    request.pat_scopes = scopes
    return scopes


def check_pat_scope(request: Any) -> bool:
    """PAT scope 判定：True 放行；False 表示当前凭证不允许访问该请求。

    校验口径 = 凭证 scope（空清单 = 不限，向后兼容）× 请求 path
    （条目可带方法前缀，形如 ``GET /api/identity/user``，此时同时限定 HTTP 方法）。
    """
    scopes = resolve_pat_scopes(request)
    if scopes is None:
        return True
    from common.core.auth import path_allowed_by_scopes

    method = getattr(request, "method", None)
    return path_allowed_by_scopes(request.path, scopes, str(method) if method else None)


class PatScopePermission(BasePermission):
    """PAT scope 校验权限类（保留供显式 permission_classes 清单引用）。

    默认权限链已由 ``IsAuthenticated`` 统一校验（见其 has_permission 说明），本类
    保留是为了：(1) 既有 `permission_classes = [IsAuthenticated, PatScopePermission]`
    写法与测试继续有效；(2) `permission_classes` 被整体覆写为不含 IsAuthenticated
    的视图（如仅登录即可访问的个人配置）仍可显式挂载。
    """

    message = _("PAT scope does not allow this path")

    def has_permission(self, request: Any, view: Any) -> Any:
        return check_pat_scope(request)
