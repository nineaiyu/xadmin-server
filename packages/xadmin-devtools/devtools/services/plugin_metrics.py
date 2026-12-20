#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件运行指标聚合与 Prometheus 文本导出.

- :func:`collect_plugin_metrics`：聚合沙箱统计、运行时 watcher 统计、运行时插件状态计数、
  领域事件 outbox 状态计数、进程角色与版本信息；不写库，任一分项不可用（无 host / 无 DB /
  服务异常）时降级为空统计，不抛出。
- :func:`render_prometheus`：把指标字典渲染为 Prometheus 文本格式（``# HELP`` / ``# TYPE`` +
  指标行）；label 值按 exposition 规范转义；无数据时仍输出合法的 HELP / TYPE 与零值基线。
  标签只使用低基数维度（executor / driver / status / state / version / process_role），
  不把 package_id 等无界值放进 label。

``collect_plugin_metrics`` 支持注入 ``runtime_host`` / ``sandbox_manager`` / ``outbox_snapshot``
便于测试；``render_prometheus`` 接受任意指标字典（``None`` 时现采）。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from common.utils import get_logger

logger = get_logger(__name__)

#: 注入哨兵：区分「未提供」与显式 ``None``（显式 None 表示该分项不可用）
_UNSET: Any = object()
#: 沙箱统计字段（与 common.core.plugin.sandbox.STAT_KEYS 对齐，避免导入即初始化沙箱）
SANDBOX_STAT_KEYS = ("executed", "succeeded", "failed", "timed_out", "circuit_open", "busy", "degraded")
#: 出箱状态基线（保证无数据时仍有稳定的零值时间序列）
OUTBOX_STATUSES = ("pending", "processing", "delivered", "dead")
#: 熔断状态基线
CIRCUIT_STATES = ("closed", "open", "half_open")


# ---------------------------------------------------------------- 采集


def _iso_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _resolve_version() -> str:
    try:
        from server.const import VERSION

        return str(VERSION or "").strip()
    except Exception:  # noqa: BLE001 版本事实源不可读时降级为空串
        return ""


def _resolve_role() -> str:
    try:
        from devtools.services.plugin_runtime_startup import process_role

        return str(process_role() or "").strip()
    except Exception:  # noqa: BLE001 进程角色识别失败时降级为空串
        return ""


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _normalize_stats(raw: Any) -> dict[str, int]:
    stats = raw if isinstance(raw, dict) else {}
    return {key: int(stats.get(key, 0) or 0) for key in SANDBOX_STAT_KEYS}


def _empty_sandbox() -> dict[str, Any]:
    return {
        "available": False,
        "policy": {},
        "inprocess": _normalize_stats({}),
        "subprocess": _normalize_stats({}),
        "circuits": dict.fromkeys(CIRCUIT_STATES, 0),
    }


def _summarize_circuits(raw: Any) -> dict[str, int]:
    circuits = dict.fromkeys(CIRCUIT_STATES, 0)
    if not isinstance(raw, dict):
        return circuits
    for entry in raw.values():
        state = str(entry.get("state") or "closed") if isinstance(entry, dict) else "closed"
        circuits[state] = circuits.get(state, 0) + 1
    return circuits


def _collect_sandbox(manager: Any = _UNSET) -> dict[str, Any]:
    if manager is _UNSET:
        try:
            from common.core.plugin.sandbox import get_sandbox_manager

            manager = get_sandbox_manager()
        except Exception:  # noqa: BLE001 沙箱管理器不可用时降级为空统计
            return _empty_sandbox()
    if manager is None:
        return _empty_sandbox()
    try:
        snapshot = manager.health_snapshot()
    except Exception:  # noqa: BLE001 健康快照失败时降级为空统计
        return _empty_sandbox()
    if not isinstance(snapshot, dict):
        return _empty_sandbox()
    policy = _as_dict(snapshot.get("policy"))
    return {
        "available": True,
        "policy": policy,
        "inprocess": _normalize_stats(snapshot.get("inprocess")),
        "subprocess": _normalize_stats(snapshot.get("subprocess")),
        "circuits": _summarize_circuits(snapshot.get("circuits")),
    }


def _empty_runtime() -> dict[str, Any]:
    return {"available": False, "watching": False, "root": "", "generation": 0, "watch": {}}


def _empty_plugins() -> dict[str, Any]:
    return {"available": False, "total": 0, "available_count": 0, "enabled": 0, "errors": 0, "by_state": {}}


def _resolve_runtime_host(runtime_host: Any) -> Any:
    if runtime_host is not _UNSET:
        return runtime_host
    try:
        from devtools.services.plugin_runtime_startup import get_runtime_host

        return get_runtime_host()
    except Exception:  # noqa: BLE001 运行时宿主不可用（未配置 / 无 DB）时降级
        return None


def _collect_plugins_payload(health: dict[str, Any]) -> dict[str, Any]:
    entries = _as_list(health.get("plugins"))
    by_state: dict[str, int] = {}
    for item in entries:
        if not isinstance(item, dict):
            continue
        state = str(item.get("state") or "unknown")
        by_state[state] = by_state.get(state, 0) + 1
    counts = _as_dict(health.get("counts"))
    return {
        "available": True,
        "total": int(counts.get("total", len(entries)) or 0),
        "available_count": int(counts.get("available", 0) or 0),
        "enabled": int(counts.get("enabled", 0) or 0),
        "errors": int(counts.get("errors", 0) or 0),
        "by_state": dict(sorted(by_state.items())),
    }


def _collect_runtime_and_plugins(runtime_host: Any = _UNSET) -> tuple[dict[str, Any], dict[str, Any]]:
    runtime = _empty_runtime()
    plugins = _empty_plugins()
    host = _resolve_runtime_host(runtime_host)
    if host is None:
        return runtime, plugins
    try:
        raw_stats = host.watch_stats()
    except Exception:  # noqa: BLE001 watcher 统计读取失败时保留空统计
        raw_stats = None
    if isinstance(raw_stats, dict):
        stats = dict(raw_stats)
        runtime = {
            "available": True,
            "watching": bool(stats.get("watcher_alive")),
            "root": str(getattr(host, "root", "") or ""),
            "generation": int(getattr(host, "applied_generation", 0) or 0),
            "watch": stats,
        }
    try:
        health = host.health()
    except Exception:  # noqa: BLE001 健康快照失败（如无 DB）时插件计数降级
        return runtime, plugins
    if isinstance(health, dict):
        plugins = _collect_plugins_payload(health)
    return runtime, plugins


def _collect_outbox() -> dict[str, Any]:
    payload: dict[str, Any] = {
        "available": False,
        "enabled": False,
        "counts": {},
        "enqueue_failures": 0,
        "enqueue_last_error": "",
    }
    try:
        from devtools.services import event_outbox
    except Exception:  # noqa: BLE001 出箱服务不可用时降级为空统计
        return payload
    try:
        failure = event_outbox.outbox_enqueue_failure_stats()
        payload["enqueue_failures"] = int(failure.get("failures", 0) or 0)
        payload["enqueue_last_error"] = str(failure.get("last_error", "") or "")
    except Exception:  # noqa: BLE001 入箱失败统计读取失败忽略
        pass
    try:
        payload["enabled"] = bool(event_outbox.event_outbox_enabled())
    except Exception:  # noqa: BLE001 出箱开关读取失败按关闭处理
        pass
    try:
        model = event_outbox._get_outbox_model()
    except Exception:  # noqa: BLE001 出箱模型不可用时降级
        model = None
    if model is None:
        return payload
    try:
        from django.db.models import Count

        rows = model.objects.values("status").annotate(total=Count("pk"))
        payload["counts"] = {str(row["status"]): int(row["total"]) for row in rows}
    except Exception:  # noqa: BLE001 无数据库 / 未迁移时降级跳过出箱计数
        return payload
    payload["available"] = True
    return payload


def collect_plugin_metrics(
    *,
    runtime_host: Any = _UNSET,
    sandbox_manager: Any = _UNSET,
    outbox_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """聚合插件可观测性指标（JSON 友好；任一分项不可用时降级，不抛出、不写库）。"""

    runtime, plugins = _collect_runtime_and_plugins(runtime_host)
    outbox = dict(outbox_snapshot) if isinstance(outbox_snapshot, dict) else _collect_outbox()
    return {
        "generated_at": _iso_now(),
        "version": _resolve_version(),
        "process_role": _resolve_role(),
        "sandbox": _collect_sandbox(sandbox_manager),
        "runtime": runtime,
        "outbox": outbox,
        "plugins": plugins,
    }


# ---------------------------------------------------------------- Prometheus 渲染


def escape_label_value(value: Any) -> str:
    """按 Prometheus exposition 规范转义 label 值（反斜杠 / 双引号 / 换行）。"""

    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _format_value(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    try:
        return str(int(value))
    except (TypeError, ValueError):
        return "0"


def _merge_labels(labels: dict[str, Any] | None, extra: Mapping[str, Any] | None) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    if extra:
        merged.update(extra)
    if labels:
        merged.update(labels)
    return merged


def _sample(
    name: str,
    labels: dict[str, Any] | None,
    value: Any,
    extra: Mapping[str, Any] | None = None,
) -> str:
    merged = _merge_labels(labels, extra)
    if not merged:
        return f"{name} {_format_value(value)}"
    inner = ",".join(f'{key}="{escape_label_value(merged[key])}"' for key in sorted(merged))
    return f"{name}{{{inner}}} {_format_value(value)}"


def instance_label() -> str:
    """进程实例标签值：``XADMIN_INSTANCE`` 优先，否则 ``pid:<pid>``（多 worker 下按进程区分）."""

    configured = os.environ.get("XADMIN_INSTANCE", "").strip()
    return configured or f"pid:{os.getpid()}"


def _append_family(lines: list[str], name: str, kind: str, help_text: str) -> None:
    lines.append(f"# HELP {name} {help_text}")
    lines.append(f"# TYPE {name} {kind}")


def _render_sandbox(lines: list[str], sandbox: dict[str, Any], extra: Mapping[str, Any] | None = None) -> None:
    for key in SANDBOX_STAT_KEYS:
        _append_family(
            lines,
            f"xadmin_plugin_sandbox_{key}_total",
            "counter",
            f"插件沙箱 {key} 次数（按执行器区分）",
        )
    for executor in ("inprocess", "subprocess"):
        stats = _as_dict(sandbox.get(executor))
        for key in SANDBOX_STAT_KEYS:
            lines.append(
                _sample(f"xadmin_plugin_sandbox_{key}_total", {"executor": executor}, stats.get(key, 0), extra)
            )
    _append_family(lines, "xadmin_plugin_sandbox_circuits", "gauge", "插件沙箱熔断器数量（按状态）")
    circuits = _as_dict(sandbox.get("circuits"))
    for state in CIRCUIT_STATES:
        lines.append(_sample("xadmin_plugin_sandbox_circuits", {"state": state}, circuits.get(state, 0), extra))


def _render_watch(lines: list[str], runtime: dict[str, Any], extra: Mapping[str, Any] | None = None) -> None:
    watch = _as_dict(runtime.get("watch"))
    driver = str(watch.get("driver") or "unknown")
    labels = {"driver": driver}
    counters = (
        ("polls", "watcher 轮询 / 事件唤醒次数"),
        ("watch_events", "watchdog 文件系统事件唤醒次数"),
        ("changes", "检测到文件变化的次数"),
        ("reloads", "热重载插件次数"),
        ("syncs", "同步次数"),
        ("failures", "失败次数"),
    )
    for key, help_text in counters:
        name = f"xadmin_plugin_watch_{key}_total"
        _append_family(lines, name, "counter", help_text)
        lines.append(_sample(name, labels, watch.get(key, 0), extra))
    _append_family(lines, "xadmin_plugin_watch_alive", "gauge", "watcher 线程是否存活")
    lines.append(_sample("xadmin_plugin_watch_alive", labels, bool(watch.get("watcher_alive")), extra))
    _append_family(lines, "xadmin_plugin_watch_threads", "gauge", "进程内 watcher 线程数")
    lines.append(_sample("xadmin_plugin_watch_threads", labels, watch.get("watcher_threads", 0), extra))
    _append_family(lines, "xadmin_plugin_watch_interval_seconds", "gauge", "watcher 轮询间隔（秒）")
    interval = watch.get("interval")
    lines.append(
        _sample(
            "xadmin_plugin_watch_interval_seconds",
            labels,
            interval if isinstance(interval, (int, float)) else 0,
            extra,
        )
    )


def _render_outbox(lines: list[str], outbox: dict[str, Any], extra: Mapping[str, Any] | None = None) -> None:
    counts = _as_dict(outbox.get("counts"))
    _append_family(lines, "xadmin_plugin_outbox_events", "gauge", "领域事件出箱记录数（按状态）")
    statuses = sorted(set(OUTBOX_STATUSES) | {str(key) for key in counts})
    for status in statuses:
        lines.append(_sample("xadmin_plugin_outbox_events", {"status": status}, counts.get(status, 0), extra))
    _append_family(lines, "xadmin_plugin_outbox_enqueue_failures_total", "counter", "领域事件入箱失败次数")
    lines.append(_sample("xadmin_plugin_outbox_enqueue_failures_total", None, outbox.get("enqueue_failures", 0), extra))


def _render_plugins(lines: list[str], plugins: dict[str, Any], extra: Mapping[str, Any] | None = None) -> None:
    by_state = _as_dict(plugins.get("by_state"))
    _append_family(lines, "xadmin_plugin_runtime_plugins", "gauge", "运行时插件数量（按状态）")
    if by_state:
        for state in sorted(str(key) for key in by_state):
            lines.append(_sample("xadmin_plugin_runtime_plugins", {"state": state}, by_state.get(state, 0), extra))
    else:
        lines.append(_sample("xadmin_plugin_runtime_plugins", {"state": "enabled"}, 0, extra))
    _append_family(lines, "xadmin_plugin_runtime_plugins_total", "gauge", "运行时插件总数")
    fallback_total = 0
    for value in by_state.values():
        fallback_total += int(value or 0)
    raw_total = plugins.get("total")
    total = (
        int(raw_total) if isinstance(raw_total, (int, float)) and not isinstance(raw_total, bool) else fallback_total
    )
    lines.append(_sample("xadmin_plugin_runtime_plugins_total", None, total, extra))


def _render_info(lines: list[str], metrics: dict[str, Any], extra: Mapping[str, Any] | None = None) -> None:
    _append_family(lines, "xadmin_plugin_info", "gauge", "xadmin 插件子系统信息")
    labels = {
        "version": metrics.get("version") or "unknown",
        "process_role": metrics.get("process_role") or "unknown",
    }
    lines.append(_sample("xadmin_plugin_info", labels, 1, extra))


def render_prometheus(
    metrics: dict[str, Any] | None = None,
    *,
    labels: Mapping[str, Any] | None = None,
) -> str:
    """把插件指标字典渲染为 Prometheus 文本格式（``None`` 时现采；无数据也输出合法文本）.

    ``labels`` 追加到每条样本（如进程级 ``instance`` 标签），默认不追加以保持既有输出。
    """

    data = metrics if isinstance(metrics, dict) else collect_plugin_metrics()
    extra = dict(labels or {}) or None
    lines: list[str] = []
    sandbox = _as_dict(data.get("sandbox"))
    runtime = _as_dict(data.get("runtime"))
    outbox = _as_dict(data.get("outbox"))
    plugins = _as_dict(data.get("plugins"))
    _render_sandbox(lines, sandbox, extra)
    _render_watch(lines, runtime, extra)
    _render_outbox(lines, outbox, extra)
    _render_plugins(lines, plugins, extra)
    _render_info(lines, data, extra)
    return "\n".join(lines) + "\n"


def collect_plugin_metrics_prometheus() -> str:
    """宿主 /api/common/api/metrics 采集器：进程内插件指标（带 ``instance`` 进程标签）."""

    return render_prometheus(labels={"instance": instance_label()})


__all__ = [
    "CIRCUIT_STATES",
    "OUTBOX_STATUSES",
    "SANDBOX_STAT_KEYS",
    "collect_plugin_metrics",
    "collect_plugin_metrics_prometheus",
    "escape_label_value",
    "instance_label",
    "render_prometheus",
]
