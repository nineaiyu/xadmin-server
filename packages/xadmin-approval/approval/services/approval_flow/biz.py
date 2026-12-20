#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""审批流实例的关联业务对象摘要：biz_type 白名单渲染器。

实例详情页展示「关联业务对象当前状态」卡片：审批人不必跳到业务页就能确认
申请对象是否仍然存在、当前业务状态是什么（驳回 / 重提后同步刷新）。

- 白名单渲染（dform_submission / leave / demo_book，即已接入的三类）；
- 业务行不可达（已删除 / 模块裁剪）返回 missing=True，前端按「对象已不可达」降级；
- 只读、异常隔离（渲染失败不影响实例详情本身）。
"""

from collections.abc import Iterator
from typing import Any

from django.utils.translation import gettext_lazy as _

from common.core.capability import (
    get_capability,
    get_capability_record,
    list_capabilities,
    register_builtin_capability,
    register_capability,
    reset_capabilities,
)
from common.core.plugin.spi_conflicts import (
    POLICY_CAPABILITY_FIRST,
    SOURCE_EXTENSION,
    SpiCandidate,
    resolve_spi_conflict,
)
from common.utils import get_logger

logger = get_logger(__name__)

#: biz 渲染器在统一能力注册表中的命名前缀（``approval.biz_renderer.<biz_type>``）
BIZ_RENDERER_CAPABILITY_PREFIX = "approval.biz_renderer."

MAX_FIELDS = 8


def biz_renderer_capability_name(biz_type: str) -> str:
    """biz_type 对应的统一能力名（``approval.biz_renderer.<biz_type>``）。"""
    return f"{BIZ_RENDERER_CAPABILITY_PREFIX}{biz_type}"


def _text(value: Any) -> str:
    """DictChoiceField 形态（{value,label}）或标量 → 展示文本。"""
    if isinstance(value, dict):
        return str(value.get("label") or value.get("value") or "")
    return "" if value is None else str(value)


def _missing(biz_type: str, label: Any = None) -> dict[str, Any]:
    return {
        "type": biz_type,
        "label": str(label) if label else biz_type,
        "title": "",
        "status": "",
        "fields": [],
        "missing": True,
    }


def _render_dform_submission(instance: Any) -> dict[str, Any]:
    from dataset.contracts import DynamicFormSubmission

    row = DynamicFormSubmission.objects.select_related("form", "creator").filter(pk=instance.biz_id).first()
    if row is None:
        return _missing("dform_submission", _("Dynamic form"))
    return {
        "type": "dform_submission",
        "label": str(_("Dynamic form")),
        "title": getattr(row.form, "name", "") or "",
        "status": _text(row.get_status_display() if row.status else ""),
        "fields": [
            {"label": str(_("Submitted by")), "value": getattr(row.creator, "username", "") or ""},
        ],
        "missing": False,
    }


def _render_leave(instance: Any) -> dict[str, Any]:
    from approval.models.leave import Leave

    row = Leave.objects.filter(pk=instance.biz_id).first()
    if row is None:
        return _missing("leave", _("Leave request"))
    return {
        "type": "leave",
        "label": str(_("Leave request")),
        "title": row.approval_title,
        "status": row.get_status_display(),
        "fields": [
            {"label": str(_("Reason")), "value": (row.reason or "")[:80]},
        ],
        "missing": False,
    }


def _render_demo_book(instance: Any) -> dict[str, Any]:
    from django.apps import apps

    try:
        model = apps.get_model("demo", "Book")
    except LookupError:
        # 模块裁剪（demo 未注册）时降级展示，不影响实例详情
        return _missing("demo_book", _("Book"))
    row = model.objects.filter(pk=instance.biz_id).first()
    if row is None:
        return _missing("demo_book", _("Book"))
    return {
        "type": "demo_book",
        "label": str(_("Book")),
        "title": str(row)[:120],
        "status": _text(getattr(row, "get_status_display", lambda: "")()),
        "fields": [],
        "missing": False,
    }


#: 内置 biz_type 渲染器（登记为内核内置能力；运行期扩展写入覆盖层）
_BUILTIN_RENDERERS: dict[str, Any] = {
    "dform_submission": _render_dform_submission,
    "leave": _render_leave,
    "demo_book": _render_demo_book,
}
for _biz_type, _renderer in _BUILTIN_RENDERERS.items():
    register_builtin_capability(
        biz_renderer_capability_name(_biz_type),
        _renderer,
        version="1",
        package="approval",
        metadata={"kind": "approval.biz_renderer", "biz_type": _biz_type},
    )


class _BizRendererRegistry:
    """``Registry`` 兼容视图：读写统一能力注册表 ``approval.biz_renderer.*``。"""

    _name = "approval_biz_renderers"

    def register(self, key: Any, value: Any, *, override: bool = False) -> None:
        biz_type = str(key)
        existing: list[SpiCandidate] = []
        record = get_capability_record(biz_renderer_capability_name(biz_type))
        if record is not None:
            existing.append(SpiCandidate(key=biz_type, source="capability", package=record.package))
        for contribution in _extension_contributions(biz_type):
            existing.append(
                SpiCandidate(
                    key=biz_type,
                    source=SOURCE_EXTENSION,
                    priority=int(contribution.priority or 0),
                    package=contribution.package,
                    contribution_id=contribution.contribution_id,
                )
            )
        decision = resolve_spi_conflict(
            SpiCandidate(key=biz_type, source="capability", package="approval"),
            existing,
            policy=POLICY_CAPABILITY_FIRST,
            override=override,
        )
        if not decision.accepted:
            raise ValueError(f"registry {self._name!r}: key {key!r} already declared")
        register_capability(
            biz_renderer_capability_name(biz_type),
            value,
            version="1",
            package="approval",
            metadata={"kind": "approval.biz_renderer", "biz_type": biz_type},
            replace=override,
        )

    def get(self, key: Any, default: Any = None) -> Any:
        return get_capability(biz_renderer_capability_name(str(key)), default)

    def reset(self) -> None:
        reset_capabilities(prefix=BIZ_RENDERER_CAPABILITY_PREFIX)

    def items(self) -> Any:
        return {
            name.removeprefix(BIZ_RENDERER_CAPABILITY_PREFIX): record.provider
            for name, record in list_capabilities(prefix=BIZ_RENDERER_CAPABILITY_PREFIX).items()
        }.items()

    def keys(self) -> Any:
        return [key for key, _value in self.items()]

    def values(self) -> Any:
        return [value for _key, value in self.items()]

    def __iter__(self) -> Iterator[Any]:
        return iter(self.keys())

    def __len__(self) -> int:
        return len(list_capabilities(prefix=BIZ_RENDERER_CAPABILITY_PREFIX))

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and get_capability_record(biz_renderer_capability_name(key)) is not None


#: biz_type → 摘要渲染器注册表（内置三类 + 运行期扩展，键冲突 fail-fast、可重置）
RENDERERS = _BizRendererRegistry()


def register_biz_renderer(biz_type: str) -> Any:
    """装饰器：登记 biz_type 的关联对象摘要渲染器（二开接入新业务类型的扩展点）。

    新业务类型此前需要改本模块源码；现在业务 app 在自己的模块里::

        from approval.services.approval_flow.biz import register_biz_renderer

        @register_biz_renderer("my_biz")
        def _render_my_biz(instance): ...

    渲染协议与内置一致：返回摘要 dict；抛异常按「对象不可达」降级，不影响实例详情。
    """

    def wrap(func: Any) -> Any:
        RENDERERS.register(biz_type, func)
        return func

    return wrap


def _extension_contributions(biz_type: str) -> list[Any]:
    """匹配 ``biz_type`` 的扩展点贡献（priority 降序；扩展点注册表不可用时返回空）。"""

    from common.core.plugin.hub import get_extension_hub
    from common.core.plugin.standard_points import APPROVAL_BIZ_RENDERER_POINT

    try:
        contributions = get_extension_hub().registry.list_contributions(APPROVAL_BIZ_RENDERER_POINT)
    except Exception:  # noqa: BLE001 扩展点不可用时按无贡献处理
        logger.warning("approval biz renderer extension point unavailable, ignored", exc_info=True)
        return []
    return [item for item in contributions if str(item.metadata.get("biz_type") or "") == biz_type]


def _extension_summary(instance: Any, biz_type: str) -> dict[str, Any] | None:
    """从标准扩展点 ``core.approval.biz_renderer`` 取匹配 ``biz_type`` 的首个摘要。

    仅在能力注册表未登记同名渲染器时作为回退消费：按贡献 metadata 的 ``biz_type``
    过滤（priority 降序），经 ``ExtensionHub.call_contribution`` 走沙箱执行（超时 /
    熔断 / 异常隔离）并继续后续贡献；无有效 dict 结果返回 None。
    """
    from common.core.plugin.hub import get_extension_hub
    from common.core.plugin.standard_points import APPROVAL_BIZ_RENDERER_POINT

    hub = get_extension_hub()
    existing: list[SpiCandidate] = [
        SpiCandidate(key=biz_type, source="capability", package=record.package)
        for name, record in list_capabilities(prefix=BIZ_RENDERER_CAPABILITY_PREFIX).items()
        if name.removeprefix(BIZ_RENDERER_CAPABILITY_PREFIX) == biz_type
    ]
    for contribution in _extension_contributions(biz_type):
        candidate = SpiCandidate(
            key=biz_type,
            source=SOURCE_EXTENSION,
            priority=int(contribution.priority or 0),
            package=contribution.package,
            contribution_id=contribution.contribution_id,
        )
        decision = resolve_spi_conflict(candidate, existing, policy=POLICY_CAPABILITY_FIRST)
        if not decision.accepted:
            logger.warning(
                "extension biz renderer skipped by precedence. point:%s cid:%s type:%s",
                APPROVAL_BIZ_RENDERER_POINT,
                contribution.contribution_id,
                biz_type,
            )
            continue
        try:
            summary = hub.call_contribution(
                APPROVAL_BIZ_RENDERER_POINT,
                contribution.contribution_id,
                instance,
                context={"biz_type": biz_type},
            )
        except Exception:  # noqa: BLE001 单个扩展贡献异常 / 超时 / 熔断隔离，继续尝试后续贡献
            logger.warning(
                "extension biz renderer failed. point:%s cid:%s type:%s",
                APPROVAL_BIZ_RENDERER_POINT,
                contribution.contribution_id,
                biz_type,
                exc_info=True,
            )
            continue
        if isinstance(summary, dict):
            return summary
        logger.warning(
            "extension biz renderer returned invalid summary. point:%s cid:%s type:%s",
            APPROVAL_BIZ_RENDERER_POINT,
            contribution.contribution_id,
            biz_type,
        )
    return None


def biz_summary(instance: Any) -> dict[str, Any] | None:
    """返回业务对象摘要；无关联时 None（前端不渲染卡片）。"""
    biz_type = str(getattr(instance, "biz_type", "") or "")
    biz_id = str(getattr(instance, "biz_id", "") or "")
    if not biz_type or not biz_id:
        return None
    renderer = RENDERERS.get(biz_type)
    if renderer is None:
        extension_summary = _extension_summary(instance, biz_type)
        if extension_summary is not None:
            return extension_summary
        return _missing(biz_type)
    try:
        # 渲染协议固定返回摘要 dict（见 register_biz_renderer 注释）
        summary: dict[str, Any] | None = renderer(instance)
        return summary
    except Exception:  # noqa: BLE001 渲染失败按不可达降级，不影响实例详情
        logger.warning("render biz summary failed. type:%s id:%s", biz_type, biz_id, exc_info=True)
        return _missing(biz_type)
