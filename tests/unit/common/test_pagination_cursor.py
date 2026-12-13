# -*- coding: utf-8 -*-
"""Keyset 游标：手工/旧客户端的不带时区时间戳不得在 PG 上抛 500。"""

import base64
import json
import uuid

import pytest
from rest_framework.exceptions import ValidationError

from common.core.pagination import KeysetPageNumber
from system.models.dict import DataDict

pytestmark = pytest.mark.django_db


def _cursor(payload: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode()


def test_naive_cursor_datetime_is_made_aware():
    pagination = KeysetPageNumber()
    raw = _cursor({"t": "2026-01-01T00:00:00", "pk": str(uuid.uuid4())})
    queryset = pagination._apply_cursor(DataDict.objects.all(), raw)
    assert list(queryset) == []


def test_invalid_cursor_rejected():
    pagination = KeysetPageNumber()
    with pytest.raises(ValidationError):
        pagination._apply_cursor(DataDict.objects.all(), "not-a-cursor")


def test_encode_null_created_time_uses_empty_marker():
    """created_time 为 NULL 的行参与编码时不得抛 AttributeError（500）。"""

    class _Row:
        created_time = None
        pk = uuid.uuid4()

    raw = KeysetPageNumber._encode(_Row())
    payload = json.loads(base64.urlsafe_b64decode(raw.encode()).decode())
    assert payload["t"] == ""


def test_null_rows_continue_in_cursor_mode():
    """降序把 NULL 排最前：NULL 行之后的续页既不能 500，也不能跳过非 NULL 行。"""
    rows = [DataDict.objects.create(code=f"cursor_null_{index}", label=f"L{index}") for index in range(3)]
    DataDict.objects.filter(pk=rows[0].pk).update(created_time=None)
    ordered = list(DataDict.objects.order_by("-created_time", "-pk"))
    assert ordered[0].pk == rows[0].pk

    raw = KeysetPageNumber._encode(ordered[0])
    rest = list(KeysetPageNumber()._apply_cursor(DataDict.objects.all(), raw))
    assert rows[0].pk not in {row.pk for row in rest}
    assert {row.pk for row in rest} == {rows[1].pk, rows[2].pk}
