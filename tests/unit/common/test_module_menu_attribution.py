# -*- coding: utf-8 -*-
"""菜单模块归属标注单元测试（菜单管理页的模块裁剪提示口径）。"""

import pytest

from common.core.modules import (
    MENU_TYPE_DIRECTORY,
    MENU_TYPE_MENU,
    MENU_TYPE_PERMISSION,
    ModuleSpec,
    attribute_menu_rows,
    menu_module_info_map,
    module_index,
    reset_module_state,
)

ALPHA = ModuleSpec(
    id="alpha",
    label="Alpha 模块",
    level="optional",
    menus=("AlphaRoot",),
    routes=("^/api/alpha/",),
)
BETA = ModuleSpec(
    id="beta",
    label="Beta 模块",
    level="optional",
    permissions=("api/beta/",),
)
SPECS = (ALPHA, BETA)

ROWS = (
    (1, None, MENU_TYPE_DIRECTORY, "system", "/system"),
    (2, 1, MENU_TYPE_MENU, "AlphaRoot", "/alpha"),
    (3, 2, MENU_TYPE_MENU, "AlphaChild", "/alpha/child"),
    (4, 3, MENU_TYPE_PERMISSION, "list:Alpha", "api/alpha/item$"),
    (5, 2, MENU_TYPE_PERMISSION, "custom:Alpha", "api/custom/x$"),
    (6, 1, MENU_TYPE_PERMISSION, "list:Beta", "api/beta/item$"),
    (7, 1, MENU_TYPE_PERMISSION, "list:AlphaSibling", "api/alphax/item$"),
    (8, 1, MENU_TYPE_MENU, "SystemUser", "/system/user"),
    (9, 1, MENU_TYPE_PERMISSION, "list:AlphaMoved", "api/alpha/item$"),
)


class TestAttributeMenuRows:
    def test_menu_root_subtree_and_permission_prefix(self):
        owners = attribute_menu_rows(ROWS, SPECS)
        assert owners["2"] == "alpha"
        assert owners["3"] == "alpha"
        # 子树继承：权限点即使路径不命中模块前缀也跟随菜单根归属
        assert owners["4"] == "alpha"
        assert owners["5"] == "alpha"
        # 仅声明 permissions 前缀（无菜单根）的模块按权限点路径归属
        assert owners["6"] == "beta"
        # 前缀段边界：api/alpha/ 不误伤 api/alphax/
        assert "7" not in owners
        # 未归属模块的普通菜单
        assert "8" not in owners
        # 挂载在别处但路径命中模块前缀的权限点仍归属该模块
        assert owners["9"] == "alpha"
        assert "1" not in owners

    def test_no_duplicate_owner_for_overlapping_declarations(self):
        first = ModuleSpec(id="first", label="先声明", level="optional", menus=("SharedRoot",))
        second = ModuleSpec(id="second", label="后声明", level="optional", menus=("SharedRoot",))
        rows = ((1, None, MENU_TYPE_MENU, "SharedRoot", "/shared"),)
        owners = attribute_menu_rows(rows, (first, second))
        assert owners == {"1": "first"}

    def test_empty_rows(self):
        assert attribute_menu_rows((), SPECS) == {}


@pytest.mark.django_db
class TestMenuModuleInfoMap:
    def test_effective_and_desired_states(self, module_config, module_override):
        rows = ((10, None, MENU_TYPE_MENU, "AiAssistant", "/ai"),)
        module_config()
        info = menu_module_info_map(rows)
        label = module_index()["ai"].label
        assert info["10"] == {
            "id": "ai",
            "label": label,
            "enabled": True,
            "desired_enabled": True,
        }

        # 保存停用但未重启：生效态仍是启用（进程内缓存），待生效态已停用
        module_override(disable=["ai"], reset=False)
        info = menu_module_info_map(rows)
        assert info["10"]["enabled"] is True
        assert info["10"]["desired_enabled"] is False

        # 模拟重启后：生效态按覆盖行重新解析为停用
        reset_module_state()
        info = menu_module_info_map(rows)
        assert info["10"]["enabled"] is False
        assert info["10"]["desired_enabled"] is False

    def test_non_module_rows_omitted(self, module_config):
        module_config()
        rows = ((20, None, MENU_TYPE_MENU, "SystemUser", "/system/user"),)
        assert menu_module_info_map(rows) == {}
