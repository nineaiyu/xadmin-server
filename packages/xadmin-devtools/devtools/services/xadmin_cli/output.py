#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一插件 CLI 输出工具：结果容器、Problem 序列化与表格渲染。"""

from __future__ import annotations

import json
import os
import unicodedata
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
    if problem.related_path:
        data["related_path"] = problem.related_path
    if problem.severity != "error":
        data["severity"] = problem.severity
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
    if problem.related_path:
        extras.append(f"related_path={problem.related_path}")
    if problem.severity != "error":
        extras.append(f"severity={problem.severity}")
    if extras:
        text = f"{text}（{'，'.join(extras)}）"
    return text


def problems_to_error_lines(problems: Iterable[Problem]) -> list[str]:
    """把问题列表逐条渲染为 stderr 诊断行。"""

    return [format_problem(problem) for problem in problems]


def problem_dicts_to_lines(problems: Iterable[Any]) -> list[str]:
    """把已序列化的问题 dict 列表渲染为诊断行（非 dict 项忽略）。"""

    lines: list[str] = []
    for item in problems:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "")
        message = str(item.get("message") or "")
        extras = [f"{key}={value}" for key in ("package", "module", "path") if (value := item.get(key))]
        suffix = f"（{'，'.join(extras)}）" if extras else ""
        lines.append(f"[{code}] {message}{suffix}" if code else f"{message}{suffix}")
    return lines


def payload_error_lines(data: dict[str, Any]) -> list[str]:
    """从统一载荷抽取问题行并补充顶层 ``error``（已出现在问题行中时不重复）。"""

    lines = problem_dicts_to_lines(data.get("problems") or [])
    error = str(data.get("error") or "")
    if error and not any(error in line for line in lines):
        lines.insert(0, error)
    return lines


def _display_width(text: str) -> int:
    """按终端显示宽度计数（CJK 全角字符计 2，组合字符计 0，其余 1）。"""

    return sum(
        0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
        for char in text
    )


def _pad_cell(text: str, width: int) -> str:
    return text + " " * max(0, width - _display_width(text))


def format_table(columns: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    """渲染对齐的纯文本表格（按显示宽度对齐，不含 ANSI 样式）。"""

    rendered_rows = [tuple(str(cell) for cell in row) for row in rows]
    lines = [tuple(columns), *rendered_rows]
    widths = [max(_display_width(line[index]) for line in lines) for index in range(len(columns))]
    output: list[str] = []
    for line in lines:
        cells = [_pad_cell(line[index], widths[index]) for index in range(len(columns))]
        output.append("  ".join(cells).rstrip())
    return "\n".join(output)


def emit_cli_result(
    result: CliResult,
    stdout: Any,
    stderr: Any,
    *,
    json_output: bool = False,
) -> None:
    """统一写出 CLI 结果：JSON 只写 stdout，人类输出写 stdout/lines，诊断走 stderr，按退出码抛 SystemExit。"""

    if json_output:
        stdout.write(json.dumps(result.payload, ensure_ascii=False, indent=2))
    else:
        for line in result.lines:
            stdout.write(line)
    for line in result.error_lines:
        stderr.write(line)
    if result.exit_code:
        raise SystemExit(result.exit_code)


def resolve_cli_actor(options: dict[str, Any]) -> str:
    """CLI 审计操作者：显式 ``--actor`` > ``XADMIN_CLI_ACTOR`` > 稳定缺省 ``cli``."""

    raw = str(options.get("actor") or "").strip()
    if raw:
        return raw
    env = os.environ.get("XADMIN_CLI_ACTOR", "").strip()
    return env or "cli"
