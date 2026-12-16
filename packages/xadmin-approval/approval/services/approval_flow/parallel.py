#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""并行网关：分支结构规划与分支内推进（fork / join 节点的运行时辅助）。

结构约定（保存定义时由序列化器校验，运行时信任定义）：

- 并行网关（node_type=fork）的 routes 按 target 升序定义分支范围：
  分支 i 覆盖 ``[routes[i].target, routes[i+1].target)``，最后一条覆盖
  ``[routes[last].target, join.order)``；
- 汇聚节点（node_type=join）是 fork 之后、覆盖全部分支区间的第一个 join 节点；
- 分支区间内只能有审批节点（不支持嵌套并行 / 分支内排他路由）；
- fork 每个命中路由开启一个并行分支，全部分支完成才从 join 继续推进。

本模块是纯函数（不写库），engine 负责事务、任务与状态落库。
"""

from typing import Any


def branch_key_for(fork_order: Any, route_index: Any) -> str:
    return f"{int(fork_order)}:{int(route_index)}"


def parse_branch_key(value: Any) -> tuple[int, int] | None:
    """解析分支标识；非并行任务（空串）或脏值返回 None。"""
    if not value:
        return None
    try:
        fork_order, route_index = str(value).split(":", 1)
        return int(fork_order), int(route_index)
    except (TypeError, ValueError):
        return None


def plan_forks(nodes: Any) -> dict[int, dict[str, Any]]:
    """构建全部并行网关的分支计划：``{fork_order: {join, branches: [{start,end}]}}``。

    ``nodes`` 为按 order 升序物化的节点集；结构非法（缺 join / 分支区间倒置）
    返回空计划（运行时 fail-closed 阻塞在 fork 节点，保存期校验本应拦截）。
    """
    ordered = list(nodes or [])
    by_order = {int(node.order): node for node in ordered}
    plans: dict[int, dict[str, Any]] = {}
    for fork in ordered:
        if getattr(fork, "node_type", "approval") != "fork":
            continue
        targets: list[int] = []
        for route in fork.routes or []:
            try:
                target = int(route.get("target"))
            except (TypeError, ValueError):
                continue
            if target > int(fork.order) and target not in targets:
                targets.append(target)
        targets.sort()
        if not targets:
            continue
        join = next(
            (
                node
                for node in ordered
                if getattr(node, "node_type", "approval") == "join" and int(node.order) > targets[-1]
            ),
            None,
        )
        if join is None:
            continue
        branches: list[dict[str, int]] = []
        for index, start in enumerate(targets):
            end = targets[index + 1] if index + 1 < len(targets) else int(join.order)
            if start not in by_order or start >= end:
                branches = []
                break
            branches.append({"start": start, "end": end})
        if branches:
            plans[int(fork.order)] = {"join": join, "branches": branches}
    return plans


def matched_branch_indexes(fork: Any, form_data: Any, plan: dict[str, Any]) -> list[int]:
    """运行时命中的分支序号（按 fork.routes 的顺序，与分支 plan 一一对应）。

    仅 `routes` 中求值为真的路由开启分支；全部未命中视为结构异常，返回空列表
    （调用方 fail-closed，不猜测走向）。
    """
    from .conditions import eval_condition

    routes = fork.routes or []
    matched: list[int] = []
    # plan 的分支区间按 target 升序；路由的书写顺序与 target 升序经保存校验一致
    for index, route in enumerate(routes):
        if index >= len(plan.get("branches") or []):
            break
        if eval_condition(route.get("condition"), form_data):
            matched.append(index)
    return matched


def next_in_branch(nodes: Any, order: Any, end_order: Any, form_data: Any) -> Any:
    """分支内下一节点：``order`` 之后、``end_order``（不含）之前首个条件命中节点。

    分支内不支持排他路由（保存期校验），因此仅线性 + 节点条件语义；返回 None =
    分支完成，等待汇聚。
    """
    from .conditions import eval_condition

    lower = int(order)
    upper = int(end_order)
    for node in nodes:
        node_order = int(node.order)
        if node_order <= lower or node_order >= upper:
            continue
        if eval_condition(node.condition, form_data):
            return node
    return None


def order_in_parallel_span(nodes: Any, order: Any) -> bool:
    """节点 order 是否落在任一并行分支区间 ``[fork.order, join.order]`` 内。

    并行区域内的节点不支持作为退回目标：分支任务没有独立的「当前节点」进度，
    单独重开某个分支节点会让汇聚判定失去分支完成记录，语义不可收敛。
    """
    try:
        wanted = int(order)
    except (TypeError, ValueError):
        return False
    for fork_order, plan in plan_forks(nodes).items():
        join_order = int(plan["join"].order)
        if fork_order <= wanted <= join_order:
            return True
    return False


def fork_plan_of(nodes: Any, branch_key: Any) -> tuple[Any, dict[str, Any], int] | tuple[None, None, None]:
    """按分支标识取 (fork 节点, 分支计划, 分支序号)；非并行任务返回三个 None。"""
    parsed = parse_branch_key(branch_key)
    if parsed is None:
        return None, None, None
    fork_order, route_index = parsed
    plans = plan_forks(nodes)
    plan = plans.get(fork_order)
    if plan is None or route_index >= len(plan["branches"]):
        return None, None, None
    fork = next((node for node in nodes if int(node.order) == fork_order), None)
    if fork is None:
        return None, None, None
    return fork, plan, route_index
