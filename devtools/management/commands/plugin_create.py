#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件脚手架命令入口：一条命令生成可运行插件骨架。

产物形态对齐活样本 ``examples/plugins/xadmin-demo-plugin``（后端包）与
``xadmin-client/src/extensions/demo-plugin``（前端页）；命名归一、模板与落盘都在
``devtools/services/plugins/``（本模块只做参数解析与输出）。

用法与参数见 `python manage.py plugin_create --help`。
"""

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from devtools.services.plugins.scaffold import (
    DEFAULT_HOST,
    ScaffoldError,
    ScaffoldRequest,
    build_artifacts,
    default_package_root,
    next_steps_lines,
    occupied_targets,
    parse_names,
    plan_lines,
    resolve_frontend_root,
    write_artifacts,
)


class Command(BaseCommand):
    help = "Scaffold a runnable xadmin plugin (plugin.json entry point + seeds + optional frontend page)"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "name",
            help="插件名（my-plugin / my_plugin 皆可）：统一转包名 my_plugin、组件 MyPlugin、前端目录 my-plugin",
        )
        parser.add_argument("--path", default="", help="后端插件包输出根（默认 <宿主工程>/plugins/<插件 id>）")
        parser.add_argument(
            "--frontend-root",
            default="",
            help="前端仓库根（优先级：本旗标 > XADMIN_CLIENT_DIR 环境变量 > 同级 xadmin-client）",
        )
        parser.add_argument("--no-frontend", action="store_true", help="只生成后端包（不写前端扩展页）")
        parser.add_argument(
            "--with-demo-model",
            action="store_true",
            help="生成 PluginNote 示例模型与 CRUD（含 0001_initial 迁移与 5 个标准动作权限点）",
        )
        parser.add_argument("--force", action="store_true", help="覆盖已存在的目标目录（只覆盖本次生成的同名文件）")
        parser.add_argument("--dry-run", action="store_true", help="只打印文件清单与下一步，不落盘")
        parser.add_argument(
            "--host",
            default=DEFAULT_HOST,
            help=f"宿主版本要求（plugin.json 的 host，默认 {DEFAULT_HOST}）",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        self.stderr.write(
            "[deprecated] 请改用 python manage.py xadmin <group> <action>（本命令为兼容别名，后续版本移除）"
        )
        request = self._build_request(options)
        artifacts = build_artifacts(request)
        if options["dry_run"]:
            self._write(plan_lines(request, artifacts))
            self._write(next_steps_lines(request))
            return
        occupied = occupied_targets(request)
        if occupied and not options["force"]:
            joined = "、".join(str(path) for path in occupied)
            raise CommandError(f"目标目录已存在且非空：{joined}（确认覆盖请加 --force）")
        written = write_artifacts(artifacts)
        self._write(plan_lines(request, artifacts))
        self.stdout.write(f"已写入 {len(written)} 个文件。")
        self._write(next_steps_lines(request))

    def _build_request(self, options: dict[str, Any]) -> ScaffoldRequest:
        """参数 → 请求对象（命名非法转 CommandError；缺前端仓根降级为只生成后端）。"""

        try:
            names = parse_names(options["name"])
        except ScaffoldError as exc:
            raise CommandError(str(exc)) from exc
        package_root = Path(options["path"]).expanduser().resolve() if options["path"] else default_package_root(names)
        frontend_root = None if options["no_frontend"] else resolve_frontend_root(options["frontend_root"])
        if not options["no_frontend"] and frontend_root is None:
            self.stdout.write(
                self.style.WARNING(
                    "未找到前端仓库根（--frontend-root / XADMIN_CLIENT_DIR / 同级 xadmin-client），本次只生成后端包"
                )
            )
        return ScaffoldRequest(
            names=names,
            package_root=package_root,
            frontend_root=frontend_root,
            host=options["host"],
            with_frontend=frontend_root is not None,
            with_demo_model=options["with_demo_model"],
        )

    def _write(self, lines: list[str]) -> None:
        for line in lines:
            self.stdout.write(line)
