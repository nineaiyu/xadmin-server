#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin plugin`` 子命令参数注册与分发（install / list / remove）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .output import CliResult

__all__ = ["register_plugin_parsers", "run_plugin_command"]


def _add_dir_options(parser: Any, *, client: bool = True) -> None:
    parser.add_argument(
        "--server-dir",
        default="",
        dest="server_dir",
        help="xadmin-server 目录（默认 XADMIN_SERVER_DIR 或当前工程目录；需包含 manage.py）",
    )
    if client:
        parser.add_argument(
            "--client-dir",
            default="",
            dest="client_dir",
            help="xadmin-client 目录（默认 XADMIN_CLIENT_DIR 或 server 同级 xadmin-client；需包含 package.json）",
        )


def register_plugin_parsers(groups: Any, add_json_flag: Callable[[Any], None]) -> None:
    """向 ``xadmin`` 命令注册 ``plugin`` 子命令组。"""

    parser = groups.add_parser(
        "plugin",
        help="源码插件：install（目录 / 压缩包 / git 仓库安装到 server+client）/ list / remove",
    )
    actions = parser.add_subparsers(dest="action", required=True, metavar="<action>")

    install_parser = actions.add_parser(
        "install",
        help="安装源码插件：复制后端到 server、前端到 client/src/extensions，安装依赖/注册/迁移/种子/自检",
    )
    install_parser.add_argument("target", help="插件来源：本地目录 / .zip / .tar.gz / .tgz / .tar / git 仓库 URL")
    install_parser.add_argument("--ref", default="", help="git 仓库分支 / tag / commit（默认默认分支）")
    _add_dir_options(install_parser)
    install_parser.add_argument(
        "--dry-run", action="store_true", help="只输出安装计划，不写文件 / 不克隆 / 不执行 DB 步骤"
    )
    install_parser.add_argument("--force", action="store_true", help="覆盖已安装（含检测到本地修改）的插件")
    install_parser.add_argument("--skip-migrate", action="store_true", help="跳过 migrate <app>")
    install_parser.add_argument("--skip-seeds", action="store_true", help="跳过 load_init_json 与权限缺口扫描")
    install_parser.add_argument("--no-enable", action="store_true", help="第三方包安装时不写 XADMIN_APPS")
    install_parser.add_argument("--restart", action="store_true", help="安装完成后自动执行重启命令")
    add_json_flag(install_parser)

    list_parser = actions.add_parser("list", help="列出已安装源码插件台账")
    _add_dir_options(list_parser, client=False)
    add_json_flag(list_parser)

    remove_parser = actions.add_parser("remove", help="卸载源码插件（目录移入备份区，保留数据库数据）")
    remove_parser.add_argument("package_id", metavar="id", help="已安装源码插件 package id")
    remove_parser.add_argument("--confirm", default="", help="确认卸载：需与 package id 精确一致")
    _add_dir_options(remove_parser)
    remove_parser.add_argument("--dry-run", action="store_true", help="只输出卸载计划，不改动文件")
    remove_parser.add_argument("--force", action="store_true", help="忽略本地修改检测强制卸载")
    add_json_flag(remove_parser)


def run_plugin_command(action: str, options: dict[str, Any]) -> CliResult:
    """分发 ``xadmin plugin`` 动作。"""

    if action == "install":
        from .plugin_install import run_plugin_install

        return run_plugin_install(options)
    if action == "list":
        from .plugin_admin import run_plugin_list

        return run_plugin_list(options)
    if action == "remove":
        from .plugin_admin import run_plugin_remove

        return run_plugin_remove(options)
    return CliResult(
        payload={"ok": False, "error": f"未知 plugin 动作：{action}", "problems": []},
        error_lines=[f"未知 plugin 动作：{action}"],
        exit_code=2,
    )
