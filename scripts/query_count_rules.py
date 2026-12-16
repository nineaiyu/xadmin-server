#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""重复 SQL 门禁的判定规则（自 ``check_query_counts.py`` 拆出，控制单文件体量）。

三件事，与取数 / 探测无关，可独立测试：

1. **SQL 归一**：字面量（字符串 / 数字 / ``IN`` 列表）与空白折叠后比较，避免逐参数形态算不同语句；
2. **框架语句排除**：事务控制、会话设置、advisory lock 与业务取数无关，重复出现不算 N+1；
3. **豁免基线**：按「端点 + 允许的最大重复次数」登记常量型重复（``sql_hint`` 可进一步收窄），
   超过 ``max_repeat`` 仍判红——以整条归一化 SQL 为键时，数据状态变化（WHERE / ORDER BY
   文本漂移）会让条目失配并重新报警，故不采用。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

_STRING_LITERAL = re.compile(r"'(?:[^'\\]|\\.)*'")
_NUMBER_LITERAL = re.compile(r"(?<![\w.'\"])-?\d+(?:\.\d+)?(?![\w.'\"])")
_IN_LIST = re.compile(r"\bIN \((?:\s*\?[\s,]*)+\)", re.IGNORECASE)
_WHITESPACE = re.compile(r"\s+")
# 框架 / 连接池层语句：与业务取数无关，重复出现属正常（事务、会话设置、advisory lock）
_INFRA_PREFIXES = (
    "savepoint",
    "release savepoint",
    "rollback to savepoint",
    "begin",
    "commit",
    "end",
    "start transaction",
    "set ",
    "reset ",
    "discard",
    "deallocate",
    "show ",
)


def normalize_sql(sql: str) -> str:
    """SQL 字面量归一：字符串 / 数字 / IN 列表 / 空白折叠，用于「同一 SQL」比较。"""
    text = _STRING_LITERAL.sub("?", sql)
    text = _NUMBER_LITERAL.sub("?", text)
    text = _IN_LIST.sub("IN (?)", text)
    return _WHITESPACE.sub(" ", text).strip().rstrip(";")


def is_infra_sql(sql: str) -> bool:
    """框架 / 连接层语句（事务控制、会话设置、advisory lock）不算业务重复。"""
    low = sql.lstrip().lower()
    if any(low.startswith(prefix) for prefix in _INFRA_PREFIXES):
        return True
    return "advisory" in low


def one_line(text: str) -> str:
    """空白折叠为单行（失败摘要等展示用）。"""
    return _WHITESPACE.sub(" ", text).strip()


def count_repeats(queries: list[str], threshold: int = 2) -> list[tuple[int, str]]:
    """按归一化 SQL 统计重复次数，返回 ``(次数, 归一化 SQL)``，次数降序且 ≥ threshold。"""
    counter: Counter[str] = Counter()
    for sql in queries:
        if is_infra_sql(sql):
            continue
        key = normalize_sql(sql)
        if key:
            counter[key] += 1
    return [(count, sql) for sql, count in counter.most_common() if count >= threshold]


@dataclass(frozen=True)
class BaselineEntry:
    """豁免基线条目：某端点允许的重复次数上限（可按 SQL 子串收窄）。"""

    endpoint: str
    max_repeat: int
    sql_hint: str = ""
    reason: str = ""


def load_baseline(path: Path) -> list[BaselineEntry]:
    """读豁免基线：``{"entries": [{endpoint, max_repeat, reason, sql_hint?}]}``。

    只接受端点 + 允许次数的新格式（以整条归一化 SQL 为键会在数据状态变化时失配）。
    """
    payload = json.loads(path.read_text(encoding="utf-8"))
    entries = payload.get("entries", []) if isinstance(payload, dict) else payload
    result: list[BaselineEntry] = []
    for entry in entries:
        if "endpoint" not in entry or "max_repeat" not in entry:
            raise ValueError(f"基线条目缺少 endpoint / max_repeat：{entry!r}")
        result.append(
            BaselineEntry(
                endpoint=str(entry["endpoint"]),
                max_repeat=int(entry["max_repeat"]),
                sql_hint=str(entry.get("sql_hint") or ""),
                reason=str(entry.get("reason") or ""),
            )
        )
    return result


def allowed_repeat(endpoint: str, sql: str, baseline: list[BaselineEntry]) -> int:
    """该 ``(端点, 归一化 SQL)`` 允许的重复次数：能命中的基线条目里取最大 ``max_repeat``。

    命中条件 = 端点完全相同；条目声明了 ``sql_hint`` 时还要求归一化 SQL 含该子串
    （同一端点多条不同形态的查询可分别登记）。未命中返回 0（一律按候选处理）。
    """
    allowed = 0
    for entry in baseline:
        if entry.endpoint != endpoint:
            continue
        if entry.sql_hint and entry.sql_hint not in sql:
            continue
        allowed = max(allowed, entry.max_repeat)
    return allowed
