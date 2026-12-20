#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : department
# author : ly_13
# date : 8/10/2024

import json
from typing import Any

from django.core.cache import cache
from django.db import models
from django.utils.translation import gettext_lazy as _
from rest_framework.utils import encoders

from common.core.cache_version import run_after_commit
from common.core.models import DbAuditModel, DbUuidModel
from common.utils import get_logger

logger = get_logger(__name__)


class DeptInfo(DbAuditModel, DbUuidModel):
    # 部门树缓存有效期（秒）。部门变更通过信号即时失效，TTL 仅兜底。
    DEPT_TREE_CACHE_TTL = 60
    #: 部门树邻接表缓存键：值 = ``{部门主键: 上级主键或 None}``（全量部门一张表）。
    #: 历史上按 (部门, 方向) 缓存展开结果——键随部门数 / 调用组合膨胀，每个键各查一次
    #: 全表，失效靠 ``delete_pattern("dept_recursion_*")`` 扫描整个键空间。
    DEPT_TREE_CACHE_KEY = "dept_tree_adjacency"

    name = models.CharField(verbose_name=_("Department name"), max_length=128)
    code = models.CharField(max_length=128, verbose_name=_("Department code"), unique=True)
    parent = models.ForeignKey(
        "identity.DeptInfo",
        on_delete=models.PROTECT,
        verbose_name=_("Superior department"),
        null=True,
        blank=True,
        related_query_name="parent_query",
    )
    leader = models.ForeignKey(
        "identity.UserInfo",
        on_delete=models.SET_NULL,
        verbose_name=_("Leader"),
        null=True,
        blank=True,
        related_name="leader_depts",
        help_text=_("Department leader, who can be granted data permissions of the led departments"),
    )
    managers = models.ManyToManyField(
        "identity.UserInfo",
        through="identity.DeptManagerAssignment",
        through_fields=("dept", "user"),
        blank=True,
        related_name="managed_depts",
        verbose_name=_("Department managers"),
        help_text=_("Users appointed to manage this department and its descendants"),
    )
    roles = models.ManyToManyField("identity.UserRole", verbose_name=_("Role permission"), blank=True)
    rank = models.IntegerField(verbose_name=_("Rank"), default=99)
    auto_bind = models.BooleanField(
        verbose_name=_("Auto bind"),
        default=False,
        help_text=_(
            "If the value of the registration parameter channel is consistent with the department code, the user is automatically bound to the department"
        ),
    )
    is_active = models.BooleanField(verbose_name=_("Is active"), default=True)

    @classmethod
    def _dept_adjacency(cls) -> dict[str, str | None]:
        """全量部门邻接表 ``{主键: 上级主键或 None}``（单键缓存；变更经信号删键）。"""
        cached: dict[str, str | None] | None = cache.get(cls.DEPT_TREE_CACHE_KEY)
        if cached is not None:
            return cached
        adjacency = {
            str(pk): (str(parent) if parent is not None else None)
            for pk, parent in cls.objects.values_list("pk", "parent")
        }
        cache.set(cls.DEPT_TREE_CACHE_KEY, adjacency, cls.DEPT_TREE_CACHE_TTL)
        return adjacency

    @classmethod
    def _expand_depts(cls, dept_ids: Any, is_parent: Any, adjacency: dict[str, str | None]) -> list[str]:
        """在邻接表上迭代展开（含输入自身，字符串主键，结果有序）。"""
        result: set[str] = set()
        if is_parent:
            for dept_id in dept_ids:
                current: str | None = str(dept_id)
                while current is not None and current not in result:
                    result.add(current)
                    current = adjacency.get(current)
            return sorted(result)
        children: dict[str | None, list[str]] = {}
        for pk, parent in adjacency.items():
            children.setdefault(parent, []).append(pk)
        stack = [str(dept_id) for dept_id in dept_ids]
        while stack:
            current = stack.pop()
            if current in result:
                continue
            result.add(current)
            stack.extend(children.get(current, []))
        return sorted(result)

    @classmethod
    def recursion_dept_info(
        cls, dept_id: Any, dept_all_list: Any = None, dept_list: Any = None, is_parent: bool = False
    ) -> Any:
        """递归获取部门（含自身）及其全部下级（is_parent=True 时向上级方向）。

        展开在进程内由全量部门邻接表（``DEPT_TREE_CACHE_KEY``）迭代求得：一次缓存读取 +
        O(部门数) 内存遍历，不再按 (部门, 方向) 各缓存一份结果（键数随部门数增长）。
        传入自定义 dept_all_list/dept_list 的调用保持原语义（兼容 / 测试），不走缓存。
        """
        if dept_all_list is None and dept_list is None and not isinstance(dept_id, (list, tuple)):
            return cls._expand_depts([dept_id], is_parent, cls._dept_adjacency())
        return cls._recursion_dept_info(dept_id, dept_all_list, dept_list, is_parent)

    @classmethod
    def _recursion_dept_info(
        cls,
        dept_id: Any,
        dept_all_list: Any,
        dept_list: Any = None,
        is_parent: Any = False,
        visited: set[str] | None = None,
    ) -> Any:
        parent = "parent"
        pk = "pk"
        if is_parent:
            parent, pk = pk, parent
        if not dept_all_list:
            dept_all_list = DeptInfo.objects.values("pk", "parent")
        if dept_list is None:
            dept_list = [dept_id]
        visited = visited or set()
        if str(dept_id) in visited:
            return json.loads(json.dumps(list(set(dept_list)), cls=encoders.JSONEncoder))
        visited.add(str(dept_id))
        for dept in dept_all_list:
            # str 归一比较：规则 value 经 JSON 反序列化得到的是字符串主键，
            # values() 取出的是 UUID 对象（旧实现直接 == 比较，str 入参永远匹配不上，
            # 「部门及下级」规则从未展开过子树）
            dept_parent = dept.get(parent)
            if dept_parent is not None and str(dept_parent) == str(dept_id):
                if dept.get(pk):
                    dept_list.append(dept.get(pk))
                    cls._recursion_dept_info(dept.get(pk), dept_all_list, dept_list, is_parent, visited)
        return json.loads(json.dumps(list(set(dept_list)), cls=encoders.JSONEncoder))

    @classmethod
    def dept_tree_pks(cls, dept_ids: Any, is_parent: Any = False) -> Any:
        """批量展开：结果 = 逐个 ``recursion_dept_info`` 的并集（含输入自身，字符串主键）。

        与单条路径共用同一份邻接表缓存：未命中时一次查询建邻接表，命中后纯内存展开，
        不再为每组输入各缓存一份结果（每份都是全表查询 + 独立缓存键）。
        """
        wanted = sorted({str(item) for item in dept_ids or [] if item is not None})
        if not wanted:
            return []
        return cls._expand_depts(wanted, is_parent, cls._dept_adjacency())

    @classmethod
    def invalid_dept_tree_cache(cls) -> None:
        """部门树缓存失效（DeptInfo 增删改时调用）：单键删除，提交后再删一次。

        事务中的删除发生在提交之前：提交前并发重建会把未提交的旧部门结构按同一键写回，
        第二次删除收口该窗口（见 ``common.core.cache_version.run_after_commit``）。
        """

        def _drop() -> None:
            try:
                cache.delete(cls.DEPT_TREE_CACHE_KEY)
            except Exception:  # noqa: BLE001 缓存故障：TTL 自愈，不阻断部门保存
                logger.warning("invalidate dept tree cache failed", exc_info=True)

        _drop()
        run_after_commit(_drop)

    rules = models.ManyToManyField("system.DataPermission", verbose_name=_("Data permission"), blank=True)

    class Meta:
        verbose_name = _("Department")
        verbose_name_plural = verbose_name
        ordering = (
            "-rank",
            "-created_time",
        )

    def __str__(self) -> str:
        return f"{self.name}({self.pk})"


class DeptManagerAssignment(DbUuidModel):
    """部门管理员任命记录（``DeptInfo.managers`` 的 through 模型）。

    记录「谁任命的、什么时候」供审计；任命与解任统一走部门 ViewSet 的
    ``assign-managers`` 端点（同时维护预置角色成员与用户级数据权限规则），
    不直接经序列化器写入。
    """

    dept = models.ForeignKey(
        "identity.DeptInfo",
        on_delete=models.CASCADE,
        related_name="manager_assignments",
        verbose_name=_("Department"),
    )
    user = models.ForeignKey(
        "identity.UserInfo",
        on_delete=models.CASCADE,
        related_name="manager_assignments",
        verbose_name=_("Manager"),
    )
    created_by = models.ForeignKey(
        "identity.UserInfo",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("Assigned by"),
    )
    created_time = models.DateTimeField(auto_now_add=True, verbose_name=_("Created time"))

    class Meta:
        unique_together = ("dept", "user")
        ordering = ("-created_time",)
        verbose_name = _("Department manager assignment")
        verbose_name_plural = verbose_name

    def __str__(self) -> str:
        return f"{self.dept_id}:{self.user_id}"
