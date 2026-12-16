#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin`` 统一 CLI 独立入口（console script）。

等价于 ``python manage.py xadmin ...``（同一 ``xadmin`` 管理命令类与参数解析），
供已安装环境直接调用 ``xadmin package ...`` / ``xadmin module ...`` /
``xadmin distro ...``：

1. 设置默认 ``DJANGO_SETTINGS_MODULE=server.settings``（可用同名环境变量覆盖）；
2. ``django.setup()``（设置不可加载时 fail-fast，诊断写 stderr 并返回非零退出码）；
3. 经 Django ``execute_from_command_line`` 转发到 ``xadmin`` 命令——stdout 在
   ``--json`` 时只输出单个合法 JSON，诊断走 stderr，退出码与管理命令完全一致。

本模块 import 期只依赖标准库，失败信息不依赖 Django 已完成装配。
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence

DEFAULT_SETTINGS_MODULE = "server.settings"
SETTINGS_ENV_VAR = "DJANGO_SETTINGS_MODULE"
COMMAND_NAME = "xadmin"
PROG_NAME = "xadmin"


def _configure_settings_module() -> str:
    """写入默认设置模块（已显式设置的环境变量优先）并返回生效值。"""
    os.environ.setdefault(SETTINGS_ENV_VAR, DEFAULT_SETTINGS_MODULE)
    return os.environ.get(SETTINGS_ENV_VAR) or DEFAULT_SETTINGS_MODULE


def _ensure_working_dir_on_path() -> None:
    """把当前工作目录加入 ``sys.path``（与 ``python manage.py`` 的脚本目录语义一致）。"""
    cwd = os.getcwd()
    if cwd and cwd not in sys.path:
        sys.path.insert(0, cwd)


def _setup_django() -> str | None:
    """配置默认设置并初始化 Django；成功返回 ``None``，失败返回诊断文本。"""
    settings_module = _configure_settings_module()
    _ensure_working_dir_on_path()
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
