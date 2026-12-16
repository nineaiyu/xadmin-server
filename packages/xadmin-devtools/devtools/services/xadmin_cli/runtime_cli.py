#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin runtime`` 子命令参数注册（解析与分发拆出管理命令，控制单文件行数）.

命令形态::

    xadmin runtime list    [--dir <root>] [--json]
    xadmin runtime status  <id> [--dir <root>] [--json]
    xadmin runtime health  [--dir <root>] [--json]
    xadmin runtime enable  <id> [--dir <root>] [--json]
    xadmin runtime disable <id> [--dir <root>] [--json]
    xadmin runtime reload  <id> [--dir <root>] [--json]
    xadmin runtime install <archive.xadminpkg> [--dir <root>] [--enable] [--force] [--key <pubkey>] [--json]
    xadmin runtime upgrade <archive.xadminpkg> [--dir <root>] [--key <pubkey>] [--json]

``--dir`` 省略时使用 ``XADMIN_PLUGIN_RUNTIME_DIR``，再回落 ``<PROJECT_DIR>/plugins_runtime``。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .runtime import run_runtime_command as run_runtime_command

__all__ = ["register_runtime_parsers", "run_runtime_command"]

_DIR_HELP = "运行时插件根目录（默认 XADMIN_PLUGIN_RUNTIME_DIR 或 <工程>/plugins_runtime）"


def _add_dir(parser: Any) -> None:
    parser.add_argument("--dir", default="", help=_DIR_HELP)


def _add_id_action(
    actions: Any,
    name: str,
    help_text: str,
    add_json_flag: Callable[[Any], None],
) -> None:
    parser = actions.add_parser(name, help=help_text)
    parser.add_argument("plugin_id", metavar="id", help="运行时插件 package id")
    _add_dir(parser)
    add_json_flag(parser)


def _add_archive_action(
    actions: Any,
    name: str,
    help_text: str,
    add_json_flag: Callable[[Any], None],
    *,
    install: bool,
) -> None:
    parser = actions.add_parser(name, help=help_text)
    parser.add_argument("archive", metavar="archive.xadminpkg", help=".xadminpkg 离线包路径")
    _add_dir(parser)
    if install:
        parser.add_argument("--enable", action="store_true", help="安装后立即启用（写入状态文件并加载）")
        parser.add_argument("--force", action="store_true", help="目标插件已存在时覆盖（版本冲突需显式覆盖）")
    parser.add_argument("--key", default=None, help="Ed25519 公钥文件（归档带签名时校验）")
    add_json_flag(parser)


def register_runtime_parsers(groups: Any, add_json_flag: Callable[[Any], None]) -> None:
    """向 ``xadmin`` 命令注册 ``runtime`` 子命令组。"""

    parser = groups.add_parser(
        "runtime",
        help=(
            "运行时插件：list / status / health / enable / disable / reload / "
            "install / upgrade（目录托管 + 热加载 / 热卸载 / 热更新）"
        ),
    )
    actions = parser.add_subparsers(dest="action", required=True, metavar="<action>")
    list_parser = actions.add_parser("list", help="只读列出运行时插件、状态、顺序与问题（不改状态文件、不加载插件）")
    _add_dir(list_parser)
    add_json_flag(list_parser)
    _add_id_action(actions, "status", "展示单个运行时插件状态与贡献摘要", add_json_flag)
    health_parser = actions.add_parser("health", help="运行时插件宿主健康快照（计数 / 错误 / 轮询状态）")
    _add_dir(health_parser)
    add_json_flag(health_parser)
    _add_id_action(actions, "enable", "启用运行时插件（持久化并加载）", add_json_flag)
    _add_id_action(actions, "disable", "禁用运行时插件（持久化并卸载）", add_json_flag)
    _add_id_action(actions, "reload", "热重载运行时插件（保留启用状态）", add_json_flag)
    _add_archive_action(
        actions,
        "install",
        "校验并安装 .xadminpkg 离线包（目标冲突需 --force）",
        add_json_flag,
        install=True,
    )
    _add_archive_action(
        actions,
        "upgrade",
        "校验并升级已安装的 .xadminpkg（保留启用状态并触发热重载）",
        add_json_flag,
        install=False,
    )
