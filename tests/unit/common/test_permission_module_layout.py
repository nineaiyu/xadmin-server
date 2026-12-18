# -*- coding: utf-8 -*-
"""权限核心模块拆分后的公开面守护：旧导入路径、对象身份与拆分边界。

PAT scope 校验拆到 ``permission_pat``、字段 / 菜单授权解析拆到 ``permission_field``，
行为等价的前提是「名字仍可从 ``common.core.permission`` 导入，且与拆分模块里是同一个
对象」——否则 monkeypatch（如按 ``common.core.permission.get_user_permission`` 定位）
与缓存失效会落在不同模块上，fail-closed 口径也会悄悄漂移。本文件只做导入面与身份断言，
不触库、不跑权限解析。
"""

import common.core.permission as permission
import common.core.permission_field as permission_field
import common.core.permission_pat as permission_pat

# 仍由主模块定义的运行时入口：消费方与 monkeypatch 均按 `common.core.permission.<name>`
# 定位，下沉到拆分模块会让补丁目标与缓存失效目标分裂。
MAIN_MODULE_OWNED = (
    "IsAuthenticated",
    "get_menu_pk",
    "get_user_permission",
    "get_user_permission_codes",
    "get_user_permission_menus",
    "match_permission_white_url",
    "select_shared_permission",
    "user_can_update_menu",
    "user_has_permission",
    "enforce_auth_policy",
)

# 拆到 permission_pat 的实现（主模块仅再导出）。
MOVED_TO_PAT = (
    "PAT_SCOPE_FALLBACK_CACHE_SECONDS",
    "PatScopePermission",
    "check_pat_scope",
    "resolve_pat_scopes",
)

# 拆到 permission_field 的实现（主模块仅再导出）。
MOVED_TO_FIELD = (
    "get_user_field_queryset",
    "get_user_field_queryset_for_menus",
    "get_user_menu_queryset",
    "role_dept_q",
)

# 对外承诺的公开面 = 主模块入口 + 拆分模块再导出 + 常量与转引名字。
PUBLIC_API = (
    MAIN_MODULE_OWNED
    + MOVED_TO_PAT
    + MOVED_TO_FIELD
    + (
        "SHARED_PERMISSION_PRIORITY",
        "filter_menu_queryset",
    )
)


def test_public_api_available_from_permission_module():
    """历史导入面完整可用（`from common.core.permission import <name>` 不失效）。"""
    missing = [name for name in PUBLIC_API if not hasattr(permission, name)]
    assert not missing, f"公开面缺失: {missing}"


def test_public_api_declared_in_all():
    """公开面与 ``__all__`` 一致：新增入口必须同步登记（严格类型口径也依赖它）。"""
    assert set(permission.__all__) == set(PUBLIC_API)
    assert len(permission.__all__) == len(set(permission.__all__))


def test_moved_symbols_keep_object_identity():
    """再导出的名字与拆分模块里的必须是同一对象（不是包装或副本）。"""
    for name in MOVED_TO_PAT:
        assert getattr(permission, name) is getattr(permission_pat, name), name
    for name in MOVED_TO_FIELD:
        assert getattr(permission, name) is getattr(permission_field, name), name


def test_runtime_entrypoints_stay_defined_in_main_module():
    """运行时热路径入口仍定义在主模块（再导出会让补丁与缓存失效目标分裂）。"""
    for name in MAIN_MODULE_OWNED:
        assert getattr(permission, name).__module__ == permission.__name__, name


def test_reexported_filter_menu_queryset_points_to_modules():
    """``filter_menu_queryset`` 经主模块转引，仍指向模块裁剪实现本体。"""
    from common.core.modules import filter_menu_queryset

    assert permission.filter_menu_queryset is filter_menu_queryset
