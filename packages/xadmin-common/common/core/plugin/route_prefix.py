#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""runtime 插件路由宿主保留前缀校验.

``pattern`` 必须以 ``^/api/xadmin-ext/<package_id>/`` 开头，但仅做
``str.startswith`` 会被正则顶层交替绕过：
``^/api/xadmin-ext/acme/|^/api/identity/user`` 虽然以保留前缀的文本开头，
正则却能匹配任意宿主路径。这里按正则语法切出顶层交替分支（忽略转义与字符类，
不拆分组内部的分支），要求**每个**分支都以保留前缀锚定；合法多路径
``^/api/xadmin-ext/acme/a$|^/api/xadmin-ext/acme/b$`` 与分组交替
``^/api/xadmin-ext/acme/(?:a|b)$`` 仍然通过。

括号扫描只检查一个刻意收窄的 ``(?`` 扩展白名单（非捕获 / 命名捕获 / 环视 / 原子组）：
内联标志（如 ``(?x)`` 会忽略空白并把 ``#`` 当注释）、正则注释 ``(?#...)``、条件分组
等会改变解析规则的语法一律拒绝，避免扫描器与 ``re`` 的括号语义不一致被用来绕过；
字符类按 ``re`` 规则处理开头的字面 ``]``（如 ``[])]``）。新语法不会被静默放行：
未知的 ``(?...`` 表达式直接判为非法，宁可拒绝该 pattern 也不接受未经验证的解析差异。
"""

from __future__ import annotations

import re

from common.core.package.issue_codes import CODE_ROUTE_ARG_TYPE_INVALID, CODE_ROUTE_PATTERN_INVALID

#: 允许出现在 pattern 里的 ``(?`` 扩展分组前缀；其余扩展语法（内联标志 / 注释 / 条件）拒绝
_ALLOWED_EXTENSION_PREFIXES: tuple[str, ...] = (
    "(?:",
    "(?=",
    "(?!",
    "(?<=",
    "(?<!",
    "(?>",
)


class RuntimeRouteError(ValueError):
    """runtime 路由配置 / 登记错误（非法 pattern、非法方法或路由冲突；稳定问题码 ``code``）。"""

    code = CODE_ROUTE_PATTERN_INVALID

    def __init__(self, message: str, code: str | None = None) -> None:
        if code:
            self.code = code
        super().__init__(message)


class RuntimeRouteTypeError(RuntimeRouteError, TypeError):
    """runtime 路由入参类型 / 取值错误（同属 ``RuntimeRouteError`` 家族且可被 ``TypeError`` 捕获）。"""

    code = CODE_ROUTE_ARG_TYPE_INVALID


def _skip_character_class(pattern: str, start: int) -> int:
    """返回从 ``[`` 开始的字符类结束后的下标（开头 ``]`` 是字面量，不是类结束）。"""

    index = start + 1
    if index < len(pattern) and pattern[index] == "^":
        index += 1
    if index < len(pattern) and pattern[index] == "]":
        index += 1
    while index < len(pattern):
        char = pattern[index]
        if char == "\\":
            index += 2
            continue
        if char == "]":
            return index + 1
        index += 1
    raise RuntimeRouteError(f"非法路由正则 pattern {pattern!r}：字符类未闭合")


def top_level_alternatives(pattern: str) -> list[str]:
    """按顶层 ``|`` 切分正则 pattern；分组内 / 字符类内 / 转义的竖线不切。

    只接受可被手工扫描安全识别的正则子集；``(?#...)``、内联标志、条件分组等
    改变解析规则的扩展语法会抛 :class:`RuntimeRouteError`（宁可拒绝也不放行）。
    """

    parts: list[str] = []
    start = 0
    depth = 0
    index = 0
    length = len(pattern)
    while index < length:
        char = pattern[index]
        if char == "\\":
            index += 2
            continue
        if char == "[":
            index = _skip_character_class(pattern, index)
            continue
        if char == "(":
            if pattern.startswith("(?#", index):
                raise RuntimeRouteError(
                    f"非法路由正则 pattern {pattern!r}：不支持正则注释 (?#...)，无法安全校验宿主保留前缀"
                )
            if pattern.startswith("(?P<", index):
                end = pattern.find(">", index + 4)
                if end == -1 or not pattern[index + 4 : end].isidentifier():
                    raise RuntimeRouteError(f"非法路由正则 pattern {pattern!r}：命名分组名称不合法")
                depth += 1
                index = end + 1
                continue
            if pattern.startswith("(?P=", index):
                end = pattern.find(")", index + 4)
                if end == -1 or not pattern[index + 4 : end].isidentifier():
                    raise RuntimeRouteError(f"非法路由正则 pattern {pattern!r}：命名反向引用不合法")
                index = end + 1
                continue
            if pattern.startswith("(?", index):
                extension = next(
                    (candidate for candidate in _ALLOWED_EXTENSION_PREFIXES if pattern.startswith(candidate, index)),
                    None,
                )
                if extension is None:
                    raise RuntimeRouteError(
                        f"非法路由正则 pattern {pattern!r}：不支持的 (? 扩展分组（内联标志 / 条件 / 注释等）"
                    )
                depth += 1
                index += len(extension)
                continue
            depth += 1
            index += 1
            continue
        if char == ")":
            depth = max(0, depth - 1)
            index += 1
            continue
        if char == "|" and depth == 0:
            parts.append(pattern[start:index])
            start = index + 1
        index += 1
    parts.append(pattern[start:])
    return parts


def pattern_has_reserved_prefix(pattern: str, prefix: str) -> bool:
    """每个顶层分支是否都以锚定的宿主保留前缀开头（逐分支校验，防交替绕过）。"""

    if not isinstance(pattern, str) or not isinstance(prefix, str):
        return False
    anchored = (f"^{prefix}", f"^{re.escape(prefix)}")
    try:
        alternatives = top_level_alternatives(pattern)
    except RuntimeRouteError:
        return False
    return bool(alternatives) and all(
        any(alternative.startswith(candidate) for candidate in anchored) for alternative in alternatives
    )
