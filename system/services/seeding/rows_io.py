#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""种子行读取与落盘：文件读取、结构校验与临时目录输出。

本模块只做 I/O 与行结构校验（不可解析 / 顶层非数组 / 行缺 pk 或 fields 时报
:class:`SeedPlanError`），冲突预检见 :mod:`rows_conflicts`，装配编排见 :mod:`rows`。
读取与落盘左右对称：:func:`read_specs` 的输出形状就是 :func:`write_seed_rows`
的入参形状，装配层因此可以「读 → 裁剪 → 写」全程不换数据结构。
"""

import json
import os
from collections.abc import Sequence
from typing import Any

from .types import SeedFileSpec, SeedPlanError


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
