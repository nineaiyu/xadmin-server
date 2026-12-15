# -*- coding: utf-8 -*-
"""种子行模块拆分后的边界守护（读写在 rows_io，冲突预检在 rows_conflicts）。

拆分只为行数门禁：``rows`` 仍是装配的唯一入口，它再导出的读 / 写与冲突预检函数必须与
新模块**同一份实现对象**，否则唯一键口径会出现第二套；``system.services.seed`` 这个
稳定门面也必须继续可用。
"""

from system.services import seed, seeding
from system.services.seeding import rows, rows_conflicts, rows_io

MOVED_TO_IO = ("read_seed_rows", "read_specs", "read_model_rows", "write_seed_rows")
MOVED_TO_CONFLICTS = ("filter_conflicting_rows", "_unique_checks", "_normalize_unique", "_seed_model")
ENTRY_POINTS = ("build_fixtures", "build_seed_fixtures", "backfill_null_timestamps")


class TestModuleBoundaries:
    def test_io_functions_are_the_same_objects(self):
        for name in MOVED_TO_IO:
            assert getattr(rows, name) is getattr(rows_io, name), name
            assert getattr(rows_io, name).__module__ == rows_io.__name__, name

    def test_conflict_functions_are_the_same_objects(self):
        for name in MOVED_TO_CONFLICTS:
            assert getattr(rows, name) is getattr(rows_conflicts, name), name
            assert getattr(rows_conflicts, name).__module__ == rows_conflicts.__name__, name

    def test_entry_points_stay_in_rows(self):
        for name in ENTRY_POINTS:
            assert getattr(rows, name).__module__ == rows.__name__, name
            assert not hasattr(rows_io, name), name
            assert not hasattr(rows_conflicts, name), name


class TestImportPaths:
    def test_package_exports_still_resolve(self):
        exported = ("build_fixtures", "read_model_rows", "read_seed_rows", "read_specs")
        for name in exported:
            assert getattr(seeding, name) is getattr(rows, name), name

    def test_seed_facade_still_resolve(self):
        facades = (
            *MOVED_TO_IO,
            "build_fixtures",
            "build_seed_fixtures",
            "backfill_null_timestamps",
            "filter_conflicting_rows",
            "_unique_checks",
        )
        for name in facades:
            assert getattr(seed, name) is getattr(rows, name), name

    def test_unique_key_override_stays_with_conflict_check(self):
        """唯一键覆盖表与判定函数同处一个模块，避免两处口径漂移。"""

        assert rows_conflicts.UNIQUE_KEY_OVERRIDES["system.modellabelfield"] == ("field_type", "name", "parent")
