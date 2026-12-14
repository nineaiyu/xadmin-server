# -*- coding: utf-8 -*-
"""seed_demo_book：图书上架示例种子的幂等 / 清理 / 权限点清单守护。

三条纪律：
1. 幂等：重复执行不产生重复行（固定 pk update_or_create）；
2. 清理：--clean-only 移除流程 / 菜单 / 权限点与二次确认拦截路径，且不动其他配置项；
3. 清单对齐：``BookViewSet`` 的每个 action 都必须在 ``PERMISSION_PLAN`` 登记
   （demo 路由不参与 loadjson 权限点扫描，漏登记 = 非超管 403 且 CI 不报）。
"""

import pytest
from django.core.management import call_command

from approval.models.approval import ApprovalFlow, ApprovalFlowNode
from common.core.config import SysConfig
from demo_seed.management.commands.seed_demo_book import (
    APPROVAL_PATTERNS,
    DIR_META_PK,
    FLOW_PK,
    MENU_META_PK,
    MENU_PK,
    NODE_PK,
    PERMISSION_PK_PREFIX,
    PERMISSION_PLAN,
)
from system.models import Menu, MenuMeta

pytestmark = pytest.mark.django_db

PERMISSION_PKS = [f"{PERMISSION_PK_PREFIX}{index:02d}" for index in range(1, len(PERMISSION_PLAN) + 1)]


def _to_action(method_name: str) -> str:
    """ViewSet 方法名 → 权限点动作名（batch_destroy → batchDestroy）。"""
    head, *tail = method_name.split("_")
    return head + "".join(part.title() for part in tail)


class TestSeedDemoBook:
    def test_generate_is_idempotent_and_cleanable(self):
        call_command("seed_demo_book")

        flow = ApprovalFlow.objects.get(pk=FLOW_PK)
        assert flow.code == "demo_book"
        assert ApprovalFlowNode.objects.filter(pk=NODE_PK, flow=flow).exists()
        assert Menu.objects.filter(pk=MENU_PK, menu_type=Menu.MenuChoices.MENU).exists()
        assert Menu.objects.filter(parent_id=MENU_PK, menu_type=Menu.MenuChoices.PERMISSION).count() == len(
            PERMISSION_PLAN
        )
        paths = SysConfig.APPROVAL_REQUIRED_PATHS or []
        for pattern in APPROVAL_PATTERNS:
            assert pattern in paths

        # 幂等：重复执行不产生重复行
        call_command("seed_demo_book")
        assert ApprovalFlow.objects.filter(pk=FLOW_PK).count() == 1
        assert ApprovalFlowNode.objects.filter(pk=NODE_PK).count() == 1
        assert Menu.all_objects.filter(pk=MENU_PK).count() == 1
        assert Menu.all_objects.filter(parent_id=MENU_PK, menu_type=Menu.MenuChoices.PERMISSION).count() == len(
            PERMISSION_PLAN
        )
        assert list(SysConfig.APPROVAL_REQUIRED_PATHS or []).count(APPROVAL_PATTERNS[0]) == 1

        # 清理：流程 / 菜单 / 权限点 / 拦截路径全部移除
        call_command("seed_demo_book", clean_only=True)
        assert not ApprovalFlow.objects.filter(pk=FLOW_PK).exists()
        assert not ApprovalFlowNode.objects.filter(pk=NODE_PK).exists()
        assert not Menu.all_objects.filter(pk__in=[MENU_PK, *PERMISSION_PKS]).exists()
        assert not MenuMeta.objects.filter(pk__in=[DIR_META_PK, MENU_META_PK]).exists()
        paths = SysConfig.APPROVAL_REQUIRED_PATHS or []
        for pattern in APPROVAL_PATTERNS:
            assert pattern not in paths

    def test_clean_only_keeps_other_paths(self):
        """清理只移出 demo 的拦截路径，不影响其他已配置项。"""
        SysConfig.set_value("APPROVAL_REQUIRED_PATHS", ["api/identity/role/"])
        call_command("seed_demo_book")
        call_command("seed_demo_book", clean_only=True)
        assert SysConfig.APPROVAL_REQUIRED_PATHS == ["api/identity/role/"]

    def test_demo_books_and_periodic_task(self, superuser):
        """示例书籍（开箱即演示）+ 周期任务种子：幂等生成、软删复活、清理移除。"""
        from django_celery_beat.models import PeriodicTask

        from demo.models import Book
        from demo_seed.management.commands.seed_demo_book import DEMO_BOOKS, PERIODIC_TASK_NAME, PERIODIC_TASK_PATH

        names = [item["name"] for item in DEMO_BOOKS]
        call_command("seed_demo_book")
        assert Book.objects.filter(name__in=names).count() == len(DEMO_BOOKS)
        # 专用字段教学样本随种子带值（phone / color / rich_text）
        payloads = {item["name"]: item for item in DEMO_BOOKS}
        for name, payload in payloads.items():
            book = Book.objects.get(name=name)
            assert book.contact_phone == payload["contact_phone"]
            assert book.theme_color == payload["theme_color"]
            assert book.introduction == payload["introduction"]
        task = PeriodicTask.objects.get(name=PERIODIC_TASK_NAME)
        assert task.task == PERIODIC_TASK_PATH
        assert task.enabled is False  # 默认停用，任务管理页手动启用/立即运行

        # 幂等：重复执行不产生重复数据
        call_command("seed_demo_book")
        assert Book.all_objects.filter(name__in=names).count() == len(DEMO_BOOKS)
        assert PeriodicTask.objects.filter(name=PERIODIC_TASK_NAME).count() == 1

        # 存量演示书（升级前旧数据）：新字段空值重跑补齐；已编辑过的值不被覆盖
        legacy = Book.objects.get(name=names[1])
        legacy.contact_phone = ""
        legacy.theme_color = "#123456"
        legacy.save()
        call_command("seed_demo_book")
        refreshed = Book.objects.get(pk=legacy.pk)
        assert refreshed.contact_phone != ""  # 空值兜底补上演示值
        assert refreshed.theme_color == "#123456"  # 用户改过的颜色保留

        # 曾在回收站的示例书籍重复执行后自动复活
        pk = Book.objects.get(name=names[0]).pk
        Book.objects.get(pk=pk).delete()
        assert not Book.objects.filter(pk=pk).exists()
        call_command("seed_demo_book")
        assert Book.objects.filter(pk=pk).exists()

        # 清理：示例数据与周期任务一并移除
        call_command("seed_demo_book", clean_only=True)
        assert not Book.all_objects.filter(name__in=names).exists()
        assert not PeriodicTask.objects.filter(name=PERIODIC_TASK_NAME).exists()

    def test_clean_only_unsticks_books_in_approval(self, superuser):
        """卸载会删掉在途实例：业务单必须退回草稿，不能停在「审批中」。"""
        from demo.models import Book
        from demo.services import submit_book
        from identity.models import UserInfo

        # 审批人不能是申请人本人（引擎剔除）：另建一个超管，种子会把它写进节点审批人
        UserInfo.objects.create_superuser("book_approver", "book_approver@test.local", "TestPwd123!")
        call_command("seed_demo_book")
        book = Book.objects.create(
            name="审批中的书", isbn="978-7-111-00009-9", author="xadmin", admin=superuser, admin2=superuser
        )
        ok, detail = submit_book(book, superuser)
        assert ok, detail
        book.refresh_from_db()
        assert book.status == Book.Status.PENDING

        call_command("seed_demo_book", clean_only=True)

        book.refresh_from_db()
        assert book.instance_id is None
        assert book.status == Book.Status.DRAFT

    def test_field_tree_root_missing_warns(self):
        """字段树根缺失时明确告警（含根 key 与后果），不当成正常路径静默跳过。"""
        from io import StringIO

        out = StringIO()
        call_command("seed_demo_book", stdout=out)

        text = out.getvalue()
        assert "demo.book" in text, "告警必须带上缺失的字段树根 key"
        assert "fail-closed" in text and "空对象" in text, "告警必须说明后果"
        # 告警不改变正常路径：菜单与权限点照常生成
        assert Menu.objects.filter(parent_id=MENU_PK, menu_type=Menu.MenuChoices.PERMISSION).count() == len(
            PERMISSION_PLAN
        )

    def test_field_tree_root_binds_permission_menus(self):
        """字段树根存在时权限点绑定模型，且不输出缺失告警。"""
        from io import StringIO

        from system.models import ModelLabelField

        root = ModelLabelField.objects.create(
            name="demo.book", label="示例书籍", field_type=ModelLabelField.FieldChoices.ROLE
        )
        out = StringIO()
        call_command("seed_demo_book", stdout=out)

        assert "field tree root missing" not in out.getvalue()
        bound = Menu.objects.get(pk=PERMISSION_PKS[0])
        assert list(bound.model.values_list("pk", flat=True)) == [root.pk]

    def test_permission_plan_covers_viewset_actions(self):
        """BookViewSet 的自定义 action（含继承）必须登记在 PERMISSION_PLAN。

        口径：``@action`` 装饰的方法（``.mapping``）除元数据端点（search-columns /
        search-fields 与标准 CRUD 同口径，无需独立权限点）外都在计划内；
        计划内的动作也必须真实存在（标准 CRUD 或自定义 action）。
        """
        from demo.views import BookViewSet

        metadata_actions = {"search_columns", "search_fields", "metadata"}
        # 页面级权限：非 ViewSet action（如行级变更历史查操作日志端点），同样需要登记
        page_level = {"changeHistory"}
        # 权限点名 → ViewSet 方法名：回收站列表在框架内统一命名为 recycleList
        # （与 loadjson 里其余模型的 recycleList:SystemXxx 一致），而方法名是 recycle
        aliases = {"recycleList": "recycle"}
        mapping_actions = {
            name
            for klass in BookViewSet.__mro__
            for name, attr in vars(klass).items()
            if callable(attr) and hasattr(attr, "mapping")
        }
        planned = {aliases.get(item[0], item[0]) for item in PERMISSION_PLAN}
        mapped = {_to_action(name) for name in mapping_actions - metadata_actions}

        # 1) 自定义 action（非元数据）必须登记
        assert mapped <= planned
        # 2) 标准 CRUD 必须存在，且计划内的动作均由「标准 CRUD ∪ 自定义 action ∪ 页面级权限」覆盖
        standard = {"list", "create", "retrieve", "update", "partialUpdate", "destroy"}
        for method in ("list", "create", "retrieve", "update", "partial_update", "destroy"):
            assert hasattr(BookViewSet, method), f"BookViewSet 缺少标准 CRUD 方法 {method}"
        assert planned <= (mapped | standard | page_level)
