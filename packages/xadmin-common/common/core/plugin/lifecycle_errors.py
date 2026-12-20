#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件生命周期状态机与异常类型.

状态迁移：

- ``discovered`` → ``loaded`` / ``failed``
- ``loaded`` → ``enabled`` / ``discovered`` / ``failed``
- ``enabled`` → ``disabled`` / ``discovered`` / ``failed``
- ``disabled`` → ``enabled`` / ``loaded`` / ``discovered`` / ``failed``
- ``failed`` → ``loaded`` / ``discovered``

非法迁移抛 :class:`InvalidPluginTransitionError`（携带当前 / 目标状态与包 id）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum

from common.core.package import Problem


class PluginState(StrEnum):
    """插件运行时状态。"""

    DISCOVERED = "discovered"
    LOADED = "loaded"
    ENABLED = "enabled"
    DISABLED = "disabled"
    FAILED = "failed"


_TRANSITIONS: Mapping[PluginState, frozenset[PluginState]] = {
    PluginState.DISCOVERED: frozenset({PluginState.LOADED, PluginState.FAILED}),
    PluginState.LOADED: frozenset({PluginState.ENABLED, PluginState.DISCOVERED, PluginState.FAILED}),
    PluginState.ENABLED: frozenset({PluginState.DISABLED, PluginState.DISCOVERED, PluginState.FAILED}),
    PluginState.DISABLED: frozenset(
        {
            PluginState.ENABLED,
            PluginState.LOADED,
            PluginState.DISCOVERED,
            PluginState.FAILED,
        }
    ),
    PluginState.FAILED: frozenset({PluginState.LOADED, PluginState.DISCOVERED}),
}

#: 状态迁移表只读视图（诊断 / 测试用）
PLUGIN_STATE_TRANSITIONS: Mapping[PluginState, frozenset[PluginState]] = _TRANSITIONS


class PluginLifecycleError(RuntimeError):
    """插件生命周期操作失败基类。"""


class InvalidPluginTransitionError(PluginLifecycleError):
    """非法状态迁移（携带包 id、当前状态与目标状态）.

    ``current_state`` / ``target_state`` 为规范字段名；``current`` / ``target`` 为历史
    兼容别名，与规范字段指向同一状态值（保留双字段兼容，不改变既有调用方）。
    """

    def __init__(self, package_id: str, current: PluginState, target: PluginState) -> None:
        self.package_id = package_id
        # 规范名 current_state / target_state；current / target 为兼容别名（同一值）
        self.current_state = current
        self.target_state = target
        self.current = current
        self.target = target
        super().__init__(f"插件 {package_id} 状态迁移非法：{current} -> {target}")


class PluginLoadError(PluginLifecycleError):
    """插件加载 / 启用 / 热更新失败（含失败阶段 ``stage`` 与可选问题码 ``code``）。"""

    def __init__(self, package_id: str, message: str, *, stage: str = "", code: str = "") -> None:
        self.package_id = package_id
        self.stage = stage
        self.code = code
        prefix = f"插件 {package_id} 生命周期失败"
        if stage:
            prefix = f"{prefix}（{stage}）"
        super().__init__(f"{prefix}：{message}")


class PluginRegistrationError(PluginLifecycleError):
    """插件注册冲突 / 非法注册（如重复 package id）。"""

    def __init__(self, package_id: str, message: str, *, code: str = "") -> None:
        self.package_id = package_id
        self.code = code
        super().__init__(message)


class PluginNotFoundError(PluginLifecycleError):
    """请求的插件未在运行时管理器中注册。"""

    def __init__(self, package_id: str) -> None:
        self.package_id = package_id
        super().__init__(f"插件 {package_id} 未注册")


class PluginValidationError(ValueError):
    """清单校验失败（携带问题列表与首个问题码，兼容 ``ValueError`` 口径）。"""

    def __init__(self, package_id: str, problems: Sequence[Problem]) -> None:
        self.package_id = package_id
        self.problems: tuple[Problem, ...] = tuple(problems)
        self.codes: tuple[str, ...] = tuple(problem.code for problem in self.problems)
        self.code = self.codes[0] if self.codes else ""
        summary = "；".join(f"[{problem.code}] {problem.message}" for problem in self.problems) or "未知问题"
        super().__init__(f"插件 {package_id} 清单校验失败：{summary}")


def can_transition(current: PluginState, target: PluginState) -> bool:
    """判断状态迁移是否合法。"""
    return target in _TRANSITIONS.get(current, frozenset())


def ensure_transition(package_id: str, current: PluginState, target: PluginState) -> None:
    """校验状态迁移；非法即抛 :class:`InvalidPluginTransitionError`。"""
    if not can_transition(current, target):
        raise InvalidPluginTransitionError(package_id, current, target)


def state_counts(states: Sequence[PluginState]) -> dict[str, int]:
    """按状态聚合计数（供健康快照使用）。"""
    counts: dict[str, int] = {state.value: 0 for state in PluginState}
    for state in states:
        counts[state.value] = counts.get(state.value, 0) + 1
    return counts


def problem_codes(exc: BaseException) -> tuple[str, ...]:
    """从异常中提取问题码（``PluginValidationError`` / ``PackageManifestError``）。"""
    problems = getattr(exc, "problems", None)
    if isinstance(problems, (list, tuple)):
        codes: list[str] = []
        for item in problems:
            code = getattr(item, "code", "")
            if isinstance(code, str) and code and code not in codes:
                codes.append(code)
        if codes:
            return tuple(codes)
    code = getattr(exc, "code", "")
    if isinstance(code, str) and code:
        return (code,)
    return ()


def error_message(exc: BaseException) -> str:
    """异常的可读描述（含问题码列表，便于状态 ``last_error`` 记录）。"""
    codes = problem_codes(exc)
    text = str(exc)
    if codes and not any(code in text for code in codes):
        return f"{type(exc).__name__}({','.join(codes)}): {text}"
    return f"{type(exc).__name__}: {text}"
