#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件运行时核心：依赖注入、扩展点、沙箱、权限与生命周期管理。

各子模块保持低耦合：``container``（依赖注入）、``extension_points``（扩展点与标准目录）、
``sandbox``（隔离执行/熔断/降级）、``permissions``（插件权限上下文与策略）、
``dependencies``（依赖求解）、``lifecycle``（生命周期状态机与热加载/热更新/热卸载）。

公共导出统一经 ``common.plugin_sdk`` 与 ``xadmin.sdk`` 稳定面暴露，见对应模块。
"""

__all__: list[str] = []
