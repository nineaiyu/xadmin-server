#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""装载计划的结构与归属校验（只读，不写库）。

覆盖四层：

1. **清单**：版本、app 归属、kind、路径越界（发现阶段产生）；
2. **文件与行**：文件缺失 / 不可解析、模型未注册、行结构、跨文件主键重复；
3. **归属**：每行能否判给某个 app 或平台层（见 :mod:`ownership`）；
4. **引用**：字段白名单指向的菜单必须存在（跨 app 外键在装载前可解析）。

``--check`` 就是「plan + validate」，因此可在无数据库的 CI 环境运行。纯检查函数
（引用完整性、自然键 / 主键重复）在 :mod:`checks`，本模块只做编排与归属校验。
"""

import json
from dataclasses import dataclass
from typing import Any

from django.apps import apps as django_apps

from .checks import (
    _MAX_ROW_PROBLEMS,
    _check_duplicate_natural_keys,
    _check_duplicate_pk,
    _check_references,
)
from .discover import Discovery
from .ownership import OwnershipSummary, analyse, prefix_conflicts
from .types import LEVEL_ERROR, LEVEL_WARNING, Problem, SeedFileSpec, SeedManifest, SeedPlan


@dataclass(frozen=True)
class ValidationResult:
    """一次校验的结果：问题清单 + 归属分布（未要求归属时为空）。"""

    problems: tuple[Problem, ...] = ()
    ownership: OwnershipSummary | None = None

    def has_error(self) -> bool:
        return any(problem.level == LEVEL_ERROR for problem in self.problems)


def validate_plan(
    plan: SeedPlan,
    *,
    manifests: dict[str, SeedManifest] | None = None,
) -> ValidationResult:
    """校验计划内全部种子文件。

    :param manifests: 传入时额外做归属计算与归属校验；不传则只做结构校验。
    """

    problems: list[Problem] = []
    rows_by_model: dict[str, list[Any]] = {}
    seen: dict[tuple[str, str], SeedFileSpec] = {}

    for spec in [*plan.all_specs(), *plan.samples]:
        spec_problems, rows = _validate_spec(spec, seen)
        problems.extend(spec_problems)
        if rows:
            rows_by_model.setdefault(spec.model, []).extend(rows)

    problems.extend(_check_references(rows_by_model))
    problems.extend(_check_duplicate_natural_keys(rows_by_model))
    problems.extend(_check_grants(plan, rows_by_model))
    problems.extend(_check_orphan_menumeta(rows_by_model))

    summary = None
    if manifests is not None:
        summary, ownership_problems = analyse(rows_by_model, manifests)
        problems.extend(ownership_problems)
        problems.extend(_check_declarations(manifests, rows_by_model))
    return ValidationResult(tuple(problems), summary)


def _check_grants(plan: SeedPlan, rows_by_model: dict[str, list[Any]]) -> list[Problem]:
    """授权声明静态校验：角色与菜单名必须落在本次装载的种子面内。"""

    from .grants import load_grants, validate_grants

    if not plan.grants:
        return []
    declarations, problems = load_grants(plan.grants)
    menu_names = {str(row.get("fields", {}).get("name")) for row in rows_by_model.get("system.menu", [])}
    role_codes = {str(row.get("fields", {}).get("code")) for row in rows_by_model.get("identity.userrole", [])}
    problems.extend(validate_grants(declarations, menu_names=menu_names, role_codes=role_codes))
    return problems


def _check_orphan_menumeta(rows_by_model: dict[str, list[Any]]) -> list[Problem]:
    """菜单元数据必须被至少一个菜单引用：孤立行只会随每次装载写入死数据。"""

    metas = rows_by_model.get("system.menumeta") or []
    menus = rows_by_model.get("system.menu") or []
    referenced = {
        str(row.get("fields", {}).get("meta"))
        for row in menus
        if isinstance(row, dict) and row.get("fields", {}).get("meta")
    }
    orphans = [row for row in metas if isinstance(row, dict) and str(row.get("pk")) not in referenced]
    if not orphans:
        return []
    titles = [str(row.get("fields", {}).get("title") or row.get("pk")) for row in orphans]
    sample = "、".join(titles[:5])
    suffix = f" 等 {len(titles)} 条" if len(titles) > 5 else ""
    return [
        Problem(
            LEVEL_WARNING,
            "MENUMETA_ORPHAN",
            f"{len(orphans)} 条 menumeta 未被任何菜单引用：{sample}{suffix}",
        )
    ]


def _check_declarations(manifests: dict[str, SeedManifest], rows_by_model: dict[str, list[Any]]) -> list[Problem]:
    """清单声明的交叉校验：同一项被两个应用同时声明、或声明了不存在的项。"""

    problems: list[Problem] = []
    for prefix, apps in prefix_conflicts(manifests):
        problems.append(
            Problem(
                LEVEL_ERROR,
                "OWNERSHIP_PREFIX_CONFLICT",
                f"url 前缀 {prefix} 被多个应用同时声明（{'、'.join(apps)}），权限点归属不唯一",
            )
        )
    for attr, field_name, model in (
        ("config_keys", "key", "system.systemconfig"),
        ("dict_codes", "code", "system.datadict"),
    ):
        owners: dict[str, list[str]] = {}
        for app, manifest in manifests.items():
            for item in getattr(manifest, attr):
                owners.setdefault(item, []).append(app)
        # 变量名与上方 prefix_conflicts 的 apps 区分：同一函数作用域内复用会被
        # mypy 推断成 tuple 而拒绝 list 赋值
        for item, owner_apps in sorted(owners.items()):
            if len(owner_apps) > 1:
                problems.append(
                    Problem(
                        LEVEL_ERROR,
                        "OWNERSHIP_DECLARATION_CONFLICT",
                        f"{item} 被多个应用同时声明（{'、'.join(owner_apps)}），归属必须唯一",
                    )
                )
        rows = rows_by_model.get(model)
        if not rows:
            continue
        existing = {str(row.get("fields", {}).get(field_name) or "") for row in rows}
        for item in sorted(set(owners) - existing):
            problems.append(
                Problem(
                    LEVEL_WARNING,
                    "OWNERSHIP_DECLARATION_UNKNOWN",
                    f"清单声明了不存在的{field_name}：{item}",
                )
            )
    return problems


def collect_problems(discovery: Discovery, plan: SeedPlan) -> list[Problem]:
    """发现期问题 + 计划期问题（保持列表形态，供只需要问题的调用方使用）。"""

    result = validate_plan(plan, manifests=discovery.manifests)
    return [*discovery.problems, *result.problems]


def _validate_spec(
    spec: SeedFileSpec,
    seen: dict[tuple[str, str], SeedFileSpec],
) -> tuple[list[Problem], list[Any] | None]:
    if not spec.path.is_file():
        return [Problem(LEVEL_ERROR, "SEED_FILE_MISSING", "种子文件不存在", file=spec.path)], None

    model_problems = _check_model(spec)
    if model_problems:
        return model_problems, None

    try:
        rows = json.loads(spec.path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [Problem(LEVEL_ERROR, "SEED_UNREADABLE", f"种子文件无法解析：{exc}", file=spec.path)], None

    if not isinstance(rows, list):
        return [Problem(LEVEL_ERROR, "SEED_INVALID", "种子文件顶层必须是数组", file=spec.path)], None

    # 结构不合格的行只报错、不进入归属/引用/唯一键等后续检查：坏行（非对象、
    # 缺 fields、model 不符）会让这些检查在取字段时抛 KeyError/TypeError，
    # 把「报告 SEED_ROW_INVALID」变成命令崩溃。
    valid_rows = [
        row
        for row in rows
        if isinstance(row, dict)
        and "pk" in row
        and isinstance(row.get("fields"), dict)
        and row.get("model") == spec.model
    ]
    return _validate_rows(spec, rows, seen), valid_rows


def _check_model(spec: SeedFileSpec) -> list[Problem]:
    try:
        model = django_apps.get_model(spec.model)
    except (LookupError, ValueError):
        model = None
    if model is None:
        return [Problem(LEVEL_ERROR, "SEED_MODEL_UNKNOWN", f"模型未注册：{spec.model}", file=spec.path)]
    return []


def _validate_rows(
    spec: SeedFileSpec,
    rows: list[Any],
    seen: dict[tuple[str, str], SeedFileSpec],
) -> list[Problem]:
    problems: list[Problem] = []
    row_problem_count = 0
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or "pk" not in row or "fields" not in row:
            row_problem_count += 1
            if row_problem_count <= _MAX_ROW_PROBLEMS:
                problems.append(
                    Problem(
                        LEVEL_ERROR,
                        "SEED_ROW_INVALID",
                        "行必须是含 pk / fields 的对象",
                        file=spec.path,
                        row_index=index,
                    )
                )
            continue
        if row.get("model") != spec.model:
            row_problem_count += 1
            if row_problem_count <= _MAX_ROW_PROBLEMS:
                problems.append(
                    Problem(
                        LEVEL_ERROR,
                        "SEED_MODEL_MISMATCH",
                        f"行的 model={row.get('model')!r} 与清单声明的 {spec.model!r} 不一致",
                        file=spec.path,
                        row_index=index,
                    )
                )
            continue
        problems.extend(_check_duplicate_pk(spec, str(row["pk"]), seen))

    if row_problem_count > _MAX_ROW_PROBLEMS:
        problems.append(
            Problem(
                LEVEL_ERROR,
                "SEED_ROW_TRUNCATED",
                f"另有 {row_problem_count - _MAX_ROW_PROBLEMS} 处行级问题未逐条列出",
                file=spec.path,
            )
        )
    return problems
