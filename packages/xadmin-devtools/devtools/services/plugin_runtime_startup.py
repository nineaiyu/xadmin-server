#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件宿主单例与 Django 启动接入（``XADMIN_PLUGIN_RUNTIME_WATCH``）.

默认开启热加载托管（显式设置 ``XADMIN_PLUGIN_RUNTIME_WATCH=0/false/no/off`` 可关闭）：

- 仅 ``web`` 角色进程启动时先 ``sync()`` 再 ``start_watcher()``，插件目录变化与
  状态文件变化自动热加载/热卸载/热更新，无需重启主进程；多进程共享同一运行时根时
  默认按 ``XADMIN_PLUGIN_RUNTIME_WATCH_JITTER``（默认 ±10%，0 关闭）错开轮询时刻；
- 角色识别见 :func:`process_role`：环境变量 ``XADMIN_PROCESS_ROLE`` 优先（合法值
  ``web`` / ``worker`` / ``beat`` / ``cli`` / ``test``），否则按 argv 识别；
  ``worker`` / ``beat`` / ``cli`` / ``test`` 不启动 watcher，避免多容器重复托管；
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
from typing import TYPE_CHECKING, Any

from devtools.services.plugin_runtime_store import TRUE_VALUES, WATCH_ENV

if TYPE_CHECKING:
    from common.core.plugin.lifecycle import PluginRuntimeManager
    from devtools.services.plugin_runtime_host import RuntimePluginHost

#: 显式进程角色环境变量（合法值见 :data:`VALID_ROLES`，非法值忽略）
PROCESS_ROLE_ENV = "XADMIN_PROCESS_ROLE"
#: 合法进程角色集合
VALID_ROLES = frozenset({"web", "worker", "beat", "cli", "test"})
#: Django 管理命令入口程序名
_MANAGE_PROGRAMS = frozenset({"manage.py", "django-admin", "django-admin.py"})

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
    state_backend: str = "auto",
) -> RuntimePluginHost:
    """获取进程级默认托管宿主（``root`` 与当前不一致时重建并停掉旧 watcher）.

    默认 ``state_backend="auto"``：数据库控制面可用时用 DB 状态与代次，否则回落文件状态。
    """

    global _HOST
    from devtools.services.plugin_runtime_host import RuntimePluginHost

    with _HOST_LOCK:
        if _HOST is None:
            _HOST = RuntimePluginHost(root, manager=manager, state_backend=state_backend)
        elif root is not None:
            wanted = Path(root).expanduser()
            current = _HOST.root
            if wanted != current and wanted.resolve() != current.resolve():
                _HOST.stop_watcher()
                _HOST = RuntimePluginHost(root, manager=manager, state_backend=state_backend)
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


def runtime_module_enabled() -> bool:
    """devtools 运行时模块是否启用（模块裁剪）：停用时不得启动插件宿主 / watcher.

    优先读当前生效模块组合（含后台覆盖；覆盖表未建 / 数据库不可达由模块注册表
    自行回退部署基线）；``AppConfig.ready`` 阶段数据库访问受限（如 pytest 禁库）
    时退回部署基线判定，避免启动接线因解析异常中断。
    """

    try:
        from common.core.modules.registry import is_module_enabled

        return is_module_enabled("devtools")
    except Exception:  # noqa: BLE001 早期启动 / 测试禁库：退回部署基线判定
        pass
    try:
        from common.core.modules.registry import validate_deployment_config

        return "devtools" in validate_deployment_config().enabled
    except Exception:  # noqa: BLE001 配置非法留给系统检查报告，这里不阻断启动
        return True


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


def _basename(token: str) -> str:
    return Path(token).name.lower()


def _is_pytest_program(program: str) -> bool:
    return program in {"pytest", "py.test"} or program.startswith("pytest")


def _is_beat_token(token: str) -> bool:
    name = _basename(token)
    return name == "beat" or "celerybeat" in name


def _has_celery_token(token: str) -> bool:
    return "celery" in token.lower()


def _normalized_args(argv: Sequence[str] | None) -> list[str]:
    args = [str(item) for item in (argv if argv is not None else sys.argv)]
    # 兼容 ``python manage.py <cmd>`` 形式的显式 argv（真实运行时 sys.argv[0] 已是 manage.py）
    if len(args) > 1 and _basename(args[0]).startswith("python") and _basename(args[1]) in _MANAGE_PROGRAMS:
        args = args[1:]
    return args


def process_role(argv: Sequence[str] | None = None) -> str:
    """识别当前进程角色（``web`` / ``worker`` / ``beat`` / ``cli`` / ``test``）.

    优先级：环境变量 ``XADMIN_PROCESS_ROLE``（合法值优先，非法值忽略）→ argv：
    pytest / ``manage.py test`` → ``test``；``xadmin`` 与 ``_SKIP_COMMANDS`` 管理命令
    → ``cli``；程序名或参数含 celery / beat（含 ``manage.py start celery_*`` /
    ``manage.py start beat``）→ ``worker`` / ``beat``；其余默认 ``web``。
    """

    raw_role = os.environ.get(PROCESS_ROLE_ENV, "").strip().lower()
    if raw_role in VALID_ROLES:
        return raw_role
    args = _normalized_args(argv)
    program = _basename(args[0]) if args else ""
    if _running_under_pytest() or _is_pytest_program(program):
        return "test"
    if any(_basename(token) in {"pytest", "py.test"} for token in args[1:]):
        return "test"
    if program == "xadmin":
        return "cli"
    subcommand = args[1] if len(args) > 1 else ""
    if program in _MANAGE_PROGRAMS:
        if subcommand == "test":
            return "test"
        if subcommand in _SKIP_COMMANDS:
            return "cli"
    if "celerybeat" in program or any(_is_beat_token(token) for token in args[1:]):
        return "beat"
    if _has_celery_token(program) or any(_has_celery_token(token) for token in args[1:]):
        return "worker"
    return "web"


def _ensure_atexit_registered() -> None:
    global _ATEXIT_REGISTERED
    with _HOST_LOCK:
        if not _ATEXIT_REGISTERED:
            atexit.register(reset_runtime_host)
            _ATEXIT_REGISTERED = True


def _warn_if_strict_security_disabled(logger: Any) -> None:
    """严格安全关闭且非 pytest 时输出显式告警（不影响启动流程与返回值）。"""

    try:
        from devtools.services.plugin_trust_policy import security_posture_summary

        posture = security_posture_summary()
    except Exception:  # noqa: BLE001 安全摘要读取失败不得阻断宿主启动
        return
    if posture.get("strict") or posture.get("strict_reason") == "pytest" or _running_under_pytest():
        return
    logger.warning(
        "运行时插件严格安全模式未开启（原因：%s，签名策略：%s，worker 隔离：%s）；"
        "生产环境请设置 %s=1 并确保 DEBUG=false，否则自声明权限 / 未验签插件会退回宽松策略",
        posture.get("strict_reason") or "unknown",
        posture.get("signature_policy") or "unknown",
        posture.get("worker_isolation") or "unknown",
        "XADMIN_PLUGIN_STRICT_SECURITY",
    )


def maybe_start_runtime_watch(argv: Sequence[str] | None = None) -> RuntimePluginHost | None:
    """Django 启动接入：环境变量开启且角色为 ``web`` 时 ``sync()`` + 启动轮询."""

    if not watch_enabled() or process_role(argv) != "web":
        return None
    if not runtime_module_enabled():
        return None
    from common.utils import get_logger

    logger = get_logger(__name__)
    _warn_if_strict_security_disabled(logger)
    try:
        host = get_runtime_host()
        host.sync()
        host.start_watcher()
        _ensure_atexit_registered()
        return host
    except Exception:  # noqa: BLE001 启动附加能力失败不得阻断宿主启动
        logger.exception("运行时插件热加载宿主启动失败（已忽略）")
        return None
