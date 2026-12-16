#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""审批流表单：schema 校验与发起提交校验。

控件面与动态表单对齐（text / textarea / number / date / daterange / select /
radio / checkbox / switch / upload / table / user）：选项类控件支持内联 options
或数据字典（dict，互斥）；表格控件为明细子表（基础列类型，禁嵌套）。

schema 校验（保存定义时）与提交校验（发起/重提时）分两层：前者 fail-fast 拒绝
非法定义，后者按定义校验 form_data 并在首个错误处返回可读文案。
"""

import datetime
import re
from typing import Any

from django.utils.translation import gettext_lazy as _

from common.utils import get_logger

logger = get_logger(__name__)

#: 表单控件白名单（与前端 FlowFieldsEditor / 发起弹窗渲染面同口径）
FORM_FIELD_TYPES = (
    "text",
    "textarea",
    "number",
    "date",
    "daterange",
    "select",
    "radio",
    "checkbox",
    "switch",
    "upload",
    "table",
    "user",
)
#: 选项类控件：options 与 dict 二选一
OPTIONED_TYPES = ("select", "radio", "checkbox")
#: 明细子表列类型（基础类型，不支持嵌套 table / upload / user）
TABLE_COLUMN_TYPES = ("text", "textarea", "number", "date", "select")
#: 字典 code 形态（与 DataDict.code 同口径）
DICT_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

MAX_OPTIONS = 50
MAX_OPTION_TEXT_LENGTH = 64
MAX_TABLE_COLUMNS = 12
MAX_TABLE_ROWS = 100
MAX_UPLOAD_FILES = 20
MAX_TEXT_LENGTH_CAP = 10000
MAX_PLACEHOLDER_LENGTH = 64


def _field_label(item: dict[str, Any]) -> str:
    return str(item.get("label") or item.get("key") or "")


def _clean_options(options: Any) -> list[str]:
    result: list[str] = []
    for option in options or []:
        text = str(option or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def option_values(item: dict[str, Any]) -> list[str]:
    """选项类控件的可选值集合：dict 优先（读字典项 value），否则内联 options。

    字典为空（类型不存在 / 未启用 / 无字典项）时返回空列表：提交校验 fail-closed
    （不接受任何取值），与动态表单的字典口径一致。
    """
    dict_code = str(item.get("dict") or "").strip()
    if dict_code:
        from system.contracts import get_dict_items

        try:
            return [str(row.get("value")) for row in get_dict_items(dict_code)]
        except Exception:  # noqa: BLE001 字典读取故障降级为空（fail-closed）
            logger.warning("approval flow form dict load failed: %s", dict_code, exc_info=True)
            return []
    return _clean_options(item.get("options"))


def normalize_form_schema(value: Any) -> list[Any]:
    """保存定义时的 schema 校验与规范化；非法抛 ``ValueError``（文案已翻译）。"""
    if value in (None, ""):
        return []
    if not isinstance(value, list):
        raise ValueError(str(_("Form schema must be a list")))
    seen: set[str] = set()
    normalized: list[Any] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise ValueError(str(_("Form schema item must be an object")))
        key = str(item.get("key") or "").strip()
        if not key:
            raise ValueError(str(_("Form field key is required (item {})").format(index + 1)))
        if key in seen:
            raise ValueError(str(_("Form field key {} is duplicated").format(key)))
        seen.add(key)
        field_type = str(item.get("type") or "text")
        if field_type not in FORM_FIELD_TYPES:
            raise ValueError(str(_("Unsupported form field type: {}").format(field_type)))
        row = dict(item)
        row["key"] = key
        row["type"] = field_type
        options = _clean_options(item.get("options"))
        dict_code = str(item.get("dict") or "").strip()
        if field_type in OPTIONED_TYPES:
            if dict_code:
                if not DICT_CODE_RE.match(dict_code):
                    raise ValueError(str(_("Form field {} has an invalid dict code").format(key)))
                if options:
                    raise ValueError(str(_("Form field {} cannot use both options and dict").format(key)))
                row["dict"] = dict_code
                row.pop("options", None)
            else:
                if not options:
                    raise ValueError(str(_("Option field {} requires options or a dict").format(key)))
                if len(options) > MAX_OPTIONS:
                    raise ValueError(str(_("Form field {} has too many options").format(key)))
                if any(len(option) > MAX_OPTION_TEXT_LENGTH for option in options):
                    raise ValueError(str(_("Form field {} option text is too long").format(key)))
                row["options"] = options
                row.pop("dict", None)
        else:
            if options:
                raise ValueError(str(_("Form field {} of type {} does not accept options").format(key, field_type)))
            if dict_code:
                raise ValueError(str(_("Form field {} of type {} does not accept a dict").format(key, field_type)))
            row.pop("options", None)
            row.pop("dict", None)
        if field_type == "table":
            row["columns"] = _normalize_table_columns(key, item.get("columns"))
        if field_type == "user" and item.get("multiple") is not None and not isinstance(item.get("multiple"), bool):
            raise ValueError(str(_("Form field {} multiple must be boolean").format(key)))
        max_length = item.get("max_length")
        if max_length is not None and (
            not isinstance(max_length, int)
            or isinstance(max_length, bool)
            or not 1 <= max_length <= MAX_TEXT_LENGTH_CAP
        ):
            raise ValueError(str(_("Form field {} max_length must be 1-{}").format(key, MAX_TEXT_LENGTH_CAP)))
        for bound in ("min", "max"):
            bound_value = item.get(bound)
            if bound_value is not None and (not isinstance(bound_value, (int, float)) or isinstance(bound_value, bool)):
                raise ValueError(str(_("Form field {} {} must be numeric").format(key, bound)))
        placeholder = str(item.get("placeholder") or "")
        if len(placeholder) > MAX_PLACEHOLDER_LENGTH:
            raise ValueError(str(_("Form field {} placeholder is too long").format(key)))
        normalized.append(row)
    return normalized


def _normalize_table_columns(key: str, columns: Any) -> list[dict[str, Any]]:
    """明细子表列定义：1~12 列，列 key 唯一，列类型限基础类型（禁嵌套）。"""
    if not isinstance(columns, list) or not columns:
        raise ValueError(str(_("Table field {} requires columns").format(key)))
    if len(columns) > MAX_TABLE_COLUMNS:
        raise ValueError(str(_("Table field {} has too many columns").format(key)))
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for column in columns:
        if not isinstance(column, dict):
            raise ValueError(str(_("Table field {} column must be an object").format(key)))
        column_key = str(column.get("key") or "").strip()
        if not column_key:
            raise ValueError(str(_("Table field {} column key is required").format(key)))
        if column_key in seen:
            raise ValueError(str(_("Table field {} column key {} is duplicated").format(key, column_key)))
        seen.add(column_key)
        column_type = str(column.get("type") or "text")
        if column_type not in TABLE_COLUMN_TYPES:
            raise ValueError(str(_("Table field {} column type {} is not supported").format(key, column_type)))
        result.append(
            {
                "key": column_key,
                "label": str(column.get("label") or column_key),
                "type": column_type,
            }
        )
    return result


def _is_empty(value: Any) -> bool:
    return value in (None, "", [], {})


def _validate_scalar_choice(item: dict[str, Any], value: Any, label: str) -> str | None:
    allowed = option_values(item)
    if str(value) not in allowed:
        return str(_("Field {} has an invalid option value").format(label))
    return None


def _validate_date_text(value: Any) -> bool:
    text = str(value)
    if not DATE_RE.match(text):
        return False
    try:
        datetime.date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _assert_upload_ownership(value: Any, label: str, user: Any) -> str | None:
    """附件归属断言：文件必须存在且由申请人上传（fail-closed）。

    与动态表单同口径：无用户上下文（种子 / 脚本）跳过；两种值形态（pk 标量 /
    ``{pk, ...}`` 条目）统一按主键校验。
    """
    if user is None or not getattr(user, "pk", None):
        return None
    pks = []
    for entry in value:
        pk = entry.get("pk") if isinstance(entry, dict) else entry
        text = str(pk or "").strip()
        if text:
            pks.append(text)
    if not pks:
        return None
    from file.contracts import UploadFile

    try:
        owned = {str(pk) for pk in UploadFile.objects.filter(pk__in=pks, creator=user).values_list("pk", flat=True)}
    except Exception:  # noqa: BLE001 非法 pk 形态等：按全部不归属处理（fail-closed）
        owned = set()
    if any(pk not in owned for pk in pks):
        return str(_("Field {} contains files that do not belong to you").format(label))
    return None


def _validate_field_value(item: dict[str, Any], value: Any, user: Any = None) -> str | None:
    """按控件类型校验单个字段值（空值已由必填校验处理，值缺失直接通过）。"""
    label = _field_label(item)
    field_type = item.get("type") or "text"
    if field_type == "number":
        try:
            number = float(value)
        except (TypeError, ValueError):
            return str(_("Field {} must be a number").format(label))
        min_value, max_value = item.get("min"), item.get("max")
        if min_value is not None and number < float(min_value):
            return str(_("Field {} must be at least {}").format(label, min_value))
        if max_value is not None and number > float(max_value):
            return str(_("Field {} must be at most {}").format(label, max_value))
        return None
    if field_type in ("text", "textarea"):
        # 历史投影兼容：动态表单的 upload/table/user 曾由表单侧投影为 text，
        # 数组/对象值按原控件语义放行（文本控件在发起页只会产生标量）
        if isinstance(value, (list, dict)):
            return None
        max_length = item.get("max_length")
        if max_length and len(str(value)) > int(max_length):
            return str(_("Field {} exceeds the maximum length of {}").format(label, max_length))
        return None
    if field_type == "date":
        if isinstance(value, (list, tuple)):
            # 历史投影兼容：daterange 曾由表单侧投影为 date，两元素日期区间放行
            return _validate_field_value({**item, "type": "daterange"}, value, user)
        if not _validate_date_text(value):
            return str(_("Field {} must be a date (YYYY-MM-DD)").format(label))
        return None
    if field_type == "daterange":
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            return str(_("Field {} must be a date range").format(label))
        start, end = value
        if not _validate_date_text(start) or not _validate_date_text(end):
            return str(_("Field {} must be a date range (YYYY-MM-DD)").format(label))
        if str(start) > str(end):
            return str(_("Field {} start date cannot be after the end date").format(label))
        return None
    if field_type in ("select", "radio"):
        if isinstance(value, (list, tuple)):
            # 历史投影兼容：checkbox 曾由表单侧投影为 select，多值逐个校验
            for choice in value:
                error = _validate_scalar_choice(item, choice, label)
                if error:
                    return error
            return None
        if isinstance(value, dict):
            return str(_("Field {} must be a single value").format(label))
        return _validate_scalar_choice(item, value, label)
    if field_type == "checkbox":
        if not isinstance(value, (list, tuple)):
            return str(_("Field {} must be a list of options").format(label))
        allowed = set(option_values(item))
        for choice in value:
            if str(choice) not in allowed:
                return str(_("Field {} has an invalid option value").format(label))
        return None
    if field_type == "switch":
        if not isinstance(value, bool):
            return str(_("Field {} must be a boolean").format(label))
        return None
    if field_type == "upload":
        if not isinstance(value, (list, tuple)):
            return str(_("Field {} must be a list of files").format(label))
        if len(value) > MAX_UPLOAD_FILES:
            return str(_("Field {} supports at most {} files").format(label, MAX_UPLOAD_FILES))
        for file_id in value:
            # 兼容两种值形态：文件 pk 标量（流程发起页）与文件条目对象
            # {pk, filename, ...}（动态表单提交），两者都要求 pk 非空
            if isinstance(file_id, dict):
                if not str(file_id.get("pk") or "").strip():
                    return str(_("Field {} contains an invalid file id").format(label))
                continue
            if isinstance(file_id, (list, bool)) or not str(file_id).strip():
                return str(_("Field {} contains an invalid file id").format(label))
        return _assert_upload_ownership(value, label, user)
    if field_type == "table":
        return _validate_table_value(item, value, label)
    if field_type == "user":
        return _validate_user_value(item, value, label)
    return None


def _validate_table_value(item: dict[str, Any], value: Any, label: str) -> str | None:
    """明细子表：行数上限 + 逐行按列类型校验（未知列忽略）。"""
    columns = {str(column.get("key")): column for column in item.get("columns") or []}
    if not isinstance(value, (list, tuple)):
        return str(_("Field {} must be a list of rows").format(label))
    if len(value) > MAX_TABLE_ROWS:
        return str(_("Field {} supports at most {} rows").format(label, MAX_TABLE_ROWS))
    for row in value:
        if not isinstance(row, dict):
            return str(_("Field {} row must be an object").format(label))
        for column_key, raw in row.items():
            column = columns.get(str(column_key))
            if column is None or _is_empty(raw):
                continue
            column_type = column.get("type") or "text"
            if column_type == "number":
                try:
                    float(raw)
                except (TypeError, ValueError):
                    return str(_("Field {} column {} must be a number").format(label, column.get("label")))
            elif column_type == "date":
                if not _validate_date_text(raw):
                    return str(_("Field {} column {} must be a date").format(label, column.get("label")))
            elif isinstance(raw, (list, dict)):
                return str(_("Field {} column {} must be text").format(label, column.get("label")))
    return None


def _validate_user_value(item: dict[str, Any], value: Any, label: str) -> str | None:
    """选人控件：用户名或主键（单值或多值）；必须存在且启用（fail-closed）。"""
    from identity.models import UserInfo

    values = value if isinstance(value, (list, tuple)) else [value]
    if item.get("multiple") is not True and len(values) > 1:
        return str(_("Field {} must be a single user").format(label))
    identifiers = [str(raw).strip() for raw in values if not _is_empty(raw)]
    if not identifiers:
        return None
    lookup: set[str] = set()
    numeric = []
    for identifier in identifiers:
        lookup.add(identifier)
        # isdecimal 而非 isdigit：上标数字（如「²」）.isdigit 为真但 int() 抛错
        if identifier.isdecimal() and len(identifier) <= 18:
            numeric.append(int(identifier))
    from django.db.models import Q

    query = Q(username__in=lookup)
    if numeric:
        query |= Q(pk__in=numeric)
    # 一次取 (username, pk)：主键与用户名两种引用形态共用同一结果集（同一 query 不重复查库）
    found: set[str] = set()
    for username, pk in UserInfo.objects.filter(query, is_active=True).values_list("username", "pk"):
        found.add(str(username))
        found.add(str(pk))
    missing = [identifier for identifier in identifiers if identifier not in found]
    if missing:
        return str(_("Field {} user does not exist or is disabled").format(label))
    return None


def validate_form(flow: Any, form_data: Any, user: Any = None) -> str | None:
    """按 form_schema 校验表单：必填 + 控件类型/选项/范围；通过返回 None。

    选项类控件在字典为空时 fail-closed（不接受任何取值）；未知控件类型按 text
    处理（历史定义兼容），不在发起链路上报错。``user`` 非空时对附件控件追加
    归属断言（只能引用申请人自己上传的文件）。
    """
    if form_data is None:
        form_data = {}
    if not isinstance(form_data, dict):
        return str(_("Form data must be an object"))
    for item in flow.form_schema or []:
        if not isinstance(item, dict):
            continue
        key = item.get("key")
        if not key:
            continue
        value = form_data.get(key)
        if item.get("required") and _is_empty(value):
            return str(_("Field {} is required").format(_field_label(item)))
        if _is_empty(value):
            continue
        error = _validate_field_value(item, value, user)
        if error:
            return error
    return None
