import abc
import io
import re
import secrets
from collections.abc import Iterator
from datetime import datetime
from typing import Any

import pyzipper
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.renderers import BaseRenderer
from rest_framework.utils import encoders, json

from common.core.fields import BasePrimaryKeyRelatedField, LabeledChoiceField, PhoneField
from common.core.url_inventory import has_self_fields
from common.settings_contract import kernel_required_setting, kernel_setting
from common.utils import get_logger
from common.utils.timezone import local_now

logger = get_logger(__name__)


class BaseFileRenderer(BaseRenderer):
    # 渲染模板标识, 导入、导出、更新模板: ['import', 'update', 'export']
    template = "export"
    serializer = None

    @staticmethod
    def _check_validation_data(data: Any) -> bool:
        detail_key = "detail"
        if detail_key in data:
            return False
        return True

    @staticmethod
    def _json_format_response(response_data: Any) -> Any:
        return json.dumps(response_data)

    def set_response_disposition(self, response: Any) -> None:
        meta = getattr(self.serializer, "Meta", None)
        model = getattr(meta, "model", None)
        if response and model is not None:
            filename_prefix = model.__name__.lower()
        else:
            filename_prefix = "download"
        suffix = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        if self.template == "import":
            suffix = "template"
        filename = f"{filename_prefix}_{suffix}.{self.format}"
        disposition = f'attachment; filename="{filename}"'
        response["Content-Disposition"] = disposition
        response["Access-Control-Expose-Headers"] = "Content-Disposition"

    def get_rendered_fields(self) -> Any:
        fields_map = getattr(self.serializer, "fields", None) or {}
        meta = getattr(self.serializer, "Meta", None)
        pk_field = fields_map.get("pk")
        if self.template == "import":
            fields = [v for k, v in fields_map.items() if not v.read_only and k not in ["id", "pk"]]
            fields_unimport = getattr(meta, "fields_unimport", [])
            fields = [v for v in fields if v.field_name not in fields_unimport]
            # 当模型存在自关联字段时，import 模板需要包含 pk 字段用于拓扑排序
            if pk_field and meta and hasattr(meta, "model"):
                field_names = [f.field_name for f in fields]
                if has_self_fields(meta.model, field_names):
                    fields.insert(0, pk_field)
        elif self.template == "update":
            fields = [v for k, v in fields_map.items() if not v.read_only]
            if pk_field:
                fields.insert(0, pk_field)
        else:
            fields = [v for k, v in fields_map.items() if not v.write_only and k not in ["id", "pk"]]
            if pk_field:
                fields.insert(0, pk_field)

        fields_unexport = getattr(meta, "fields_unexport", [])
        fields = [v for v in fields if v.field_name not in fields_unexport]
        return fields

    @staticmethod
    def get_column_titles(render_fields: Any) -> Any:
        titles = []
        for field in render_fields:
            name = field.label
            if field.required:
                name = "*" + name
            titles.append(f"{name}({field.field_name})")
        return titles

    def process_data(self, data: Any) -> Any:
        results = data["results"] if "results" in data else data

        if isinstance(results, dict):
            results = [results]

        if self.template == "import":
            results = [results[0]] if results else results
        else:
            # 限制数据数量：截断必须可感知（响应头 X-Export-Truncated），不能静默少行
            limit = int(kernel_setting("EXPORT_MAX_LIMIT") or 0)
            if limit and len(results) > limit:
                self.truncated = True
                logger.warning("export truncated to EXPORT_MAX_LIMIT=%s rows", limit)
                results = results[:limit]
        # 会将一些 UUID 字段转化为 string
        results = json.loads(json.dumps(results, cls=encoders.JSONEncoder))
        return results

    @staticmethod
    def to_id_name(value: Any) -> str:
        if value is None:
            return "-"
        pk = str(value.get("id", "") or value.get("pk", ""))
        name = (
            value.get("display_name", "")
            or value.get("name", "")
            or value.get("username", "")
            or value.get("nickname", "")
            or pk
        )
        return f"{name}({pk})"

    @staticmethod
    def to_choice_name(value: Any) -> Any:
        """``{value, label}`` 取值展示：仅按 dict 取 ``value``，其它形态原样返回。"""
        if value is None:
            return "-"
        if isinstance(value, dict):
            return value.get("value", "")
        return value

    def render_value(self, field: Any, value: Any) -> Any:
        if value is None:
            value = "-"
        elif hasattr(field, "to_file_representation"):
            value = field.to_file_representation(value)
        elif isinstance(field, serializers.BooleanField):
            value = "Yes" if value else "No"
        elif isinstance(field, LabeledChoiceField):
            # 字段协议形态是 {value, label}；原始数据（如 values() 查询结果）可能是标量，原样保留
            if isinstance(value, dict):
                value = "{}({})".format(value.get("label"), value.get("value"))
        elif isinstance(field, BasePrimaryKeyRelatedField):
            if field.many:
                value = [self.to_id_name(v) for v in value]
            else:
                value = self.to_id_name(value)
        elif isinstance(field, serializers.ListSerializer):
            value = [self.render_value(field.child, v) for v in value]
        elif isinstance(field, serializers.Serializer) and value.get("id"):
            value = self.to_id_name(value)
        elif isinstance(field, serializers.ManyRelatedField):
            value = [self.render_value(field.child_relation, v) for v in value]
        elif isinstance(field, serializers.ListField):
            value = [self.render_value(field.child, v) for v in value]
        elif isinstance(field, serializers.JSONField):
            value = json.dumps(value)

        if not isinstance(value, str):
            value = json.dumps(value, cls=encoders.JSONEncoder, ensure_ascii=False)
        return str(value)

    def get_field_help_text(self, field: Any) -> Any:
        text = ""
        if hasattr(field, "get_render_help_text"):
            text = field.get_render_help_text()
        elif isinstance(field, serializers.BooleanField):
            text = _("Yes/No")
        elif isinstance(field, PhoneField):
            # 必须排在 CharField 之前：PhoneField 是 CharField 子类，排在后面时提示会退化成通用文本文案
            text = _("Phone number, format +8612345678901")
        elif isinstance(field, serializers.CharField):
            if field.max_length:
                text = _("Text, max length {}").format(field.max_length)
            else:
                text = _("Long text, no length limit")
        elif isinstance(field, serializers.IntegerField):
            text = _("Number, min {}, max {}").format(field.min_value, field.max_value)
        elif isinstance(field, serializers.FloatField):
            text = _("Float, min {}, max {}").format(field.min_value, field.max_value)
        elif isinstance(field, serializers.DecimalField):
            text = _("Decimal, min {}, max {}, max_digits {}, decimal_places {}").format(
                field.min_value, field.max_value, field.max_digits, field.decimal_places
            )
        elif isinstance(field, serializers.DateTimeField):
            text = _("Datetime format {}").format(
                local_now().strftime(kernel_required_setting("REST_FRAMEWORK")["DATETIME_FORMAT"])
            )
        elif isinstance(field, serializers.IPAddressField):
            text = _("IP")
        elif isinstance(field, serializers.ChoiceField):
            choices = [str(v) for v in field.choices.keys()]
            if isinstance(field, LabeledChoiceField):
                text = _(
                    "Choices, format name(value), name is optional for human read, value is requisite, options {}"
                ).format(",".join(choices))
            else:
                text = _("Choices, options {}").format(",".join(choices))
        elif isinstance(field, BasePrimaryKeyRelatedField):
            text = _("Object, format name(id), name is optional for human read, id is requisite")
        elif isinstance(field, serializers.PrimaryKeyRelatedField):
            text = _("Object, format id")
        elif isinstance(field, serializers.ManyRelatedField):
            child_relation_class_name = field.child_relation.__class__.__name__
            if child_relation_class_name == "ObjectRelatedField":
                text = _('Objects, format ["name(id)", ...], name is optional for human read, id is requisite')
            elif child_relation_class_name == "LabelRelatedField":
                text = _('Labels, format ["key:value", ...], if label not exists, will create it')
            else:
                text = _('Objects, format ["id", ...]')
        elif isinstance(field, serializers.ListSerializer):
            child = field.child
            if hasattr(child, "get_render_help_text"):
                text = child.get_render_help_text()
        elif isinstance(field, serializers.JSONField):
            text = _("JSON")
        elif isinstance(field, serializers.UUIDField):
            text = _("UUID4")
        if isinstance(field, (serializers.IntegerField, serializers.FloatField, serializers.DecimalField)):
            n_text = []
            for t in text.split(","):
                if "None" not in t:
                    n_text.append(t)
            text = ",".join(n_text)
        return text

    def generate_rows(self, data: Any, render_fields: Any) -> Iterator[list[Any]]:
        for item in data:
            row = []
            for field in render_fields:
                value = item.get(field.field_name)
                value = self.render_value(field, value)
                row.append(value)
            yield row

    def write_help_text_if_need(self) -> None:
        if self.template == "export":
            return
        fields = self.get_rendered_fields()
        row = []
        for f in fields:
            text = self.get_field_help_text(f)
            row.append(text)
        row[0] = "#Help " + str(row[0])
        self.write_row(row)

    @abc.abstractmethod
    def initial_writer(self) -> None:
        raise NotImplementedError

    def add_validation(self, rendered_fields: Any) -> None:
        pass

    def write_column_titles(self, column_titles: Any) -> None:
        self.write_row(column_titles)

    def write_rows(self, rows: Any) -> None:
        for row in rows:
            self.write_row(row)

    @abc.abstractmethod
    def write_row(self, row: Any) -> None:
        raise NotImplementedError

    @abc.abstractmethod
    def get_rendered_value(self) -> Any:
        raise NotImplementedError

    def after_render(self) -> None:
        pass

    def render(self, data: Any, accepted_media_type: Any = None, renderer_context: Any = None) -> Any:
        if data is None:
            return b""

        if not self._check_validation_data(data):
            # return self._json_format_response(data)
            data = data.get("data", {})
        try:
            renderer_context = renderer_context or {}
            request = renderer_context["request"]
            response = renderer_context["response"]
            view = renderer_context["view"]
            self.template = request.query_params.get("template", "export")
            self.serializer = view.get_serializer()
            self.set_response_disposition(response)
        except Exception as e:  # noqa: BLE001 渲染失败仅输出通用文案（内部细节进日志）
            # 渲染初始化失败：产物只给通用文案——异常细节（模型/字段名、内部路径）
            # 仅进服务端日志，不回显到可下载文件
            logger.warning(f"export renderer init failed: {e}", exc_info=True)
            value = b"The resource does not support export."
            return value

        try:
            rendered_fields = self.get_rendered_fields()
            column_titles = self.get_column_titles(rendered_fields)
            data = self.process_data(data)
            if getattr(self, "truncated", False):
                response["X-Export-Truncated"] = "1"
            rows = self.generate_rows(data, rendered_fields)
            self.initial_writer()
            # self.add_validation(rendered_fields)  # 关闭校验，通过help来进行提醒
            self.write_column_titles(column_titles)
            self.write_help_text_if_need()
            self.write_rows(rows)
            self.after_render()
            value = self.get_rendered_value()
            if getattr(view, "export_as_zip", False) and self.template == "export":
                value = self.compress_into_zip_file(value, request, response)
        except Exception as e:  # noqa: BLE001 渲染中途失败仅输出通用文案（内部细节进日志）
            # 渲染中途失败：产物只给通用文案（内部异常仅进服务端日志，
            # 不把堆栈/表名/路径写入用户可下载的文件）
            logger.warning(f"export render failed: {e}", exc_info=True)
            value = b"Export failed, please retry or contact the administrator."
            response["Content-Disposition"] = response["Content-Disposition"].replace(self.format, "txt")
            return value
        return value

    def compress_into_zip_file(self, value: Any, request: Any, response: Any) -> Any:
        filename_pattern = re.compile(r'filename="([^"]+)"')
        content_disposition = response["Content-Disposition"]
        match = filename_pattern.search(content_disposition)
        assert match is not None  # Content-Disposition 由本渲染器写入，必含 filename
        filename = match.group(1)
        response["Content-Disposition"] = content_disposition.replace(self.format, "zip")

        contents_io = io.BytesIO()
        # 每次导出使用一次性随机口令，不再使用可公开推导的用户名；口令经响应头
        # 交给当前请求方（同一 TLS 通道），不落库、不写日志。
        secret_key = secrets.token_urlsafe(18)
        with pyzipper.AESZipFile(contents_io, "w", compression=pyzipper.ZIP_LZMA, encryption=pyzipper.WZ_AES) as zf:
            zf.setpassword(secret_key.encode("utf8"))
            zf.writestr(filename, value)
        response["X-Export-Zip-Password"] = secret_key
        response["Access-Control-Expose-Headers"] = (
            response.get("Access-Control-Expose-Headers", "") + ", X-Export-Zip-Password"
        ).lstrip(", ")
        return contents_io.getvalue()
