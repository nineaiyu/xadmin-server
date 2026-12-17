#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件宿主单例与 Django 启动接入（``XADMIN_PLUGIN_RUNTIME_WATCH``）.

默认开启热加载托管（显式设置 ``XADMIN_PLUGIN_RUNTIME_WATCH=0/false/no/off`` 可关闭）：

- 服务进程启动时先 ``sync()`` 再 ``start_watcher()``，插件目录变化与状态文件变化
  自动热加载/热卸载/热更新，无需重启主进程；多进程共享同一运行时根时默认按
  ``XADMIN_PLUGIN_RUNTIME_WATCH_JITTER``（默认 ±10%，0 关闭）错开轮询时刻；
- pytest 进程与常见管理命令（migrate / test / xadmin / load_init_json 等）自动跳过；
- 登记 ``atexit`` 停止线程；任何启动期异常只记录日志，绝不阻断宿主启动。
"""

from __future__ import annotations

import atexit
import os
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from devtools.services.plugin_runtime_store import TRUE_VALUES, WATCH_ENV

if TYPE_CHECKING:
    from common.core.plugin.lifecycle import PluginRuntimeManager
    from devtools.services.plugin_runtime_host import RuntimePluginHost

#: 启动期跳过的管理命令（参数含这些子命令时不自动开启轮询）
_SKIP_COMMANDS = frozenset(
    {
        "migrate",
        "makemigrations",
        "test",
        "shell",
        "dbshell",
        "load_init_json",
        "collectstatic",
        "xadmin",
        "check",
        "doctor",
        "dumpdata",
        "loaddata",
        "upgrade_check",
        "post_upgrade",
        "sync_menu_permissions",
        "sync_field_permissions",
        "generate_crud",
        "seed_demo_all",
    }
)

_HOST_LOCK = threading.RLock()
_HOST: RuntimePluginHost | None = None
_ATEXIT_REGISTERED = False


def get_runtime_host(
    root: str | Path | None = None,
    *,
    manager: PluginRuntimeManager | None = None,
) -> RuntimePluginHost:
    """获取进程级默认托管宿主（``root`` 与当前不一致时重建并停掉旧 watcher）。"""

    global _HOST
    from devtools.services.plugin_runtime_host import RuntimePluginHost

    with _HOST_LOCK:
        if _HOST is None:
            _HOST = RuntimePluginHost(root, manager=manager)
        elif root is not None:
            wanted = Path(root).expanduser()
            current = _HOST.root
            if wanted != current and wanted.resolve() != current.resolve():
                _HOST.stop_watcher()
                _HOST = RuntimePluginHost(root, manager=manager)
        return _HOST


def reset_runtime_host() -> None:
    """停止并丢弃进程级运行时插件宿主（测试隔离用；幂等）。"""

    global _HOST
    with _HOST_LOCK:
        host = _HOST
        _HOST = None
    if host is not None:
        host.stop_watcher()


def watch_enabled() -> bool:
    """是否开启启动期运行时插件文件轮询（默认开启；显式设 0/false 等非真值时关闭）。"""

    raw = os.environ.get(WATCH_ENV)
    if raw is None or not raw.strip():
        return True
    return raw.strip().lower() in TRUE_VALUES


def _running_under_pytest() -> bool:
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    return "pytest" in sys.modules


def _should_skip_startup(argv: Sequence[str] | None) -> bool:
    if _running_under_pytest():
        return True
    args = list(argv if argv is not None else sys.argv)
    if args:
        program = Path(str(args[0])).name.lower()
        if program in {"pytest", "py.test"} or program.startswith("pytest"):
            return True
        if program == "xadmin":
            return True
    return any(str(arg) in _SKIP_COMMANDS for arg in args[1:2])


def _ensure_atexit_registered() -> None:
    global _ATEXIT_REGISTERED
    with _HOST_LOCK:
        if not _ATEXIT_REGISTERED:
            atexit.register(reset_runtime_host)
            _ATEXIT_REGISTERED = True


def maybe_start_runtime_watch(argv: Sequence[str] | None = None) -> RuntimePluginHost | None:
    """Django 启动接入：环境变量开启且非 pytest / 管理命令时 ``sync()`` + 启动轮询."""

    from common.utils import get_logger

    if not watch_enabled() or _should_skip_startup(argv):
        return None
    logger = get_logger(__name__)
    try:
        host = get_runtime_host()
        host.sync()
        host.start_watcher()
        _ensure_atexit_registered()
        return host
    except Exception:  # noqa: BLE001 启动附加能力失败不得阻断宿主启动
        logger.exception("运行时插件热加载宿主启动失败（已忽略）")
        return None
