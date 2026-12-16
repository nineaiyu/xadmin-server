#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一插件 CLI：``xadmin package ...`` 与 ``xadmin module list / show``。

纯只读诊断、清单派生与 v2 脚手架工具，不访问数据库；``--json`` 时 stdout 只输出一个
合法 JSON 文档，诊断与错误走 stderr。用法示例::

    python manage.py xadmin package list --json
    python manage.py xadmin package show identity --json
    python manage.py xadmin package validate path/to/xadmin.json --host 5.1.1 --json
    python manage.py xadmin package adopt devtools --output xadmin.json
    python manage.py xadmin package migrate-plugin examples/plugins/xadmin-demo-plugin --json
    python manage.py xadmin package create my-plugin --with-demo-model --json
    python manage.py xadmin package install path/to/my-plugin --dry-run --json
    python manage.py xadmin package contracts --json
    python manage.py xadmin package seeds --json
    python manage.py xadmin module list --json
    python manage.py xadmin module show analysis --json
"""

from __future__ import annotations

import io
import json
from typing import Any

from django.core.management import call_command
from django.core.management.base import BaseCommand

from common.core.modules import PRESETS
from devtools.services.plugins.request import DEFAULT_HOST
from devtools.services.xadmin_cli.module import run_module_command
from devtools.services.xadmin_cli.package import run_package_command

_SOURCE_CHOICES = ("xadmin.json", "v1-legacy", "legacy-app", "builtin-legacy")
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
        "Unified plugin CLI: xadmin package list|show|validate|adopt|migrate-plugin|create|install|contracts|seeds "
        "(read-only commands do not access the database)"
    )
    requires_system_checks: list[str] = []

    def add_arguments(self, parser: Any) -> None:
        groups = parser.add_subparsers(dest="group", required=True, metavar="<group>")
        package_parser = groups.add_parser(
            "package",
            help="统一包注册表：list / show / validate / adopt / migrate-plugin / create / install / contracts / seeds",
        )
        actions = package_parser.add_subparsers(dest="action", required=True, metavar="<action>")
        self._add_list_parser(actions)
        self._add_show_parser(actions)
        self._add_validate_parser(actions)
        self._add_adopt_parser(actions)
        self._add_migrate_plugin_parser(actions)
        self._add_create_parser(actions)
        self._add_install_parser(actions)
        self._add_contracts_parser(actions)
        self._add_seeds_parser(actions)

        module_parser = groups.add_parser("module", help="功能模块读取面：list / show")
        module_actions = module_parser.add_subparsers(dest="action", required=True, metavar="<action>")
        self._add_module_list_parser(module_actions)
        self._add_module_show_parser(module_actions)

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
            help="按发现来源过滤（xadmin.json / v1-legacy / legacy-app；builtin-legacy 为 legacy-app 别名）",
        )
        parser.add_argument("--all", action="store_true", dest="all_packages", help="包含全部可发现包（默认行为）")

    def _add_show_parser(self, actions: Any) -> None:
        parser = actions.add_parser("show", help="按 package id 展示清单摘要与模块")
        parser.add_argument("package_id", metavar="id", help="package id")
        _add_json_flag(parser)

    def _add_validate_parser(self, actions: Any) -> None:
        parser = actions.add_parser("validate", help="校验单个 xadmin.json 或整个注册表")
        parser.add_argument("path", nargs="?", default=None, help="清单文件 / 包目录 / 分发根（省略则校验注册表）")
        parser.add_argument("--host", default=None, help="覆盖宿主版本（默认 settings.VERSION）")
        _add_json_flag(parser)

    def _add_adopt_parser(self, actions: Any) -> None:
        parser = actions.add_parser("adopt", help="从内置/legacy app 派生 v2 xadmin.json 草案")
        parser.add_argument("app", metavar="app", help="app label / package id")
        parser.add_argument("--output", default=None, help="写入清单文件路径（默认只预览不写盘）")
        parser.add_argument("--force", action="store_true", help="覆盖已存在的输出文件")
        _add_json_flag(parser)

    def _add_migrate_plugin_parser(self, actions: Any) -> None:
        parser = actions.add_parser("migrate-plugin", help="把 v1 plugin.json 转换为 v2 xadmin.json")
        parser.add_argument("path", metavar="path", help="v1 插件根 / 包目录 / plugin.json 文件")
        parser.add_argument("--output", default=None, help="写入 v2 清单文件路径（默认只预览不写盘）")
        parser.add_argument("--force", action="store_true", help="覆盖已存在的输出文件")
        _add_json_flag(parser)

    def _add_create_parser(self, actions: Any) -> None:
        parser = actions.add_parser("create", help="生成 v2 xadmin.json 插件骨架并自检")
        parser.add_argument(
            "name",
            metavar="name",
            help="插件名（my-plugin / my_plugin 皆可）：统一转包 id my_plugin、组件 MyPlugin、前端目录 my-plugin",
        )
        parser.add_argument("--path", default="", help="后端包输出根（默认 <宿主工程>/plugins/<dir>）")
        parser.add_argument(
            "--frontend-root",
            default="",
            help="前端仓根（优先级：本旗标 > XADMIN_CLIENT_DIR 环境变量 > 同级 xadmin-client；缺失降级只生成后端）",
        )
        parser.add_argument("--no-frontend", action="store_true", help="不生成前端扩展页与 locales")
        parser.add_argument(
            "--with-demo-model",
            action="store_true",
            help="生成 PluginNote 示例模型与 CRUD（含 0001_initial 迁移与 5 个标准动作权限点）",
        )
        parser.add_argument(
            "--host",
            default=DEFAULT_HOST,
            help=f"写入 xadmin.json 的宿主版本要求（默认 {DEFAULT_HOST}）",
        )
        parser.add_argument(
            "--force", action="store_true", help="覆盖已存在且非空的目标目录（只覆盖本次生成的同名文件）"
        )
        parser.add_argument("--dry-run", action="store_true", help="只打印文件清单与下一步，不落盘")
        _add_json_flag(parser)

    def _add_install_parser(self, actions: Any) -> None:
        parser = actions.add_parser(
            "install", help="安装插件（委托 plugin_install：校验 → 安装 → 注册 → 迁移 → 种子 → 自检）"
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

    def _add_module_list_parser(self, actions: Any) -> None:
        parser = actions.add_parser("list", help="列出全部模块及当前/预演启用状态")
        _add_json_flag(parser)
        parser.add_argument("--preset", choices=PRESETS, default=None, help="按指定预设预演（不改变实际配置）")
        parser.add_argument("--enable", default=None, help="额外启用的模块 id，逗号分隔（预演）")
        parser.add_argument("--disable", default=None, help="额外停用的模块 id，逗号分隔（预演）")

    def _add_module_show_parser(self, actions: Any) -> None:
        parser = actions.add_parser("show", help="展示单个模块声明与启用状态")
        parser.add_argument("module_id", metavar="id", help="模块 id")
        _add_json_flag(parser)

    def handle(self, *args: Any, **options: Any) -> None:
        group = str(options.get("group") or "")
        action = str(options.get("action") or "")
        if group == "package" and action == "install":
            self._run_package_install(options)
            return
        if group == "module":
            result = run_module_command(action, options)
        else:
            result = run_package_command(action, options)
        if options.get("json_output"):
            self.stdout.write(json.dumps(result.payload, ensure_ascii=False, indent=2))
        else:
            for line in result.lines:
                self.stdout.write(line)
        for line in result.error_lines:
            self.stderr.write(line)
        if result.exit_code:
            raise SystemExit(result.exit_code)

    def _run_package_install(self, options: dict[str, Any]) -> None:
        """委托 plugin_install：参数、stdout/stderr 与退出码原样透传，过滤旧命令弃用提示。"""

        captured_stderr = io.StringIO()
        call_command(
            "plugin_install",
            str(options["target"]),
            stdout=self.stdout,
            stderr=captured_stderr,
            no_install=bool(options.get("no_install")),
            dry_run=bool(options.get("dry_run")),
            skip_migrate=bool(options.get("skip_migrate")),
            skip_seeds=bool(options.get("skip_seeds")),
            no_enable=bool(options.get("no_enable")),
            json_output=bool(options.get("json_output")),
        )
        for line in captured_stderr.getvalue().splitlines():
            if line.startswith("[deprecated] 请改用 python manage.py xadmin"):
                continue
            self.stderr.write(line)
