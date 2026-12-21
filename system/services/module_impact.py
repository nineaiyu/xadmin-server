# -*- coding: utf-8 -*-
"""功能裁剪预演：在真实库上计算某个模块组合的影响面（只读）。

「切换预设前先评估影响」与 ``manage.py xadmin module list --impact`` 共用。原则：

- **只读**：不修改配置、不写库、不重启，仅按给定 resolution 复算一遍裁剪口径；
- **同口径**：隐藏范围与运行期、种子导入共用 ``compute_hidden_menu_pks``，
  不会出现「预演说隐藏 A、实际隐藏 B」；
- **授权数据不动**：裁剪是运行期过滤，角色绑定无需调整，开回即恢复。
"""

from __future__ import annotations

import collections
import re
from functools import lru_cache
from typing import Any

from django.db.models import Count

from common.core.modules import (
    all_module_specs,
    compute_hidden_menu_pks,
    module_index,
    permission_prefixes_of,
    resolve_modules,
)

# 内置兜底表名特征（包清单 modules[].impactTables 声明存在时以声明并集为准；
# 按下划线分词精确匹配，避免 `mail` 命中 `ai` 之类的通用子串误伤）。
TABLE_HINTS = (
    "chat",
    "ai",
    "knowledge",
    "dataset",
    "dashboard",
    "screen",
    "report",
    "form",
    "approval",
    "leave",
    "webhook",
    "api_app",
    "application",
    "oauth",
    "global_search",
    "search",
    "scim",
    "ldap_ldapuserbinding",
    "plugin_market_source",
    "plugin_market_entry",
    "plugin_market_review",
    "ops_monitor_monitor",
    "ops_monitor_monitoralert",
    "datamask_datamaskrule",
    "datamask_datamaskrule_roles",
)


@lru_cache(maxsize=8)
def _hint_pattern(hints: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(r"(?:^|_)(?:" + "|".join(re.escape(hint) for hint in hints) + r")(?:_|$)")


def declared_table_hints() -> tuple[str, ...]:
    """包清单 ``modules[].impactTables`` 声明的业务域表名特征并集。"""

    try:
        hints = {hint for spec in all_module_specs() for hint in getattr(spec, "impact_tables", ())}
    except Exception:  # noqa: BLE001 清单未就绪时回退内置表名特征
        return ()
    return tuple(sorted(str(hint) for hint in hints if hint))


def effective_table_hints() -> tuple[str, ...]:
    """生效表名特征：包声明并集优先，无声明回退内置兜底。"""

    return declared_table_hints() or TABLE_HINTS


def table_matches_hint(table_name: str, hints: tuple[str, ...] | None = None) -> bool:
    """表名是否命中相关业务域特征（词边界精确匹配，非子串）。"""

    effective = hints if hints is not None else effective_table_hints()
    if not effective:
        return False
    return bool(_hint_pattern(effective).search(str(table_name or "")))


def specs_of(resolution: Any) -> tuple[Any, ...]:
    """该 resolution 下被停用的模块声明（按 id 排序，保证输出稳定）。"""

    index = module_index()
    return tuple(index[module_id] for module_id in sorted(resolution.disabled))


def menu_rows() -> list[Any]:
    """菜单表的最小字段快照（与 ``compute_hidden_menu_pks`` 的入参口径一致）。"""

    from system.models import Menu

    return list(Menu.objects.values_list("pk", "parent_id", "menu_type", "name", "path"))


def _counts_by_type(rows: Any, pks: Any) -> collections.Counter[Any]:
    return collections.Counter(menu_type for pk, _parent, menu_type, _name, _path in rows if pk in pks)


def _display_name(role: Any) -> str:
    for field in ("name", "label", "code"):
        value = getattr(role, field, None)
        if value:
            return str(value)
    return f"#{role.pk}"


def _related_tables() -> list[Any]:
    """相关表体量（近似；非 postgres 或无权读取时为空白）。"""

    from django.db import connection

    if connection.vendor != "postgresql":
        return []
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "select relname, n_live_tup from pg_stat_user_tables where n_live_tup > 0 order by n_live_tup desc"
            )
            stats = [(name, rows) for name, rows in cursor.fetchall()]
    except Exception:  # noqa: BLE001 统计失败不影响预演主流程
        return []
    hints = effective_table_hints()
    related = [(name, rows) for name, rows in stats if table_matches_hint(name, hints)]
    return [{"table": name, "rows": rows} for name, rows in related[:30]]


def module_impact(resolution: Any = None) -> dict[str, Any]:
    """计算模块组合在当前库上的影响面。

    :param resolution: 待预演的模块解析结果（默认当前生效配置）
    :return: 结构化影响面（菜单/权限点计数、逐模块明细、角色影响、相关表体量）
    """

    from django.contrib.auth import get_user_model

    from identity.contracts import UserRole
    from system.models import Menu

    resolution = resolution or resolve_modules()
    rows = menu_rows()
    types = Menu.MenuChoices
    total = _counts_by_type(rows, {pk for pk, *_rest in rows})

    modules = []
    for spec in specs_of(resolution):
        # 逐模块口径：只算该模块自身波及的范围（目录清空判定只看本模块的子节点，
        # 因此逐模块求和可能小于下面的并集总数，属预期）
        own = compute_hidden_menu_pks(rows, names=spec.menus, prefixes=permission_prefixes_of((spec,)))
        counts = _counts_by_type(rows, own)
        modules.append(
            {
                "id": spec.id,
                "label": spec.label,
                "labelKey": spec.resolved_label_key,
                "level": spec.level,
                "directories": counts[types.DIRECTORY],
                "pages": counts[types.MENU],
                "permissions": counts[types.PERMISSION],
                "routes": len(spec.routes),
            }
        )

    names = {name for spec in specs_of(resolution) for name in spec.menus}
    prefixes = permission_prefixes_of(specs_of(resolution))
    hidden = compute_hidden_menu_pks(rows, names=names, prefixes=prefixes) if (names or prefixes) else frozenset()
    hidden_counts = _counts_by_type(rows, hidden)

    user_model = get_user_model()
    # 一次按角色聚合活跃用户数，替代逐角色 COUNT（角色数 × 一次查询）
    role_user_counts = {
        row["roles"]: row["total"]
        for row in user_model.objects.filter(is_active=True, roles__isnull=False)
        .values("roles")
        .annotate(total=Count("pk"))
    }
    roles = []
    for role in UserRole.objects.all().order_by("pk"):
        bound = set(role.menu.values_list("pk", flat=True))
        roles.append(
            {
                "name": _display_name(role),
                "bound": len(bound),
                "hidden": len(bound & hidden),
                "users": role_user_counts.get(role.pk, 0),
            }
        )

    return {
        "preset": resolution.preset,
        "enabled": len(resolution.enabled),
        "disabled": sorted(resolution.disabled),
        "total": {
            "directories": total[types.DIRECTORY],
            "pages": total[types.MENU],
            "permissions": total[types.PERMISSION],
        },
        "hidden": {
            "directories": hidden_counts[types.DIRECTORY],
            "pages": hidden_counts[types.MENU],
            "permissions": hidden_counts[types.PERMISSION],
        },
        "modules": modules,
        "roles": roles,
        "tables": _related_tables(),
    }
