#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""runtime 插件进程内路由注册表（声明式 HTTP 路由分发）.

runtime 插件（inprocess 模式）经 ``PluginContext.register_route`` 把路由登记到进程级
:class:`RuntimeRouteRegistry`；请求经 ``server.middleware.RuntimePluginRouteMiddleware``
按注册顺序匹配 ``request.path`` 后分发到插件提供的处理器（普通 callable 或 DRF
APIView 类 / ``as_view()`` 结果）。

约定：

- ``pattern`` 是作用于 ``request.path`` 的正则字符串（须可编译且非空），
  ``match`` 使用 ``re.match`` 语义，需要整段匹配请自行写 ``^...$``；
- ``methods`` 为 ``None`` 表示全部方法，否则统一大写并限定在标准 HTTP 方法集合内；
- 同一 ``(pattern, methods)`` 重复登记 fail-fast（抛 :class:`RuntimeRouteError`），
  确需替换须显式 ``replace=True``（替换保持原注册位置）；
- ``match`` 按注册顺序返回首个命中且方法允许的路由；
- 所有读写加锁，返回值均为快照副本，外部修改不影响注册表。

本模块同时提供菜单节点规整 / 复制助手（``normalize_menu_nodes`` /
``build_menu_provider``）与上下文注册面实现（``register_context_*``），供
``PluginContext`` 委托，避免上下文模块超出文件行数门禁。
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from common.core.plugin.extension_points import ExtensionPointRegistry
from common.core.plugin.permissions import EXTENSION_REGISTER, ROUTE_REGISTER
from common.core.plugin.route_prefix import RuntimeRouteError, pattern_has_reserved_prefix
from common.core.plugin.standard_points import MENU_PROVIDER_POINT, restore_standard_point

if TYPE_CHECKING:
    from common.core.plugin.context import PluginContext

#: 允许登记的 HTTP 方法集合（统一大写）
_HTTP_METHODS: frozenset[str] = frozenset(
    {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE", "CONNECT"}
)

#: runtime 插件路由宿主保留前缀
RUNTIME_ROUTE_PREFIX = "/api/xadmin-ext"
_PACKAGE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")


def runtime_route_prefix(package_id: str) -> str:
    """返回插件 runtime 路由的宿主保留前缀（``/api/xadmin-ext/<package_id>/``）。"""

    if not isinstance(package_id, str) or not _PACKAGE_ID_PATTERN.match(package_id):
        raise RuntimeRouteError(f"非法插件 package_id：{package_id!r}（须匹配 ^[a-z][a-z0-9_-]*$）")
    return f"{RUNTIME_ROUTE_PREFIX}/{package_id}/"


def _validate_reserved_prefix(package_id: str, pattern: str) -> None:
    """校验插件路由 pattern 的每个顶层分支都以宿主保留前缀开头。"""

    prefix = runtime_route_prefix(package_id)
    if pattern_has_reserved_prefix(pattern, prefix):
        return
    raise RuntimeRouteError(
        f"插件路由 pattern 的每个分支都必须以宿主保留前缀 ^{prefix} 开头（避免与宿主路径冲突），收到 {pattern!r}"
    )


@dataclass(frozen=True)
class RouteRecord:
    """单条 runtime 路由的只读快照。"""

    pattern: str
    handler: Any
    methods: tuple[str, ...] | None = None
    package_id: str = ""
    name: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def allows(self, method: str) -> bool:
        """请求方法是否允许（``methods=None`` 表示全部方法）。"""
        return self.methods is None or str(method).upper() in self.methods


@dataclass(frozen=True)
class RouteMatch:
    """一次路由匹配结果（路由快照 + 正则命名捕获组）。"""

    route: RouteRecord
    kwargs: dict[str, Any]
    path: str
    method: str


def _normalize_methods(methods: Sequence[str] | None) -> tuple[str, ...] | None:
    """规整方法集合：None 表示全部方法；其余统一大写、校验并去重排序。"""
    if methods is None:
        return None
    if isinstance(methods, (str, bytes)) or not isinstance(methods, Iterable):
        raise RuntimeRouteError(f"methods 须为 HTTP 方法名序列或 None，收到 {methods!r}")
    normalized: set[str] = set()
    for item in methods:
        if not isinstance(item, str):
            raise RuntimeRouteError(f"非法 HTTP 方法：{item!r}")
        method = item.strip().upper()
        if method not in _HTTP_METHODS:
            raise RuntimeRouteError(f"非法 HTTP 方法：{item!r}")
        normalized.add(method)
    if not normalized:
        raise RuntimeRouteError("methods 不能为空序列（表示全部方法请传 None）")
    return tuple(sorted(normalized))


def _compile_pattern(pattern: str) -> re.Pattern[str]:
    """校验并编译路径正则（非空且可编译，否则抛 RuntimeRouteError）。"""
    if not isinstance(pattern, str) or not pattern.strip():
        raise RuntimeRouteError("pattern 必须是非空正则字符串")
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise RuntimeRouteError(f"非法路由正则 pattern {pattern!r}：{exc}") from exc


def _handler_label(handler: Any) -> str:
    """处理器的人类可读标识（describe 输出用，不含实现细节）。"""
    target = getattr(handler, "view_class", None) or handler
    qualname = getattr(target, "__qualname__", None) or type(target).__name__
    module = getattr(target, "__module__", "")
    return f"{module}.{qualname}" if module else str(qualname)


def _build_route(
    pattern: str,
    handler: Any,
    *,
    methods: Sequence[str] | None = None,
    package_id: str = "",
    name: str = "",
    metadata: Mapping[str, Any] | None = None,
) -> tuple[RouteRecord, re.Pattern[str]]:
    """校验入参并构造 (RouteRecord, 编译后的正则)。"""
    regex = _compile_pattern(pattern)
    if not callable(handler):
        raise TypeError(
            f"runtime 路由处理器必须可调用（callable 或带 as_view 的视图类），收到 {type(handler).__name__}"
        )
    if not isinstance(package_id, str):
        raise TypeError(f"package_id 必须是 str，收到 {type(package_id).__name__}")
    if not isinstance(name, str):
        raise TypeError(f"name 必须是 str，收到 {type(name).__name__}")
    if metadata is not None and not isinstance(metadata, Mapping):
        raise TypeError(f"metadata 必须是 mapping，收到 {type(metadata).__name__}")
    record = RouteRecord(
        pattern=pattern,
        handler=handler,
        methods=_normalize_methods(methods),
        package_id=package_id,
        name=name,
        metadata=dict(metadata or {}),
    )
    return record, regex


class RuntimeRouteRegistry:
    """线程安全的进程内 runtime 路由表（按注册顺序匹配）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: list[tuple[RouteRecord, re.Pattern[str]]] = []

    def _find_index(self, pattern: str, methods: tuple[str, ...] | None) -> int | None:
        for index, (record, _) in enumerate(self._entries):
            if record.pattern == pattern and record.methods == methods:
                return index
        return None

    def register(
        self,
        pattern: str,
        handler: Any,
        *,
        methods: Sequence[str] | None = None,
        package_id: str = "",
        name: str = "",
        metadata: Mapping[str, Any] | None = None,
        replace: bool = False,
        enforce_prefix: bool = False,
    ) -> RouteRecord:
        """登记一条路由并返回记录快照；同 ``(pattern, methods)`` 冲突默认 fail-fast。"""
        record, regex = _build_route(
            pattern,
            handler,
            methods=methods,
            package_id=package_id,
            name=name,
            metadata=metadata,
        )
        if enforce_prefix:
            _validate_reserved_prefix(package_id, record.pattern)
            regex = _compile_pattern(f"(?=^{re.escape(runtime_route_prefix(package_id))}){record.pattern}")
        with self._lock:
            index = self._find_index(record.pattern, record.methods)
            if index is not None:
                if not replace:
                    raise RuntimeRouteError(
                        f"路由冲突：pattern={record.pattern!r} methods={record.methods!r} 已登记（替换请显式 replace=True）"
                    )
                self._entries[index] = (record, regex)
            else:
                self._entries.append((record, regex))
        return record

    def match(self, path: str, method: str) -> RouteMatch | None:
        """按注册顺序匹配首个 pattern 命中且方法允许的路由（``re.match`` 语义）。"""
        method_upper = str(method).upper()
        with self._lock:
            entries = list(self._entries)
        for record, regex in entries:
            if not record.allows(method_upper):
                continue
            matched = regex.match(path)
            if matched is not None:
                return RouteMatch(route=record, kwargs=matched.groupdict(), path=path, method=method_upper)
        return None

    def discard(self, record: RouteRecord) -> bool:
        """按对象身份移除路由记录（撤销回调用，避免误删被替换后的新路由）。"""
        with self._lock:
            for index, (current, _) in enumerate(self._entries):
                if current is record:
                    del self._entries[index]
                    return True
        return False

    def unregister(self, package_id: str, pattern: str | None = None) -> int:
        """移除某插件（可选限定 pattern）的全部路由，返回移除数量。"""
        if not isinstance(package_id, str):
            raise RuntimeRouteError(f"package_id 必须是 str，收到 {type(package_id).__name__}")
        with self._lock:
            kept: list[tuple[RouteRecord, re.Pattern[str]]] = []
            removed = 0
            for record, regex in self._entries:
                if record.package_id == package_id and (pattern is None or record.pattern == pattern):
                    removed += 1
                else:
                    kept.append((record, regex))
            self._entries = kept
        return removed

    def unregister_route(self, package_id: str, pattern: str, methods: Sequence[str] | None = None) -> int:
        """按 ``(package_id, pattern, methods)`` 精确移除路由，返回移除数量。

        ``methods`` 与注册时同口径（``None`` 只匹配“全部方法”路由本身）；
        按 pattern 清空该插件全部方法路由请用 :meth:`unregister`。
        """
        normalized = _normalize_methods(methods)
        with self._lock:
            before = len(self._entries)
            self._entries = [
                (record, regex)
                for record, regex in self._entries
                if not (record.package_id == package_id and record.pattern == pattern and record.methods == normalized)
            ]
            return before - len(self._entries)

    def list_routes(self) -> list[RouteRecord]:
        """返回当前全部路由快照（注册顺序）。"""
        with self._lock:
            return [record for record, _ in self._entries]

    def describe(self) -> list[dict[str, Any]]:
        """返回 JSON 友好的路由描述列表（注册顺序）。"""
        return [
            {
                "pattern": record.pattern,
                "methods": list(record.methods) if record.methods is not None else None,
                "package_id": record.package_id,
                "name": record.name,
                "metadata": dict(record.metadata),
                "handler": _handler_label(record.handler),
            }
            for record in self.list_routes()
        ]

    def has_routes(self) -> bool:
        """是否已登记任何路由（中间件零开销旁路判断）。"""
        with self._lock:
            return bool(self._entries)

    def clear(self) -> None:
        """清空全部路由（测试隔离 / 重置用）。"""
        with self._lock:
            self._entries.clear()


_REGISTRY_LOCK = threading.RLock()
_DEFAULT_REGISTRY: RuntimeRouteRegistry | None = None


def get_runtime_route_registry() -> RuntimeRouteRegistry:
    """获取进程级 runtime 路由注册表（线程安全懒创建）。"""
    global _DEFAULT_REGISTRY
    with _REGISTRY_LOCK:
        if _DEFAULT_REGISTRY is None:
            _DEFAULT_REGISTRY = RuntimeRouteRegistry()
        return _DEFAULT_REGISTRY


def reset_runtime_routes() -> None:
    """清空进程级路由注册表（测试隔离用；单例对象身份不变）。"""
    with _REGISTRY_LOCK:
        if _DEFAULT_REGISTRY is not None:
            _DEFAULT_REGISTRY.clear()


def _copy_menu_value(value: Any) -> Any:
    """递归复制菜单节点值（dict / list 深拷贝，其余不可变值原样返回）。"""
    if isinstance(value, Mapping):
        return {key: _copy_menu_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_copy_menu_value(item) for item in value]
    return value


def _normalize_menu_node(raw: Any) -> dict[str, Any]:
    """校验并复制单个菜单节点（至少含非空 path 字符串与 mapping 类型 meta）。"""
    if not isinstance(raw, Mapping):
        raise RuntimeRouteError("菜单节点必须是映射（dict）")
    path, meta = raw.get("path"), raw.get("meta")
    if not isinstance(path, str) or not path:
        raise RuntimeRouteError("菜单节点缺少非空字符串 path")
    if not isinstance(meta, Mapping):
        raise RuntimeRouteError("菜单节点缺少映射类型 meta")
    node = {key: _copy_menu_value(value) for key, value in raw.items()}
    node["meta"] = {key: _copy_menu_value(value) for key, value in meta.items()}
    return node


def normalize_menu_nodes(menu_or_menus: Mapping[str, Any] | Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], ...]:
    """规整单个菜单节点或节点列表（校验 path / meta，返回深拷贝元组）。"""
    if isinstance(menu_or_menus, Mapping):
        items: Sequence[Any] = [menu_or_menus]
    elif isinstance(menu_or_menus, (list, tuple)):
        items = menu_or_menus
    else:
        raise RuntimeRouteError("菜单节点须为映射或映射列表")
    if not items:
        raise RuntimeRouteError("菜单节点列表不能为空")
    return tuple(_normalize_menu_node(item) for item in items)


def build_menu_provider(nodes: Sequence[Mapping[str, Any]]) -> Callable[..., list[dict[str, Any]]]:
    """构造 ``core.menu.provider`` 贡献：每次调用返回节点副本列表。"""
    frozen = tuple(_copy_menu_value(dict(node)) for node in nodes)

    def provider(user: Any = None, context: Any = None) -> list[dict[str, Any]]:
        return [_copy_menu_value(node) for node in frozen]

    return provider


def allocate_menu_contribution_id(
    extensions: ExtensionPointRegistry, package_id: str, sequence: int
) -> tuple[str, int]:
    """分配未占用的菜单贡献 id（``<package_id>.menu[.N]``），返回 ``(id, 下一个序号)``。"""
    base = f"{package_id}.menu"
    seq = sequence
    while True:
        candidate = base if seq == 0 else f"{base}.{seq}"
        if extensions.get(MENU_PROVIDER_POINT, candidate) is None:
            return candidate, seq + 1
        seq += 1


def _prepare_route_metadata(context: PluginContext, pattern: str, metadata: Any) -> Any:
    """规整路由元数据：校验 ``public`` / ``permission`` 并决定 ``requires_auth``。"""

    if metadata is not None and not isinstance(metadata, Mapping):
        return metadata
    data: dict[str, Any] = dict(metadata or {})
    raw_public = data.get("public", False)
    if not isinstance(raw_public, bool):
        raise RuntimeRouteError(f"路由 metadata.public 必须是布尔值，收到 {raw_public!r}")
    permission = data.get("permission")
    if permission is None:
        data.pop("permission", None)
    elif not isinstance(permission, str) or not permission.strip():
        raise RuntimeRouteError(f"路由 metadata.permission 必须是非空字符串，收到 {permission!r}")
    else:
        data["permission"] = permission.strip()
    if raw_public:
        runtime = getattr(getattr(context, "manifest", None), "runtime", None)
        if isinstance(runtime, Mapping):
            raw: Any = runtime.get("public_routes", runtime.get("publicRoutes", ()))
        else:
            raw = getattr(runtime, "public_routes", ())
        declared = tuple(str(item) for item in raw) if isinstance(raw, (tuple, list)) else ()
        if pattern not in declared:
            raise RuntimeRouteError(f"公开路由 {pattern!r} 必须在清单 runtime.publicRoutes 中声明")
        data["public"] = True
        data["requires_auth"] = False
    else:
        data["requires_auth"] = True
    return data


def register_context_route(
    context: PluginContext,
    pattern: str,
    handler: Any,
    methods: Sequence[str] | None = None,
    name: str = "",
    metadata: Mapping[str, Any] | None = None,
    replace: bool = False,
) -> RouteRecord:
    """``PluginContext.register_route`` 的实现（权限校验 + 登记 + 撤销回调 + 计数）。"""
    registry = get_runtime_route_registry()
    merged_metadata = _prepare_route_metadata(context, pattern, metadata)
    with context._permission(ROUTE_REGISTER):
        record = registry.register(
            pattern,
            handler,
            methods=methods,
            package_id=context.package_id,
            name=name,
            metadata=merged_metadata,
            replace=replace,
            enforce_prefix=True,
        )
    context._record_undo(lambda: registry.discard(record))
    context._count("routes")
    return record


def describe_runtime_routes() -> list[dict[str, Any]]:
    """返回进程级 runtime 路由表的只读 JSON 友好快照（注册顺序）。"""

    routes: list[dict[str, Any]] = []
    for record in get_runtime_route_registry().list_routes():
        metadata = dict(record.metadata)
        requires_auth = metadata.get("requires_auth") is not False
        public = metadata.get("public") is True and metadata.get("requires_auth") is False
        permission = metadata.get("permission")
        routes.append(
            {
                "pattern": record.pattern,
                "methods": list(record.methods) if record.methods is not None else None,
                "package_id": record.package_id,
                "name": record.name,
                "requires_auth": requires_auth,
                "public": public,
                "permission": permission if isinstance(permission, str) else "",
                "metadata": metadata,
            }
        )
    return routes


def _register_menu_provider(
    context: PluginContext,
    provider: Callable[..., Any],
    contribution_id: str | None,
    priority: int,
    replace: bool,
) -> str:
    restore_standard_point(context.extensions, MENU_PROVIDER_POINT)
    cid = contribution_id
    if cid is None:
        cid, context._menu_seq = allocate_menu_contribution_id(
            context.extensions, context.package_id, context._menu_seq
        )
    context.register_extension(MENU_PROVIDER_POINT, cid, provider, priority=priority, replace=replace)
    return cid


def register_context_menu(
    context: PluginContext,
    menu_or_menus: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    contribution_id: str | None = None,
    priority: int = 0,
    replace: bool = False,
) -> str:
    """``PluginContext.register_menu`` 的实现（规整节点并登记静态菜单提供方贡献）。"""
    with context._permission(EXTENSION_REGISTER):
        provider = build_menu_provider(normalize_menu_nodes(menu_or_menus))
        return _register_menu_provider(context, provider, contribution_id, priority, replace)


def register_context_menu_provider(
    context: PluginContext,
    provider: Callable[..., Any],
    contribution_id: str | None = None,
    priority: int = 0,
    replace: bool = False,
) -> str:
    """``PluginContext.register_menu_provider`` 的实现（登记 ``core.menu.provider`` 贡献）。"""
    with context._permission(EXTENSION_REGISTER):
        return _register_menu_provider(context, provider, contribution_id, priority, replace)
