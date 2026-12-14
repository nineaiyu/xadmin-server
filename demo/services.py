#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""demo 业务与框架能力的挂接示例：上架审批（审批流引擎）与终态回写。

示范三件事（对应文档中心的审批流引擎接入口径）：

1. **提交**：校验业务状态 → 解析启用的流程定义 → ``create_instance``
   （``biz_type`` / ``biz_id`` 绑定业务单）→ 业务单置 PENDING 并挂上实例；
2. **回写**：实例终态经 ``approval_instance_finished`` 信号（``approval/signal_handler.py``
   的接收器按 ``biz_type`` 经 ``approval/biz_sync.py`` 注册表分发）回到 :func:`sync_book_instance`，
   把 APPROVED / REJECTED / CANCELLED 同步为业务状态；
3. **组织方式**：跨 app 的引擎调用一律**函数内惰性导入**（跨 app import 门禁合规），
   与 ``approval/utils/leave.py`` 的请假业务接入互为对照。
"""

from typing import TYPE_CHECKING

from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from common.utils import get_logger

if TYPE_CHECKING:  # 仅类型检查期导入：运行期仍走函数内惰性导入（app 装载顺序）
    from approval.models.approval import ApprovalFlow, ApprovalInstance
    from demo.models import Book
    from identity.models import UserInfo

logger = get_logger(__name__)

# 业务标识：ApprovalInstance.biz_type / approval_instance_finished 分发键
BOOK_BIZ_TYPE = "demo_book"
# 流程定义 code：由 seed_demo_book 命令灌入（流程列表可见；停用即拒绝提交）
BOOK_FLOW_CODE = "demo_book"


def _models() -> type[Book]:
    """延迟导入模型：避免 app 装载期的导入顺序问题。"""
    from demo.models import Book

    return Book


def resolve_book_flow() -> ApprovalFlow | None:
    """解析上架审批流程定义（code=demo_book 的启用流程）；缺失返回 None。"""
    from approval.models.approval import ApprovalFlow

    flow: ApprovalFlow | None = ApprovalFlow.objects.filter(code=BOOK_FLOW_CODE, is_active=True).first()
    return flow


def submit_book(book: Book, user: UserInfo) -> tuple[bool, str | None]:
    """提交上架审批：返回 (ok, detail)。

    仅「草稿 / 已驳回」可提交（审批中在途、已上架不可重提）；无可用流程定义时
    拒绝提交并提示（fail-closed，不静默直通——缺流程是配置问题，不该假装成功）。
    审批中但没有在途实例（实例被清理）的存量单视为可重提，避免状态机永久卡死。
    """
    Book = _models()
    # 审批中判定带实例条件：实例被删除 / 回收后 FK 置空，业务单仍停在 PENDING，
    # 此时既无待办可审批、又不能重提，单据会永久卡死——放行重提即自愈
    if book.status == Book.Status.PENDING and book.instance_id is not None:
        return False, _("This book is already under approval")
    if book.status == Book.Status.ON_SHELF:
        return False, _("This book is already on shelf")

    flow = resolve_book_flow()
    if flow is None:
        return False, _("No active on-shelf approval flow found (code: %(code)s), please run seed_demo_book first") % {
            "code": BOOK_FLOW_CODE
        }

    from approval.services.approval_flow import create_instance

    instance, error = create_instance(
        flow=flow,
        applicant=user,
        title=_("Book on-shelf: %(name)s") % {"name": book.name},
        # 表单数据随实例快照（流程条件节点 / 字段审批人可按这些 key 取值）
        form_data={
            "name": book.name,
            "isbn": book.isbn,
            "author": book.author,
            "publisher": book.publisher,
            "price": float(book.price or 0),
        },
        biz_type=BOOK_BIZ_TYPE,
        biz_id=str(book.pk),
    )
    if error:
        return False, error

    # 驳回后重提直接把业务单指向最新实例：旧终态实例仅作历史轨迹保留（审批记录
    # 可查），业务单生效口径始终以最新实例为准——不迁移也不归档旧实例
    book.instance = instance
    book.status = Book.Status.PENDING
    book.modifier = user
    book.save(update_fields=["instance", "status", "modifier", "updated_time"])
    return True, _("On-shelf approval submitted")


def sync_book_instance(instance: ApprovalInstance, status: str, reason: str = "") -> None:
    """审批终态回写业务单：由 ``approval/signal_handler.py`` 按 biz_type 分发调用（幂等）。

    - APPROVED → 已上架（同时启用 ``is_active``，演示「审批通过产生业务效果」）；
    - REJECTED → 已驳回；CANCELLED → 回到草稿。
    """
    from approval.models.approval import ApprovalInstance

    if getattr(instance, "biz_type", "") != BOOK_BIZ_TYPE or not instance.biz_id:
        return
    Book = _models()
    status = str(status)
    mapping = {
        str(ApprovalInstance.Status.APPROVED): Book.Status.ON_SHELF,
        str(ApprovalInstance.Status.REJECTED): Book.Status.REJECTED,
        str(ApprovalInstance.Status.CANCELLED): Book.Status.DRAFT,
    }
    if status not in mapping:
        return
    book = Book.objects.filter(pk=instance.biz_id).first()
    if book is None:
        logger.warning(
            "demo book sync skipped, business row missing. instance:%s biz_id:%s", instance.pk, instance.biz_id
        )
        return
    target = mapping[status]
    # 终态回写只推进业务状态，不触碰 modifier：审批期间可能有管理员编辑过书籍，
    # 把修改人覆盖为审批实例创建人会抹掉真实的编辑痕迹（修改人语义留给业务编辑路径）
    update_fields = ["status", "updated_time"]
    book.status = target
    if target == Book.Status.ON_SHELF:
        if not book.is_active:
            # 审批通过顺带启用（演示「审批结果产生业务效果」）
            book.is_active = True
            update_fields.append("is_active")
        if book.on_shelf_time is None:
            book.on_shelf_time = timezone.now()
            update_fields.append("on_shelf_time")
    book.save(update_fields=update_fields)
    logger.info("demo book status synced by approval instance. book:%s status:%s reason:%s", book.pk, target, reason)
