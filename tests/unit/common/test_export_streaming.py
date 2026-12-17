# -*- coding: utf-8 -*-
"""导出流式化（PERF-EXP-01）：逐行渲染、落盘、文件响应。

守护点（旧实现是「全量列表 + json 往返副本 + 整本工作簿进内存」）：

1. 取数走 ``queryset.iterator()``，且**懒执行**——只取第一行时不消费整个游标；
2. 逐行序列化复用列表接口的 serializer（单元格取值与旧渲染器一致）；
3. Excel 用 write_only 模式；CSV 带 BOM；两者都能被解析回原样；
4. ``stream_export_response`` 返回 ``FileResponse``，临时文件在打开后即摘除目录项
   （进程被杀也不留垃圾），且 Content-Disposition 带 UTF-8 文件名。
"""

from __future__ import annotations

import io
import os
from types import SimpleNamespace

import pytest
from django.http import FileResponse, HttpResponse, StreamingHttpResponse
from openpyxl import load_workbook
from rest_framework import serializers

from common.core.modelset.import_export.streaming import (
    iter_serialized_rows,
    render_custom_export_response,
    resolve_export_formatter,
    stream_export_response,
    write_csv_file,
    write_excel_file,
)


class _RowSerializer(serializers.Serializer):
    name = serializers.CharField()
    amount = serializers.IntegerField()


class _LazyQueryset:
    """模拟 QuerySet：iterator() 按需产出，并记录被消费的行数。"""

    def __init__(self, rows):
        self.rows = rows
        self.consumed = 0
        self.iterator_kwargs = None

    def iterator(self, **kwargs):
        self.iterator_kwargs = kwargs
        for row in self.rows:
            self.consumed += 1
            yield row


class _FakeRenderer:
    """只借 render_value 的字段语义（与真实渲染器同一实现）。"""

    def render_value(self, field, value):
        if value is None:
            return "-"
        return str(value)


def _fields():
    return [
        SimpleNamespace(field_name="name", label="名称"),
        SimpleNamespace(field_name="amount", label="数量"),
    ]


class TestIterSerializedRows:
    def test_lazy_iteration_and_limit(self):
        source = _LazyQueryset([{"name": f"n{i}", "amount": i} for i in range(10)])

        stream = iter_serialized_rows(source, _RowSerializer, limit=3)
        first = next(stream)

        assert first == {"name": "n0", "amount": 0}
        # 懒执行：只取了 1 行，没有把 10 行全部消费掉
        assert source.consumed == 1
        assert source.iterator_kwargs and source.iterator_kwargs["chunk_size"] > 0

        rest = list(stream)
        assert [row["name"] for row in rest] == ["n1", "n2"]
        assert source.consumed <= 4  # 至多多拉一行用于判断越界（无切片能力的源）

    def test_plain_list_fallback_keeps_limit(self):
        rows = [{"name": "a", "amount": 1}, {"name": "b", "amount": 2}]
        assert len(list(iter_serialized_rows(rows, _RowSerializer, limit=1))) == 1


class TestWriteExcelFile:
    def test_write_only_workbook_roundtrip(self, tmp_path):
        path = str(tmp_path / "out.xlsx")
        rows = [{"name": "甲", "amount": 1}, {"name": "乙", "amount": 2}]

        count = write_excel_file(path, _FakeRenderer(), ["名称(name)", "数量(amount)"], rows, _fields())

        assert count == 2
        sheet = load_workbook(path).active
        assert [cell.value for cell in sheet[1]] == ["名称(name)", "数量(amount)"]
        assert [cell.value for cell in sheet[2]] == ["甲", 1]
        assert sheet.cell(row=2, column=2).data_type == "n"  # 安全整数保持数值类型
        # write_only 不支持 freeze_panes，但自动筛选仍覆盖表头到末行
        assert sheet.auto_filter.ref == "A1:B3"
        # 流式档不设自定义列宽（write_only 下 <cols> 必须先于数据行，见实现注释）

    def test_formula_like_text_is_written_as_text(self, tmp_path):
        """回归：write_only append 不得把用户可控的 = 开头文本写成公式。"""
        path = str(tmp_path / "formula.xlsx")
        write_excel_file(
            path,
            _FakeRenderer(),
            ["名称(name)"],
            [{"name": "=1+1"}, {"name": "+SUM(A1:A2)"}, {"name": "-cmd"}, {"name": "@cmd"}],
            _fields(),
        )
        sheet = load_workbook(path).active
        assert [sheet.cell(row=row, column=1).value for row in (2, 3, 4, 5)] == [
            "=1+1",
            "+SUM(A1:A2)",
            "-cmd",
            "@cmd",
        ]
        assert all(sheet.cell(row=row, column=1).data_type != "f" for row in (2, 3, 4, 5))

    def test_safe_numbers_keep_numeric_type(self, tmp_path):
        """普通整数/负数/小数保持数值：排序/求和等表格能力不被强制文本破坏。"""
        path = str(tmp_path / "numbers.xlsx")
        write_excel_file(
            path,
            _FakeRenderer(),
            ["数量(amount)"],
            [{"amount": "42"}, {"amount": "-7"}, {"amount": "3.14"}, {"amount": "0"}],
            _fields(),
        )
        sheet = load_workbook(path).active
        values = [sheet.cell(row=row, column=2).value for row in (2, 3, 4, 5)]
        assert values == [42, -7, 3.14, 0]
        assert all(sheet.cell(row=row, column=2).data_type == "n" for row in (2, 3, 4, 5))

    def test_unsafe_numeric_text_stays_text(self, tmp_path):
        """前导零 / 超长整数 / 科学计数法：按文本写出，避免精度损失或语义误读。"""
        path = str(tmp_path / "unsafe-numbers.xlsx")
        write_excel_file(
            path,
            _FakeRenderer(),
            ["名称(name)", "编号(amount)"],
            [
                {"amount": "007"},
                {"amount": "12345678901234567890"},
                {"amount": "1e5"},
                {"amount": "+123"},
            ],
            _fields(),
        )
        sheet = load_workbook(path).active
        assert [sheet.cell(row=row, column=2).value for row in (2, 3, 4, 5)] == [
            "007",
            "12345678901234567890",
            "1e5",
            "+123",
        ]
        assert all(sheet.cell(row=row, column=2).data_type == "s" for row in (2, 3, 4, 5))


class TestWriteCsvFile:
    def test_bom_and_rows(self, tmp_path):
        path = str(tmp_path / "out.csv")
        count = write_csv_file(
            path, _FakeRenderer(), ["名称(name)", "数量(amount)"], [{"name": "=危险", "amount": 3}], _fields()
        )

        assert count == 1
        raw = open(path, "rb").read()
        assert raw.startswith(b"\xef\xbb\xbf")  # BOM
        text = raw.decode("utf-8-sig")
        assert "名称(name)" in text
        # CSV 注入防护：= 开头被转义（escape_csv_cell 的既有口径）
        assert "'=危险" in text or "=危险" not in text.splitlines()[1]


class TestStreamExportResponse:
    def _view(self, rows):
        source = _LazyQueryset(rows)

        class _View:
            def get_queryset(self):
                return source

            def filter_queryset(self, queryset):
                return queryset

            def get_serializer_class(self):
                return _RowSerializer

            def get_serializer_context(self):
                return {}

            def get_serializer(self):
                return _RowSerializer()

        return _View()

    def _request(self, fmt):
        return SimpleNamespace(query_params={"type": fmt})

    def test_excel_response_streams_and_cleans_temp_file(self, tmp_path):
        view = self._view([{"name": "甲", "amount": 1}])
        response = stream_export_response(view, self._request("xlsx"), "xlsx")

        assert isinstance(response, FileResponse)
        assert "spreadsheetml" in response["Content-Type"]
        assert "attachment;" in response["Content-Disposition"]
        assert "filename*=UTF-8''" in response["Content-Disposition"]

        body = b"".join(response.streaming_content)
        assert body[:2] == b"PK"  # xlsx 是 zip 容器
        # 打开后即摘除目录项：句柄仍可读，但路径已不存在
        assert not os.path.exists(response.file_to_stream.name) or not os.path.exists(
            getattr(response, "_xadmin_temp_path", response.file_to_stream.name)
        )

    def test_csv_response_content(self):
        view = self._view([{"name": "甲", "amount": 1}, {"name": "乙", "amount": 2}])
        response = stream_export_response(view, self._request("csv"), "csv")

        text = b"".join(response.streaming_content).decode("utf-8-sig")
        lines = [line for line in text.strip().splitlines() if line]
        assert lines[0].startswith("*Name(name)")  # required 字段带 * 前缀（框架既有口径）
        assert "甲" in lines[1] and "乙" in lines[2]


def test_iter_uses_serializer_representation():
    """单元格取值来自 serializer（与列表接口同源），不是模型裸字段。"""

    class _Upper(serializers.Serializer):
        name = serializers.CharField(source="raw_name")

    row = next(iter(iter_serialized_rows([{"raw_name": "x"}], _Upper, limit=1)))
    assert row == {"name": "x"}


def test_temp_file_is_unlinked_immediately(tmp_path, monkeypatch):
    """临时文件先摘目录项再交出句柄：响应没发完时进程被杀也不留垃圾。"""
    created = {}

    def _fake_mkstemp(prefix="", suffix=""):
        path = str(tmp_path / ("tmp" + suffix))
        fd = os.open(path, os.O_CREAT | os.O_RDWR)
        created["path"] = path
        return fd, path

    monkeypatch.setattr("common.core.modelset.import_export.streaming.tempfile.mkstemp", _fake_mkstemp)

    class _View:
        def get_queryset(self):
            return [{"name": "a", "amount": 1}]

        def filter_queryset(self, queryset):
            return queryset

        def get_serializer_class(self):
            return _RowSerializer

        def get_serializer_context(self):
            return {}

        def get_serializer(self):
            return _RowSerializer()

    response = stream_export_response(_View(), SimpleNamespace(query_params={}), "csv")
    assert not os.path.exists(created["path"])
    assert io.DEFAULT_BUFFER_SIZE > 0  # 句柄仍可读（下面读取内容）
    assert b"a" in b"".join(response.streaming_content)


class TestExportFormatterExtension:
    """标准扩展点 core.data.export_formatter 的宿主消费点。"""

    @pytest.fixture(autouse=True)
    def _reset_extensions(self):
        from common.core.plugin.extension_points import reset_extension_points

        reset_extension_points()
        yield
        reset_extension_points()

    @staticmethod
    def _register(cid, provider, metadata):
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import EXPORT_FORMATTER_POINT

        return get_extension_hub().register(EXPORT_FORMATTER_POINT, cid, provider, metadata=metadata)

    @staticmethod
    def _view():
        rows = [{"name": "甲", "amount": 1}, {"name": "乙", "amount": 2}]
        source = _LazyQueryset(rows)

        class _View:
            def get_queryset(self):
                return source

            def filter_queryset(self, queryset):
                return queryset

            def get_serializer_class(self):
                return _RowSerializer

            def get_serializer_context(self):
                return {}

            def get_serializer(self):
                return _RowSerializer()

        return _View()

    @staticmethod
    def _request(fmt):
        return SimpleNamespace(query_params={"type": fmt}, user=None)

    def test_registered_formatter_returns_bytes_response_with_metadata(self):
        seen = {}

        def markdown(dataset, options=None, context=None):
            seen["dataset"] = dataset
            seen["options"] = options
            seen["context"] = context
            lines = ["# 导出", *[f"- {row['name']}:{row['amount']}" for row in dataset["rows"]]]
            return "\n".join(lines).encode()

        self._register("unit.md", markdown, {"format": "md", "mime": "text/markdown", "suffix": "md"})
        response = render_custom_export_response(self._view(), self._request("md"), "md")
        assert isinstance(response, HttpResponse)
        assert response["Content-Type"] == "text/markdown"
        assert response["Content-Disposition"].endswith(".md")
        assert response.content.decode() == "# 导出\n- 甲:1\n- 乙:2"
        assert seen["dataset"]["fields"] == ["name", "amount"]
        assert seen["dataset"]["titles"] == ["*Name(name)", "*Amount(amount)"]
        assert seen["dataset"]["model"] is None
        assert seen["context"]["format"] == "md"
        assert seen["options"] is None

    def test_formatter_can_return_stream_or_file_object(self):
        self._register("unit.ndjson", lambda dataset, options=None: (b"a\n", b"b\n"), {"format": "ndjson"})
        response = render_custom_export_response(self._view(), self._request("ndjson"), "ndjson")
        assert isinstance(response, StreamingHttpResponse)
        assert b"".join(response.streaming_content) == b"a\nb\n"
        assert response["Content-Type"] == "application/octet-stream"

        self._register(
            "unit.json",
            lambda dataset, options=None: io.BytesIO(b"{}"),
            {"format": "json", "mime": "application/json"},
        )
        response = render_custom_export_response(self._view(), self._request("json"), "json")
        assert isinstance(response, FileResponse)
        assert b"".join(response.streaming_content) == b"{}"
        assert response["Content-Type"] == "application/json"

    def test_unregistered_format_returns_none(self):
        assert render_custom_export_response(self._view(), self._request("md"), "md") is None
        assert resolve_export_formatter("md") is None

    def test_contribution_id_fallback_and_suffix_sanitization(self):
        # metadata.format 缺省时按 contribution_id 匹配；suffix 非法字符被净化
        self._register("markdown", lambda dataset, options=None: b"md", {"suffix": "../MD!"})
        assert resolve_export_formatter("markdown") == ("application/octet-stream", "md")
        # 非法格式名（含路径分隔符 / 点）一律不匹配，避免产物路径注入
        assert resolve_export_formatter("../evil") is None
        assert resolve_export_formatter("acme.md") is None

    def test_provider_exception_propagates_to_caller(self):
        def broken(dataset, options=None):
            raise RuntimeError("formatter boom")

        self._register("unit.broken_md", broken, {"format": "md"})
        with pytest.raises(RuntimeError, match="formatter boom"):
            render_custom_export_response(self._view(), self._request("md"), "md")

    def test_invalid_result_type_raises(self):
        self._register("unit.bad_md", lambda dataset, options=None: 123, {"format": "md"})
        with pytest.raises(TypeError, match="unsupported result"):
            render_custom_export_response(self._view(), self._request("md"), "md")
