#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""内核默认宽松权限策略的一次性构造告警（非 pytest / 非 DEBUG 环境）."""

from __future__ import annotations

import os
import threading

from common.utils import get_logger

logger = get_logger(__name__)

#: 告警去重标记（每进程一次）
_EMITTED = False
_LOCK = threading.Lock()


def warn_default_loose_policy() -> None:
    """构造内核默认宽松策略时告警一次：说明生产严格策略由托管层装配."""
    global _EMITTED
    if _EMITTED or os.environ.get("PYTEST_CURRENT_TEST", "").strip():
        return
    try:
        from common.settings_contract import kernel_setting

        if bool(kernel_setting("DEBUG")) or bool(kernel_setting("DEBUG_DEV")):
            return
    except Exception:  # noqa: BLE001 Django 未配置时按非调试环境处理
        pass
    with _LOCK:
        if _EMITTED:
            return
        _EMITTED = True
    logger.warning(
        "内核默认宽松策略被构造；生产严格策略由托管层装配"
        "（default loose PermissionPolicy constructed: enforce_grants=None legacy / "
        "enforce_trust=False；production strict policy is assembled by the managed runtime layer）"
    )
