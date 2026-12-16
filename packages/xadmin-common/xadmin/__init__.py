# -*- coding: utf-8 -*-
"""xadmin 插件开发者公开 Python 命名空间。

二开 / 插件代码优先从这里导入稳定能力，不要直接依赖内核内部实现路径：

- ``xadmin.sdk``：后端插件稳定 SDK 门面（再导出 ``common.plugin_sdk``，对象恒等）；
- ``xadmin.testing``：二开测试辅助（包清单 / 注册表校验断言等）。

两个子模块的实现仍在内核 ``common`` 与 ``common.plugin_sdk``，本命名空间只做门面；
公开面由 ``tests/unit/common/test_xadmin_sdk.py`` 锁步。
"""

from xadmin import sdk as sdk
from xadmin import testing as testing

__all__ = ["sdk", "testing"]
