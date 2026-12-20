# -*- coding: utf-8 -*-
"""摘包启动探针：按 ``PACKAGE_DISABLE`` 摘除官方包后，宿主仍须可启动。

官方可摘包（``backend.assembly="optional"``）被摘除后代码仍在盘上，启动期任何一处对它的
模块级 import 都会让进程直接崩溃。本探针在独立子进程里把「导入 settings → django.setup →
路由 / asgi → 模块与包校验 → 契约入口点 → check → 迁移漂移」逐阶段跑一遍，把每个阶段的成败
与出错调用链汇总成一行 JSON，由 ``tests/unit/common/test_package_trim_boot.py`` 参数化驱动
（逐包摘除 / 全部摘除 / 非法名单 fail-fast）。

用法（仓库根执行）::

    python -m tests.package_trim_probe baseline            # 不摘包
    python -m tests.package_trim_probe <包 id>[,<包 id>…]   # 摘除指定官方包

stdout 只输出一行 JSON，日志与管理命令输出全部改道 stderr::

    {"removed": ["ai"], "installed": 35, "phases": {"<阶段>": {"ok": false, "error": "…", "where": "…"}}, "ok": false}

阶段顺序固定：``settings`` → ``django.setup`` → ``urlconf`` → ``asgi`` →
``module.validate_deployment_config`` → ``package.validate_installed_packages`` →
``contracts.entry_points`` → ``check`` → ``makemigrations --check --dry-run``；
``settings`` 失败时后续阶段不再执行（记 ``skipped``）。进程退出码 0 = 全部阶段通过。

隔离口径（探针不迁移、不写库、不发请求）：

- ``XADMIN_PROCESS_ROLE=cli``：不启动运行时插件宿主与审计钩子；
- ``sys.argv`` 置为 ``["manage.py", "doctor"]``：``common.ready()`` 在入口点装配 / 包校验 /
  后台线程之前早退（前两步由下方阶段显式执行）；
- 摘除名单只认环境变量 ``PACKAGE_DISABLE``（由配置系统在 settings 导入期读取、校验并对非法
  名单 fail-fast），探针不手工过滤 ``INSTALLED_APPS``。
"""

from __future__ import annotations

import io
import json
import os
import sys
import traceback
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SELF = Path(__file__).resolve()
#: 调用链最多保留的帧数（最内层在前）
CHAIN_FRAMES = 7
#: 异常消息截断长度（单行 JSON 不被超长消息撑爆）
MESSAGE_LIMIT = 300
#: 不摘包时命令行使用的占位词
BASELINE_TOKEN = "baseline"


def _prepare_process() -> None:
    """进入 Django 之前的进程级隔离；必须在首次导入 ``common`` 之前调用。"""

    os.environ["XADMIN_PROCESS_ROLE"] = "cli"
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tests.settings_real")
    sys.argv = ["manage.py", "doctor"]
    warnings.simplefilter("ignore")


def _parse_removed(argv: list[str]) -> list[str]:
    """命令行参数 → 去重排序的被摘包 id 列表（``baseline`` 占位词与空项忽略）。"""

    tokens = {token.strip() for arg in argv for token in arg.split(",")}
    return sorted(token for token in tokens if token and token != BASELINE_TOKEN)


def _redirect_stdout_to_stderr() -> int:
    """把标准输出改道 stderr（含 C 扩展 / 子进程的写入），返回保存原 stdout 的描述符。"""

    saved = os.dup(1)
    os.dup2(2, 1)
    return saved


def _emit(json_fd: int, payload: dict[str, Any]) -> None:
    """向原 stdout 写出唯一的一行 JSON。"""

    with os.fdopen(json_fd, "w", encoding="utf-8") as stream:
        stream.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _oneline(text: str) -> str:
    return " ".join(text.split())


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {_oneline(str(exc))[:MESSAGE_LIMIT]}"


def _is_repo_file(filename: str) -> bool:
    """帧所在文件是否为仓库内代码（不含 .venv / site-packages）。"""

    try:
        path = Path(filename).resolve()
        path.relative_to(REPO_ROOT)
    except (OSError, ValueError):
        return False
    return ".venv" not in path.parts and "site-packages" not in path.parts


def _display_path(filename: str) -> str:
    """仓库内文件显示为相对路径；三方库显示为 ``site-packages/`` 之后的路径。"""

    path = Path(filename)
    if _is_repo_file(filename):
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    parts = path.parts
    if "site-packages" in parts:
        return "site-packages/" + "/".join(parts[parts.index("site-packages") + 1 :])
    return filename


def _where(exc: BaseException) -> str:
    """异常调用链（最内层帧在前，`` <- `` 连接）；优先保留仓库内代码帧。"""

    frames = [frame for frame in traceback.extract_tb(exc.__traceback__) if Path(frame.filename) != SELF]
    in_repo = [frame for frame in frames if _is_repo_file(frame.filename)]
    chain = (in_repo or frames)[-CHAIN_FRAMES:]
    return " <- ".join(f"{_display_path(frame.filename)}:{frame.lineno}" for frame in reversed(chain))


# ---------------------------------------------------------------- 探针阶段（惰性 import，失败才能归到所在阶段）


def _phase_settings() -> int:
    from django.conf import settings

    return len(settings.INSTALLED_APPS)


def _phase_django_setup() -> None:
    import django

    django.setup()


def _phase_urlconf() -> int:
    from django.urls import get_resolver

    return len(get_resolver().url_patterns)


def _phase_asgi() -> None:
    import importlib

    importlib.import_module("server.asgi")


def _phase_module_validate() -> None:
    from common.core.modules import validate_deployment_config

    validate_deployment_config()


def _phase_package_validate() -> None:
    from common.core.package import validate_installed_packages

    validate_installed_packages()


def _phase_contract_entry_points() -> None:
    from common.contracts import load_contract_entry_points

    load_contract_entry_points()


def _phase_check() -> None:
    from django.core.management import call_command

    output = io.StringIO()
    call_command("check", stdout=output, stderr=output)


def _phase_makemigrations_check() -> None:
    from django.core.management import call_command

    output = io.StringIO()
    try:
        call_command("makemigrations", "--check", "--dry-run", stdout=output, stderr=output)
    except SystemExit as exc:
        # --check 检测到模型与迁移文件不一致时，命令以 sys.exit(1) 收尾
        raise RuntimeError(f"检测到未生成的迁移：{_oneline(output.getvalue())}") from exc


PHASES: tuple[tuple[str, Callable[[], object]], ...] = (
    ("settings", _phase_settings),
    ("django.setup", _phase_django_setup),
    ("urlconf", _phase_urlconf),
    ("asgi", _phase_asgi),
    ("module.validate_deployment_config", _phase_module_validate),
    ("package.validate_installed_packages", _phase_package_validate),
    ("contracts.entry_points", _phase_contract_entry_points),
    ("check", _phase_check),
    ("makemigrations --check --dry-run", _phase_makemigrations_check),
)
SETTINGS_PHASE = "settings"
SKIPPED_ERROR = "skipped: settings failed"


def _run_phases() -> tuple[dict[str, Any], int | None]:
    """按序执行全部阶段；返回 (阶段结果, ``INSTALLED_APPS`` 条数；settings 失败为 None)。"""

    phases: dict[str, Any] = {}
    installed: int | None = None
    settings_failed = False
    for name, run in PHASES:
        if settings_failed:
            phases[name] = {"ok": False, "error": SKIPPED_ERROR}
            continue
        try:
            outcome = run()
        except (Exception, SystemExit) as exc:  # noqa: BLE001 探针的职责是记录启动失败而不是中止
            phases[name] = {"ok": False, "error": _describe(exc), "where": _where(exc)}
            settings_failed = name == SETTINGS_PHASE
        else:
            phases[name] = {"ok": True}
            if name == SETTINGS_PHASE:
                installed = int(outcome or 0)
    return phases, installed


def main(argv: list[str]) -> int:
    """执行探针：进程退出码 0 = 全部阶段通过。"""

    removed = _parse_removed(argv)
    _prepare_process()
    json_fd = _redirect_stdout_to_stderr()
    try:
        phases, installed = _run_phases()
        ok = installed is not None and all(phase["ok"] for phase in phases.values())
        payload: dict[str, Any] = {"removed": removed, "installed": installed, "phases": phases, "ok": ok}
    except Exception as exc:  # noqa: BLE001 探针自身出错也要留下一行可机读的结果
        payload = {
            "removed": removed,
            "installed": None,
            "phases": {},
            "ok": False,
            "error": _describe(exc),
            "where": _where(exc),
        }
    _emit(json_fd, payload)
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
