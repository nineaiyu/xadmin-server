#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件市场统一业务异常（携带 ``XADM-PKG-440``~``446`` 问题码，供视图转响应信封）。"""

from __future__ import annotations

from typing import Any

#: 插件源不可达 / 超时 / HTTP 错误 / 限流
CODE_SOURCE_UNREACHABLE = "XADM-PKG-440"
#: 索引格式非法 / 字段越界 / 超出上限
CODE_INDEX_INVALID = "XADM-PKG-441"
#: 条目或版本不存在 / 与当前宿主或 SDK 不兼容
CODE_NOT_FOUND = "XADM-PKG-442"
#: 下载归档 sha256 或包内清单 id / version 与索引不一致
CODE_ARCHIVE_MISMATCH = "XADM-PKG-443"
#: 下载被拒（大小超限 / 主机不在白名单 / 非法重定向 / 私网拦截）
CODE_DOWNLOAD_REJECTED = "XADM-PKG-444"
#: 源配置非法 / 重名 / 官方源不可改删
CODE_SOURCE_CONFIG = "XADM-PKG-445"
#: 评价非法（评分越界 / 内容超长 / 无权限）
CODE_REVIEW_INVALID = "XADM-PKG-446"

__all__ = [
    "CODE_ARCHIVE_MISMATCH",
    "CODE_DOWNLOAD_REJECTED",
    "CODE_INDEX_INVALID",
    "CODE_NOT_FOUND",
    "CODE_REVIEW_INVALID",
    "CODE_SOURCE_CONFIG",
    "CODE_SOURCE_UNREACHABLE",
    "PluginMarketError",
]


class PluginMarketError(Exception):
    """插件市场业务异常：``code`` 为 ``XADM-PKG-440``~``446`` 问题码，``message`` 可直接展示。"""

    def __init__(self, code: str, message: str, *, detail: dict[str, Any] | None = None) -> None:
        self.code = code
        self.message = str(message)
        self.detail = dict(detail or {})
        super().__init__(self.message)

    def to_problem(self) -> dict[str, Any]:
        """转响应信封 ``problems[]`` 条目（保留问题码与说明，附带扩展字段）。"""

        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        payload.update(self.detail)
        return payload
