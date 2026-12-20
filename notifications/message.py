from typing import Any

from django.db import transaction
from django.db.models import QuerySet

from common.core.config import batch_user_config
from common.core.ws.presence import get_online_users
from common.utils import get_logger
from notifications.serializers.message import NoticeMessageSerializer
from notifications.tasks import json_safe, push_messages_job

logger = get_logger(__name__)

from notifications.models import MessageContent, MessageUserRead

SYSTEM: int = MessageContent.NoticeChoices.SYSTEM  # type: ignore[assignment]  # Choices 成员由元类生成（运行期为枚举值）


class SiteMessageUtil:
    @classmethod
    def send_msg(
        cls,
        subject: Any,
        message: Any,
        user_ids: Any = None,
        level: Any = MessageContent.LevelChoices.DEFAULT,
        notice_type: Any = MessageContent.NoticeChoices.SYSTEM,
    ) -> None:
        if not user_ids:
            raise ValueError("No recipient is specified")

        cls.base_notify(user_ids, subject, message, notice_type, level)

    @classmethod
    def push_notice_messages(cls, notify_obj: Any, pks: Any) -> Any:
        notice_message = NoticeMessageSerializer(
            fields=["pk", "level", "title", "notice_type", "message_format", "message"],
            instance=notify_obj,
            ignore_field_permission=True,
        ).data
        notice_message["message_type"] = "notify_message"
        online_pks = set(get_online_users())
        if not online_pks:
            return notify_obj
        if isinstance(pks, QuerySet):
            # 目标为全量用户（如系统公告）时交给数据库求交集，
            # 避免把整张用户表物化成 Python set 后再与在线集合比对
            targets = set(pks.filter(pk__in=online_pks).values_list("pk", flat=True))
        else:
            targets = set(pks) & online_pks
        if not targets:
            return notify_obj
        # 整个推送循环一次桥接完成，用户开关一次批量读取，
        # 不再出现"每用户一次桥接 + ~4 条命令 + 双重序列化"的串行放大
        enabled = batch_user_config(sorted(targets), "PUSH_MESSAGE_NOTICE", True)
        pending = [pk for pk in sorted(targets) if enabled.get(pk, True)]
        if not pending:
            return notify_obj
        # 全量扇出交由 Celery 异步投递（数千年在线时逐人 group_send 会拖住请求线程）；
        # 参数经 JSON 清洗（UUID / gettext_lazy 等非原生类型转字符串）
        try:
            push_messages_job.delay(json_safe(pending), json_safe(notice_message))
        except Exception:  # noqa: BLE001 入队失败只记日志：站内信已落库，不反向炸掉业务调用方
            logger.warning("enqueue push messages job failed", exc_info=True)
        return notify_obj

    @classmethod
    def store_notice(
        cls,
        users: list[Any] | QuerySet,
        title: str,
        message: str,
        notice_type: int,
        level: MessageContent.LevelChoices,
        extra_json: dict[str, Any] | None = None,
        message_format: str = "",
    ) -> Any:
        """仅落库（不推送）：供已有实时投递链路的调用方做「持久化兜底」。

        与 ``base_notify`` 的差别是跳过 ``push_notice_messages``——调用方自身
        负责实时推送（如聊天提醒的 WS 投递），避免同一提醒双通道重复推送。
        接收人关联因此直接批量插入 through 表，不经 ``notice_user`` 关联管理器：
        后者的 post_add 信号会再触发一次实时推送，与上述「仅落库」语义相悖。

        标题与正文在唯一写入口统一净化：不依赖前端渲染器兜底，移动端/开放 API
        等消费方也拿不到可执行 HTML。

        接收人为空时返回 ``None`` 且不落库：此前会写出一条没有任何接收人的
        ``MessageContent``（无主孤儿记录，列表/未读口径都看不到它，只占体积）。
        """
        from common.utils.sanitize import sanitize_markdown, sanitize_rich_text

        fmt = message_format or MessageContent.MessageFormat.HTML
        safe_title = sanitize_rich_text(str(title or ""))
        safe_message = (
            sanitize_markdown(message) if fmt == MessageContent.MessageFormat.MARKDOWN else sanitize_rich_text(message)
        )
        recipients = users if isinstance(users, (QuerySet, list)) else [users]
        # 接收人形态兼容（UserInfo 实例 / 主键值）并去重：重复 owner 会撞 (owner, notice) 唯一约束
        owner_pks = [pk for pk in dict.fromkeys(getattr(user, "pk", user) for user in recipients) if pk is not None]
        if not owner_pks:
            logger.warning("store notice skipped: no recipient for title=%r", safe_title)
            return None
        with transaction.atomic():
            notify_obj = MessageContent.objects.create(
                title=safe_title,
                publish=True,
                message=safe_message,
                message_format=fmt,
                level=level,
                notice_type=notice_type,
                extra_json=extra_json,
            )
            MessageUserRead.objects.bulk_create(
                [MessageUserRead(owner_id=pk, notice_id=notify_obj.pk) for pk in owner_pks],
                ignore_conflicts=True,
            )
        return notify_obj

    @classmethod
    def base_notify(
        cls,
        users: list[Any] | QuerySet,
        title: str,
        message: str,
        notice_type: int,
        level: MessageContent.LevelChoices,
        extra_json: dict[str, Any] | None = None,
    ) -> Any:
        notify_obj = cls.store_notice(users, title, message, notice_type, level, extra_json)
        if notify_obj is None:
            # 空接收人：store_notice 已短路（不落无主记录），这里也不再推送
            return None
        recipients = users if isinstance(users, (QuerySet, list)) else [users]
        # 接收人既可能是用户实例也可能是主键值：逐项取 pk，空集合不再下标越界
        cls.push_notice_messages(notify_obj, [getattr(user, "pk", user) for user in recipients])
        return notify_obj

    @classmethod
    def notify_success(
        cls,
        users: list[Any] | QuerySet,
        title: str,
        message: str,
        notice_type: int = SYSTEM,
        extra_json: dict[str, Any] | None = None,
    ) -> Any:
        # type ignore[arg-type]：Choices 成员同上（元类在运行期转为枚举成员）
        return cls.base_notify(
            users,
            title,
            message,
            notice_type,
            MessageContent.LevelChoices.SUCCESS,  # type: ignore[arg-type]  # Choices 元类（运行期为枚举成员）
            extra_json,
        )

    @classmethod
    def notify_info(
        cls,
        users: list[Any] | QuerySet,
        title: str,
        message: str,
        notice_type: int = SYSTEM,
        extra_json: dict[str, Any] | None = None,
    ) -> Any:
        # type ignore[arg-type]：Choices 成员同上（元类在运行期转为枚举成员）
        return cls.base_notify(
            users,
            title,
            message,
            notice_type,
            MessageContent.LevelChoices.PRIMARY,  # type: ignore[arg-type]  # Choices 元类（运行期为枚举成员）
            extra_json,
        )

    @classmethod
    def notify_error(
        cls,
        users: list[Any] | QuerySet,
        title: str,
        message: str,
        notice_type: int = SYSTEM,
        extra_json: dict[str, Any] | None = None,
    ) -> Any:
        # type ignore[arg-type]：Choices 成员同上（元类在运行期转为枚举成员）
        return cls.base_notify(
            users,
            title,
            message,
            notice_type,
            MessageContent.LevelChoices.DANGER,  # type: ignore[arg-type]  # Choices 元类（运行期为枚举成员）
            extra_json,
        )
