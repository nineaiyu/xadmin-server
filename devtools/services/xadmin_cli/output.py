#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一插件 CLI 输出工具：结果容器、Problem 序列化与表格渲染。"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from common.core.package import Problem


@dataclass
class CliResult:
    """一次 CLI 动作的执行结果：JSON 载荷 + 人类可读输出 + 退出码。"""

    payload: dict[str, Any]
    lines: list[str] = field(default_factory=list)
    error_lines: list[str] = field(default_factory=list)
    exit_code: int = 0


def problem_to_dict(problem: Problem) -> dict[str, str]:
    """Problem → JSON 对象；空字符串字段省略（见数据结构文档 §4）。"""

    data: dict[str, str] = {"code": problem.code, "message": problem.message}
    if problem.package:
        data["package"] = problem.package
    if problem.module:
        data["module"] = problem.module
    if problem.path:
        data["path"] = problem.path
    return data


def format_problem(problem: Problem) -> str:
    """人类/诊断模式单行问题文本。"""

    text = f"[{problem.code}] {problem.message}"
    extras: list[str] = []
    if problem.package:
        extras.append(f"package={problem.package}")
    if problem.module:
        extras.append(f"module={problem.module}")
    if problem.path:
        extras.append(f"path={problem.path}")
    if extras:
        text = f"{text}（{'，'.join(extras)}）"
    return text


def problems_to_error_lines(problems: Iterable[Problem]) -> list[str]:
    """把问题列表逐条渲染为 stderr 诊断行。"""

    return [format_problem(problem) for problem in problems]


def format_table(columns: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    """渲染对齐的纯文本表格（不含 ANSI 样式）。"""

    rendered_rows = [tuple(str(cell) for cell in row) for row in rows]
    lines = [tuple(columns), *rendered_rows]
    widths = [max(len(line[index]) for line in lines) for index in range(len(columns))]
    output: list[str] = []
    for line in lines:
        cells = [line[index].ljust(widths[index]) for index in range(len(columns))]
        output.append("  ".join(cells).rstrip())
    return "\n".join(output)
