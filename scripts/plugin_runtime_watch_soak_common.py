#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件 watcher 浸泡脚本的共享辅助（临时根 / 插件源 / 等待 / 统计口径）.

供暖身单进程脚本与多进程子进程复用，避免 bootstrap、临时目录清理与指标口径分叉。
只依赖标准库；涉及 devtools / Django 的导入均延迟到环境变量与 ``sys.path`` 就绪之后。
"""

from __future__ import annotations

import json
import os
import resource
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ID = "soak_plugin"
WATCHER_THREAD_NAME = "xadmin-plugin-runtime-watcher"
MODULE_PREFIX = "_xadmin_runtime_plugin_"


def ensure_sys_path() -> None:
    """把仓库根与工作区成员源码目录加入 ``sys.path``（容器内不依赖外部 PYTHONPATH）."""

    candidates = [REPO_ROOT, *sorted((REPO_ROOT / "packages").glob("*"))]
    for path in reversed(candidates):
        text = str(path)
        if path.is_dir() and text not in sys.path:
            sys.path.insert(0, text)


def configure_environment(root: Path) -> None:
    """在导入 Django 前固定环境变量，避免服务端启动期自动拉起全局 watcher."""

    os.environ["XADMIN_PLUGIN_RUNTIME_WATCH"] = "0"
    os.environ["XADMIN_PLUGIN_RUNTIME_DIR"] = str(root)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "server.settings")


def setup_django() -> None:
    ensure_sys_path()
    import django

    django.setup()


def plugin_source(value: str) -> str:
    """生成最小运行时插件入口（注册一个 ``core.search.provider`` 搜索贡献）."""

    return (
        "\n".join(
            [
                f"VALUE = {value!r}",
                "",
                "def register(ctx):",
                "    ctx.register_extension(",
                "        'core.search.provider',",
                "        f'{ctx.package_id}.search',",
                "        lambda query, context=None: [{'value': f'{VALUE}:{query}'}],",
                "        priority=0,",
                "        replace=True,",
                "    )",
                "",
                "def on_enable(ctx):",
                "    pass",
            ]
        )
        + "\n"
    )


def write_plugin_source(root: Path, plugin_dir: Path, value: str) -> None:
    """原子替换 ``plugin.py``，避免轮询线程读到写了一半的文件."""

    tmp = root / ".soak-plugin.tmp"
    tmp.write_text(plugin_source(value), encoding="utf-8")
    os.replace(tmp, plugin_dir / "plugin.py")


def write_manifest(plugin_dir: Path) -> None:
    plugin_dir.mkdir(parents=True, exist_ok=True)
    data = {
        "schemaVersion": 2,
        "id": PLUGIN_ID,
        "name": "Soak Plugin",
        "version": "1.0.0",
        "kind": "third-party",
        "permissions": ["service.register", "extension.register", "event.subscribe", "capability.register"],
    }
    (plugin_dir / "xadmin.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def prepare_root(root: Path) -> Path:
    from devtools.services.plugin_runtime_store import write_state

    plugin_dir = root / PLUGIN_ID
    write_manifest(plugin_dir)
    write_plugin_source(root, plugin_dir, "v0")
    write_state(root, [PLUGIN_ID])
    return plugin_dir


def search_values(host: Any, query: str = "q") -> list[str]:
    """读取 ``core.search.provider`` 扩展点当前返回值（无贡献时为空列表）."""

    report = host.manager.extension_registry.call("core.search.provider", query)
    values: list[str] = []
    for batch in report.results:
        for item in batch:
            if isinstance(item, dict):
                values.append(str(item.get("value", "")))
    return values


def wait_until(predicate: Any, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


def wait_value(host: Any, version: str, timeout: float) -> bool:
    return wait_until(lambda: search_values(host) == [f"{version}:q"], timeout)


def module_count() -> int:
    return sum(1 for name in sys.modules if name.startswith(MODULE_PREFIX))


def watcher_thread_count() -> int:
    return sum(1 for thread in threading.enumerate() if thread.name == WATCHER_THREAD_NAME and thread.is_alive())


def peak_memory_mb() -> float:
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS 的 ru_maxrss 单位是字节，Linux 是 KiB
    peak = raw / (1024 * 1024) if sys.platform == "darwin" else raw / 1024
    return round(float(peak), 2)


def record_failure(stats: dict[str, Any], cycle: int, reason: str) -> None:
    stats["failures"] = int(stats["failures"]) + 1
    samples: list[str] = stats["failure_samples"]
    if len(samples) < 10:
        samples.append(f"cycle {cycle}: {reason}")


def cleanup_root(root: Path, remove_root: bool) -> bool:
    from devtools.services.plugin_runtime_store import state_file

    try:
        if remove_root:
            shutil.rmtree(root)
        else:
            plugin_dir = root / PLUGIN_ID
            if plugin_dir.exists():
                shutil.rmtree(plugin_dir)
            for path in (state_file(root), root / ".soak-plugin.tmp"):
                if path.exists():
                    path.unlink()
    except OSError:
        return False
    return True


def resolve_root(raw: str) -> tuple[Path, bool]:
    if not raw:
        return Path(tempfile.mkdtemp(prefix="xadmin-plugin-soak-")), True
    root = Path(raw).expanduser().resolve()
    if root.exists() and not root.is_dir():
        raise ValueError(f"--dir 不是目录：{root}")
    created = not root.exists()
    root.mkdir(parents=True, exist_ok=True)
    return root, created
