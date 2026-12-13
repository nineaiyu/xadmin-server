# -*- coding: utf-8 -*-
"""packages/xadmin-common/common/core/permission.py 菜单/接口权限校验单元测试。"""

import pytest
from rest_framework.exceptions import NotAuthenticated, PermissionDenied
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory, force_authenticate

from common.core.permission import (
    IsAuthenticated,
    get_menu_pk,
    get_user_menu_queryset,
    get_user_permission,
    match_permission_white_url,
    user_has_permission,
)
from common.core.url_inventory import permission_path_matches
from identity.models import UserInfo
from system.models import Menu

pytestmark = pytest.mark.django_db

factory = APIRequestFactory()


def make_request(path, user=None, method="get"):
    # force_authenticate 必须在 Request 包装前设置到底层 WSGIRequest，
    # DRF Request.__init__ 读取 _force_auth_user 决定 authenticators
    django_request = getattr(factory, method)(path)
    if user is not None:
        force_authenticate(django_request, user=user)
    return Request(django_request, authenticators=[])


class _ActionView:
    """运行时权限解析的视图桩：只暴露 DRF 的 action 名。"""

    def __init__(self, action):
        self.action = action


class TestGetUserMenuQueryset:
    def test_user_without_role_returns_none(self, db):
        user = UserInfo.objects.create_user(username="norole", password="Test@123456")
        assert get_user_menu_queryset(user) is None

    def test_role_menu_included(self, normal_user, role, menu_factory):
        menu = menu_factory("菜单1", menu_type=Menu.MenuChoices.MENU, path="/system/user/index")
        role.menu.add(menu)
        assert menu in get_user_menu_queryset(normal_user)

    def test_inactive_role_menu_excluded(self, normal_user, role, menu_factory):
        menu = menu_factory("菜单1", menu_type=Menu.MenuChoices.MENU, path="/system/user/index")
        role.menu.add(menu)
        role.is_active = False
        role.save(update_fields=["is_active"])
        assert menu not in get_user_menu_queryset(normal_user)

    def test_inactive_menu_excluded(self, normal_user, role, menu_factory):
        menu = menu_factory("菜单1", menu_type=Menu.MenuChoices.MENU, path="/x", is_active=False)
        role.menu.add(menu)
        assert menu not in get_user_menu_queryset(normal_user)

    def test_dept_bound_role_menu_included(self, dept, normal_user, role, menu_factory):
        """用户未直接绑定角色，角色由其部门绑定时也可获得菜单。"""
        normal_user.dept = dept
        normal_user.save(update_fields=["dept"])
        menu = menu_factory("菜单1", menu_type=Menu.MenuChoices.MENU, path="/x")
        role.menu.add(menu)
        dept.roles.add(role)
        assert menu in get_user_menu_queryset(normal_user)


class TestGetUserPermission:
    def test_only_permission_type_menu_with_matching_method(self, normal_user, role, menu_factory):
        get_menu = menu_factory("p-list", path="api/demo/book$", method="GET")
        post_menu = menu_factory("p-create", path="api/demo/book-save$", method="POST")
        role.menu.add(get_menu, post_menu)

        perms = get_user_permission(normal_user, "GET")
        assert "api/demo/book$" in perms
        assert "api/demo/book-save$" not in perms

    def test_result_cached_per_user_and_method(self, normal_user, role, menu_factory):
        menu = menu_factory("p-list", path="api/demo/book$", method="GET")
        role.menu.add(menu)
        first = get_user_permission(normal_user, "GET")
        second = get_user_permission(normal_user, "GET")
        assert first == second


class TestGetMenuPk:
    def test_exact_match_with_dollar_anchor(self):
        data = {"api/demo/book$": (1, None)}
        assert get_menu_pk(data, "/api/demo/book") == (1, None)

    def test_detail_regex_does_not_cover_custom_action(self):
        """详情权限点（pk 正则）不得覆盖单段自定义 action（如 export-data）。"""
        data = {r"api/identity/user/(?P<pk>[^/.]+)$": (2, None)}
        assert get_menu_pk(data, "/api/identity/user/export-data", _ActionView("export_data")) is None
        assert get_menu_pk(data, "/api/identity/user/123", _ActionView("retrieve")) == (2, None)

    def test_custom_action_requires_own_permission(self):
        data = {"api/identity/user/export-data$": (3, None)}
        assert get_menu_pk(data, "/api/identity/user/export-data", _ActionView("export_data")) == (3, None)

    def test_action_scoped_regex_permission_still_matches(self):
        """组后带字面量段的动作权限（如 /impersonate$）不受详情收紧影响。"""
        data = {r"api/identity/user/(?P<pk>[^/.]+)/impersonate$": (4, None)}
        assert get_menu_pk(data, "/api/identity/user/123/impersonate", _ActionView("impersonate")) == (4, None)

    def test_alternation_permission_matches_its_actions(self):
        """字面量交替组（status|metrics）只匹配这两个 action，正常放行。"""
        data = {"api/ai/assistant/(status|metrics)$": (5, None)}
        assert get_menu_pk(data, "/api/ai/assistant/metrics", _ActionView("metrics")) == (5, None)

    def test_regex_prefix_match(self):
        data = {"api/identity/user/[^/.]+$": (2, None)}
        assert get_menu_pk(data, "/api/identity/user/123") == (2, None)

    def test_no_match_returns_none(self):
        assert get_menu_pk({}, "/api/other") is None

    def test_segment_prefix_covers_exact_and_children(self):
        # 无 `$` 后缀的权限点按段边界前缀匹配：自身与子路径均覆盖
        data = {"api/demo/book": (1, None)}
        assert get_menu_pk(data, "/api/demo/book") == (1, None)
        assert get_menu_pk(data, "/api/demo/book/1") == (1, None)

    def test_segment_prefix_never_matches_across_chars(self):
        # 对抗性：无尾锚的 re.match 前缀语义会让 /api/demo/userfoo 粘连命中
        # api/demo/user 权限点（越权）；段边界锚定后必须拒绝
        data = {"api/demo/user": (1, None)}
        assert get_menu_pk(data, "/api/demo/userfoo") is None
        assert get_menu_pk(data, "/api/demo/user-exports") is None

    def test_dollar_anchor_stays_exact(self):
        # 带 `$` 后缀（精确）语义不受回退分支锚定影响：不覆盖子路径
        data = {"api/demo/book$": (1, None)}
        assert get_menu_pk(data, "/api/demo/book/1") is None

    def test_invalid_regex_permission_skipped_not_raised(self):
        # 对抗性：坏正则权限点只应失效自身，不能让该用户所有受控请求 500
        data = {"api/demo/[": (1, None)}
        assert get_menu_pk(data, "/api/demo/book") is None


class TestPermissionPathMatches:
    """共享匹配函数（运行期判定 / 权限点扫描 / 应用授权三处同源口径）。"""

    def test_exact_anchor(self):
        assert permission_path_matches("api/demo/book$", "/api/demo/book") is True
        assert permission_path_matches("api/demo/book$", "/api/demo/book/1") is False

    def test_segment_prefix_covers_children(self):
        assert permission_path_matches("api/demo/book", "/api/demo/book") is True
        assert permission_path_matches("api/demo/book", "/api/demo/book/1") is True

    def test_segment_prefix_never_matches_across_chars(self):
        assert permission_path_matches("api/demo/user", "/api/demo/userfoo") is False
        assert permission_path_matches("api/demo/user", "/api/demo/user-exports") is False

    def test_invalid_regex_does_not_match(self):
        assert permission_path_matches("api/demo/[", "/api/demo/book") is False


class TestPermissionPathCompileCache:
    """编译缓存与字面量前缀剪枝：回退遍历不因 re 模块编译缓存冲刷而反复重编译。"""

    def test_pattern_compiled_once_across_calls(self):
        from common.core.url_inventory import _compile_permission_pattern

        pattern = "api/demo/compile-cache-probe$"
        _compile_permission_pattern.cache_clear()
        assert permission_path_matches(pattern, "/api/demo/compile-cache-probe") is True
        assert _compile_permission_pattern.cache_info().misses == 1
        assert permission_path_matches(pattern, "/api/demo/compile-cache-probe") is True
        info = _compile_permission_pattern.cache_info()
        assert info.misses == 1  # 第二次命中缓存，不再编译
        assert info.hits >= 1

    def test_invalid_regex_cached_as_no_match(self):
        from common.core.url_inventory import _compile_permission_pattern

        _compile_permission_pattern.cache_clear()
        assert permission_path_matches("api/demo/[", "/api/demo/book") is False
        assert permission_path_matches("api/demo/[", "/api/demo/book") is False
        info = _compile_permission_pattern.cache_info()
        assert info.misses == 1 and info.hits >= 1  # 坏正则结果同样入缓存

    def test_literal_prefix_stops_before_regex_metachar(self):
        from common.core.url_inventory import _compile_permission_pattern

        prefix, compiled = _compile_permission_pattern(r"api/identity/user/(?P<pk>[^/.]+)$")
        assert prefix == "/api/identity/user/"
        assert compiled is not None
        prefix, _ = _compile_permission_pattern("api/demo/user")
        assert prefix == "/api/demo/user"

    def test_regex_detail_pattern_matches_and_rejects(self):
        """剪枝不得改变含正则 path 的匹配结果（详情类权限点主路径）。"""
        pattern = r"api/identity/user/(?P<pk>[^/.]+)$"
        assert permission_path_matches(pattern, "/api/identity/user/abc-123") is True
        assert permission_path_matches(pattern, "/api/identity/user/abc/extra") is False
        assert permission_path_matches(pattern, "/api/identity/dept/abc") is False


class TestUserHasPermission:
    """功能开关权限点判定（无独立路由的按 path 授权）。"""

    def test_exact_point_required(self, normal_user, role, menu_factory):
        menu = menu_factory("all:SystemApprovalDelegation", path="api/approval/approval-delegations/all$", method="GET")
        role.menu.add(menu)
        assert user_has_permission(normal_user, "api/approval/approval-delegations/all$", "GET") is True

    def test_missing_point_denied(self, normal_user, role, menu_factory):
        menu = menu_factory("list:SystemApprovalDelegation", path="api/approval/approval-delegations$", method="GET")
        role.menu.add(menu)
        assert user_has_permission(normal_user, "api/approval/approval-delegations/all$", "GET") is False

    def test_detail_point_does_not_cover_literal_segment(self, normal_user, role, menu_factory):
        """对抗性：详情类权限点（pk 正则）不得把 `all`/`ongoing` 这类字面量段覆盖进来。"""
        menu = menu_factory(
            "retrieve:SystemApprovalDelegation",
            path=r"api/approval/approval-delegations/(?P<pk>[^/.]+)$",
            method="GET",
        )
        role.menu.add(menu)
        assert user_has_permission(normal_user, "api/approval/approval-delegations/all$", "GET") is False
        assert user_has_permission(normal_user, "api/approval/approval-instances/ongoing$", "GET") is False

    def test_url_like_path_keeps_prefix_fallback(self, normal_user, role, menu_factory):
        """无 `$` 后缀按请求地址语义：段边界前缀覆盖仍生效（URL 形态预检复用）。"""
        menu = menu_factory("p-list", path="api/approval/approval-delegations", method="GET")
        role.menu.add(menu)
        assert user_has_permission(normal_user, "/api/approval/approval-delegations/all", "GET") is True

    def test_superuser_exempt(self, superuser):
        assert user_has_permission(superuser, "api/approval/approval-delegations/all$", "GET") is True


class TestIsAuthenticatedPermission:
    permission = IsAuthenticated()

    def test_unauthenticated_raises_not_authenticated(self):
        request = make_request("/api/demo/book")
        with pytest.raises(NotAuthenticated):
            self.permission.has_permission(request, None)

    def test_superuser_allowed_and_ignores_field_permission(self, superuser):
        request = make_request("/api/demo/book", superuser)
        assert self.permission.has_permission(request, None) is True
        assert request.ignore_field_permission is True

    def test_detail_permission_does_not_grant_custom_action(self, normal_user, role, menu_factory):
        """端到端：仅持详情权限时，单段自定义 action（export-data）必须 403。

        运行期权限以 path 建字典，详情正则 `(?P<pk>[^/.]+)$` 会把 `export-data`
        当作 pk 段命中；详情读权限不得因此放大为全表导出。
        """
        menu = menu_factory("retrieve:SystemUser", path=r"api/identity/user/(?P<pk>[^/.]+)$", method="GET")
        role.menu.add(menu)
        request = make_request("/api/identity/user/export-data", normal_user)
        with pytest.raises(PermissionDenied):
            self.permission.has_permission(request, _ActionView("export_data"))

    def test_white_url_allowed_without_menu(self, normal_user, settings):
        settings.PERMISSION_WHITE_URL = {"/api/common/health": ["GET"]}
        request = make_request("/api/common/health", normal_user)
        assert self.permission.has_permission(request, None) is True

    def test_mfa_whitelist_exact_endpoints_and_methods(self):
        """3.3 白名单收敛：mfa 前缀通配改为精确端点 + 最小方法集。"""
        for method, path in [
            ("POST", "/api/mfa/confirm"),
            ("GET", "/api/mfa/confirm"),  # 查询确认状态
            ("POST", "/api/mfa/confirm/send-code"),
            ("GET", "/api/mfa/otp"),
            ("POST", "/api/mfa/otp/close"),
            ("POST", "/api/mfa/otp/confirm"),
            ("POST", "/api/mfa/otp/disable"),
            ("POST", "/api/mfa/otp/open"),
            ("POST", "/api/mfa/otp/start"),
            ("POST", "/api/mfa/otp/test"),
        ]:
            assert match_permission_white_url(method, path), f"{method} {path} 应命中白名单"

    def test_mfa_whitelist_fail_closed_on_extra_methods_and_paths(self):
        """未列出的方法与子路径不再豁免（前缀通配时代的越权面已封死）。"""
        assert not match_permission_white_url("DELETE", "/api/mfa/confirm")
        assert not match_permission_white_url("DELETE", "/api/mfa/otp")
        assert not match_permission_white_url("POST", "/api/mfa/otp/nonexistent")

    def test_white_url_method_mismatch_denied(self, normal_user, settings):
        settings.PERMISSION_WHITE_URL = {"/api/common/health": ["POST"]}
        request = make_request("/api/common/health", normal_user)
        with pytest.raises(PermissionDenied):
            self.permission.has_permission(request, None)

    def test_permission_granted_sets_user_menu(self, normal_user, role, menu_factory):
        menu = menu_factory("p-list", path="api/demo/book$", method="GET")
        role.menu.add(menu)
        request = make_request("/api/demo/book", normal_user)
        assert self.permission.has_permission(request, None) is True
        assert request.user.menu == menu.pk

    def test_permission_denied_without_menu(self, normal_user):
        request = make_request("/api/demo/book", normal_user)
        with pytest.raises(PermissionDenied):
            self.permission.has_permission(request, None)

    def test_search_columns_reuses_list_permission(self, normal_user, role, menu_factory):
        """/search-columns 请求应复用列表接口的权限。"""
        menu = menu_factory("p-list", path="api/demo/book$", method="GET")
        role.menu.add(menu)
        request = make_request("/api/demo/book/search-columns", normal_user)
        assert self.permission.has_permission(request, None) is True

    def test_import_data_falls_back_to_base_url_permission(self, normal_user, role, menu_factory):
        """导入导出接口未绑定模型时，回退到基础 url 的权限。"""
        base_menu = menu_factory("p-save", path="api/demo/book$", method="POST")
        role.menu.add(base_menu)
        import_menu = menu_factory("p-import", path="api/demo/book/import-data$", method="POST")
        role.menu.add(import_menu)

        request = make_request("/api/demo/book/import-data", normal_user, method="post")
        assert self.permission.has_permission(request, None) is True
