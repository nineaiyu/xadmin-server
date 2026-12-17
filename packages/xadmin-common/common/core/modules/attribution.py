#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""菜单行的模块归属标注（菜单管理页展示用）。

归属口径与运行期裁剪同源（见 ``gate.compute_hidden_menu_pks``）：

1. 菜单/目录行 ``name`` 命中模块声明的菜单根 → 该模块，整棵子树继承；
2. 其余权限点行按模块权限前缀（``permissions`` + ``routes`` 派生，段边界匹配）
   归属；
3. 都不命中的行无归属（核心/平台菜单返回空）。

标注只读、不参与运行期裁剪判定；同时给出「当前进程生效态（enabled）」与
「保存后的待生效态（desired_enabled）」，供管理页区分已停用与待重启生效。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from .gate import _prefix_regex, permission_prefixes_of
from .registry import all_module_specs, desired_modules, resolve_modules
from .specs import MENU_TYPE_PERMISSION

#: 菜单行归属计算的输入形态：(pk, parent_id, menu_type, name, path)
MenuRow = tuple[Any, Any, Any, Any, Any]


def _owner_maps(specs: Iterable[Any]) -> tuple[dict[str, str], tuple[tuple[re.Pattern[str], str], ...]]:
    """模块声明 → （菜单根 name → 模块 id，权限点前缀正则 → 模块 id）映射。"""

    by_name: dict[str, str] = {}
    patterns: list[tuple[re.Pattern[str], str]] = []
    for spec in specs:
        for name in spec.menus:
            by_name.setdefault(str(name), spec.id)
        prefixes = permission_prefixes_of((spec,))
        if prefixes:
            patterns.append((re.compile(_prefix_regex(prefixes)), spec.id))
    return by_name, tuple(patterns)


def attribute_menu_rows(rows: Iterable[MenuRow], specs: Iterable[Any] | None = None) -> dict[str, str]:
    """计算每行菜单的归属模块 id（键为 ``str(pk)``，只返回有归属的行）。

    纯函数：不访问数据库与进程缓存，便于单测直接验证归属口径。
    """

    spec_list = list(all_module_specs() if specs is None else specs)
    row_list = list(rows)
    by_name, patterns = _owner_maps(spec_list)

    row_info: dict[Any, tuple[Any, Any, Any, Any]] = {}
    children: dict[Any, list[Any]] = {}
    for pk, parent_id, menu_type, name, path in row_list:
        row_info[pk] = (parent_id, menu_type, name, path)
        children.setdefault(parent_id, []).append(pk)

    owner: dict[Any, str] = {}
    queue: list[Any] = []
    for pk, (_parent_id, _menu_type, name, _path) in row_info.items():
        module_id = by_name.get(str(name))
        if module_id:
            owner[pk] = module_id
            queue.append(pk)

    # 子树继承：命中菜单根的后代（菜单/目录/权限点）跟随根模块
    while queue:
        current = queue.pop()
        for child in children.get(current, ()):
            if child not in owner:
                owner[child] = owner[current]
                queue.append(child)

    # 权限点前缀兜底：不依赖菜单挂载位置（与运行期隐藏口径一致）
    for pk, (_parent_id, menu_type, _name, path) in row_info.items():
        if pk in owner or menu_type != MENU_TYPE_PERMISSION or not path:
            continue
        for pattern, module_id in patterns:
            if pattern.match(str(path)):
                owner[pk] = module_id
                break

    return {str(pk): module_id for pk, module_id in owner.items()}


def menu_module_info_map(rows: Iterable[MenuRow], specs: Iterable[Any] | None = None) -> dict[str, dict[str, Any]]:
    """菜单行归属 → 前端展示所需的模块信息（含生效态与待生效态）。"""

    spec_list = list(all_module_specs() if specs is None else specs)
    owners = attribute_menu_rows(rows, spec_list)
    resolution = resolve_modules()
    desired = desired_modules()
    labels = {spec.id: spec.label for spec in spec_list}
    return {
        pk: {
            "id": module_id,
            "label": labels.get(module_id, module_id),
            "enabled": module_id in resolution.enabled,
            "desired_enabled": module_id in desired.enabled,
        }
        for pk, module_id in owners.items()
    }
