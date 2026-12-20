#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""扩展点数据类型、校验辅助与版本适配包装（扩展点公共契约）.

从 ``extension_points`` 拆出以控制单文件行数：注册表、插件上下文与标准点目录共用
这些类型与校验函数；``common.core.plugin.extension_points`` 继续再导出同名符号，
外部导入路径保持不变。
"""

import inspect
import json
import re
import threading
import weakref
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

from common.core.plugin.route_prefix import RuntimeRouteError

_POINT_ID_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")
_CONTRIBUTION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.:-]*$")
_VERSION_RE = re.compile(r"^\d+(?:\.\d+)*$")
_ERROR_POLICIES = frozenset({"isolate", "collect", "fail"})
_STABILITIES = frozenset({"stable", "experimental", "internal"})
_OPTIONAL_KEYS = ("version", "priority", "package", "metadata", "replace")


class ExtensionPointError(ValueError):
    """扩展点注册 / 校验 / 调用错误（可携带稳定 ``code``）。"""

    def __init__(self, message: str, code: str | None = None, *, reason: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.reason = reason


@dataclass(frozen=True)
class ExtensionPointSpec:
    """已定义扩展点的不可变声明（版本 / 分类 / 说明 / 异常策略 / 元数据）。"""

    point_id: str
    version: str = "1"
    category: str = ""
    description: str = ""
    error_policy: str = "isolate"
    metadata: Mapping[str, Any] = field(default_factory=dict)
    stability: str = "experimental"

    def __post_init__(self) -> None:
        _validate_stability(self.stability)


@dataclass(frozen=True)
class ExtensionContribution:
    """扩展点贡献的不可变登记记录（含适配器包装后的 provider）。"""

    point_id: str
    contribution_id: str
    provider: Callable[..., Any]
    version: str = "1"
    priority: int = 0
    package: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExtensionFailure:
    """单个贡献调用失败的结构化记录。"""

    contribution_id: str
    error_type: str
    message: str


@dataclass(frozen=True)
class ExtensionCallReport:
    """扩展点一次调用的聚合报告（结果 / 失败 / 降级 / 跳过数）。"""

    point_id: str
    results: tuple[Any, ...] = ()
    failures: tuple[ExtensionFailure, ...] = ()
    degraded: bool = False
    skipped: int = 0


@dataclass
class _Entry:
    """注册表内部条目：贡献 + 登记序 + 未适配的原始提供方。"""

    contribution: ExtensionContribution
    sequence: int
    original_provider: Callable[..., Any]


class RevisionMixin:
    """内容修订号（单调递增）：贡献 / 适配器 / 清空等变更入口调用 ``_bump_revision``。"""

    _lock: Any
    _revision: int = 0

    @property
    def revision(self) -> int:
        with self._lock:
            return self._revision

    def _bump_revision(self) -> None:
        self._revision += 1


def _validate_id(value: Any, label: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        raise ExtensionPointError(f"{label} {value!r} invalid", f"invalid_{label}")
    return value


def _validate_point_id(value: Any) -> str:
    return _validate_id(value, "point_id", _POINT_ID_RE)


def _validate_contribution_id(value: Any) -> str:
    return _validate_id(value, "contribution_id", _CONTRIBUTION_ID_RE)


def _validate_version(value: Any) -> str:
    return _validate_id(value, "version", _VERSION_RE)


def _validate_stability(value: Any) -> str:
    if not isinstance(value, str) or value not in _STABILITIES:
        raise ExtensionPointError(f"invalid stability {value!r}", "invalid_stability")
    return value


def _validate_metadata(metadata: Any) -> dict[str, Any]:
    if metadata is None:
        return {}
    if not isinstance(metadata, Mapping):
        raise TypeError(f"extension metadata must be a mapping, got {type(metadata).__name__}")
    return dict(metadata)


def _major(version: str) -> int:
    return int(version.split(".", 1)[0])


def _wrap_adapter(provider: Callable[..., Any], adapter: Callable[..., Any]) -> Callable[..., Any]:
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        return adapter(provider, *args, **kwargs)

    setattr(wrapped, "__wrapped__", provider)  # noqa: B010 动态附加 __wrapped__ 供 inspect.signature 追踪原始签名
    return wrapped


#: 菜单节点允许字段白名单（动态提供方 / 静态注册共用）
MENU_NODE_ALLOWED_FIELDS = frozenset(
    {"name", "pk", "path", "component", "meta", "parent", "children", "count", "rank", "redirect"}
)
MENU_NODE_MAX_DEPTH = 8
MENU_NODE_META_MAX_BYTES = 16384
_MENU_COMPONENT_RE = re.compile(r"^[A-Za-z0-9_./@-]+$")
_SIGNATURE_CACHE_LOCK = threading.RLock()
_ACCEPTS_CONTEXT_CACHE: weakref.WeakKeyDictionary[Callable[..., Any], bool] = weakref.WeakKeyDictionary()
_ACCEPTS_CONTRIBUTION_ID_CACHE: weakref.WeakKeyDictionary[Callable[..., Any], bool] = weakref.WeakKeyDictionary()


def _compute_accepts_context(provider: Callable[..., Any]) -> bool:
    try:
        params = inspect.signature(provider).parameters.values()
        return any(p.name == "context" or p.kind is inspect.Parameter.VAR_KEYWORD for p in params)
    except (TypeError, ValueError):
        return False


def _compute_accepts_contribution_id(executor: Callable[..., Any]) -> bool:
    try:
        return any(param.name == "contribution_id" for param in inspect.signature(executor).parameters.values())
    except (TypeError, ValueError):
        return False


def _cached_callable_flag(
    cache: weakref.WeakKeyDictionary[Callable[..., Any], bool],
    callback: Callable[..., Any],
    compute: Callable[[Callable[..., Any]], bool],
) -> bool:
    try:
        with _SIGNATURE_CACHE_LOCK:
            if callback in cache:
                return cache[callback]
    except TypeError:
        return compute(callback)
    result = compute(callback)
    try:
        with _SIGNATURE_CACHE_LOCK:
            cache[callback] = result
    except TypeError:
        pass
    return result


def _accepts_context(provider: Callable[..., Any]) -> bool:
    return _cached_callable_flag(_ACCEPTS_CONTEXT_CACHE, provider, _compute_accepts_context)


def _accepts_contribution_id(executor: Callable[..., Any]) -> bool:
    return _cached_callable_flag(_ACCEPTS_CONTRIBUTION_ID_CACHE, executor, _compute_accepts_contribution_id)


def _check_menu_path_text(value: str) -> None:
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise RuntimeRouteError(f"非法菜单节点 path {value!r}：不得含控制字符")
    if "\\" in value or "?" in value or "#" in value or "://" in value:
        raise RuntimeRouteError(f"非法菜单节点 path {value!r}：不得含反斜杠 / 查询 / 片段 / URL scheme")
    if any(part == ".." for part in value.split("/")):
        raise RuntimeRouteError(f"非法菜单节点 path {value!r}：不得含 .. 段")


def _validate_menu_path(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise RuntimeRouteError("菜单节点 path 必须是非空字符串")
    if not value.startswith("/") or value.startswith("//"):
        raise RuntimeRouteError(f"非法菜单节点 path {value!r}：须以单个 / 开头")
    _check_menu_path_text(value)
    decoded = unquote(value)
    if decoded != value:
        if decoded.startswith("//"):
            raise RuntimeRouteError(f"非法菜单节点 path {value!r}：编码后不得以 // 开头")
        _check_menu_path_text(decoded)
    return value


def _validate_menu_component(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise RuntimeRouteError("菜单节点 component 必须是非空字符串")
    decoded = unquote(value)
    if value != "LAYOUT" and (".." in value or ".." in decoded or _MENU_COMPONENT_RE.match(value) is None):
        raise RuntimeRouteError(f"非法菜单节点 component {value!r}")
    return value


def _validate_menu_meta(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise RuntimeRouteError("菜单节点 meta 必须是映射（dict）")
    try:
        payload = json.dumps(dict(value), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise RuntimeRouteError(f"菜单节点 meta 必须可 JSON 序列化：{exc}") from exc
    if len(payload.encode("utf-8")) > MENU_NODE_META_MAX_BYTES:
        raise RuntimeRouteError("菜单节点 meta 超过大小限制")
    decoded = json.loads(payload)
    if not isinstance(decoded, dict):
        raise RuntimeRouteError("菜单节点 meta 必须是映射（dict）")
    return decoded


def _validate_menu_parent(value: Any) -> Any:
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        parent: dict[str, Any] = {}
        for key in ("pk", "name"):
            if key in value:
                item = value[key]
                if item is not None and not isinstance(item, (str, int)):
                    raise RuntimeRouteError(f"菜单节点 parent.{key} 类型非法")
                parent[key] = item
        return parent
    raise RuntimeRouteError("菜单节点 parent 类型非法")


def _validate_menu_int(value: Any, label: str) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise RuntimeRouteError(f"菜单节点 {label} 必须是整数或 null")
    return value


def _normalize_menu_node_fields(raw: Mapping[str, Any], depth: int, *, reject_unknown: bool) -> dict[str, Any]:
    if depth > MENU_NODE_MAX_DEPTH:
        raise RuntimeRouteError("菜单节点嵌套深度超过上限")
    unknown = set(raw) - MENU_NODE_ALLOWED_FIELDS
    if unknown and reject_unknown:
        raise RuntimeRouteError(f"菜单节点含不支持的字段：{sorted(str(item) for item in unknown)}")
    node: dict[str, Any] = {"path": _validate_menu_path(raw.get("path")), "meta": _validate_menu_meta(raw.get("meta"))}
    for key in ("name", "pk", "redirect"):
        if key in raw:
            value = raw[key]
            if value is not None and (not isinstance(value, str) or not value):
                raise RuntimeRouteError(f"菜单节点 {key} 必须是非空字符串")
            if key == "redirect" and value is not None:
                _validate_menu_path(value)
            node[key] = value
    if raw.get("component") is not None:
        node["component"] = _validate_menu_component(raw["component"])
    if "parent" in raw:
        node["parent"] = _validate_menu_parent(raw["parent"])
    if "rank" in raw:
        node["rank"] = _validate_menu_int(raw["rank"], "rank")
    if "count" in raw:
        node["count"] = _validate_menu_int(raw["count"], "count")
    children = raw.get("children")
    if children is not None:
        if not isinstance(children, (list, tuple)):
            raise RuntimeRouteError("菜单节点 children 必须是节点列表")
        node["children"] = [
            _normalize_menu_node_fields(child, depth + 1, reject_unknown=reject_unknown) for child in children
        ]
    return node


def normalize_menu_nodes(menu_or_menus: Mapping[str, Any] | Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], ...]:
    """静态菜单注册规整：严格白名单 / path / component / meta / 深度校验，非法抛 ``RuntimeRouteError``。"""
    if isinstance(menu_or_menus, Mapping):
        items: Sequence[Any] = [menu_or_menus]
    elif isinstance(menu_or_menus, (list, tuple)):
        items = menu_or_menus
    else:
        raise RuntimeRouteError("菜单节点须为映射或映射列表")
    if not items:
        raise RuntimeRouteError("菜单节点列表不能为空")
    normalized: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            raise RuntimeRouteError("菜单节点必须是映射（dict）")
        normalized.append(_normalize_menu_node_fields(item, 0, reject_unknown=True))
    return tuple(normalized)


def sanitize_menu_node(raw: Any, depth: int = 0) -> dict[str, Any] | None:
    """动态菜单节点规整：过滤未知字段并补默认值；非法节点返回 ``None`` 由调用方跳过。"""
    if not isinstance(raw, Mapping):
        return None
    try:
        node = _normalize_menu_node_fields(raw, depth, reject_unknown=False)
    except RuntimeRouteError:
        return None
    name = str(node.get("name") or node["path"])
    node["name"] = name
    node["pk"] = str(node.get("pk") or name)
    node["component"] = node.get("component") or "LAYOUT"
    node.setdefault("parent", None)
    if "children" in node:
        node["count"] = len(node["children"])
    return node
