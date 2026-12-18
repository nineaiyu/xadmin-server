#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin runtime metrics`` 只读动作：输出插件运行指标（Prometheus 文本或 JSON）.

- ``--format prometheus``（默认）：Prometheus 文本格式（``# HELP`` / ``# TYPE`` + 指标行）；
- ``--format json``：单 JSON 指标文档（与 :func:`collect_plugin_metrics` 同源）；
- 只读、不写库；``--json`` 由统一 CLI 输出 ``{ok, format, metrics}`` 载荷。
"""

from __future__ import annotations

import json
from typing import Any

from common.core.package import Problem
from devtools.services.plugin_metrics import collect_plugin_metrics, render_prometheus

from .output import CliResult, format_problem, problem_to_dict

__all__ = ["FORMAT_JSON", "FORMAT_PROMETHEUS", "run_runtime_metrics"]

FORMAT_PROMETHEUS = "prometheus"
FORMAT_JSON = "json"
_SUPPORTED_FORMATS = (FORMAT_PROMETHEUS, FORMAT_JSON)


def _invalid_format_result(raw_format: str) -> CliResult:
    problem = Problem(
        code="XADM-PKG-102",
        message=f"不支持的 --format：{raw_format}（仅支持 {' | '.join(_SUPPORTED_FORMATS)}）",
    )
    result = CliResult(payload={"ok": False, "problems": [problem_to_dict(problem)]}, exit_code=2)
    result.error_lines.append(format_problem(problem))
    return result


def run_runtime_metrics(options: dict[str, Any]) -> CliResult:
    """输出插件运行指标（默认 Prometheus 文本；``--format json`` 输出单 JSON；不写库）。"""

    raw_format = str(options.get("format") or FORMAT_PROMETHEUS).strip().lower()
    if raw_format not in _SUPPORTED_FORMATS:
        return _invalid_format_result(raw_format)
    metrics = collect_plugin_metrics()
    payload = {"ok": True, "format": raw_format, "metrics": metrics}
    result = CliResult(payload=payload, exit_code=0)
    if options.get("json_output"):
        return result
    if raw_format == FORMAT_JSON:
        result.lines.append(json.dumps(metrics, ensure_ascii=False, indent=2))
    else:
        result.lines.extend(render_prometheus(metrics).splitlines())
    return result
