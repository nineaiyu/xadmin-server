#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin package install`` 首次安装的子进程续跑辅助（PM-45）。

``XADMIN_APPS`` 在进程启动时装配进 ``INSTALLED_APPS``；首次安装把 app 写入
``config.yml`` 后，当前进程仍看不到新 app，因此用子进程重跑同一条命令完成
``migrate`` / ``load_init_json`` / ``doctor``。子进程通过环境变量守卫防递归，
守卫已触发或子进程不可用时由调用方落到 ``pending-restart``。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

#: 防递归守卫：子进程重跑自身时置 ``1``，再次发现 app 未装配即不再派生子进程
RERUN_ENV = "XADMIN_PACKAGE_INSTALL_RERUN"


def missing_installed_apps(apps: list[str]) -> list[str]:
    """尚未进入当前进程 ``INSTALLED_APPS`` 的目标 app（``get_app_config`` 抛 ``LookupError``）。"""

    from django.apps import apps as django_apps

    missing: list[str] = []
    for app in apps:
        label = str(app).split(".", 1)[0]
        if not label:
            continue
        try:
            django_apps.get_app_config(label)
        except LookupError:
            missing.append(app)
    return missing


def _manage_py_command(options: dict[str, Any] | None) -> list[str]:
    """按当前 install 选项重建等价命令（宿主有 manage.py 时优先，测试 call_command 亦适用）。"""

    if not options or "target" not in options:
        return []
    try:
        from django.conf import settings
    except Exception:  # noqa: BLE001 无 Django 配置时退回 argv 方式
        return []
    manage_py = str(settings.PROJECT_DIR) + "/manage.py"
    if not Path(manage_py).is_file():
        return []
    cmd = [sys.executable, manage_py, "xadmin", "package", "install", str(options["target"])]
    flags = (
        ("json_output", "--json"),
        ("no_install", "--no-install"),
        ("no_enable", "--no-enable"),
        ("skip_migrate", "--skip-migrate"),
        ("skip_seeds", "--skip-seeds"),
    )
    cmd.extend(flag for key, flag in flags if options.get(key))
    return cmd


def self_command(argv: list[str] | None = None, options: dict[str, Any] | None = None) -> list[str]:
    """构造重跑自身的命令：宿主 ``manage.py`` 优先，其次按 argv（console script / 脚本）。"""

    built = _manage_py_command(options)
    if built:
        return built
    args = [str(item) for item in (argv if argv is not None else sys.argv)]
    if not args:
        return []
    head = args[0]
    if head.endswith(".py"):
        return [sys.executable, *args]
    return args


def run_rerun_command(cmd: list[str], env: dict[str, str] | None = None) -> tuple[int, str, str]:
    """执行子进程命令，返回 ``(退出码, stdout, stderr)``（测试可按需替换）。"""

    result = subprocess.run(cmd, capture_output=True, text=True, check=False, env=env)
    return result.returncode, result.stdout, result.stderr


def child_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """子进程环境：继承当前环境并写入防递归守卫。"""

    env = dict(os.environ if base is None else base)
    env[RERUN_ENV] = "1"
    return env


def rerun_guarded() -> bool:
    """当前进程是否已由重跑守卫启动（防递归）。"""

    return os.environ.get(RERUN_ENV, "").strip() in {"1", "true", "yes", "on"}


def write_child_output(stdout: Any, stderr: Any, out: str, err: str) -> None:
    """把子进程输出透传给父进程的输出流（JSON 模式下 stdout 保持单一 JSON）。"""

    if out:
        stdout.write(out)
    if err:
        stderr.write(err)
