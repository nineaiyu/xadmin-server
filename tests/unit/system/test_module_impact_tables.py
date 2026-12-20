# -*- coding: utf-8 -*-
"""``module list --impact`` 相关表名精确匹配（避免通用子串误伤）。"""

from system.services.module_impact import (
    TABLE_HINTS,
    declared_table_hints,
    effective_table_hints,
    table_matches_hint,
)


class TestTableHintMatching:
    def test_underscore_token_boundaries(self):
        assert table_matches_hint("ai_message") is True
        assert table_matches_hint("system_ai_conversation") is True
        assert table_matches_hint("system_global_search_index") is True
        assert table_matches_hint("identity_api_application") is True
        assert table_matches_hint("dataset_screen") is True

    def test_common_substrings_do_not_match(self):
        assert table_matches_hint("mail_history") is False  # "mail" 含 "ai"
        assert table_matches_hint("system_feedback") is False  # "form" 子串误伤场景
        assert table_matches_hint("identity_userinfo") is False
        assert table_matches_hint("") is False

    def test_declared_hints_come_from_package_manifests_and_keep_boundaries(self):
        assert set(declared_table_hints()) == set(TABLE_HINTS)
        assert effective_table_hints() == declared_table_hints()
        assert table_matches_hint("mail_history") is False
        assert table_matches_hint("ai_message") is True
        assert table_matches_hint("mail_history", ("ai",)) is False
