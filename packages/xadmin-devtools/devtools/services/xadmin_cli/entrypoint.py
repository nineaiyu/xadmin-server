#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin`` 统一 CLI 独立入口（console script）。

等价于 ``python manage.py xadmin ...``（同一 ``xadmin`` 管理命令类与参数解析），
供已安装环境直接调用 ``xadmin package ...`` / ``xadmin module ...`` /
``xadmin distro ...``：

1. 设置生效的 ``DJANGO_SETTINGS_MODULE``：
   - 已显式设置同名环境变量时原样使用（加载失败照常 fail-fast，不静默回退）；
   - 未显式设置且当前目录可发现宿主 ``server`` 包时，用默认 ``server.settings``；
   - 未显式设置且无法发现宿主时，回退 ``xadmin_cli.minimal_settings``（零宿主运行文件类命令）；
2. ``django.setup()``（设置不可加载时 fail-fast，诊断写 stderr 并返回非零退出码）；
3. 经 Django ``execute_from_command_line`` 转发到 ``xadmin`` 命令——stdout 在
   ``--json`` 时只输出单个合法 JSON，诊断走 stderr，退出码与管理命令完全一致。

本模块 import 期只依赖标准库，失败信息不依赖 Django 已完成装配。
"""

from __future__ import annotations

import importlib.util
import os
import sys
from collections.abc import Sequence

DEFAULT_SETTINGS_MODULE = "server.settings"
MINIMAL_SETTINGS_MODULE = "xadmin_cli.minimal_settings"
HOST_PACKAGE_NAME = "server"
SETTINGS_ENV_VAR = "DJANGO_SETTINGS_MODULE"
PROCESS_ROLE_ENV = "XADMIN_PROCESS_ROLE"
CLI_PROCESS_ROLE = "cli"
COMMAND_NAME = "xadmin"
PROG_NAME = "xadmin"


def _host_package_available() -> bool:
    """当前 ``sys.path``（已含 cwd）上是否存在宿主 ``server`` 包。"""
    try:
        return importlib.util.find_spec(HOST_PACKAGE_NAME) is not None
    except (ImportError, ValueError):
        return False


def _configure_settings_module() -> str:
    """解析并写入生效设置模块：显式环境变量 > 可发现宿主 > 最小设置。"""
    _ensure_working_dir_on_path()
    explicit = os.environ.get(SETTINGS_ENV_VAR, "").strip()
    if explicit:
        return explicit
    settings_module = DEFAULT_SETTINGS_MODULE if _host_package_available() else MINIMAL_SETTINGS_MODULE
    os.environ[SETTINGS_ENV_VAR] = settings_module
    return settings_module


def _ensure_working_dir_on_path() -> None:
    """把当前工作目录加入 ``sys.path``（与 ``python manage.py`` 的脚本目录语义一致）。"""
    cwd = os.getcwd()
    if cwd and cwd not in sys.path:
        sys.path.insert(0, cwd)


def _setup_django() -> str | None:
    """配置默认设置并初始化 Django；成功返回 ``None``，失败返回诊断文本。"""
    settings_module = _configure_settings_module()
    # 标注进程角色为 cli：``python -m xadmin_cli`` 的 argv[0] 不是 xadmin，
    # 避免 devtools 启动接线误判为 web 角色而启动运行时插件文件轮询
    os.environ.setdefault(PROCESS_ROLE_ENV, CLI_PROCESS_ROLE)
    try:
        import django
    except ImportError as exc:
        return f"xadmin CLI 需要 Django 运行环境：{exc}"
    from django.core.exceptions import ImproperlyConfigured

    try:
        django.setup()
    except (ImportError, ImproperlyConfigured) as exc:
        return f"无法加载 Django 设置（{SETTINGS_ENV_VAR}={settings_module}）：{exc}"
    return None


def _exit_code(exc: SystemExit) -> int:
    code = exc.code
    if code is None:
        return 0
    if isinstance(code, int):
        return code
    print(code, file=sys.stderr)
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    """console script 入口：等价 ``manage.py xadmin <argv>``，返回进程退出码。"""
    args = list(sys.argv[1:] if argv is None else argv)
    error = _setup_django()
    if error is not None:
        print(error, file=sys.stderr)
        return 1
    from django.core.management import execute_from_command_line
    from django.core.management.base import CommandError

    original_argv = sys.argv
    try:
        execute_from_command_line([PROG_NAME, COMMAND_NAME, *args])
    except SystemExit as exc:
        return _exit_code(exc)
    except CommandError as exc:
        print(f"{exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        sys.argv = original_argv
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
