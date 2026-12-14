#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""装载计划的结构与归属校验（只读，不写库）。

覆盖四层：

1. **清单**：版本、app 归属、kind、路径越界（发现阶段产生）；
2. **文件与行**：文件缺失 / 不可解析、模型未注册、行结构、跨文件主键重复；
3. **归属**：每行能否判给某个 app 或平台层（见 :mod:`ownership`）；
4. **引用**：字段白名单指向的菜单必须存在（跨 app 外键在装载前可解析）。

``--check`` 就是「plan + validate」，因此可在无数据库的 CI 环境运行。
"""

import json
from dataclasses import dataclass
from typing import Any

from django.apps import apps as django_apps

from .discover import Discovery
from .ownership import OwnershipSummary, analyse, prefix_conflicts
from .types import LEVEL_ERROR, LEVEL_WARNING, Problem, SeedFileSpec, SeedManifest, SeedPlan

# 单个文件的行级问题最多输出条数：系统性错位（如整表 model 写错）不应刷屏
_MAX_ROW_PROBLEMS = 20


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


def _check_references(rows_by_model: dict[str, list[Any]]) -> list[Problem]:
    """跨文件引用完整性：外键 / m2m 指向的主键必须在本次装载集合内。

    只校验「目标模型也在种子面内」的引用：指向用户、部门等运行期数据的外键
    （``creator`` / ``modifier`` 等）不参与，否则会把每一行都判成悬空。
    内嵌在 JSON 字段里的主键（数据权限规则）不做 ORM 级校验，由归属报告与
    装载期冲突预检兜底。
    """

    index: dict[str, set[str]] = {
        label: {str(row.get("pk")) for row in rows if isinstance(row, dict)} for label, rows in rows_by_model.items()
    }
    problems: list[Problem] = []
    reported = 0
    for label, rows in rows_by_model.items():
        model = _get_model(label)
        if model is None:
            continue
        relations = _relation_fields(model)
        if not relations:
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            for name, target_label, multiple in relations:
                if target_label not in index:
                    continue
                missing = _missing_targets(row.get("fields", {}).get(name), index[target_label], multiple)
                if not missing:
                    continue
                reported += 1
                if reported <= _MAX_ROW_PROBLEMS:
                    problems.append(
                        Problem(
                            LEVEL_ERROR,
                            "SEED_REF_MISSING",
                            f"{label}({row.get('pk')}) 的 {name} 指向 {target_label} 中不存在的对象："
                            f"{'、'.join(missing[:3])}",
                        )
                    )
    if reported > _MAX_ROW_PROBLEMS:
        problems.append(
            Problem(
                LEVEL_ERROR,
                "SEED_REF_TRUNCATED",
                f"另有 {reported - _MAX_ROW_PROBLEMS} 处引用缺失未逐条列出",
            )
        )
    return problems


def _get_model(label: str) -> Any:
    try:
        return django_apps.get_model(label)
    except (LookupError, ValueError):
        return None


def _relation_fields(model: Any) -> list[tuple[str, str, bool]]:
    """``[(字段名, 目标模型 label, 是否多值), ...]``，只取种子会携带的关联字段。"""

    relations = []
    for field in model._meta.concrete_fields:
        if getattr(field, "many_to_one", False) and getattr(field, "is_relation", False):
            relations.append((field.name, field.related_model._meta.label_lower, False))
    for field in model._meta.many_to_many:
        relations.append((field.name, field.related_model._meta.label_lower, True))
    return relations


def _missing_targets(value: Any, targets: set[str], multiple: bool) -> list[str]:
    if value is None:
        return []
    if multiple:
        if not isinstance(value, list):
            return []
        return [str(item) for item in value if str(item) not in targets]
    if isinstance(value, list):
        return []
    return [] if str(value) in targets else [str(value)]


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


def _check_duplicate_natural_keys(rows_by_model: dict[str, list[Any]]) -> list[Problem]:
    """种子面内自然键重复：两个 pk 同一 code/name 会在 loaddata 单事务里整批回滚。

    条件唯一约束（``deleted_at IS NULL`` 等）同样要判：数据库兜底的表现不是「跳过这一行」，
    而是整批种子回滚（``loaddata`` 全程单事务），报错信息还指不到具体种子行。
    只在**满足条件的行之间**比较，条件无法在内存求值时退回数据库兜底口径。
    """
    from .rows import _unique_checks

    problems: list[Problem] = []
    for label, rows in rows_by_model.items():
        model = django_apps.get_model(label)
        if model is None:
            continue
        for field_names, condition in _unique_checks(model):
            scoped = rows if condition is None else _condition_rows(rows, model, condition)
            if scoped is None:
                continue
            for problem in _duplicate_keys(label, scoped, field_names, conditional=condition is not None):
                problems.append(problem)
                if len(problems) >= _MAX_ROW_PROBLEMS:
                    return problems
    return problems


def _duplicate_keys(
    label: str,
    rows: list[Any],
    field_names: tuple[str, ...],
    *,
    conditional: bool = False,
) -> list[Problem]:
    """按唯一键字段分组找重复主键：同 pk（跨层重复）与 NULL 取值都不构成冲突。"""

    from .rows import _normalize_unique

    suffix = "（条件唯一约束）" if conditional else ""
    problems: list[Problem] = []
    seen: dict[tuple[str, ...], Any] = {}
    for row in rows:
        raw_values = [row["fields"].get(name) for name in field_names]
        if any(value is None for value in raw_values):
            # SQL 唯一约束允许多个 NULL（含 OneToOne）：NULL 不构成自然键冲突
            continue
        values = tuple(_normalize_unique(value) for value in raw_values)
        previous = seen.get(values)
        if previous is not None and str(previous) != str(row["pk"]):
            desc = "、".join(f"{name}={value}" for name, value in zip(field_names, values, strict=True))
            problems.append(
                Problem(
                    LEVEL_ERROR,
                    "SEED_UNIQUE_IN_SEED",
                    f"{label} 自然键在种子内重复{suffix}：{desc}（pk={previous} 与 pk={row['pk']}）",
                )
            )
        else:
            seen[values] = row["pk"]
    return problems


#: 条件唯一约束在内存里可求值的 lookup：种子校验跑在无数据库环境（``--check``）
_CONDITION_LOOKUPS = frozenset({"isnull", "exact", "in"})


def _condition_rows(rows: list[Any], model: Any, condition: Any) -> list[Any] | None:
    """筛出满足条件唯一约束的行；条件含无法求值的 lookup 时返回 ``None``。"""

    matched: list[Any] = []
    for row in rows:
        verdict = _condition_matches(condition, model, row.get("fields") or {})
        if verdict is None:
            return None
        if verdict:
            matched.append(row)
    return matched


def _condition_matches(condition: Any, model: Any, fields: dict[str, Any]) -> bool | None:
    """在内存里求值 ``Q`` 条件（只支持种子行可判的简单 lookup，其余返回 ``None``）。"""

    from django.db.models import Q

    if not isinstance(condition, Q):
        return None
    verdicts: list[bool | None] = []
    for child in condition.children:
        if isinstance(child, Q):
            verdicts.append(_condition_matches(child, model, fields))
            continue
        name, expected = child
        verdicts.append(_lookup_matches(name, expected, model, fields))
    if any(verdict is None for verdict in verdicts):
        return None
    if condition.connector == Q.AND:
        combined = all(verdicts)
    elif condition.connector == Q.OR:
        combined = any(verdicts)
    else:
        # XOR 等少见连接词不做近似求值：退回数据库兜底，不制造假冲突
        return None
    return not combined if condition.negated else combined


def _lookup_matches(name: str, expected: Any, model: Any, fields: dict[str, Any]) -> bool | None:
    """单个 lookup 的判定；种子行缺省的列按模型默认值参与（如 ``is_active`` 默认 True）。"""

    from django.core.exceptions import FieldDoesNotExist

    field_name, _, lookup = name.partition("__")
    lookup = lookup or "exact"
    if lookup not in _CONDITION_LOOKUPS:
        return None
    try:
        field = model._meta.get_field(field_name)
    except FieldDoesNotExist:
        return None
    if field_name in fields:
        actual = fields[field_name]
    else:
        actual = field.get_default() if field.has_default() else None
    if lookup == "isnull":
        return (actual is None) == bool(expected)
    if lookup == "in":
        return actual in list(expected or [])
    return bool(actual == expected)


def _check_duplicate_pk(
    spec: SeedFileSpec,
    pk: str,
    seen: dict[tuple[str, str], SeedFileSpec],
) -> list[Problem]:
    key = (spec.model, pk)
    previous = seen.get(key)
    if previous is None:
        seen[key] = spec
        return []
    if previous.app == spec.app:
        return [
            Problem(
                LEVEL_ERROR,
                "SEED_PK_DUPLICATE",
                f"同一层内主键重复：{pk}（{previous.path.name} 与 {spec.path.name}）",
                file=spec.path,
            )
        ]
    return [
        Problem(
            LEVEL_WARNING,
            "SEED_PK_OVERRIDE",
            f"主键 {pk} 在 {previous.app} 与 {spec.app} 各出现一次，按装载顺序后者覆盖前者",
            file=spec.path,
        )
    ]
