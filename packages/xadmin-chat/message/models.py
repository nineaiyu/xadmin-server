#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""聊天室数据模型。

三张表：
- ChatRoom：会话（public 全站单例 / private 一对一 / ai 每用户一间 / group 多人群聊），
  room_key 规范化唯一键；
- ChatRoomMember：私聊 / AI / 群聊会话的成员 + 未读游标（公共聊天室全员可见，不建行）；
- ChatMessage：消息（BigAuto 主键即自增游标，(room, id) 索引支撑倒序游标分页）。

群聊：创建者为 owner；成员上限 MAX_GROUP_MEMBERS；群主可改名单与增删成员，
成员可退出（群主退出自动转让给最早加入者，无成员时软删房间）。

设计边界：
- 公共聊天室不维护未读（进入即浏览）；
- `sender_name` 存发送时快照，昵称改名不回溯历史消息；
- `client_msg_id` 幂等键：断线重发/乐观上屏去重，`(room, sender, client_msg_id)` 部分唯一索引兜底
  （不按发送者全局唯一：同一用户在不同房间可复用同一客户端 id）。
"""

import uuid
from typing import Any

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from common.core.models import DbBaseModel

# 发送端与展示端的消息长度上限（两端一致，见 message/protocol.py 契约）
MAX_CONTENT_LENGTH = 2000
# AI 回复/系统提示长度上限（不受用户输入上限约束：模型回答常超 2000 字）
AI_MAX_CONTENT_LENGTH = 8000
# 会话列表最后消息摘要长度
LAST_MESSAGE_LENGTH = 200
# 本人可撤回消息的时间窗口（分钟）
RECALL_WINDOW_MINUTES = 2
# 群聊成员上限（含群主）与会话列表成员预览条数
MAX_GROUP_MEMBERS = 200
GROUP_MEMBERS_PREVIEW = 12

PUBLIC_ROOM_KEY = "public"


def private_room_key(pk_a: Any, pk_b: Any) -> str:
    """一对一私聊规范化键：小 pk 在前，保证 (A,B) 与 (B,A) 落到同一会话。"""
    low, high = sorted([int(pk_a), int(pk_b)])
    return f"dm:{low}:{high}"


def ai_room_key(owner_pk: Any) -> str:
    """AI 助手会话键：每个用户一间，刷新/重进续聊。"""
    return f"ai:{int(owner_pk)}"


def group_room_key() -> str:
    """群聊会话键：`group:{uuid4}`（非幂等，每次创建即新群）。"""
    return f"group:{uuid.uuid4().hex}"


class ChatRoom(DbBaseModel):
    """会话（公共聊天室 / 私聊 / AI 助手 / 多人群聊）。"""

    class RoomType(models.TextChoices):
        # 元组声明语法由 TextChoices 元类在运行期转为 str 成员；类型面显式声明为 str
        PUBLIC: str = "public", _("Public chat room")  # type: ignore[assignment]  # TextChoices 元组声明语法
        PRIVATE: str = "private", _("Private chat")  # type: ignore[assignment]  # TextChoices 元组声明语法
        AI: str = "ai", _("AI assistant")  # type: ignore[assignment]  # TextChoices 元组声明语法
        GROUP: str = "group", _("Group chat")  # type: ignore[assignment]  # TextChoices 元组声明语法

    room_type = models.CharField(
        _("Room type"), max_length=16, choices=RoomType.choices, default=RoomType.PUBLIC, db_index=True
    )
    room_key = models.CharField(_("Room key"), max_length=64, unique=True)
    name = models.CharField(_("Display name"), max_length=64, blank=True, default="")
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("Owner"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text=_("AI room owner or group chat owner; empty for public/private rooms"),
    )
    last_message = models.CharField(_("Last message"), max_length=LAST_MESSAGE_LENGTH, blank=True, default="")
    last_message_time = models.DateTimeField(_("Last message time"), null=True, blank=True, db_index=True)
    is_active = models.BooleanField(_("Active"), default=True, db_index=True)

    class Meta:
        verbose_name = _("Chat room")
        verbose_name_plural = _("Chat rooms")
        ordering = ("-last_message_time", "-id")

    def __str__(self) -> str:
        return f"{self.room_key}({self.room_type})"

    @property
    def is_public(self) -> bool:
        is_public: bool = self.room_type == self.RoomType.PUBLIC
        return is_public


class ChatRoomMember(DbBaseModel):
    """会话成员 + 未读游标（私聊 / AI / 群聊建行；公共聊天室全员可见，不建行）。"""

    room = models.ForeignKey(ChatRoom, verbose_name=_("Room"), on_delete=models.CASCADE, related_name="members")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name=_("User"), on_delete=models.CASCADE, related_name="+"
    )
    # 已读游标 = 该用户已读到的最大消息 id；unread_count 为冗余计数（新消息 +1、已读清零）
    last_read_id = models.BigIntegerField(_("Last read message id"), default=0)
    unread_count = models.IntegerField(_("Unread count"), default=0)

    class Meta:
        verbose_name = _("Chat room member")
        verbose_name_plural = _("Chat room members")
        constraints = [models.UniqueConstraint(fields=["room", "user"], name="uniq_chat_room_member")]
        indexes = [models.Index(fields=["user", "room"], name="chat_member_user_room_idx")]

    def __str__(self) -> str:
        return f"{self.room_id}#{self.user_id}"


class ChatMessage(DbBaseModel):
    """聊天消息。主键自增即游标，`(room, id)` 索引支撑倒序拉取 + before_id 翻页。"""

    class MessageType(models.TextChoices):
        # 元组声明语法由 TextChoices 元类在运行期转为 str 成员；类型面显式声明为 str
        TEXT: str = "text", _("Text")  # type: ignore[assignment]  # TextChoices 元组声明语法
        AI: str = "ai", _("AI reply")  # type: ignore[assignment]  # TextChoices 元组声明语法
        SYSTEM: str = "system", _("System message")  # type: ignore[assignment]  # TextChoices 元组声明语法
        # 附件消息（内容为文件名 + 附件外键引用；见 message/attachments.py）
        IMAGE: str = "image", _("Image")  # type: ignore[assignment]  # TextChoices 元组声明语法
        VIDEO: str = "video", _("Video")  # type: ignore[assignment]  # TextChoices 元组声明语法
        AUDIO: str = "audio", _("Audio")  # type: ignore[assignment]  # TextChoices 元组声明语法
        FILE: str = "file", _("File")  # type: ignore[assignment]  # TextChoices 元组声明语法

    room = models.ForeignKey(ChatRoom, verbose_name=_("Room"), on_delete=models.CASCADE, related_name="messages")
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("Sender"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text=_("Empty for AI / system messages"),
    )
    sender_name = models.CharField(_("Sender name"), max_length=64, blank=True, default="")
    message_type = models.CharField(
        _("Message type"), max_length=16, choices=MessageType.choices, default=MessageType.TEXT, db_index=True
    )
    content = models.TextField(_("Content"))
    client_msg_id = models.CharField(_("Client message id"), max_length=64, blank=True, default="")
    is_recalled = models.BooleanField(_("Recalled"), default=False)
    recalled_time = models.DateTimeField(_("Recalled time"), null=True, blank=True)
    # 结构化附加信息：AI 回复的引用来源（extra.sources）/ 动作草稿（extra.action_drafts）/
    # 表情回应表（extra.reactions = {emoji: [user_pk, ...]}，见 message.chat.toggle_reaction）
    extra = models.JSONField(_("Extra"), default=dict, blank=True)
    # 附件（图片 / 音视频 / 文件消息）：外键引用上传件，兼作「附件是否仍被业务使用」的引用依据
    # （UploadFile.has_business_reference 由此保护磁盘文件不被保留期清理误删）
    attachment = models.ForeignKey(
        "file.UploadFile",
        verbose_name=_("Attachment"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        verbose_name = _("Chat message")
        verbose_name_plural = _("Chat messages")
        ordering = ("-id",)
        indexes = [models.Index(fields=["room", "-id"], name="chat_msg_room_id_idx")]
        constraints = [
            # 客户端幂等键：同一房间内同一发送者的 client_msg_id 只落一条（断线重发去重）
            models.UniqueConstraint(
                fields=["room", "sender", "client_msg_id"],
                condition=~models.Q(client_msg_id=""),
                name="uniq_chat_msg_room_sender_client",
            )
        ]

    def __str__(self) -> str:
        return f"{self.room_id}#{self.pk}"


# 附件消息类型（图片 / 音视频 / 文件）：发送时必须携带 attachment，渲染信息存 extra["file"]
ATTACHMENT_MESSAGE_TYPES = frozenset(
    {
        ChatMessage.MessageType.IMAGE,
        ChatMessage.MessageType.VIDEO,
        ChatMessage.MessageType.AUDIO,
        ChatMessage.MessageType.FILE,
    }
)

# 客户端可上行的消息类型：ai / system 是「服务端生成」的语义（官方通知 / 模型回复），
# 只允许 sender=None 的内部路径产出。上行白名单在这里而不是消费者里：REST / 未来的
# 新入口都走 create_message，单点判定才不会被绕过。
UPLINK_MESSAGE_TYPES = frozenset(
    {
        ChatMessage.MessageType.TEXT,
        ChatMessage.MessageType.IMAGE,
        ChatMessage.MessageType.VIDEO,
        ChatMessage.MessageType.AUDIO,
        ChatMessage.MessageType.FILE,
    }
)

# 服务端生成类型（sender 必须为空）：伪装成官方通知/模型回复是站内钓鱼的主要手法
BOT_MESSAGE_TYPES = frozenset({ChatMessage.MessageType.AI, ChatMessage.MessageType.SYSTEM})

# 允许表情回应的消息类型：仅用户产生的内容消息（ai / system 为机器生成，回应没有
# 对象语义，服务端静默忽略；前端也不提供入口）
REACTION_MESSAGE_TYPES = frozenset(
    {
        ChatMessage.MessageType.TEXT,
        ChatMessage.MessageType.IMAGE,
        ChatMessage.MessageType.VIDEO,
        ChatMessage.MessageType.AUDIO,
        ChatMessage.MessageType.FILE,
    }
)

# 表情回应约束（存 extra["reactions"] = {emoji: [user_pk, ...]}，不建新表）：
# 上限只为限制 extra 体积与滥用面，不追求大群全员表情的产品容量
REACTION_EMOJI_MAX_LENGTH = 16
REACTION_MAX_EMOJI_KEYS = 20
REACTION_MAX_USERS_PER_EMOJI = 50
