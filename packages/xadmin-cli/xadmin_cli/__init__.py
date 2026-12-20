#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin`` CLI 独立分发入口包。

CLI 实现位于 ``xadmin-devtools``（``devtools.services.xadmin_cli``）；本包提供可独立
分发的 ``xadmin`` console script 入口与分发元数据，导入期只依赖标准库。
"""

from __future__ import annotations

from importlib import metadata

# 发布脚本按字面量读取版本事实源；运行时以分发元数据为准，源码树未安装时回落下值。
__version__ = "1.0.0"
try:
    __version__ = metadata.version("xadmin-cli")
except metadata.PackageNotFoundError:
    pass

__all__ = ["__version__"]
