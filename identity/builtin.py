#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""内置角色定义 + 幂等同步（identity 域）。

- 清单固定于代码（BUILTIN_ROLES），经 post_migrate 同步到库：全新库
  migrate 后即有可用数据，不依赖 load_init_json 种子流程（存量库升级同样生效）；
- 同步幂等：按业务键定位（角色 code），字段无变化时不落库，重复 migrate
  无副作用；被误删的内置数据在下次 migrate 自动补回；
- SystemAdmin 自动挂全部活跃菜单（角色初始无成员，授权仍由管理员手动分配）；
- 内置标签（BUILTIN_TAGS / sync_builtin_tags）属标签域，在 system.builtin。
"""

from typing import Any

from django.db import transaction
from django.utils.translation import gettext_lazy as _

from common.utils import get_logger

logger = get_logger(__name__)

# code 不可变更：代码与治理配置（如 APPROVAL_APPROVER_ROLES）按 code 引用
BUILTIN_ROLES = [
    {
        "code": "SystemAdmin",
        "name": _("System Administrator"),
        "description": _("Builtin role: grants all active menus automatically on sync"),
        "grant_all_menus": True,
        # 字段白名单按「已授权权限点 × 绑定模型」自动补齐（菜单全量同步，白名单
        # 无法静态列举；缺口会让接口输出空对象，见 _fill_builtin_role_fields）
        "fill_field_permissions": True,
    },
    {
        "code": "SystemAuditor",
        "name": _("Auditor"),
        "description": _(
            "Builtin role: read-only audit scope (operation logs / login logs / online users / account risks)"
        ),
        "grant_all_menus": False,
        # 审计面为固定只读清单（同步强制对齐）：只给查看/导出类权限点，
        # 强制下线、删除、扫描处置等运维写动作一律不授予
        "menu_names": [
            "SystemOperationLog",
            "list:SystemOperationLog",
            "retrieve:SystemOperationLog",
            "exportData:SystemOperationLog",
            "exportAsync:SystemOperationLog",
            "SystemUserLoginLog",
            "list:SystemUserLoginLog",
            "exportData:SystemUserLoginLog",
            "exportAsync:SystemUserLoginLog",
            "SystemUserOnline",
            "list:SystemUserOnline",
            "retrieve:SystemUserOnline",
            "exportData:SystemUserOnline",
            "exportAsync:SystemUserOnline",
            "SystemAccountRisk",
            "list:SystemAccountRisk",
            "stats:SystemAccountRisk",
            "scanStatus:SystemAccountRisk",
        ],
        # 字段白名单按已授权权限点自动补齐
        "fill_field_permissions": True,
    },
    {
        # 部门管理员：成员与数据权限规则由部门任命端点维护
        # 菜单面为固定清单（用户管理子集 + 部门查看 + 我的管辖），同步强制对齐
        "code": "DeptManager",
        "name": _("Department Manager"),
        "description": _(
            "Builtin role: granted by department manager assignment; "
            "members and data rules are maintained by the assignment endpoint"
        ),
        "grant_all_menus": False,
        "menu_names": [
            # 页面：只给权限点不给页面时，部门管理员的侧栏为空（导航没有入口，
            # 只能靠直接输地址访问），与「用户管理子集 + 部门查看 + 我的管辖」不符
            "SystemUser",
            "SystemDept",
            "SystemMyScope",
            "list:SystemUser",
            "retrieve:SystemUser",
            "create:SystemUser",
            "partialUpdate:SystemUser",
            "list:SystemDept",
            "retrieve:SystemDept",
            # 「我的管辖」页数据源（GET /api/identity/dept/managed，恒定本人范围）
            "managed:SystemDept",
        ],
        # 字段白名单（fail-closed：无白名单读写字段被整体裁剪）：开箱可用需要基础
        # 白名单，同步为模型全字段；管理员在角色页细化后不再回写（见 _ensure_role_fields）
        "field_models": ["identity.userinfo", "identity.deptinfo"],
    },
]

BUILTIN_ROLE_CODES = frozenset(spec["code"] for spec in BUILTIN_ROLES)


def sync_builtin_roles() -> int:
    """内置角色幂等同步，返回实际变更的角色数（0 = 全部已就绪）。

    每条内置角色按 code 三态处理：在用 → 补标记/改名；回收站 → 恢复并补标记；
    不存在 → 新建。字段无变化时跳过落库（避免每次 migrate 触发 post_save 信号噪声）。
    """
    from identity.models import UserRole
    from system.services import Menu

    changed = 0
    for spec in BUILTIN_ROLES:
        role = UserRole.all_objects.filter(code=spec["code"], deleted_at__isnull=True).first()
        if role is None:
            role = UserRole.all_objects.filter(code=spec["code"], deleted_at__isnull=False).first()
            if role is not None:
                # 回收站中的同名角色：恢复（同步语义优先，内置角色不应停留在已删除态）
                role.deleted_at = None
                role.builtin = True
                role.is_active = True
                role.name = spec["name"]
                role.description = spec["description"]
                role.save()
                changed += 1
                logger.info("builtin role restored from recycle bin: %s", spec["code"])
            else:
                role = UserRole.objects.create(
                    name=spec["name"],
                    code=spec["code"],
                    builtin=True,
                    description=spec["description"],
                )
                changed += 1
                logger.info("builtin role created: %s", spec["code"])

        updates = {}
        if role.name != spec["name"]:
            updates["name"] = spec["name"]
        if role.description != spec["description"]:
            updates["description"] = spec["description"]
        if not role.builtin:
            updates["builtin"] = True
        if not role.is_active:
            updates["is_active"] = True
        if role.deleted_at is not None:
            updates["deleted_at"] = None
        if updates:
            for field, value in updates.items():
                setattr(role, field, value)
            role.save()
            changed += 1
            logger.info("builtin role synced (%s): %s", ",".join(updates), spec["code"])

        if spec.get("grant_all_menus"):
            active_menu_ids = list(Menu.objects.filter(is_active=True).values_list("pk", flat=True))
            if set(role.menu.values_list("pk", flat=True)) != set(active_menu_ids):
                with transaction.atomic():
                    role.menu.set(active_menu_ids)
        elif spec.get("menu_names"):
            # 固定菜单清单（内置角色：治理面强制对齐，人工调整不保留）。
            # 必须连带活跃祖先目录：只授权叶子/页面时，父目录缺失会让侧栏把
            # 整棵子树丢掉（migrate 的 post_migrate 同步发生在 load_init_json
            # 之前，此前只在种子收尾补祖先，重启后侧栏又会空掉）。
            wanted = _with_active_ancestors(list(Menu.objects.filter(name__in=spec["menu_names"], is_active=True)))
            if set(role.menu.values_list("pk", flat=True)) != {menu.pk for menu in wanted}:
                with transaction.atomic():
                    role.menu.set(wanted)

        if spec.get("field_models"):
            _ensure_role_fields(role, spec["field_models"])
        if spec.get("fill_field_permissions"):
            changed += _fill_builtin_role_fields(role, spec["code"])
    return changed


def _with_active_ancestors(menus: list[Any]) -> list[Any]:
    """固定清单角色补活跃祖先目录（缺父目录时侧栏会把整棵子树丢掉）。

    与种子收尾的 ``ensure_granted_menu_ancestors`` 同口径：只补活跃目录，
    父链穿过停用节点继续向上，避免在停用目录处断链。
    """

    from system.services import Menu

    parent_by_id = dict(Menu.objects.filter(deleted_at__isnull=True).values_list("id", "parent_id"))
    active_ids = set(Menu.objects.filter(deleted_at__isnull=True, is_active=True).values_list("id", flat=True))
    selected = {menu.pk for menu in menus}
    missing: set[Any] = set()
    for pk in selected:
        parent_id = parent_by_id.get(pk)
        while parent_id and parent_id not in selected and parent_id not in missing:
            if parent_id in active_ids:
                missing.add(parent_id)
            parent_id = parent_by_id.get(parent_id)
    if not missing:
        return menus
    return [*menus, *Menu.objects.filter(pk__in=missing)]


def _fill_builtin_role_fields(role: Any, code: Any) -> int:
    """按「已授权权限点 × 绑定模型」自动补齐内置角色的字段白名单缺口。

    字段权限是 fail-closed 的（无白名单 = 读空对象 / 写忽略）：菜单全量同步或
    手工分配的内置职能角色无法静态列举白名单，缺口会让成员打开页面整块空白。
    只补缺口（管理员在角色页收敛字段后不回写）。返回 1 表示有变更，0 表示已就绪。
    """
    from system.services.permission_sync import fill_field_permissions

    if not role.menu.exists():
        return 0
    filled = fill_field_permissions(roles=[role])
    if filled:
        logger.info("builtin role field permissions filled: %s (%s pairs)", code, len(filled))
        return 1
    return 0


def _ensure_role_fields(role: Any, model_names: Any) -> None:
    """内置角色字段白名单（缺失时补建为模型全字段，已有配置不覆盖）。

    字段权限是 fail-closed 的（无白名单 = 读空对象 / 写忽略）：内置职能角色
    开箱可用需要基础白名单。仅在 (角色, 权限点) 无行或行为空时补建——管理员
    在角色页收敛字段后不回写（与 SystemAdmin 的菜单强制同步语义不同）。
    目录与页面不承载字段面：给它们建白名单行既无消费方，也会让「白名单行数
    = 已授权权限点数」的守护口径失真。
    """
    from system.services import FieldPermission, Menu, ModelLabelField

    all_fields = []
    for name in model_names:
        # 字段白名单取值面固定为角色字段树（field_type=ROLE）：同名模型在数据权限树
        # 也有一份根节点，不限定类型会取到 DATA 字段节点——运行时虽按「模型标签 +
        # 字段名」匹配而碰巧可用，但与补齐/审计口径（model_field_nodes）不一致
        root = ModelLabelField.objects.filter(
            name=name, parent__isnull=True, field_type=ModelLabelField.FieldChoices.ROLE
        ).first()
        if root is None:
            logger.warning("builtin role field whitelist skipped, model tree missing: %s", name)
            continue
        all_fields.extend(ModelLabelField.objects.filter(parent=root, field_type=ModelLabelField.FieldChoices.ROLE))
    if not all_fields:
        return
    for menu in role.menu.filter(menu_type=Menu.MenuChoices.PERMISSION):
        permission = FieldPermission.objects.filter(role=role, menu=menu).first()
        if permission is None:
            permission = FieldPermission.objects.create(role=role, menu=menu)
        if not permission.field.exists():
            permission.field.set(all_fields)
