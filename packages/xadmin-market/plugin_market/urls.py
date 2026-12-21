#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件市场路由：独立前缀 ``/api/xadmin/plugin-market/`` 挂载（由 ``server/urls.py`` include）."""

from __future__ import annotations

from rest_framework.routers import SimpleRouter

from plugin_market.views.plugin_market import (
    PluginMarketPluginViewSet,
    PluginMarketReviewViewSet,
    PluginMarketSourceViewSet,
    PluginMarketViewSet,
)

app_name = "plugin_market"

router = SimpleRouter(False)
router.register("plugin-market", PluginMarketViewSet, basename="plugin-market")
router.register("plugin-market/plugins", PluginMarketPluginViewSet, basename="plugin-market-plugin")
router.register("plugin-market/sources", PluginMarketSourceViewSet, basename="plugin-market-source")
router.register("plugin-market/reviews", PluginMarketReviewViewSet, basename="plugin-market-review")

urlpatterns = router.urls
