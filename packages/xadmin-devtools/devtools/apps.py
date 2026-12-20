#!/usr/bin/env python
# -*- coding: utf-8 -*-
from django.apps import AppConfig


class DevtoolsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "devtools"

    def ready(self) -> None:
        """接入存储后端、授权解析器、出箱 sink 与审计钩子，最后启动运行时插件热加载（严格模式下存储后端 fail-fast）.

        顺序约定：``maybe_start_runtime_watch()`` 内部会 ``sync()`` 加载插件并执行生命周期 /
        激活回调，必须排在全部接线**之后**——否则进程启动时就已启用的插件在首次 ``sync()``
        期间拿到的是内核默认的内存存储后端，其生命周期事件也赶不上出箱 sink。
        """

        from django.core.exceptions import ImproperlyConfigured

        from common.utils import get_logger
        from devtools import tasks  # noqa: F401 周期任务（出箱自动分派）须显式 import 才会执行装饰器完成注册
        from devtools.services.plugin_runtime_startup import maybe_start_runtime_watch, process_role
        from devtools.services.plugin_runtime_storage import register_django_storage_backend
        from devtools.services.plugin_trust_policy import runtime_strict_security_enabled

        logger = get_logger(__name__)
        try:
            from common.metrics import register_metrics_collector
            from devtools.services.plugin_metrics import collect_plugin_metrics_prometheus

            register_metrics_collector(collect_plugin_metrics_prometheus)
        except Exception:  # noqa: BLE001 指标采集器登记失败不得阻断宿主启动
            logger.warning("登记插件指标采集器失败（已忽略）", exc_info=True)
        if not register_django_storage_backend():
            if runtime_strict_security_enabled():
                raise ImproperlyConfigured(
                    "运行时插件持久化存储后端注册失败：生产严格模式（XADMIN_PLUGIN_STRICT_SECURITY）要求可用的 ORM 存储后端（devtools_runtime_plugin_record）"
                )
            logger.warning("运行时插件存储后端注册失败，当前为内存后端（非严格模式放行）")
        try:
            from common.core.plugin.permissions import set_default_grant_resolver
            from devtools.services.plugin_control_plane import package_granted_permissions

            set_default_grant_resolver(package_granted_permissions)
        except Exception:  # noqa: BLE001 授权解析器接线失败不得阻断宿主启动
            logger.warning("登记运行时插件授权解析器失败（已忽略）", exc_info=True)
        try:
            from common.core.events import list_event_outboxes, register_event_outbox
            from devtools.services.event_outbox import enqueue_domain_event

            if enqueue_domain_event not in list_event_outboxes():
                register_event_outbox(enqueue_domain_event)
        except Exception:  # noqa: BLE001 出箱 sink 接线失败不得阻断宿主启动
            logger.warning("登记领域事件出箱 sink 失败（已忽略）", exc_info=True)
        if process_role() in {"test", "cli"}:
            # 测试 / CLI 角色不登记全局审计钩子，也不启动运行时宿主（热加载仅限常驻 web 角色）
            return
        try:
            from devtools.services.plugin_audit import register_plugin_audit_hooks

            register_plugin_audit_hooks()
        except Exception:  # noqa: BLE001 审计接线失败不得阻断宿主启动
            logger.warning("接入运行时插件审计钩子失败（已忽略）", exc_info=True)
        maybe_start_runtime_watch()
