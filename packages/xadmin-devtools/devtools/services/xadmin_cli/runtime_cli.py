#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin runtime`` 子命令参数注册（解析与分发拆出管理命令，控制单文件行数）.

命令形态::

    xadmin runtime list    [--dir <root>] [--json]
    xadmin runtime status  <id> [--dir <root>] [--json]
    xadmin runtime health  [--dir <root>] [--json]
    xadmin runtime verify  <id> [--dir <root>] [--json]
    xadmin runtime routes  [--json]
    xadmin runtime metrics [--format prometheus|json] [--json]
    xadmin runtime enable  <id> [--dir <root>] [--json]
    xadmin runtime disable <id> [--dir <root>] [--json]
    xadmin runtime reload  <id> [--dir <root>] [--json]
    xadmin runtime rollback <id> [--dir <root>] [--json]
    xadmin runtime install <archive.xadminpkg> [--dir <root>] [--enable] [--force]
        [--key <pubkey>] [--trusted-keys <dir>] [--signature-policy <signed-only|allow-unsigned>] [--json]
    xadmin runtime upgrade <archive.xadminpkg> [--dir <root>]
        [--key <pubkey>] [--trusted-keys <dir>] [--signature-policy <signed-only|allow-unsigned>] [--json]
    xadmin runtime clear-storage <id> [--collection <name>] [--dir <root>]
        [--confirm <id>] [--dry-run] [--json]
    xadmin runtime remove  <id> [--dir <root>] --confirm <id> [--json]

``--dir`` 省略时使用 ``XADMIN_PLUGIN_RUNTIME_DIR``，再回落 ``<PROJECT_DIR>/plugins_runtime``。
``--trusted-keys`` 省略时读 ``<BASE_DIR>/extensions/trusted_keys/*.pub``；
``--signature-policy`` 省略时读 ``XADMIN_PACKAGE_SIGNATURE_POLICY``（未显式配置时按环境判定：
pytest / ``DEBUG`` 为 ``allow-unsigned``，生产与独立脚本为 ``signed-only``）。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .runtime import run_runtime_command as run_runtime_command

__all__ = ["register_runtime_parsers", "run_runtime_command"]

_DIR_HELP = "运行时插件根目录（默认 XADMIN_PLUGIN_RUNTIME_DIR 或 <工程>/plugins_runtime）"


def _add_dir(parser: Any) -> None:
    parser.add_argument("--dir", default="", help=_DIR_HELP)


_ACTOR_HELP = "审计操作者（默认 XADMIN_CLI_ACTOR 或 cli）"


def _add_actor(parser: Any) -> None:
    parser.add_argument("--actor", default="", help=_ACTOR_HELP)


def _add_remote_options(parser: Any, *, metrics: bool = False) -> None:
    parser.add_argument(
        "--url",
        default="",
        help=(
            "远端运行中服务根地址（如 http://127.0.0.1:8896）；省略时保持当前 CLI 进程视角；"
            f"给出后只读请求 {'GET /api/common/api/metrics' if metrics else 'GET /api/xadmin/plugins/<health|routes>'}"
        ),
    )
    env_hint = "XADMIN_API_TOKEN / METRICS_TOKEN" if metrics else "XADMIN_API_TOKEN"
    scheme = "Bearer" if metrics else "Pat"
    parser.add_argument(
        "--token",
        default="",
        help=(
            f"远端访问令牌（不推荐：进程列表可见；优先用环境变量 {env_hint}；显式 --token 优先；"
            f"按 Authorization: {scheme} 发送）"
        ),
    )


def _add_id_action(
    actions: Any,
    name: str,
    help_text: str,
    add_json_flag: Callable[[Any], None],
) -> None:
    parser = actions.add_parser(name, help=help_text)
    parser.add_argument("plugin_id", metavar="id", help="运行时插件 package id")
    _add_dir(parser)
    _add_actor(parser)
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
    _add_actor(parser)
    if install:
        parser.add_argument("--enable", action="store_true", help="安装后立即启用（写入状态文件并加载）")
        parser.add_argument("--force", action="store_true", help="目标插件已存在时覆盖（版本冲突需显式覆盖）")
    parser.add_argument(
        "--key",
        default=None,
        help="Ed25519 公钥文件（归档带签名时校验，优先于可信公钥目录）",
    )
    parser.add_argument(
        "--trusted-keys",
        default=None,
        dest="trusted_keys",
        help="可信公钥目录（*.pub，默认 <BASE_DIR>/extensions/trusted_keys）",
    )
    parser.add_argument(
        "--signature-policy",
        default=None,
        dest="signature_policy",
        choices=("signed-only", "allow-unsigned"),
        help=(
            "归档签名策略（默认读 XADMIN_PACKAGE_SIGNATURE_POLICY；未显式配置时按环境判定："
            "pytest / DEBUG 为 allow-unsigned，生产与独立脚本为 signed-only）"
        ),
    )
    add_json_flag(parser)


def _add_clear_storage_action(
    actions: Any,
    add_json_flag: Callable[[Any], None],
) -> None:
    parser = actions.add_parser(
        "clear-storage",
        help="清理运行时插件持久化存储（默认需 --confirm 精确匹配；--dry-run 只统计不删除）",
    )
    parser.add_argument("plugin_id", metavar="id", help="运行时插件 package id（插件目录不存在也可清理）")
    parser.add_argument("--collection", default=None, help="仅清理指定集合（省略则清理该插件全部集合）")
    _add_dir(parser)
    _add_actor(parser)
    parser.add_argument("--confirm", default="", help="确认删除：需与 package id 精确一致")
    parser.add_argument("--dry-run", action="store_true", dest="dry_run", help="只统计命中记录数，不删除")
    add_json_flag(parser)


def _add_remove_action(actions: Any, add_json_flag: Callable[[Any], None]) -> None:
    parser = actions.add_parser(
        "remove",
        help="卸载运行时插件（删除目录 / 历史 / 启用意图 / 安装记录 / 制品；需 --confirm 精确匹配 id）",
    )
    parser.add_argument("plugin_id", metavar="id", help="运行时插件 package id")
    _add_dir(parser)
    _add_actor(parser)
    parser.add_argument("--confirm", default="", help="确认卸载：需与 package id 精确一致")
    add_json_flag(parser)


def register_runtime_parsers(groups: Any, add_json_flag: Callable[[Any], None]) -> None:
    """向 ``xadmin`` 命令注册 ``runtime`` 子命令组。"""

    parser = groups.add_parser(
        "runtime",
        help=(
            "运行时插件：list / status / health / verify / routes / metrics / enable / disable / reload / rollback / "
            "install / upgrade / clear-storage / remove（目录托管 + 热加载 / 热卸载 / 热更新 / 一键回滚 / 存储清理 / 卸载）"
        ),
    )
    actions = parser.add_subparsers(dest="action", required=True, metavar="<action>")
    list_parser = actions.add_parser("list", help="只读列出运行时插件、状态、顺序与问题（不改状态文件、不加载插件）")
    _add_dir(list_parser)
    add_json_flag(list_parser)
    _add_id_action(actions, "status", "展示单个运行时插件状态与贡献摘要", add_json_flag)
    health_parser = actions.add_parser("health", help="运行时插件宿主健康快照（计数 / 错误 / 轮询状态）")
    _add_dir(health_parser)
    _add_remote_options(health_parser)
    add_json_flag(health_parser)
    _add_id_action(actions, "verify", "复核本地落位插件目录完整性（按归档校验和重算摘要）", add_json_flag)
    routes_parser = actions.add_parser(
        "routes", help="只读列出进程内 runtime 路由表（pattern / methods / 鉴权 / 权限点）"
    )
    _add_remote_options(routes_parser)
    add_json_flag(routes_parser)
    metrics_parser = actions.add_parser("metrics", help="输出插件运行指标（Prometheus 文本或 JSON；只读、不写库）")
    metrics_parser.add_argument(
        "--format",
        choices=("prometheus", "json"),
        default="prometheus",
        help="输出格式（默认 prometheus）",
    )
    _add_remote_options(metrics_parser, metrics=True)
    add_json_flag(metrics_parser)
    _add_id_action(actions, "enable", "启用运行时插件（持久化并加载）", add_json_flag)
    _add_id_action(actions, "disable", "禁用运行时插件（持久化并卸载）", add_json_flag)
    _add_id_action(actions, "reload", "热重载运行时插件（保留启用状态）", add_json_flag)
    _add_id_action(actions, "rollback", "回滚运行时插件到上一历史版本（保留启用状态）", add_json_flag)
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
    _add_clear_storage_action(actions, add_json_flag)
    _add_remove_action(actions, add_json_flag)
