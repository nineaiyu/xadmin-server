#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""跨路径 SPI 冲突判定（AI 动作 / 审批渲染器 / 通知渠道共用单一函数）.

背景：单提供方 SPI 存在「统一能力（内置 / 声明 / 运行期 register_*）」与「标准扩展点贡献」
多条写入 / 消费路径。各业务域不再手写「同 key 是否冲突 / 谁保留」判定，统一调用
:func:`resolve_spi_conflict`：

- ``strict``：同 key 任意既有条目即冲突（``reject``；``override=True`` 时 ``replace``），
  用于 AI 动作注册表（重复 key fail-fast，任何来源都不得静默覆盖）；
- ``capability-first``：能力来源（非 ``extension``）优先于扩展点贡献——
  扩展点候选遇同 key 既有条目 ``skip``（保留既有能力或先到的高优先级贡献）；
  能力候选遇同 key 既有能力 ``reject``（``override=True`` 时 ``replace``），
  仅有扩展点贡献时 ``accept``（能力阴影扩展点）。用于审批渲染器 / 通知渠道规格；
- ``existing-wins``：同 key 直接保留既有条目（``skip``），由调用方按优先级降序提供条目。

返回 :class:`SpiConflictDecision`：``outcome`` 为 ``accept`` / ``reject`` / ``skip`` / ``replace``，
``winner`` 为保留或胜出的条目，``conflicts`` 为所有同 key 既有项。错误文案由调用方按来源映射，
本模块只给出判定与来源信息，不改变各域既有优先级语义。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

__all__ = [
    "POLICY_CAPABILITY_FIRST",
    "POLICY_EXISTING_WINS",
    "POLICY_STRICT",
    "SOURCE_EXTENSION",
    "SpiCandidate",
    "SpiConflictDecision",
    "resolve_spi_conflict",
]

POLICY_STRICT = "strict"
POLICY_CAPABILITY_FIRST = "capability-first"
POLICY_EXISTING_WINS = "existing-wins"
SOURCE_EXTENSION = "extension"


@dataclass(frozen=True)
class SpiCandidate:
    """参与冲突判定的单个提供方条目（key + 来源 + 元数据）。"""

    key: str
    source: str
    priority: int = 0
    package: str = ""
    contribution_id: str = ""

    @property
    def is_extension(self) -> bool:
        return self.source == SOURCE_EXTENSION


@dataclass(frozen=True)
class SpiConflictDecision:
    """冲突判定结果：``outcome`` 与保留 / 胜出条目。"""

    outcome: str
    reason: str
    winner: SpiCandidate | None = None
    conflicts: tuple[SpiCandidate, ...] = ()

    @property
    def accepted(self) -> bool:
        return self.outcome in ("accept", "replace")


def _same_key(candidate: SpiCandidate, item: SpiCandidate) -> bool:
    return str(item.key or "").strip() == str(candidate.key or "").strip()


def resolve_spi_conflict(
    candidate: SpiCandidate,
    existing: Iterable[SpiCandidate],
    *,
    policy: str = POLICY_STRICT,
    override: bool = False,
) -> SpiConflictDecision:
    """判定 ``candidate`` 与 ``existing`` 的同 key 冲突；按 ``policy`` 给出保留优先级。"""

    key = str(candidate.key or "").strip()
    same = tuple(item for item in existing if _same_key(candidate, item))
    if not same:
        return SpiConflictDecision("accept", "", candidate, ())
    same_layer = tuple(item for item in same if item.is_extension == candidate.is_extension)
    if policy == POLICY_STRICT:
        if override:
            return SpiConflictDecision("replace", f"key {key} 按 override 替换既有条目", candidate, same)
        winner = same[0]
        return SpiConflictDecision("reject", f"key {key} 已由 {winner.source} 声明", winner, same)
    if policy == POLICY_CAPABILITY_FIRST:
        if candidate.is_extension:
            winner = next((item for item in same if not item.is_extension), same[0])
            return SpiConflictDecision("skip", f"key {key} 保留既有 {winner.source} 条目", winner, same)
        if same_layer:
            if override:
                return SpiConflictDecision("replace", f"key {key} 按 override 替换既有条目", candidate, same)
            winner = same_layer[0]
            return SpiConflictDecision("reject", f"key {key} 已由 {winner.source} 声明", winner, same)
        winner = same[0]
        return SpiConflictDecision("accept", f"key {key} 能力来源优先于 {winner.source}", candidate, same)
    if policy == POLICY_EXISTING_WINS:
        winner = same[0]
        return SpiConflictDecision("skip", f"key {key} 保留既有 {winner.source} 条目", winner, same)
    raise ValueError(f"未知 SPI 冲突策略：{policy!r}")
