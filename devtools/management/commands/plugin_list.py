#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件清单列举（plugin_list）：列出可发现插件及注册状态。

发现口径与内核 ``common.core.plugin_manifest`` 一致：已安装 app 的 ``plugin.json``
优先，其次 ``[project.entry-points."xadmin.plugins"]`` 声明的清单提供方；按清单真实
路径去重，坏清单 / 坏入口点只告警跳过。不依赖数据库。

用法：
    python manage.py plugin_list
    python manage.py plugin_list --json
"""

import json
from collections.abc import Iterable
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand

from common.core.plugin_manifest import (
    PluginManifest,
    PluginManifestError,
    iter_manifest_files,
    load_manifest,
)

TABLE_COLUMNS = ("ID", "名称", "版本", "宿主约束", "APPS", "已注册", "前端扩展", "清单路径")


def _registered_apps() -> set[str]:
    """``settings.XADMIN_APPS`` 里的 app label 集合（兼容带子模块后缀的写法）。"""
    entries = getattr(settings, "XADMIN_APPS", None) or []
    return {str(item).split(".", 1)[0] for item in entries}


def _plugin_row(label: str, path: str, manifest: PluginManifest, registered: set[str]) -> dict[str, Any]:
    apps = list(manifest.apps)
    is_registered = bool(apps) and all(app.split(".", 1)[0] in registered for app in apps)
    return {
        "id": manifest.id,
        "name": manifest.name,
        "version": manifest.version,
        "host": manifest.host,
        "apps": apps,
        "registered": is_registered,
        "frontend_extensions": str(manifest.frontend.get("extensions") or ""),
        "path": path,
        "entry": label,
    }


def _table_cells(row: dict[str, Any]) -> tuple[str, ...]:
    return (
        str(row["id"]),
        str(row["name"]),
        str(row["version"]),
        str(row["host"] or "-"),
        ",".join(row["apps"]) or "-",
        "是" if row["registered"] else "否",
        str(row["frontend_extensions"] or "-"),
        str(row["path"]),
    )


def format_table(rows: Iterable[dict[str, Any]]) -> str:
    """把插件行渲染为对齐的纯文本表格（不含 ANSI 样式）。"""
    lines = [TABLE_COLUMNS, *(_table_cells(row) for row in rows)]
    widths = [max(len(line[index]) for line in lines) for index in range(len(TABLE_COLUMNS))]
    rendered = []
    for line in lines:
        padded = "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(line))
        rendered.append(padded.rstrip())
    return "\n".join(rendered)


class Command(BaseCommand):
    help = "List discoverable plugins (installed apps + xadmin.plugins entry points) and their registration status"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--json",
            action="store_true",
            dest="json_output",
            help="以 JSON 输出插件清单（stdout 只含 JSON，机器可读）",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        self.stderr.write(
            "[deprecated] 请改用 python manage.py xadmin <group> <action>（本命令为兼容别名，后续版本移除）"
        )
        registered = _registered_apps()
        rows: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for label, path in iter_manifest_files():
            try:
                manifest = load_manifest(path)
            except PluginManifestError as exc:
                errors.append({"entry": label, "path": str(path), "error": str(exc)})
                self.stderr.write(f"[plugin_list] 跳过坏清单 {label}（{path}）：{exc}")
                continue
            rows.append(_plugin_row(label, str(path), manifest, registered))
        if options["json_output"]:
            payload = {"count": len(rows), "plugins": rows, "errors": errors}
            self.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))
            return
        if not rows:
            self.stdout.write("未发现插件（可用 python manage.py plugin_create <name> 生成）")
            return
        self.stdout.write(self.style.MIGRATE_HEADING(f"[plugin_list] 发现 {len(rows)} 个插件"))
        self.stdout.write(format_table(rows))
