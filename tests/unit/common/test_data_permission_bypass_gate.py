# -*- coding: utf-8 -*-
"""数据权限旁路巡检门禁：自行声明 ``filter_backends`` 的视图必须显式登记。

DRF 默认过滤链（``DEFAULT_FILTER_BACKENDS``）含 ``BaseDataPermissionFilter``；视图一旦自行
声明 ``filter_backends``，行级数据权限默认被静默摘除——漏一个类，该视图的全部行级授权就
不生效。本门禁扫描 URLconf 中所有注册视图：生效的 ``filter_backends`` 不含
``BaseDataPermissionFilter`` 的，必须出现在下方登记表（写明替代范围过滤器或豁免理由）；
新增旁路未登记、或移除旁路后登记失效，均失败。
"""

from collections.abc import Iterator
from typing import Any

from django.urls import get_resolver
from django.urls.resolvers import URLPattern, URLResolver

from common.core.filter import BaseDataPermissionFilter

#: 显式摘除 ``BaseDataPermissionFilter`` 的视图登记：``"模块.类名" -> 说明``。
#: 替代范围过滤器（如 ``ApprovalScopeFilter`` / ``RecordOwnerFilter``）写替代口径；
#: 其余为「未接入行级数据权限过滤器」的显式登记（沿用现行可见范围，待按域收口）。
#: 新增旁路必须在此登记；本表是冻结清单，只减不增。
_UNSCOPED = "未接入行级数据权限过滤器：沿用现行可见范围（显式登记，待按域收口）"

SCOPE_EXEMPT_VIEWS: dict[str, str] = {
    # —— 替代范围过滤器（视图自管行范围） ——
    "system.views.user.configs.ConfigsViewSet": "OwnerUserFilter：按当前用户收敛（用户个人配置）",
    "approval.views.approval.ApprovalRequestViewSet": "ApprovalScopeFilter：审批实例参与人范围",
    "approval.views.approval_flow.ApprovalInstanceViewSet": "ApprovalInstanceScopeFilter：审批实例范围",
    "approval.views.leave.LeaveViewSet": "LeaveScopeFilter：请假申请人范围",
    "task.views.admin.export.ExportRecordViewSet": "RecordOwnerFilter：记录归属范围",
    "task.views.admin.import_.ImportRecordViewSet": "RecordOwnerFilter：记录归属范围",
    "task.views.admin.import_.ImportTemplateViewSet": "ImportTemplateScopeFilter：模板归属范围",
    # —— 未接入行级数据权限过滤器（显式登记） ——
    "ai.views.knowledge.AiKnowledgeDocumentViewSet": _UNSCOPED,
    "ai.views.mcp_audit.McpCallLogViewSet": _UNSCOPED,
    "ai.views.mcp_client.McpServerViewSet": _UNSCOPED,
    "ai.views.profiles.AiProfileViewSet": _UNSCOPED,
    "approval.views.approval_delegation.ApprovalDelegationViewSet": _UNSCOPED,
    "approval.views.approval_flow.ApprovalFlowViewSet": _UNSCOPED,
    "approval.views.approval_rule.ApprovalRuleViewSet": _UNSCOPED,
    "dataset.views.dataset.DashboardViewSet": _UNSCOPED,
    "dataset.views.dataset.DatasetViewSet": _UNSCOPED,
    "dataset.views.dform.DynamicFormViewSet": _UNSCOPED,
    "dataset.views.dform_submission.DynamicFormSubmissionViewSet": _UNSCOPED,
    "dataset.views.report.ReportViewSet": _UNSCOPED,
    "dataset.views.screen.ScreenClipboardViewSet": _UNSCOPED,
    "dataset.views.screen.ScreenTemplateViewSet": _UNSCOPED,
    "dataset.views.screen.ScreenViewSet": _UNSCOPED,
    "identity.views.user.token.PersonalAccessTokenViewSet": _UNSCOPED,
    "notifications.views.user_site_msg.UserSiteMessageViewSet": _UNSCOPED,
    "open_platform.views.webhook.WebhookDeliveryViewSet": _UNSCOPED,
    "open_platform.views.webhook.WebhookSubscriptionViewSet": _UNSCOPED,
    "system.views.admin.codegen_plan.CodegenPlanViewSet": _UNSCOPED,
    "system.views.admin.saved_view.SavedListViewSet": _UNSCOPED,
    "system.views.platform.tag.TagViewSet": _UNSCOPED,
}


def _iter_patterns(patterns: list[Any], namespace: str = "") -> Iterator[tuple[str, Any]]:
    for entry in patterns:
        if isinstance(entry, URLResolver):
            prefix = f"{namespace}{entry.pattern}" if namespace else str(entry.pattern)
            yield from _iter_patterns(entry.url_patterns, prefix)
        elif isinstance(entry, URLPattern):
            yield namespace, entry.callback


def registered_view_classes() -> set[type]:
    """URLconf 中注册的全部视图类（ViewSet / APIView 均含 ``cls`` 属性）。"""
    classes: set[type] = set()
    for _namespace, callback in _iter_patterns(get_resolver().url_patterns):
        cls = getattr(callback, "cls", None)
        if isinstance(cls, type):
            classes.add(cls)
    return classes


def data_scope_bypasses() -> dict[str, list[str]]:
    """生效过滤链非空且不含 ``BaseDataPermissionFilter`` 的视图：``"模块.类名" -> [后端类名]``。

    无过滤链的普通 ``APIView``（``filter_backends`` 未声明 / 为空）不在数据权限过滤链的
    作用面内，不计入。
    """
    bypasses: dict[str, list[str]] = {}
    for view_cls in registered_view_classes():
        backends = tuple(getattr(view_cls, "filter_backends", ()) or ())
        if not backends or BaseDataPermissionFilter in backends:
            continue
        bypasses[f"{view_cls.__module__}.{view_cls.__qualname__}"] = [backend.__name__ for backend in backends]
    return bypasses


def test_every_data_scope_bypass_is_registered() -> None:
    bypasses = data_scope_bypasses()
    unregistered = sorted(set(bypasses) - set(SCOPE_EXEMPT_VIEWS))
    stale = sorted(set(SCOPE_EXEMPT_VIEWS) - set(bypasses))
    assert not unregistered, (
        "以下视图自行声明了 filter_backends 且不含 BaseDataPermissionFilter（行级数据权限被摘除），"
        f"须接入 BaseDataPermissionFilter / 替代范围过滤器，或在 SCOPE_EXEMPT_VIEWS 登记理由：{unregistered}"
    )
    assert not stale, f"以下登记已失效（视图已接入行级数据权限或已删除），请清理 SCOPE_EXEMPT_VIEWS：{stale}"


def test_exempt_reason_is_documented() -> None:
    empty = sorted(name for name, reason in SCOPE_EXEMPT_VIEWS.items() if not reason.strip())
    assert not empty, f"豁免登记必须写明替代口径或理由：{empty}"
