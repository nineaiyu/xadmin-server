#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""前端扩展 ``pages`` 键解析：支持 JSON 清单与 TS/JS ``pages: {...}`` 对象（含嵌套值不截断）。"""

from __future__ import annotations

import json
import re

_PAGES_HEAD = re.compile(r"""(?<![\w$])["']?pages["']?\s*:\s*\{""")


def _json_pages_keys(source: str) -> set[str] | None:
    stripped = source.strip()
    if not stripped.startswith("{"):
        return None
    try:
        data = json.loads(stripped)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    pages = data.get("pages")
    if isinstance(pages, dict):
        return {str(key) for key in pages}
    return set()


def _balanced_block(source: str, open_index: int) -> str | None:
    """从 ``{`` 开始按括号深度找匹配的 ``}``（跳过字符串字面量），返回内部文本。"""

    depth = 0
    quote = ""
    escaped = False
    for index in range(open_index, len(source)):
        char = source[index]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
            continue
        if char in {'"', "'", "`"}:
            quote = char
            continue
        if char == "{":
            depth += 1
            continue
        if char == "}":
            depth -= 1
            if depth == 0:
                return source[open_index + 1 : index]
    return None


def _top_level_quoted_keys(body: str) -> set[str]:
    """提取对象字面量第一层的字符串键（嵌套对象内的键不计入 ``pages`` 键集合）。"""

    keys: set[str] = set()
    depth = 0
    index = 0
    length = len(body)
    while index < length:
        char = body[index]
        if char in {'"', "'"} or char == "`":
            quote = char
            index += 1
            chars: list[str] = []
            escaped = False
            while index < length:
                current = body[index]
                if escaped:
                    chars.append(current)
                    escaped = False
                elif current == "\\":
                    escaped = True
                elif current == quote:
                    break
                else:
                    chars.append(current)
                index += 1
            index += 1
            if depth == 0:
                lookahead = index
                while lookahead < length and body[lookahead] in " \t\r\n":
                    lookahead += 1
                if lookahead < length and body[lookahead] == ":":
                    keys.add("".join(chars))
            continue
        if char in "{[":
            depth += 1
        elif char in "}]":
            depth = max(0, depth - 1)
        index += 1
    return keys


def pages_keys(source: str) -> set[str]:
    """解析前端 ``pages`` 键集合：JSON 清单直接取 ``pages`` 对象键；TS/JS 按括号配平提取。"""

    json_keys = _json_pages_keys(source)
    if json_keys is not None:
        return json_keys
    keys: set[str] = set()
    for match in _PAGES_HEAD.finditer(source):
        body = _balanced_block(source, match.end() - 1)
        if body is not None:
            keys |= _top_level_quoted_keys(body)
    return keys
