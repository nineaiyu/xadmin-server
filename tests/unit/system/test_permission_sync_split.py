# -*- coding: utf-8 -*-
"""权限同步内核拆分后的边界守护（绑定 / 字段白名单 / 生成分文件，导入面不变）。

``apply`` 与 ``generate`` 是命令链与菜单页交互链的既有导入路径：拆分后它们必须继续
暴露同名函数对象，且被移动的函数只能存在于新模块（避免两处实现各自演进）。
"""

from system.services import permission_sync
from system.services.permission_sync import apply, binding, field_grants, generate, generate_apply, generate_plan

BINDING_FUNCS = ("plan_binding_fixes", "apply_binding_fixes", "model_field_nodes", "related_model_labels")
FIELD_GRANT_FUNCS = (
    "snapshot_role_field_names",
    "complete_field_permissions",
    "fill_field_permissions",
    "grant_to_roles",
)
GENERATE_PLAN_FUNCS = ("build_permission_items", "serialize_permission_items")
GENERATE_APPLY_FUNCS = ("save_permission_items", "_update_permission_items", "_create_permission_items")


class TestModuleBoundaries:
    def test_binding_fixes_live_in_binding_module(self):
        for name in BINDING_FUNCS:
            assert getattr(binding, name).__module__ == binding.__name__, name

    def test_field_grant_funcs_live_in_field_grants_module(self):
        for name in FIELD_GRANT_FUNCS:
            assert getattr(field_grants, name).__module__ == field_grants.__name__, name

    def test_plans_live_in_generate_plan_module(self):
        for name in GENERATE_PLAN_FUNCS:
            assert getattr(generate_plan, name).__module__ == generate_plan.__name__, name

    def test_writes_live_in_generate_apply_module(self):
        for name in GENERATE_APPLY_FUNCS:
            assert getattr(generate_apply, name).__module__ == generate_apply.__name__, name

    def test_apply_plans_stays_in_apply(self):
        assert apply.apply_plans.__module__ == apply.__name__


class TestImportPaths:
    def test_apply_reexports_binding_and_field_grants(self):
        for name in BINDING_FUNCS:
            assert getattr(apply, name) is getattr(binding, name), name
        for name in FIELD_GRANT_FUNCS:
            assert getattr(apply, name) is getattr(field_grants, name), name

    def test_generate_reexports_plan_and_apply(self):
        for name in GENERATE_PLAN_FUNCS:
            assert getattr(generate, name) is getattr(generate_plan, name), name
        for name in GENERATE_APPLY_FUNCS:
            assert getattr(generate, name) is getattr(generate_apply, name), name
        assert generate.sync_permission_models is generate_apply.sync_permission_models

    def test_package_exports_still_resolve(self):
        expected = (
            "apply_plans",
            "apply_binding_fixes",
            "plan_binding_fixes",
            "model_field_nodes",
            "snapshot_role_field_names",
            "complete_field_permissions",
            "fill_field_permissions",
            "grant_to_roles",
            "build_permission_items",
            "serialize_permission_items",
            "save_permission_items",
            "sync_permission_models",
        )
        for name in expected:
            assert name in permission_sync.__all__, name
            assert callable(getattr(permission_sync, name)), name
