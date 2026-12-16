# -*- coding: utf-8 -*-
"""dataset.utils.dataset 拆分守护：旧路径导入面不变、实现落在新模块、门面无重复定义。

- 旧路径 ``dataset.utils.dataset`` 的全部公共名（含常量）仍可导入，且与拆分模块是
  同一对象（不是第二份实现）；
- 字段面实现只在 ``dataset_fields``、校验实现只在 ``dataset_validation``，门面文件
  不再定义它们（防后续把实现复制回门面）；
- 查询构建 / 可见域仍留在门面，执行类再导出（``__getattr__``）保持原调用面。
"""

import ast
from pathlib import Path

from dataset.utils import dataset, dataset_fields, dataset_validation

PUBLIC_NAMES = [
    "ALLOWED_DATE_TRUNC",
    "ALLOWED_METRICS",
    "ALLOWED_OPS",
    "AGGREGATE_BUCKET_LIMIT",
    "DATASET_META_CACHE_KEY",
    "DATASET_META_CACHE_TTL",
    "FILTER_IN_VALUES_LIMIT",
    "FILTER_LIMIT",
    "NUMERIC_FIELD_CLASSES",
    "ROW_LIMIT_CAP",
    "available_fields",
    "available_models",
    "build_queryset",
    "dataset_visible_to",
    "designer_meta_payload",
    "get_whitelisted_model",
    "numeric_columns_of",
    "validate_dataset",
    "validate_filters",
    "viewer_visible_fields",
    "visible_dataset_queryset",
]

#: 拆到 dataset_fields 的名字（门面只再导出，不再定义）
FIELD_NAMES = (
    "designer_meta_payload",
    "available_models",
    "available_fields",
    "get_whitelisted_model",
    "viewer_visible_fields",
    "numeric_columns_of",
)


def test_legacy_import_surface_is_complete():
    for name in PUBLIC_NAMES:
        assert hasattr(dataset, name), f"dataset.utils.dataset 缺少 {name}"


def test_reexports_are_same_objects_not_second_implementations():
    for name in FIELD_NAMES:
        assert getattr(dataset, name) is getattr(dataset_fields, name)
    for name in ("validate_filters", "validate_dataset", "_check_numeric"):
        assert getattr(dataset, name) is getattr(dataset_validation, name)


def test_facade_only_keeps_query_and_visibility_implementations():
    tree = ast.parse(Path(dataset.__file__).read_text(encoding="utf-8"))
    defined = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    # 字段 / 校验实现不得回流门面
    assert not (defined & set(FIELD_NAMES))
    assert "validate_filters" not in defined
    assert "validate_dataset" not in defined
    # 查询构建与可见域仍在门面
    assert {"build_queryset", "visible_dataset_queryset", "dataset_visible_to"} <= defined


def test_split_modules_exist():
    assert Path(dataset_fields.__file__).is_file()
    assert Path(dataset_validation.__file__).is_file()
