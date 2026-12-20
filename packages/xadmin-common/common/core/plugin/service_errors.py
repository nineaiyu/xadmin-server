#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件依赖注入错误类型（``ServiceError`` 家族）与 token 标签辅助.

从 ``container`` 拆出以控制单文件行数；``container`` 再导出同名符号，外部导入
路径与异常继承关系保持不变，每个异常都带稳定问题码 ``code``。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from common.core.package.issue_codes import (
    CODE_CIRCULAR_DEPENDENCY,
    CODE_SERVICE_ERROR,
    CODE_SERVICE_NOT_REGISTERED,
    CODE_SERVICE_RESOLUTION,
)

_MISSING: Any = object()

#: 服务 token：非空字符串或类型对象
Token = str | type[Any]


def _validate_token(token: Any) -> Token:
    if isinstance(token, str):
        if not token.strip():
            raise ServiceError("服务 token 必须是非空字符串（service token must be a non-empty string）")
        return token
    if isinstance(token, type):
        return token
    raise ServiceError(
        f"服务 token 必须是 str 或 type（service token must be str or type），收到 {type(token).__name__}"
    )


def _token_label(token: Any) -> str:
    return token.__qualname__ if isinstance(token, type) else (token if isinstance(token, str) else repr(token))


class ServiceError(ValueError):
    """依赖注入错误基类（继承 ``ValueError`` 兼容非法配置口径）。"""

    code = CODE_SERVICE_ERROR

    def __init__(self, message: str, *, code: str | None = None) -> None:
        if code:
            self.code = code
        super().__init__(message)


class ServiceNotRegisteredError(ServiceError, LookupError):
    """请求的服务未注册（可携带可用宿主服务提示）。"""

    code = CODE_SERVICE_NOT_REGISTERED

    def __init__(self, token: Any, *, hint: str = "") -> None:
        self.token = token
        self.hint = hint
        message = f"服务 {_token_label(token)} 未注册（service {_token_label(token)} is not registered）"
        if hint:
            message = f"{message}：{hint}"
        super().__init__(message)


class CircularDependencyError(ServiceError):
    """检测到循环依赖。"""

    code = CODE_CIRCULAR_DEPENDENCY

    def __init__(self, token: Any, chain: Iterable[Any] = ()) -> None:
        self.token, self.chain = token, tuple(chain)
        path = " -> ".join(_token_label(item) for item in (self.chain or (token, token)))
        super().__init__(f"检测到循环依赖（circular dependency detected）：{path}")


class ServiceResolutionError(ServiceError):
    """服务解析 / 创建失败（携带依赖链与原始原因）。"""

    code = CODE_SERVICE_RESOLUTION

    def __init__(self, message: str, *, token: Any = _MISSING, chain: Iterable[Any] = ()) -> None:
        self.token, self.chain = token, tuple(chain)
        if self.chain:
            message = f"{message} (依赖链 dependency chain: {' -> '.join(_token_label(i) for i in self.chain)})"
        super().__init__(message)
