#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin dev`` 子命令参数注册（解析拆出 ``dev.py`` 以控制单文件行数）.

命令形态::

    xadmin dev <plugin_dir> [--policy dev|strict] [--once] [--interval <秒>] [--json]
    xadmin dev init  [--dir <path>] [--force] [--preset core|standard|full] [--json]
    xadmin dev up    [--dir <path>] [--preset <preset>] [--port 8896] [--host 0.0.0.0]
        [--with-demo] [--no-serve] [--dry-run] [--isolated-db] [--db-name <name>]
        [--container] [--container-image <image>] [--container-network <net>]
        [--container-name <name>] [--runtime-image <image>] [--host-repo <path>] [--json]
    xadmin dev clean [--dir <path>] [--db-name <name>] [--confirm <db_name>] [--dry-run] [--json]

首个位置参数为**不是真实目录**的 ``init`` / ``up`` / ``clean`` 时路由到对应子命令解析器，
各子命令选项互不串用；真实同名目录仍按插件目录走默认调试解析器（可用 ``./init``）。
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from types import MethodType
from typing import Any

from common.core.modules import PRESETS
from devtools.services.xadmin_cli.dev_container import default_container_image
from devtools.services.xadmin_cli.dev_host import DEFAULT_HOST, DEFAULT_PORT
from devtools.services.xadmin_cli.dev_policy import POLICY_CHOICES, POLICY_DEV

__all__ = ["DEV_GROUP_DESCRIPTION", "register_dev_parser"]

DEV_GROUP_DESCRIPTION = (
    "本地调试运行时插件：默认 xadmin dev <plugin_dir> [--policy dev|strict] [--once] [--interval <秒>] [--json]；"
    "或子命令 init（生成工作区）/ up（一键开发宿主）/ clean（清理独立开发库）"
)
_DEV_VALUE_OPTIONS = frozenset(
    {
        "--policy",
        "--interval",
        "--dir",
        "--preset",
        "--port",
        "--host",
        "--db-name",
        "--confirm",
        "--container-image",
        "--container-network",
        "--container-name",
        "--runtime-image",
        "--host-repo",
    }
)


def _add_dir_option(parser: Any) -> None:
    parser.add_argument("--dir", dest="dir", default=None, help="目标工作区目录（默认 ./xadmin-dev）")


def _add_preset_option(parser: Any) -> None:
    parser.add_argument(
        "--preset", choices=PRESETS, default="core", help="写入 config.yml 的 MODULE_PRESET（默认 core）"
    )


def _add_db_name_option(parser: Any, help_text: str) -> None:
    parser.add_argument("--db-name", dest="db_name", default=None, help=help_text)


def _build_dev_debug_parser(add_json_flag: Callable[[Any], None], parser_cls: Any = argparse.ArgumentParser) -> Any:
    kwargs: dict[str, Any] = {"prog": "xadmin dev", "description": DEV_GROUP_DESCRIPTION}
    if parser_cls is not argparse.ArgumentParser and hasattr(parser_cls, "__name__"):
        kwargs["called_from_command_line"] = None
        kwargs["missing_args_message"] = None
    try:
        parser = parser_cls(**kwargs)
    except TypeError:
        parser = argparse.ArgumentParser(prog="xadmin dev", description=DEV_GROUP_DESCRIPTION)
    parser.add_argument(
        "plugin_dir",
        help="插件目录（含 xadmin.json 与可选 plugin.py）；路径是真实存在的目录时按插件目录处理（./init 形式）",
    )
    parser.add_argument(
        "--policy",
        choices=POLICY_CHOICES,
        default=POLICY_DEV,
        help="加载策略：dev（默认，dev_mode 宽松调试）/ strict（按生产托管严格策略预检并输出差异告警）",
    )
    parser.add_argument("--once", action="store_true", help="只校验并加载一次后退出（成功 0 / 失败 1）")
    parser.add_argument("--interval", type=float, default=0.5, help="非 --once 模式的轮询间隔秒（默认 0.5）")
    add_json_flag(parser)
    parser.set_defaults(dev_command="debug")
    return parser


def _add_init_parser(actions: Any, add_json_flag: Callable[[Any], None]) -> Any:
    parser = actions.add_parser("init", help="生成最小开发工作区（config.yml / README.md / plugins / plugins_runtime）")
    _add_dir_option(parser)
    parser.add_argument("--force", action="store_true", help="目标目录非空时仍写入生成文件（不删除无关文件）")
    _add_preset_option(parser)
    add_json_flag(parser)
    parser.set_defaults(dev_command="init")
    return parser


def _add_up_parser(actions: Any, add_json_flag: Callable[[Any], None]) -> Any:
    parser = actions.add_parser("up", help="一键准备并启动开发宿主（工作区 → 迁移与种子 → 宿主进程 / 容器）")
    _add_dir_option(parser)
    _add_preset_option(parser)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="宿主监听端口（默认 8896）")
    parser.add_argument("--host", default=DEFAULT_HOST, help="宿主监听地址（默认 0.0.0.0）")
    parser.add_argument("--with-demo", action="store_true", dest="with_demo", help="同时装载演示数据（admin/admin123）")
    parser.add_argument("--no-serve", action="store_true", dest="no_serve", help="只准备工作区与数据库，不启动宿主")
    parser.add_argument("--dry-run", action="store_true", dest="dry_run", help="只生成工作区与执行计划，不写库不启动")
    parser.add_argument("--isolated-db", action="store_true", dest="isolated_db", help="使用独立开发库并迁移")
    _add_db_name_option(parser, "独立开发库名（默认按工作区路径派生 xadmin_dev_<8 位 sha1>）")
    parser.add_argument("--container", action="store_true", dest="container", help="在独立 Docker 容器中运行宿主")
    parser.add_argument(
        "--container-image",
        dest="container_image",
        default=None,
        help=f"[--container] 运行宿主镜像（默认 {default_container_image()}；本地镜像可传 xadmin-server:latest）",
    )
    parser.add_argument(
        "--container-network", dest="container_network", default="", help="[--container] 容器网络（默认自动探测）"
    )
    parser.add_argument("--container-name", dest="container_name", default=None, help="[--container] 容器名")
    parser.add_argument(
        "--runtime-image",
        dest="runtime_image",
        default=None,
        help="最小运行时镜像（默认 nineaiyu/xadmin-server:<宿主版本>；本地镜像可用 xadmin-server:latest）",
    )
    parser.add_argument("--host-repo", dest="host_repo", default=None, help="显式指定宿主仓库目录（含 manage.py）")
    add_json_flag(parser)
    parser.set_defaults(dev_command="up")
    return parser


def _add_clean_parser(actions: Any, add_json_flag: Callable[[Any], None]) -> Any:
    parser = actions.add_parser("clean", help="清理 dev up --isolated-db 创建的独立开发库")
    _add_dir_option(parser)
    _add_db_name_option(parser, "要清理的独立开发库名（默认按工作区路径派生）")
    parser.add_argument("--confirm", dest="confirm", default=None, help="危险操作确认：必须与目标库名完全一致")
    parser.add_argument("--dry-run", action="store_true", dest="dry_run", help="只探测库是否存在，不删除")
    add_json_flag(parser)
    parser.set_defaults(dev_command="clean")
    return parser


def _first_positional(tokens: list[str]) -> tuple[int, str]:
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.startswith("-") and token != "-":
            index += 2 if token in _DEV_VALUE_OPTIONS and "=" not in token else 1
            continue
        return index, token
    return -1, ""


def _dev_parse_known_args(parser: Any, args: Any = None, namespace: Any = None) -> Any:
    """路由: 不存在的 init/up/clean 首个位置参数走子命令解析器，其余走默认插件目录调试解析器。"""

    tokens = list(args if args is not None else [])
    index, token = _first_positional(tokens)
    if index < 0 and any(item in ("-h", "--help") for item in tokens):
        return argparse.ArgumentParser.parse_known_args(parser, tokens, namespace)
    if index >= 0 and token in parser._dev_subparsers and not Path(token).expanduser().is_dir():
        parsed = parser._dev_subparsers[token].parse_args(tokens[:index] + tokens[index + 1 :], namespace)
    else:
        parsed = parser._dev_debug_parser.parse_args(tokens, namespace)
    return parsed, []


def register_dev_parser(groups: Any, add_json_flag: Callable[[Any], None]) -> None:
    """向 ``xadmin`` 命令注册 ``dev`` 子命令组（子命令独立解析器 + 默认插件目录调试解析器）。"""

    parser = groups.add_parser(
        "dev", help="本地调试运行时插件 / 生成工作区 / 启动开发宿主", description=DEV_GROUP_DESCRIPTION
    )
    actions = parser.add_subparsers(dest="dev_action", metavar="<command>", title="子命令")
    parser._dev_subparsers = {
        "init": _add_init_parser(actions, add_json_flag),
        "up": _add_up_parser(actions, add_json_flag),
        "clean": _add_clean_parser(actions, add_json_flag),
    }
    parser_cls = type(parser)
    debug_parser = _build_dev_debug_parser(add_json_flag, parser_cls)
    if hasattr(parser, "called_from_command_line"):
        debug_parser.called_from_command_line = parser.called_from_command_line
    parser._dev_debug_parser = debug_parser
    parser.parse_known_args = MethodType(_dev_parse_known_args, parser)
