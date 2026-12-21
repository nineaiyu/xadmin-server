#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""datamask 域信号处理器：DataMaskRule 变更联动脱敏缓存失效。"""

import logging
from typing import Any

from django.db.models.signals import m2m_changed, post_save, pre_delete
from django.dispatch import receiver

from datamask.mask_rules import invalid_mask_cache
from datamask.models import DataMaskRule

logger = logging.getLogger(__name__)

M2M_CHANGED_ACTIONS = ("post_add", "post_remove", "post_clear")


@receiver([post_save, pre_delete], sender=DataMaskRule)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def invalid_mask_cache_handler(sender: Any, instance: Any, **kwargs: Any) -> None:
    # 脱敏规则变更（含改 model/field/is_active）失效对应模型缓存
    invalid_mask_cache(instance.model if instance.model else None)
    logger.info(f"invalid mask cache {instance}")


@receiver(m2m_changed, sender=DataMaskRule.roles.through)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def invalid_mask_roles_m2m_cache_handler(sender: Any, instance: Any, action: Any, **kwargs: Any) -> None:
    # roles 直改（绕过 save）同样失效该规则所属模型缓存
    if action not in M2M_CHANGED_ACTIONS:
        return
    invalid_mask_cache(instance.model if instance.model else None)
    logger.info(f"invalid mask cache by roles m2m {instance}")
