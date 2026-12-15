# -*- coding: utf-8 -*-
"""种子归属模块拆分后的边界守护（前缀判定与清单声明分文件，汇总仍在 ownership）。

归属是「按 app 拆分种子」的前提：汇总口径只能有一处，``ownership`` 必须复用
``ownership_prefix`` / ``ownership_claims`` 的实现对象，不能各自留一份副本。
"""

from system.services import seeding
from system.services.seeding import ownership, ownership_claims, ownership_prefix, validate

PREFIX_HELPERS = ("_prefix_index", "_menu_owners", "_menu_type", "_owner_by_prefix")
CLAIM_HELPERS = ("_declared_map", "_declared_owners", "_dict_owner_map", "_field_owners", "_grant_owners")
ENTRY_POINTS = ("analyse", "menu_owners", "row_owners", "iter_summary")


class TestModuleBoundaries:
    def test_prefix_helpers_live_in_prefix_module(self):
        for name in PREFIX_HELPERS:
            assert getattr(ownership_prefix, name).__module__ == ownership_prefix.__name__, name

    def test_claim_helpers_live_in_claims_module(self):
        for name in CLAIM_HELPERS:
            assert getattr(ownership_claims, name).__module__ == ownership_claims.__name__, name

    def test_ownership_reuses_claim_helpers(self):
        for name in CLAIM_HELPERS:
            assert getattr(ownership, name) is getattr(ownership_claims, name), name

    def test_ownership_reuses_prefix_helpers(self):
        for name in ("_menu_owners", "_menu_type", "_prefix_index"):
            assert getattr(ownership, name) is getattr(ownership_prefix, name), name

    def test_entry_points_stay_in_ownership(self):
        for name in ENTRY_POINTS:
            assert getattr(ownership, name).__module__ == ownership.__name__, name


class TestImportPaths:
    def test_prefix_conflicts_still_importable_from_ownership(self):
        """校验链经 ``ownership.prefix_conflicts`` 导入，路径必须保持可用。"""

        assert ownership.prefix_conflicts is ownership_prefix.prefix_conflicts
        assert validate.prefix_conflicts is ownership_prefix.prefix_conflicts

    def test_package_exports_still_resolve(self):
        assert seeding.analyse_ownership is ownership.analyse
        assert seeding.OwnershipSummary is ownership.OwnershipSummary
        assert seeding.menu_owners is ownership.menu_owners
        assert seeding.row_owners is ownership.row_owners
