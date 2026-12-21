#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin_server
# filename : tasks
# author : ly_13
# date : 6/29/2023
"""系统异步任务入口（周期任务 + Office 转换 + 导入导出任务壳）。

约定：celery 任务名 = 函数 ``__module__`` + 函数名，因此**任务函数必须留在本模块**
（``system.tasks.<name>``），避免任务改名导致既有周期任务登记、TaskExecution 记录
与告警路由失配。实现体已随四域切分下沉（audit/file 清理经各域 services、任务域
清理与导入导出经 task.services、身份/会话/风控巡检经 identity 内部模块），本模块
只保留任务壳与注册名。
"""

import datetime
from typing import Any

from celery import shared_task
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from audit.contracts import auto_clean_operation_log
from common.celery.decorator import register_as_period_task
from common.core.package.availability import is_package_enabled
from common.utils import get_logger
from file.contracts import (
    auto_clean_preview_cache,
    auto_clean_tmp_file,
    auto_clean_upload_file,
)
from task.contracts import (
    auto_clean_black_token,
    clean_export_records,
    clean_import_records,
    clean_task_executions,
)

logger = get_logger(__name__)

# 出站 Webhook 周期任务随 open_platform 装配；包被 PACKAGE_DISABLE 摘除时不导入
# （任务不注册，遗留周期任务由既有 clean_celery_periodic_tasks 清理）
if is_package_enabled("open_platform"):
    from open_platform.webhook_tasks import deliver_webhook as _deliver_webhook  # noqa: F401,E402
    from open_platform.webhook_tasks import (  # noqa: F401,E402
        sweep_expired_webhook_retries as _sweep_expired_webhook_retries,
    )

# 定时报表周期任务随 dataset 装配；包被 PACKAGE_DISABLE 摘除时不导入
# （任务不注册，遗留周期任务由既有 clean_celery_periodic_tasks 清理）
if is_package_enabled("dataset"):
    from dataset.analysis_tasks import dispatch_scheduled_reports as _dispatch_scheduled_reports  # noqa: F401,E402

# LDAP 同步周期任务随 ldap 装配；celery autodiscover 只导入 <app>.tasks，
# 子包任务必须在此显式引入才会注册到 django_celery_beat
if is_package_enabled("ldap"):
    from ldap.tasks import sync_ldap_directory_job as _sync_ldap_directory_job  # noqa: F401,E402


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="2 2 * * *")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def auto_clean_operation_job() -> None:
    # 保留期读取系统配置 OPERATION_LOG_RETENTION_DAYS（默认 180 天），不再硬编码
    auto_clean_operation_log()


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="22 2 * * *")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def auto_clean_black_token_job() -> None:
    auto_clean_black_token(clean_day=7)


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="0 8 * * *")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def account_expiry_job() -> Any:
    """账号有效期维护：到期前 N 天提醒（站内信 + 邮件），到期自动停用。"""
    from identity.contracts import disable_expired_accounts, notify_expiring_accounts

    notified = notify_expiring_accounts()
    disabled = disable_expired_accounts()
    return {"notified": notified, "disabled": disabled}


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="32 2 * * *")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def auto_clean_tmp_file_job() -> None:
    auto_clean_tmp_file(clean_day=7)


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="56 2 * * *")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def auto_clean_upload_file_job() -> None:
    """清理超过保留期的正式上传文件（FILE_KEEP_DAYS，默认 0 = 不清理）。"""
    auto_clean_upload_file()


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="4 3 * * *")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def auto_clean_preview_cache_job() -> None:
    """清理预览缓存（孤儿目录 + 超 FILE_PREVIEW_CACHE_KEEP_DAYS 未访问的缓存）。"""
    auto_clean_preview_cache()


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="42 2 * * *")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def auto_clean_task_execution_job() -> Any:
    """清理超过保留期的执行历史与日志文件（TaskResult 删除联动清日志）。"""
    return clean_task_executions()


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="52 2 * * *")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def auto_clean_export_record_job() -> Any:
    """清理超过保留期的异步导出记录与产物文件（EXPORT_FILE_KEEP_DAYS，默认 7 天）。"""
    return clean_export_records()


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="58 2 * * *")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def auto_clean_import_record_job() -> Any:
    """清理超过保留期的异步导入记录、源文件与错误报告（IMPORT_RECORD_KEEP_DAYS，默认 30 天）。"""
    return clean_import_records()


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(interval=300)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def auto_expire_user_session_job() -> Any:
    """HTTP 会话活跃窗口（SESSION_ONLINE_TIMEOUT，默认 300s）外置离线。

    WS 会话不在此列：其在线判定由 channel 存活决定，优雅断开由 WS logout
    钩子标记，异常残留由 auto_clean_user_session_job 按保留期回收。
    """
    from identity.contracts import expire_stale_sessions

    count = expire_stale_sessions()
    if count:
        logger.info("Expire stale user sessions: %s rows", count)
    return count


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="12 3 * * *")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def auto_clean_user_session_job() -> Any:
    """删除超过保留期的会话记录（USER_SESSION_RETENTION_DAYS，默认 30 天）。"""
    from identity.contracts import clean_expired_sessions

    removed = clean_expired_sessions()
    if removed:
        logger.info("Clean user session: %s rows", removed)
    return removed


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="6 3 * * *")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def auto_clean_upload_sessions_job() -> Any:
    """清理过期分片上传会话（分片文件 + 会话行；断点续传「传到一半放弃」的兜底）。"""
    from file.contracts import auto_clean_upload_sessions

    return auto_clean_upload_sessions(clean_day=1)


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="22 3 * * *")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def auto_clean_pat_job() -> Any:
    """清理个人访问令牌：过期超 30 天的凭证，以及停用且 30 天未更新的凭证。"""
    from identity.models.token import PersonalAccessToken

    deadline = timezone.now() - datetime.timedelta(days=30)
    removed = PersonalAccessToken.objects.filter(
        models.Q(expired_at__lt=deadline) | models.Q(is_active=False, updated_time__lt=deadline)
    ).delete()[0]
    if removed:
        logger.info("Clean personal access tokens: %s rows", removed)
    return removed


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def convert_office_preview_task(upload_pk: Any) -> Any:
    """Office 文件转 PDF 预览：走 heavy 队列，产物落预览缓存。

    队列归属由 `CELERY_TASK_ROUTES` 按任务名路由；结束后释放转换锁，
    让后续请求（转换失败的场景）可以重新触发。
    """
    from django.core.cache import cache

    from file.contracts import convert_office_to_pdf
    from file.models import UploadFile

    try:
        upload = UploadFile.all_objects.filter(pk=upload_pk).first()
        if upload is None:
            return False
        return bool(convert_office_to_pdf(upload))
    finally:
        cache.delete(f"office_converting_{upload_pk}")


# acks_late=True：worker 崩溃 / 宿主重启 / 硬超时杀进程时消息不丢（未 ack 即重投）。
# 重投安全由实现体的终态守卫保证（record.status ∈ 终态直接跳过，不重复渲染/导入），
# 与邮件/Webhook 任务同口径（守护测试 tests/unit/system/test_async_task_acks.py）。
@shared_task(bind=True, acks_late=True, verbose_name=_("Async export data"))  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def async_export_data_task(self: Any, record_id: Any, view_path: Any, query_params: Any, user_pk: Any) -> Any:
    """异步执行数据导出：重放 export_data 视图，产物落 UploadFile 供下载中心取用。

    记录状态在任务内推进（PENDING → RUNNING → SUCCESS/FAILURE）；同 pk 的
    TaskExecution 由 after_task_publish/prerun/postrun 信号自动记账，
    因此执行历史页与增量日志零成本复用。实现体见 ``task.services._export``。
    """
    from task.contracts import run_async_export

    return run_async_export(record_id, view_path, query_params, user_pk)


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="23 4 * * *")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def scan_account_risk_job() -> Any:
    """账号安全风险巡检：弱项巡检一次，产出/刷新待处置风险清单。"""
    from identity.contracts import scan_account_risks

    return scan_account_risks()


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="12 3 * * *")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def auto_clean_file_access_log_job() -> Any:
    """清理超过保留期的文件访问日志（FILE_ACCESS_LOG_KEEP_DAYS，0 = 不清理）。"""
    from file.contracts import clean_expired_file_access_logs

    return clean_expired_file_access_logs()


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="17 4 * * *")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def demo_account_selfheal_job() -> Any:
    """公开演示账号自愈（skipped when demo data is absent，非演示环境零成本跳过）。

    每日恢复 seed_demo_admin 发布态一次：重置演示密码、重挂演示角色与菜单裁剪、
    重申 MFA 白名单收窄，并清除该账号的登录失败锁定与 MFA 锁定——防恶意访客
    改密码 / 故意输错锁死公共演示登录（密码本就公开，锁定无安全增益）。
    演示账号被人工停用或移入回收站视为有意下线，跳过不自愈。
    """
    from django.apps import apps as django_apps
    from django.core.management import call_command

    from identity.contracts import UserInfo
    from settings.contracts import LoginBlockUtil, MFABlockUtils

    if not django_apps.is_installed("demo_seed"):
        # 演示种子 app 未注册（生产裁剪）却仍被调度：无处自愈，直接跳过
        return None
    from demo_seed.management.commands.seed_demo_admin import ADMIN_USERNAME, is_demo_account

    user = UserInfo.all_objects.filter(username=ADMIN_USERNAME, is_superuser=False).first()
    # 只自愈种子创建的演示账号：同名真实账号不能被重置口令/解除锁定
    if user is None or user.deleted_at or not user.is_active or not is_demo_account(user):
        return None
    call_command("seed_demo_admin")
    LoginBlockUtil.unblock_user(ADMIN_USERNAME)
    MFABlockUtils.unblock_user(ADMIN_USERNAME)
    logger.info("Demo account self-heal done: %s", ADMIN_USERNAME)
    return ADMIN_USERNAME


# acks_late=True 同 async_export_data_task：重投由 run_async_import 的终态守卫幂等化
# （已 SUCCESS/FAILURE/REVOKED 的记录直接跳过；崩溃在途的外层事务随连接丢失回滚）。
@shared_task(bind=True, acks_late=True, verbose_name=_("Async import data"))  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def async_import_data_task(self: Any, record_id: Any, view_path: Any, user_pk: Any) -> Any:
    """异步执行数据导入：任务内解析源文件，逐行 savepoint 导入并生成失败行报告。

    - 记录状态在任务内推进（PENDING → RUNNING → SUCCESS/FAILURE）；同 pk 的
      TaskExecution 在同步执行（apply/EAGER）时补建，执行历史/增量日志双环境可用；
    - 逐行独立 savepoint：单行失败回滚该行继续下一行；失败率超
      IMPORT_FAIL_RATE_LIMIT（默认 0.5，0=不限制）时中止并回滚全部成功行；
    - 校验/写入复用目标视图的 serializer（字段权限/联动校验同源），
      threadlocal 请求注入保证 creator 信号正常赋值。
    实现体见 ``task.services._import``。
    """
    from task.contracts import run_async_import

    return run_async_import(record_id, view_path, user_pk)
