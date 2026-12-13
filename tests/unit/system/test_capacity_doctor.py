# -*- coding: utf-8 -*-
"""大表容量自检口径：阈值判定、缺失表告警与降级路径。"""

from types import SimpleNamespace

import pytest

from system.utils.platform import capacity_doctor
from system.utils.platform.capacity_doctor import (
    HOT_TABLE_ROW_THRESHOLD,
    PARTITION_ROW_THRESHOLD,
    capacity_findings,
    capacity_tables,
    format_size,
    report_table_capacity,
)


def _report_collector():
    lines = []

    def report(mark, name, detail, fix=None):
        lines.append({"mark": mark, "name": name, "detail": detail, "fix": fix})

    return lines, report


class TestFormatSize:
    def test_bytes_units(self):
        assert format_size(0) == "0 B"
        assert format_size(512) == "512 B"
        assert format_size(1024) == "1.0 KB"
        assert format_size(1536) == "1.5 KB"
        assert format_size(1024**3) == "1.0 GB"
        assert format_size(None) == "0 B"


class TestCapacityFindings:
    def test_below_threshold_passes(self):
        findings = capacity_findings([("操作日志", "t")], {"t": {"rows": 10, "bytes": 2048}})
        assert [item["level"] for item in findings] == ["pass"]
        assert "分区评估阈值" in findings[0]["detail"]

    def test_hot_table_level_keeps_pass_with_note(self):
        findings = capacity_findings([("操作日志", "t")], {"t": {"rows": HOT_TABLE_ROW_THRESHOLD, "bytes": 1}})
        assert findings[0]["level"] == "pass"
        assert "已达热表量级" in findings[0]["detail"]

    def test_partition_threshold_warns_with_fix(self):
        findings = capacity_findings([("操作日志", "t")], {"t": {"rows": PARTITION_ROW_THRESHOLD, "bytes": 1}})
        assert findings[0]["level"] == "warn"
        assert "分区" in findings[0]["fix"]

    def test_missing_table_warns_with_migrate_fix(self):
        findings = capacity_findings([("操作日志", "missing")], {})
        assert findings[0]["level"] == "warn"
        assert "migrate" in findings[0]["fix"]


class TestReportTableCapacity:
    @pytest.mark.django_db
    def test_tracked_tables_are_reported(self):
        lines, report = _report_collector()
        report_table_capacity(report)
        tracked = capacity_tables()
        if not tracked:  # pragma: no cover - 模型注册异常才会走到
            pytest.skip("容量跟踪模型未注册")
        reported = {line["name"] for line in lines}
        for title, _table in tracked:
            assert f"大表容量·{title}" in reported
        assert all(line["mark"] in {"✅", "⚠️"} for line in lines)

    def test_non_postgresql_skips(self, monkeypatch):
        monkeypatch.setattr(capacity_doctor, "connection", SimpleNamespace(vendor="sqlite"))
        lines, report = _report_collector()
        report_table_capacity(report)
        assert len(lines) == 1
        assert "跳过" in lines[0]["detail"]

    def test_query_failure_degrades_to_warning(self, monkeypatch):
        def _raise(_tables):
            raise RuntimeError("boom")

        monkeypatch.setattr(capacity_doctor, "collect_table_capacity", _raise)
        lines, report = _report_collector()
        report_table_capacity(report)
        assert lines[0]["mark"] == "⚠️"
        assert "跳过" in lines[0]["detail"]
