from typing import Any

from django.apps import AppConfig
from django.db.models.signals import m2m_changed, post_migrate, post_save, pre_save
from django.dispatch import receiver
from django.utils.functional import LazyObject

from common.core.package.availability import is_package_enabled
from common.utils import get_logger
from common.utils.connection import RedisPubSub
from identity.contracts import UserInfo
from notifications.message import SiteMessageUtil
from notifications.models import MessageContent, SystemMsgSubscription
from notifications.notifications import SYSTEM_MESSAGE_REGISTRY

logger = get_logger(__name__)


class NewSiteMsgSubPub(LazyObject):
    def _setup(self) -> None:
        self._wrapped = RedisPubSub("notifications.SiteMessageCome")


new_site_msg_chan = NewSiteMsgSubPub()


@receiver(post_migrate, dispatch_uid="notifications.signal_handlers.create_system_messages")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def create_system_messages(app_config: AppConfig, **kwargs: Any) -> None:
    # 统一消费显式注册表；旧实现逐 app 扫描模块 __dict__，
    # 且 `if not created: return` 会在首个已存在订阅时中断后续补建。
    # migrate 时刻 URL 未加载，承载消息子类的模块需在此显式触发装饰器注册
    # （生产运行期它们由登录/改密/任务链路自然导入）。
    if is_package_enabled("approval"):
        import approval.notifications  # noqa: F401
    import audit.notifications  # noqa: F401
    import captcha.notifications  # noqa: F401
    import common.alerts  # noqa: F401
    import common.celery.failure_handler  # noqa: F401
    import common.notifications  # noqa: F401
    import identity.notifications  # noqa: F401
    import task.notifications  # noqa: F401

    for info in SYSTEM_MESSAGE_REGISTRY:
        message_type = info["message_type"]
        sub, created = SystemMsgSubscription.objects.get_or_create(message_type=message_type)
        if not created:
            continue

        try:
            info["cls"].post_insert_to_db(sub)
            logger.info(f"Create MsgSubscription: type={message_type}")
        except Exception:  # noqa: BLE001 订阅补建失败不阻断迁移，仅告警
            logger.warning(f"Create MsgSubscription failed: type={message_type}", exc_info=True)


def invalid_notify_caches(instance: Any, pk_set: Any) -> None:
    pks = []
    if instance.notice_type == MessageContent.NoticeChoices.USER:
        pks = pk_set
    if instance.notice_type == MessageContent.NoticeChoices.ROLE:
        # 生效角色 = 直挂 ∪ 部门挂：与列表可见域 / 角色解析同一口径
        from common.core.roles import role_members_q
        from identity.models import UserRole

        codes = UserRole.objects.filter(pk__in=pk_set).values_list("code", flat=True)
        pks = UserInfo.objects.filter(role_members_q(codes)).values_list("pk", flat=True)
    if instance.notice_type == MessageContent.NoticeChoices.DEPT:
        pks = UserInfo.objects.filter(dept__in=pk_set).values_list("pk", flat=True)
    if instance.notice_type == MessageContent.NoticeChoices.POST:
        pks = UserInfo.objects.filter(posts__in=pk_set).values_list("pk", flat=True)
    if pks:
        if instance.publish:
            SiteMessageUtil.push_notice_messages(instance, set(pks))


PUBLISH_STATE_ATTR = "_notifications_publish_before_save"


@receiver(pre_save, sender=MessageContent)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def capture_notice_publish_state(sender: Any, instance: Any, **kwargs: Any) -> None:
    """记录保存前的 publish 值，供 post_save 判定「是否首次进入已发布状态」。

    新建实例记为 False（post_save 的 created 已单独覆盖该分支）。
    """
    if instance._state.adding or not instance.pk:
        setattr(instance, PUBLISH_STATE_ATTR, False)
        return
    previous = MessageContent.all_objects.filter(pk=instance.pk).values_list("publish", flat=True).first()
    setattr(instance, PUBLISH_STATE_ATTR, bool(previous))


def notice_publish_transitioned(instance: Any, created: bool) -> bool:
    """扇出判定：仅「新建」或「publish 由 False 转 True」才推送接收人。

    旧实现每次保存都扇出，编辑公告正文 / 再次点发布都会给全员再推一次。
    接收人变更由 m2m_changed 路径负责，不受此判定影响。
    """
    if created:
        return True
    return bool(instance.publish) and not getattr(instance, PUBLISH_STATE_ATTR, False)


@receiver(post_save, sender=MessageContent)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def clean_notify_cache_handler_post_save(sender: Any, instance: Any, created: bool = False, **kwargs: Any) -> None:
    if not notice_publish_transitioned(instance, created):
        logger.debug("notice fan-out skipped: content=%s created=%s publish=%s", instance.pk, created, instance.publish)
        return
    pk_set = None
    if instance.notice_type == MessageContent.NoticeChoices.NOTICE:
        if instance.publish:
            SiteMessageUtil.push_notice_messages(instance, UserInfo.objects.values_list("pk", flat=True))
    elif instance.notice_type == MessageContent.NoticeChoices.DEPT:
        pk_set = instance.notice_dept.values_list("pk", flat=True)
    elif instance.notice_type == MessageContent.NoticeChoices.ROLE:
        pk_set = instance.notice_role.values_list("pk", flat=True)
    elif instance.notice_type == MessageContent.NoticeChoices.POST:
        pk_set = instance.notice_post.values_list("pk", flat=True)
    else:
        pk_set = instance.notice_user.values_list("pk", flat=True)
    if pk_set:
        invalid_notify_caches(instance, pk_set)
    logger.debug("notice fan-out handled: sender=%s content=%s", sender, instance.pk)


@receiver(m2m_changed)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def clean_m2m_notify_cache_handler(sender: Any, instance: Any, **kwargs: Any) -> None:
    if kwargs.get("action") in ["post_add", "pre_remove"]:
        if isinstance(instance, MessageContent):
            invalid_notify_caches(instance, kwargs.get("pk_set", []))
