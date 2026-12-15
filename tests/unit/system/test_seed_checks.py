# -*- coding: utf-8 -*-
"""种子检查函数拆分后的模块边界守护（纯检查在 checks，入口仍在 validate）。

拆分只为行数门禁：``validate_plan`` / ``collect_problems`` 仍是唯一入口，
``checks`` 里的检查函数必须与 ``validate`` 引用**同一份实现**，否则条件唯一约束、
主键重复与引用检查会出现第二套口径。
"""

from pathlib import Path

from django.apps import apps as django_apps
from django.db.models import Q

from system.services import seeding
from system.services.seeding import checks, validate
from system.services.seeding.types import LEVEL_ERROR, LEVEL_WARNING, PLATFORM, SeedFileSpec

MOVED_CHECKS = (
    "_MAX_ROW_PROBLEMS",
    "_check_references",
    "_check_duplicate_natural_keys",
    "_check_duplicate_pk",
)


def _spec(app: str, name: str) -> SeedFileSpec:
    return SeedFileSpec(app=app, model="system.menu", path=Path(app) / name)


class TestEntryPoints:
    def test_package_exports_validate_entry_points(self):
        assert seeding.validate_plan is validate.validate_plan
        assert seeding.collect_problems is validate.collect_problems
        assert seeding.ValidationResult is validate.ValidationResult

    def test_moved_checks_are_the_same_objects(self):
        for name in MOVED_CHECKS:
            assert getattr(validate, name) is getattr(checks, name), name


class TestDuplicatePrimaryKey:
    def test_duplicate_inside_one_layer_is_error(self):
        seen: dict[tuple[str, str], SeedFileSpec] = {}
        assert checks._check_duplicate_pk(_spec(PLATFORM, "menu.json"), "page", seen) == []

        problems = checks._check_duplicate_pk(_spec(PLATFORM, "extra/menu.json"), "page", seen)

        assert [(problem.level, problem.code) for problem in problems] == [(LEVEL_ERROR, "SEED_PK_DUPLICATE")]

    def test_cross_layer_override_is_warning(self):
        """跨层同主键按装载顺序覆盖，不判错（应用层覆盖平台层是既定语义）。"""

        seen: dict[tuple[str, str], SeedFileSpec] = {}
        assert checks._check_duplicate_pk(_spec(PLATFORM, "menu.json"), "page", seen) == []

        problems = checks._check_duplicate_pk(_spec("identity", "menu.json"), "page", seen)

        assert [(problem.level, problem.code) for problem in problems] == [(LEVEL_WARNING, "SEED_PK_OVERRIDE")]


class TestConditionEvaluation:
    def test_isnull_uses_model_default_for_absent_field(self):
        model = django_apps.get_model("system.menu")

        assert checks._lookup_matches("parent__isnull", True, model, {}) is True
        assert checks._lookup_matches("parent__isnull", False, model, {}) is False

    def test_unsupported_lookup_falls_back_to_database(self):
        """内存求值不了的条件返回 None（退回数据库兜底），不制造假冲突。"""

        model = django_apps.get_model("system.menu")

        assert checks._condition_matches(Q(parent__startswith="x"), model, {}) is None
        assert checks._condition_matches("not-a-q", model, {}) is None

    def test_condition_rows_scoped_by_condition(self):
        model = django_apps.get_model("system.menu")
        rows = [
            {"pk": "a", "fields": {"parent": None}},
            {"pk": "b", "fields": {"parent": "a"}},
        ]

        assert checks._condition_rows(rows, model, Q(parent__isnull=True)) == [rows[0]]
        assert checks._condition_rows(rows, model, Q(parent__startswith="a")) is None
