#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""AI 语义审计落库（自 ai_actions 拆分，行为不变）。

- ``audit_ai_action``：AI 动作执行审计（module=AI:action）；
- ``audit_ai_ask``：文档问答审计（module=AI:ask）。

与 AI:nl_query 同一采集口径（AI 观测看板的统一数据源：用量 / 成功率 / 趋势）；
落库统一走 :func:`audit.services.record`（序列化/截断/异常兜底内建），
审计写失败只记日志，不影响业务链路。
"""

from typing import Any

from audit.contracts import OperationLog, record
from common.core.oplog_recorder import desensitize_payload
from common.core.response import API_SUCCESS_CODE


def audit_ai_action(
    user: Any, action_key: str, params: Any, ok: bool, detail: str, extra: dict[str, Any] | None = None
) -> None:
    """AI 动作语义审计：落 OperationLog(module=AI:action, auth_type=ai)。

    ``object_pk`` 写操作人主键是观测看板 top_users 的既定消费契约
    （``ai/views/observability.py`` 按 object_pk 归集用户），非语义错位；
    按操作人筛选走 ``creator`` 列。
    """
    record(
        module="AI:action",
        object_pk=str(getattr(user, "pk", "")),
        creator=user,
        auth_type=OperationLog.AuthType.AI,
        status_code=API_SUCCESS_CODE if ok else 1001,
        response_code=API_SUCCESS_CODE if ok else 1001,
        changes={
            "action": action_key,
            "params": desensitize_payload(params),
            "status": "ok" if ok else "failed",
            "detail": detail,
            **(extra or {}),
        },
    )


def audit_ai_ask(
    user_obj: Any,
    question: str,
    ok: bool,
    detail: str = "",
    usage: dict[str, Any] | None = None,
    guard: dict[str, Any] | None = None,
) -> None:
    """文档问答语义审计：落 OperationLog(module=AI:ask, auth_type=ai)。

    与 AI:action / AI:nl_query 同一采集口径（AI 观测看板的统一数据源：用量/成功率/趋势）。
    usage：LLM 供应商返回的 token 用量（成本维度观测，缺省不写）。
    guard 护栏摘要（prompt 摘要 / 注入标记 / 脱敏命中数 / 输出长度，缺省不写）。
    """
    record(
        module="AI:ask",
        object_pk=str(getattr(user_obj, "pk", "")),
        creator=user_obj,
        auth_type=OperationLog.AuthType.AI,
        status_code=API_SUCCESS_CODE if ok else 1001,
        response_code=API_SUCCESS_CODE if ok else 1001,
        changes={
            "question": (question or "")[:200],
            "status": "ok" if ok else "failed",
            "detail": (detail or "")[:200],
            **({"usage": usage} if usage else {}),
            **({"guard": guard} if guard else {}),
        },
    )
