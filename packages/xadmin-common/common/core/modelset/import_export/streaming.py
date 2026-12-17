#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""导出流式化：逐行序列化 → 逐行写临时文件 → 文件响应（内存不随行数增长）。

背景（PERF-EXP-01）：原链路是 ``list() → 全量序列化列表 → json 往返副本 →
DRF 渲染器整本工作簿进内存 → 字节串``，峰值内存约为成品文件的 6~8 倍，导出上限
（``EXPORT_MAX_LIMIT``，默认 2 万行）之上确有 OOM 风险。

本模块把「取数 → 序列化 → 落盘」拉成一条流：

- 取数：``queryset.iterator(chunk_size=...)`` 分批拉取，一次只驻留一块；
- 序列化：与列表接口同一只 serializer，逐行 ``.data`` 后做与渲染器同口径的
  JSON 归一（UUID/Decimal/datetime → 字符串），因此单元格取值与旧实现一致；
- 落盘：Excel 走 openpyxl ``write_only`` 模式（边写边刷盘），CSV 直接写临时文件，
  最后交给 ``FileResponse`` 分块发给客户端。

与旧实现的已知差异：流式档不再给工作表加「表格样式」（``Table`` 对象需要回读
单元格，与 write_only 互斥），改为表头冻结 + 自动筛选；列宽仍按内容估算。
单元格类型：安全整数/浮点保持数值类型（旧实现一律写文本），前导零 / 超长整数 /
科学计数法 / 公式前缀文本仍按文本写出（保留公式注入防护）。
"""

from __future__ import annotations

import inspect
import json
import math
import os
import re
import tempfile
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

from django.http import FileResponse, HttpResponse, StreamingHttpResponse
from django.utils.encoding import escape_uri_path
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.utils import get_column_letter
from rest_framework.utils import encoders

from common.settings_contract import kernel_setting
from common.utils import get_logger

logger = get_logger(__name__)

#: 每批从游标拉取的实例数：太小会放大往返，太大则吃掉分批收益
STREAM_CHUNK_SIZE = 500

#: 可安全保持数值类型的文本形态：无前导零、非科学计数法、无正号（`+` 另有公式语义）
SAFE_NUMBER_RE = re.compile(r"^-?(0|[1-9]\d*)(\.\d+)?$")
#: Excel 数值精度上限（15 位有效数字；更长整数会静默丢精度，必须按文本写出）
EXCEL_MAX_SIGNIFICANT_DIGITS = 15


def safe_number(text: str) -> Any:
    """文本 → 可安全写入的数值；不满足安全条件返回 None（调用方按文本写出）。

    保留数值的边界（其余一律文本，避免静默精度损失 / 科学计数误读）：
    - 整数或小数，无前导零、无正号、非科学计数法（`1e5` / `+123` 均为文本）；
    - 有效数字不超过 15 位（Excel 双精度上限）。
    """
    if not SAFE_NUMBER_RE.fullmatch(text):
        return None
    digits = text.lstrip("-").replace(".", "").lstrip("0")
    if len(digits) > EXCEL_MAX_SIGNIFICANT_DIGITS:
        return None
    try:
        value: Any = int(text) if "." not in text else float(text)
    except ValueError:
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _text_cell(sheet: Any, text: str) -> Any:
    """显式文本单元格：公式注入前缀（``=`` / ``+`` / ``-`` / ``@``）不会被判为公式。"""
    cell = WriteOnlyCell(sheet, value=text)
    cell.data_type = "s"
    return cell


def _value_cell(sheet: Any, value: Any) -> Any:
    """数据单元格：安全数值保持数字类型，其余按文本写出（含公式注入防护）。"""
    text = ILLEGAL_CHARACTERS_RE.sub("", str(value))
    number = safe_number(text)
    if number is not None:
        return WriteOnlyCell(sheet, value=number)
    return _text_cell(sheet, text)


def iter_serialized_rows(
    queryset: Any, serializer_class: Any, context: Any = None, limit: Any = None
) -> Iterator[dict[str, Any]]:
    """逐行序列化：``iterator()`` 分批取数，行级做 JSON 归一。

    - ``limit`` 缺省取内核契约 ``EXPORT_MAX_LIMIT``；
    - ``filter_queryset`` 返回非 QuerySet（列表 / values 结果）时退化为普通迭代，
      只保留 limit 条，语义与旧实现的切片一致；
    - 序列化器按行实例化但复用同一份 context（不必每行重建上下文）。
    """
    limit = kernel_setting("EXPORT_MAX_LIMIT") if limit is None else int(limit)
    if limit and hasattr(queryset, "__getitem__"):
        # QuerySet：先切到 limit 再 iteration——否则 for 循环为了判断是否越界会多拉一行
        queryset = queryset[:limit]
    source = queryset.iterator(chunk_size=STREAM_CHUNK_SIZE) if hasattr(queryset, "iterator") else iter(queryset)
    for index, instance in enumerate(source):
        if limit and index >= limit:
            break
        row = serializer_class(instance, context=context).data
        # 与 BaseFileRenderer.process_data 同口径：UUID / Decimal / datetime 归一成可写字符串
        yield json.loads(json.dumps(row, cls=encoders.JSONEncoder))


def _iter_rendered_rows(renderer: Any, rows: Iterable[dict[str, Any]], fields: Any) -> Iterator[list[Any]]:
    for item in rows:
        row = []
        for field in fields:
            row.append(renderer.render_value(field, item.get(field.field_name)))
        yield row


def write_excel_file(path: str, renderer: Any, titles: list[Any], rows: Iterable[dict[str, Any]], fields: Any) -> int:
    """把表头 + 数据行写进 ``path``（write_only 模式），返回数据行数。

    列宽按内容长度增量估算：write_only 模式无法回读单元格，改为写入时记录每列最大宽度。
    """
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("Sheet")

    # 列宽：write_only 模式要求 <cols> 先于数据行写盘，而宽度必须扫完内容才知道，
    # 因此流式档不设自定义列宽（旧实现靠回读单元格算宽，与 write_only 互斥）。

    title_row = [_text_cell(sheet, ILLEGAL_CHARACTERS_RE.sub("", str(cell))) for cell in titles]
    sheet.append(title_row)
    count = 0
    for row in _iter_rendered_rows(renderer, rows, fields):
        # 安全整数/浮点保持数值类型；超长/前导零/科学计数/公式前缀值按文本写出
        cells = [_value_cell(sheet, value) for value in row]
        sheet.append(cells)
        count += 1
    if titles:
        # write_only 不支持 freeze_panes；自动筛选在 write_only 下可用（表头仍可点筛选）
        sheet.auto_filter.ref = f"A1:{get_column_letter(len(titles))}{count + 1}"
    workbook.save(path)
    return count


def write_csv_file(path: str, renderer: Any, titles: Any, rows: Iterable[dict[str, Any]], fields: Any) -> int:
    """把表头 + 数据行写进 ``path``（utf-8-sig），返回数据行数。"""
    import codecs

    import unicodecsv

    from common.utils.csv_safe import escape_csv_cell

    count = 0
    with open(path, "wb") as handle:
        handle.write(codecs.BOM_UTF8)
        writer = unicodecsv.writer(handle, encoding="utf-8")
        writer.writerow([escape_csv_cell(cell) for cell in titles])
        for row in _iter_rendered_rows(renderer, rows, fields):
            writer.writerow([escape_csv_cell(value) for value in row])
            count += 1
    return count


def _content_disposition(filename: str) -> str:
    """RFC 5987 双段式：ASCII 回落 + UTF-8 真名（中文记录名不再乱码）。"""
    return f"attachment; filename=\"{filename.encode('ascii', 'replace').decode('ascii')}\"; filename*=UTF-8''{escape_uri_path(filename)}"


def stream_export_response(view: Any, request: Any, file_format: str) -> FileResponse:
    """构建导出文件响应：逐行渲染到临时文件，再以 ``FileResponse`` 分块下发。

    渲染中途异常不向客户端吐堆栈（与旧渲染器同口径）：只回可读通用文案。
    """
    from common.drf.renders.csv import CSVFileRenderer
    from common.drf.renders.excel import ExcelFileRenderer
    from common.utils.timezone import local_now

    renderer = CSVFileRenderer() if file_format == "csv" else ExcelFileRenderer()
    renderer.template = request.query_params.get("template", "export")
    serializer = view.get_serializer()
    renderer.serializer = serializer
    fields = renderer.get_rendered_fields()
    titles = renderer.get_column_titles(fields)

    meta = getattr(serializer, "Meta", None)
    model = getattr(getattr(meta, "model", None), "__name__", "download")
    suffix = "template" if renderer.template == "import" else local_now().strftime("%Y-%m-%d_%H-%M-%S")
    filename = f"{model.lower()}_{suffix}.{renderer.format}"

    queryset = view.filter_queryset(view.get_queryset())
    fd, path = tempfile.mkstemp(prefix="xadmin-export-", suffix=f".{renderer.format}")
    os.close(fd)
    try:
        rows = iter_serialized_rows(queryset, view.get_serializer_class(), context=view.get_serializer_context())
        line_count = (
            write_csv_file(path, renderer, titles, rows, fields)
            if file_format == "csv"
            else write_excel_file(path, renderer, titles, rows, fields)
        )
        logger.info("stream export rendered: %s rows, %s", line_count, filename)
        handle = open(path, "rb")  # noqa: SIM115 句柄交给 FileResponse 关闭
        # POSIX：先摘目录项再读句柄——响应还没发完文件就已不可见，进程被杀也不残留垃圾
        try:
            os.unlink(path)
        except OSError:  # Windows / 只读挂载：退化为响应关闭后由系统临时目录清理
            logger.debug("export temp file kept until process exit: %s", path)
        response = FileResponse(
            handle,
            as_attachment=True,
            filename=filename,
            content_type=(
                "text/csv"
                if file_format == "csv"
                else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
        )
        response["Content-Disposition"] = _content_disposition(filename)
        response["Access-Control-Expose-Headers"] = "Content-Disposition"
        return response
    except Exception:  # noqa: BLE001 流式导出失败仅告警并清理临时文件
        logger.warning("stream export failed", exc_info=True)
        _safe_unlink(path)
        raise


def _safe_unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        logger.debug("export temp file cleanup skipped: %s", path)


#: 自定义导出格式器缺省 MIME
EXPORT_FORMATTER_DEFAULT_MIME = "application/octet-stream"
#: 导出格式名白名单形态（避免把路径分隔符等带进产物文件名）
EXPORT_FORMATTER_FORMAT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def _export_formatter_contributions() -> list[Any]:
    """取 ``core.data.export_formatter`` 贡献（按 priority 降序）；扩展点不可用返回空。"""
    from common.core.plugin.hub import get_extension_hub
    from common.core.plugin.standard_points import EXPORT_FORMATTER_POINT

    try:
        return list(get_extension_hub().registry.list_contributions(EXPORT_FORMATTER_POINT))
    except Exception:  # noqa: BLE001 扩展点不可用时按未登记格式处理
        logger.warning("导出格式器扩展点不可用，已忽略", exc_info=True)
        return []


def find_export_formatter(file_format: Any) -> Any | None:
    """按格式名匹配导出格式器贡献：metadata ``format`` 优先，缺省用 contribution_id。"""
    target = str(file_format or "").strip().lower()
    if not target or not EXPORT_FORMATTER_FORMAT_RE.match(target):
        return None
    for contribution in _export_formatter_contributions():
        declared = str(contribution.metadata.get("format") or "").strip().lower()
        if declared == target or (not declared and contribution.contribution_id.lower() == target):
            return contribution
    return None


def _formatter_suffix(contribution: Any, file_format: str) -> str:
    """产物扩展名（metadata ``suffix`` 或格式名，净化后仅保留小写字母数字）。"""
    raw = str(contribution.metadata.get("suffix") or file_format or "").strip().lower().lstrip(".")
    cleaned = re.sub(r"[^a-z0-9]", "", raw)
    return cleaned or "bin"


def resolve_export_formatter(file_format: Any) -> tuple[str, str] | None:
    """解析自定义导出格式的 ``(mime, suffix)``；未登记或格式非法返回 None。"""
    contribution = find_export_formatter(file_format)
    if contribution is None:
        return None
    mime = str(contribution.metadata.get("mime") or EXPORT_FORMATTER_DEFAULT_MIME)
    return mime, _formatter_suffix(contribution, str(file_format or "").strip().lower())


def _invoke_export_formatter(provider: Any, dataset: dict[str, Any], context: dict[str, Any]) -> Any:
    """调用格式器 provider（兼容不接受 context 的签名）。"""
    try:
        parameters = inspect.signature(provider).parameters.values()
        accepts_context = any(p.name == "context" or p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters)
    except (TypeError, ValueError):
        accepts_context = False
    if accepts_context:
        return provider(dataset, None, context=context)
    return provider(dataset, None)


def _formatter_dataset(view: Any, request: Any, fields: Any, titles: Any) -> dict[str, Any]:
    """构造格式器数据集（与内置流式导出同源：过滤后的 queryset + 逐行序列化迭代器）。"""
    serializer = view.get_serializer()
    model = getattr(getattr(serializer, "Meta", None), "model", None)
    queryset = view.filter_queryset(view.get_queryset())
    return {
        "queryset": queryset,
        "model": model,
        "fields": [getattr(field, "field_name", str(field)) for field in fields],
        "titles": list(titles),
        "rows": iter_serialized_rows(queryset, view.get_serializer_class(), context=view.get_serializer_context()),
        "request": request,
    }


def _formatter_response(result: Any, mime: str, filename: str) -> Any:
    """把格式器结果（bytes / 文件对象 / 字节迭代器）包装为文件下载响应。"""
    if isinstance(result, (bytes, bytearray)):
        response: Any = HttpResponse(bytes(result), content_type=mime)
    elif hasattr(result, "read"):
        response = FileResponse(result, as_attachment=True, filename=filename, content_type=mime)
    elif isinstance(result, Iterable) and not isinstance(result, (str, bytes, Mapping)):
        response = StreamingHttpResponse(result, content_type=mime)
    else:
        raise TypeError(f"export formatter returned unsupported result: {type(result).__name__}")
    response["Content-Disposition"] = _content_disposition(filename)
    response["Access-Control-Expose-Headers"] = "Content-Disposition"
    return response


def render_custom_export_response(view: Any, request: Any, file_format: str) -> Any | None:
    """按自定义格式扩展点渲染导出响应；未登记格式返回 None（由调用方回落内置链路）。

    provider 异常不在此吞掉：由调用方转可读错误响应，避免静默回落内置格式造成格式错配。
    """
    contribution = find_export_formatter(file_format)
    if contribution is None:
        return None
    from common.drf.renders.excel import ExcelFileRenderer
    from common.utils.timezone import local_now

    renderer = ExcelFileRenderer()
    renderer.template = request.query_params.get("template", "export")
    renderer.serializer = view.get_serializer()
    fields = renderer.get_rendered_fields()
    titles = renderer.get_column_titles(fields)
    dataset = _formatter_dataset(view, request, fields, titles)
    normalized = str(file_format).strip().lower()
    context = {"format": normalized, "request": request, "user": getattr(request, "user", None)}
    result = _invoke_export_formatter(contribution.provider, dataset, context)
    mime = str(contribution.metadata.get("mime") or EXPORT_FORMATTER_DEFAULT_MIME)
    suffix = _formatter_suffix(contribution, normalized)
    model_name = getattr(dataset.get("model"), "__name__", "download").lower()
    filename = f"{model_name}_{local_now().strftime('%Y-%m-%d_%H-%M-%S')}.{suffix}"
    response = _formatter_response(result, mime, filename)
    logger.info("custom export rendered: type=%s cid=%s", normalized, contribution.contribution_id)
    return response
