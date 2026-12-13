from typing import Any

import pyexcel
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import ParseError

from .base import BaseFileParser


class ExcelFileParser(BaseFileParser):
    media_type = "text/xlsx"

    def generate_rows(self, stream_data: Any) -> Any:
        try:
            workbook = pyexcel.get_book(file_type="xlsx", file_content=stream_data)
        except Exception as e:  # noqa: BLE001 三方 excel 解析异常统一转 ParseError
            raise ParseError(_("Invalid excel file {}").format(str(e))) from e
        # 默认获取第一个工作表sheet
        sheet = workbook.sheet_by_index(0)
        rows = sheet.rows()
        return rows
