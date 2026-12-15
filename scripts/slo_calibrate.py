#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SLO 校准：聚合累积快照，给出观测分布、数据成熟度判定与目标值建议。

输入是 ``scripts/slo_snapshot.py --append`` 产出的 JSONL（默认读
``SLO_SNAPSHOT_FILE`` 或 ``tmp/slo_snapshots.jsonl``）。HTTP / 任务指标是
进程启动起累计值，单点无意义、跨重启趋势才有意义，因此按 UTC 自然日只保留
当日最后一条快照再统计。

数据成熟度门槛：跨度与数据点均 ≥ ``--min-days``（默认 90 天）。未达标时仍输出
观测摘要与临时建议，但明确标记「不得据临时建议修改正式 SLO」。

用法::

    python scripts/slo_calibrate.py [--file ...] [--json | --markdown] [--require-ready]

退出码：0 正常；1 文件/解析失败；2 指定 ``--require-ready`` 但数据未成熟。
"""

import argparse
import datetime
import json
import math
import os
import statistics
import sys
from pathlib import Path

DEFAULT_FILE = "tmp/slo_snapshots.jsonl"
# 候选档位：选不超过观测最差值的最高档（留出可达性），观测低于最低档时保留最低档并告警
AVAILABILITY_LADDER = (0.999, 0.995, 0.99)
LATENCY_LADDER = (0.1, 0.2, 0.5, 1.0, 2.0)
# 队列常态目标 / 告警阈值（与 ops/monitoring/alerts.yml 同口径）
QUEUE_TARGET = 100
QUEUE_ALERT = 500


def load_records(path: str) -> tuple[list[dict], int]:
    """读取 JSONL 快照：返回 (有效记录, 跳过行数)。空行/坏行/缺字段均跳过。"""
    records: list[dict] = []
    skipped = 0
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
            moment = datetime.datetime.fromisoformat(payload["ts"])
            if not isinstance(payload.get("result"), dict):
                raise ValueError("missing result")
        except (ValueError, KeyError, TypeError):
            skipped += 1
            continue
        records.append({**payload, "moment": moment})
    return records, skipped


def daily_latest(records: list[dict]) -> list[dict]:
    """按 UTC 自然日保留最后一条（累计指标同日多次采集只取最后一条）。"""
    latest: dict = {}
    for record in sorted(records, key=lambda item: item["moment"]):
        latest[record["moment"].date()] = record
    return [latest[key] for key in sorted(latest)]


def _values(daily: list[dict], key: str) -> list[float]:
    values = []
    for record in daily:
        value = (record["result"].get(key) or {}).get("value")
        if isinstance(value, (int, float)):
            values.append(float(value))
    return values


def _pick_floor(value: float, ladder: tuple) -> float:
    """选 ≤ value 的最高档（观测值本身可达）；低于全部档位时取最低档。"""
    candidates = [item for item in ladder if item <= value]
    return max(candidates) if candidates else min(ladder)


def _pick_ceil(value: float, ladder: tuple) -> float:
    """选 ≥ value 的最低档（目标不低于观测最差值）。"""
    candidates = [item for item in ladder if item >= value]
    return min(candidates) if candidates else max(ladder)


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 6) if values else None


def summarize(records: list[dict], skipped: int, min_days: int) -> dict:
    """聚合观测值并给出成熟度与建议（不修改任何文件）。"""
    daily = daily_latest(records)
    availability = _values(daily, "availability")
    latency = _values(daily, "p95_seconds")
    task_success = _values(daily, "task_success")
    queue = _values(daily, "queue_backlog")

    first_ts = daily[0]["moment"].isoformat(timespec="seconds") if daily else None
    last_ts = daily[-1]["moment"].isoformat(timespec="seconds") if daily else None
    span_days = (daily[-1]["moment"].date() - daily[0]["moment"].date()).days + 1 if daily else 0
    ready = span_days >= min_days and len(daily) >= min_days

    observed = {
        "availability": {
            "min": min(availability) if availability else None,
            "latest": availability[-1] if availability else None,
            "days": len(availability),
        },
        "p95_seconds": {
            "max": max(latency) if latency else None,
            "median": _median(latency),
            "latest": latency[-1] if latency else None,
            "days": len(latency),
        },
        "task_success": {
            "min": min(task_success) if task_success else None,
            "latest": task_success[-1] if task_success else None,
            "days": len(task_success),
        },
        "queue_backlog": {
            "max": max(queue) if queue else None,
            "latest": queue[-1] if queue else None,
            "days": len(queue),
        },
    }

    recommended: dict = {}
    if availability:
        target = _pick_floor(min(availability), AVAILABILITY_LADDER)
        recommended["availability"] = {"target": target, "note": "5xx 率告警维持 > 1% 持续 5 分钟"}
    if latency:
        target = _pick_ceil(max(latency), LATENCY_LADDER)
        recommended["p95_seconds"] = {"target": target, "note": "告警阈值建议 = 目标 × 2"}
    if task_success:
        target = _pick_floor(min(task_success), AVAILABILITY_LADDER)
        recommended["task_success"] = {"target": target, "note": "连续 5 个任务失败告警维持"}
    if queue:
        queue_max = max(queue)
        target = max(QUEUE_TARGET, math.ceil(queue_max / 100) * 100)
        recommended["queue_backlog"] = {
            "target": target,
            "warning": target,
            "alert": max(QUEUE_ALERT, target * 2),
            "note": "常态目标与告警阈值同步上调，避免长期噪声",
        }

    notes = []
    if not ready:
        notes.append(f"数据未成熟：{span_days} 天 / {len(daily)} 点，门槛 {min_days} 天且 {min_days} 点")
        notes.append("临时建议仅供观察，不得据此修改正式 SLO")
    if availability and min(availability) < min(AVAILABILITY_LADDER):
        notes.append("可用性观测低于候选档位下限，先排障再校准")
    if task_success and min(task_success) < min(AVAILABILITY_LADDER):
        notes.append("任务成功率观测低于候选档位下限，先排障再校准")

    return {
        "data": {
            "points": len(daily),
            "skipped": skipped,
            "span_days": span_days,
            "first_ts": first_ts,
            "last_ts": last_ts,
            "min_days": min_days,
        },
        "ready": ready,
        "observed": observed,
        "recommended": recommended,
        "provisional": not ready,
        "notes": notes,
    }


def _percent(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.3f}%"


def _seconds(value: float | None) -> str:
    return "-" if value is None else f"{value:g}s"


def render_text(report: dict) -> str:
    data = report["data"]
    observed = report["observed"]
    lines = [
        "SLO 校准报告",
        "=" * 70,
        f"数据点 {data['points']} / 跨度 {data['span_days']} 天 / 跳过 {data['skipped']} 行"
        f"（门槛 {data['min_days']} 天）",
        f"成熟度：{'达标' if report['ready'] else '未达标'}",
        "",
        f"HTTP 可用性 : 最差 {_percent(observed['availability']['min'])}"
        f" / 最新 {_percent(observed['availability']['latest'])}"
        f"（{observed['availability']['days']} 天有样本）",
        f"API P95    : 最差 {_seconds(observed['p95_seconds']['max'])}"
        f" / 中位 {_seconds(observed['p95_seconds']['median'])}"
        f"（{observed['p95_seconds']['days']} 天有样本）",
        f"任务成功率 : 最差 {_percent(observed['task_success']['min'])}"
        f" / 最新 {_percent(observed['task_success']['latest'])}",
        f"队列积压   : 最高 {observed['queue_backlog']['max']}",
    ]
    if report["recommended"]:
        lines.extend(["", "目标建议（临时，数据成熟后复核）:"])
        for key, item in report["recommended"].items():
            if key == "p95_seconds":
                lines.append(f"  - {key}: 目标 < {item['target']:g}s；{item['note']}")
            elif key == "availability":
                lines.append(f"  - {key}: 目标 ≥ {_percent(item['target'])}；{item['note']}")
            elif key == "task_success":
                lines.append(f"  - {key}: 目标 ≥ {_percent(item['target'])}；{item['note']}")
            else:
                lines.append(f"  - {key}: 常态 < {item['target']}，告警 > {item['alert']}；{item['note']}")
    if report["notes"]:
        lines.extend(["", "说明:"])
        lines.extend(f"  - {note}" for note in report["notes"])
    return "\n".join(lines)


def render_markdown(report: dict) -> str:
    """渲染可直接回填 docs/metrics.md 的表格。"""
    data = report["data"]
    observed = report["observed"]
    status = "达标" if report["ready"] else "未达标"
    rows = [
        "| SLO | 观测最差 | 观测最新 | 建议目标 |",
        "|-----|----------|----------|----------|",
        f"| HTTP 可用性 | {_percent(observed['availability']['min'])} "
        f"| {_percent(observed['availability']['latest'])} "
        f"| {_percent(report['recommended'].get('availability', {}).get('target'))} |",
        f"| API P95 | {_seconds(observed['p95_seconds']['max'])} "
        f"| {_seconds(observed['p95_seconds']['latest'])} "
        f"| < {_seconds(report['recommended'].get('p95_seconds', {}).get('target'))} |",
        f"| 任务成功率 | {_percent(observed['task_success']['min'])} "
        f"| {_percent(observed['task_success']['latest'])} "
        f"| {_percent(report['recommended'].get('task_success', {}).get('target'))} |",
        f"| 队列积压 | {observed['queue_backlog']['max']} "
        f"| {observed['queue_backlog']['latest']} "
        f"| {report['recommended'].get('queue_backlog', {}).get('target', '-')} |",
        "",
        f"> 数据成熟度：{status}（{data['points']} 点 / {data['span_days']} 天，门槛 {data['min_days']} 天）",
    ]
    return "\n".join(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="SLO 校准（聚合快照并给出目标建议）")
    parser.add_argument("--file", default=os.environ.get("SLO_SNAPSHOT_FILE", DEFAULT_FILE), help="快照 JSONL 路径")
    parser.add_argument("--min-days", type=int, default=90, help="数据成熟度门槛（默认 90 天）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--markdown", action="store_true", help="输出 Markdown 表格")
    parser.add_argument("--require-ready", action="store_true", help="数据未成熟时退出码 2")
    args = parser.parse_args()

    try:
        records, skipped = load_records(args.file)
    except OSError as exc:
        print(f"读取快照失败：{exc}", file=sys.stderr)
        return 1
    report = summarize(records, skipped, args.min_days)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif args.markdown:
        print(render_markdown(report))
    else:
        print(render_text(report))
    if args.require_ready and not report["ready"]:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
