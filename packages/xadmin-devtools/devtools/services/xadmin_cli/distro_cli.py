#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin distro`` 子命令参数注册（plan / build / verify / export / inspect）.

解析与分发拆出管理命令以控制单文件行数；行为与 ``distro.run_distro_command`` 对齐。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from common.core.modules import PRESETS

__all__ = ["register_distro_parsers"]


def _add_common_options(parser: Any, add_json_flag: Callable[[Any], None]) -> None:
    parser.add_argument(
        "--preset",
        choices=PRESETS,
        default="full",
        help="发行预设（默认 full；不读取数据库覆盖）",
    )
    parser.add_argument("--enable", default=None, help="额外启用的模块 id，逗号/空白分隔")
    parser.add_argument("--disable", default=None, help="额外停用的模块 id，逗号/空白分隔")
    parser.add_argument("--host", default=None, help="覆盖宿主版本（默认当前宿主版本）")
    parser.add_argument(
        "--package-disable",
        dest="package_disable",
        default=None,
        help="覆盖 PACKAGE_DISABLE 摘除名单（逗号/空白分隔；缺省沿用当前配置）",
    )
    add_json_flag(parser)


def register_distro_parsers(groups: Any, add_json_flag: Callable[[Any], None]) -> None:
    """向 ``xadmin`` 命令注册 ``distro`` 子命令组。"""

    parser = groups.add_parser(
        "distro", help="Distro 锁：plan / build / verify / export / inspect / apply（规划、校验、离线介质与消费端）"
    )
    actions = parser.add_subparsers(dest="action", required=True, metavar="<action>")
    plan_parser = actions.add_parser("plan", help="解析模块组合并生成锁计划（不写盘）")
    _add_common_options(plan_parser, add_json_flag)
    build_parser = actions.add_parser("build", help="生成并写出 xadmin.lock")
    _add_common_options(build_parser, add_json_flag)
    build_parser.add_argument("--output", required=True, help="输出的 xadmin.lock 路径")
    build_parser.add_argument("--force", action="store_true", help="覆盖已存在的锁文件")
    verify_parser = actions.add_parser("verify", help="按锁内配置重算并对比包集合/指纹/模块集合")
    verify_parser.add_argument("lock_path", help="xadmin.lock 文件路径")
    verify_parser.add_argument(
        "--runtime-dir",
        dest="runtime_dir",
        default=None,
        help="可选：运行时根目录（只读对账锁与运行时启用清单 / 当前生效模块；漂移报 XADM-PKG-438）",
    )
    add_json_flag(verify_parser)
    export_parser = actions.add_parser("export", help="导出 xadmin.lock 与官方包清单/可选制品为离线介质 tar.gz")
    export_parser.add_argument("lock_path", help="xadmin.lock 文件路径")
    export_parser.add_argument("--output", required=True, help="输出的离线介质路径（.tar.gz）")
    export_parser.add_argument("--artifacts", default=None, help="可选制品目录（打包其中的 .xadminpkg 文件）")
    export_parser.add_argument("--force", action="store_true", help="覆盖已存在的输出文件")
    add_json_flag(export_parser)
    inspect_parser = actions.add_parser("inspect", help="只读检视离线介质并校验摘要与锁结构")
    inspect_parser.add_argument("bundle_path", help="离线介质 tar.gz 路径")
    add_json_flag(inspect_parser)
    apply_parser = actions.add_parser(
        "apply", help="消费端：校验锁与离线介质后把锁内 .xadminpkg 安装/升级进运行时根（--enable 可选，幂等）"
    )
    apply_parser.add_argument("source", metavar="<lock|bundle>", help="xadmin.lock / 离线介质 tar.gz / 介质目录")
    apply_parser.add_argument("--dir", required=True, dest="dir", help="目标运行时插件根目录")
    apply_parser.add_argument("--artifacts", default=None, help="可选：锁文件配套的 .xadminpkg 制品目录")
    apply_parser.add_argument("--enable", action="store_true", help="安装 / 升级后按运行时启用流程启用")
    apply_parser.add_argument("--dry-run", action="store_true", dest="dry_run", help="只校验并打印计划，不落盘")
    add_json_flag(apply_parser)
