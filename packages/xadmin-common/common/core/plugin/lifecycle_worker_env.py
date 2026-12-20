#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件子进程 worker 的启动命令与环境（隔离包装钩子 + 隔离数据目录）.

持久 worker 与一次性子进程沙箱共用本模块的最小环境白名单、隔离数据目录、wrapper / bwrap
命令构造与实测探测逻辑（一次性沙箱以 ``sandbox_worker.py`` 为脚本路径调用 ``worker_command``）。

- ``XADMIN_PLUGIN_WORKER_WRAPPER``：运维注入的隔离命令前缀（bwrap / nsjail / docker run 等），
  经 ``shlex.split`` 解析后置于解释器命令之前（优先级最高）；空值或解析失败仅告警并回退基础命令；
- ``XADMIN_PLUGIN_WORKER_ISOLATION``：内置隔离模式，缺省 ``auto``（找到 bwrap 且实测能创建
  隔离命名空间才启用最小只读绑定隔离，找不到或不可用告警回退无隔离）；``off`` 显式关闭；
  ``bwrap`` 要求使用内置 bwrap；
  内置 bwrap 以空根 ``tmpfs`` 起步，仅绑定系统必要路径、Python 运行时、worker 脚本所在目录
  （含同目录运行期支撑模块）、插件目录与隔离数据目录，不绑定宿主根 / 项目目录 / 配置目录；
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

from common.core.plugin.host_import_boundary import BLOCKED_HOST_MODULES
from common.core.plugin.host_import_boundary import (
    HOST_BLOCKED_MODULES_ENV as HOST_BLOCKED_MODULES_ENV,
)
from common.core.plugin.host_import_boundary import (
    HOST_BLOCKED_ROOTS_ENV as HOST_BLOCKED_ROOTS_ENV,
)
from common.core.plugin.lifecycle_snapshot_store import SNAPSHOT_DIR_PREFIX
from common.utils import get_logger

logger = get_logger(__name__)

#: worker 服务端脚本路径
WORKER_SCRIPT = Path(__file__).with_name("lifecycle_worker_server.py")
#: 内核包 ``common`` 目录（宿主导入边界之一，按当前文件位置推断，不读取任何配置值）
_COMMON_PACKAGE_DIR = Path(__file__).resolve().parents[2]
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


def _configured_wrapper_parts() -> list[str]:
    """返回运维注入的隔离包装命令前缀（未配置或解析失败返回空列表）."""
    raw = os.environ.get(WORKER_WRAPPER_ENV, "").strip()
    if not raw:
        return []
    try:
        return shlex.split(raw)
    except ValueError:
        return []


def _configured_wrapper() -> str:
    """返回运维注入的隔离包装前缀（未配置或解析失败返回空串）."""
    return " ".join(_configured_wrapper_parts())


@lru_cache(maxsize=8)
def _wrapper_probe(parts: tuple[str, ...]) -> tuple[bool, str]:
    """实测配置的隔离 wrapper 是否可执行（拼出 argv 跑 ``/bin/true``，短超时；通用 wrapper 无法语义级校验）."""
    if not parts:
        return False, "未配置隔离包装命令"
    probe_target = next((path for path in ("/bin/true", "/usr/bin/true") if os.path.exists(path)), sys.executable)
    executable = parts[0]
    if os.sep in executable or (os.altsep and os.altsep in executable):
        resolved = Path(executable)
        if not resolved.is_file() or not os.access(resolved, os.X_OK):
            return False, f"可执行文件不存在或不可执行：{executable}"
        command = [str(resolved), *parts[1:], probe_target]
    else:
        found = shutil.which(executable)
        if not found:
            return False, f"找不到可执行文件：{executable}"
        command = [found, *parts[1:], probe_target]
    try:
        completed = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=_BWRAP_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"启动探测失败：{exc}"
    if completed.returncode != 0:
        return False, f"探测退出码 {completed.returncode}"
    return True, ""


def worker_isolation_status() -> dict[str, Any]:
    """worker 隔离的配置值 / 实测生效值 / bwrap 可用性（health、doctor 与加载策略共用）.

    ``configured`` 为配置意图（wrapper/auto/bwrap/off）；``effective`` 为实测生效的隔离
    （wrapper/bwrap/none），wrapper 同样实测通过才报 wrapper，失败回退并记 ``probed=false``
    与原因；``available`` 为 ``bwrap_available`` 实测结果。
    """
    configured = worker_isolation_mode()
    available = bwrap_available()
    parts = _configured_wrapper_parts()
    if parts:
        probed, probe_error = _wrapper_probe(tuple(parts))
        if probed:
            return {
                "configured": "wrapper",
                "effective": "wrapper",
                "available": available,
                "probed": True,
                "probe_error": "",
            }
        logger.warning(
            "配置的插件 worker 隔离包装不可用（已回退）：%s=%r：%s", WORKER_WRAPPER_ENV, " ".join(parts), probe_error
        )
        fallback = "bwrap" if configured != "off" and available else "none"
        return {
            "configured": "wrapper",
            "effective": fallback,
            "available": available,
            "probed": False,
            "probe_error": probe_error,
        }
    if configured == "off":
        return {"configured": "off", "effective": "none", "available": available, "probed": True, "probe_error": ""}
    if available:
        return {"configured": configured, "effective": "bwrap", "available": True, "probed": True, "probe_error": ""}
    return {"configured": configured, "effective": "none", "available": False, "probed": True, "probe_error": ""}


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


def _bwrap_wrapper(
    module_root: str | Path | None,
    package_id: str,
    script_path: str | Path | None = None,
) -> list[str] | None:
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
    script = Path(script_path) if script_path is not None else WORKER_SCRIPT
    _append_ro_bind(wrapper, bound, script.parent)  # 绑定所在目录：脚本模式的同目录支撑模块需可见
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


def worker_command(
    script_path: str | Path | None = None,
    module_root: str | Path | None = None,
    package_id: str = "",
) -> list[str]:
    """构造 worker 启动命令：显式 wrapper 优先，其次内置 bwrap 隔离，否则基础命令。

    ``script_path`` 缺省为持久 worker 服务端脚本；一次性子进程沙箱传入
    ``sandbox_worker.py``，与持久 worker 共用同一 wrapper / bwrap 选择与最小绑定逻辑。
    """
    script = Path(script_path) if script_path is not None else WORKER_SCRIPT
    base = [sys.executable, str(script)]
    raw = os.environ.get(WORKER_WRAPPER_ENV, "").strip()
    if raw:
        try:
            wrapper = shlex.split(raw)
        except ValueError as exc:
            logger.warning("忽略非法插件 worker 隔离包装配置 %s=%r：%s", WORKER_WRAPPER_ENV, raw, exc)
            wrapper = []
        if wrapper:
            probed, probe_error = _wrapper_probe(tuple(wrapper))
            if probed:
                logger.info("插件 worker 使用隔离包装启动：%s", raw)
                return [*wrapper, *base]
            logger.warning(
                "插件 worker 隔离包装探测失败（回退内置隔离选择）：%s=%r：%s",
                WORKER_WRAPPER_ENV,
                raw,
                probe_error,
            )
        else:
            return base
    mode = worker_isolation_mode()
    if mode == "off":
        return base
    bwrap = shutil.which("bwrap")
    if bwrap and bwrap_available():
        bwrap_wrapper = _bwrap_wrapper(module_root, package_id, script)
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


def _worker_command(module_root: str | Path | None = None, package_id: str = "") -> list[str]:
    """构造持久 worker 启动命令（委托共享 ``worker_command``，保持既有调用签名）。"""
    return worker_command(WORKER_SCRIPT, module_root, package_id)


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


def minimal_worker_env() -> dict[str, str]:
    """构造 worker 子进程最小环境白名单（不继承宿主密钥 / PYTHONPATH）。"""
    env = {key: os.environ[key] for key in _WORKER_ENV_PASSTHROUGH if key in os.environ}
    env.setdefault("PATH", os.defpath)
    env.update(
        {
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
        }
    )
    return env


def _worker_env(module_root: str | Path | None = None, package_id: str = "") -> dict[str, str]:
    """构造 worker 子进程最小环境白名单（不继承宿主密钥 / PYTHONPATH；可选注入隔离数据目录）.

    同时把宿主模块导入边界（模块名 / 目录）写入内部环境变量，worker 启动读取后移除。
    """
    env = minimal_worker_env()
    data_dir = _worker_data_dir(module_root, package_id)
    if data_dir is not None:
        text = str(data_dir)
        env["XADMIN_PLUGIN_DATA_DIR"] = text
        env["HOME"] = text
        env["TMPDIR"] = text
    blocked_modules, blocked_roots = host_import_boundary()
    env[HOST_BLOCKED_MODULES_ENV] = os.pathsep.join(blocked_modules)
    env[HOST_BLOCKED_ROOTS_ENV] = os.pathsep.join(blocked_roots)
    return env


def _resolved_path(raw: Any) -> Path | None:
    """把路径 / PathLike 解析为绝对路径（类型非法或解析失败返回 ``None``）。"""
    try:
        return Path(os.fspath(raw)).resolve()
    except (TypeError, ValueError, OSError):
        return None


def _path_within(path: Path, root: Path) -> bool:
    return path == root or path.is_relative_to(root)


def _runtime_roots() -> tuple[Path, ...]:
    """Python 运行时 / venv / site-packages 目录（来源校验时排除，避免误伤第三方库）。"""
    raw_roots = [item for item in (sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix) if item]
    try:
        import site

        raw_roots.extend(str(item) for item in site.getsitepackages())
    except (ImportError, AttributeError, OSError):
        pass
    roots: list[Path] = []
    for entry in raw_roots:
        resolved = _resolved_path(entry)
        if resolved is not None and resolved not in roots:
            roots.append(resolved)
    return tuple(roots)


def _django_app_configs() -> list[Any]:
    """返回已就绪 Django 应用注册表的 AppConfig 列表（缺失 / 未就绪 / 异常时返回空）。"""
    try:
        from django.apps import apps
    except ImportError:
        return []
    try:
        if not apps.ready:
            return []
        return list(apps.get_app_configs())
    except Exception:  # noqa: BLE001 动态宿主边界收集失败时降级为静态名单
        return []


def _django_host_boundary(runtime_roots: tuple[Path, ...]) -> tuple[set[str], list[str]]:
    """从 Django 应用注册表收集宿主顶层模块名与目录（跳过 venv 内的第三方已装应用）。"""
    modules: set[str] = set()
    roots: list[str] = []
    for config in _django_app_configs():
        name = str(getattr(config, "name", "") or "").strip()
        raw_path = getattr(config, "path", None)
        path = _resolved_path(raw_path) if raw_path else None
        if path is not None and any(_path_within(path, root) for root in runtime_roots):
            continue
        if name:
            modules.add(name.split(".", 1)[0])
        if path is not None:
            roots.append(str(path))
    return modules, roots


def _settings_config_directory(runtime_roots: tuple[Path, ...]) -> str | None:
    """当前 Django 配置模块所在目录（仅包目录且非测试档；无法安全判定返回 ``None``）。"""
    name = os.environ.get("DJANGO_SETTINGS_MODULE", "").strip()
    if not name:
        from common.settings_contract import django_settings_module

        name = django_settings_module()
    if "." not in name:
        return None
    if name.split(".", 1)[0] in {"tests", "test"}:
        return None
    module = sys.modules.get(name) or sys.modules.get(name.rsplit(".", 1)[0])
    file_path = getattr(module, "__file__", None)
    resolved_file = _resolved_path(file_path) if file_path else None
    directory = resolved_file.parent if resolved_file is not None else None
    if directory is None or directory.name in {"tests", "test"} or not (directory / "__init__.py").is_file():
        return None
    if any(_path_within(directory, root) for root in runtime_roots):
        return None
    return str(directory)


def host_import_boundary() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """收集宿主导入边界：静态保留名单 + Django 已装宿主应用顶层名 / 目录 + 内核与配置目录。

    不读取也不传递任何配置值；仅返回被禁模块顶层名与目录路径，供一次性 worker 拦截宿主导入。
    """
    runtime_roots = _runtime_roots()
    dynamic_modules, dynamic_roots = _django_host_boundary(runtime_roots)
    modules = set(BLOCKED_HOST_MODULES) | dynamic_modules
    candidates = [str(_COMMON_PACKAGE_DIR), _settings_config_directory(runtime_roots), *dynamic_roots]
    roots: list[str] = []
    for raw in candidates:
        if not raw:
            continue
        resolved = _resolved_path(raw)
        if resolved is None or any(_path_within(resolved, root) for root in runtime_roots):
            continue
        text = str(resolved)
        if text not in roots:
            roots.append(text)
    return tuple(sorted(modules)), tuple(roots)
