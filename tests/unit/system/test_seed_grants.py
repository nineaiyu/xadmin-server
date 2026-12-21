# -*- coding: utf-8 -*-
"""声明式授权（``seeds/grants.json``）守护测试。

背景：``loaddata`` 对多对多是覆盖式赋值，角色的菜单授权不能拆进各 app 的 fixture——
否则后装的文件会把先装的授权清零。本模块锁定四条不变量：

1. **声明完整**：种子角色的菜单集合由各层 grants 并集组成，与改造前逐 role 规模一致；
2. **只增不删**：装载只补声明的菜单，不撤销运行期额外授予的菜单，重复执行幂等；
3. **可静态校验**：角色/菜单名写错在 ``--check`` 阶段就报错，而不是装载后静默丢失；
4. **存量不清零**：重灌种子不抹掉库内既有授权——覆盖式 m2m（含空数组）已在装配层
   统一剥离，见 ``test_reseeding_keeps_runtime_granted_menus``。
"""

from pathlib import Path

import pytest

from system.services.seeding import (
    NOTE_CONFLICT,
    NOTE_PRUNE,
    NOTE_STRIP,
    PLATFORM,
    GrantDeclaration,
    LoadReport,
    SeedNote,
    build_plan,
    discover,
    load_grants,
    merge_grants,
    validate_grants,
)
from system.services.seeding.grants import apply_grants

pytestmark = pytest.mark.django_db

# 改造前 userrole.json 的逐角色菜单数（等价性基线）：改动授权时同步更新
# （2026-10 审计：test 角色补齐「页面 ⇒ 只读子权限点」缺口 75 → 80；
#  2026-10 演示角色改为 allow-list：153 → 63，身份治理/系统配置/日志/文件等整页摘除；
#  2026-10 字段/设置页改只读台账：移除 16 个写/删除/导入权限点，admin 255 → 251；
#  2026-10 聊天群权限：admin/default/test 补 createGroup/members/rename/leave，demo 补 createGroup/rename/leave
#  2026-10 开放平台设置页：admin 补页面 + SCIM/第三方登录 8 个权限点，268 → 279）
#  2026-10 设置页归类：admin 补「通知渠道」「账号安全」两个页面，290 → 292；
#  IM / Webhook 通知渠道补写权限点（partialUpdate/create），297 → 301）
#  2026-10 读写共码收口：admin 补验证码风险规则 PUT 独立码 updateRules，301 → 302
#  2026-10 种子授权补全（授权种子补全）：admin 补通讯录/我的管辖/标签/数据字典/模块管理
#  5 页与对应权限点 + 部门管理员任命/我的管辖视角动作，302 → 338
#  2026-11 改密口令加密挑战端点：admin/default 补 passwordChallenge:UserInfo（338 → 339 / 33 → 34）
#  2026-12 外部身份源与平台能力补点：LDAP 同步状态/触发、SCIM 示例调用、报表投递计划、
#  验证码风控策略/演练共 6 个权限点（admin 763 → 769）
#  2026-12 运行时插件管理 8 个端点权限点（admin 769 → 777）
#  2026-12 运行时插件回滚端点权限点（admin 777 → 778）
#  2026-12 插件配置 Schema 保存端点权限点（admin 778 → 780）
#  2026-12 运行时扩展管理端点权限点（list/install/remove，admin 780 → 783）
#  2026-12 运行时插件 HTTP 卸载端点权限点（admin 783 → 784）
#  2026-12 运行时插件路由表只读端点权限点（admin 784 → 785）
#  2026-12 运行时插件/扩展管理拆出 SystemPlugin 页面（admin 补页面授权 785 → 786）
#  2026-12 运行时插件授权端点 listGrants/updateGrants:SystemPlugin（admin 786 → 788）
#  2026-12 插件市场官方包：PluginMarket 页面 + 14 个权限点（admin 788 → 803）
EXPECTED_ROLE_MENUS = {"admin": 803, "test": 109, "default": 35, "demo": 60}

#: 装载后的库内授权规模：种子声明 + 菜单分组后自动补齐的祖先目录
#: （admin 声明即全量活跃菜单、test +5、demo +4、default +2——分组目录按角色实际持有的页面补齐）
EXPECTED_ROLE_MENUS_AFTER_SEED = {"admin": 803, "test": 114, "default": 37, "demo": 64}


class TestAncestorRepair:
    """菜单重组后的祖先目录补齐：只授权叶子的历史角色不能丢整棵子树。"""

    def test_missing_ancestors_are_granted_and_idempotent(self):
        from identity.models import UserRole
        from system.models import Menu, MenuMeta
        from system.services.seeding.grants import ensure_granted_menu_ancestors

        root = Menu.objects.create(
            name="ancestor-root-x",
            path="/ancestor-root-x",
            menu_type=0,
            rank=1,
            meta=MenuMeta.objects.create(title="分组"),
        )
        child = Menu.objects.create(
            name="ancestor-child-x",
            path="/ancestor-root-x/child",
            menu_type=1,
            rank=1,
            parent=root,
            meta=MenuMeta.objects.create(title="子页"),
        )
        role = UserRole.objects.create(name="ancestor-role-x", code="ancestor-role-x")
        role.menu.add(child)

        assert ensure_granted_menu_ancestors() >= 1
        assert role.menu.filter(pk=root.pk).exists()
        # 幂等：再次执行不产生新增
        assert ensure_granted_menu_ancestors() == 0


class TestOrphanDirPrune:
    """无子页面的空目录授权：侧栏会出现点进去错页/空白的入口，装载收尾必须清掉。"""

    def test_orphan_dir_is_removed_and_frame_dir_kept(self):
        from identity.models import UserRole
        from system.models import Menu, MenuMeta
        from system.services.seeding.grants import prune_orphan_menu_dirs

        orphan = Menu.objects.create(
            name="orphan-dir-x", path="/orphan-x", menu_type=0, rank=1, meta=MenuMeta.objects.create(title="孤儿目录")
        )
        frame = Menu.objects.create(
            name="frame-dir-x",
            path="/frame-x",
            menu_type=0,
            rank=2,
            meta=MenuMeta.objects.create(title="帧页", frame_url="https://example.com"),
        )
        parent = Menu.objects.create(
            name="parent-dir-x", path="/parent-x", menu_type=0, rank=3, meta=MenuMeta.objects.create(title="父目录")
        )
        child = Menu.objects.create(
            name="child-page-x",
            path="/parent-x/child",
            menu_type=1,
            rank=1,
            parent=parent,
            meta=MenuMeta.objects.create(title="子页"),
        )
        role = UserRole.objects.create(name="orphan-role-x", code="orphan-role-x")
        role.menu.add(orphan, frame, parent, child)

        assert prune_orphan_menu_dirs() >= 1
        remaining = set(role.menu.values_list("name", flat=True))
        assert "orphan-dir-x" not in remaining
        # frame 页是叶子、父目录有子页：都不能删
        assert {"frame-dir-x", "parent-dir-x", "child-page-x"} <= remaining
        # 幂等
        assert prune_orphan_menu_dirs() == 0


def _plan_grants():
    plan = build_plan(discover())
    declarations, problems = load_grants(plan.grants)
    assert problems == []
    return declarations


class TestDeclarationIntegrity:
    def test_every_seed_role_keeps_its_menu_scale(self):
        """拆分前后每个种子角色的菜单规模必须一致（一次性迁移的验收基线）。"""

        merged = merge_grants(_plan_grants())
        assert {code: len(items) for code, items in merged.items()} == EXPECTED_ROLE_MENUS

    def test_declared_menus_all_exist(self):
        declarations = _plan_grants()
        plan = build_plan(discover())
        menu_names = set()
        for spec in plan.all_specs():
            if spec.model == "system.menu":
                import json

                menu_names.update(row["fields"]["name"] for row in json.loads(spec.path.read_text(encoding="utf-8")))
        role_codes = set(EXPECTED_ROLE_MENUS)
        assert validate_grants(declarations, menu_names=menu_names, role_codes=role_codes) == []

    def test_admin_role_covers_every_active_page_and_point(self):
        """管理员角色必须覆盖全部活跃页面及其权限点。

        新增 app 只在 ``seeds/menu.json`` 登记菜单、忘了在 ``seeds/manifest.json``
        声明 ``grants`` 时，该应用的菜单不会授予任何种子角色：管理员侧栏整块缺失；
        页面给了但权限点没给则「页面能开、打开/操作 403」。两类缺口都由本用例拦截。
        """

        import json

        plan = build_plan(discover())
        pages: set[str] = set()
        points_of_component: dict[str, set[str]] = {}
        for spec in plan.all_specs():
            if spec.model != "system.menu":
                continue
            for row in json.loads(spec.path.read_text(encoding="utf-8")):
                fields = row["fields"]
                if not fields.get("is_active", True):
                    continue
                name = fields["name"]
                if fields.get("menu_type") == 1:
                    pages.add(name)
                elif fields.get("menu_type") == 2 and ":" in name:
                    points_of_component.setdefault(name.split(":", 1)[1], set()).add(name)

        admin = set(merge_grants(_plan_grants())["admin"])
        missing_pages = sorted(pages - admin)
        missing_points = sorted(
            name for page in pages for name in points_of_component.get(page, ()) if name not in admin
        )
        assert missing_pages == [], f"管理员角色缺少页面授权：{missing_pages}"
        assert missing_points == [], f"管理员角色缺少页内权限点：{missing_points}"

    def test_userrole_seed_no_longer_carries_m2m_menus(self):
        """覆盖式列表必须从 fixture 中消失，否则重灌种子会再次清零其它层的授权。

        空数组同样致命：``loaddata`` 见到 ``menu`` 键就执行 ``set([])``，与携带
        一整串菜单名的后果相同。真正的守护在 ``test_reseeding_keeps_runtime_granted_menus``
        （装配层已统一剥离 m2m），此处仅锁定源文件口径。
        """

        import json

        from system.services.seeding import platform_file

        rows = json.loads(platform_file("userrole.json").read_text(encoding="utf-8"))
        assert rows
        assert all(not row["fields"].get("menu") for row in rows)

    def test_strip_m2m_fields_removes_empty_lists_too(self):
        """装配层必须连空数组一起剥掉——``set([])`` 与 ``set([...])`` 一样是覆盖。"""

        from system.services.seeding import strip_m2m_fields

        rows = {
            "identity.userrole": [
                {"pk": "r1", "fields": {"code": "default", "menu": []}},
                {"pk": "r2", "fields": {"code": "admin", "menu": ["list:Menu"]}},
            ]
        }
        stripped, notes = strip_m2m_fields(rows)
        assert all("menu" not in row["fields"] for row in stripped["identity.userrole"])
        # 授权字段名与角色标识不受影响
        assert [row["fields"]["code"] for row in stripped["identity.userrole"]] == ["default", "admin"]
        assert len(notes) == 2
        # 剥离是策略行为（行照常导入），不能标记成「冲突」
        assert {note.kind for note in notes} == {NOTE_STRIP}

    def test_strip_m2m_fields_leaves_attribute_m2m_alone(self):
        """属性型 m2m（菜单→模型）是功能契约，覆盖语义正是所需，不能被误剥。

        ``menu.model`` / ``fieldpermission.field`` 决定字段白名单的取值面，种子值即
        期望值；只有「角色被授予哪些菜单」是客户资产，需要并集语义。
        """

        from system.services.seeding import strip_m2m_fields

        rows = {
            "system.menu": [{"pk": "m1", "fields": {"name": "list:X", "model": ["identity.userinfo"]}}],
            "system.fieldpermission": [{"pk": "f1", "fields": {"field": ["a", "b"]}}],
        }
        stripped, notes = strip_m2m_fields(rows)
        assert stripped["system.menu"][0]["fields"]["model"] == ["identity.userinfo"]
        assert stripped["system.fieldpermission"][0]["fields"]["field"] == ["a", "b"]
        assert notes == []

    def test_grants_files_are_declared_by_their_layers(self):
        declarations = _plan_grants()
        assert PLATFORM in {item.app for item in declarations}
        assert "identity" in {item.app for item in declarations}

    def test_admin_holds_notification_channel_write_permissions(self):
        """通知渠道页的保存/测试按钮门控 IM/Webhook 写码，内置 admin 必须持有。

        缺口现场：权限点在菜单种子中存在，但没有任何角色 grants 授予它们，
        非超管管理员进入新页签只能看邮件渠道，IM/Webhook 保存恒 403。
        """

        merged = merge_grants(_plan_grants())
        for name in (
            "partialUpdate:ImNotifySetting",
            "create:ImNotifySetting",
            "partialUpdate:WebhookNotifySetting",
            "create:WebhookNotifySetting",
        ):
            assert name in merged["admin"], f"admin 缺少渠道写权限点：{name}"


class TestLoadReportNotes:
    """装配说明的类别分流：只有真冲突计入「跳过」，剥离不冒充冲突。"""

    def test_notes_are_partitioned_by_kind(self):
        report = LoadReport(
            notes=[
                SeedNote("跳过 x：自然键被占用", NOTE_CONFLICT),
                SeedNote("x：移除 1 个已跳过主键", NOTE_PRUNE),
                SeedNote("x：剥离多对多字段 menu", NOTE_STRIP),
            ]
        )
        assert [str(note) for note in report.conflict_notes] == ["跳过 x：自然键被占用"]
        assert [str(note) for note in report.prune_notes] == ["x：移除 1 个已跳过主键"]
        assert [str(note) for note in report.strip_notes] == ["x：剥离多对多字段 menu"]

    def test_untyped_note_defaults_to_conflict(self):
        """未标类别的普通字符串按冲突处理——宁可多报，不可把真问题降级。"""

        report = LoadReport(notes=["跳过 x：未标类别"])
        assert report.conflict_notes == ["跳过 x：未标类别"]
        assert report.prune_notes == []
        assert report.strip_notes == []


class TestMerge:
    def test_union_across_layers(self):
        declarations = [
            GrantDeclaration(app=PLATFORM, path=Path("a.json"), roles={"demo": ("a", "b")}),
            GrantDeclaration(app="identity", path=Path("b.json"), roles={"demo": ("b", "c")}),
        ]
        assert merge_grants(declarations) == {"demo": ("a", "b", "c")}


class TestValidation:
    def test_unknown_menu_is_error(self):
        declarations = [GrantDeclaration(app=PLATFORM, path=Path("g.json"), roles={"demo": ("ghost",)})]
        problems = validate_grants(declarations, menu_names={"real"}, role_codes={"demo"})
        assert [problem.code for problem in problems] == ["GRANT_MENU_UNKNOWN"]

    def test_unknown_role_is_error(self):
        declarations = [GrantDeclaration(app=PLATFORM, path=Path("g.json"), roles={"ghost": ("real",)})]
        problems = validate_grants(declarations, menu_names={"real"}, role_codes={"demo"})
        assert [problem.code for problem in problems] == ["GRANT_ROLE_UNKNOWN"]

    def test_empty_role_list_skips_validation(self):
        """只装载单个 app 时角色种子可能不在计划内，此时不做角色校验。"""

        declarations = [GrantDeclaration(app=PLATFORM, path=Path("g.json"), roles={"ghost": ("real",)})]
        assert validate_grants(declarations, menu_names={"real"}, role_codes=set()) == []


@pytest.fixture()
def grant_scene():
    from identity.models import UserRole
    from system.models import Menu, MenuMeta

    role = UserRole.objects.create(code="grant_role", name="授权测试角色")
    granted = Menu.objects.create(
        name="list:GrantTest", path="api/grant/test$", menu_type=2, meta=MenuMeta.objects.create(title="授权")
    )
    extra = Menu.objects.create(
        name="extra:GrantTest", path="api/grant/extra$", menu_type=2, meta=MenuMeta.objects.create(title="额外")
    )
    role.menu.add(extra)
    return role, granted, extra


class TestApply:
    def test_apply_is_additive_and_idempotent(self, grant_scene):
        role, granted, extra = grant_scene
        declarations = [GrantDeclaration(app=PLATFORM, path=Path("g.json"), roles={"grant_role": (granted.name,)})]

        report = apply_grants(declarations)
        assert report.missing_menus == [] and report.missing_roles == []
        assert set(role.menu.values_list("name", flat=True)) == {granted.name, extra.name}

        apply_grants(declarations)
        assert role.menu.count() == 2

    def test_missing_menu_is_reported_not_fatal(self, grant_scene):
        role, granted, _extra = grant_scene
        declarations = [GrantDeclaration(app=PLATFORM, path=Path("g.json"), roles={"grant_role": ("ghost",)})]

        report = apply_grants(declarations)
        assert report.missing_menus == ["ghost"]
        assert set(role.menu.values_list("name", flat=True)) == {"extra:GrantTest"}

    def test_missing_role_is_reported_not_fatal(self, grant_scene):
        _role, granted, _extra = grant_scene
        declarations = [GrantDeclaration(app=PLATFORM, path=Path("g.json"), roles={"ghost": (granted.name,)})]
        report = apply_grants(declarations)
        assert report.missing_roles == ["ghost"]


class TestEndToEnd:
    def test_load_init_json_restores_every_role_menu_set(self, seed_creator_user):
        """端到端：装载内置种子后，4 个种子角色的菜单规模与改造前一致。

        这是「授权从覆盖式 m2m 改为声明式并集」的最终验收——用户 role 行不再携带
        m2m，规模只能来自 grants 并集。
        """

        from django.core.management import call_command

        from identity.models import UserRole

        call_command("load_init_json", verbosity=0)

        actual = {
            role.code: role.menu.count()
            for role in UserRole.objects.filter(code__in=EXPECTED_ROLE_MENUS, deleted_at__isnull=True)
        }
        assert actual == EXPECTED_ROLE_MENUS_AFTER_SEED

    def test_seed_end_fills_directory_field_whitelist(self, seed_creator_user):
        """端到端：通讯录授权后，种子收尾必须补齐绑定模型的字段白名单。

        字段权限 fail-closed：授权 list:SystemDirectory 而白名单未覆盖绑定模型时，
        非超管访问通讯录得到每行空对象。静态种子不逐条列举该白名单，由
        load_init_json 收尾的 fill_field_permissions 按缺口补齐——本用例钉住
        「授权 → 白名单就绪」的链路不回退。
        """

        from django.core.management import call_command

        from identity.models import UserRole
        from system.models import FieldPermission, Menu, ModelLabelField

        call_command("load_init_json", verbosity=0)

        admin = UserRole.objects.get(code="admin", deleted_at__isnull=True)
        directory_menu = Menu.objects.get(name="list:SystemDirectory", deleted_at__isnull=True)
        assert admin.menu.filter(pk=directory_menu.pk).exists()
        bound_models = {row for row in directory_menu.model.values_list("name", flat=True)}
        assert bound_models, "通讯录权限点必须绑定模型（字段白名单取值面）"
        whitelist = FieldPermission.objects.get(role=admin, menu=directory_menu)
        covered_pks = set(whitelist.field.values_list("pk", flat=True))
        roots = ModelLabelField.objects.filter(
            name__in=bound_models, parent__isnull=True, field_type=ModelLabelField.FieldChoices.ROLE
        )
        assert roots.count() == len(bound_models), "绑定模型的字段树节点必须齐备"
        for root in roots:
            child_pks = set(
                ModelLabelField.objects.filter(parent=root, field_type=ModelLabelField.FieldChoices.ROLE).values_list(
                    "pk", flat=True
                )
            )
            assert child_pks, f"{root.name} 字段树无孩子节点"
            assert child_pks <= covered_pks, f"{root.name} 的字段白名单有缺口（通讯录将渲染空行）"

    def test_reseeding_keeps_runtime_granted_menus(self, seed_creator_user):
        """存量守护：重灌种子不得清零运行期授予的菜单。

        缺陷现场（4.2.5 → 5.0.1 升级实测）：``userrole.json`` 给种子角色带
        ``"menu": []``，``loaddata`` 的 m2m 覆盖语义对空数组同样执行 ``set([])``，
        把客户「默认权限」角色人工授予的二开菜单整体抹掉，随后 ``apply_grants``
        只加回 grants 声明的那几项——数据静默丢失且无任何告警。
        """

        from django.core.management import call_command

        from identity.models import UserRole
        from system.models import Menu, MenuMeta

        call_command("load_init_json", verbosity=0)
        role = UserRole.objects.get(code="default")
        baseline = role.menu.count()
        assert baseline == EXPECTED_ROLE_MENUS_AFTER_SEED["default"]

        # 运行期额外授予一个菜单（模拟客户的人工授权 / 二开模块权限点）
        extra = Menu.objects.create(
            name="list:RuntimeGranted",
            path="api/runtime/granted$",
            menu_type=2,
            meta=MenuMeta.objects.create(title="运行期"),
        )
        role.menu.add(extra)

        call_command("load_init_json", verbosity=0)

        role.refresh_from_db()
        assert extra.name in set(role.menu.values_list("name", flat=True))
        assert role.menu.count() == baseline + 1
