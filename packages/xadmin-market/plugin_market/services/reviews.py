#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件评价：写入 / 覆盖（每用户每插件唯一）、管理端列表、审核隐藏与汇总.

评分必须为 1~5 整数，内容 ≤ 2000 字（strip 后允许为空）；默认发布即展示（``published``），
管理员可改为 ``hidden``；设置 ``XADMIN_PLUGIN_MARKET_REVIEW_PREMODERATE=1`` 时先审后发
（写入为 ``pending``，审核通过转 ``published``）。非法入参 / 未登录 / 状态非法统一抛
``XADM-PKG-446``。
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any

from django.db.models import Avg, Count

from .errors import CODE_REVIEW_INVALID, PluginMarketError

MIN_RATING = 1
MAX_RATING = 5
MAX_CONTENT_LENGTH = 2000
PREMODERATE_ENV = "XADMIN_PLUGIN_MARKET_REVIEW_PREMODERATE"
REVIEW_STATUSES = frozenset({"pending", "published", "hidden"})
MODERATION_STATUSES = frozenset({"published", "hidden"})
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 20

__all__ = [
    "list_reviews",
    "moderate_review",
    "premoderate_enabled",
    "recent_published_reviews",
    "review_summary",
    "serialize_review",
    "upsert_review",
]


def premoderate_enabled() -> bool:
    """是否启用评价先审后发（``XADMIN_PLUGIN_MARKET_REVIEW_PREMODERATE`` 真值开启）。"""

    raw = os.environ.get(PREMODERATE_ENV, "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _invalid(message: str) -> PluginMarketError:
    return PluginMarketError(CODE_REVIEW_INVALID, message)


def _iso(value: Any) -> str:
    return value.isoformat() if isinstance(value, datetime) else ""


def _parse_rating(raw: Any) -> int:
    if isinstance(raw, bool):
        raise _invalid("评分必须是 1~5 的整数")
    if isinstance(raw, int):
        rating = raw
    elif isinstance(raw, str) and raw.strip().isdigit():
        rating = int(raw.strip())
    else:
        raise _invalid("评分必须是 1~5 的整数")
    if rating < MIN_RATING or rating > MAX_RATING:
        raise _invalid(f"评分超出范围（{MIN_RATING}~{MAX_RATING}）")
    return rating


def _parse_content(raw: Any) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise _invalid("评价内容必须是字符串")
    text = raw.strip()
    if len(text) > MAX_CONTENT_LENGTH:
        raise _invalid(f"评价内容超过长度上限 {MAX_CONTENT_LENGTH}")
    return text


def _parse_page(value: Any, *, default: int, maximum: int | None = None) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    if number < 1:
        return 1
    if maximum is not None:
        return min(number, maximum)
    return number


def serialize_review(review: Any) -> dict[str, Any]:
    """评价对外序列化（用户名只读，不暴露其他用户信息）。"""

    return {
        "id": review.id,
        "package_id": review.package_id,
        "user_id": review.user_id,
        "username": str(getattr(review.user, "username", "") or ""),
        "rating": int(review.rating),
        "content": review.content,
        "status": review.status,
        "created_at": _iso(review.created_at),
        "updated_at": _iso(review.updated_at),
    }


def upsert_review(package_id: str, user: Any, *, rating: Any, content: Any = "") -> dict[str, Any]:
    """新增或覆盖当前用户对插件的评价（默认发布即展示；先审后发开启时写入 ``pending``）。"""

    from plugin_market.models import PluginMarketReview

    package_text = str(package_id or "").strip()
    if not package_text or len(package_text) > 128:
        raise _invalid("插件标识非法")
    if user is None or not getattr(user, "is_authenticated", False):
        raise _invalid("需要登录用户提交评价")
    parsed_rating = _parse_rating(rating)
    text = _parse_content(content)
    status = PluginMarketReview.Status.PENDING if premoderate_enabled() else PluginMarketReview.Status.PUBLISHED
    row, _created = PluginMarketReview.objects.update_or_create(
        package_id=package_text,
        user=user,
        defaults={
            "rating": parsed_rating,
            "content": text,
            "status": status,
        },
    )
    return serialize_review(row)


def list_reviews(
    *,
    status: Any = None,
    package_id: Any = None,
    page: Any = 1,
    page_size: Any = DEFAULT_PAGE_SIZE,
) -> dict[str, Any]:
    """管理端评价列表（可按状态 / 插件过滤，分页上限 100）。"""

    from plugin_market.models import PluginMarketReview

    queryset = PluginMarketReview.objects.select_related("user").all()
    status_text = str(status or "").strip()
    if status_text:
        if status_text not in REVIEW_STATUSES:
            raise _invalid(f"评价状态非法：{status_text}")
        queryset = queryset.filter(status=status_text)
    package_text = str(package_id or "").strip()
    if package_text:
        queryset = queryset.filter(package_id=package_text)
    page_number = _parse_page(page, default=1)
    size = _parse_page(page_size, default=DEFAULT_PAGE_SIZE, maximum=MAX_PAGE_SIZE)
    total = queryset.count()
    offset = (page_number - 1) * size
    rows = queryset.order_by("-updated_at", "-id")[offset : offset + size]
    return {
        "items": [serialize_review(row) for row in rows],
        "total": total,
        "page": page_number,
        "page_size": size,
    }


def moderate_review(pk: Any, status: Any, *, actor: Any = None) -> dict[str, Any]:
    """审核评价：仅允许改为 ``published`` / ``hidden``（可审核 ``pending`` 待审评价），写插件审计。"""

    from plugin_market.models import PluginMarketReview

    status_text = str(status or "").strip()
    if status_text not in MODERATION_STATUSES:
        raise _invalid(f"评价状态非法：{status_text}（仅支持 published / hidden）")
    try:
        row = PluginMarketReview.objects.select_related("user").filter(pk=pk).first()
    except (TypeError, ValueError) as exc:
        raise _invalid(f"评价不存在：{pk}") from exc
    if row is None:
        raise _invalid(f"评价不存在：{pk}")
    row.status = status_text
    row.save(update_fields=["status", "updated_at"])
    _record_moderation_audit(row, status_text, actor=actor)
    return serialize_review(row)


def _record_moderation_audit(row: Any, status: str, *, actor: Any = None) -> None:
    try:
        from devtools.contracts import plugin_runtime_admin

        plugin_runtime_admin.record_plugin_audit(
            "review_moderate",
            str(row.package_id),
            state=status,
            detail={"review_id": row.pk, "status": status},
            actor=actor,
        )
    except Exception:  # noqa: BLE001 审计是旁路，失败不阻断审核
        pass


def review_summary(package_id: str, *, queryset: Any = None) -> dict[str, Any]:
    """评价汇总：平均分 / 总数 / 1~5 星分布（仅统计 ``published``）。"""

    from plugin_market.models import PluginMarketReview

    package_text = str(package_id or "").strip()
    rows = queryset
    if rows is None:
        rows = PluginMarketReview.objects.filter(package_id=package_text, status=PluginMarketReview.Status.PUBLISHED)
    stats = rows.aggregate(count=Count("id"), average=Avg("rating"))
    distribution = {
        str(item["rating"]): int(item["total"]) for item in rows.values("rating").annotate(total=Count("id"))
    }
    return {
        "average": round(float(stats.get("average") or 0.0), 2),
        "count": int(stats.get("count") or 0),
        "summary": {str(star): distribution.get(str(star), 0) for star in range(MIN_RATING, MAX_RATING + 1)},
    }


def recent_published_reviews(package_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
    """最近已发布评价（默认 ≤ 20 条）。"""

    from plugin_market.models import PluginMarketReview

    package_text = str(package_id or "").strip()
    if not package_text:
        return []
    rows = (
        PluginMarketReview.objects.filter(package_id=package_text, status=PluginMarketReview.Status.PUBLISHED)
        .select_related("user")
        .order_by("-updated_at", "-id")[: max(0, min(int(limit), 20))]
    )
    return [serialize_review(row) for row in rows]
