# -*- coding: utf-8 -*-
"""内核跨路径 SPI 冲突判定单一函数（spi_conflicts）单测。"""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from common.core.plugin.spi_conflicts import (
    POLICY_CAPABILITY_FIRST,
    POLICY_EXISTING_WINS,
    POLICY_STRICT,
    SOURCE_EXTENSION,
    SpiCandidate,
    SpiConflictDecision,
    resolve_spi_conflict,
)


class TestResolveSpiConflict:
    def test_no_same_key_accepts_candidate(self):
        decision = resolve_spi_conflict(
            SpiCandidate(key="k", source="runtime"),
            [SpiCandidate(key="other", source="capability")],
        )
        assert decision.outcome == "accept"
        assert decision.accepted is True
        assert decision.winner is not None and decision.winner.key == "k"
        assert decision.conflicts == ()

    def test_strict_rejects_any_same_key_source(self):
        for source in ("builtin", "declaration", "runtime", "capability", SOURCE_EXTENSION):
            decision = resolve_spi_conflict(
                SpiCandidate(key="k", source="runtime"),
                [SpiCandidate(key="k", source=source, package="pkg")],
                policy=POLICY_STRICT,
            )
            assert decision.outcome == "reject"
            assert decision.accepted is False
            assert decision.winner is not None and decision.winner.source == source
            assert "pkg" == decision.conflicts[0].package

    def test_strict_override_replaces_existing(self):
        decision = resolve_spi_conflict(
            SpiCandidate(key="k", source="declaration", package="app"),
            [SpiCandidate(key="k", source="declaration", package="app")],
            policy=POLICY_STRICT,
            override=True,
        )
        assert decision.outcome == "replace"
        assert decision.accepted is True
        assert decision.winner is not None and decision.winner.package == "app"

    def test_capability_first_extension_yields_to_capability(self):
        capability = SpiCandidate(key="k", source="capability", package="notifications")
        decision = resolve_spi_conflict(
            SpiCandidate(key="k", source=SOURCE_EXTENSION, priority=100, contribution_id="cid"),
            [capability],
            policy=POLICY_CAPABILITY_FIRST,
        )
        assert decision.outcome == "skip"
        assert decision.accepted is False
        assert decision.winner == capability

    def test_capability_first_extension_loses_to_prior_extension(self):
        first = SpiCandidate(key="k", source=SOURCE_EXTENSION, priority=10, contribution_id="high")
        decision = resolve_spi_conflict(
            SpiCandidate(key="k", source=SOURCE_EXTENSION, priority=1, contribution_id="low"),
            [first],
            policy=POLICY_CAPABILITY_FIRST,
        )
        assert decision.outcome == "skip"
        assert decision.winner == first

    def test_capability_first_capability_shadows_extension(self):
        extension = SpiCandidate(key="k", source=SOURCE_EXTENSION, contribution_id="cid")
        decision = resolve_spi_conflict(
            SpiCandidate(key="k", source="capability"),
            [extension],
            policy=POLICY_CAPABILITY_FIRST,
        )
        assert decision.outcome == "accept"
        assert decision.accepted is True
        assert decision.winner is not None and decision.winner.source == "capability"

    def test_capability_first_capability_conflicts_with_existing_capability(self):
        existing = SpiCandidate(key="k", source="capability", package="approval")
        rejected = resolve_spi_conflict(
            SpiCandidate(key="k", source="capability"), [existing], policy=POLICY_CAPABILITY_FIRST
        )
        assert rejected.outcome == "reject"
        assert rejected.winner == existing

        replaced = resolve_spi_conflict(
            SpiCandidate(key="k", source="capability"),
            [existing],
            policy=POLICY_CAPABILITY_FIRST,
            override=True,
        )
        assert replaced.outcome == "replace"
        assert replaced.accepted is True

    def test_existing_wins_keeps_first_existing(self):
        existing = SpiCandidate(key="k", source="first", contribution_id="a")
        decision = resolve_spi_conflict(
            SpiCandidate(key="k", source=SOURCE_EXTENSION, contribution_id="b"),
            [existing, SpiCandidate(key="k", source=SOURCE_EXTENSION, contribution_id="c")],
            policy=POLICY_EXISTING_WINS,
        )
        assert decision.outcome == "skip"
        assert decision.winner == existing
        assert len(decision.conflicts) == 2

    def test_unknown_policy_raises(self):
        with pytest.raises(ValueError, match="未知 SPI 冲突策略"):
            resolve_spi_conflict(
                SpiCandidate(key="k", source="runtime"),
                [SpiCandidate(key="k", source="capability")],
                policy="unknown",
            )

    def test_decision_is_frozen_value_object(self):
        decision = SpiConflictDecision("accept", "", SpiCandidate(key="k", source="runtime"), ())
        with pytest.raises(FrozenInstanceError):
            decision.outcome = "reject"  # type: ignore[misc]
