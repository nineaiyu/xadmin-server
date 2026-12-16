# -*- coding: utf-8 -*-
"""大屏序列化器拆分守护：旧路径导入面不变、实现落在新模块、字段面与依赖单向。

- 旧路径 ``dataset.serializers.screen`` 的既有名字仍可导入，且与拆分模块是同一对象
  （不是第二份实现）——``dataset.views.screen`` 与既有单测都经该路径取用；
- ``ScreenSerializer`` / ``ScreenListSerializer`` 与窗格引用校验只在
  ``screen_detail`` 定义，模板 / 版本 / 剪贴板 / 指令只在 ``screen_template`` 定义，
  门面不再定义它们（防后续把实现复制回门面）；
- 序列化字段面（``Meta.fields`` / ``read_only_fields`` / ``table_fields``）与拆分前一致；
- 依赖单向：template → detail、门面 → 两者，禁止反向引用（否则拆分退化成循环导入）。
"""

import ast
from pathlib import Path

from dataset.serializers import screen, screen_detail, screen_template

#: 拆分到 screen_detail 的名字（门面只再导出，不再定义）
DETAIL_NAMES = (
    "ScreenListSerializer",
    "ScreenSerializer",
    "check_metric_value_fields",
    "layout_references",
    "request_user",
    "visible_dashboard_pks",
)

#: 拆分到 screen_template 的名字（门面只再导出，不再定义）
TEMPLATE_NAMES = (
    "ScreenClipboardSerializer",
    "ScreenCommandSerializer",
    "ScreenTemplateSerializer",
    "ScreenTemplateVersionSerializer",
    "ScreenVersionSerializer",
)

#: 旧路径的完整导入面（外部调用方一律经 ``dataset.serializers.screen`` 取用）
LEGACY_NAMES = (*DETAIL_NAMES, *TEMPLATE_NAMES)

#: 字段面基线：拆分只搬位置，不得顺手改字段 / 顺序 / 只读面 / 列表列
FIELD_BASELINE = {
    "ScreenSerializer": (
        "pk",
        "name",
        "dashboards",
        "layout",
        "layout_mode",
        "free_layout",
        "layout_version",
        "base_version",
        "render_mode",
        "interval",
        "refresh",
        "visibility",
        "theme",
        "theme_color",
        "created_time",
        "updated_time",
    ),
    "ScreenListSerializer": (
        "pk",
        "name",
        "dashboards",
        "render_mode",
        "interval",
        "refresh",
        "visibility",
        "theme",
        "theme_color",
        "updated_time",
    ),
    "ScreenTemplateSerializer": (
        "pk",
        "base_version",
        "name",
        "group",
        "free_layout",
        "visibility",
        "created_time",
        "updated_time",
    ),
    "ScreenTemplateVersionSerializer": ("pk", "version", "name", "group", "free_layout", "created_time"),
    "ScreenVersionSerializer": ("pk", "version", "layout", "layout_mode", "free_layout", "created_time"),
    "ScreenClipboardSerializer": ("pk", "free_layout", "updated_time"),
}

#: 纯 Serializer（无 Meta）的字段面基线
DECLARED_FIELD_BASELINE = {
    "ScreenCommandSerializer": ("command", "dashboard_pk", "index"),
}

#: 列表列基线（RePlusPage 消费）
TABLE_FIELDS_BASELINE = {
    "ScreenSerializer": (
        "name",
        "render_mode",
        "dashboards",
        "interval",
        "refresh",
        "visibility",
        "theme",
        "updated_time",
    ),
    "ScreenTemplateSerializer": ("name", "group", "visibility", "updated_time"),
}


def _module_source(module) -> str:
    return Path(module.__file__).read_text(encoding="utf-8")


def _defined_names(source: str) -> set[str]:
    tree = ast.parse(source)
    return {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}


def _imported_modules(source: str) -> set[str]:
    tree = ast.parse(source)
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
        elif isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
    return modules


def test_legacy_import_surface_is_complete():
    for name in LEGACY_NAMES:
        assert hasattr(screen, name), f"dataset.serializers.screen 缺少 {name}"


def test_reexports_are_same_objects_not_second_implementations():
    for name in DETAIL_NAMES:
        assert getattr(screen, name) is getattr(screen_detail, name), name
    for name in TEMPLATE_NAMES:
        assert getattr(screen, name) is getattr(screen_template, name), name


def test_facade_defines_no_implementations():
    defined = _defined_names(_module_source(screen))
    assert defined.isdisjoint(set(LEGACY_NAMES))


def test_split_modules_hold_their_implementations():
    assert Path(screen_detail.__file__).is_file()
    assert Path(screen_template.__file__).is_file()
    detail_defined = _defined_names(_module_source(screen_detail))
    template_defined = _defined_names(_module_source(screen_template))
    assert set(DETAIL_NAMES) <= detail_defined
    assert set(TEMPLATE_NAMES) <= template_defined
    # 实现只有一份：两侧互不重复定义对方的序列化器 / 校验函数
    assert set(TEMPLATE_NAMES).isdisjoint(detail_defined)
    assert set(DETAIL_NAMES).isdisjoint(template_defined)


def test_field_surface_unchanged():
    for name, fields in FIELD_BASELINE.items():
        serializer_class = getattr(screen, name)
        assert tuple(serializer_class.Meta.fields) == fields, name
    for name, table_fields in TABLE_FIELDS_BASELINE.items():
        assert tuple(getattr(screen, name).Meta.table_fields) == table_fields, name
    for name, declared_fields in DECLARED_FIELD_BASELINE.items():
        assert tuple(getattr(screen, name)()._declared_fields) == declared_fields, name
    # 列表形态只读，写路径仍走 ScreenSerializer
    assert tuple(screen.ScreenListSerializer.Meta.read_only_fields) == FIELD_BASELINE["ScreenListSerializer"]
    assert screen.ScreenListSerializer.__mro__[1] is screen.ScreenSerializer


def test_dependency_direction_is_one_way():
    detail_imports = _imported_modules(_module_source(screen_detail))
    template_imports = _imported_modules(_module_source(screen_template))
    facade_imports = _imported_modules(_module_source(screen))
    # detail 是底层：不得引用模板侧或门面（否则拆分退化成循环导入）
    assert "dataset.serializers.screen" not in detail_imports
    assert "dataset.serializers.screen_template" not in detail_imports
    # template 复用 detail 的引用校验，单向外依赖
    assert "dataset.serializers.screen_detail" in template_imports
    assert "dataset.serializers.screen" not in template_imports
    # 门面向两侧再导出
    assert {"dataset.serializers.screen_detail", "dataset.serializers.screen_template"} <= facade_imports


def test_facade_stays_within_line_budget():
    assert len(_module_source(screen).splitlines()) < 200
