#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""全量审批流引擎：常量与模型按需取数。"""

import uuid
from types import SimpleNamespace
from typing import Any

# 待办计数短缓存（秒）：顶栏角标/页签角标高频轮询（与轻量审批 10s 口径一致）
FLOW_PENDING_COUNT_CACHE_SECONDS = 10
# 超时提醒占位保留期（秒）：同一节点任务一天最多提醒一次
FLOW_REMIND_CACHE_SECONDS = 60 * 60 * 24
# 发起通知节流窗口（秒）：防重复提交刷屏
FLOW_NOTIFY_THROTTLE_SECONDS = 60
# 统计默认回看窗口（天）
FLOW_STATS_WINDOW_DAYS = 30
# 单流程节点数上限：模拟路径/环检测/节点编辑校验的求值面按节点数收敛（防畸形大图）
MAX_FLOW_NODES = 100
# 节点无候选自动通过的告警收件人上限（启用中的超管；防异常数据下通知面失控）
MAX_AUTO_APPROVE_NOTIFY_ADMINS = 20
# 条件运算符白名单
CONDITION_OPS = ("eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte", "contains", "is_empty", "not_empty")
# 实例终态 → 出站 Webhook 事件（flow.*）；PENDING 不经 _finish_instance 不映射
_FLOW_FINISH_EVENTS = {
    "APPROVED": "flow.approved",
    "REJECTED": "flow.rejected",
    "CANCELLED": "flow.cancelled",
}

# 退回重审清零比例会签计数的系统配置键（seed：approval/seeds/systemconfig.json）
RETURN_RESET_COUNT_CONFIG_KEY = "APPROVAL_RETURN_RESET_COUNT"


def return_count_reset_enabled() -> bool:
    """退回重审是否清零比例会签计数（``APPROVAL_RETURN_RESET_COUNT``，默认关）。

    取值优先级（同 SysConfig 既有键）：系统配置页 DB 行 > config.yml / 同名
    环境变量 > conf 默认值表 False。关闭时退回重开后目标节点的历史任务行
    继续混入 RATIO 结算（既有口径，达标线可能失真）；开启时退回把既有任务行
    标记为历史轮次，结算与节点进度只统计本轮任务行（重审 = 重新投票）。
    经 conf_security 注册的 property 读取（键进 ``_known_keys``，拼写错误可诊断）。
    """
    from common.core.config import SysConfig

    value = SysConfig.APPROVAL_RETURN_RESET_COUNT
    if isinstance(value, str):  # 系统配置页可能存字符串形态的布尔
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _models() -> Any:
    """按需返回模型类容器：延迟导入避免模块导入期循环依赖。

    注意用属性访问（``_models().Task``）而非元组解包——本模块大量使用 ``_()``
    做翻译，元组解包里的 ``_`` 占位符会覆盖翻译函数（历史踩坑）。
    """
    from approval.models.approval import ApprovalFlow, ApprovalFlowNode, ApprovalInstance, ApprovalNodeTask

    return SimpleNamespace(Flow=ApprovalFlow, Node=ApprovalFlowNode, Instance=ApprovalInstance, Task=ApprovalNodeTask)


def _users() -> Any:
    from identity.models import UserInfo

    return UserInfo


def _delegations() -> Any:
    from approval.models import ApprovalDelegation

    return ApprovalDelegation


def normalize_task_pk(task_pk: Any) -> Any:
    """任务主键归一：非法形态返回 None（调用方按「任务不存在」拒绝）。

    引擎入口同时被视图层、定时任务与二开代码直接调用：畸形串直接进 ``filter`` 会在
    查询集求值时抛 Django ``ValidationError``（DRF 异常处理器覆盖不到 → 500），``None``
    则会撞上「不能把 None 当查询值」。此处与视图层 ``_resolve_task`` 同口径先归一主键，
    畸形值不送进 ORM。
    """
    try:
        return uuid.UUID(str(task_pk))
    except (AttributeError, TypeError, ValueError):
        return None
