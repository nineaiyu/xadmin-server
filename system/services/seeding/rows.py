#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""内置种子装配：读文件 + 模块裁剪 + 冲突预检 + 落临时目录。

``loaddata`` 把**整次导入**放在单个事务里（django/core/management/commands/loaddata.py
的 ``with transaction.atomic(...)``）：任何一行冲突都会回滚全部 fixture，包括菜单与权限点。
而运营完全可能用同一自然键（``code`` / ``name`` 等）建过对象——典型现场：开箱模板命令
``seed_demo_org`` 重建了与内置种子同 code 的示例流程。

本模块在导入前做四道处理，前两道只「剔除待导入的行」，不动库内数据：

1. **模块裁剪**（``ModuleSeedFilter``）：停用模块的菜单/权限点不入库；
2. **冲突预检**（``filter_conflicting_rows``，实现见 :mod:`rows_conflicts`）：自然键已被库内
   其他主键占用 → 跳过该行，并级联跳过引用它的行（FK）或从 m2m 列表中移除该主键；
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

实现按职责分文件：文件读取与落盘在 :mod:`rows_io`，唯一键冲突与引用级联在
:mod:`rows_conflicts`；本模块保留装配编排与全部既有导入面（再导出读 / 写函数）。
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from django.apps import apps
from django.db import DEFAULT_DB_ALIAS
from django.utils import timezone

from common.utils import get_logger

from .demo_guard import deactivate_demo_rows, detach_missing_audit_users
from .m2m import extract_m2m_relations, strip_m2m_fields
from .rows_conflicts import _normalize_unique as _normalize_unique
from .rows_conflicts import _seed_model as _seed_model
from .rows_conflicts import _unique_checks as _unique_checks
from .rows_conflicts import filter_conflicting_rows as filter_conflicting_rows
from .rows_io import read_model_rows as read_model_rows
from .rows_io import read_seed_rows as read_seed_rows
from .rows_io import read_specs as read_specs
from .rows_io import write_seed_rows as write_seed_rows
from .types import KIND_CONTRACT, NOTE_CONFLICT, NOTE_STRIP, PLATFORM, SeedFileSpec

logger = get_logger(__name__)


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
