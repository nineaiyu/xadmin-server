#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""知识库上传文档解析：PDF / DOCX / XLSX 二进制 → 纯文本。

设计口径：
- **解析只发生在上传写入侧**：提取出的纯文本存 DB（与既有 Markdown 上传同构，
  检索/分块链路零改动——``AiKnowledgeDocument.content`` 仍是文本）；
- **延迟导入**：pypdf / python-docx / openpyxl 在函数内 import——解析失败（依赖缺失/坏文件）
  抛可读 ValidationError，不拖垮模块加载；
- **体积边界**：二进制解码后 2MB 封顶、提取文本按上传文本同口径
  ``MAX_UPLOAD_CONTENT_LENGTH`` 截断校验（调用方负责）；PDF 另设页数上限，
  XLSX 按解压体积与单表行数收敛（防高压缩比 zip bomb 与超大表格拖死请求）；
- **单页容错**：PDF 逐页提取，个别页损坏只跳过并记日志，不让整篇解析失败
  （老扫描件/数字签名页常见），全篇无文本层才报「可能是扫描件」；
- 扫描件（图片型 PDF 无文本层）提取为空 → 可读报错，不入库空文档。
"""

import io

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from common.utils import get_logger

logger = get_logger(__name__)

#: 上传二进制解码后体积上限（bytes）——PDF/DOCX/XLSX 2MB 已覆盖手册级文档
MAX_UPLOAD_FILE_BYTES = 2 * 1024 * 1024

#: PDF 页数上限：逐页解析是 CPU/内存热点，超大文档应拆分后上传
MAX_PDF_PAGES = 500

#: 压缩包解压后总字节上限（防高压缩比 zip bomb；压缩前 2MB 不足以约束展开体积）
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 20 * 1024 * 1024

#: 单工作表读取行数上限（表格类文档常见数万行，超出部分不参与检索）
MAX_SHEET_ROWS = 5000

#: 支持解析的二进制文档类型（扩展名 → 解析器标识）
PARSABLE_EXTENSIONS = {"pdf": "pdf", "docx": "docx", "xlsx": "xlsx"}

#: 纯文本类扩展名（浏览器直接读文本，与既有链路同构）
TEXT_EXTENSIONS = (".md", ".markdown", ".txt", ".csv")

#: 可读报错里展示的支持格式清单（与 PARSABLE_EXTENSIONS 同步）
SUPPORTED_HINT = "pdf, docx, xlsx"


def file_extension(name: str) -> str:
    """小写扩展名（不含点；无扩展名返回空串）。"""
    text = str(name or "")
    if "." not in text:
        return ""
    return text.rsplit(".", 1)[-1].lower()


def extract_text(extension: str, raw: bytes) -> str:
    """按扩展名解析二进制文档为纯文本；不支持/解析失败/无文本 → 可读 ValidationError。"""
    if extension == "pdf":
        return _extract_pdf(raw)
    if extension == "docx":
        return _extract_docx(raw)
    if extension == "xlsx":
        return _extract_xlsx(raw)
    raise ValidationError(str(_("Unsupported document type: {} (supported: pdf, docx, xlsx)").format(extension or "-")))


def _require_size(raw: bytes) -> None:
    if not raw:
        raise ValidationError(str(_("The uploaded document is empty")))
    if len(raw) > MAX_UPLOAD_FILE_BYTES:
        raise ValidationError(str(_("The uploaded document exceeds the 2 MB size limit")))


def _extract_pdf(raw: bytes) -> str:
    """PDF 文本层提取（逐页拼接，页间换行；坏页跳过不影响整篇）。"""
    _require_size(raw)
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw))
        pages = list(reader.pages)
    except Exception as exc:  # noqa: BLE001 坏文件/加密件 → 可读报错（不落日志原文）
        raise ValidationError(str(_("Failed to parse the PDF document, please verify the file"))) from exc
    if len(pages) > MAX_PDF_PAGES:
        raise ValidationError(str(_("The PDF document has too many pages (at most {} pages)").format(MAX_PDF_PAGES)))
    texts = []
    failed = 0
    for page in pages:
        try:
            texts.append((page.extract_text() or "").strip())
        except Exception:  # noqa: BLE001 单页损坏（扫描件/畸形对象）跳过
            failed += 1
    if failed:
        logger.warning("pdf pages skipped: %s/%s", failed, len(pages))
    text = "\n\n".join(page for page in texts if page)
    if not text.strip():
        raise ValidationError(str(_("No extractable text found in the PDF document (it may be a scanned copy)")))
    return text


def _extract_docx(raw: bytes) -> str:
    """DOCX 正文提取：段落 + 表格单元格（各自成行，保序）。"""
    _require_size(raw)
    try:
        import zipfile

        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            uncompressed = sum(info.file_size for info in archive.infolist())
        if uncompressed > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
            raise ValidationError(str(_("The DOCX document is too large after decompression")))
        import docx

        document = docx.Document(io.BytesIO(raw))
        lines = [paragraph.text for paragraph in document.paragraphs]
        for table in document.tables:
            for row in table.rows:
                lines.append("\t".join(cell.text for cell in row.cells))
    except ValidationError:
        raise
    except Exception as exc:  # noqa: BLE001 坏文件/旧版二进制 .doc → 可读报错
        raise ValidationError(str(_("Failed to parse the DOCX document, please verify the file"))) from exc
    text = "\n".join(line.strip() for line in lines if line and line.strip())
    if not text.strip():
        raise ValidationError(str(_("No extractable text found in the DOCX document")))
    return text


def _cell_text(value: object) -> str:
    """单元格值 → 文本（整数型浮点去掉小数点，空值空串）。"""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _extract_xlsx(raw: bytes) -> str:
    """XLSX 文本提取：每个工作表一个 ``## 表名`` 段落，行内单元格制表符分隔。"""
    _require_size(raw)
    workbook = None
    try:
        import zipfile

        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            uncompressed = sum(info.file_size for info in archive.infolist())
        if uncompressed > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
            raise ValidationError(str(_("The spreadsheet is too large after decompression")))
        from openpyxl import load_workbook

        workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except ValidationError:
        raise
    except Exception as exc:  # noqa: BLE001 坏文件/加密件/旧版二进制 .xls → 可读报错
        raise ValidationError(str(_("Failed to parse the XLSX document, please verify the file"))) from exc
    blocks = []
    try:
        for sheet in workbook.worksheets:
            lines = [f"## {sheet.title}"]
            rows = 0
            for row in sheet.iter_rows(values_only=True):
                rows += 1
                if rows > MAX_SHEET_ROWS:
                    logger.warning("xlsx sheet truncated: %s rows over %s", sheet.title, MAX_SHEET_ROWS)
                    break
                line = "\t".join(cell for cell in (_cell_text(value) for value in row) if cell)
                if line:
                    lines.append(line)
            # 只有表名的空表不产生块（避免空文档占位）
            if len(lines) > 1:
                blocks.append("\n".join(lines))
    finally:
        if workbook is not None:
            workbook.close()
    text = "\n\n".join(blocks)
    if not text.strip():
        raise ValidationError(str(_("No extractable text found in the XLSX document")))
    return text
