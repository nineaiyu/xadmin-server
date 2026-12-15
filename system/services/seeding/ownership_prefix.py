#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""菜单归属的前缀判定：URL 前缀索引、权限点归属与页面众数归属。

URL 前缀来自各 app 在 ``manifest.json`` 声明的 ``url_prefixes``，按**最长前缀匹配**
判权限点归属；页面菜单取其权限点子节点的归属众数（单一应用占比 ≥ 80% 才判给该应用，
否则留平台层，避免跨应用父子引用被拆坏）；目录菜单一律平台层。
"""

from collections.abc import Sequence
from typing import Any

from .types import LEVEL_ERROR, LEVEL_WARNING, PLATFORM, Problem, SeedManifest

MENU_TYPE_DIRECTORY = 0
MENU_TYPE_PAGE = 1
MENU_TYPE_PERMISSION = 2

# 单一应用占比达到该阈值才把页面判给该应用（否则留平台层）
PAGE_MAJORITY_RATIO = 0.8


def _normalize_prefix(prefix: str) -> str:
    value = prefix.strip().strip("/")
    return f"{value}/" if value else ""


def _normalize_path(path: str) -> str:
    return path.strip().lstrip("/").rstrip("$").strip()


def _prefix_index(manifests: dict[str, SeedManifest]) -> tuple[tuple[str, str], ...]:
    entries = []
    for app, manifest in manifests.items():
        for prefix in manifest.url_prefixes:
            normalized = _normalize_prefix(prefix)
            if normalized:
                entries.append((normalized, app))
    # 最长前缀优先：api/system/ 与 api/system/ai/ 并存时命中更具体的一条。
    # 同前缀被两个应用声明时先到先得（按清单声明顺序），冲突由
    # :func:`prefix_conflicts` 在校验期报 error，不在分配时猜。
    return tuple(sorted(entries, key=lambda item: len(item[0]), reverse=True))


def prefix_conflicts(manifests: dict[str, SeedManifest]) -> list[tuple[str, tuple[str, ...]]]:
    """同一 URL 前缀被多个应用声明：``[(前缀, (应用...)), ...]``。

    前缀是权限点归属的唯一判据，同前缀双声明会让权限点归属随清单声明顺序漂移，
    必须由人工收敛（改名或收窄前缀），不能靠先到先得静默通过。
    """

    owners: dict[str, list[str]] = {}
    for app, manifest in manifests.items():
        for prefix in manifest.url_prefixes:
            normalized = _normalize_prefix(prefix)
            if normalized:
                owners.setdefault(normalized, []).append(app)
    return [(prefix, tuple(apps)) for prefix, apps in sorted(owners.items()) if len(set(apps)) > 1]


def _owner_by_prefix(path: str, prefix_index: Sequence[tuple[str, str]]) -> str | None:
    normalized = _normalize_path(path)
    for prefix, app in prefix_index:
        if normalized.startswith(prefix):
            return app
    return None


def _menu_type(row: Any) -> int:
    return int(row.get("fields", {}).get("menu_type") or MENU_TYPE_DIRECTORY)


def _menu_owners(
    menu_rows: Sequence[Any],
    prefix_index: Sequence[tuple[str, str]],
) -> tuple[dict[str, str], tuple[str, ...], list[Problem]]:
    """菜单三类的归属：权限点按前缀、页面按众数、目录按平台层。"""

    owners: dict[str, str] = {}
    problems: list[Problem] = []

    for row in menu_rows:
        fields = row.get("fields", {})
        if _menu_type(row) != MENU_TYPE_PERMISSION:
            continue
        owner = _owner_by_prefix(fields.get("path") or "", prefix_index)
        if owner is None:
            problems.append(
                Problem(
                    LEVEL_ERROR,
                    "OWNERSHIP_PREFIX_UNCOVERED",
                    f"权限点 {fields.get('name')}（{fields.get('path')}）未匹配任何应用的 url_prefixes",
                )
            )
            continue
        owners[row["pk"]] = owner

    children: dict[str, list[str]] = {}
    for row in menu_rows:
        parent = row.get("fields", {}).get("parent")
        if parent:
            children.setdefault(parent, []).append(row["pk"])

    mixed: list[str] = []
    for row in menu_rows:
        fields = row.get("fields", {})
        menu_type = _menu_type(row)
        if menu_type == MENU_TYPE_DIRECTORY:
            owners[row["pk"]] = PLATFORM
            continue
        if menu_type != MENU_TYPE_PAGE:
            continue
        votes: dict[str, int] = {}
        for child_pk in children.get(row["pk"], []):
            child_owner = owners.get(child_pk)
            if child_owner:
                votes[child_owner] = votes.get(child_owner, 0) + 1
        total = sum(votes.values())
        if not total:
            owners[row["pk"]] = PLATFORM
            continue
        app, count = max(votes.items(), key=lambda item: item[1])
        if count / total >= PAGE_MAJORITY_RATIO:
            owners[row["pk"]] = app
        else:
            owners[row["pk"]] = PLATFORM
            mixed.append(str(fields.get("name")))
    mixed_problems = [
        Problem(
            LEVEL_WARNING,
            "OWNERSHIP_MIXED_PAGE",
            f"页面 {name} 的权限点跨多个应用，菜单行保留平台层",
        )
        for name in mixed
    ]
    return owners, tuple(mixed), problems + mixed_problems
