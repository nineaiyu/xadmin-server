#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""种子行归属的清单声明口径：字段树 / 字段白名单 / 配置键 / 字典。

归属判定先查清单声明（``config_keys`` / ``dict_codes``），未声明的按平台层渐进收口；
字段树按向上找到的根名 ``app.model`` 判给该 app，字段白名单跟随其 ``menu`` 的归属。
本模块只产出 ``pk → 归属`` 映射与未声明清单，不改变任何装载行为。
"""

from collections.abc import Sequence
from typing import Any

from .types import LEVEL_ERROR, PLATFORM, Problem, SeedManifest

# 三方模型所属 app：字段树归平台层，且不产出「未声明清单」提示
THIRD_PARTY_MODEL_APPS = ("django_celery_beat",)


def _dict_owner_map(rows: Sequence[Any], declared: dict[str, str]) -> tuple[dict[str, str], set[str]]:
    """字典归属：按**根分组**判定，返回 ``(pk → 归属, 未声明归属的编码集合)``。

    字典是「根分组 + 子项」两级结构，逐行判定会把同一个组拆到两个层（子项 code 与
    根 code 不同）。因此先向上找到根分组，再查清单声明；行自身 code 命中时以自身为准
    （扁平无分组字典）。
    """

    by_pk = {row["pk"]: row for row in rows}

    def root_code(row: Any) -> str:
        current = row
        seen: set[str] = set()
        while current.get("fields", {}).get("parent"):
            parent_pk = current["fields"]["parent"]
            if parent_pk in seen:
                break
            seen.add(parent_pk)
            parent = by_pk.get(parent_pk)
            if parent is None:
                break
            current = parent
        return str(current.get("fields", {}).get("code") or "")

    owners: dict[str, str] = {}
    undeclared: set[str] = set()
    for row in rows:
        code = str(row.get("fields", {}).get("code") or "")
        owner = declared.get(code) or declared.get(root_code(row))
        if owner:
            owners[row["pk"]] = owner
        else:
            owners[row["pk"]] = PLATFORM
            undeclared.add(code)
    return owners, undeclared


def _field_rows_by_pk(field_rows: Sequence[Any]) -> dict[str, Any]:
    return {row["pk"]: row for row in field_rows}


def _root_name(row: Any, by_pk: dict[str, Any]) -> str:
    current = row
    seen: set[str] = set()
    while current.get("fields", {}).get("parent"):
        parent_pk = current["fields"]["parent"]
        if parent_pk in seen:
            break
        seen.add(parent_pk)
        parent = by_pk.get(parent_pk)
        if parent is None:
            break
        current = parent
    return str(current.get("fields", {}).get("name") or "")


def _field_owners(
    field_rows: Sequence[Any],
    manifests: dict[str, SeedManifest],
) -> tuple[dict[str, str], tuple[str, ...]]:
    """字段树归属：根名 ``app.model`` → 该 app；``*`` / 未声明应用 → 平台层。"""

    by_pk = _field_rows_by_pk(field_rows)
    owners: dict[str, str] = {}
    undeclared: set[str] = set()
    for row in field_rows:
        root = _root_name(row, by_pk)
        app = root.split(".", 1)[0] if "." in root and not root.startswith("*") else ""
        if app and app in manifests:
            owners[row["pk"]] = app
        else:
            owners[row["pk"]] = PLATFORM
            if app and app not in THIRD_PARTY_MODEL_APPS:
                undeclared.add(app)
    return owners, tuple(sorted(undeclared))


def _grant_owners(
    grant_rows: Sequence[Any],
    menu_owner: dict[str, str],
) -> tuple[dict[str, str], list[Problem]]:
    """字段白名单跟随其权限点/菜单的归属；菜单缺失是硬错误（引用悬空）。"""

    owners: dict[str, str] = {}
    problems: list[Problem] = []
    for row in grant_rows:
        menu_pk = row.get("fields", {}).get("menu")
        owner = menu_owner.get(menu_pk) if menu_pk else None
        if owner is None:
            problems.append(
                Problem(
                    LEVEL_ERROR,
                    "GRANT_MENU_MISSING",
                    f"字段白名单 {row['pk']} 指向的菜单 {menu_pk} 不存在于种子中",
                )
            )
            continue
        owners[row["pk"]] = owner
    return owners, problems


def _declared_map(manifests: dict[str, SeedManifest], attr: str) -> dict[str, str]:
    """汇总各 app 声明的 ``config_keys`` / ``dict_codes``（值 → 应用）。

    同一项被多个应用声明时先到先得；重复声明本身应由清单校验暴露。
    """

    declared: dict[str, str] = {}
    for app, manifest in manifests.items():
        for item in getattr(manifest, attr):
            declared.setdefault(item, app)
    return declared


def _declared_owners(
    rows: Sequence[Any],
    field_name: str,
    declared: dict[str, str],
) -> tuple[dict[str, str], tuple[str, ...]]:
    """按清单声明的键/编码归属；未声明的记入待归属清单（默认平台层）。"""

    owners: dict[str, str] = {}
    undeclared: set[str] = set()
    for row in rows:
        value = str(row.get("fields", {}).get(field_name) or "")
        owner = declared.get(value)
        if owner:
            owners[row["pk"]] = owner
        else:
            owners[row["pk"]] = PLATFORM
            undeclared.add(value)
    return owners, tuple(sorted(undeclared))
