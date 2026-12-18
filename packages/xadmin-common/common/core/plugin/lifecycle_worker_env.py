#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""持久子进程 worker 的启动命令与环境（隔离包装钩子 + 隔离数据目录）.

- ``XADMIN_PLUGIN_WORKER_WRAPPER``：运维注入的隔离命令前缀（bwrap / nsjail / docker run 等），
  经 ``shlex.split`` 解析后置于解释器命令之前（优先级最高）；空值或解析失败仅告警并回退基础命令；
- ``XADMIN_PLUGIN_WORKER_ISOLATION``：内置隔离模式，缺省 ``auto``（找到 bwrap 且实测能创建
  隔离命名空间才启用最小只读绑定隔离，找不到或不可用告警回退无隔离）；``off`` 显式关闭；
  ``bwrap`` 要求使用内置 bwrap；
  内置 bwrap 以空根 ``tmpfs`` 起步，仅绑定系统必要路径、Python 运行时、worker 脚本、
  插件目录与隔离数据目录，不绑定宿主根 / 项目目录 / 配置目录；
- ``XADMIN_PLUGIN_DATA_DIR`` / ``HOME`` / ``TMPDIR``：指向插件隔离数据目录
  （``XADMIN_PLUGIN_DATA_DIR_ROOT`` 或插件根同级的 ``.plugin-data/<package_id>``），
  目录创建失败仅告警，不阻断 worker 启动。
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

from common.core.plugin.lifecycle_snapshot_store import SNAPSHOT_DIR_PREFIX
from common.utils import get_logger

logger = get_logger(__name__)

#: worker 服务端脚本路径
WORKER_SCRIPT = Path(__file__).with_name("lifecycle_worker_server.py")
#: 运维注入的隔离命令包装前缀环境变量（如 bwrap / nsjail / container）
WORKER_WRAPPER_ENV = "XADMIN_PLUGIN_WORKER_WRAPPER"
#: 内置隔离模式：auto（默认，bwrap 实测可用则用）/ off（显式关闭）/ bwrap（要求 bwrap，不可用回退并告警）
WORKER_ISOLATION_ENV = "XADMIN_PLUGIN_WORKER_ISOLATION"
#: bwrap 可用性探测超时（秒）：首次探测真实启动一次最小隔离，超时按不可用处理
_BWRAP_PROBE_TIMEOUT_SECONDS = 5.0
#: 插件隔离数据目录根环境变量（缺省取插件根同级 ``.plugin-data``）
WORKER_DATA_DIR_ROOT_ENV = "XADMIN_PLUGIN_DATA_DIR_ROOT"
#: 允许从宿主透传给 worker 的环境变量白名单（不继承密钥等敏感变量）
_WORKER_ENV_PASSTHROUGH = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR")
#: bwrap 最小根内只读绑定的系统路径（仅绑定存在的路径，不绑定整个宿主根）
_BWRAP_SYSTEM_RO_PATHS = (
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/etc/ld.so.cache",
    "/etc/alternatives",
    "/etc/localtime",
    "/etc/passwd",
    "/etc/group",
    "/etc/nsswitch.conf",
    "/etc/ssl",
    "/etc/ca-certificates",
)


def worker_isolation_mode() -> str:
    """解析内置隔离模式：默认 auto；显式 off/0/false/no 关闭；非法值告警回落 off。"""
    raw = os.environ.get(WORKER_ISOLATION_ENV, "").strip().lower()
    if not raw:
        return "auto"
    if raw in {"0", "off", "false", "no"}:
        return "off"
    if raw in {"1", "true", "yes", "on", "auto"}:
        return "auto"
    if raw == "bwrap":
        return "bwrap"
    logger.warning("忽略未知插件 worker 隔离模式 %s=%r（可选 off/auto/bwrap）", WORKER_ISOLATION_ENV, raw)
    return "off"


def bwrap_available() -> bool:
    """探测宿主是否有可用的 bubblewrap（``shutil.which`` 找到且实测能创建隔离命名空间）.

    仅凭可执行文件存在不能证明容器 / 宿主允许 user namespace 与挂载（Docker 默认 seccomp 会
    拒绝 unshare、或拒绝 mount proc），故必须真实拉起一次；结果按 bwrap 路径缓存。
    """
    bwrap = shutil.which("bwrap")
    return bool(bwrap) and _bwrap_probe(bwrap)


def _configured_wrapper() -> str:
    """返回运维注入的隔离包装前缀（未配置或解析失败返回空串）."""
    raw = os.environ.get(WORKER_WRAPPER_ENV, "").strip()
    if not raw:
        return ""
    try:
        parts = shlex.split(raw)
    except ValueError:
        return ""
    return " ".join(parts)


def worker_isolation_status() -> dict[str, Any]:
    """worker 隔离的配置值 / 实测生效值 / bwrap 可用性（health、doctor 与加载策略共用）.

    - ``configured``：配置意图（``wrapper`` / ``auto`` / ``bwrap`` / ``off``）；
    - ``effective``：实测真正生效的隔离（``wrapper`` / ``bwrap`` / ``none``）——只有宿主
      真的找到可执行的隔离入口才算生效，不能只凭配置声明报绿；
    - ``available``：是否存在实测可用的 ``bwrap``（找到可执行文件且能真实创建隔离命名空间，
      探测口径见 ``bwrap_available``）。
    """

    configured = worker_isolation_mode()
    available = bwrap_available()
    if _configured_wrapper():
        return {"configured": "wrapper", "effective": "wrapper", "available": available}
    if configured == "off":
        return {"configured": "off", "effective": "none", "available": available}
    if available:
        return {"configured": configured, "effective": "bwrap", "available": True}
    return {"configured": configured, "effective": "none", "available": False}


def _append_ro_bind(wrapper: list[str], bound: set[Path], path: Path) -> None:
    """追加只读绑定（跳过不存在或已被已绑定目录覆盖的路径）。"""
    if not path.exists():
        return
    for existing in bound:
        if path == existing or path.is_relative_to(existing):
            return
    bound.add(path)
    text = str(path)
    wrapper.extend(["--ro-bind", text, text])


def _python_runtime_paths() -> list[Path]:
    """Python 运行时只读绑定路径（venv 根或解释器目录、解释器可执行文件与基础前缀）。"""
    executable = Path(sys.executable)
    paths: list[Path] = []
    venv_root = executable.parent.parent
    if (venv_root / "pyvenv.cfg").is_file():
        paths.append(venv_root)
    else:
        paths.append(executable.parent)
    paths.append(executable)
    try:
        real_executable = executable.resolve()
    except OSError:
        real_executable = executable
    if real_executable != executable:
        paths.append(real_executable)
    base_prefix = real_executable.parent.parent
    if base_prefix != venv_root and base_prefix.is_dir():
        paths.append(base_prefix)
    return paths


def _bwrap_wrapper(module_root: str | Path | None, package_id: str) -> list[str] | None:
    """构造 bwrap 隔离包装前缀（空根 tmpfs + 最小只读绑定 + 独立 PID/网络命名空间 + 可写数据目录）。"""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return None
    wrapper = [
        bwrap,
        "--die-with-parent",
        "--new-session",
        "--unshare-all",
        "--tmpfs",
        "/",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
    ]
    bound: set[Path] = set()
    for raw_path in _BWRAP_SYSTEM_RO_PATHS:
        _append_ro_bind(wrapper, bound, Path(raw_path))
    for path in _python_runtime_paths():
        _append_ro_bind(wrapper, bound, path)
    _append_ro_bind(wrapper, bound, WORKER_SCRIPT)
    resolved_root: Path | None = None
    if module_root is not None:
        resolved_root = Path(module_root).resolve()
        _append_ro_bind(wrapper, bound, resolved_root)
    data_dir = _worker_data_dir(module_root, package_id)
    if data_dir is not None:
        wrapper.extend(["--bind", str(data_dir), str(data_dir)])
    if resolved_root is not None:
        wrapper.extend(["--chdir", str(resolved_root)])
    return wrapper


@lru_cache(maxsize=8)
def _bwrap_probe(bwrap_path: str) -> bool:
    """真实启动一次 bwrap（复用 worker 包装参数）验证隔离能否建立；任何失败按不可用处理."""
    wrapper = _bwrap_wrapper(None, "")
    if wrapper is None or wrapper[0] != bwrap_path:
        return False
    try:
        completed = subprocess.run(
            [*wrapper, "/bin/true"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=_BWRAP_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0


def _worker_command(module_root: str | Path | None = None, package_id: str = "") -> list[str]:
    """构造 worker 启动命令：显式 wrapper 优先，其次内置 bwrap 隔离，否则基础命令。"""
    base = [sys.executable, str(WORKER_SCRIPT)]
    raw = os.environ.get(WORKER_WRAPPER_ENV, "").strip()
    if raw:
        try:
            wrapper = shlex.split(raw)
        except ValueError as exc:
            logger.warning("忽略非法插件 worker 隔离包装配置 %s=%r：%s", WORKER_WRAPPER_ENV, raw, exc)
            wrapper = []
        if wrapper:
            logger.info("插件 worker 使用隔离包装启动：%s", raw)
            return [*wrapper, *base]
        return base
    mode = worker_isolation_mode()
    if mode == "off":
        return base
    bwrap = shutil.which("bwrap")
    if bwrap and bwrap_available():
        bwrap_wrapper = _bwrap_wrapper(module_root, package_id)
        if bwrap_wrapper is not None:
            logger.info("插件 worker 使用内置 bwrap 隔离启动（mode=%s）", mode)
            return [*bwrap_wrapper, *base]
    if bwrap:
        logger.warning(
            "bwrap 已安装但无法创建隔离命名空间（可能被容器的 seccomp / user namespace 策略阻止），"
            "插件 worker 回退为无 OS 隔离启动（mode=%s，package=%s）",
            mode,
            package_id or "-",
        )
    else:
        logger.warning(
            "未找到 bwrap，插件 worker 回退为无 OS 隔离启动（mode=%s，package=%s）",
            mode,
            package_id or "-",
        )
    return base


def _worker_data_dir(module_root: str | Path | None, package_id: str) -> Path | None:
    """确保插件隔离数据目录存在并返回路径（失败仅告警返回 ``None``）。"""
    if module_root is None:
        return None
    root = Path(module_root)
    configured = os.environ.get(WORKER_DATA_DIR_ROOT_ENV, "").strip()
    if configured:
        base = Path(configured)
    elif root.name.startswith(SNAPSHOT_DIR_PREFIX):
        # 快照临时目录不向同级目录落数据，避免污染临时目录清理断言
        base = root
    else:
        base = root.parent / ".plugin-data"
    data_dir = base / (package_id or "default")
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning("创建插件 worker 隔离数据目录失败 %s：%s", data_dir, exc)
        return None
    return data_dir


def _worker_env(module_root: str | Path | None = None, package_id: str = "") -> dict[str, str]:
    """构造 worker 子进程最小环境白名单（不继承宿主密钥 / PYTHONPATH；可选注入隔离数据目录）。"""
    env = {key: os.environ[key] for key in _WORKER_ENV_PASSTHROUGH if key in os.environ}
    env.setdefault("PATH", os.defpath)
    env.update(
        {
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
        }
    )
    data_dir = _worker_data_dir(module_root, package_id)
    if data_dir is not None:
        text = str(data_dir)
        env["XADMIN_PLUGIN_DATA_DIR"] = text
        env["HOME"] = text
        env["TMPDIR"] = text
    return env
