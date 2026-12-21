#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一插件 CLI：``xadmin package ...``、``xadmin module ...`` 与 ``xadmin distro ...``。

清单派生与 v2 脚手架工具默认只读；``module clear-override`` 与 ``package install``
的写库/写配置步骤仅按动作语义执行。``--json`` 时 stdout 只输出一个合法 JSON 文档，
诊断与错误走 stderr。用法示例::

    python manage.py xadmin package list --json
    python manage.py xadmin package show identity --json
    python manage.py xadmin package settings identity --json
    python manage.py xadmin package validate path/to/xadmin.json --host 6.0.0 --json
    python manage.py xadmin package validate path/to/package --deep --json
    python manage.py xadmin package check --host 6.0.0 --json
    python manage.py xadmin package why identity --json
    python manage.py xadmin package create my-plugin --with-demo-model --json
    python manage.py xadmin package adopt my_app --output /tmp/my_app/xadmin.json --json
    python manage.py xadmin package migrate-plugin path/to/plugin.json --output /tmp/xadmin.json --json
    python manage.py xadmin package install path/to/my-plugin --dry-run --json
    python manage.py xadmin package contracts --json
    python manage.py xadmin package seeds --json
    python manage.py xadmin package build path/to/package --output demo.xadminpkg --json
    python manage.py xadmin package verify demo.xadminpkg --key pubkey.ed25519 --json
    python manage.py xadmin package upgrade path/to/package --dry-run --json
    python manage.py xadmin package remove demo --dry-run --json
    python manage.py xadmin package remove demo --confirm demo --config config.yml --json
    python manage.py xadmin package purge demo --dry-run --json
    python manage.py xadmin package purge demo --backup /tmp/backups --confirm demo --json
    python manage.py xadmin package restore /tmp/backups/demo-20261216T101500Z.json --json
    python manage.py xadmin package grant acme_demo data.read --actor admin --reason 审核通过 --json
    python manage.py xadmin package revoke acme_demo data.read --json
    python manage.py xadmin package grants acme_demo --json
    python manage.py xadmin package profile list --json
    python manage.py xadmin package profile show minimal --json
    python manage.py xadmin package validate path/to/package --strict --json
    python manage.py xadmin module list --json
    python manage.py xadmin module list --config
    python manage.py xadmin module list --preset standard --impact --json
    python manage.py xadmin module show analysis --json
    python manage.py xadmin module enable chat --json
    python manage.py xadmin module disable chat --json
    python manage.py xadmin module clear-override --json
    python manage.py xadmin distro plan --preset core --json
    python manage.py xadmin distro build --output xadmin.lock --preset full --json
    python manage.py xadmin distro verify xadmin.lock --json
    python manage.py xadmin runtime list --dir /tmp/plugins_runtime --json
    python manage.py xadmin runtime status acme_demo --dir /tmp/plugins_runtime --json
    python manage.py xadmin runtime verify acme_demo --dir /tmp/plugins_runtime --json
    python manage.py xadmin runtime enable acme_demo --dir /tmp/plugins_runtime --json
    python manage.py xadmin runtime rollback acme_demo --dir /tmp/plugins_runtime --json
    python manage.py xadmin runtime install /tmp/acme_demo-0.1.0.xadminpkg --enable --json
    python manage.py xadmin runtime upgrade /tmp/acme_demo-0.2.0.xadminpkg --json
    python manage.py xadmin runtime clear-storage acme_demo --dry-run --json
    python manage.py xadmin runtime clear-storage acme_demo --confirm acme_demo --json
    python manage.py xadmin extension list --dir /tmp/extensions --json
    python manage.py xadmin extension verify /tmp/build/acme-demo/1.0.0 --json
    python manage.py xadmin extension install /tmp/build/acme-demo/1.0.0 --dir /tmp/extensions --json
    python manage.py xadmin extension remove acme-demo --dir /tmp/extensions --json
    python manage.py xadmin dev /path/to/plugin --once --json
    python manage.py xadmin dev /path/to/plugin --once
    python manage.py xadmin dev init --dir ./xadmin-dev --json
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from django.core.management.base import BaseCommand

from common.core.modules import PRESETS
from devtools.services.plugins.request import CREATE_TRUST_TABLE
from devtools.services.xadmin_cli.dev import register_dev_parser, run_dev_command
from devtools.services.xadmin_cli.distro import run_distro_command
from devtools.services.xadmin_cli.distro_cli import register_distro_parsers
from devtools.services.xadmin_cli.extension import register_extension_parsers, run_extension_command
from devtools.services.xadmin_cli.module import run_module_command
from devtools.services.xadmin_cli.output import CliResult, emit_cli_result
from devtools.services.xadmin_cli.package import run_package_command
from devtools.services.xadmin_cli.package_install import run_package_install_command
from devtools.services.xadmin_cli.package_profile import add_profile_parser
from devtools.services.xadmin_cli.plugin_cli import register_plugin_parsers, run_plugin_command
from devtools.services.xadmin_cli.runtime_cli import register_runtime_parsers, run_runtime_command

_SOURCE_CHOICES = ("xadmin.json", "entry-point")
_KIND_CHOICES = ("official", "third-party")


def _add_json_flag(parser: Any) -> None:
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="以 JSON 输出（stdout 只含一个合法 JSON 文档）",
    )


class Command(BaseCommand):
    help = (
        "Unified plugin CLI: xadmin package "
        "list|show|validate|check|why|settings|create|adopt|migrate-plugin|install|contracts|seeds|build|verify|"
        "upgrade|remove|purge|restore|grant|revoke|grants|profile, "
        "xadmin module list|show|enable|disable|clear-override, xadmin distro plan|build|verify|export|inspect, "
        "xadmin runtime list|status|health|verify|routes|metrics|enable|disable|reload|rollback|install|upgrade|clear-storage, "
        "xadmin extension list|verify|install|remove|pack|publish, "
        "xadmin plugin install|list|remove, "
        "xadmin dev <plugin_dir>|init|up|clean"
    )
    requires_system_checks: list[str] = []

    def add_arguments(self, parser: Any) -> None:
        groups = parser.add_subparsers(dest="group", required=True, metavar="<group>")
        package_parser = groups.add_parser(
            "package",
            help=(
                "统一包注册表：list / show / validate / check / why / settings / create / adopt / migrate-plugin / "
                "install / contracts / seeds / build / verify / upgrade / remove / purge / restore / grant / revoke / "
                "grants / profile"
            ),
        )
        actions = package_parser.add_subparsers(dest="action", required=True, metavar="<action>")
        self._add_list_parser(actions)
        self._add_show_parser(actions)
        self._add_validate_parser(actions)
        self._add_check_parser(actions)
        self._add_why_parser(actions)
        self._add_settings_parser(actions)
        self._add_create_parser(actions)
        self._add_adopt_parser(actions)
        self._add_migrate_plugin_parser(actions)
        self._add_install_parser(actions)
        self._add_contracts_parser(actions)
        self._add_seeds_parser(actions)
        self._add_build_parser(actions)
        self._add_verify_parser(actions)
        self._add_upgrade_parser(actions)
        self._add_remove_parser(actions)
        self._add_purge_parser(actions)
        self._add_restore_parser(actions)
        self._add_grant_parser(actions)
        self._add_revoke_parser(actions)
        self._add_grants_parser(actions)
        add_profile_parser(actions, _add_json_flag)
        self._add_inprocess_opt_in_parsers(actions)

        module_parser = groups.add_parser("module", help="功能模块：list / show / enable / disable / clear-override")
        module_actions = module_parser.add_subparsers(dest="action", required=True, metavar="<action>")
        self._add_module_list_parser(module_actions)
        self._add_module_show_parser(module_actions)
        self._add_module_toggle_parser(module_actions, "enable", "启用模块（写入后台覆盖行，重启后生效）")
        self._add_module_toggle_parser(module_actions, "disable", "停用模块（写入后台覆盖行，重启后生效）")
        self._add_module_clear_override_parser(module_actions)

        register_distro_parsers(groups, _add_json_flag)
        register_runtime_parsers(groups, _add_json_flag)
        register_extension_parsers(groups, _add_json_flag)
        register_plugin_parsers(groups, _add_json_flag)
        register_dev_parser(groups, _add_json_flag)

    def _add_list_parser(self, actions: Any) -> None:
        parser = actions.add_parser("list", help="列出可发现包并校验注册表")
        _add_json_flag(parser)
        parser.add_argument(
            "--kind", choices=_KIND_CHOICES, default=None, help="按包类型过滤（official / third-party）"
        )
        parser.add_argument(
            "--source",
            choices=_SOURCE_CHOICES,
            default=None,
            help="按发现来源过滤：xadmin.json（清单发现）/ entry-point（xadmin.packages 入口点）",
        )

    def _add_show_parser(self, actions: Any) -> None:
        parser = actions.add_parser("show", help="按 package id 展示清单摘要与模块")
        parser.add_argument("package_id", metavar="id", help="package id")
        _add_json_flag(parser)

    def _add_validate_parser(self, actions: Any) -> None:
        parser = actions.add_parser("validate", help="校验单个 xadmin.json 或整个注册表")
        parser.add_argument("path", nargs="?", default=None, help="清单文件 / 包目录 / 分发根（省略则校验注册表）")
        parser.add_argument("--host", default=None, help="覆盖宿主版本（默认 settings.VERSION）")
        parser.add_argument(
            "--deep",
            action="store_true",
            help="对单包路径追加深度校验：导入边界 / 种子权限点对账 / 前端贡献与词条",
        )
        parser.add_argument(
            "--strict",
            action="store_true",
            help="深度校验含函数内延迟导入与更严格检查",
        )
        _add_json_flag(parser)

    def _add_check_parser(self, actions: Any) -> None:
        parser = actions.add_parser("check", help="按目标宿主版本检查已发现/已安装包的兼容性")
        parser.add_argument("--host", default=None, help="目标宿主版本（默认 settings.VERSION）")
        _add_json_flag(parser)

    def _add_why_parser(self, actions: Any) -> None:
        parser = actions.add_parser("why", help="按包/app/模块/权限/路由/契约反查归属包")
        parser.add_argument(
            "name", metavar="name", help="package id / app label / module id / 权限名 / 路由片段 / 契约名"
        )
        _add_json_flag(parser)

    def _add_settings_parser(self, actions: Any) -> None:
        parser = actions.add_parser("settings", help="按配置 Schema 展示包配置项与键命名映射诊断（只读）")
        parser.add_argument("package_id", nargs="?", default=None, metavar="id", help="package id（省略则列出全部包）")
        _add_json_flag(parser)

    def _add_create_parser(self, actions: Any) -> None:
        parser = actions.add_parser(
            "create",
            help="生成 v2 xadmin.json 插件骨架并自检",
            epilog=CREATE_TRUST_TABLE,
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        parser.add_argument("name", metavar="name", help="插件名（my-plugin / my_plugin 归一为 id / 组件 / 前端目录）")
        parser.add_argument("--path", default="", help="后端包输出根（默认 <宿主工程>/plugins/<dir>）")
        parser.add_argument(
            "--frontend-root",
            default="",
            help="前端仓根（优先级：本旗标 > XADMIN_CLIENT_DIR 环境变量 > 同级 xadmin-client；缺失降级只生成后端）",
        )
        parser.add_argument("--no-frontend", action="store_true", help="不生成前端扩展页与 locales")
        parser.add_argument(
            "--template",
            choices=("fullstack", "fullstack-runtime", "backend", "adapter", "widget"),
            default=None,
            help=(
                "骨架模板：fullstack（宿主源码 Django app + 宿主前端扩展页 + plugin.py）/ "
                "fullstack-runtime（独立前端源码 + 运行时后端插件，不依赖宿主前端仓）/ "
                "backend（仅后端 + plugin.py 运行时入口）/ adapter（宿主源码适配器 + adapter.py 示例）/ "
                "widget（前端 defineExtension 扩展，需前端仓根）；省略=宿主源码 Django app 默认形态"
            ),
        )
        parser.add_argument(
            "--with-demo-model",
            action="store_true",
            help="生成 PluginNote 示例模型与 CRUD（含 0001_initial 迁移与 5 个标准动作权限点）",
        )
        parser.add_argument(
            "--trusted-inprocess",
            action="store_true",
            dest="trusted_inprocess",
            help=(
                "生成 inprocess 契约模板（默认 subprocess；仅声明，严格模式下第三方 inprocess 仍需管理员 "
                "`xadmin package inprocess-opt-in <id>` 授权；等价环境变量 XADMIN_PACKAGE_TRUSTED_INPROCESS=1）"
            ),
        )
        parser.add_argument("--host", default="", help="宿主版本要求（默认按当前宿主推导为 >=主.次,<下一主版本）")
        parser.add_argument(
            "--force", action="store_true", help="覆盖已存在且非空的目标目录（只覆盖本次生成的同名文件）"
        )
        parser.add_argument("--dry-run", action="store_true", help="只打印文件清单与下一步，不落盘")
        _add_json_flag(parser)

    def _add_adopt_parser(self, actions: Any) -> None:
        parser = actions.add_parser("adopt", help="从 Django app 目录派生 v2 xadmin.json 草案（默认仅预览）")
        parser.add_argument("target", metavar="target", help="Django app label 或含 apps.py/models.py 的 app 目录")
        parser.add_argument("--output", default="", help="输出 xadmin.json 路径（省略仅预览不写盘）")
        parser.add_argument("--force", action="store_true", help="允许覆盖已有输出文件 / 已存在 xadmin.json 的目录")
        parser.add_argument("--id", dest="package_id", default="", help="包 id（默认由 app label/目录名归一）")
        parser.add_argument("--name", default="", help="包名称（默认取 AppConfig.verbose_name 或 id）")
        parser.add_argument("--version", default="", help="包版本（默认 1.0.0）")
        _add_json_flag(parser)

    def _add_migrate_plugin_parser(self, actions: Any) -> None:
        parser = actions.add_parser("migrate-plugin", help="把 v1 plugin.json 迁移为 v2 xadmin.json 草案")
        parser.add_argument("path", metavar="path", help="v1 清单文件路径 / 含 plugin.json 的目录")
        parser.add_argument("--output", default="", help="输出 xadmin.json 路径（省略仅预览不写盘）")
        parser.add_argument("--force", action="store_true", help="允许覆盖已存在的输出文件")
        _add_json_flag(parser)

    def _add_install_parser(self, actions: Any) -> None:
        parser = actions.add_parser(
            "install", help="安装插件（校验 → 安装 → 注册 → 迁移 → 种子 → 自检；首次安装自动续跑或 pending-restart）"
        )
        parser.add_argument("target", help="插件根目录 / 包目录 / 清单文件 / 已安装的 app label")
        parser.add_argument("--no-install", action="store_true", help="跳过可编辑安装（包已装好时）")
        parser.add_argument("--dry-run", action="store_true", help="只打印计划：不写 config / 不装包 / 不迁移 / 不写库")
        parser.add_argument("--skip-migrate", action="store_true", help="跳过 migrate <app>")
        parser.add_argument("--skip-seeds", action="store_true", help="跳过 load_init_json 与权限点缺口扫描")
        parser.add_argument("--no-enable", action="store_true", help="不改 config.yml 的 XADMIN_APPS（只装包）")
        _add_json_flag(parser)

    def _add_contracts_parser(self, actions: Any) -> None:
        parser = actions.add_parser("contracts", help="解析契约提供方/需求并做版本协商（只读）")
        _add_json_flag(parser)

    def _add_seeds_parser(self, actions: Any) -> None:
        parser = actions.add_parser("seeds", help="对账包清单的 seeds 声明与实际种子清单（只读）")
        _add_json_flag(parser)

    def _add_build_parser(self, actions: Any) -> None:
        parser = actions.add_parser("build", help="构建确定性 .xadminpkg 离线包（可选 Ed25519 签名）")
        parser.add_argument("package_dir", help="含 xadmin.json 的包目录 / 清单文件 / 分发根")
        parser.add_argument("--output", required=True, help="输出的 .xadminpkg 归档路径")
        parser.add_argument("--force", action="store_true", help="覆盖已存在的输出文件")
        parser.add_argument(
            "--sign-key", default=None, dest="sign_key", help="Ed25519 私钥文件（32 字节 raw 或 PEM PKCS8）"
        )
        parser.add_argument(
            "--key-id",
            default=None,
            dest="key_id",
            help="签名 keyId（默认取 --sign-key 文件名去后缀，如 release-2026.priv → release-2026）",
        )
        parser.add_argument(
            "--frontend-dir",
            default=None,
            dest="frontend_dir",
            help="前端 runtime 扩展构建产物目录（含 xadmin.extension.json），打入归档 frontend/ 并随归档安装",
        )
        parser.add_argument(
            "--audit",
            action="store_true",
            default=None,
            help="构建时运行依赖漏洞扫描（pip-audit / npm audit；等价环境变量 XADMIN_PACKAGE_AUDIT=1）",
        )
        _add_json_flag(parser)

    def _add_verify_parser(self, actions: Any) -> None:
        parser = actions.add_parser("verify", help="校验 .xadminpkg 归档完整性与可选 Ed25519 签名")
        parser.add_argument("file", metavar="file", help=".xadminpkg 归档路径")
        parser.add_argument("--key", default=None, help="Ed25519 公钥文件（32 字节 raw 或 PEM SubjectPublicKeyInfo）")
        parser.add_argument(
            "--trusted-keys",
            default=None,
            dest="trusted_keys",
            help="可信公钥目录（*.pub，默认 <BASE_DIR>/extensions/trusted_keys）",
        )
        parser.add_argument(
            "--host-version",
            default=None,
            dest="host_version",
            help="目标宿主版本（默认当前宿主；用于校验被验包 host / sdk.backend 兼容区间）",
        )
        _add_json_flag(parser)

    def _add_upgrade_parser(self, actions: Any) -> None:
        parser = actions.add_parser("upgrade", help="升级已安装包：校验清单/依赖并计划或执行 migrate 与种子")
        parser.add_argument("target", help="包目录 / xadmin.json 路径")
        parser.add_argument("--dry-run", action="store_true", help="只输出升级计划：不执行命令、不写库、不写盘")
        parser.add_argument("--skip-migrate", action="store_true", help="跳过 migrate <apps>")
        parser.add_argument("--skip-seeds", action="store_true", help="跳过 load_init_json 种子装载")
        parser.add_argument(
            "--allow-downgrade",
            action="store_true",
            dest="allow_downgrade",
            help="显式允许降级到更低版本（默认拒绝降级，返回 XADM-PKG-426）",
        )
        _add_json_flag(parser)

    def _add_remove_parser(self, actions: Any) -> None:
        parser = actions.add_parser(
            "remove", help="卸载已安装包：从 XADMIN_APPS 移除并保留数据（非 dry-run 需 --confirm <package_id>）"
        )
        parser.add_argument("package_id", metavar="package_id", help="package id 或 app label")
        parser.add_argument("--dry-run", action="store_true", help="只输出计划：不改配置")
        parser.add_argument("--confirm", default=None, help="危险操作确认：必须与 package id 完全一致")
        parser.add_argument("--config", default=None, help="配置文件路径（默认 config.yml / config.yaml 发现规则）")
        _add_json_flag(parser)

    def _add_purge_parser(self, actions: Any) -> None:
        parser = actions.add_parser(
            "purge",
            help="备份并删除包所属 app 的模型数据（非 dry-run 需 --backup 目录与 --confirm <package_id>）",
        )
        parser.add_argument("package_id", metavar="package_id", help="package id 或 app label")
        parser.add_argument("--dry-run", action="store_true", help="只输出计划：只读统计模型行数，不写盘不删除")
        parser.add_argument("--backup", default=None, help="备份输出目录（不存在时创建）")
        parser.add_argument("--confirm", default=None, help="危险操作确认：必须与 package id 完全一致")
        _add_json_flag(parser)

    def _add_restore_parser(self, actions: Any) -> None:
        parser = actions.add_parser("restore", help="从 purge 备份 fixture 事务化恢复数据")
        parser.add_argument("backup_file", metavar="backup_file", help="purge 生成的 fixture JSON 文件路径")
        _add_json_flag(parser)

    def _add_grant_parser(self, actions: Any) -> None:
        parser = actions.add_parser("grant", help="为托管包授予显式权限（拒绝通配 *）")
        parser.add_argument("package_id", metavar="package_id", help="package id")
        parser.add_argument("permissions", nargs="+", metavar="permission", help="权限名（如 data.read）")
        parser.add_argument("--actor", default="", help="授权操作者")
        parser.add_argument("--reason", default="", help="授权原因")
        _add_json_flag(parser)

    def _add_revoke_parser(self, actions: Any) -> None:
        parser = actions.add_parser("revoke", help="撤销托管包的显式权限")
        parser.add_argument("package_id", metavar="package_id", help="package id")
        parser.add_argument("permissions", nargs="+", metavar="permission", help="权限名")
        _add_json_flag(parser)

    def _add_grants_parser(self, actions: Any) -> None:
        parser = actions.add_parser("grants", help="列出托管包的显式授权记录（只读）")
        parser.add_argument("package_id", metavar="package_id", help="package id")
        _add_json_flag(parser)

    def _add_inprocess_opt_in_parsers(self, actions: Any) -> None:
        parser = actions.add_parser(
            "inprocess-opt-in", help="管理员逐包授权第三方插件在宿主进程内执行（写授权/审计事件）"
        )
        parser.add_argument("package_id", metavar="package_id", help="package id")
        parser.add_argument("--actor", default="", help="授权操作者")
        parser.add_argument("--reason", default="", help="授权原因")
        _add_json_flag(parser)
        parser = actions.add_parser("inprocess-opt-out", help="撤销第三方插件的 inprocess 管理员授权")
        parser.add_argument("package_id", metavar="package_id", help="package id")
        parser.add_argument("--actor", default="", help="操作者")
        parser.add_argument("--reason", default="", help="原因")
        _add_json_flag(parser)
        parser = actions.add_parser("inprocess-opt-ins", help="列出 inprocess 管理员授权与审计事件（只读）")
        parser.add_argument("package_id", nargs="?", default="", metavar="package_id", help="package id（省略列全部）")
        _add_json_flag(parser)

    def _add_module_list_parser(self, actions: Any) -> None:
        parser = actions.add_parser("list", help="列出全部模块及当前/预演启用状态")
        _add_json_flag(parser)
        parser.add_argument("--preset", choices=PRESETS, default=None, help="按指定预设预演（不改变实际配置）")
        parser.add_argument("--enable", default=None, help="额外启用的模块 id，逗号分隔（预演）")
        parser.add_argument("--disable", default=None, help="额外停用的模块 id，逗号分隔（预演）")
        parser.add_argument("--config", action="store_true", help="只输出可粘贴到 config.yml 的配置片段")
        parser.add_argument(
            "--impact", action="store_true", help="展示该组合在当前库上的影响面（只读：隐藏的页面/权限点、受影响角色）"
        )

    def _add_module_show_parser(self, actions: Any) -> None:
        parser = actions.add_parser("show", help="展示单个模块声明与启用状态")
        parser.add_argument("module_id", metavar="id", help="模块 id")
        _add_json_flag(parser)

    def _add_module_toggle_parser(self, actions: Any, name: str, help_text: str) -> None:
        parser = actions.add_parser(name, help=help_text)
        parser.add_argument("module_ids", nargs="+", metavar="id", help="模块 id（可多个）")
        _add_json_flag(parser)

    def _add_module_clear_override_parser(self, actions: Any) -> None:
        parser = actions.add_parser(
            "clear-override",
            help="删除管理页写入的后台覆盖行（覆盖引用已移除模块导致解析失败时的恢复通道）",
        )
        _add_json_flag(parser)

    def handle(self, *args: Any, **options: Any) -> None:
        group = str(options.get("group") or "")
        action = str(options.get("action") or "")
        if group == "package" and action == "install":
            self._run_package_install(options)
            return
        if group == "dev":
            exit_code = run_dev_command(options, stdout=self.stdout, stderr=self.stderr)
            if exit_code:
                raise SystemExit(exit_code)
            return
        result = self._dispatch(group, action, options)
        emit_cli_result(result, self.stdout, self.stderr, json_output=bool(options.get("json_output")))

    def _dispatch(self, group: str, action: str, options: dict[str, Any]) -> CliResult:
        if group == "package" and action in {"adopt", "migrate-plugin"}:
            from devtools.services.xadmin_cli.package_adopt import run_adopt
            from devtools.services.xadmin_cli.package_migrate_cli import run_migrate_plugin

            return run_adopt(options) if action == "adopt" else run_migrate_plugin(options)
        if group == "package" and action in {
            "grant",
            "revoke",
            "grants",
            "inprocess-opt-in",
            "inprocess-opt-out",
            "inprocess-opt-ins",
        }:
            from devtools.services.xadmin_cli import package_grants, package_inprocess_opt_in

            runners: dict[str, Callable[[dict[str, Any]], CliResult]] = {
                "grant": package_grants.run_grant,
                "revoke": package_grants.run_revoke,
                "grants": package_grants.run_grants,
                "inprocess-opt-in": package_inprocess_opt_in.run_inprocess_opt_in,
                "inprocess-opt-out": package_inprocess_opt_in.run_inprocess_opt_out,
                "inprocess-opt-ins": package_inprocess_opt_in.run_inprocess_opt_ins,
            }
            return runners[action](options)
        if group == "module":
            return run_module_command(action, options)
        if group == "distro":
            return run_distro_command(action, options)
        if group == "runtime":
            return run_runtime_command(action, options)
        if group == "extension":
            return run_extension_command(action, options)
        if group == "plugin":
            return run_plugin_command(action, options)
        return run_package_command(action, options)

    def _run_package_install(self, options: dict[str, Any]) -> None:
        exit_code = run_package_install_command(options, stdout=self.stdout, stderr=self.stderr, style=self.style)
        if exit_code:
            raise SystemExit(exit_code)
