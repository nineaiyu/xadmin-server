#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""子 action 权限口径注册表（权限点元数据化）。

历史问题：``IsAuthenticated._resolve_menu_pk`` 用硬编码 URL 后缀 if 分支维护
「哪些子 action 与父级 list 权限同口径」——每加一个这类 action 都要改权限核心类，
且声明（modelset 装饰器）与消费（permission.py）两处手工同步。

现在：action 声明处直接用本模块的装饰器登记口径，权限核心按注册表消费，
双向零手工同步；二开 ViewSet 的新增子 action 同样只声明、不改核心。

两档语义（与历史行为一一对应）：
- ``shared_list_action``：请求 URL 剥掉该后缀后按父级 list 权限解析
  （无独立权限点概念）。历史硬编码：search-columns / suggestions /
  available-forms / user-options。
- ``parent_fallback_action``：优先按自身权限点解析（角色显式绑定了
  ``api/xxx/import-data$`` 这类路径时生效），未绑定时回退父级 list / create。
  历史硬编码：export|import-(data|async|validate|headers)。
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

# 后缀登记表（存 url_path，不含斜杠；运行期编译为 $ 锚定正则）
SHARED_LIST_SUFFIXES: set[str] = set()
PARENT_FALLBACK_SUFFIXES: set[str] = set()

#: 对象级详情动作：权限点 path 中的正则主键组（``(?P<pk>[^/.]+)``）只允许覆盖这些动作。
#: 自定义单段 action（export-data / import-data / recycle 等）必须持有自己的权限点，
#: 否则「只看详情」的权限会被当作 pk 段覆盖进来（详情读 ⇒ 全表导出）。
DETAIL_ACTIONS = frozenset({"retrieve", "update", "partial_update", "destroy"})


def pattern_covers_action(pattern: str, action: Any, url: str) -> bool:
    """正则型权限点是否允许覆盖当前视图动作。

    把请求末段替换为哨兵后权限点仍命中，说明该权限点是「通配主键组」吞掉了
    这一整段（详情权限 ``.../(?P<pk>[^/.]+)$`` 命中 ``/user/export-data``）；
    此时只有对象级详情动作可以放行。带子资源字面量段的动作权限
    （``.../(?P<pk>[^/.]+)/approve$``、``...(status|metrics)$``）替换末段后
    不再命中，不受影响。
    """
    if not action or action in DETAIL_ACTIONS or "(" not in pattern:
        return True
    from common.core.url_inventory import permission_path_matches

    probe = f"{str(url).rsplit('/', 1)[0]}/__xadmin_action_probe__"
    return not permission_path_matches(pattern, probe)


@dataclass(frozen=True)
class SharedPermissionSpec:
    """同一 ``path+method`` 登记多个权限码时的声明：主权限点优先级 + 字段面分组。

    - ``priority``：运行时选主权限点的稳定顺序（未列出的码按码名排序兜底）；
    - ``field_groups``：写入侧字段隔离（``权限码 -> 字段集合``），由视图在提交时消费；
    - ``path``/``method``：完整权限路径（不含前导斜杠，``$`` 可省略）。
    """

    path: str
    method: str
    priority: tuple[str, ...] = ()
    field_groups: Callable[[Any], dict[str, set[str]]] | None = None


#: 声明注册表：同一 ``(path, method)`` 的唯一事实源，新增共享端点只需在视图声明处登记。
#: ``common.core.permission.SHARED_PERMISSION_PRIORITY`` 仅保留「URLconf 尚未装载」时的
#: 离线扫描兜底；注册表可以比兜底表更全，两者重叠项由守护测试锁定一致。
SHARED_PERMISSION_REGISTRY: dict[tuple[str, str], SharedPermissionSpec] = {}


def normalize_shared_path(path: str) -> str:
    """权限路径归一：去前导斜杠 / 尾部 ``$`` / 尾斜杠（与种子 path 同口径）。"""
    return str(path or "").strip().lstrip("/").removesuffix("$").rstrip("/")


def register_shared_permission(spec: SharedPermissionSpec) -> None:
    """登记共享端点声明；同一 (path, method) 的冲突声明直接失败（声明面唯一）。"""
    key = (normalize_shared_path(spec.path), spec.method.upper())
    existing = SHARED_PERMISSION_REGISTRY.get(key)
    if existing is not None and existing != spec:
        raise ValueError(f"duplicate shared permission declaration: {key}")
    SHARED_PERMISSION_REGISTRY[key] = SharedPermissionSpec(
        path=key[0], method=key[1], priority=tuple(spec.priority), field_groups=spec.field_groups
    )


def shared_permissions(
    *,
    path: str,
    methods: Mapping[str, Sequence[str]],
    field_groups: Mapping[str, Callable[[Any], dict[str, set[str]]]] | None = None,
) -> Callable[[Any], Any]:
    """ViewSet 类装饰器：按 HTTP 方法声明主权限点优先级（继承 action 同样适用）。

    用法::

        @shared_permissions(
            path="api/settings/basic",
            methods={"GET": ("retrieve:SettingBasic", "retrieve:SettingWatermark")},
            field_groups={"PATCH": build_field_groups},
        )
        class BasicSettingViewSet(...): ...
    """
    groups = dict(field_groups or {})

    def decorator(view_class: Any) -> Any:
        for method, priority in methods.items():
            register_shared_permission(
                SharedPermissionSpec(
                    path=path,
                    method=method,
                    priority=tuple(priority),
                    field_groups=groups.get(method.upper()),
                )
            )
        view_class.shared_permission_path = normalize_shared_path(path)
        return view_class

    return decorator


def shared_permission(
    *,
    path: str,
    method: str,
    priority: Sequence[str] = (),
    field_groups: Callable[[Any], dict[str, set[str]]] | None = None,
) -> Callable[[Any], Any]:
    """``@action`` 方法装饰器：声明该 action 的共享路径 / 主权限点 / 字段面分组。"""

    def decorator(func: Any) -> Any:
        register_shared_permission(
            SharedPermissionSpec(path=path, method=method, priority=tuple(priority), field_groups=field_groups)
        )
        return func

    return decorator


def shared_priority(path: str, method: str) -> tuple[str, ...] | None:
    """注册表优先的优先级查询；未声明返回 ``None``（调用方回退历史兜底表）。"""
    spec = SHARED_PERMISSION_REGISTRY.get((normalize_shared_path(path), str(method or "").upper()))
    return spec.priority if spec is not None else None


def shared_field_groups(view: Any, method: str) -> dict[str, set[str]]:
    """按视图当前请求路径 + 方法取字段面分组（未声明返回空字典）。"""
    request = getattr(view, "request", None)
    path = getattr(request, "path", "")
    spec = SHARED_PERMISSION_REGISTRY.get((normalize_shared_path(path), str(method or "").upper()))
    if spec is None or spec.field_groups is None:
        return {}
    return spec.field_groups(view)


# 编译缓存：注册表只在模块导入期（URLconf 装载前）变化，按规模失效即可
_shared_list_cache: tuple[int, re.Pattern[str] | None] = (-1, None)
_parent_fallback_cache: tuple[int, re.Pattern[str] | None] = (-1, None)


def register_shared_list(url_path: str) -> None:
    """登记「与父级 list 权限同口径」的子 action 后缀。"""
    SHARED_LIST_SUFFIXES.add(url_path.strip("/"))


def register_parent_fallback(url_path: str) -> None:
    """登记「自身权限点优先、父级 list/create 兜底」的子 action 后缀。"""
    PARENT_FALLBACK_SUFFIXES.add(url_path.strip("/"))


# 框架默认口径（静态兜底层，与历史硬编码正则完全等价）：
# 注册表由装饰器在视图模块导入时填充——不经过 URL 解析的调用方（单测直调
# has_permission、离线扫描器）读不到装饰器副作用，正则必须始终包含这批历史口径。
# 若框架 action 的 url_path 改名，test_permission_meta 的默认口径守护会失败提醒同步。
FRAMEWORK_SHARED_LIST = frozenset({"search-columns", "suggestions", "available-forms", "user-options"})
FRAMEWORK_PARENT_FALLBACK = frozenset(
    {
        "export-data",
        "export-async",
        "export-validate",
        "export-headers",
        "import-data",
        "import-async",
        "import-validate",
        "import-headers",
    }
)


def _compiled_suffixes(
    suffixes: frozenset[str], cache: tuple[int, re.Pattern[str] | None]
) -> tuple[int, re.Pattern[str] | None]:
    if cache[0] != len(suffixes):
        pattern = re.compile(r"/(?:" + "|".join(sorted(suffixes)) + r")$") if suffixes else None
        cache = (len(suffixes), pattern)
    return cache


def shared_list_pattern() -> re.Pattern[str] | None:
    """shared_list 后缀的 ``/xxx$`` 匹配正则（剥离 URL 尾部后缀用）。"""
    global _shared_list_cache
    effective = FRAMEWORK_SHARED_LIST | SHARED_LIST_SUFFIXES
    _shared_list_cache = _compiled_suffixes(effective, _shared_list_cache)
    return _shared_list_cache[1]


def parent_fallback_pattern() -> re.Pattern[str] | None:
    """parent_fallback 后缀的 ``/xxx$`` 匹配正则。"""
    global _parent_fallback_cache
    effective = FRAMEWORK_PARENT_FALLBACK | PARENT_FALLBACK_SUFFIXES
    _parent_fallback_cache = _compiled_suffixes(effective, _parent_fallback_cache)
    return _parent_fallback_cache[1]


def _registering_action(register: Any, **action_kwargs: Any) -> Any:
    """DRF ``@action`` 的登记变体：按 url_path（缺省由方法名派生，与 DRF 同规则）登记后转发。"""
    from rest_framework.decorators import action

    def decorator(func: Any) -> Any:
        # DRF 的缺省 url_path 就是方法名本身（不替换下划线，见 rest_framework.decorators.action）：
        # 这里必须同规则，否则注册表登记 search-columns 而路由实际是 search_columns，
        # 后缀不被剥离 → 该端点对非超管恒 403。
        url_path = action_kwargs.get("url_path") or func.__name__
        register(url_path)
        return action(**action_kwargs)(func)

    return decorator


def shared_list_action(**action_kwargs: Any) -> Any:
    """``@shared_list_action(methods=..., detail=False, url_path=...)``：
    声明即登记为「与父级 list 权限同口径」。"""
    return _registering_action(register_shared_list, **action_kwargs)


def parent_fallback_action(**action_kwargs: Any) -> Any:
    """``@parent_fallback_action(...)``：声明即登记为「自身权限点优先、父级兜底」。"""
    return _registering_action(register_parent_fallback, **action_kwargs)


# ---- 读写同权（多方法单权限码）声明消费 ----
# 运行时兄弟方法回退只对本表编译出的路由生效；未声明的多方法 action 一律 fail-closed
# （读权限码不得经回退提权为写权限码）。声明源即各 app declarations.py 的
# ``shared_method_paths``（与 permission_sync 同一数据面，进程内静态）。
@lru_cache(maxsize=1)
def _rw_shared_patterns() -> tuple[tuple[re.Pattern[str], frozenset[str]], ...]:
    """编译各 app 声明的「读写同权」路由表（``shared_method_paths``，进程内静态）。"""
    from common.core.declarations import discover_app_declarations, merge_app_declarations

    try:
        merged = merge_app_declarations(discover_app_declarations())
    except Exception:  # noqa: BLE001 声明不可用时一律不回退（读码不得提权为写码）
        return ()
    patterns: list[tuple[re.Pattern[str], frozenset[str]]] = []
    for route, methods in merged.shared_method_paths.items():
        try:
            patterns.append((re.compile(str(route)), frozenset(str(m).upper() for m in methods)))
        except re.error:
            continue
    return tuple(patterns)


def rw_shared_declared(url: str, method: str) -> bool:
    """该 URL+方法是否属于 app 声明的「读写同权」多方法端点。"""
    stripped = str(url).lstrip("/")
    return any(
        pattern.fullmatch(stripped) is not None and method in methods for pattern, methods in _rw_shared_patterns()
    )
