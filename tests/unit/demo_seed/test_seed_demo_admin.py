# -*- coding: utf-8 -*-
"""演示账号 seed_demo_admin / 补充数据 seed_demo_extras 守护。

覆盖：
1. 演示账号 admin/admin123 可登录、非超管、挂「演示模式」角色且归属演示部门；
2. 角色菜单裁剪：破坏性写操作（删/批量删/导入/密码重置/改权限/任务调度写）被摘掉，
   查看类权限点保留；重复执行幂等；
3. 同名超管（username=admin 的真实账号）不被改写/提权；
4. seed_demo_clean 清理演示账号但不误伤超管；
5. extras：岗位/标签/AI 会话/导出记录幂等生成、清理归零且不动内置标签。
"""

import pytest
from django.core.management import call_command

from ai.models.ai import AiChatMessage
from demo_seed.management.commands.seed_demo_admin import (
    ADMIN_PASSWORD,
    ADMIN_USERNAME,
    DEMO_ROLE_CODE,
    DENY_PERMISSIONS,
    is_destructive,
)
from demo_seed.management.commands.seed_demo_extras import (
    AI_MESSAGE_PLAN,
    EXPORT_PKS,
    POST_ASSIGN,
    POST_CODE_PREFIX,
    POST_PLAN,
)
from identity.models import DeptInfo, Post, UserInfo, UserRole
from system.models import FieldPermission, Menu, MenuMeta, ModelLabelField, Tag, TaggedItem
from task.services import ExportRecord

pytestmark = pytest.mark.django_db

#: 演示角色菜单最小集：查看类（保留）+ 破坏性写（应被摘除）
SAFE_PERMISSIONS = [
    ("list:SystemUser", "GET"),
    ("retrieve:SystemUser", "GET"),
    ("upload:SystemUser", "POST"),
    ("list:SystemRole", "GET"),
    ("list:SystemPost", "GET"),
    ("list:SystemApprovalInstance", "GET"),
]
DESTRUCTIVE_PERMISSIONS = [
    ("destroy:SystemUser", "DELETE"),
    ("batchDestroy:SystemUser", "POST"),
    ("importData:SystemUser", "POST"),
    ("resetPassword:SystemUser", "POST"),
    ("create:SystemUser", "POST"),
    ("partialUpdate:SystemUser", "PATCH"),
    ("create:SystemRole", "POST"),
    ("partialUpdate:SystemRole", "PATCH"),
    ("empower:SystemDept", "POST"),
    ("create:SystemFlower", "POST"),
    ("recyclePurge:SystemPost", "DELETE"),
]


@pytest.fixture
def demo_dept(db):
    return DeptInfo.objects.create(code="demo", name="演示部门", rank=900, is_active=True)


@pytest.fixture
def demo_role(db):
    """演示模式角色 + 一批查看类与破坏性权限点菜单。"""
    role = UserRole.objects.create(name="演示模式", code=DEMO_ROLE_CODE, is_active=True)
    menus = []
    for name, method in SAFE_PERMISSIONS + DESTRUCTIVE_PERMISSIONS:
        meta = MenuMeta.objects.create(title=name)
        menus.append(
            Menu.objects.create(
                name=name, path=f"api/{name}$", menu_type=Menu.MenuChoices.PERMISSION, method=method, meta=meta
            )
        )
    role.menu.set(menus)
    return role


@pytest.fixture
def superuser(db):
    return UserInfo.objects.create_superuser("xadmin", "xadmin@test.local", "TestPwd123!")


# ---------------------------------------------------------------- 任务一：演示账号


def test_admin_account_created_granted_and_pruned(demo_dept, demo_role, superuser):
    call_command("seed_demo_admin")

    admin = UserInfo.objects.get(username=ADMIN_USERNAME)
    assert admin.check_password(ADMIN_PASSWORD)
    assert admin.is_active and not admin.is_superuser and not admin.is_staff
    assert admin.dept_id == demo_dept.pk
    assert list(admin.roles.values_list("code", flat=True)) == [DEMO_ROLE_CODE]
    # 共享演示账号禁止绑定任何 MFA（白名单收窄为空集），防访客绑定后锁死公共登录
    assert admin.allowed_mfa_types == ["none"]

    # 角色菜单：查看类保留、破坏性写摘除
    granted = set(demo_role.menu.values_list("name", flat=True))
    for name, _ in SAFE_PERMISSIONS:
        assert name in granted
    for name, _ in DESTRUCTIVE_PERMISSIONS:
        assert name not in granted

    # 幂等：重复执行不产生重复账号
    call_command("seed_demo_admin")
    assert UserInfo.all_objects.filter(username=ADMIN_USERNAME).count() == 1


def test_clean_removes_demo_account_keeps_superuser(demo_dept, demo_role, superuser):
    call_command("seed_demo_admin")
    assert UserInfo.objects.filter(username=ADMIN_USERNAME).exists()

    call_command("seed_demo_admin", clean_only=True)
    assert not UserInfo.all_objects.filter(username=ADMIN_USERNAME, is_superuser=False).exists()
    # 超管不受影响
    assert UserInfo.objects.filter(username="xadmin", is_superuser=True).exists()


def test_seed_skips_superuser_with_same_name(db, demo_role):
    """同名真实超管绝不改写密码/权限，也不授予演示角色。"""
    real = UserInfo.objects.create_superuser("admin", "admin@corp.local", "RealSuperPwd!")
    original_hash = real.password

    call_command("seed_demo_admin")

    real.refresh_from_db()
    assert real.is_superuser
    assert real.password == original_hash  # 密码未被改成 admin123
    assert not real.roles.exists()


def test_is_destructive_rule_flags_writes():
    def make(name, method):
        return Menu(name=name, method=method, menu_type=Menu.MenuChoices.PERMISSION)

    assert is_destructive(make("destroy:SystemUser", "DELETE"))
    assert is_destructive(make("batchDestroy:SystemRole", "POST"))
    assert is_destructive(make("resetPassword:SystemUser", "POST"))
    assert is_destructive(make("create:SystemRole", "POST"))
    assert is_destructive(make("create:DataDataset", "POST"))
    assert is_destructive(make("mcp:AiMcpServers", "POST"))
    assert not is_destructive(make("list:SystemUser", "GET"))
    assert not is_destructive(make("approve:SystemApprovalInstance", "POST"))
    assert not is_destructive(make("execute:DataDataset", "POST"))
    assert "create:SystemRole" in DENY_PERMISSIONS


# ---------------------------------------------------------------- 字段权限补齐


@pytest.fixture
def field_tree(db):
    """角色字段树：示例模型 + 两个字段节点。"""
    root = ModelLabelField.objects.create(
        name="demo.item", label="示例对象", field_type=ModelLabelField.FieldChoices.ROLE
    )
    for name, label in (("title", "标题"), ("amount", "金额")):
        ModelLabelField.objects.create(
            name=name, label=label, parent=root, field_type=ModelLabelField.FieldChoices.ROLE
        )
    return root


def _bound_permission(field_tree, name="list:SystemApprovalFlow", method="GET"):
    """建一个绑定模型的权限点（字段白名单的适用范围）。"""
    meta = MenuMeta.objects.create(title=name)
    menu = Menu.objects.create(
        name=name,
        path=f"api/{name.split(':')[1].lower()}$",
        menu_type=Menu.MenuChoices.PERMISSION,
        method=method,
        meta=meta,
    )
    menu.model.set([field_tree])
    return menu


def test_seed_fills_field_permission_gaps(demo_dept, demo_role, superuser, field_tree):
    """演示角色被授予的权限点缺字段白名单时自动补齐（页面不再空白）。

    字段权限 fail-closed：缺口组合的接口输出空对象。补齐口径 = 权限点绑定模型的
    角色字段树全字段；已在角色页收敛过的非空白名单不被改写。
    """
    bound = _bound_permission(field_tree)
    narrowed = _bound_permission(field_tree, name="retrieve:SystemApprovalFlow")
    demo_role.menu.add(bound, narrowed)
    # retrieve 上预置一个收敛过的白名单（只给 title）——补齐全流程不得覆盖它
    kept = FieldPermission.objects.create(role=demo_role, menu=narrowed)
    title = ModelLabelField.objects.get(name="title", parent=field_tree)
    kept.field.set([title])

    call_command("seed_demo_admin")

    filled = FieldPermission.objects.get(role=demo_role, menu=bound)
    assert set(filled.field.values_list("name", flat=True)) == {"title", "amount"}
    assert set(kept.field.values_list("name", flat=True)) == {"title"}

    # 幂等：重复执行不再产生补齐
    call_command("seed_demo_admin")
    assert FieldPermission.objects.filter(role=demo_role, menu=bound).count() == 1


def test_seed_clean_prunes_filled_field_permissions(demo_dept, demo_role, superuser, field_tree):
    """--clean-only 回滚到种子口径：种子未声明的补齐项被删除。"""
    bound = _bound_permission(field_tree)
    demo_role.menu.add(bound)

    call_command("seed_demo_admin")
    assert FieldPermission.objects.filter(role=demo_role, menu=bound).exists()

    call_command("seed_demo_admin", clean_only=True)

    assert not FieldPermission.objects.filter(role=demo_role, menu=bound).exists()


def test_seed_clean_keeps_seed_declared_field_permissions(db):
    """clean 的字段权限回滚依据必须覆盖应用层种子（平台层没有该文件的）。

    只读平台层会得到空集合，把种子既有配置与自动补齐项一起删掉。
    """
    from demo_seed.management.commands.seed_demo_admin import Command
    from system.services.seeding import read_model_rows

    seed_role = next(
        row
        for row in read_model_rows("identity.userrole", include_sample=True)
        if row["fields"].get("code") == DEMO_ROLE_CODE
    )
    UserRole.all_objects.filter(code=DEMO_ROLE_CODE).delete()
    role = UserRole.objects.create(pk=seed_role["pk"], name="演示模式", code=DEMO_ROLE_CODE, is_active=True)

    declared = Command()._field_permission_seed_menus(role)
    assert declared  # 应用层种子被读到

    menu_pk = sorted(declared)[0]
    menu = Menu.all_objects.filter(pk=menu_pk).first()
    if menu is None:
        menu = Menu.objects.create(
            pk=menu_pk,
            name="list:SystemUser",
            path="api/identity/user$",
            menu_type=Menu.MenuChoices.PERMISSION,
            method="GET",
            meta=MenuMeta.objects.create(title="种子声明的字段权限点"),
        )
    FieldPermission.objects.create(role=role, menu=menu)

    call_command("seed_demo_admin", clean_only=True)

    assert FieldPermission.objects.filter(role=role, menu=menu).exists()


def test_seed_grants_allow_listed_pages(demo_dept, demo_role, superuser):
    """allow-list 页面及其父级/权限点被授予演示角色（有演示数据的页面可见）。"""
    from demo_seed.permissions import DEMO_PAGE_PATHS

    page_path = DEMO_PAGE_PATHS[0]
    parent_meta = MenuMeta.objects.create(title="业务分组")
    parent = Menu.objects.create(name="业务分组", path="/biz", menu_type=Menu.MenuChoices.MENU, meta=parent_meta)
    page_meta = MenuMeta.objects.create(title="页面")
    page = Menu.objects.create(
        name="SystemUser",
        path=page_path,
        component="system/user/index",
        menu_type=Menu.MenuChoices.MENU,
        parent=parent,
        meta=page_meta,
    )
    perm_meta = MenuMeta.objects.create(title="页面动作")
    perm = Menu.objects.create(
        name="list:SystemApprovalFlow",
        path="api/approval/approval-flows$",
        menu_type=Menu.MenuChoices.PERMISSION,
        method="GET",
        parent=page,
        meta=perm_meta,
    )

    call_command("seed_demo_admin")

    granted = set(demo_role.menu.values_list("pk", flat=True))
    assert {page.pk, parent.pk, perm.pk} <= granted


def test_seed_isolates_demo_dept_tree(demo_role, superuser):
    """演示部门必须是顶层；示例研发/财务部挂到演示部门；test 部门移出。"""

    xadmin = DeptInfo.objects.create(name="xAdmin管理团队", code="xadmin")
    demo = DeptInfo.objects.create(name="演示部门", code="demo", parent=xadmin)
    rd = DeptInfo.objects.create(name="示例-研发部", code="demo_rd")
    test = DeptInfo.objects.create(name="测试部门", code="test", parent=demo)
    default = DeptInfo.objects.create(name="默认部门", code="default", parent=xadmin)

    call_command("seed_demo_admin")

    demo.refresh_from_db()
    rd.refresh_from_db()
    test.refresh_from_db()
    default.refresh_from_db()
    assert demo.parent_id is None
    assert rd.parent_id == demo.pk
    assert test.parent_id is None
    assert default.parent_id is None


def test_seed_backfills_demo_book_scope(demo_role, superuser):
    """示例书籍的 dept_belong 为空时回填到演示部门（数据权限可见）。"""

    from demo.models import Book
    from demo_seed.management.commands.seed_demo_book import DEMO_BOOKS

    demo = DeptInfo.objects.create(name="演示部门", code="demo")
    demo_name = DEMO_BOOKS[0]["name"]
    book = Book.objects.create(
        name=demo_name,
        isbn="978-0-000-00000-0",
        author="demo",
        price=1.0,
        admin=superuser,
        admin2=superuser,
    )
    assert book.dept_belong_id is None

    call_command("seed_demo_admin")

    book.refresh_from_db()
    assert book.dept_belong_id == demo.pk


def test_seed_backfill_does_not_touch_real_books(demo_role, superuser):
    """回填范围只认演示数据：真实数据（非演示固定名称）的空归属不得被挂到演示部门。

    历史实现按「demo.book 全表 dept_belong 为空」回填，真实数据与演示数据同库时
    会把真实书籍的归属改写成演示部门（越界写）。
    """

    from demo.models import Book

    DeptInfo.objects.create(name="演示部门", code="demo")
    real = Book.objects.create(
        name="真实业务书籍",
        isbn="978-0-000-00000-1",
        author="corp",
        price=9.9,
        admin=superuser,
        admin2=superuser,
    )

    call_command("seed_demo_admin")

    real.refresh_from_db()
    assert real.dept_belong_id is None


def test_backfill_skips_models_absent_from_registry(db):
    """模块裁剪（应用/模型未注册）时回填按 0 跳过，而不是让整条命令抛 LookupError。

    ``django.apps.get_model`` 对未注册的 app/模型抛 LookupError（不返回 None），
    自愈任务每天调用本命令，裁剪发行版里 demo / approval 可能不在注册表内。
    """
    from demo_seed.management.commands.seed_demo_admin import _backfill_dept_belong

    assert _backfill_dept_belong("ghost_app.somemodel") == 0
    assert _backfill_dept_belong("demo.not_a_model", demo_names=("示例",)) == 0


# ---------------------------------------------------------------- 任务二：补充数据


@pytest.fixture
def extras_org(db):
    """岗位/打标所需的演示组织与用户。"""
    rd = DeptInfo.objects.create(code="demo_rd", name="示例-研发部", rank=900, is_active=True)
    fin = DeptInfo.objects.create(code="demo_fin", name="示例-财务部", rank=900, is_active=True)
    for username in POST_ASSIGN:
        if username == ADMIN_USERNAME:
            continue
        UserInfo.objects.create_user(username=username, password=None)
    return rd, fin


@pytest.fixture
def builtin_tags(db):
    # 内置标签由 post_migrate 同步（system/builtin.py），测试库已存在，直接复用
    tags = []
    for name in ("重点", "待跟进", "归档"):
        tag, _created = Tag.objects.get_or_create(name=name, defaults={"builtin": True})
        tags.append(tag)
    return tags


def test_demo_sources_resolved_to_contract_objects(db):
    """演示消息出处：标题字符串按知识库文档解析为契约对象；文档缺失时为空列表。"""
    from ai.models.ai import AiKnowledgeDocument
    from demo_seed.management.commands.seed_demo_extras import Command

    command = Command()
    assert command._demo_message_extra({"sources": ["缺失文档"]})["sources"] == []
    doc = AiKnowledgeDocument.objects.create(
        title="演示-新员工入职指南",
        path="upload/1/演示-新员工入职指南.md",
        content="# 指南",
        content_hash="hash",
    )
    extra = command._demo_message_extra({"demo": True, "sources": ["演示-新员工入职指南"]})
    assert extra["sources"] == [{"title": doc.title, "path": doc.path, "chunk_index": 0}]


def test_extras_creates_and_cleans_all(demo_dept, extras_org, builtin_tags, superuser):
    call_command("seed_demo_admin")
    call_command("seed_demo_extras")

    posts = Post.objects.filter(code__startswith=POST_CODE_PREFIX)
    assert posts.count() == len(POST_PLAN)
    assert posts.filter(dept__isnull=True).exists()  # 全组织通用岗
    assert posts.filter(is_active=False).exists()  # 停用岗位
    admin = UserInfo.objects.get(username=ADMIN_USERNAME)
    assert admin.posts.exists()

    assert TaggedItem.objects.filter(tag__builtin=True).count() >= 2
    assert AiChatMessage.objects.filter(extra__demo=True).count() == len(AI_MESSAGE_PLAN)
    assert ExportRecord.objects.filter(pk__in=EXPORT_PKS).count() == 3
    assert set(ExportRecord.objects.filter(pk__in=EXPORT_PKS).values_list("status", flat=True)) == {
        ExportRecord.Status.SUCCESS,
        ExportRecord.Status.RUNNING,
        ExportRecord.Status.FAILURE,
    }

    # 幂等：重复执行不重复
    call_command("seed_demo_extras")
    assert Post.all_objects.filter(code__startswith=POST_CODE_PREFIX).count() == len(POST_PLAN)
    assert AiChatMessage.objects.filter(extra__demo=True).count() == len(AI_MESSAGE_PLAN)
    assert ExportRecord.objects.filter(pk__in=EXPORT_PKS).count() == 3

    call_command("seed_demo_extras", clean_only=True)
    assert Post.all_objects.filter(code__startswith=POST_CODE_PREFIX).count() == 0
    assert TaggedItem.objects.filter(tag__builtin=True).count() == 0
    assert AiChatMessage.objects.filter(extra__demo=True).count() == 0
    assert ExportRecord.objects.filter(pk__in=EXPORT_PKS).count() == 0
    # 内置标签本体不受清理影响
    assert Tag.objects.filter(builtin=True).count() == len(builtin_tags)


def test_extras_clean_removes_legacy_export_rows(demo_dept, superuser):
    """旧段（曾与菜单段同值）的历史导出记录在清理时一并移除，不在导出中心留重名残留。"""
    from demo_seed.management.commands.seed_demo_extras import EXPORT_PLAN

    ExportRecord.objects.create(
        pk="6eed000c-0000-4000-8000-000000000001",
        name=EXPORT_PLAN[0]["name"],
        module=EXPORT_PLAN[0]["module"],
        path=EXPORT_PLAN[0]["path"],
    )
    call_command("seed_demo_extras")
    call_command("seed_demo_extras", clean_only=True)

    names = [item["name"] for item in EXPORT_PLAN]
    assert not ExportRecord.objects.filter(name__in=names).exists()


def test_export_record_pks_use_own_segment():
    """导出记录的固定 pk 段不得与其他演示数据复用（同段不同表会让按 pk 搜日志误判）。"""
    from demo_seed.management.commands._seed_demo_flows_data import ALL_DEMO_PKS
    from demo_seed.management.commands.seed_demo_book import (
        DIR_META_PK,
        DIR_PK,
        FLOW_PK,
        MENU_META_PK,
        MENU_PK,
        NODE_PK,
    )
    from demo_seed.management.commands.seed_demo_content import DELEGATION_PK, DELIVERY_PKS
    from demo_seed.management.commands.seed_demo_leave import LEAVE_PKS

    others = {
        *ALL_DEMO_PKS,
        *LEAVE_PKS,
        *DELIVERY_PKS,
        DELEGATION_PK,
        DIR_PK,
        MENU_PK,
        DIR_META_PK,
        MENU_META_PK,
        FLOW_PK,
        NODE_PK,
    }
    assert len(set(EXPORT_PKS)) == len(EXPORT_PKS)
    assert not set(EXPORT_PKS) & others
    assert {pk.split("-", 1)[0] for pk in EXPORT_PKS} == {"6eed0005"}


def test_real_admin_account_not_hijacked_or_deleted(demo_dept, demo_role, superuser):
    """同名真实普通账号（无演示标记）不得被重置口令、改角色或清理删除。"""
    real = UserInfo.objects.create_user(
        username=ADMIN_USERNAME, password="Real@123456", email="real-admin@corp.example"
    )
    original_password = real.password

    call_command("seed_demo_admin")

    real.refresh_from_db()
    assert real.password == original_password
    assert real.email == "real-admin@corp.example"
    assert not real.roles.filter(code=DEMO_ROLE_CODE).exists()

    call_command("seed_demo_admin", clean_only=True)
    assert UserInfo.all_objects.filter(pk=real.pk).exists()
