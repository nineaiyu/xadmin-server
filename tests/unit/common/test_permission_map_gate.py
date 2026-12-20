# -*- coding: utf-8 -*-
"""声明式权限码 ``permission_map`` 巡检门禁。

规则（与 ``docs/architecture/permission.md`` §2.4 同口径）：

1. 只有 URLconf 实际注册、且非空声明 ``permission_map`` 的视图类进入检查；
2. 声明 key 必须是该视图真实存在的 action：标准 CRUD 六动作，或视图上可调用的
   同名方法 / ``view_cls.actions`` / ``get_extra_actions()`` 可识别；非 ViewSet
   （无 action 路由语义）不允许声明 ``permission_map``；
3. 声明值必须是非空字符串或非空字符串元组，且不含空串；
4. 每个声明权限码必须存在于各层菜单种子（``seeds/menu.json`` 与 ``loadjson/menu.json``）
   的权限点 ``name`` 集合中——静态读 JSON，不依赖数据库；``system/seeds/menu.json``
   只是其中一层，身份/岗位等权限点归属各自应用种子。

运行期权限点口径：demo 示例 app 的权限点由 ``seed_demo_book`` 运行期注入（非 JSON
种子），插件运行期权限点也不在内核种子集合内；如未来有视图声明这类非种子码，须在
``RUNTIME_PERMISSION_CODE_EXEMPT`` 登记豁免与原因（当前应无）。
"""

import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from django.conf import settings
from django.urls import get_resolver
from django.urls.resolvers import URLPattern, URLResolver
from rest_framework.viewsets import ViewSetMixin

#: 标准 CRUD action（DRF 默认路由映射到的方法名）。
CRUD_ACTIONS = frozenset({"list", "create", "retrieve", "update", "partial_update", "destroy"})

#: JSON 种子中 ``Menu.menu_type`` 的权限点枚举值（``Menu.MenuChoices.PERMISSION``）。
PERMISSION_MENU_TYPE = 2

#: 非 JSON 种子权限码豁免：权限码 -> 原因（当前无；新增须写清运行期来源）。
RUNTIME_PERMISSION_CODE_EXEMPT: dict[str, str] = {}

_IGNORED_SEED_PARTS = {".venv", "node_modules", "_delete", "dist"}


def _iter_patterns(patterns: list[Any], namespace: str = "") -> Iterator[tuple[str, Any]]:
    for entry in patterns:
        if isinstance(entry, URLResolver):
            prefix = f"{namespace}{entry.pattern}" if namespace else str(entry.pattern)
            yield from _iter_patterns(entry.url_patterns, prefix)
        elif isinstance(entry, URLPattern):
            yield namespace, entry.callback


def registered_view_classes() -> set[type]:
    """URLconf 中注册的全部视图类（ViewSet / APIView 均含 ``cls`` 属性）。"""
    classes: set[type] = set()
    for _namespace, callback in _iter_patterns(get_resolver().url_patterns):
        cls = getattr(callback, "cls", None)
        if isinstance(cls, type):
            classes.add(cls)
    return classes


def declared_permission_maps() -> dict[str, tuple[type, Mapping[str, Any]]]:
    """声明了非空 ``permission_map`` 的注册视图：``"模块.类名" -> (视图类, 声明表)``。"""
    declared: dict[str, tuple[type, Mapping[str, Any]]] = {}
    for view_cls in registered_view_classes():
        permission_map = getattr(view_cls, "permission_map", None)
        if isinstance(permission_map, Mapping) and permission_map:
            label = f"{view_cls.__module__}.{view_cls.__qualname__}"
            declared[label] = (view_cls, permission_map)
    return declared


def seed_permission_names() -> set[str]:
    """各层菜单种子中权限点 ``name`` 的静态集合（不读数据库）。"""
    root = Path(settings.PROJECT_DIR)
    seed_files = [path for path in root.rglob("seeds/menu.json") if not _IGNORED_SEED_PARTS & set(path.parts)]
    seed_files.append(root / "loadjson/menu.json")
    names: set[str] = set()
    for path in seed_files:
        if not path.exists():
            continue
        for row in json.loads(path.read_text(encoding="utf-8")):
            fields = row.get("fields", {}) if isinstance(row, Mapping) else {}
            name = fields.get("name")
            if fields.get("menu_type") == PERMISSION_MENU_TYPE and isinstance(name, str) and name:
                names.add(name)
    return names


def _view_extra_action_names(view_cls: type) -> set[str]:
    get_extra_actions = getattr(view_cls, "get_extra_actions", None)
    if not callable(get_extra_actions):
        return set()
    return {str(getattr(action, "__name__", "")) for action in get_extra_actions() if getattr(action, "__name__", "")}


def _is_known_action(view_cls: type, action: str) -> bool:
    if action in CRUD_ACTIONS:
        return True
    if action in _view_extra_action_names(view_cls):
        return True
    actions = getattr(view_cls, "actions", None)
    if isinstance(actions, Mapping) and action in actions:
        return True
    return callable(getattr(view_cls, action, None))


def _iter_codes(value: Any) -> tuple[list[str], list[str]]:
    """拆出声明值里的权限码与类型错误（只接受非空字符串 / 非空字符串元组）。"""
    if isinstance(value, str):
        return ([value] if value.strip() else []), ([] if value.strip() else ["空字符串"])
    if isinstance(value, tuple):
        if not value:
            return [], ["空元组"]
        codes: list[str] = []
        errors: list[str] = []
        for item in value:
            if not isinstance(item, str) or not item.strip():
                errors.append(f"元组含非法元素 {item!r}")
            else:
                codes.append(item)
        return codes, errors
    return [], [f"值类型非法 {type(value).__name__}"]


def test_declared_action_keys_are_real_actions() -> None:
    problems: list[str] = []
    for label, (view_cls, permission_map) in sorted(declared_permission_maps().items()):
        is_viewset = issubclass(view_cls, ViewSetMixin)
        for action in permission_map:
            if not isinstance(action, str) or not action.strip():
                problems.append(f"{label} action={action!r}（action 名为空或非字符串）")
                continue
            if not is_viewset:
                problems.append(f"{label} action={action}（非 ViewSet 无 action，不允许声明 permission_map）")
                continue
            if not _is_known_action(view_cls, action):
                problems.append(f"{label} action={action}（不是该视图的真实 action）")
    assert not problems, "permission_map 声明了不存在的 action：\n" + "\n".join(problems)


def test_declared_values_are_well_formed() -> None:
    problems: list[str] = []
    for label, (_view_cls, permission_map) in sorted(declared_permission_maps().items()):
        for action, value in sorted(permission_map.items()):
            codes, errors = _iter_codes(value)
            if errors:
                problems.append(f"{label} action={action}（{'; '.join(errors)}）")
            for code in codes:
                if code != code.strip():
                    problems.append(f"{label} action={action}={code!r}（权限码含首尾空白）")
    assert not problems, "permission_map 声明值类型非法：\n" + "\n".join(problems)


def test_declared_codes_exist_in_seeds() -> None:
    names = seed_permission_names()
    assert names, "未读取到任何菜单种子权限点，种子路径口径异常"
    exempt_stale = sorted(
        code for code in RUNTIME_PERMISSION_CODE_EXEMPT if not RUNTIME_PERMISSION_CODE_EXEMPT[code].strip()
    )
    assert not exempt_stale, f"运行期权限码豁免必须写明原因：{exempt_stale}"

    missing: list[str] = []
    for label, (_view_cls, permission_map) in sorted(declared_permission_maps().items()):
        for action, value in sorted(permission_map.items()):
            codes, _errors = _iter_codes(value)
            for code in codes:
                if code in names or code in RUNTIME_PERMISSION_CODE_EXEMPT:
                    continue
                missing.append(
                    f"{label} action={action}={code}（不存在于 system/seeds/menu.json 及各应用 seeds/menu.json）"
                )
    assert not missing, "permission_map 声明了种子中不存在的权限码：\n" + "\n".join(missing)
