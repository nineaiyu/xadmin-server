#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""种子行冲突预检：唯一键占用判定与引用级联剔除。

``loaddata`` 把整次导入放在单个事务里，任何一行冲突都会回滚全部 fixture，
因此导入前必须把「自然键已被库内其他主键占用」的行剔除，并级联处理引用它的行
（外键整行剔除、m2m 列表移除对应主键）。

语义：**库内数据优先，种子让位**；剔除项按类别落入 ``SeedNote``，由命令层分流打印。
"""

from typing import Any

from django.apps import apps
from django.db import DEFAULT_DB_ALIAS
from django.db.models import Q

from common.utils import get_logger

from .types import NOTE_CONFLICT, NOTE_PRUNE, SeedNote

logger = get_logger(__name__)

# 级联扫描的最大轮次：A 行被跳过 → 引用 A 的 B 行被跳过 → 引用 B 的 C 行……
_MAX_CASCADE_ROUNDS = 5

# 唯一键占用查询每批的键数：上千个键一次 OR 拼接会超 SQLite 表达式树深度
# （单元测试环境即崩），分批查询顺带规避超长 SQL。
_QUERY_CHUNK = 150


def filter_conflicting_rows(rows_by_model: Any, *, using: Any = DEFAULT_DB_ALIAS) -> tuple[Any, ...]:
    """剔除与库内数据冲突的种子行，返回 ``(rows_by_model, notes)``。

    冲突判定：某行在**唯一键**（字段级 ``unique=True``、``unique_together``，或单字段 /
    多字段 ``UniqueConstraint``）上的取值，已被库里另一主键的对象占用。随后级联处理引用
    被剔除行的行（外键整行剔除、m2m 列表移除对应主键）。

    NULL 参与判定（NULL 与 NULL 视为同一取值）：库约束虽然视 NULL 互不相等，但"同名
    根节点"这类 NULL 键组合在业务上是同一行——放开会让 ``loaddata`` 插入重复行
    （现场：字段标签树 67 个 ``parent=NULL`` 的模型根节点与库内同名的种子行共存成双根）。
    """

    dropped: dict[str, Any] = {}
    notes: list[Any] = []
    pending = dict(rows_by_model)  # 浅拷贝：行本身可能被就地裁剪（m2m 列表）

    # 1) 唯一字段冲突：库内占用者优先
    for label in list(pending):
        model = _seed_model(label)
        if model is None:
            continue
        for field_names, condition in _unique_checks(model):
            # 每个唯一键过滤后重新取当前行（前一个键可能已剔除若干行）
            rows = pending.get(label) or []
            keys: dict[tuple[Any, ...], tuple[Any, ...]] = {}
            for row in rows:
                values = tuple(row["fields"].get(name) for name in field_names)
                keys.setdefault(tuple(_normalize_unique(value) for value in values), values)
            if not keys:
                continue
            base = model._default_manager.using(using).all()
            if condition is not None:
                base = base.filter(condition)
            existing: dict[tuple[Any, ...], Any] = {}
            if len(field_names) == 1:
                column = field_names[0]
                all_values = [values[0] for values in keys.values()]
                non_null = [value for value in all_values if value is not None]
                if len(non_null) < len(all_values):
                    # Django 把 ``column=None`` 翻译为 IS NULL：NULL 键组合同样参与判定
                    for pk in base.filter(**{f"{column}__isnull": True}).values_list("pk", flat=True):
                        existing[(_normalize_unique(None),)] = pk
                for start in range(0, len(non_null), _QUERY_CHUNK):
                    chunk = non_null[start : start + _QUERY_CHUNK]
                    for *values, pk in base.filter(**{f"{column}__in": chunk}).values_list(column, "pk"):
                        existing[(_normalize_unique(values[0]),)] = pk
            else:
                key_values = list(keys.values())
                for start in range(0, len(key_values), _QUERY_CHUNK):
                    query = Q()
                    for values in key_values[start : start + _QUERY_CHUNK]:
                        query |= Q(**dict(zip(field_names, values, strict=True)))
                    for *values, pk in base.filter(query).values_list(*field_names, "pk"):
                        existing[tuple(_normalize_unique(value) for value in values)] = pk
            if not existing:
                continue
            kept = []
            for row in rows:
                values = tuple(row["fields"].get(name) for name in field_names)
                owner = existing.get(tuple(_normalize_unique(value) for value in values))
                if owner is not None and str(owner) != str(row["pk"]):
                    desc = "、".join(f"{name}={value}" for name, value in zip(field_names, values, strict=True))
                    _mark_dropped(dropped, label, row["pk"])
                    notes.append(
                        SeedNote(
                            f"跳过 {label}({row['pk']})：{desc} 已被库内对象占用（pk={owner}）",
                            NOTE_CONFLICT,
                        )
                    )
                    continue
                kept.append(row)
            pending[label] = kept

    # 2) 级联：引用被剔除行的行一并剔除（外键整行、m2m 移除主键）
    for _ in range(_MAX_CASCADE_ROUNDS):
        before = sum(len(pks) for pks in dropped.values())
        for label, rows in pending.items():
            if not rows:
                continue
            model = _seed_model(label)
            if model is None:
                continue
            kept = []
            for row in rows:
                if _row_references_dropped(model, row, dropped, notes):
                    _mark_dropped(dropped, label, row["pk"])
                    notes.append(SeedNote(f"跳过 {label}({row['pk']})：引用了已被跳过的数据", NOTE_CONFLICT))
                    continue
                kept.append(row)
            if len(kept) != len(rows):
                pending[label] = kept
        if sum(len(pks) for pks in dropped.values()) == before:
            break

    for label, rows in pending.items():
        rows_by_model[label] = rows
    return rows_by_model, notes


#: 唯一键覆盖：字段标签树同时存在 ROLE（角色字段权限）与 DATA（数据权限）两棵树，
#: 模型根节点都叫同一个 ``<app>.<model>`` 且 ``parent=NULL``。模型声明的
#: ``unique_together=("name","parent")`` 不含 ``field_type``，若按它判冲突，两棵树
#: 会被互相判成「同名根节点」并整棵级联剔除——新字段因此永远灌不进已有库。
#: 业务判别列 ``field_type`` 必须进入唯一键（PG 对 NULL 不判重，数据库也拦不住）。
UNIQUE_KEY_OVERRIDES: dict[str, tuple[str, ...]] = {
    "system.modellabelfield": ("field_type", "name", "parent"),
}


def _unique_checks(model: Any) -> list[Any]:
    """模型的唯一键清单：``[(字段名元组, 额外过滤 Q), ...]``。

    三类都算唯一键：
    1. 字段级 ``unique=True``（单字段）；
    2. ``UniqueConstraint``——单字段或**多字段组合**（含条件约束，如角色/菜单的
       "未删除数据唯一"、流程节点的 ``(flow, order)``、字典项的 ``(parent, code)``）；
    3. 老式 ``unique_together``——如字段标签的 ``(name, parent)``。迁移层会把它建成
       数据库唯一约束，但不在 ``_meta.constraints`` 里，漏判会让 ``loaddata`` 撞唯一
       约束，单事务回滚**全部**种子。

    ``UNIQUE_KEY_OVERRIDES`` 中的模型改用业务唯一键（如字段树的
    ``(field_type, name, parent)``），其余模型保持模型声明不变。
    """

    override = UNIQUE_KEY_OVERRIDES.get(model._meta.label_lower)
    if override is not None:
        return [(override, None)]

    checks: list[Any] = []
    for field in model._meta.concrete_fields:
        if getattr(field, "unique", False) and not field.primary_key:
            checks.append(((field.name,), None))
    for constraint in model._meta.constraints:
        fields = getattr(constraint, "fields", None)
        if not fields:
            continue
        checks.append((tuple(fields), getattr(constraint, "condition", None)))
    for fields in model._meta.unique_together:
        checks.append((tuple(fields), None))
    # 去重：同一字段可能同时命中字段级 unique 与约束。条件不同的同字段约束是
    # **两个独立的部分唯一索引**（如字典项的 parent 非空 / 为空两套 code 唯一），
    # 合并会让其中一套漏判，因此按「字段 + 条件」去重
    seen: set[tuple[tuple[str, ...], str]] = set()
    unique_checks = []
    for field_names, condition in checks:
        key = (field_names, repr(condition))
        if key in seen:
            continue
        seen.add(key)
        unique_checks.append((field_names, condition))
    return unique_checks


def _normalize_unique(value: Any) -> str:
    """唯一键取值归一：种子 JSON 里是字符串，ORM 取回的是 UUID/整数，统一按字符串比较。

    （不归一的话外键类唯一键永远比不中——``str`` 与 ``UUID`` 不相等，冲突预检形同虚设。）
    """

    return str(value)


def _mark_dropped(dropped: dict[str, Any], label: str, pk: str) -> None:
    dropped.setdefault(label, set()).add(str(pk))


def _seed_model(label: str) -> Any:
    """按 label 取模型；清单声明了未注册模型时告警跳过（``apps.get_model`` 会抛 LookupError）。"""
    try:
        return apps.get_model(label)
    except LookupError:
        logger.warning("seed model not registered, skip conflict check: %s", label)
        return None


def _row_references_dropped(model: Any, row: Any, dropped: dict[str, Any], notes: list[Any]) -> bool:
    """该行是否引用了被剔除的行；m2m 列表则就地移除被剔除主键。"""

    if not dropped:
        return False
    fields = row["fields"]
    for field in model._meta.concrete_fields:
        if not getattr(field, "is_relation", False) or not getattr(field, "many_to_one", False):
            continue
        value = fields.get(field.name)
        if value is None:
            continue
        target = field.related_model._meta.label_lower
        if str(value) in dropped.get(target, set()):
            return True
    for field in model._meta.many_to_many:
        value = fields.get(field.name)
        if not isinstance(value, list) or not value:
            continue
        target = field.related_model._meta.label_lower
        removed = dropped.get(target)
        if not removed:
            continue
        remaining = [item for item in value if not (isinstance(item, str) and item in removed)]
        if len(remaining) != len(value):
            notes.append(
                SeedNote(
                    f"{model._meta.label_lower}({row['pk']})：{field.name} 移除 {len(value) - len(remaining)} 个已跳过主键",
                    NOTE_PRUNE,
                )
            )
            fields[field.name] = remaining
    return False
