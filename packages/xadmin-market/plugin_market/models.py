#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件市场数据模型.

- :class:`PluginMarketSource`：插件源（官方内置索引源 / 自定义索引源 / GitHub Releases 源），
  维护刷新缓存（ETag / Last-Modified）与最近刷新结果（``last_refreshed_at`` / ``last_error``）。
- :class:`PluginMarketEntry`：源刷新的目录条目快照（按 ``source`` + ``package_id`` 唯一），
  ``versions`` 保存整段版本元数据，供目录聚合 / 详情 / 更新计算读取。
- :class:`PluginMarketReview`：登录用户对市场插件的评价（每用户每插件一条，可编辑覆盖），
  管理员可隐藏；``status=published`` 默认展示。
"""

from __future__ import annotations

from django.conf import settings
from django.db import models


class PluginMarketSource(models.Model):
    """插件源配置与刷新状态（名称唯一，官方内置源 ``is_system=True`` 不可删改 URL / 类型）。"""

    class SourceType(models.TextChoices):
        INDEX = "index", "静态索引"
        GITHUB = "github", "GitHub Releases"

    name = models.CharField(max_length=128, unique=True, verbose_name="源名称")
    source_type = models.CharField(
        max_length=32,
        choices=SourceType.choices,
        default=SourceType.INDEX,
        verbose_name="源类型",
    )
    url = models.CharField(max_length=512, blank=True, default="", verbose_name="索引 URL")
    config = models.JSONField(default=dict, verbose_name="扩展配置")
    enabled = models.BooleanField(default=True, verbose_name="是否启用")
    allow_private_network = models.BooleanField(default=False, verbose_name="允许私网地址")
    is_system = models.BooleanField(default=False, verbose_name="官方内置源")
    priority = models.IntegerField(default=100, verbose_name="优先级")
    etag = models.CharField(max_length=256, blank=True, default="", verbose_name="ETag")
    last_modified = models.CharField(max_length=256, blank=True, default="", verbose_name="Last-Modified")
    last_refreshed_at = models.DateTimeField(null=True, blank=True, verbose_name="最近刷新时间")
    last_error = models.TextField(blank=True, default="", verbose_name="最近刷新错误")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "plugin_market_source"
        ordering = ["priority", "id"]
        verbose_name = "插件市场源"
        verbose_name_plural = "插件市场源"

    def __str__(self) -> str:
        return f"{self.name} ({self.source_type})"


class PluginMarketEntry(models.Model):
    """插件市场目录条目（按 ``source`` + ``package_id`` 唯一，随源刷新覆盖更新）。"""

    source = models.ForeignKey(
        PluginMarketSource,
        on_delete=models.CASCADE,
        related_name="entries",
        verbose_name="所属源",
    )
    package_id = models.CharField(max_length=128, db_index=True, verbose_name="插件包 ID")
    name = models.CharField(max_length=200, verbose_name="插件名称")
    summary = models.TextField(blank=True, default="", verbose_name="摘要")
    latest_version = models.CharField(max_length=64, db_index=True, verbose_name="最新版本")
    categories = models.JSONField(default=list, verbose_name="分类")
    tags = models.JSONField(default=list, verbose_name="标签")
    author = models.CharField(max_length=128, blank=True, default="", verbose_name="作者")
    license = models.CharField(max_length=64, blank=True, default="", verbose_name="许可")
    icon = models.CharField(max_length=512, blank=True, default="", verbose_name="图标")
    homepage = models.CharField(max_length=512, blank=True, default="", verbose_name="主页")
    repository = models.CharField(max_length=512, blank=True, default="", verbose_name="仓库")
    versions = models.JSONField(default=list, verbose_name="版本列表")
    metadata = models.JSONField(default=dict, verbose_name="扩展元数据")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "plugin_market_entry"
        ordering = ["package_id", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["source", "package_id"],
                name="uniq_plugin_market_entry_source_package",
            )
        ]
        verbose_name = "插件市场条目"
        verbose_name_plural = "插件市场条目"

    def __str__(self) -> str:
        return f"{self.package_id}@{self.latest_version}"


class PluginMarketReview(models.Model):
    """插件市场评价（每用户每插件一条，可编辑覆盖；管理员审核可隐藏）。"""

    class Status(models.TextChoices):
        PUBLISHED = "published", "已发布"
        HIDDEN = "hidden", "已隐藏"
        PENDING = "pending", "待审核"

    package_id = models.CharField(max_length=128, db_index=True, verbose_name="插件包 ID")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="+",
        verbose_name="评价用户",
    )
    rating = models.PositiveSmallIntegerField(verbose_name="评分")
    content = models.TextField(blank=True, default="", verbose_name="评价内容")
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PUBLISHED,
        verbose_name="状态",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "plugin_market_review"
        ordering = ["-updated_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["package_id", "user"],
                name="uniq_plugin_market_review_package_user",
            )
        ]
        indexes = [
            models.Index(
                fields=["package_id", "status"],
                name="pm_review_pkg_status",
            )
        ]
        verbose_name = "插件市场评价"
        verbose_name_plural = "插件市场评价"

    def __str__(self) -> str:
        return f"{self.package_id}:{self.user_id} ({self.rating})"
