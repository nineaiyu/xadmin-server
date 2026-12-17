#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件控制面与数据存储模型.

- :class:`RuntimePluginState`：每个运行时插件一行，记录启用意图与代次；
  停用时不删除行（置 ``enabled=False``），保留行以便审计与代次追踪。
- :class:`RuntimePluginControl`：单例行（``pk=1``），保存全局代次与单写者租约；
  租约只在获取 / 释放的短事务内加行锁，不在安装 / 迁移全程持有数据库事务。
- :class:`RuntimePluginRecord`：runtime 插件 JSON 记录（按包 / 集合 / 键唯一），
  为无需 Django 迁移的 runtime 插件提供持久化数据与声明式种子存储。
"""

from __future__ import annotations

from django.db import models


class RuntimePluginState(models.Model):
    """运行时插件启用意图（按 ``package_id`` 唯一，代次随控制面写入递增）。"""

    package_id = models.CharField(max_length=128, unique=True, verbose_name="Package ID")
    enabled = models.BooleanField(default=False, verbose_name="Enabled")
    generation = models.BigIntegerField(default=0, verbose_name="Generation")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Updated at")

    class Meta:
        db_table = "devtools_runtime_plugin_state"
        ordering = ["package_id"]
        verbose_name = "Runtime plugin state"
        verbose_name_plural = "Runtime plugin states"

    def __str__(self) -> str:
        return f"{self.package_id} ({'enabled' if self.enabled else 'disabled'})"


class RuntimePluginControl(models.Model):
    """运行时插件控制面单例行（``pk=1``）：全局代次与单写者租约。"""

    generation = models.BigIntegerField(default=0, verbose_name="Generation")
    state_imported = models.BooleanField(default=False, verbose_name="State imported")
    leader_id = models.CharField(max_length=128, blank=True, default="", verbose_name="Leader ID")
    lease_expires_at = models.DateTimeField(null=True, blank=True, verbose_name="Lease expires at")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Updated at")

    class Meta:
        db_table = "devtools_runtime_plugin_control"
        verbose_name = "Runtime plugin control"
        verbose_name_plural = "Runtime plugin control"

    def __str__(self) -> str:
        return f"control(generation={self.generation}, leader={self.leader_id or '-'})"


class RuntimePluginRecord(models.Model):
    """runtime 插件 JSON 记录（按 ``package_id`` / ``collection`` / ``record_key`` 唯一）。"""

    package_id = models.CharField(max_length=128, db_index=True, verbose_name="Package ID")
    collection = models.CharField(max_length=128, verbose_name="Collection")
    record_key = models.CharField(max_length=255, verbose_name="Record key")
    data = models.JSONField(default=dict, verbose_name="Data")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Created at")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Updated at")

    class Meta:
        db_table = "devtools_runtime_plugin_record"
        ordering = ["package_id", "collection", "record_key"]
        constraints = [
            models.UniqueConstraint(
                fields=["package_id", "collection", "record_key"],
                name="uniq_devtools_runtime_plugin_record",
            )
        ]
        verbose_name = "Runtime plugin record"
        verbose_name_plural = "Runtime plugin records"

    def __str__(self) -> str:
        return f"{self.package_id}/{self.collection}/{self.record_key}"
