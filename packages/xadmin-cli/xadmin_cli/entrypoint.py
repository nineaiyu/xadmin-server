#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin`` CLI 独立分发薄入口（console script）。

等价于 ``python manage.py xadmin ...``：转发到 ``xadmin-devtools`` 的统一入口实现
（``devtools.services.xadmin_cli.entrypoint:main``），保持参数解析、退出码与
``--json`` 输出语义完全一致。本模块导入期只依赖标准库，延迟导入实现模块，
避免独立安装或导入期触发 Django 初始化。
"""

from __future__ import annotations

from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    """console script 入口：等价 ``manage.py xadmin <argv>``，返回进程退出码。"""
    from devtools.services.xadmin_cli.entrypoint import main as _main

    return _main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
