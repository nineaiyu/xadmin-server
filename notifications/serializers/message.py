#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : message
# author : ly_13
# date : 9/15/2024
"""通知消息序列化器门面。

实现按职责拆在 ``message_counts``（人数统计 mixin）/ ``message_notice``（站内信与公告）
/ ``message_user``（发布、已读、用户通知）三个模块；此处显式再导出既有名字，
旧 import 路径 ``notifications.serializers.message`` 保持不变。
"""

from common.utils import get_logger
from notifications.serializers.message_counts import NoticeCountMixin
from notifications.serializers.message_notice import (
    MAX_MARKDOWN_LENGTH,
    AnnouncementSerializer,
    NoticeMessageSerializer,
)
from notifications.serializers.message_user import (
    NoticePublishSerializer,
    NoticeUserReadMessageSerializer,
    NoticeUserReadStateSerializer,
    UserNoticeSerializer,
    build_user_read_map,
)

logger = get_logger(__name__)

__all__ = [
    "MAX_MARKDOWN_LENGTH",
    "AnnouncementSerializer",
    "NoticeCountMixin",
    "NoticeMessageSerializer",
    "NoticePublishSerializer",
    "NoticeUserReadMessageSerializer",
    "NoticeUserReadStateSerializer",
    "UserNoticeSerializer",
    "build_user_read_map",
    "logger",
]
