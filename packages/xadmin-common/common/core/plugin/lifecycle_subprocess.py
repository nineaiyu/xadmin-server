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
- 声明式注册：``on_load`` / ``on_enable`` 可返回
  ``{"extensions": [...], "capabilities": [...], "events": [...]}`` 声明，宿主解析后经
  :class:`PluginContext` 注册**代理**（扩展点贡献 / 能力 / 事件订阅），权限不足按生命周期
  失败处理；代理被调用时经持久 worker 的 ``invoke`` JSON-RPC 执行入口模块导出的同名顶层
  函数，每次调用受清单 ``sandbox.timeoutMs`` 约束，参数与返回值必须 JSON 可序列化
  （不可序列化值按 ``default=str`` 处理）；事件订阅代理把领域事件转为
  ``{"name", "payload", "version", "source"}`` 字典传给插件 handler，投递失败由事件总线隔离；
- 运行期宿主 API：worker 注入 ``xadmin_host`` 代理模块，插件可在回调中同步调用宿主
  （``emit_event`` / ``register_extension`` / ``provide_capability`` / ``get_config``），
  宿主经 :mod:`lifecycle_host_api` 在自身进程校验权限并执行（注册随 ``context.cleanup()``
  自动撤销）；同一 worker 宿主回调执行期间禁止重入调用；
- ``register(ctx)`` 仍为进程内模式专属（子进程模式不调用它，也没有可直接操作的
  ``ctx`` 对象）；需要注册扩展点 / 能力 / 事件订阅的子进程插件改用上述声明返回；
- 回调抛错或超时返回失败结果，由生命周期管理器清理并置 ``failed`` 或回滚旧版本。
"""

from __future__ import annotations

import ast
import json
import threading
import types
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from common.core.capability import get_capability_record
from common.core.events import DomainEvent, list_event_handlers, unregister_event_handler
from common.core.plugin.context import sandbox_policy_from_manifest
from common.core.plugin.lifecycle_declarations import parse_contribution_declarations as parse_contribution_declarations
from common.core.plugin.lifecycle_errors import PluginLoadError, PluginState
from common.core.plugin.lifecycle_worker import PersistentPluginWorker, PersistentWorkerError
from common.core.plugin.sandbox import SandboxPolicy, SandboxResult

if TYPE_CHECKING:
    from common.core.plugin.context import PluginContext
    from common.core.plugin.lifecycle_models import PluginDescriptor, PluginRecord
    from common.core.plugin.sandbox import SandboxManager

#: 入口模块可导出的生命周期 / 钩子函数名（注册序）
KNOWN_CALLBACKS = (
    "register",
    "on_load",
    "on_enable",
    "on_disable",
    "on_unload",
    "on_activate",
    "on_deactivate",
    "handle_hook",
)
#: 子进程模式实际调用的回调（``register`` 不支持）
SUBPROCESS_CALLBACKS = (
    "on_load",
    "on_enable",
    "on_disable",
    "on_unload",
    "on_activate",
    "on_deactivate",
    "handle_hook",
)
#: 返回值可携带声明式注册（扩展点贡献 / 能力 / 事件订阅）的子进程回调
DECLARATION_CALLBACKS = ("on_load", "on_enable")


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
    cleanup: bool = False,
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
        cleanup=cleanup,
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
    *,
    context: PluginContext | None = None,
) -> PersistentPluginWorker | None:
    """确保记录的持久 worker 存活并已加载入口；无入口返回 ``None``。"""
    if entry_file is None:
        return None
    root = Path(module_root) if module_root is not None else Path(descriptor.path)
    worker = record.worker
    if not isinstance(worker, PersistentPluginWorker):
        worker = PersistentPluginWorker(descriptor.package_id, policy)
        record.worker = worker
    # 延迟导入避免与本模块的循环依赖；启动前绑定宿主 API 处理器（模块顶层导入期即可发起 host_call）
    from common.core.plugin.lifecycle_host_api import bind_host_call_handler

    bind_host_call_handler(record, worker, context)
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
    return ensure_record_worker(record, descriptor, entry_file, root, context.sandbox_policy, context=context)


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


#: 无管理器记录（测试 / 独立记录）时的按需重拉串行锁
_FALLBACK_RELAUNCH_LOCK = threading.RLock()


def relaunch_record_worker(record: PluginRecord, *, kind: str, function: str) -> PersistentPluginWorker:
    """按需单飞重拉记录的持久 worker（加载当前插件版本，复用管理器单插件锁）.

    仅在 worker 不存在或已死亡时启动新 worker；并发调用在锁内复查，只重拉一次。失败抛
    ``RuntimeError``（调用方转为明确错误 / 事件隔离），不静默丢弃。
    """
    package_id = record.descriptor.package_id
    module_file = record.module_file
    context = record.context
    if module_file is None or context is None:
        raise RuntimeError(
            f"插件 {package_id} 的持久 worker 不可用（已禁用、未启动或上下文不可用），"
            f"且无法按需重拉，无法调用{kind}函数 {function}"
        )
    manager = getattr(record, "manager", None)
    lock_scope = (
        manager._plugin_lock_scope(package_id)  # noqa: SLF001 复用 load 路径的单插件串行锁
        if manager is not None and callable(getattr(manager, "_plugin_lock_scope", None))
        else _FALLBACK_RELAUNCH_LOCK
    )
    with lock_scope:
        current = record.worker
        if isinstance(current, PersistentPluginWorker) and current.alive:
            return current
        root = effective_module_root(record)
        try:
            worker = ensure_record_worker(
                record,
                record.descriptor,
                module_file,
                root,
                context.sandbox_policy,
                context=context,
            )
        except BaseException as exc:  # noqa: BLE001 重拉失败统一转明确错误（含 SystemExit）
            record.status.restart_count = int(getattr(record.status, "restart_count", 0) or 0) + 1
            raise RuntimeError(f"插件 {package_id} 的持久 worker 不可用，按需重拉失败：{exc}") from exc
        if worker is None or not worker.alive:
            raise RuntimeError(f"插件 {package_id} 的持久 worker 不可用，按需重拉后仍未存活")
        record.status.restart_count = int(getattr(record.status, "restart_count", 0) or 0) + 1
        sync_record_worker(record)
        return worker


def _worker_function_proxy(record: PluginRecord, function: str, *, kind: str) -> Callable[..., Any]:
    """构造经当前记录持久 worker 调用插件顶层函数的宿主代理（worker 死亡时按需重拉）."""

    package_id = record.descriptor.package_id

    def proxy(*args: Any, **kwargs: Any) -> Any:
        worker = record.worker
        if not isinstance(worker, PersistentPluginWorker) or not worker.alive:
            worker = relaunch_record_worker(record, kind=kind, function=function)
        call_kwargs = dict(kwargs)
        # 扩展点调用方会向声明了 context/**kwargs 的 provider 透传宿主上下文对象；
        # 跨进程只走 JSON 协议，宿主对象不可序列化，统一丢弃（插件函数需要的数据走参数）。
        call_kwargs.pop("context", None)
        try:
            return worker.invoke(function, args=list(args), kwargs=call_kwargs)
        except PersistentWorkerError as exc:
            raise RuntimeError(str(exc)) from exc

    proxy.__name__ = function
    proxy.__qualname__ = f"plugin_worker_proxy_{package_id}_{function}"
    return proxy


def _event_payload(event: Any) -> Any:
    """把事件总线传入的领域事件转为 JSON 友好字典（非 ``DomainEvent`` 原样返回）。"""
    if not isinstance(event, DomainEvent):
        return event
    return {
        "name": event.name,
        "payload": event.payload,
        "version": event.version,
        "source": event.source,
    }


def _event_handler_proxy(record: PluginRecord, function: str) -> Callable[..., Any]:
    """构造事件订阅代理：事件对象转字典后经持久 worker 调用入口顶层函数。"""
    proxy = _worker_function_proxy(record, function, kind="事件")

    def handler(event: Any) -> Any:
        return proxy(_event_payload(event))

    handler.__name__ = proxy.__name__
    handler.__qualname__ = proxy.__qualname__
    handler.__dict__["_xadmin_plugin_package"] = record.descriptor.package_id
    return handler


def _active_event_proxy(package_id: str, event_name: str) -> Callable[..., Any] | None:
    """查找当前事件上由该插件声明的代理（重复应用时用于幂等判定与覆盖替换）。"""
    for registration in list_event_handlers(event_name):
        handler = registration.handler
        if getattr(handler, "_xadmin_plugin_package", None) == package_id:
            return handler
    return None


def apply_declaration_payload(
    record: PluginRecord,
    context: PluginContext,
    payload: Any,
    *,
    stage: str,
) -> dict[str, int]:
    """解析子进程回调返回的声明并注册宿主代理（``on_load`` 覆盖缓存，``on_enable`` 合并）。"""
    package_id = record.descriptor.package_id
    extensions, capabilities, events = parse_contribution_declarations(package_id, payload)
    previous_extensions = dict(record.declared_extensions)
    previous_capabilities = dict(record.declared_capabilities)
    previous_events = dict(record.declared_events)
    if stage == "on_load":
        record.declared_extensions = dict(extensions)
        record.declared_capabilities = dict(capabilities)
        record.declared_events = dict(events)
    else:
        record.declared_extensions.update(extensions)
        record.declared_capabilities.update(capabilities)
        record.declared_events.update(events)
    counts = {"extensions": 0, "capabilities": 0, "events": 0}
    if stage == "on_load" and record.status.state is PluginState.DISABLED:
        return counts
    for key, item in record.declared_extensions.items():
        existing = context.extensions.get(item["point_id"], item["contribution_id"])
        if existing is not None and key not in extensions:
            continue
        if existing is not None and previous_extensions.get(key) == item:
            continue
        replace = item["replace"] or (existing is not None and getattr(existing, "package", "") == package_id)
        context.register_extension(
            item["point_id"],
            item["contribution_id"],
            _worker_function_proxy(record, item["handler"], kind="扩展点"),
            priority=item["priority"],
            version=item["version"],
            metadata=item["metadata"],
            replace=replace,
        )
        counts["extensions"] += 1
    for name, item in record.declared_capabilities.items():
        previous = get_capability_record(name)
        if previous is not None and name not in capabilities:
            continue
        if previous is not None and previous_capabilities.get(name) == item:
            continue
        replace = item["replace"] or (previous is not None and previous.package == package_id)
        context.provide_capability(
            name,
            _worker_function_proxy(record, item["provider"], kind="能力"),
            version=item["version"],
            replace=replace,
            metadata=item["metadata"],
        )
        counts["capabilities"] += 1
    for event_name, item in record.declared_events.items():
        active = _active_event_proxy(package_id, event_name)
        if active is not None and event_name not in events:
            continue
        if active is not None and previous_events.get(event_name) == item:
            continue
        if active is not None:
            unregister_event_handler(event_name, active)
        context.on_event(
            event_name,
            _event_handler_proxy(record, item["handler"]),
            priority=item["priority"],
        )
        counts["events"] += 1
    return counts
