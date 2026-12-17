#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""Plugin Template Fullstack（xadmin 插件，由 ``manage.py xadmin package create`` 生成）。

插件身份声明在包内 ``xadmin.json``（schemaVersion 2 统一包清单）：
``package_manifest()`` 是 ``pyproject.toml`` 里
``[project.entry-points."xadmin.packages"]`` 的提供方，供宿主工具链与分发包元数据
识别插件身份（id / 版本 / 宿主版本区间 / app / 模块 / 前端扩展点 / seeds）。
"""

from pathlib import Path

__version__ = "0.1.0"


def package_manifest() -> Path:
    """返回包内统一包清单 ``xadmin.json`` 的路径。"""
    return Path(__file__).with_name("xadmin.json")
