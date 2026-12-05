#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""列定义漂移采集（只读）：模型声明的定长 varchar 长度 ↔ 库里的真实长度。

迁移记录对账只比对**迁移名**，表结构体检只找**缺失**的表 / 列。同名迁移的内容被改写时
（例如把某列从 ``varchar(64)`` 改成 ``varchar(256)``），旧库里这条迁移已被记为「已应用」，
表在、列也在，只是**定义**停旧——前两项检查都看不见，必须逐列比对长度才能发现。

范围与局限（升级前体检的补充判据，不是全量结构比对）：

- 只看声明为**定长 varchar(n)** 的列（``field.db_type(connection)`` 解析为 ``varchar(n)``，
  含 ``CharField`` 的各子类——加密 / 颜色 / 口令等自定义字段）；``text`` / ``json`` / 数值 /
  约束 / 默认值 / 索引不在范围内，模型声明为 ``text`` 而库里仍是定长 varchar 的反向情形同样检不出；
- **待应用迁移会改写的列不算漂移**：``AlterField`` 会按模型当前定义重写列类型，这类差异由
  ``migrate`` 正常收敛（例如 varchar 扩列）；只有「没有待应用迁移兜底、``migrate`` 永远不会修」
  的差异才是漂移；
- 库内长度取自 ``information_schema.columns``（PostgreSQL / MySQL / MariaDB 通用），只比对
  **默认 schema** 里的表；其他后端不采集，恒为空清单；
- 全程只读：一条查询，不执行任何 DDL / DML。
"""

import re
from collections.abc import Iterable
from typing import Any

from django.core.exceptions import FieldDoesNotExist

#: 定长 varchar 的 ``db_type`` 形态（``varchar(64)``）
_VARCHAR_RE = re.compile(r"^varchar\((\d+)\)$", re.IGNORECASE)

#: 默认 schema 的取法：``information_schema.columns`` 要按 ``table_schema`` 过滤，而 schema 名不能
#: 走绑定参数，因此按后端从固定表里取 SQL 片段（值是写死的函数调用，不存在拼接注入面）。
_SCHEMA_FUNCTIONS = {"postgresql": "current_schema()", "mysql": "database()"}


def bounded_varchar_fields(model: Any, connection: Any) -> dict[str, int]:
    """模型上声明为定长 varchar(n) 的列 → ``{列名: n}``（不含外键 / 多对多 / 非具体字段）。"""
    declared: dict[str, int] = {}
    for field in model._meta.local_fields:
        if not getattr(field, "concrete", False) or not getattr(field, "column", None):
            continue
        try:
            db_type = field.db_type(connection)
        except Exception:  # noqa: BLE001 - 类型无法判定的字段不在范围内，跳过而不阻断体检
            continue
        matched = _VARCHAR_RE.match(str(db_type or "").strip())
        if matched:
            declared[str(field.column)] = int(matched.group(1))
    return declared


def column_lengths_in_database(connection: Any) -> dict[tuple[str, str], int | None]:
    """默认 schema 内全部列的定长字符长度：``{(表名, 列名): 长度}``，非定长字符列为 ``None``。"""
    function = _SCHEMA_FUNCTIONS.get(connection.vendor)
    if function is None:
        return {}
    with connection.cursor() as cursor:
        cursor.execute(
            "select table_name, column_name, character_maximum_length "
            f"from information_schema.columns where table_schema = {function}"
        )
        rows = cursor.fetchall()
    return {(str(table), str(column)): None if length is None else int(length) for table, column, length in rows}


def columns_changed_by_pending(pending: Iterable[str]) -> set[tuple[str, str]]:
    """待应用迁移（``app.name`` 列表）会改写定义的列 → ``{(表名, 列名)}``。

    只认 ``AlterField``：它按模型当前定义重写列类型，因此这些列与模型的长度差异会由 ``migrate``
    收敛，属于正常增量而不是漂移。
    """
    from django.apps import apps
    from django.db import migrations
    from django.db.migrations.loader import MigrationLoader

    loader = MigrationLoader(None, ignore_no_migrations=True)
    touched: set[tuple[str, str]] = set()
    for record in pending:
        app_label, _, name = str(record).partition(".")
        migration = loader.disk_migrations.get((app_label, name))
        for operation in getattr(migration, "operations", []):
            if not isinstance(operation, migrations.AlterField):
                continue
            try:
                model = apps.get_model(app_label, operation.model_name)
                column = model._meta.get_field(operation.name).column
            except (LookupError, ValueError, FieldDoesNotExist):
                continue  # 迁移引用的模型 / 字段已不存在：该列不在当前模型的比对面内
            touched.add((model._meta.db_table, str(column)))
    return touched


def collect_column_drift(connection: Any, pending: Iterable[str] = ()) -> list[dict[str, Any]]:
    """逐模型比对定长 varchar 列的声明长度与库内长度，返回漂移清单（表 / 列 / 应为 / 实际）。

    ``pending`` 是待应用迁移列表：它会改写的列不计入（见 ``columns_changed_by_pending``）。
    只检查库里**已存在**的表；列在库里不存在时交给缺列检查报告，这里不重复列。
    """
    from django.apps import apps

    explained = columns_changed_by_pending(pending) if pending else set()
    tables: dict[str, Any] = {}
    for model in apps.get_models():
        if getattr(model._meta, "managed", True):
            tables.setdefault(model._meta.db_table, model)
    with connection.cursor() as cursor:
        existing = set(connection.introspection.table_names(cursor))
    lengths = column_lengths_in_database(connection)
    drift: list[dict[str, Any]] = []
    for table, model in sorted(tables.items()):
        if table not in existing:
            continue
        for column, expected in sorted(bounded_varchar_fields(model, connection).items()):
            if (table, column) not in lengths or (table, column) in explained:
                continue
            actual = lengths[(table, column)]
            if actual != expected:
                drift.append({"table": table, "column": column, "expected_length": expected, "actual_length": actual})
    return drift
