import abc
import codecs
import json
import re
from collections.abc import Iterator
from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers, status
from rest_framework.exceptions import APIException, ParseError
from rest_framework.parsers import BaseParser

from common.core.fields import BasePrimaryKeyRelatedField, LabeledChoiceField
from common.core.import_mapping import resolve_headers
from common.utils import get_logger

logger = get_logger(__name__)


class FileContentOverflowedError(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "file_content_overflowed"
    default_detail = _("The file content overflowed (The maximum length `{}` bytes)")


class BaseFileParser(BaseParser):
    FILE_CONTENT_MAX_LENGTH = 1024 * 1024 * 10

    serializer_cls = None
    serializer_fields = None
    obj_pattern = re.compile(r"^(.+)\(([a-z0-9-]+)\)$")

    def check_content_length(self, meta: Any) -> None:
        content_length = int(meta.get("CONTENT_LENGTH", meta.get("HTTP_CONTENT_LENGTH", 0)))
        if content_length > self.FILE_CONTENT_MAX_LENGTH:
            msg = FileContentOverflowedError.default_detail.format(self.FILE_CONTENT_MAX_LENGTH)
            logger.error(msg)
            raise FileContentOverflowedError(msg)

    @staticmethod
    def get_stream_data(stream: Any) -> Any:
        stream_data = stream.read()
        stream_data = stream_data.strip(codecs.BOM_UTF8)
        return stream_data

    @abc.abstractmethod
    def generate_rows(self, stream_data: Any) -> Iterator[list[Any]]:
        raise NotImplementedError

    def get_column_titles(self, rows: Any) -> Any:
        return next(rows)

    def convert_to_field_names(self, column_titles: Any) -> Any:
        fields_map = {}
        fields: dict[str, Any] = self.serializer_fields or {}
        for k, v in fields.items():
            # id 是只读的, 导入更新资产平台会失败
            if v.read_only and k not in ["id", "pk"]:
                continue
            fields_map.update({v.label: k, k: k})
        lowercase_fields_map = {k.lower(): v for k, v in fields_map.items()}
        field_names = []
        for column_title in column_titles:
            if "(" in column_title and column_title.endswith(")"):
                field = column_title.strip("*").strip(")").split("(")[-1]
            else:
                field = lowercase_fields_map.get(column_title.strip("*").lower(), "")
            field_names.append(field)
        return field_names

    @staticmethod
    def _replace_chinese_quote(s: Any) -> Any:
        if not isinstance(s, str):
            return s
        trans_table = str.maketrans({"“": '"', "”": '"', "‘": '"', "’": '"', "'": '"'})
        return s.translate(trans_table)

    @classmethod
    def load_row(cls, row: Any) -> Any:
        """
        构建json数据前的行处理
        """
        new_row = []
        for col in row:
            # 转换中文引号
            col = cls._replace_chinese_quote(col)
            # 列表/字典转换
            if isinstance(col, str) and (
                (col.startswith("[") and col.endswith("]")) or (col.startswith("{") and col.endswith("}"))
            ):
                try:
                    col = json.loads(col)
                except json.JSONDecodeError as e:
                    logger.error("Json load error: %s", e)
                    logger.error("col: %s", col)
            new_row.append(col)
        return new_row

    def id_name_to_obj(self, v: Any) -> Any:
        if not v or not isinstance(v, str):
            return v
        matched = self.obj_pattern.match(v)
        if not matched:
            return v
        obj_name, obj_id = matched.groups()
        if obj_id.isdigit():
            obj_id = int(obj_id)
        return {"pk": obj_id, "name": obj_name}

    def parse_value(self, field: Any, value: Any) -> Any:
        if value == "-" and field and field.allow_null:
            return None
        elif hasattr(field, "to_file_internal_value"):
            value = field.to_file_internal_value(value)
        elif isinstance(field, serializers.BooleanField):
            # XLSX 布尔单元格可能是 bool/None，不能假设字符串
            value = str(value).strip().lower() in ["true", "1", "yes"] if value is not None else False
        elif isinstance(field, serializers.ChoiceField):
            value = value
        elif isinstance(field, BasePrimaryKeyRelatedField):
            if field.many:
                value = [self.id_name_to_obj(v) for v in value]
            else:
                value = self.id_name_to_obj(value)
        elif isinstance(field, LabeledChoiceField):
            value = self.id_name_to_obj(value)
            if isinstance(value, dict) and "pk" in value:
                value = value.get("pk")
        elif isinstance(field, serializers.ListSerializer):
            value = [self.parse_value(field.child, v) for v in value]
        elif isinstance(field, serializers.Serializer):
            value = self.id_name_to_obj(value)
        elif isinstance(field, serializers.ManyRelatedField):
            value = [self.parse_value(field.child_relation, v) for v in value]
        elif isinstance(field, serializers.ListField):
            value = [self.parse_value(field.child, v) for v in value]
        elif isinstance(field, serializers.JSONField):
            if isinstance(value, str):
                if value.lower() in ["yes"]:
                    return True
                elif value.lower() in ["no"]:
                    return False
            try:
                value = json.loads(value)
            except (json.JSONDecodeError, TypeError):
                # 非 JSON 字符串：保留原值（数组/对象类字段的正常路径）
                pass
        elif isinstance(field, serializers.CharField):
            if not isinstance(value, str):
                value = json.dumps(value)
        elif isinstance(field, serializers.FileField):
            value = None

        return value

    def process_row_data(self, row_data: Any) -> Any:
        """
        构建json数据后的行数据处理
        """
        new_row = {}
        for k, v in row_data.items():
            field = (self.serializer_fields or {}).get(k)
            v = self.parse_value(field, v)
            new_row[k] = v
        return new_row

    def generate_data(self, fields_name: Any, rows: Any) -> Any:
        data = []
        for row in rows:
            # 空行不处理
            if not any(row):
                continue
            row = self.load_row(row)
            # 空字段名 = 该列未映射到任何字段（含显式忽略列）：不进入行数据
            row_data = {k: v for k, v in zip(fields_name, row, strict=False) if k}
            row_data = self.process_row_data(row_data)
            data.append(row_data)
        return data

    @staticmethod
    def pop_help_text_if_need(rows: Any) -> Any:
        rows = list(rows)
        if not rows:
            return rows
        if rows[0][0].startswith("#Help"):
            rows.pop(0)
        return rows

    def parse(self, stream: Any, media_type: Any = None, parser_context: Any = None) -> Any:
        assert parser_context is not None, "`parser_context` should not be `None`"

        view = parser_context["view"]
        request = view.request

        try:
            meta = request.META
            self.serializer_cls = view.get_serializer_class()
            self.serializer_fields = self.serializer_cls().fields
        except Exception as e:  # noqa: BLE001 解析器字段探测失败按不支持导入降级
            logger.debug(e, exc_info=True)
            raise ParseError(_("The resource does not support imports!")) from e

        self.check_content_length(meta)
        try:
            stream_data = self.get_stream_data(stream)
            rows = self.generate_rows(stream_data)
            column_titles = self.get_column_titles(rows)
            # 列映射（可选）：视图在解析前把映射写入 jms_context，三入口共用同一实现
            mapping_conf = (getattr(request, "jms_context", None) or {}).get("import_mapping")
            if mapping_conf:
                field_names, unmatched = resolve_headers(
                    column_titles,
                    mapping_conf.get("mapping"),
                    self.serializer_fields,
                    mapping_conf.get("ignore_unknown", True),
                )
                # 未映射列（ignore_unknown=False 时保留原表头）供上层给出可读提示/错误报告
                request.jms_context["import_unmatched_columns"] = unmatched
            else:
                field_names = self.convert_to_field_names(column_titles)

            # 给 `common.mixins.api.RenderToJsonMixin` 提供，暂时只能耦合
            column_title_field_pairs = list(zip(column_titles, field_names, strict=True))
            column_title_field_pairs = [(k, v) for k, v in column_title_field_pairs if k and v]
            if not hasattr(request, "jms_context"):
                request.jms_context = {}
            request.jms_context["column_title_field_pairs"] = column_title_field_pairs

            rows = self.pop_help_text_if_need(rows)
            data = self.generate_data(field_names, rows)
            return data
        except Exception as e:  # noqa: BLE001 数据解析失败统一转 ParseError（不回显底层文本）
            logger.error(e, exc_info=True)
            raise ParseError(_("Parse file error")) from e
