#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""子进程模式插件的生命周期回调执行契约（宿主与子进程边界）.

``sandbox.mode == "subprocess"`` 时插件源码**永不导入宿主进程**：每次生命周期回调
都在独立子进程（:class:`SubprocessSandbox` / ``sandbox_worker.py``）中加载入口源码并
调用导出函数，天然具备硬超时 kill 与 POSIX 资源限制。

回调契约：

- 入口模块顶层可选导出 ``on_load`` / ``on_enable`` / ``on_disable`` / ``on_unload`` /
  ``handle_hook``；无入口文件或无对应回调视为成功（不派生多余子进程）；
- ``on_*`` 接收一个 JSON 友好的上下文 dict（``package_id`` / ``version`` /
  ``permissions`` / ``mode`` / ``path`` / ``metadata`` / ``manifest`` 摘要），
  无参函数按签名适配；``handle_hook(event, payload)`` 接收事件名与生命周期载荷；
- ``register(ctx)`` 为进程内模式专属（子进程模式无法向宿主注册扩展点 / 服务 / 能力），
  子进程模式不调用它；需要注册能力的插件应使用 ``inprocess`` 模式；
- 回调抛错或超时返回失败结果，由生命周期管理器清理并置 ``failed`` 或回滚旧版本。
"""

from __future__ import annotations

import ast
import json
import types
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from common.core.plugin.context import sandbox_policy_from_manifest
from common.core.plugin.lifecycle_errors import PluginLoadError
from common.core.plugin.lifecycle_worker import PersistentPluginWorker
from common.core.plugin.sandbox import SandboxPolicy, SandboxResult

if TYPE_CHECKING:
    from common.core.plugin.context import PluginContext
    from common.core.plugin.lifecycle_models import PluginDescriptor, PluginRecord
    from common.core.plugin.sandbox import SandboxManager

#: 入口模块可导出的生命周期 / 钩子函数名（注册序）
KNOWN_CALLBACKS = ("register", "on_load", "on_enable", "on_disable", "on_unload", "handle_hook")
#: 子进程模式实际调用的回调（``register`` 不支持）
SUBPROCESS_CALLBACKS = ("on_load", "on_enable", "on_disable", "on_unload", "handle_hook")


def _defined_names(text: str, filename: str) -> tuple[str, ...]:
    tree = ast.parse(text, filename=filename)
    found: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(node.name)
        elif isinstance(node, ast.Assign):
            found.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            found.add(node.target.id)
    return tuple(name for name in KNOWN_CALLBACKS if name in found)


def probe_entry_callbacks(package_id: str, entry_file: Path | None) -> tuple[str, ...]:
    """预检入口源码（不执行）并返回其声明的回调名；读取 / 语法错误抛 ``PluginLoadError``。"""

    if entry_file is None:
        return ()
    path = Path(entry_file)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PluginLoadError(package_id, f"无法读取插件入口模块 {path}：{exc}", stage="resolve") from exc
    try:
        return _defined_names(text, str(path))
    except SyntaxError as exc:
        raise PluginLoadError(package_id, f"插件入口模块 {path} 语法错误：{exc}", stage="resolve") from exc


def defined_callbacks(package_id: str, entry_file: Path | None) -> tuple[str, ...]:
    """读取入口源码声明的回调名（文件不存在视为无回调；语法错误抛 ``PluginLoadError``）。"""

    if entry_file is None:
        return ()
    path = Path(entry_file)
    if not path.is_file():
        return ()
    return probe_entry_callbacks(package_id, path)


def _json_safe(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, default=str))
    except (TypeError, ValueError):
        return {}


def build_context_payload(descriptor: PluginDescriptor, *, root: Path | None = None) -> dict[str, Any]:
    """构造传给子进程回调的只读上下文快照（JSON 友好；视为只读，不提供宿主能力）。"""

    manifest = descriptor.manifest
    policy = sandbox_policy_from_manifest(manifest)
    payload: dict[str, Any] = {
        "package_id": descriptor.package_id,
        "version": descriptor.version,
        "permissions": list(getattr(manifest, "permissions", ()) or ()),
        "mode": "subprocess",
        "path": str(root if root is not None else descriptor.path),
        "metadata": _json_safe(dict(descriptor.metadata or {})),
        "manifest": {
            "id": getattr(manifest, "id", descriptor.package_id),
            "name": getattr(manifest, "name", ""),
            "version": getattr(manifest, "version", descriptor.version),
            "kind": getattr(manifest, "kind", ""),
            "description": getattr(manifest, "description", ""),
            "requires": list(getattr(manifest, "requires", ()) or ()),
            "backend": {"apps": list(getattr(getattr(manifest, "backend", None), "apps", ()) or ())},
        },
        "sandbox": {"mode": policy.mode, "timeout_ms": policy.timeout_ms},
    }
    return cast("dict[str, Any]", _json_safe(payload))


def effective_module_root(record: PluginRecord) -> Path:
    """当前版本回调应使用的插件根目录（快照回退时指向物化快照目录）。"""

    snapshot_dir = record.snapshot_dir
    module_file = record.module_file
    if snapshot_dir is not None and module_file is not None:
        try:
            if Path(module_file).resolve().is_relative_to(Path(snapshot_dir).resolve()):
                return Path(snapshot_dir)
        except OSError:
            pass
    return record.descriptor.path


def invoke_lifecycle_callback(
    *,
    sandbox_manager: SandboxManager,
    descriptor: PluginDescriptor,
    entry_file: Path | None,
    module_root: Path | None,
    name: str,
    policy: SandboxPolicy,
    args: Sequence[Any] | None = None,
    adapt_arity: bool = True,
) -> SandboxResult | None:
    """按源码在子进程执行插件回调；无入口文件 / 无对应回调返回 ``None``。"""

    if entry_file is None:
        return None
    path = Path(entry_file)
    if not path.is_file():
        return None
    if name not in defined_callbacks(descriptor.package_id, path):
        return None
    payload = build_context_payload(descriptor)
    call_args = list(args) if args is not None else [payload]
    root = Path(module_root) if module_root is not None else Path(descriptor.path)
    return sandbox_manager.execute_subprocess(
        descriptor.package_id,
        name,
        None,
        policy=policy,
        module_file=str(path),
        module_root=str(root),
        args=call_args,
        adapt_arity=adapt_arity,
    )


def defined_subprocess_callbacks(package_id: str, entry_file: Path | None) -> tuple[str, ...]:
    """入口源码声明的子进程生命周期回调（不含 ``register``；读取 / 语法错误向上抛）。"""

    if entry_file is None:
        return ()
    names = defined_callbacks(package_id, Path(entry_file))
    return tuple(name for name in names if name in SUBPROCESS_CALLBACKS)


def ensure_record_worker(
    record: PluginRecord,
    descriptor: PluginDescriptor,
    entry_file: Path | None,
    module_root: Path | None,
    policy: SandboxPolicy,
) -> PersistentPluginWorker | None:
    """确保记录的持久 worker 存活并已加载入口；无入口返回 ``None``。"""
    if entry_file is None:
        return None
    root = Path(module_root) if module_root is not None else Path(descriptor.path)
    worker = record.worker
    if not isinstance(worker, PersistentPluginWorker):
        worker = PersistentPluginWorker(descriptor.package_id, policy)
        record.worker = worker
    worker.ensure_started(module_file=Path(entry_file), module_root=root, policy=policy)
    record.status.worker = worker.info()
    return worker


def sync_record_worker(record: PluginRecord) -> None:
    """把当前 worker 状态同步到状态快照（JSON 友好）。"""
    worker = record.worker
    if isinstance(worker, PersistentPluginWorker):
        record.status.worker = worker.info()


def ensure_callback_worker(
    record: PluginRecord,
    descriptor: PluginDescriptor,
    context: PluginContext,
    entry_file: Path | None,
    module_root: Path | None = None,
) -> PersistentPluginWorker | None:
    """子进程模式声明了生命周期回调时确保持久 worker 已加载入口（无回调不派生进程）。"""
    if sandbox_policy_from_manifest(descriptor.manifest).mode != "subprocess" or entry_file is None:
        return None
    if not defined_subprocess_callbacks(descriptor.package_id, entry_file):
        return None
    root = Path(module_root) if module_root is not None else effective_module_root(record)
    return ensure_record_worker(record, descriptor, entry_file, root, context.sandbox_policy)


def stop_record_worker(record: PluginRecord, *, drop: bool = False) -> None:
    """停止记录的持久 worker 并同步状态；``drop=True`` 时丢弃句柄（下次重新创建）。"""
    worker = record.worker
    if isinstance(worker, PersistentPluginWorker):
        try:
            worker.shutdown()
        finally:
            record.status.worker = worker.info()
    if drop:
        record.worker = None
        if not isinstance(worker, PersistentPluginWorker):
            record.status.worker = {}


def run_subprocess_hook(record: PluginRecord, payload: dict[str, Any]) -> SandboxResult | None:
    """在持久 worker 执行插件 ``handle_hook(event, payload)``（无回调 / 无活跃 worker 返回 ``None``）。"""

    context = record.context
    module_file = record.module_file
    if context is None or module_file is None:
        return None
    worker = record.worker
    if not isinstance(worker, PersistentPluginWorker) or not worker.alive:
        return None
    if "handle_hook" not in worker.callbacks:
        return None
    result = worker.call("handle_hook", [payload.get("hook"), dict(payload)], adapt_arity=True)
    context.sandbox_manager.record_subprocess_result(record.descriptor.package_id, result)
    sync_record_worker(record)
    return result


def exported_callback_names(
    descriptor: PluginDescriptor,
    module_file: Path | None,
    module: types.ModuleType | None,
) -> tuple[str, ...]:
    """状态快照中展示的回调清单（子进程按源码预检，进程内按模块可调用属性）。"""

    if sandbox_policy_from_manifest(descriptor.manifest).mode == "subprocess":
        if module_file is None:
            return ()
        try:
            return defined_callbacks(descriptor.package_id, Path(module_file))
        except PluginLoadError:
            return ()
    return tuple(name for name in KNOWN_CALLBACKS if callable(getattr(module, name, None)))
