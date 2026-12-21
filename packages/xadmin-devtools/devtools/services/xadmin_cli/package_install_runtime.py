#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin package install`` 运行时辅助：可编辑安装命令、执行与无迁移 App 检测。"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path


def install_command(root: Path) -> list[str]:
    """可编辑安装命令（uv 优先；无 uv 退回当前解释器的 pip）。"""

    uv = shutil.which("uv")
    if uv:
        return [uv, "pip", "install", "-e", str(root)]
    return [sys.executable, "-m", "pip", "install", "-e", str(root)]


def run_install(cmd: list[str]) -> tuple[int, str]:
    """执行安装命令，返回 (退出码, 合并输出)。"""

    result = subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=None)
    return result.returncode, f"{result.stdout}\n{result.stderr}"


def app_has_no_migrations(app: str) -> bool:
    """已知 app 的 migrations 目录不存在/无迁移文件时返回 True；无法判定返回 False。"""

    label = str(app).split(".", 1)[0]
    try:
        from django.apps import apps as django_apps

        config = django_apps.get_app_config(label)
    except LookupError:
        return False
    migrations_dir = Path(config.path) / "migrations"
    if not migrations_dir.is_dir():
        return True
    return not any(
        item.is_file() and item.suffix == ".py" and item.name != "__init__.py" for item in migrations_dir.iterdir()
    )
