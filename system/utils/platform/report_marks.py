#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""doctor 输出状态标记（唯一事实源）。

doctor 的 ``_report`` 以标记字符串为字典键做样式映射，各只读自检条目
（ops / security / capacity）共用同一组标记——各写一份字面量时，标记一旦
调整就会在最远端抛 ``KeyError``，把自检命令本身打挂。
"""

PASS = "✅"
WARN = "⚠️"
FAIL = "❌"
