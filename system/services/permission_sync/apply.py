#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""菜单权限点同步内核：权限点落库。

按职责分文件：模型绑定校正（规划与落库）在 :mod:`binding`，字段白名单补齐与授权在
:mod:`field_grants`；本模块保留权限点创建入口，并再导出其余公开函数，既有
``permission_sync.apply`` 导入路径不变。
"""

from typing import Any

from django.db import transaction

from system.models import Menu, MenuMeta

from .binding import apply_binding_fixes as apply_binding_fixes
from .binding import model_field_nodes as model_field_nodes
from .binding import plan_binding_fixes as plan_binding_fixes
from .binding import related_model_labels as related_model_labels
from .field_grants import complete_field_permissions as complete_field_permissions
from .field_grants import fill_field_permissions as fill_field_permissions
from .field_grants import grant_to_roles as grant_to_roles
from .field_grants import snapshot_role_field_names as snapshot_role_field_names


def apply_plans(plans: Any, user: Any = None) -> Any:
    """创建权限点（Menu + MenuMeta）。

    同名已存在时：路径一致但方法不同 → 修正方法（如 `batchDestroy:SystemDataMaskRule`
    种子方法误写为 DELETE，实际路由为 POST）；路径也不同 → 记冲突跳过。
    返回 (created, conflicts, method_fixed)。
    """
    created, conflicts, method_fixed = [], [], []
    with transaction.atomic():
        for plan in plans:
            existing = Menu.objects.filter(name=plan.code, deleted_at__isnull=True).first()
            if existing:
                if existing.path == plan.url and (existing.method or "").upper() != plan.method:
                    existing.method = plan.method
                    existing.save(update_fields=["method", "updated_time"])
                    method_fixed.append(existing)
                else:
                    conflicts.append(plan)
                continue
            meta = MenuMeta.objects.create(title=(plan.description or plan.code)[:250], creator=user, modifier=user)
            menu = Menu.objects.create(
                name=plan.code,
                rank=plan.rank,
                path=plan.url,
                method=plan.method,
                menu_type=Menu.MenuChoices.PERMISSION,
                parent_id=plan.parent_id,
                meta=meta,
                is_active=True,
                creator=user,
                modifier=user,
            )
            if plan.model_pks:
                menu.model.set(plan.model_pks)
            created.append(menu)
    return created, conflicts, method_fixed
