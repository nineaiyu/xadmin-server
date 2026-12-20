#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一包 CLI 的人类可读表格 / 详情渲染（``package.py`` 按行数门禁拆分）。"""

from __future__ import annotations

import json
from typing import Any

from .output import format_table


def registered_label(value: bool | None) -> str:
    """注册态三态展示：None 表示无 ``backend.apps``（不适用）。"""

    if value is None:
        return "不适用"
    return "是" if value else "否"


def package_table(packages: list[dict[str, Any]]) -> str:
    columns = ("ID", "名称", "版本", "类型", "来源", "APPS", "模块数", "已注册")
    rows = [
        (
            str(item["id"]),
            str(item["name"]),
            str(item["version"]),
            str(item["kind"]),
            str(item["source"]),
            ",".join(str(app) for app in item["apps"]) or "-",
            str(len(item["modules"])),
            registered_label(item["registered"]),
        )
        for item in packages
    ]
    return format_table(columns, rows)


def show_lines(dto: dict[str, Any], schema_summary: dict[str, Any] | None = None) -> list[str]:
    sdk = dto["sdk"]
    lines = [
        f"[xadmin package show] {dto['id']}",
        f"名称：{dto['name']}",
        f"版本：{dto['version']}",
        f"类型：{dto['kind']}",
        f"来源：{dto['source']}",
        f"入口：{dto['entry'] or '-'}",
        f"清单：{dto['manifest_path'] or '-'}",
        f"宿主约束：{dto['host'] or '-'}",
        f"SDK：backend={sdk['backend'] or '-'}，frontend={sdk['frontend'] or '-'}",
        f"前端：{dto['frontend']['package'] or '-'}（{dto['frontend']['mode']}）",
        f"运行时能力：{','.join(str(cap) for cap in dto['runtime']['capabilities']) or '-'}",
        f"需重启：{'是' if dto['runtime']['requiresRestart'] else '否'}",
        f"APPS：{','.join(str(app) for app in dto['apps']) or '-'}",
        f"已注册：{registered_label(dto['registered'])}",
    ]
    if schema_summary is not None:
        path = schema_summary.get("path") or "-"
        if "error" in schema_summary:
            lines.append(f"配置Schema：{path}（校验失败：{schema_summary['error']['code']}）")
        else:
            lines.append(f"配置Schema：{path}（{schema_summary.get('count', 0)} 项）")
    if dto["description"]:
        lines.append(f"描述：{dto['description']}")
    if dto["authors"]:
        lines.append(f"作者：{'、'.join(str(author) for author in dto['authors'])}")
    if dto["license"]:
        lines.append(f"许可证：{dto['license']}")
    if dto["homepage"]:
        lines.append(f"主页：{dto['homepage']}")
    if dto["repository"]:
        lines.append(f"仓库：{dto['repository']}")
    if dto["tags"]:
        lines.append(f"标签：{'、'.join(str(tag) for tag in dto['tags'])}")
    if dto["icon"]:
        lines.append(f"图标：{dto['icon']}")
    modules = dto["modules"]
    if not modules:
        lines.append("模块：（无）")
        return lines
    rows = [
        (
            str(module["id"]),
            str(module["name"]),
            str(module["level"]),
            ",".join(str(dep) for dep in module["depends"]) or "-",
            str(module["owner"] or "-"),
        )
        for module in modules
    ]
    lines.append(format_table(("模块ID", "名称", "等级", "依赖", "归属"), rows))
    return lines


def settings_table(entries: list[dict[str, Any]]) -> str:
    columns = ("KEY", "类型", "默认值", "密钥", "需重启", "模块", "存储键")
    rows = []
    for entry in entries:
        default = json.dumps(entry["default"], ensure_ascii=False) if "default" in entry else "-"
        if len(default) > 40:
            default = default[:37] + "..."
        rows.append(
            (
                str(entry["key"]),
                str(entry["type"]),
                default,
                "是" if entry.get("secret") else "否",
                "是" if entry.get("requiresRestart") else "否",
                str(entry.get("module") or "-"),
                str(entry.get("configKey") or entry["key"]),
            )
        )
    return format_table(columns, rows)
