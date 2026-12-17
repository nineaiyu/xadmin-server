#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin`` CLI 独立分发入口包。

CLI 实现位于 ``xadmin-devtools``（``devtools.services.xadmin_cli``）；本包提供可独立
分发的 ``xadmin`` console script 入口与分发元数据，导入期只依赖标准库。
"""

from __future__ import annotations

__version__ = "1.0.0"

__all__ = ["__version__"]
