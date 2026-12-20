#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin package install`` 收尾提示：uv sync 语义与模块级别（PM-46 / PM-28）。"""

from __future__ import annotations

import os
import re
from typing import Any

from common.core.modules import CORE, OPTIONAL, STANDARD

UV_SYNC_NOTICE = (
    "提示：可编辑安装的插件不在 uv.lock 内；标准 `uv sync` 会卸载它（config.yml 的 XADMIN_APPS 仍保留）。"
    "后续同步依赖请用 `uv sync --all-groups --inexact`（或 `uv sync --inexact`）保留插件。"
)
#: 重启提示覆盖环境变量（部署形态各异：源码栈 / docker / k8s 容器名以部署为准）
RESTART_HINT_ENV = "XADMIN_PLUGIN_RESTART_HINT"
DEFAULT_RESTART_HINT = (
    "重启 web / celery worker / celery beat 进程（源码栈按启动方式重启；"
    "容器栈容器名以部署为准；可用环境变量 XADMIN_PLUGIN_RESTART_HINT 覆盖本提示）"
)
_PROBLEM_CODE_RE = re.compile(r"XADM-PKG-\d+")


def restart_hint() -> str:
    """按部署泛化的重启提示（环境变量 ``XADMIN_PLUGIN_RESTART_HINT`` 可覆盖）。"""

    return os.environ.get(RESTART_HINT_ENV, "").strip() or DEFAULT_RESTART_HINT


class PlainStyle:
    """未传入 Django ``BaseCommand.style`` 时的无着色替代。"""

    def __getattr__(self, name: str) -> Any:
        return lambda text: text


def style_or_plain(style: Any) -> Any:
    """返回可用 style 对象（缺失时回落无着色 :class:`PlainStyle`）。"""

    return style if style is not None else PlainStyle()


def install_error_payload(
    message: str,
    *,
    steps: list[dict[str, str]] | None = None,
    pending_restart: bool = False,
    pending_apps: list[str] | None = None,
    modules_notice: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """``install --json`` 失败载荷：保留 ``ok:false`` + ``error`` / ``problems`` 与步骤摘要。"""

    match = _PROBLEM_CODE_RE.search(message)
    code = match.group(0) if match else "XADM-PKG-001"
    return {
        "ok": False,
        "error": message,
        "problems": [{"code": code, "message": message}],
        "steps": list(steps or []),
        "pending_restart": pending_restart,
        "pending_apps": list(pending_apps or []),
        "modules_notice": modules_notice,
        "disabled_modules": [item["id"] for item in (modules_notice or {}).get("disabled", [])],
    }


def _preset_disabled(preset: str, level: str) -> bool:
    if preset == "core":
        return level != CORE
    if preset == "standard":
        return level not in (CORE, STANDARD)
    return False


def _deployment_baseline() -> tuple[str, set[str], set[str]]:
    from django.core.exceptions import ImproperlyConfigured

    from common.core.modules import deployment_config

    try:
        preset, enable, disable = deployment_config()
    except ImproperlyConfigured:
        return "full", set(), set()
    return str(preset), set(map(str, enable)), set(map(str, disable))


def module_notice(manifest: Any) -> dict[str, Any] | None:
    """当前预设下默认关闭的插件模块提示（全部模块关闭时一并标记）。"""

    declarations = tuple(getattr(manifest, "modules", ()) or ())
    if not declarations:
        return None
    preset, explicit_enable, explicit_disable = _deployment_baseline()
    disabled: list[dict[str, str]] = []
    for declaration in declarations:
        module_id = str(declaration.id)
        level = str(declaration.level or OPTIONAL)
        if module_id in explicit_enable:
            continue
        if module_id in explicit_disable or _preset_disabled(preset, level):
            disabled.append({"id": module_id, "level": level})
    if not disabled:
        return None
    ids = " ".join(item["id"] for item in disabled)
    return {
        "preset": preset,
        "disabled": disabled,
        "all_disabled": len(disabled) == len(declarations),
        "enable_command": f"python manage.py xadmin module enable {ids}",
    }


def notice_lines(notice: dict[str, Any] | None) -> list[str]:
    """把模块提示渲染为人类可读行（安装收尾输出）。"""

    if not notice:
        return []
    items = "、".join(f"{item['id']}（{item['level']}）" for item in notice["disabled"])
    lines = [
        f"模块提示：{items} 在预设 {notice['preset']} 下默认关闭（未启用时菜单 / 路由不生效）。",
        f"  开启：{notice['enable_command']}，然后重启进程生效。",
    ]
    if notice["all_disabled"]:
        lines.append("  该插件全部模块在当前预设下未启用，安装完成后仍需开启模块。")
    return lines
