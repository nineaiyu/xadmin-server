#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : message_counts
# author : ly_13
# date : 9/15/2024
"""通知消息收发人数 / 已读人数统计。

整页聚合口径集中在这里：``user_count`` / ``read_user_count`` 两个 ``SerializerMethodField``
的实现由 ``NoticeCountMixin`` 提供，非整页序列化（单对象 / 嵌套）退回逐对象查询。
对外类型仍由 ``notifications.serializers.message.NoticeMessageSerializer`` 组合，
方法名与实现保持拆分前逐字节一致。
"""

from typing import TYPE_CHECKING, Any

from django.db.models import Count, Q
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from identity.contracts import UserInfo
from notifications.models import MessageContent, MessageUserRead


class NoticeCountMixin:
    """收发人数 / 已读人数：整页一次聚合，非整页退回逐对象查询。"""

    if TYPE_CHECKING:  # 宿主序列化器提供的接口（mixin 模式）
        context: dict[str, Any]

        def get_page_instances(self, default: Any = None) -> Any: ...

    @extend_schema_field(serializers.IntegerField)
    def get_read_user_count(self, obj: Any) -> Any:
        if obj.notice_type in MessageContent.get_user_choices():
            # 整页一次聚合查询，替代每条消息一次 COUNT
            counts = self._page_read_counts(obj)
            if counts is None:
                return MessageUserRead.objects.filter(
                    notice=obj, unread=False, owner_id__in=obj.notice_user.all()
                ).count()
            return counts.get(obj.pk, 0)

        elif obj.notice_type in MessageContent.get_notice_choices():
            # 公告类已读人数口径即 notice_user 关联数（DEPT/ROLE/POST 不直填接收人时为 0），
            # 复用 notice_user 整页聚合，替代逐行 count 回表
            counts = self._page_notice_user_counts(obj)
            if counts is None:
                return obj.notice_user.count()
            return counts.get(obj.pk, 0)

        return 0

    @extend_schema_field(serializers.IntegerField)
    def get_user_count(self, obj: Any) -> Any:
        if obj.notice_type in (
            MessageContent.NoticeChoices.DEPT,
            MessageContent.NoticeChoices.ROLE,
            MessageContent.NoticeChoices.POST,
        ):
            # 部门/角色/岗位按目标人群展开，按类型整页聚合，替代逐行 count 回表
            counts = self._page_target_user_counts(obj)
            if counts is not None:
                return counts.get(obj.pk, 0)
        else:
            # 以 notice_user 表达接收人的类型（USER/SYSTEM/NOTICE）：整页一次聚合查询
            counts = self._page_notice_user_counts(obj)
            if counts is not None:
                return counts.get(obj.pk, 0)
        # 非整页序列化（单对象/嵌套）退回逐对象查询
        if obj.notice_type == MessageContent.NoticeChoices.DEPT:
            return UserInfo.objects.filter(dept__in=obj.notice_dept.all()).count()
        if obj.notice_type == MessageContent.NoticeChoices.ROLE:
            # 与列表可见域同口径：直挂角色 ∪ 所属启用部门挂角色
            roles = obj.notice_role.filter(is_active=True, deleted_at__isnull=True)
            return UserInfo.objects.filter(Q(roles__in=roles) | Q(dept__is_active=True, dept__roles__in=roles)).count()
        if obj.notice_type == MessageContent.NoticeChoices.POST:
            # 仅启用岗位的在岗用户（与审批人解析同口径）
            return (
                UserInfo.objects.filter(is_active=True, posts__in=obj.notice_post.all())
                .filter(posts__is_active=True, posts__deleted_at__isnull=True)
                .distinct()
                .count()
            )
        return obj.notice_user.count()

    def _page_notice_user_counts(self, obj: Any) -> Any:
        """整页消息的 notice_user 关联人数，一次聚合查询得到 {notice_pk: user_count}。

        同时服务两个字段：user_count（以 notice_user 表达接收人的 USER/SYSTEM/NOTICE）
        与公告类 read_user_count（口径即 notice_user 关联数）。软删除接收人与
        notice_user 关联管理器同样排除——join 不经过 related manager，需显式过滤。
        非整页序列化（单对象/嵌套）返回 None，退回逐对象查询。
        """
        # 必须传 obj：get_page_instances 依赖 default 的类型判定当前是否为整页序列化，
        # 不传参（default=None）时恒返回 []，批量化会静默失效退回逐行查询
        page = self.get_page_instances(obj)
        if not page:
            return None
        cached = self.context.get("_page_notice_user_counts")
        if cached is not None:
            return cached
        recipients = self._page_recipient_counts(obj)
        if recipients is None:
            return None
        counts = {pk: values["user"] for pk, values in recipients.items()}
        self.context["_page_notice_user_counts"] = counts
        return counts

    def _page_recipient_counts(self, obj: Any) -> Any:
        """整页「接收人数 + 已读数」一次聚合成 {notice_pk: {"user": n, "read": m}}。

        两个口径都走 notice_user through 表：合并后 USER/NOTICE 列表每页只发一条
        聚合查询（历史上 user_count 与 read_user_count 各一条）；软删除接收人
        在 join 侧显式排除，与逐对象查询一致。
        """
        page = self.get_page_instances(obj)
        if not page:
            return None
        cached = self.context.get("_page_recipient_counts")
        if cached is not None:
            return cached
        # all_objects：回收站列表序列化软删除消息时计数不归零（与逐对象查询同口径）
        rows = (
            MessageContent.all_objects.filter(pk__in=[item.pk for item in page])
            .annotate(
                user_total=Count("notice_user", filter=Q(notice_user__deleted_at__isnull=True), distinct=True),
                read_total=Count(
                    "notice_user",
                    filter=Q(messageuserread__unread=False, notice_user__deleted_at__isnull=True),
                    distinct=True,
                ),
            )
            .values_list("pk", "user_total", "read_total")
        )
        counts = {pk: {"user": user_total, "read": read_total} for pk, user_total, read_total in rows}
        self.context["_page_recipient_counts"] = counts
        return counts

    def _page_target_user_counts(self, obj: Any) -> Any:
        """整页 DEPT/ROLE/POST 消息按目标人群展开的人数，每类一次聚合查询得到 {notice_pk: user_count}。

        口径与逐对象查询一致：DEPT 为目标部门下的在册用户；ROLE 沿角色展开的关联行数
        （与 `UserInfo.objects.filter(roles__in=...).count()` 相同，一人持多命中角色会计多次）；
        POST 仅启用岗位的在岗用户去重（与审批人解析同口径）。软删除的角色/岗位/用户
        与逐对象链路（M2M 关联管理器过滤软删除行）同样排除，join 侧需显式补齐条件。
        非整页序列化（单对象/嵌套）返回 None，退回逐对象查询。
        """
        if obj.notice_type not in (
            MessageContent.NoticeChoices.DEPT,
            MessageContent.NoticeChoices.ROLE,
            MessageContent.NoticeChoices.POST,
        ):
            return None
        # 同上：必须传 obj，否则批量化静默失效
        page = [item for item in self.get_page_instances(obj) if item.notice_type == obj.notice_type]
        if not page:
            return None
        cache_key = f"_page_target_user_counts_{obj.notice_type}"
        cached = self.context.get(cache_key)
        if cached is not None:
            return cached

        def _build() -> dict[Any, int]:
            queryset = MessageContent.all_objects.filter(pk__in=[item.pk for item in page])
            if obj.notice_type == MessageContent.NoticeChoices.DEPT:
                # dept 为 FK，每名用户至多命中一次
                queryset = queryset.annotate(
                    user_total=Count(
                        "notice_dept__dept_query",
                        filter=Q(notice_dept__dept_query__deleted_at__isnull=True),
                        distinct=True,
                    )
                )
            elif obj.notice_type == MessageContent.NoticeChoices.ROLE:
                queryset = queryset.annotate(
                    user_total=Count(
                        "notice_role__userinfo",
                        filter=Q(
                            notice_role__is_active=True,
                            notice_role__deleted_at__isnull=True,
                            notice_role__userinfo__deleted_at__isnull=True,
                        ),
                        distinct=True,
                    )
                    + Count(
                        "notice_role__deptinfo__dept_query",
                        filter=Q(
                            notice_role__is_active=True,
                            notice_role__deleted_at__isnull=True,
                            notice_role__deptinfo__is_active=True,
                            notice_role__deptinfo__dept_query__deleted_at__isnull=True,
                        ),
                        distinct=True,
                    )
                )
            else:
                queryset = queryset.annotate(
                    user_total=Count(
                        "notice_post__post_query",
                        filter=Q(
                            notice_post__deleted_at__isnull=True,
                            notice_post__post_query__deleted_at__isnull=True,
                            notice_post__post_query__is_active=True,
                            notice_post__post_query__posts__is_active=True,
                            notice_post__post_query__posts__deleted_at__isnull=True,
                        ),
                        distinct=True,
                    )
                )
            return dict(queryset.values_list("pk", "user_total"))

        counts = _build()
        self.context[cache_key] = counts
        return counts

    def _page_read_counts(self, obj: Any) -> Any:
        """整页消息的已读人数，一次聚合查询得到 {notice_pk: read_count}。

        仅对"按用户通知"类型有效；非整页序列化（单对象/嵌套）返回 None，退回逐对象查询。
        """
        # 同上：必须传 obj，否则 get_page_instances 恒返回 []，批量化静默失效
        page = self.get_page_instances(obj)
        page = [item for item in page if item.notice_type in MessageContent.get_user_choices()]
        if not page:
            return None
        cached = self.context.get("_page_read_counts")
        if cached is not None:
            return cached
        # 已读数与 notice_user 人数同源（through 表 messageuserread.unread=False），
        # 由 _page_recipient_counts 一次聚合产出，避免每页多一条 COUNT。
        recipients = self._page_recipient_counts(obj)
        if recipients is None:
            return None
        counts = {item.pk: recipients.get(item.pk, {}).get("read", 0) for item in page}
        self.context["_page_read_counts"] = counts
        return counts
