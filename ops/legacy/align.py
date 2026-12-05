#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""原地对齐执行器：结构（表改名 + 补列 + 补表）→ 引用层 → 迁移账本。

为什么先做改名与补列：它们覆盖了 4.2.5 → 当前的主体**结构**差异（差异报告实测只有 14 张改名表 +
3 张表补列，其余 76 张由 `migrate` 新建），而且 PostgreSQL 的 ``ALTER TABLE ... RENAME TO``
会连带保留数据、索引、序列、**外键约束**——这正是「二开表不需要动」的技术依据。

两个入口：

- ``apply_alignment``：只做结构阶段（表改名 + 可空列 / 带字面默认值列的补齐）——``dry_run``
  出计划，``apply`` 在单事务内执行，执行后回读残留差异；
- ``align_full``（``legacy_align`` 命令的入口）：结构 → 补齐缺失表 / 列 / 索引 / 约束 / 前置扩展
  （``ops.legacy.structure``）→ ``django_content_type`` 重指与存量字符串重指（``ops.legacy.refs``）
  → 迁移账本重写（``rewrite_ledger``：删旧链记录、把当前链补记为已应用）→ 复检；存在阻断项时拒绝执行。

仍然只报告、不自动执行的事项（``skipped`` 与复检里的残留差异，交人工复核）：

- ``build_steps`` 阶段 NOT NULL 且默认值不可写成字面量的新增列（``skipped`` 里给出原因）；
- 列类型变更、旧列多余：报告里带 ``review`` 标记，不自动执行。
"""

from __future__ import annotations

import re
from typing import Any

from ops.legacy import schema as legacy_schema
from ops.legacy.structure import (
    complete_structure,
    is_project_migration,
    missing_columns,
    missing_constraints,
    missing_indexes,
    missing_tables,
)

_IDENTIFIER_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_VARCHAR_RE = re.compile(r"^varchar\((\d+)\)$")


def _quote(identifier: str) -> str:
    """标识符白名单校验（结构目录来源也应防御，避免拼接出意外 DDL）。"""
    if not _IDENTIFIER_RE.match(identifier):
        raise ValueError(f"非法标识符：{identifier!r}")
    return f'"{identifier}"'


def is_safe_widening(old_type: str, new_type: str) -> bool:
    """类型变更是否属于「不会截断数据」的加宽（可自动执行）。

    只放行两类：``varchar(n) → varchar(m)``（m ≥ n）与 ``varchar(n) → text``。
    这两类在 PostgreSQL 上是二进制兼容转换，不需要 ``USING``、不重写数据行。
    其余（缩窄 / 数值 / 时间 / 自定义类型）一律交人工复核。
    """
    if old_type == new_type:
        return True
    old_match, new_match = _VARCHAR_RE.match(old_type), _VARCHAR_RE.match(new_type)
    if old_match and new_match:
        return int(new_match.group(1)) >= int(old_match.group(1))
    return bool(old_match) and new_type == "text"


def build_steps(dsn: str, tag: str | None = None) -> dict[str, Any]:
    """把结构差异翻成可执行的 DDL 步骤（只读：不连接目标库做任何写入）。"""
    report = legacy_schema.collect_report(dsn, tag=tag)
    target = legacy_schema.target_schema()
    steps: list[dict[str, Any]] = []
    skipped: list[str] = []
    for source, destination in report["renamed"]:
        steps.append({"step": "rename_table", "from": source, "to": destination})
    for change in report["changes"]:
        table = change["new"]
        for column in change["columns_added"]:
            spec = target.get(table, {}).get(column)
            if spec is None:
                skipped.append(f"{table}.{column}: 目标结构中找不到该列（映射目录待补）")
                continue
            sql_type = spec.get("sql_type") or spec["type"]
            if spec["nullable"]:
                steps.append({"step": "add_column", "table": table, "column": column, "type": sql_type})
                continue
            if spec.get("default_sql"):
                # NOT NULL 但默认值可写成字面量：带默认值加列回填既有行，再收紧约束并去掉服务端默认
                steps.append(
                    {
                        "step": "add_column",
                        "table": table,
                        "column": column,
                        "type": sql_type,
                        "not_null": True,
                        "default_sql": spec["default_sql"],
                    }
                )
                continue
            skipped.append(f"{table}.{column}: 目标列为 NOT NULL 且默认值不可写为字面量（需人工回填策略）")
    for change in report["changes"]:
        table = change["new"]
        for item in change.get("type_changes", []):
            column, old_type, new_type = item["column"], item["old"], item["new"]
            if is_safe_widening(old_type, new_type):
                spec = target.get(table, {}).get(column, {})
                steps.append(
                    {
                        "step": "widen_column",
                        "table": table,
                        "column": column,
                        "from_type": old_type,
                        "to_type": spec.get("sql_type") or new_type,
                    }
                )
                continue
            skipped.append(
                f"{table}.{column}: 类型变更 {old_type} → {new_type} 非安全加宽，需人工复核（本阶段不自动执行）"
            )
    return {"report": report, "steps": steps, "skipped": skipped}


def execute_steps(dsn: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
    """在**单事务**内执行 DDL 步骤（任一步失败整体回滚）。"""
    import psycopg

    executed: list[dict[str, Any]] = []
    skipped: list[str] = []
    with psycopg.connect(dsn) as connection, connection.cursor() as cursor, connection.transaction():
        cursor.execute("select table_name from information_schema.tables where table_schema = 'public'")
        existing = {row[0] for row in cursor.fetchall()}
        for step in steps:
            if step["step"] == "rename_table":
                if step["from"] not in existing:
                    skipped.append(f"{step['from']}: 旧表不存在（可能已对齐或已处理）")
                    continue
                if step["to"] in existing:
                    skipped.append(f"{step['to']}: 目标表已存在，跳过改名以免覆盖")
                    continue
                cursor.execute(f"alter table {_quote(step['from'])} rename to {_quote(step['to'])}")
                existing.discard(step["from"])
                existing.add(step["to"])
                executed.append(step)
            elif step["step"] == "add_column":
                table, column = _quote(step["table"]), _quote(step["column"])
                if step.get("not_null"):
                    # 带默认值加列（回填既有行）→ 收紧为 NOT NULL → 去掉服务端默认，与目标结构一致
                    cursor.execute(
                        f"alter table {table} add column {column} {step['type']} default {step['default_sql']}"
                    )
                    cursor.execute(f"alter table {table} alter column {column} set not null")
                    cursor.execute(f"alter table {table} alter column {column} drop default")
                else:
                    cursor.execute(f"alter table {table} add column {column} {step['type']}")
                executed.append(step)
            elif step["step"] == "widen_column":
                # 只执行安全加宽（varchar 变长 / varchar→text）：PG 上无需 USING、不重写数据
                table, column = _quote(step["table"]), _quote(step["column"])
                cursor.execute(f"alter table {table} alter column {column} type {step['to_type']}")
                executed.append(step)
    return {"executed": executed, "skipped": skipped}


def apply_alignment(dsn: str, tag: str | None = None, dry_run: bool = True) -> dict[str, Any]:
    """结构对齐入口：``dry_run=True`` 只出计划；否则执行并回读验收。"""
    prepared = build_steps(dsn, tag=tag)
    result: dict[str, Any] = {
        "dry_run": dry_run,
        "planned": len(prepared["steps"]),
        "steps": prepared["steps"],
        "skipped": prepared["skipped"],
    }
    if dry_run:
        return result
    outcome = execute_steps(dsn, prepared["steps"])
    result["executed"] = len(outcome["executed"])
    result["skipped"] += outcome["skipped"]
    after = legacy_schema.collect_report(dsn, tag=tag)
    result["after"] = {
        "renamed_left": len(after["renamed"]),
        "unmatched_old": after["unmatched_old"],
        "blockers": after["blockers"],
        "tables_with_changes": len(after["changes"]),
        "changes": after["changes"],
    }
    result["aligned"] = not after["renamed"] and not after["blockers"] and not after["changes"]
    return result


# ---------------------------------------------------------------------------
# 缺失表补齐（用 Django 自己的 CreateModel 操作，保证目标结构就是 migrate 会建出的结构）
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 缺失迁移里的「减法 / 变更」DDL
# ---------------------------------------------------------------------------

#: 旧账本缺记录时由对齐器执行的迁移操作类型（其余类型由结构补齐负责）：
#: 基线重建把这些变更并进了**同名** 0001 / 0002（旧库已记为已应用），常规 ``migrate``
#: 永远不会执行它们——删列 / 删约束 / 删索引 / 改列因此必须由对齐器补做。
PENDING_OPERATION_TYPES = ("RemoveField", "RemoveConstraint", "RemoveIndex", "AlterField", "RenameField")


def _named_object_exists(connection: Any, name: str) -> bool:
    from ops.legacy.structure import _db_constraint_names

    return name in _db_constraint_names(connection)


def _operation_applies(connection: Any, operation: Any, from_state: Any, app_label: str, catalog: Any) -> bool:
    """幂等 / 前置判据：目标对象不存在、或库内列定义与迁移前态不一致时跳过。

    对齐器可重复执行；``AlterField`` 额外要求「库内类型 == 迁移前态声明的类型」——
    切分前旧库的列可能停在更早的版本上，此时盲目执行改列会把人工复核项悄悄改掉。
    """
    from ops.legacy.schema import normalize_type

    name = operation.__class__.__name__
    if name in ("RemoveField", "RenameField", "AlterField"):
        model = from_state.apps.get_model(app_label, operation.model_name)
        field_name = operation.old_name if name == "RenameField" else operation.name
        field = model._meta.get_field(field_name)
        table, column = model._meta.db_table, field.column
        actual = (catalog.get(table) or {}).get(column)
        if actual is None:
            return False
        if name != "AlterField":
            return True
        try:
            expected = normalize_type(field.db_type(connection))
        except Exception:  # noqa: BLE001 - 取不到迁移前态类型时不冒险
            return False
        return actual["type"] == expected
    if name in ("RemoveConstraint", "RemoveIndex"):
        return _named_object_exists(connection, operation.name)
    return True


def list_pending_operations(dsn: str) -> list[str]:
    """只读列举：旧账本缺记录的项目迁移里，将由对齐器补做的减法 / 变更操作。"""
    from django.db.migrations.loader import MigrationLoader

    from ops.legacy.structure import _ordered_nodes, _register_connection, _release_connection

    connection = _register_connection(dsn)
    try:
        loader = MigrationLoader(connection, ignore_no_migrations=False)
        applied = set((loader.applied_migrations or {}).keys())
        return [
            f"{node[0]}.{node[1]}:{operation.__class__.__name__}"
            for node in _ordered_nodes(loader)
            if is_project_migration(loader.disk_migrations[node]) and node not in applied
            for operation in loader.disk_migrations[node].operations
            if operation.__class__.__name__ in PENDING_OPERATION_TYPES
        ]
    finally:
        _release_connection(connection)


def _table_missing(catalog: Any, table: str) -> bool:
    return table not in catalog


def _operation_table(operation: Any, from_state: Any, app_label: str) -> str | None:
    """操作目标表名（按迁移前态的模型定位；取不到时返回 ``None``）。"""
    model_name = getattr(operation, "model_name", None)
    if not model_name:
        return None
    try:
        return from_state.apps.get_model(app_label, model_name)._meta.db_table
    except LookupError:
        return None


def apply_pending_operations(
    dsn: str,
    only_tables: set[str] | None = None,
    operation_types: tuple[str, ...] = PENDING_OPERATION_TYPES,
) -> dict[str, Any]:
    """执行当前链里**旧账本没有记录**的项目迁移中的减法 / 变更 DDL。

    典型场景是 5.0.x 存量库：基线重建把「删列 / 改列宽 / 换唯一约束」并进了同名
    0001 / 0002，旧库把这些名字记为已应用，``migrate`` 不会重跑——不做这一步，
    库会永久停在旧定义上（``schema_drift`` 守护能识别、但没有修复路径）。

    两阶段调用：先对**已存在的表**执行；``complete_structure`` 按迁移的 0001 态
    建出缺失表后，再用 ``only_tables`` 对这些新表补跑 ``AlterField``（新表的后续
    改列不会由 ``migrate`` 补做，因为账本随后会被整体补记）。
    """
    from django.db.migrations.loader import MigrationLoader

    from ops.legacy.structure import _atomic, _ordered_nodes, _register_connection, _release_connection

    connection = _register_connection(dsn)
    executed: list[str] = []
    skipped: list[str] = []
    deferred_tables: list[str] = []
    try:
        loader = MigrationLoader(connection, ignore_no_migrations=False)
        applied = set((loader.applied_migrations or {}).keys())
        catalog = legacy_schema.introspect_schema(dsn)
        pending = [
            node
            for node in _ordered_nodes(loader)
            if is_project_migration(loader.disk_migrations[node]) and node not in applied
        ]
        with _atomic(connection):
            with connection.schema_editor(atomic=False) as editor:
                for node in pending:
                    migration = loader.disk_migrations[node]
                    parents = [parent.key for parent in loader.graph.node_map[node].parents]
                    from_state = loader.project_state(parents)
                    to_state = loader.project_state([node])
                    for operation in migration.operations:
                        name = operation.__class__.__name__
                        if name not in operation_types:
                            continue
                        table = _operation_table(operation, from_state, node[0])
                        if only_tables is not None and table not in only_tables:
                            continue
                        label = f"{node[0]}.{node[1]}:{name}"
                        if (
                            only_tables is None
                            and name == "AlterField"
                            and table is not None
                            and _table_missing(catalog, table)
                        ):
                            # 表由 complete_structure 稍后按 0001 态建出，届时再补改列
                            if table not in deferred_tables:
                                deferred_tables.append(table)
                            continue
                        if not _operation_applies(connection, operation, from_state, node[0], catalog):
                            skipped.append(f"{label} 目标对象不存在或库内定义与迁移前态不符，跳过")
                            continue
                        operation.database_forwards(node[0], editor, from_state, to_state)
                        executed.append(label)
    finally:
        _release_connection(connection)
    return {"executed": executed, "skipped": skipped, "deferred_tables": deferred_tables}


# ---------------------------------------------------------------------------
# 迁移账本重写
# ---------------------------------------------------------------------------


def rewrite_ledger(dsn: str) -> dict[str, Any]:
    """把旧库的**本仓库 app** 迁移记录对齐到当前代码链（删旧链游离、补记当前链，不执行 DDL）。

    三方 app（auth / celery / token_blacklist 等）的记录不动：它们的迁移是真增量链，
    后续常规 ``migrate`` 会按记录把版本差异（新表/改列）补齐——这些差异也出现在复检报告里。
    """
    import psycopg
    from django.db.migrations.loader import MigrationLoader

    loader = MigrationLoader(None, ignore_no_migrations=False)
    current = {
        (app, name) for (app, name), migration in loader.disk_migrations.items() if is_project_migration(migration)
    }
    project_apps = {app for app, _name in current}
    with psycopg.connect(dsn) as connection, connection.cursor() as cursor, connection.transaction():
        cursor.execute("select app, name from django_migrations")
        recorded = {(app, name) for app, name in cursor.fetchall()}
        # 只清理本仓库 app 的旧记录：三方 app 的记录一律不动（它们的增量由常规 migrate 处理）
        stale = sorted(row for row in recorded if row[0] in project_apps and row not in current)
        missing = sorted(current - recorded)
        if stale:
            cursor.executemany("delete from django_migrations where app = %s and name = %s", stale)
        if missing:
            cursor.executemany("insert into django_migrations (app, name, applied) values (%s, %s, now())", missing)
    return {"deleted": len(stale), "recorded": len(missing), "stale": stale[:20], "missing": missing[:20]}


# ---------------------------------------------------------------------------
# 全流程编排
# ---------------------------------------------------------------------------


def align_full(
    dsn: str,
    tag: str | None = None,
    dry_run: bool = True,
    with_references: bool = True,
    with_ledger: bool = True,
) -> dict[str, Any]:
    """完整原地对齐：结构 → 缺失表 → 引用层 → 账本（每步都先预演；阻断项存在则不执行）。"""
    from ops.legacy import refs as legacy_refs

    prepared = build_steps(dsn, tag=tag)
    report = prepared["report"]
    # 改名会把旧表变成目标名，因此「真正要新建」= 目标表 - 现有表 - 改名目标
    rename_targets = {target for _, target in report["renamed"]}
    planned_tables = [table for table in missing_tables(dsn) if table not in rename_targets]
    result: dict[str, Any] = {
        "dry_run": dry_run,
        "blockers": report["blockers"],
        "notes": prepared["report"].get("notes", []),
        "structure": {
            "planned": len(prepared["steps"]),
            "steps": prepared["steps"],
            # 结构阶段按当前模型补列（含可调用默认值），因此这类复核项不再是「未处理」
            "skipped": [item for item in prepared["skipped"] if "不可写为字面量" not in item],
        },
        "missing_tables": planned_tables,
    }
    if report["blockers"]:
        result["refused"] = "存在阻断项（旧表无法唯一映射），拒绝执行；请先在映射目录登记"
        return result
    moves = legacy_refs.content_type_moves(report["renamed"], legacy_schema.auto_created_tables())
    if dry_run:
        result["missing_columns"] = missing_columns(dsn)
        result["missing_indexes"] = missing_indexes(dsn)
        result["missing_constraints"] = missing_constraints(dsn)
        result["pending_operations"] = list_pending_operations(dsn)
        result["content_types"] = legacy_refs.rebind_content_types(dsn, moves, dry_run=True)
        result["references"] = (
            legacy_refs.rewrite_stored_refs(dsn, moves, dry_run=True) if with_references else {"skipped": "未启用"}
        )
        result["ledger"] = {"deleted": None, "recorded": None, "note": "dry-run：不写账本"}
        return result

    # 补列不再走裸 SQL：交给 ``complete_structure`` 的 ``add_field``（与 migrate 同语义，
    # 字段级索引 / 外键约束 / 默认值回填一并建出）。裸 ADD COLUMN 只加列不建索引与约束，
    # 5.0.x 库里 db_index 列（ingest_status / content_hash 等）会因此永久缺索引。
    structure_steps = [step for step in prepared["steps"] if step["step"] != "add_column"]
    outcome = execute_steps(dsn, structure_steps)
    result["dropped_tables"] = drop_removed_tables(dsn)
    # 先跑缺失迁移的减法 / 变更（删列 / 删旧唯一约束 / 改列宽），再按当前模型补齐结构：
    # 反过来会让 ``AlterField`` 在「旧的全局唯一 + 新的条件唯一」同时存在时误判要删的对象。
    pending = apply_pending_operations(dsn)
    structure = complete_structure(dsn)
    if pending["deferred_tables"]:
        # 新表由迁移的 0001 态建出；其后续改列（如 mfa.0002 扩 hash 列）在这里补做
        pending["deferred"] = apply_pending_operations(
            dsn, only_tables=set(pending["deferred_tables"]), operation_types=("AlterField",)
        )
    result["pending_operations"] = pending
    result["structure"]["executed"] = len(outcome["executed"])
    result["structure"]["skipped"] += outcome["skipped"]
    result["missing_tables"] = structure["tables"] + structure["through_tables"]
    result["missing_fields"] = structure["fields"]
    result["prerequisites"] = structure["prerequisites"]
    result["missing_indexes"] = structure["indexes"]
    result["missing_constraints"] = structure["constraints"]
    result["structure"]["skipped"] += structure["skipped"]
    result["content_types"] = legacy_refs.rebind_content_types(dsn, moves, dry_run=False)
    result["references"] = (
        legacy_refs.rewrite_stored_refs(dsn, moves, dry_run=False) if with_references else {"skipped": "未启用"}
    )
    if with_ledger:
        result["ledger"] = rewrite_ledger(dsn)
    result["after"] = _verify(dsn, tag=tag)
    result["aligned"] = result["after"]["structure_complete"] and not result["after"]["blockers"]
    return result


def drop_removed_tables(dsn: str) -> list[str]:
    """删除 clean cut 后不再存在的旧表（只允许 schema.REMOVED_TABLES 白名单）。"""
    import psycopg
    from psycopg import sql

    from ops.legacy.schema import REMOVED_TABLES

    dropped: list[str] = []
    with psycopg.connect(dsn) as connection, connection.cursor() as cursor, connection.transaction():
        for table in sorted(REMOVED_TABLES):
            cursor.execute("select to_regclass(%s)", (table,))
            row = cursor.fetchone()
            if row is None or row[0] is None:
                continue
            cursor.execute(sql.SQL("DROP TABLE IF EXISTS {} CASCADE").format(sql.Identifier(table)))
            dropped.append(table)
    return dropped


def _verify(dsn: str, tag: str | None = None) -> dict[str, Any]:
    """执行后复检：残留改名 / 阻断项 / 缺失表 / 列差异。"""
    after = legacy_schema.collect_report(dsn, tag=tag)
    remaining_tables = missing_tables(dsn)
    return {
        "renamed_left": len(after["renamed"]),
        "blockers": after["blockers"],
        "unmatched_old": after["unmatched_old"],
        "missing_tables": remaining_tables,
        "tables_with_changes": len(after["changes"]),
        "changes": after["changes"],
        "structure_complete": not remaining_tables and not after["renamed"] and not after["blockers"],
    }
