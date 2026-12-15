# -*- coding: utf-8 -*-
"""SLO 校准脚本单测：JSONL 解析、按日聚合、成熟度门槛与目标建议。"""

import datetime
import json
import sys

from scripts.slo_calibrate import (
    daily_latest,
    load_records,
    main,
    render_markdown,
    render_text,
    summarize,
)


def _record(ts: str, availability=None, p95=None, task=None, queue=None) -> dict:
    return {
        "ts": ts,
        "result": {
            "availability": {"total": 100, "5xx": 0, "value": availability},
            "p95_seconds": {"samples": 100, "value": p95},
            "task_success": {"total": 100, "success": 99, "value": task},
            "queue_backlog": {"value": queue, "queues": {"celery": queue or 0}},
        },
    }


def _write(tmp_path, records) -> str:
    target = tmp_path / "slo_snapshots.jsonl"
    target.write_text("\n".join(json.dumps(item) for item in records) + "\n", encoding="utf-8")
    return str(target)


def _daily_records(days: int, **overrides) -> list[dict]:
    start = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    return [_record((start + datetime.timedelta(days=offset)).isoformat(), **overrides) for offset in range(days)]


class TestLoad:
    def test_skips_invalid_lines(self, tmp_path):
        target = tmp_path / "snapshots.jsonl"
        target.write_text(
            "\n".join(
                [
                    json.dumps(_record("2026-01-01T00:00:00+00:00", availability=1.0)),
                    "not-json",
                    json.dumps({"ts": "bad-time", "result": {}}),
                    json.dumps({"ts": "2026-01-02T00:00:00+00:00"}),
                ]
            ),
            encoding="utf-8",
        )
        records, skipped = load_records(str(target))
        assert len(records) == 1 and skipped == 3

    def test_daily_latest_keeps_last_snapshot_of_day(self):
        records = [
            _record("2026-01-01T01:00:00+00:00", availability=0.9),
            _record("2026-01-01T06:00:00+00:00", availability=0.99),
            _record("2026-01-02T06:00:00+00:00", availability=1.0),
        ]
        daily = daily_latest([{**item, "moment": datetime.datetime.fromisoformat(item["ts"])} for item in records])
        assert [item["result"]["availability"]["value"] for item in daily] == [0.99, 1.0]


class TestSummarize:
    def test_not_ready_below_threshold(self):
        report = summarize(
            [{**item, "moment": datetime.datetime.fromisoformat(item["ts"])} for item in _daily_records(89)],
            skipped=0,
            min_days=90,
        )
        assert report["ready"] is False
        assert report["data"]["span_days"] == 89
        assert report["provisional"] is True
        assert any("不得据此修改" in note for note in report["notes"])

    def test_ready_at_threshold_and_recommends_achievable_targets(self):
        records = _daily_records(90, availability=0.997, p95=0.3, task=0.995, queue=42)
        report = summarize(
            [{**item, "moment": datetime.datetime.fromisoformat(item["ts"])} for item in records],
            skipped=0,
            min_days=90,
        )
        assert report["ready"] is True
        assert report["recommended"]["availability"]["target"] == 0.995
        assert report["recommended"]["p95_seconds"]["target"] == 0.5
        assert report["recommended"]["task_success"]["target"] == 0.995
        assert report["recommended"]["queue_backlog"]["target"] == 100

    def test_queue_threshold_scales_with_observed_peak(self):
        records = _daily_records(3, queue=240)
        report = summarize(
            [{**item, "moment": datetime.datetime.fromisoformat(item["ts"])} for item in records],
            skipped=0,
            min_days=90,
        )
        assert report["recommended"]["queue_backlog"]["target"] == 300
        assert report["recommended"]["queue_backlog"]["alert"] == 600

    def test_empty_input_has_no_values(self):
        report = summarize([], skipped=0, min_days=90)
        assert report["ready"] is False
        assert report["observed"]["availability"]["min"] is None
        assert report["recommended"] == {}


class TestRender:
    def test_text_reports_insufficient_data(self, tmp_path):
        records = _daily_records(2, availability=1.0, p95=0.01, task=0.999, queue=0)
        report = summarize(
            [{**item, "moment": datetime.datetime.fromisoformat(item["ts"])} for item in records],
            skipped=0,
            min_days=90,
        )
        text = render_text(report)
        assert "未达标" in text and "数据未成熟" in text

    def test_markdown_table_contains_all_four_slos(self, tmp_path):
        records = _daily_records(2, availability=1.0, p95=0.01, task=0.999, queue=0)
        report = summarize(
            [{**item, "moment": datetime.datetime.fromisoformat(item["ts"])} for item in records],
            skipped=0,
            min_days=90,
        )
        markdown = render_markdown(report)
        for label in ("HTTP 可用性", "API P95", "任务成功率", "队列积压"):
            assert label in markdown


class TestCli:
    def test_require_ready_returns_2_when_immature(self, tmp_path, monkeypatch, capsys):
        path = _write(tmp_path, _daily_records(2, availability=1.0, p95=0.01, task=0.999, queue=0))
        monkeypatch.setattr(sys, "argv", ["slo_calibrate.py", "--file", path, "--require-ready"])
        assert main() == 2
        assert "未达标" in capsys.readouterr().out

    def test_missing_file_returns_1(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(sys, "argv", ["slo_calibrate.py", "--file", str(tmp_path / "absent.jsonl")])
        assert main() == 1
        assert "读取快照失败" in capsys.readouterr().err
