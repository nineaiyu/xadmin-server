#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""内置种子装配：读文件 + 模块裁剪 + 冲突预检 + 落临时目录。

``loaddata`` 把**整次导入**放在单个事务里（django/core/management/commands/loaddata.py
的 ``with transaction.atomic(...)``）：任何一行冲突都会回滚全部 fixture，包括菜单与权限点。
而运营完全可能用同一自然键（``code`` / ``name`` 等）建过对象——典型现场：开箱模板命令
``seed_demo_org`` 重建了与内置种子同 code 的示例流程。

本模块在导入前做四道处理，前两道只「剔除待导入的行」，不动库内数据：

1. **模块裁剪**（``ModuleSeedFilter``）：停用模块的菜单/权限点不入库；
2. **冲突预检**（``filter_conflicting_rows``）：自然键已被库内其他主键占用 → 跳过该行，
   并级联跳过引用它的行（FK）或从 m2m 列表中移除该主键；
3. **授权型多对多剥离**（``strip_m2m_fields``）：角色菜单授权是客户资产，
   ``loaddata`` 的覆盖式赋值（空数组也会 ``set([])``）会清零存量，改由 ``grants.json``
   的并集通道落地；
4. **属性型多对多抽取**（``extract_m2m_relations``）：菜单模型绑定、字段白名单等
   契约关系的列表从 fixture 移出，装载后由命令层批量落库——``loaddata`` 逐行
   ``set()`` 是「JOIN + DELETE + INSERT」三连，完整种子近五百行 m2m 会放大成上千条
   小往返。

语义：**库内数据优先，种子让位**；跳过项与剥离项按类别落日志与命令输出
（真冲突/引用修剪 WARNING，策略性剥离 INFO），便于人工核对且不把预期行为报成故障。
无裁剪、无冲突、无 m2m 时原样使用仓库里的种子文件（零改动、无临时文件）。
"""

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from django.apps import apps
from django.db import DEFAULT_DB_ALIAS
from django.db.models import Q
from django.utils import timezone

from common.utils import get_logger

from .demo_guard import deactivate_demo_rows, detach_missing_audit_users
from .m2m import extract_m2m_relations, strip_m2m_fields
from .types import (
    KIND_CONTRACT,
    NOTE_CONFLICT,
    NOTE_PRUNE,
    NOTE_STRIP,
    PLATFORM,
    SeedFileSpec,
    SeedNote,
    SeedPlanError,
)

logger = get_logger(__name__)

# 级联扫描的最大轮次：A 行被跳过 → 引用 A 的 B 行被跳过 → 引用 B 的 C 行……
_MAX_CASCADE_ROUNDS = 5

# 唯一键占用查询每批的键数：上千个键一次 OR 拼接会超 SQLite 表达式树深度
# （单元测试环境即崩），分批查询顺带规避超长 SQL。
_QUERY_CHUNK = 150


def read_seed_rows(model_names: Any, file_root: Any) -> dict[str, Any]:
    """读取种子目录下各模型的文件，返回 ``{model_label: [row, ...]}``（兼容旧口径）。"""

    rows_by_model: dict[str, list[Any]] = {}
    for model in model_names:
        path = os.path.join(file_root, f"{model._meta.model_name}.json")
        if not os.path.exists(path):
            rows_by_model[model._meta.label_lower] = []
            continue
        with open(path, encoding="utf-8") as fp:
            rows_by_model[model._meta.label_lower] = json.load(fp)
    return rows_by_model


def read_specs(specs: Sequence[SeedFileSpec]) -> tuple[dict[str, list[Any]], list[SeedFileSpec]]:
    """按装载顺序读取种子文件，返回 ``(按模型合并的行, 非空文件清单)``。

    同一个模型可能来自多个文件（平台层 + 应用层），按出现顺序合并：``loaddata``
    顺序写库，同主键后者覆盖前者，即「应用层覆盖平台层」。
    """

    rows_by_model: dict[str, list[Any]] = {}
    non_empty: list[SeedFileSpec] = []
    for spec in specs:
        if not spec.path.is_file():
            continue
        try:
            with open(spec.path, encoding="utf-8") as fp:
                rows = json.load(fp)
        except (OSError, json.JSONDecodeError) as exc:
            # 装载路径不跑 validate：这里必须给可读报错（含文件路径），
            # 不能把 JSONDecodeError / 坏行 KeyError 抛成 traceback
            raise SeedPlanError(f"种子文件无法解析：{spec.path}（{exc}）") from exc
        if not isinstance(rows, list):
            raise SeedPlanError(f"种子文件顶层必须是数组：{spec.path}")
        for index, row in enumerate(rows):
            if not isinstance(row, dict) or "pk" not in row or not isinstance(row.get("fields"), dict):
                raise SeedPlanError(f"种子行必须是含 pk / fields 对象的对象：{spec.path}#{index}")
        if not rows:
            continue
        rows_by_model.setdefault(spec.model, []).extend(rows)
        non_empty.append(spec)
    return rows_by_model, non_empty


def read_model_rows(model_label: str, *, include_sample: bool = False) -> list[Any]:
    """读取各层中某模型的全部种子行（平台层 + 应用层，按装载顺序）。

    测试与工具脚本用它替代「直接打开 ``loadjson/<model>.json``」——拆分后同一模型
    会分布在多个层，按单文件读取会静默漏行。
    """

    from .discover import discover
    from .plan import build_plan

    plan = build_plan(discover(), include_sample=include_sample)
    rows: list[Any] = []
    for spec in [*plan.all_specs(), *plan.samples]:
        if spec.model != model_label or not spec.path.is_file():
            continue
        with open(spec.path, encoding="utf-8") as fp:
            rows.extend(json.load(fp))
    return rows


def write_seed_rows(rows_by_model: Any, model_names: Any, target_dir: Any) -> list[Any]:
    """把（已过滤的）种子行写到 ``target_dir``，返回可交给 loaddata 的路径清单。

    空模型不写文件也不进清单：没有可导入内容，loaddata 还会对空 fixture 报
    "No fixture data found for '<model>'"（RuntimeWarning 噪音），跳过语义等价。
    """

    labels = []
    os.makedirs(target_dir, exist_ok=True)
    for model in model_names:
        label = model._meta.label_lower
        rows = rows_by_model.get(label) or []
        if not rows:
            continue
        target = os.path.join(target_dir, f"{model._meta.model_name}.json")
        with open(target, "w", encoding="utf-8") as fp:
            json.dump(rows, fp, ensure_ascii=False, indent=1)
            fp.write("\n")
        labels.append(target)
    return labels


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


def backfill_null_timestamps(model_names: Any, *, using: Any = DEFAULT_DB_ALIAS) -> int:
    """回填种子行缺失的创建/更新时间，返回回填处数。

    ``loaddata`` 以 raw 方式保存对象（``save_base(raw=True)`` 跳过 ``pre_save``），
    ``auto_now_add``/``auto_now`` 不生效；种子 JSON 未显式给出时间的行落库为 NULL
    ——列表页「更新时间」列整列空白（实测 dataset/screen/fieldpermission 等）。
    导入后统一补当前时间；只更新 NULL 行，不动已有时间（含库内既有对象）。
    """

    now = timezone.now()
    updated = 0
    for model in model_names:
        field_names = {field.name for field in model._meta.concrete_fields}
        queryset = model._default_manager.using(using)
        if "created_time" in field_names:
            updated += queryset.filter(created_time__isnull=True).update(created_time=now)
        if "updated_time" in field_names:
            updated += queryset.filter(updated_time__isnull=True).update(updated_time=now)
    return updated


def build_fixtures(
    specs: Sequence[SeedFileSpec],
    target_dir: Any,
    *,
    module_filter: Any = None,
    using: Any = DEFAULT_DB_ALIAS,
) -> tuple[Any, ...]:
    """装配待导入的种子：读文件 → 模块裁剪（可选）→ 冲突预检 → m2m 抽取 → 落盘。

    :return: ``(fixture_labels, notes, trimmed, m2m)``；``m2m`` 是抽出的多对多关系，
        由命令层在 ``loaddata`` 之后批量落库（见 :mod:`system.services.seeding.m2m`）。
        ``trimmed=False`` 时 ``fixture_labels`` 是仓库里的原始文件路径（无裁剪、无冲突、
        无 m2m，零改动）。空种子文件不进清单：没有可导入内容，loaddata 还会对空
        fixture 报 "No fixture data found"（RuntimeWarning 噪音），跳过语义等价。
    """

    rows_by_model, non_empty = read_specs(specs)
    notes: list[Any] = []
    trimmed = False

    if module_filter is not None:
        # 菜单必须先行（记录 meta 引用关系），再按声明顺序过滤（menumeta 依赖菜单侧结果）
        rows_by_model = _apply_module_filter(module_filter, rows_by_model)
        trimmed = True

    rows_by_model, detach_notes = detach_missing_audit_users(rows_by_model, using=using)
    if detach_notes:
        notes.extend(detach_notes)
        trimmed = True

    rows_by_model, demo_notes = deactivate_demo_rows(rows_by_model, demo_installed=apps.is_installed("demo_seed"))
    if demo_notes:
        notes.extend(demo_notes)
        trimmed = True

    rows_by_model, conflict_notes = filter_conflicting_rows(rows_by_model, using=using)
    if conflict_notes:
        notes.extend(conflict_notes)
        trimmed = True

    rows_by_model, m2m_notes = strip_m2m_fields(rows_by_model)
    if m2m_notes:
        notes.extend(m2m_notes)
        trimmed = True

    # 属性型 m2m 从 fixture 中抽出：loaddata 逐行 set() 是「JOIN + DELETE + INSERT」
    # 三连，完整种子近 500 行 m2m 会放大成上千条小往返（并发跑种子测试时的数据库尖峰）。
    rows_by_model, m2m_batches = extract_m2m_relations(rows_by_model)
    if m2m_batches:
        trimmed = True

    if not trimmed:
        # 返回字符串路径：既有调用方（命令 / 测试 / 二开脚本）按 str 处理标签
        return [str(spec.path) for spec in non_empty], notes, False, []

    models = []
    for label in rows_by_model:
        if not rows_by_model[label]:
            continue
        model = _seed_model(label)
        if model is not None:
            models.append(model)
    for note in notes:
        # 策略性剥离行照常导入，降为 INFO；真冲突/引用修剪保持 WARNING，
        # 未标类别的普通字符串按冲突处理（不能把真问题藏起来）
        if getattr(note, "kind", NOTE_CONFLICT) == NOTE_STRIP:
            logger.info("seed strip: %s", note)
        else:
            logger.warning("seed conflict: %s", note)
    labels = write_seed_rows(rows_by_model, models, target_dir)
    return labels, notes, True, m2m_batches


def build_seed_fixtures(
    model_names: Any,
    file_root: Any,
    target_dir: Any,
    *,
    module_filter: Any = None,
    using: Any = DEFAULT_DB_ALIAS,
) -> tuple[Any, ...]:
    """兼容入口：按「每模型一文件」的扁平目录装配（既有测试与二开脚本使用）。"""

    specs = [
        SeedFileSpec(
            app=PLATFORM,
            model=model._meta.label_lower,
            path=Path(file_root) / f"{model._meta.model_name}.json",
            kind=KIND_CONTRACT,
            order=index * 10,
        )
        for index, model in enumerate(model_names)
    ]
    return build_fixtures(specs, target_dir, module_filter=module_filter, using=using)


def _apply_module_filter(module_filter: Any, rows_by_model: dict[str, Any]) -> dict[str, Any]:
    menu_label = module_filter.MENU_MODEL
    if menu_label in rows_by_model:
        # 菜单必须先行（记录 meta 引用关系），且过滤结果要写回
        rows_by_model[menu_label] = module_filter.filter_rows(menu_label, rows_by_model[menu_label])
    for label in list(rows_by_model):
        if label == menu_label:
            continue
        rows_by_model[label] = module_filter.filter_rows(label, rows_by_model.get(label, []))
    return rows_by_model
