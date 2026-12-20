#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""依赖图有向环检测（纯函数，package 注册表校验与插件依赖求解共用）."""

from __future__ import annotations

from collections.abc import Iterable, Mapping


def find_dependency_cycles(
    graph: Mapping[str, Iterable[str]],
    nodes: Iterable[str] | None = None,
) -> list[tuple[str, ...]]:
    """返回有向图中的全部环路径（按节点 id 升序、去重，路径不含重复起点）.

    ``graph`` 为 ``节点 → 依赖节点集合``；``nodes`` 为空时取 ``graph`` 全部键。
    只遍历落在 ``nodes`` 集合里的节点（缺失依赖被忽略），检测采用三色 DFS。
    """
    node_set = set(graph) if nodes is None else set(nodes)
    color: dict[str, int] = {node: 0 for node in node_set}
    stack: list[str] = []
    cycles: list[tuple[str, ...]] = []
    seen: set[frozenset[str]] = set()

    def visit(node: str) -> None:
        color[node] = 1
        stack.append(node)
        for dep in graph.get(node, ()):
            if dep not in color:
                continue
            if color[dep] == 0:
                visit(dep)
            elif color[dep] == 1:
                cycle = tuple(stack[stack.index(dep) :])
                key = frozenset(cycle)
                if key not in seen:
                    seen.add(key)
                    cycles.append(cycle)
        stack.pop()
        color[node] = 2

    for node in sorted(node_set):
        if color[node] == 0:
            visit(node)
    return cycles
