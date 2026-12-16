#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""兼容 shim：开放平台服务实现已迁至 ``open_platform.services.open_platform``。

保留本模块供既有 import 继续解析；实现经 ``open_platform.contracts`` 委托，
新增代码请直接从 ``open_platform.contracts`` 导入。
"""

from open_platform.contracts import (
    ABSENT_APPLICATION_SECRET_HASH,
    CALLBACK_PROBE_TOTAL_BUDGET_SECONDS,
    CALLBACK_TIMEOUT_SECONDS,
    CLIENT_SECRET_PREFIX,
    application_usage_stats,
    build_callback_secret,
    build_client_credentials,
    send_test_callback,
    verify_application_credentials,
)

__all__ = [
    "ABSENT_APPLICATION_SECRET_HASH",
    "CALLBACK_PROBE_TOTAL_BUDGET_SECONDS",
    "CALLBACK_TIMEOUT_SECONDS",
    "CLIENT_SECRET_PREFIX",
    "application_usage_stats",
    "build_callback_secret",
    "build_client_credentials",
    "send_test_callback",
    "verify_application_credentials",
]
