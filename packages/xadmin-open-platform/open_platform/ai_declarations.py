#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""开放平台的 AI 动作声明（API 应用 / Webhook 订阅与投递）。"""

from django.utils.translation import gettext_lazy as _

from ai.contracts import IN_QUERY, api_action

AI_ACTIONS = {
    # ---- 开放平台（只读） ----
    "api_app.list": api_action(
        key="api_app.list",
        label=_("List open platform applications"),
        description=_("Open platform applications (name, client id, scopes, rate limit, enabled state)"),
        method="GET",
        path="/api/identity/api-applications",
        params={
            "name": {"type": "string", "required": False, "in": IN_QUERY, "description": "Application name keyword"}
        },
        modules=("open_platform",),
    ),
    # ---- Webhook 订阅 ----
    "webhook.list": api_action(
        key="webhook.list",
        label=_("List webhook subscriptions"),
        description=_("Outbound webhook subscriptions (target URL, subscribed events, enabled state)"),
        method="GET",
        path="/api/task/webhooks/subscriptions",
        params={},
        modules=("task_center", "webhook"),
    ),
    "webhook.deliveries": api_action(
        key="webhook.deliveries",
        label=_("List webhook deliveries"),
        description=_("Delivery history of outbound webhooks (event, status, attempts, response code)"),
        method="GET",
        path="/api/task/webhooks/deliveries",
        params={
            "status": {
                "type": "string",
                "required": False,
                "in": IN_QUERY,
                "description": "Filter by delivery status keyword",
            }
        },
        modules=("task_center", "webhook"),
    ),
}
