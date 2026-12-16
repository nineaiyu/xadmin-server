#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""LDAP/AD 设置视图：retrieve 回显 / partialUpdate 保存 / create 连接测试。

与邮件/IM 测试同口径：``POST`` 即「测试」——按表单当前值（未带字段
回退到已存配置）构造 ``LdapConfig`` 快照显式传参，实际 bind + 搜索并返回
用户/部门计数；失败转可读 ApiResponse，不影响登录。全程不 ``setattr(settings,
...)``，并发期间真实请求不可能读到测试值。
"""

import json
from typing import Any

from django.conf import settings
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action
from rest_framework.request import Request

from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema
from common.utils import get_logger
from identity.ldap.client import LdapConfig, LdapConfigError, LDAPException
from settings.serializers.ldap import LdapSettingSerializer
from settings.services import build_setting_effective
from settings.utils.test_connection import build_test_values
from settings.views.settings import BaseSettingViewSet

logger = get_logger(__name__)

#: 目录同步周期任务名（identity/ldap/tasks.py 的注册名）
LDAP_SYNC_TASK = "identity.ldap.tasks.sync_ldap_directory_job"
#: 同步状态回显的最近摘要条数
SYNC_AUDIT_LIMIT = 10

# 测试时允许被表单值覆盖（未提交键回退已存配置）的 settings 键
_TEST_VALUE_KEYS = [
    "LDAP_SERVER_URI",
    "LDAP_START_TLS",
    "LDAP_BIND_DN",
    "LDAP_CONNECT_TIMEOUT",
    "LDAP_USER_SEARCH_BASE",
    "LDAP_USER_FILTER",
    "LDAP_ATTR_USERNAME",
    "LDAP_ATTR_NICKNAME",
    "LDAP_ATTR_EMAIL",
    "LDAP_ATTR_PHONE",
    "LDAP_DEPT_ENABLED",
    "LDAP_DEPT_SEARCH_BASE",
]

# write_only 密文：表单重新输入（非空）才覆盖，留空沿用已存值
_SECRET_KEYS = {"LDAP_BIND_PASSWORD"}


class LdapServerSettingViewSet(BaseSettingViewSet):
    """LDAP 服务设置与连接测试"""

    serializer_class = LdapSettingSerializer
    category = "ldap"

    def get_readonly_values(self, values: dict[str, Any]) -> dict[str, Any]:
        """附加「实际生效状态」诊断(开关与服务器配置完整性,硬判定)。"""
        return {"effective": build_setting_effective("ldap")}

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """测试{cls}"""
        serializer = self.get_serializer_class()(data=request.data)
        serializer.is_valid(raise_exception=True)

        values = build_test_values(
            serializer.validated_data,
            request.data,
            keys=_TEST_VALUE_KEYS,
            secret_keys=_SECRET_KEYS,
        )
        if not values.get("LDAP_SERVER_URI"):
            return ApiResponse(code=1001, detail=_("Server URI is required"))
        if not values.get("LDAP_USER_SEARCH_BASE"):
            return ApiResponse(code=1001, detail=_("User search base is required"))

        config = LdapConfig.from_values(values)
        try:
            from identity.ldap.sync import test_ldap_connection

            result = test_ldap_connection(config)
        except LdapConfigError as e:
            # 配置不完整为平台自持文案（区别于 SDK/原始异常），保留细节引导管理员补配置
            return ApiResponse(code=1001, detail=str(e))
        except LDAPException:
            # SDK 异常细节只留服务端日志，对外统一文案避免泄露目录内部信息
            logger.warning("LDAP connection test failed", exc_info=True)
            return ApiResponse(code=1002, detail=_("LDAP connection test failed, please check the LDAP configuration"))
        except Exception:  # noqa: BLE001 测试入口兜底，不给前端裸异常
            logger.warning("LDAP connection test unexpected error", exc_info=True)
            return ApiResponse(code=1002, detail=_("LDAP connection test failed, please check the LDAP configuration"))
        return ApiResponse(
            detail=_("Connection OK: {user_count} users, {dept_count} departments found").format(**result),
            data=result,
        )

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=False, url_path="sync-status")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def sync_status(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """LDAP 同步状态

        同步开关 / 缺失成员策略 / 周期任务调度状态 + 最近若干轮同步摘要
        （``LDAP:sync`` 审计），用于确认目录同步是否真在跑。
        """
        from audit.contracts import OperationLog
        from identity.ldap.sync import get_group_role_map

        rows = (
            OperationLog.objects.filter(auth_type=OperationLog.AuthType.LDAP, module="LDAP:sync")
            .order_by("-created_time")
            .values("created_time", "status_code", "changes")[:SYNC_AUDIT_LIMIT]
        )
        return ApiResponse(
            data={
                "enabled": bool(getattr(settings, "LDAP_SYNC_ENABLED", False)),
                "auto_create": bool(getattr(settings, "LDAP_SYNC_AUTO_CREATE", False)),
                "missing_policy": str(getattr(settings, "LDAP_SYNC_MISSING_POLICY", "") or ""),
                "group_role_mapped": len(get_group_role_map()),
                "task": _periodic_task_state(),
                "results": [
                    {
                        "created_time": row["created_time"],
                        "status_code": row["status_code"],
                        "summary": _sync_summary(row["changes"]),
                    }
                    for row in rows
                ],
            }
        )

    @extend_schema(request=None, responses=get_default_response_schema())
    @action(methods=["post"], detail=False, url_path="sync")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def sync(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """立即执行目录同步

        异步投递给 celery worker（不阻塞请求），摘要落 ``LDAP:sync`` 审计后
        由 sync-status 回读；同步开关关闭或目录未配置时直接拒绝。
        """
        if not getattr(settings, "LDAP_SYNC_ENABLED", False):
            return ApiResponse(code=1001, detail=_("LDAP directory sync is disabled"))
        if not getattr(settings, "LDAP_SERVER_URI", "") or not getattr(settings, "LDAP_USER_SEARCH_BASE", ""):
            return ApiResponse(code=1001, detail=_("LDAP server address (LDAP_SERVER_URI) is not configured"))
        from identity.ldap.tasks import enqueue_ldap_sync

        task = enqueue_ldap_sync()
        payload: dict[str, Any] = {"task_id": str(getattr(task, "id", "")), "state": str(getattr(task, "state", ""))}
        # eager（测试 / E2E）下任务已就地跑完：摘要直接带回，前端无需再轮询
        outcome = getattr(task, "result", None)
        if getattr(task, "state", "") == "SUCCESS" and isinstance(outcome, dict):
            payload["summary"] = outcome
        return ApiResponse(data=payload)


def _periodic_task_state() -> dict[str, Any]:
    """周期任务调度状态（未注册进 beat 时各字段为空，不报错）。"""
    from django_celery_beat.models import PeriodicTask

    task = PeriodicTask.objects.filter(task=LDAP_SYNC_TASK).first()
    return {
        "name": LDAP_SYNC_TASK,
        "scheduled": task is not None,
        "enabled": bool(task and task.enabled),
        "last_run_at": getattr(task, "last_run_at", None),
        "total_run_count": int(getattr(task, "total_run_count", 0) or 0),
    }


def _sync_summary(changes: Any) -> dict[str, Any]:
    """审计 changes（JSON 文本）→ 同步摘要；非法内容按空摘要处理。"""
    if not changes:
        return {}
    try:
        payload = json.loads(changes)
    except (TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}
