# -*- coding: utf-8 -*-
"""``python -m xadmin_cli`` 入口（未安装 console script 时的等价调用方式）。"""

from __future__ import annotations

from xadmin_cli.entrypoint import main

if __name__ == "__main__":  # pragma: no cover - 模块执行入口
    raise SystemExit(main())
