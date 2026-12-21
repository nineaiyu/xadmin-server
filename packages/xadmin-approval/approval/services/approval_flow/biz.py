#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""审批流实例的关联业务对象摘要：biz_type 白名单渲染器。

实例详情页展示「关联业务对象当前状态」卡片：审批人不必跳到业务页就能确认
申请对象是否仍然存在、当前业务状态是什么（驳回 / 重提后同步刷新）。

- 白名单渲染（dform_submission / leave / demo_book，即已接入的三类）；
- 业务行不可达（已删除 / 模块裁剪）返回 missing=True，前端按「对象已不可达」降级；
- 只读、异常隔离（渲染失败不影响实例详情本身）。

注册面统一为标准扩展点 ``core.approval.biz_renderer``：内置三类、运行期
``register_biz_renderer`` 以宿主托管贡献（``xadmin.host.approval.biz_renderer.<origin>.<biz_type>``）
写入，插件贡献直接登记标准点并作为宿主渲染器的回退。
"""

from collections.abc import Iterator
from typing import Any

from django.utils.translation import gettext_lazy as _

from common.core.plugin.extension_points import get_extension_registry
from common.core.plugin.host_contributions import (
    HOST_ORIGIN_BUILTIN,
    HOST_ORIGIN_RUNTIME,
    host_contribution_id,
    host_contribution_origin,
    host_contributions,
    is_host_contribution,
)
from common.core.plugin.spi_conflicts import (
    POLICY_CAPABILITY_FIRST,
    SOURCE_EXTENSION,
    SpiCandidate,
    resolve_spi_conflict,
)
from common.core.plugin.standard_points import (
    APPROVAL_BIZ_RENDERER_POINT,
    register_standard_point_builtin_installer,
)
from common.utils import get_logger

logger = get_logger(__name__)

HOST_BIZ_RENDERER_DOMAIN = "approval.biz_renderer"
HOST_BIZ_RENDERER_KIND = "approval.biz_renderer"
MAX_FIELDS = 8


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


#: 内置 biz_type 渲染器（标准扩展点内置宿主贡献）
_BUILTIN_RENDERERS: dict[str, Any] = {
    "dform_submission": _render_dform_submission,
    "leave": _render_leave,
    "demo_book": _render_demo_book,
}


def _host_metadata(biz_type: str, origin: str) -> dict[str, Any]:
    return {"kind": HOST_BIZ_RENDERER_KIND, "origin": origin, "biz_type": biz_type}


def _install_builtin_renderers() -> None:
    registry = get_extension_registry()
    for biz_type, renderer in _BUILTIN_RENDERERS.items():
        registry.register(
            APPROVAL_BIZ_RENDERER_POINT,
            host_contribution_id(HOST_BIZ_RENDERER_DOMAIN, HOST_ORIGIN_BUILTIN, biz_type),
            renderer,
            package="approval",
            metadata=_host_metadata(biz_type, HOST_ORIGIN_BUILTIN),
            replace=True,
        )


_install_builtin_renderers()
register_standard_point_builtin_installer(_install_builtin_renderers)


def _host_renderer_contributions(
    biz_type: str | None = None,
    origins: tuple[str, ...] | None = None,
) -> list[tuple[str, Any]]:
    entries = host_contributions(
        get_extension_registry().list_contributions(APPROVAL_BIZ_RENDERER_POINT),
        origins,
    )
    result: list[tuple[str, Any]] = []
    for origin, contribution in entries:
        meta = contribution.metadata or {}
        if meta.get("kind") != HOST_BIZ_RENDERER_KIND:
            continue
        if biz_type is not None and str(meta.get("biz_type") or "") != biz_type:
            continue
        result.append((origin, contribution))
    return result


def _host_renderer_contribution(biz_type: str) -> Any | None:
    """宿主渲染器贡献（运行期覆盖优先于内置）。"""
    runtime = None
    builtin = None
    for origin, contribution in _host_renderer_contributions(biz_type):
        if origin == HOST_ORIGIN_RUNTIME:
            runtime = contribution
        elif origin == HOST_ORIGIN_BUILTIN and builtin is None:
            builtin = contribution
    return runtime if runtime is not None else builtin


class _BizRendererRegistry:
    """宿主渲染器注册视图（读写标准扩展点 ``core.approval.biz_renderer`` 的宿主贡献）。"""

    _name = "approval_biz_renderers"

    def register(self, key: Any, value: Any, *, override: bool = False) -> None:
        biz_type = str(key)
        existing: list[SpiCandidate] = []
        for origin, contribution in _host_renderer_contributions(biz_type):
            existing.append(
                SpiCandidate(
                    key=biz_type,
                    source=origin,
                    package=contribution.package,
                    contribution_id=contribution.contribution_id,
                )
            )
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
            SpiCandidate(key=biz_type, source=HOST_ORIGIN_RUNTIME, package="approval"),
            existing,
            policy=POLICY_CAPABILITY_FIRST,
            override=override,
        )
        if not decision.accepted:
            raise ValueError(f"registry {self._name!r}: key {key!r} already declared")
        registry = get_extension_registry()
        registry.register(
            APPROVAL_BIZ_RENDERER_POINT,
            host_contribution_id(HOST_BIZ_RENDERER_DOMAIN, HOST_ORIGIN_RUNTIME, biz_type),
            value,
            package="approval",
            metadata=_host_metadata(biz_type, HOST_ORIGIN_RUNTIME),
            replace=True,
        )

    def get(self, key: Any, default: Any = None) -> Any:
        contribution = _host_renderer_contribution(str(key))
        return default if contribution is None else contribution.provider

    def reset(self) -> None:
        registry = get_extension_registry()
        for contribution in list(registry.list_contributions(APPROVAL_BIZ_RENDERER_POINT)):
            if host_contribution_origin(contribution) == HOST_ORIGIN_RUNTIME:
                registry.unregister(APPROVAL_BIZ_RENDERER_POINT, contribution.contribution_id)

    def _mapping(self) -> dict[str, Any]:
        mapping: dict[str, Any] = {}
        for origins in ((HOST_ORIGIN_BUILTIN,), (HOST_ORIGIN_RUNTIME,)):
            for _origin, contribution in _host_renderer_contributions(origins=origins):
                biz_type = str((contribution.metadata or {}).get("biz_type") or "")
                if biz_type:
                    mapping[biz_type] = contribution.provider
        return mapping

    def items(self) -> Any:
        return self._mapping().items()

    def keys(self) -> Any:
        return list(self._mapping().keys())

    def values(self) -> Any:
        return list(self._mapping().values())

    def __iter__(self) -> Iterator[Any]:
        return iter(self.keys())

    def __len__(self) -> int:
        return len(self._mapping())

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and _host_renderer_contribution(key) is not None


#: biz_type → 摘要渲染器注册表（内置三类 + 运行期扩展，键冲突 fail-fast、可重置）
RENDERERS = _BizRendererRegistry()


def register_biz_renderer(biz_type: str) -> Any:
    """装饰器：登记 biz_type 的关联对象摘要渲染器（二开接入新业务类型的扩展点）。"""

    def wrap(func: Any) -> Any:
        RENDERERS.register(biz_type, func)
        return func

    return wrap


def _extension_contributions(biz_type: str) -> list[Any]:
    """匹配 ``biz_type`` 的扩展点插件贡献（priority 降序）。"""
    try:
        contributions = get_extension_registry().list_contributions(APPROVAL_BIZ_RENDERER_POINT)
    except Exception:  # noqa: BLE001 扩展点不可用时按无贡献处理
        logger.warning("approval biz renderer extension point unavailable, ignored", exc_info=True)
        return []
    return [
        item
        for item in contributions
        if not is_host_contribution(item) and str((item.metadata or {}).get("biz_type") or "") == biz_type
    ]


def _extension_summary(instance: Any, biz_type: str) -> dict[str, Any] | None:
    """从标准扩展点取匹配 ``biz_type`` 的首个有效摘要（宿主渲染器缺失时的回退）。"""
    from common.core.plugin.hub import get_extension_hub

    hub = get_extension_hub()
    existing: list[SpiCandidate] = [
        SpiCandidate(key=biz_type, source=origin, package=contribution.package)
        for origin, contribution in _host_renderer_contributions(biz_type)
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
        summary: dict[str, Any] | None = renderer(instance)
        return summary
    except Exception:  # noqa: BLE001 渲染失败按不可达降级，不影响实例详情
        logger.warning("render biz summary failed. type:%s id:%s", biz_type, biz_id, exc_info=True)
        return _missing(biz_type)
