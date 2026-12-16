#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""开放平台路由注册：视图实现位于本包，路由挂载在 identity / task 各自前缀下。

- identity 域（``/api/identity/``）：API 应用管理、已授权应用；
- 开放平台换发与 OAuth 端点（``/api/identity/open/``，无 router 前缀直挂）；
- task 域（``/api/task/``）：Webhook 订阅与投递审计。

调用方只传自己的 router，path / basename / namespace 保持与原注册一致。
"""

from typing import Any

from django.urls import path

from open_platform.views.authorized_app import AuthorizedApplicationViewSet, MyAuthorizedApplicationViewSet
from open_platform.views.open.open import ApiApplicationTokenAPIView, ApiApplicationViewSet
from open_platform.views.open.open_oauth import (
    OpenOAuthApproveAPIView,
    OpenOAuthAuthorizeAPIView,
    OpenOAuthRevokeAPIView,
    OpenOAuthTokenAPIView,
)
from open_platform.views.webhook import WebhookDeliveryViewSet, WebhookSubscriptionViewSet


def register_identity(router: Any) -> None:
    """在 identity router 上注册开放平台管理视图。"""
    router.register("api-applications", ApiApplicationViewSet, basename="api_application")
    router.register("my-authorized-applications", MyAuthorizedApplicationViewSet, basename="my_authorized_application")
    router.register("authorized-applications", AuthorizedApplicationViewSet, basename="authorized_application")


def open_urlpatterns() -> list[Any]:
    """开放平台换发与 OAuth 端点（匿名可达由视图 / 白名单决定）。"""
    return [
        path("open/token", ApiApplicationTokenAPIView.as_view()),
        path("open/oauth/authorize", OpenOAuthAuthorizeAPIView.as_view()),
        path("open/oauth/approve", OpenOAuthApproveAPIView.as_view()),
        path("open/oauth/token", OpenOAuthTokenAPIView.as_view()),
        path("open/oauth/revoke", OpenOAuthRevokeAPIView.as_view()),
    ]


def register_task(router: Any) -> None:
    """在 task router 上注册 Webhook 订阅与投递审计视图。"""
    router.register("webhooks/subscriptions", WebhookSubscriptionViewSet, basename="webhook-subscription")
    router.register("webhooks/deliveries", WebhookDeliveryViewSet, basename="webhook-delivery")
