#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""数据脱敏路由注册：视图实现位于本包，路由挂载在 audit 域前缀下。

- audit 域（``/api/audit/``）：脱敏规则 CRUD 与实时预览。

调用方只传自己的 router，path / basename 保持与原注册一致。
"""

from typing import Any

from datamask.views import DataMaskRuleViewSet


def register_audit(router: Any) -> None:
    """在 audit router 上注册脱敏规则管理视图。"""
    router.register("mask-rules", DataMaskRuleViewSet, basename="data_mask_rule")
