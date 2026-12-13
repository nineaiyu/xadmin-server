# -*- coding: utf-8 -*-
"""知识库上传文档解析：多格式（PDF/DOCX/XLSX）与失败提示的单元级守护。

不触库、不联网：文档字节在内存里用 openpyxl / python-docx / pypdf 现场构造，
断言「提取出的纯文本形态」与「失败时的可读报错」两类契约。
"""

import io

import pytest
from django.core.exceptions import ValidationError

from ai.services.knowledge.doc_extract import (
    MAX_PDF_PAGES,
    PARSABLE_EXTENSIONS,
    extract_text,
    file_extension,
)


def _xlsx_bytes(sheets: dict) -> bytes:
    from openpyxl import Workbook

    workbook = Workbook()
    workbook.remove(workbook.active)
    for title, rows in sheets.items():
        sheet = workbook.create_sheet(title=title)
        for row in rows:
            sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _docx_bytes(paragraphs: list, table_rows: list) -> bytes:
    import docx

    document = docx.Document()
    for text in paragraphs:
        document.add_paragraph(text)
    if table_rows:
        table = document.add_table(rows=len(table_rows), cols=len(table_rows[0]))
        for row_index, row in enumerate(table_rows):
            for column_index, value in enumerate(row):
                table.cell(row_index, column_index).text = value
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _blank_pdf_bytes(pages: int = 1) -> bytes:
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_file_extension_normalized():
    assert file_extension("手册.PDF") == "pdf"
    assert file_extension("表格.xlsx") == "xlsx"
    assert file_extension("no-extension") == ""
    assert file_extension("") == ""


def test_supported_extensions_cover_new_formats():
    assert set(PARSABLE_EXTENSIONS) == {"pdf", "docx", "xlsx"}


def test_unsupported_extension_lists_supported_formats():
    with pytest.raises(ValidationError) as excinfo:
        extract_text("xls", b"binary")
    detail = str(excinfo.value)
    assert "xls" in detail
    for supported in ("pdf", "docx", "xlsx"):
        assert supported in detail


def test_empty_payload_rejected():
    with pytest.raises(ValidationError):
        extract_text("pdf", b"")


def test_oversize_payload_rejected():
    with pytest.raises(ValidationError):
        extract_text("docx", b"x" * (2 * 1024 * 1024 + 1))


class TestDocx:
    def test_paragraphs_and_tables_extracted(self):
        raw = _docx_bytes(["第一段", "第二段"], [["甲", "乙"], ["丙", "丁"]])
        text = extract_text("docx", raw)
        assert "第一段" in text and "第二段" in text
        assert "甲\t乙" in text and "丙\t丁" in text

    def test_broken_payload_reports_readable_error(self):
        with pytest.raises(ValidationError) as excinfo:
            extract_text("docx", b"not-a-zip")
        assert "DOCX" in str(excinfo.value)


class TestXlsx:
    def test_multi_sheet_rows_extracted(self):
        raw = _xlsx_bytes(
            {
                "制度": [["标题", "内容"], ["请假", "提前一天申请"]],
                "流程": [["节点", "负责人"]],
            }
        )
        text = extract_text("xlsx", raw)
        # 每个工作表一个小节标题（供分块按 ## 边界切分）
        assert "## 制度" in text and "## 流程" in text
        assert "请假\t提前一天申请" in text
        assert "节点\t负责人" in text

    def test_integer_float_rendered_without_decimal(self):
        raw = _xlsx_bytes({"数据": [[1.0, "甲"], [2.5, "乙"]]})
        text = extract_text("xlsx", raw)
        assert "1\t甲" in text
        assert "2.5\t乙" in text

    def test_empty_workbook_reports_no_text(self):
        raw = _xlsx_bytes({"空表": []})
        with pytest.raises(ValidationError) as excinfo:
            extract_text("xlsx", raw)
        assert "XLSX" in str(excinfo.value)

    def test_broken_payload_reports_readable_error(self):
        with pytest.raises(ValidationError) as excinfo:
            extract_text("xlsx", b"not-a-zip")
        assert "XLSX" in str(excinfo.value)

    def test_row_limit_truncates_without_failing(self, monkeypatch):
        from ai.services.knowledge import doc_extract

        monkeypatch.setattr(doc_extract, "MAX_SHEET_ROWS", 2)
        raw = _xlsx_bytes({"长表": [["一"], ["二"], ["三"], ["四"]]})
        text = doc_extract.extract_text("xlsx", raw)
        assert "一" in text and "三" not in text


class TestPdf:
    def test_blank_pdf_reports_scanned_copy_hint(self):
        with pytest.raises(ValidationError) as excinfo:
            extract_text("pdf", _blank_pdf_bytes())
        # 文案随语言环境变化（CI 编译 zh）：双语断言扫描件提示
        detail = str(excinfo.value)
        assert "scanned" in detail or "扫描件" in detail

    def test_page_limit_reports_readable_error(self, monkeypatch):
        from ai.services.knowledge import doc_extract

        raw = _blank_pdf_bytes(pages=2)
        monkeypatch.setattr(doc_extract, "MAX_PDF_PAGES", 1)
        with pytest.raises(ValidationError) as excinfo:
            doc_extract.extract_text("pdf", raw)
        # 双语断言（CI 编译 zh 后文案为中文）
        detail = str(excinfo.value)
        assert "pages" in detail or "页" in detail

    def test_page_limit_default_is_bounded(self):
        assert MAX_PDF_PAGES >= 100

    def test_broken_payload_reports_readable_error(self):
        with pytest.raises(ValidationError) as excinfo:
            extract_text("pdf", b"not-a-pdf")
        assert "PDF" in str(excinfo.value)
