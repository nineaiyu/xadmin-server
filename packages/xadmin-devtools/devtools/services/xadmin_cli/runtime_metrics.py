#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin runtime metrics`` 只读动作：输出插件运行指标（Prometheus 文本或 JSON）.

- ``--format prometheus``（默认）：Prometheus 文本格式（``# HELP`` / ``# TYPE`` + 指标行）；
- ``--format json``：单 JSON 指标文档（与 :func:`collect_plugin_metrics` 同源）；
- 只读、不写库；``--json`` 由统一 CLI 输出 ``{ok, format, metrics, perspective, note}`` 载荷。
- 不带 ``--url``：读的是**当前 CLI 进程**的本进程指标（未加载插件时为空属正常）；运行中服务指标请抓取
  ``GET /api/common/api/metrics``（需 ``METRICS_ENABLED=true`` 与 ``METRICS_TOKEN`` Bearer，
  已包含 ``xadmin_plugin_*`` 指标）。
- 带 ``--url <base_url>``：标准库 ``urllib`` GET ``<base_url>/api/common/api/metrics``
  （Header ``Authorization: Bearer <token>``；令牌优先 ``--token`` > 环境变量
  ``XADMIN_API_TOKEN`` / ``METRICS_TOKEN``），原样输出远端 Prometheus 文本并附
  ``perspective: "server"`` / ``source_url`` / ``endpoint``；HTTP 4xx/5xx / 连接失败 /
  UTF-8 解码失败返回 ``XADM-PKG-439`` 与非零退出码。
"""

from __future__ import annotations

import json
from typing import Any

from common.core.package import Problem
from devtools.services.plugin_metrics import collect_plugin_metrics, render_prometheus

from .output import CliResult, format_problem, problem_to_dict
from .runtime_routes import (
    API_TOKEN_ENV,
    REMOTE_PERSPECTIVE,
    fetch_remote_text,
    remote_error_result,
    resolve_remote_token,
)

__all__ = ["FORMAT_JSON", "FORMAT_PROMETHEUS", "PERSPECTIVE", "METRICS_NOTE", "run_runtime_metrics"]

FORMAT_PROMETHEUS = "prometheus"
FORMAT_JSON = "json"
_SUPPORTED_FORMATS = (FORMAT_PROMETHEUS, FORMAT_JSON)
PERSPECTIVE = "current-cli-process"
METRICS_NOTE = (
    "当前 CLI 进程视角（本进程未加载插件时为空属正常）；"
    "运行中服务指标请抓取 GET /api/common/api/metrics（需 METRICS_ENABLED=true 与 METRICS_TOKEN Bearer，已含 xadmin_plugin_* 指标）"
)
METRICS_ENDPOINT = "/api/common/api/metrics"
METRICS_REMOTE_NOTE = "运行中服务视角（远端 Prometheus 指标原文，已含 xadmin_plugin_* 指标）"
METRICS_TOKEN_ENV = "METRICS_TOKEN"
_METRICS_TOKEN_ENVS = (API_TOKEN_ENV, METRICS_TOKEN_ENV)


def _invalid_format_result(raw_format: str) -> CliResult:
    problem = Problem(
        code="XADM-PKG-102",
        message=f"不支持的 --format：{raw_format}（仅支持 {' | '.join(_SUPPORTED_FORMATS)}）",
    )
    result = CliResult(payload={"ok": False, "problems": [problem_to_dict(problem)]}, exit_code=2)
    result.error_lines.append(format_problem(problem))
    return result


def _remote_metrics(options: dict[str, Any], raw_format: str) -> CliResult:
    base = str(options.get("url") or "").strip().rstrip("/")
    base_payload: dict[str, Any] = {
        "format": raw_format,
        "perspective": REMOTE_PERSPECTIVE,
        "source_url": base,
        "endpoint": METRICS_ENDPOINT,
    }
    token = resolve_remote_token(options, env_names=_METRICS_TOKEN_ENVS)
    text, problem = fetch_remote_text(
        base,
        METRICS_ENDPOINT,
        token=token,
        auth_scheme="Bearer",
        accept="text/plain",
        auth_hint=(
            "；请通过 --token 或环境变量 XADMIN_API_TOKEN / METRICS_TOKEN 提供指标令牌"
            "（需服务端 METRICS_ENABLED=true 且 METRICS_TOKEN 已配置）"
        ),
    )
    if problem is not None or text is None:
        return remote_error_result(
            problem or Problem(code="XADM-PKG-439", message="远端指标响应为空", path=f"{base}{METRICS_ENDPOINT}"),
            payload=base_payload,
            json_output=bool(options.get("json_output")),
        )
    payload = {
        "ok": True,
        "format": raw_format,
        "metrics": text,
        "metrics_text": text,
        **base_payload,
        "note": METRICS_REMOTE_NOTE,
    }
    result = CliResult(payload=payload, exit_code=0)
    if options.get("json_output"):
        return result
    if raw_format == FORMAT_JSON:
        human_metrics = {
            "format": FORMAT_PROMETHEUS,
            "metrics_text": text,
            "perspective": REMOTE_PERSPECTIVE,
            "source_url": base,
            "endpoint": METRICS_ENDPOINT,
            "note": METRICS_REMOTE_NOTE,
        }
        result.lines.append(json.dumps(human_metrics, ensure_ascii=False, indent=2))
        return result
    result.lines.append(f"# perspective: {REMOTE_PERSPECTIVE}")
    result.lines.append(f"# source_url: {base}")
    result.lines.append(f"# endpoint: {METRICS_ENDPOINT}")
    result.lines.append(f"# {METRICS_REMOTE_NOTE}")
    result.lines.extend(text.splitlines())
    return result


def run_runtime_metrics(options: dict[str, Any]) -> CliResult:
    """输出插件运行指标（默认 Prometheus 文本；``--format json`` 输出单 JSON；不写库）。"""

    raw_format = str(options.get("format") or FORMAT_PROMETHEUS).strip().lower()
    if raw_format not in _SUPPORTED_FORMATS:
        return _invalid_format_result(raw_format)
    if str(options.get("url") or "").strip():
        return _remote_metrics(options, raw_format)
    metrics = collect_plugin_metrics()
    payload = {
        "ok": True,
        "format": raw_format,
        "metrics": metrics,
        "perspective": PERSPECTIVE,
        "note": METRICS_NOTE,
    }
    result = CliResult(payload=payload, exit_code=0)
    if options.get("json_output"):
        return result
    if raw_format == FORMAT_JSON:
        human_metrics = {**metrics, "perspective": PERSPECTIVE, "note": METRICS_NOTE}
        result.lines.append(json.dumps(human_metrics, ensure_ascii=False, indent=2))
    else:
        result.lines.append(f"# perspective: {PERSPECTIVE}")
        result.lines.append(f"# {METRICS_NOTE}")
        result.lines.extend(render_prometheus(metrics).splitlines())
    return result
