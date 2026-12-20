#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""审计域的 AI 动作声明（操作日志 / 登录日志，只读）。

由 ``ai.services.actions.ai_registry`` 自动发现；执行复用既有日志查询接口，数据域与脱敏
口径随调用者权限链，AI 侧不额外放宽。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _

from common.core.package.availability import is_package_enabled

AI_ACTIONS: dict[str, Any]

if is_package_enabled("ai"):
    from ai.contracts import IN_QUERY, api_action

    AI_ACTIONS = {
        "log.operation": api_action(
            key="log.operation",
            label=_("Search operation logs"),
            description=_("Audit trail of operations (module, operator, status, time); newest first"),
            method="GET",
            path="/api/audit/logs/operation",
            params={
                "module": {"type": "string", "required": False, "in": IN_QUERY, "description": "Module keyword"},
                "creator_id": {
                    "type": "pk",
                    "required": False,
                    "in": IN_QUERY,
                    "description": "Operator user id (from user search)",
                },
            },
        ),
        "log.login": api_action(
            key="log.login",
            label=_("Search login logs"),
            description=_("Login history (user, IP, user agent, success/failure); newest first"),
            method="GET",
            path="/api/audit/logs/login",
            params={
                "username": {
                    "type": "string",
                    "required": False,
                    "in": IN_QUERY,
                    "description": "Username keyword (fuzzy)",
                }
            },
        ),
        "log.operation_detail": api_action(
            key="log.operation_detail",
            label=_("Show an operation log entry"),
            description=_("One operation log entry with request payload, response and change details"),
            method="GET",
            path="/api/audit/logs/operation/<pk>",
            params={"pk": {"type": "pk", "required": True, "in": "path", "description": "Log id (from log.operation)"}},
        ),
        "log.mine": api_action(
            key="log.mine",
            label=_("Show my login history"),
            description=_("Login history of the current user (time, IP, device, result)"),
            method="GET",
            path="/api/audit/user/log",
            params={},
        ),
    }
else:
    AI_ACTIONS = {}
