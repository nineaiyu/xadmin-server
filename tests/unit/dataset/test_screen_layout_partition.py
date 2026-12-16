# -*- coding: utf-8 -*-
"""dataset.utils.screen_layout 拆分守护：旧路径导入面不变、实现落在新模块、依赖单向。

- 旧路径 ``dataset.utils.screen_layout`` 的既有名字（常量 / 错误类型 / 私有 helper）仍可
  导入，且与拆分模块是同一对象（不是第二份实现）；
- 窗格体实现只在 ``screen_layout_pane``、常量与几何小工具只在
  ``screen_layout_constants``，门面不再定义它们（防后续把实现复制回门面）；
- 两版 ``normalize_*`` / 模板与剪贴板入口 / 形态判定仍留在门面，常量取值不变；
- 依赖单向：pane → constants、门面 → 两者，禁止反向引用（否则拆分退化成循环）。
"""

import ast
from pathlib import Path

from dataset.utils import screen_layout, screen_layout_constants, screen_layout_pane

#: 拆分到 screen_layout_constants 的名字（门面只再导出，不再定义）
CONSTANT_NAMES = (
    "SCREEN_ANIMATIONS",
    "SCREEN_ANIMATION_DELAY_DEFAULT",
    "SCREEN_ANIMATION_DURATION_DEFAULT",
    "SCREEN_FREE_DEFAULT_H",
    "SCREEN_FREE_DEFAULT_W",
    "SCREEN_FREE_MAX_DESIGN_H",
    "SCREEN_FREE_MAX_DESIGN_W",
    "SCREEN_FREE_MAX_PANES",
    "SCREEN_FREE_MIN_DESIGN_H",
    "SCREEN_FREE_MIN_DESIGN_W",
    "SCREEN_FREE_MIN_PANE_SIZE",
    "SCREEN_GRID_COLS",
    "SCREEN_IMAGE_FITS",
    "SCREEN_LAYOUT_MODE_FREE",
    "SCREEN_MAX_ANIMATION_MS",
    "SCREEN_MAX_FONT_SIZE",
    "SCREEN_MAX_GROUP",
    "SCREEN_MAX_IMAGE_URL",
    "SCREEN_MAX_PANE_ID",
    "SCREEN_MAX_PANES",
    "SCREEN_MAX_ROTATE",
    "SCREEN_MAX_ROWS",
    "SCREEN_MAX_TEXT",
    "SCREEN_MAX_TITLE",
    "SCREEN_METRIC_TYPES",
    "SCREEN_MIN_ANIMATION_MS",
    "SCREEN_MIN_FONT_SIZE",
    "SCREEN_MIN_ROTATE",
    "SCREEN_PANE_TYPES",
    "SCREEN_TEMPLATE_VERSION_KEEP",
    "SCREEN_TEXT_FORMATS",
)

#: 拆分到 screen_layout_pane 的名字（门面只再导出，不再定义）
PANE_NAMES = (
    "_normalize_basic_pane_fields",
    "_normalize_media_pane_fields",
    "_normalize_pane_animation",
    "_normalize_pane_body",
    "_pane_url_allowed",
)

#: 门面保留的实现（两版坐标校验 + 模板 / 剪贴板入口 + 形态判定）
FACADE_NAMES = (
    "_as_design_size",
    "active_screen_panes",
    "normalize_screen_clipboard",
    "normalize_screen_free_layout",
    "normalize_screen_layout",
    "normalize_screen_template",
)

#: 旧路径的完整导入面（外部调用方一律经 ``dataset.utils.screen_layout`` 取用）
LEGACY_NAMES = (*CONSTANT_NAMES, "ScreenLayoutError", "_as_int", "boxes_overlap", *PANE_NAMES, *FACADE_NAMES)

#: 常量取值基线：拆分只搬位置，不得顺手改词表 / 上限 / 缺省值
CONSTANT_VALUES = {
    "SCREEN_ANIMATIONS": ("none", "fade", "slide-up", "slide-down", "slide-left", "slide-right", "zoom-in"),
    "SCREEN_ANIMATION_DELAY_DEFAULT": 0,
    "SCREEN_ANIMATION_DURATION_DEFAULT": 320,
    "SCREEN_FREE_DEFAULT_H": 1080,
    "SCREEN_FREE_DEFAULT_W": 1920,
    "SCREEN_FREE_MAX_DESIGN_H": 4320,
    "SCREEN_FREE_MAX_DESIGN_W": 7680,
    "SCREEN_FREE_MAX_PANES": 60,
    "SCREEN_FREE_MIN_DESIGN_H": 240,
    "SCREEN_FREE_MIN_DESIGN_W": 320,
    "SCREEN_FREE_MIN_PANE_SIZE": 16,
    "SCREEN_GRID_COLS": 12,
    "SCREEN_IMAGE_FITS": ("cover", "contain", "fill"),
    "SCREEN_LAYOUT_MODE_FREE": "free",
    "SCREEN_MAX_ANIMATION_MS": 5000,
    "SCREEN_MAX_FONT_SIZE": 200,
    "SCREEN_MAX_GROUP": 40,
    "SCREEN_MAX_IMAGE_URL": 512,
    "SCREEN_MAX_PANE_ID": 64,
    "SCREEN_MAX_PANES": 24,
    "SCREEN_MAX_ROTATE": 180,
    "SCREEN_MAX_ROWS": 60,
    "SCREEN_MAX_TEXT": 2000,
    "SCREEN_MAX_TITLE": 64,
    "SCREEN_METRIC_TYPES": ("count", "sum", "avg"),
    "SCREEN_MIN_ANIMATION_MS": 0,
    "SCREEN_MIN_FONT_SIZE": 14,
    "SCREEN_MIN_ROTATE": -180,
    "SCREEN_PANE_TYPES": ("dashboard", "text", "clock", "metric", "image", "video", "html"),
    "SCREEN_TEMPLATE_VERSION_KEEP": 10,
    "SCREEN_TEXT_FORMATS": ("plain", "rich"),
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
        assert hasattr(screen_layout, name), f"dataset.utils.screen_layout 缺少 {name}"


def test_reexports_are_same_objects_not_second_implementations():
    for name in CONSTANT_NAMES:
        assert getattr(screen_layout, name) is getattr(screen_layout_constants, name), name
    for name in (*PANE_NAMES, "_as_int", "boxes_overlap"):
        target = screen_layout_constants if name in {"_as_int", "boxes_overlap"} else screen_layout_pane
        assert getattr(screen_layout, name) is getattr(target, name), name
    assert screen_layout.ScreenLayoutError is screen_layout_constants.ScreenLayoutError


def test_facade_only_keeps_layout_implementations():
    defined = _defined_names(_module_source(screen_layout))
    # 常量 / 窗格体实现不得回流门面
    assert not (defined & set(CONSTANT_NAMES))
    assert not (defined & set(PANE_NAMES))
    assert {"_as_int", "boxes_overlap", "ScreenLayoutError"}.isdisjoint(defined)
    # 两版坐标校验与形态判定仍在门面
    assert set(FACADE_NAMES) <= defined


def test_split_modules_exist_and_hold_their_implementations():
    assert Path(screen_layout_constants.__file__).is_file()
    assert Path(screen_layout_pane.__file__).is_file()
    constants_defined = _defined_names(_module_source(screen_layout_constants))
    pane_defined = _defined_names(_module_source(screen_layout_pane))
    assert {"ScreenLayoutError", "boxes_overlap", "_as_int"} <= constants_defined
    assert set(PANE_NAMES) <= pane_defined
    # 实现只有一份：pane 不重复定义常量工具，constants 不含窗格体
    assert {"boxes_overlap", "_as_int"}.isdisjoint(pane_defined)
    assert set(PANE_NAMES).isdisjoint(constants_defined)


def test_constant_values_unchanged():
    for name, value in CONSTANT_VALUES.items():
        assert getattr(screen_layout_constants, name) == value, name
        assert getattr(screen_layout, name) == value, name


def test_dependency_direction_is_one_way():
    constants_imports = _imported_modules(_module_source(screen_layout_constants))
    pane_imports = _imported_modules(_module_source(screen_layout_pane))
    assert "dataset.utils.screen_layout" not in constants_imports
    assert "dataset.utils.screen_layout_pane" not in constants_imports
    # pane 只依赖 constants，不得回头引用门面（否则拆分退化成循环导入）
    assert "dataset.utils.screen_layout" not in pane_imports
    assert "dataset.utils.screen_layout_constants" in pane_imports


def test_facade_stays_within_line_budget():
    assert len(_module_source(screen_layout).splitlines()) < 300
