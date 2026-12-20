#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件控制面与数据存储模型.

- :class:`RuntimePluginState`：每个运行时插件一行，记录启用意图与代次；
  停用时不删除行（置 ``enabled=False``），保留行以便审计与代次追踪。
- :class:`RuntimePluginControl`：单例行（``pk=1``），保存全局代次与单写者租约；
  租约只在获取 / 释放的短事务内加行锁，不在安装 / 迁移全程持有数据库事务。
- :class:`RuntimePluginRecord`：runtime 插件 JSON 记录（按包 / 集合 / 键唯一），
  为无需 Django 迁移的 runtime 插件提供持久化数据与声明式种子存储。
- :class:`PackageInstallation`：托管包的安装记录（版本 / 来源 / 信任等级 / 指纹 /
  启用态与代次），供权限策略与信任解析读取。
- :class:`PackagePermissionGrant`：托管包经宿主显式授予的高风险权限（按包 + 权限唯一）。
- :class:`PackageLifecycleEvent`：包生命周期结构化事件（安装 / 启用 / 禁用 / 授权等）。
- :class:`RuntimeInprocessOptIn`：第三方插件 inprocess 管理员授权物化状态（按 ``package_id`` 唯一）。
- :class:`PackageArtifact`：归档制品内容库（按包与归档 sha256 唯一），供多节点
  共享控制面时自动拉取安装。
- :class:`DomainEventOutbox`：领域事件出箱（跨进程可靠投递、重试退避与死信队列）；
  ``delivered_handlers`` / ``failed_handlers`` 记录每个订阅方的处理进度（按订阅方恰好一次）。
"""

from __future__ import annotations

from django.db import models


class RuntimePluginState(models.Model):
    """运行时插件启用意图（按 ``package_id`` 唯一，代次随控制面写入递增）.

    ``activated_generation`` 只表示已成功完成激活的代次；``activation_claim_*``
    记录进行中的激活申领与租约（owner + 时间），过期后可被其他进程接管。
    """

    package_id = models.CharField(max_length=128, unique=True, verbose_name="Package ID")
    enabled = models.BooleanField(default=False, verbose_name="Enabled")
    generation = models.BigIntegerField(default=0, verbose_name="Generation")
    activated_generation = models.BigIntegerField(default=-1, verbose_name="Activated generation")
    activation_claim_generation = models.BigIntegerField(default=-1, verbose_name="Activation claim generation")
    activation_claim_owner = models.CharField(
        max_length=128, blank=True, default="", verbose_name="Activation claim owner"
    )
    activation_claim_at = models.DateTimeField(null=True, blank=True, verbose_name="Activation claim at")
    permission_generation = models.BigIntegerField(default=0, verbose_name="Permission generation")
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
    permission_generation = models.BigIntegerField(default=0, verbose_name="Permission generation")
    state_imported = models.BooleanField(default=False, verbose_name="State imported")
    leader_id = models.CharField(max_length=128, blank=True, default="", verbose_name="Leader ID")
    lease_token = models.CharField(max_length=64, blank=True, default="", verbose_name="Lease token")
    lease_epoch = models.BigIntegerField(default=0, verbose_name="Lease epoch")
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


class PackageInstallation(models.Model):
    """托管包安装记录（按 ``package_id`` 唯一）：版本 / 来源 / 信任等级 / 指纹 / 启停态。"""

    package_id = models.CharField(max_length=128, unique=True, verbose_name="Package ID")
    version = models.CharField(max_length=64, blank=True, default="", verbose_name="Version")
    source = models.CharField(max_length=64, blank=True, default="", verbose_name="Source")
    mode = models.CharField(max_length=32, default="runtime", verbose_name="Mode")
    path = models.CharField(max_length=512, blank=True, default="", verbose_name="Path")
    trust_level = models.CharField(max_length=16, default="unverified", verbose_name="Trust level")
    signature_algorithm = models.CharField(max_length=32, blank=True, default="", verbose_name="Signature algorithm")
    signer_key_id = models.CharField(max_length=128, null=True, blank=True, default=None, verbose_name="Signer key ID")
    artifact_sha256 = models.CharField(max_length=64, blank=True, default="", verbose_name="Artifact sha256")
    enabled = models.BooleanField(default=False, verbose_name="Enabled")
    generation = models.BigIntegerField(default=0, verbose_name="Generation")
    permission_generation = models.BigIntegerField(default=0, verbose_name="Permission generation")
    frontend_id = models.CharField(max_length=128, blank=True, default="", verbose_name="Frontend ID")
    frontend_version = models.CharField(max_length=64, blank=True, default="", verbose_name="Frontend version")
    extensions_dir = models.CharField(max_length=512, blank=True, default="", verbose_name="Extensions dir")
    requires_restart = models.BooleanField(default=False, verbose_name="Requires restart")
    last_error = models.TextField(blank=True, default="", verbose_name="Last error")
    installed_at = models.DateTimeField(auto_now_add=True, verbose_name="Installed at")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Updated at")

    class Meta:
        db_table = "devtools_package_installation"
        ordering = ["package_id"]
        verbose_name = "Package installation"
        verbose_name_plural = "Package installations"

    def __str__(self) -> str:
        return f"{self.package_id}@{self.version or '-'}"


class PackagePermissionGrant(models.Model):
    """托管包经宿主显式授予的权限（按 ``package_id`` + ``permission`` 唯一）。"""

    package_id = models.CharField(max_length=128, db_index=True, verbose_name="Package ID")
    permission = models.CharField(max_length=64, verbose_name="Permission")
    granted_by = models.CharField(max_length=128, blank=True, default="", verbose_name="Granted by")
    reason = models.TextField(blank=True, default="", verbose_name="Reason")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Created at")

    class Meta:
        db_table = "devtools_package_permission_grant"
        ordering = ["package_id", "permission"]
        constraints = [
            models.UniqueConstraint(
                fields=["package_id", "permission"],
                name="uniq_devtools_package_permission_grant",
            )
        ]
        verbose_name = "Package permission grant"
        verbose_name_plural = "Package permission grants"

    def __str__(self) -> str:
        return f"{self.package_id}:{self.permission}"


class PackageArtifact(models.Model):
    """插件归档制品内容库（按 ``package_id`` + ``artifact_sha256`` 唯一，限制大小由服务层控制）。"""

    package_id = models.CharField(max_length=128, db_index=True, verbose_name="Package ID")
    version = models.CharField(max_length=64, blank=True, default="", verbose_name="Version")
    artifact_sha256 = models.CharField(max_length=64, db_index=True, verbose_name="Artifact sha256")
    size = models.BigIntegerField(default=0, verbose_name="Size")
    content = models.BinaryField(verbose_name="Content")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Created at")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Updated at")

    class Meta:
        db_table = "devtools_package_artifact"
        ordering = ["package_id", "-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["package_id", "artifact_sha256"],
                name="uniq_devtools_package_artifact",
            )
        ]
        verbose_name = "Package artifact"
        verbose_name_plural = "Package artifacts"

    def __str__(self) -> str:
        return f"{self.package_id}@{self.version or '-'}:{self.artifact_sha256[:12]}"


class PackageLifecycleEvent(models.Model):
    """包生命周期结构化事件（安装 / 启用 / 禁用 / 回滚 / 授权 / 撤销等）。"""

    package_id = models.CharField(max_length=128, db_index=True, verbose_name="Package ID")
    action = models.CharField(max_length=64, verbose_name="Action")
    from_state = models.CharField(max_length=32, blank=True, default="", verbose_name="From state")
    to_state = models.CharField(max_length=32, blank=True, default="", verbose_name="To state")
    actor = models.CharField(max_length=128, blank=True, default="", verbose_name="Actor")
    payload = models.JSONField(default=dict, verbose_name="Payload")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="Created at")

    class Meta:
        db_table = "devtools_package_lifecycle_event"
        ordering = ["-created_at", "-id"]
        verbose_name = "Package lifecycle event"
        verbose_name_plural = "Package lifecycle events"

    def __str__(self) -> str:
        return f"{self.package_id}:{self.action}"


class DomainEventOutbox(models.Model):
    """领域事件出箱（跨进程可靠投递、失败重试退避与死信）。"""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PROCESSING = "processing", "Processing"
        DELIVERED = "delivered", "Delivered"
        DEAD = "dead", "Dead"

    event_id = models.CharField(max_length=64, unique=True, db_index=True, verbose_name="Event ID")
    name = models.CharField(max_length=128, db_index=True, verbose_name="Event name")
    version = models.CharField(max_length=32, default="1", verbose_name="Version")
    source = models.CharField(max_length=128, blank=True, default="", verbose_name="Source")
    payload = models.JSONField(null=True, blank=True, verbose_name="Payload")
    #: 已成功处理该事件的订阅方身份（出箱按「(事件, 订阅方) 恰好一次」去重）
    delivered_handlers = models.JSONField(default=list, blank=True, verbose_name="Delivered handlers")
    #: 已尝试且尚未成功、仍需重试的订阅方身份（非空时行不得标记 delivered）
    failed_handlers = models.JSONField(default=list, blank=True, verbose_name="Failed handlers")
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
        verbose_name="Status",
    )
    epoch = models.PositiveIntegerField(default=0, verbose_name="Lease epoch")
    lease_owner = models.CharField(max_length=64, blank=True, default="", verbose_name="Lease owner")
    attempts = models.PositiveIntegerField(default=0, verbose_name="Attempts")
    max_attempts = models.PositiveIntegerField(default=5, verbose_name="Max attempts")
    next_retry_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="Next retry at")
    last_error = models.TextField(blank=True, default="", verbose_name="Last error")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="Created at")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Updated at")
    delivered_at = models.DateTimeField(null=True, blank=True, verbose_name="Delivered at")

    class Meta:
        db_table = "devtools_domain_event_outbox"
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(
                fields=["status", "next_retry_at"],
                name="devtools_outbox_status_retry",
            )
        ]
        verbose_name = "Domain event outbox"
        verbose_name_plural = "Domain event outbox entries"

    def __str__(self) -> str:
        return f"{self.name}:{self.event_id} ({self.status})"


class RuntimeInprocessOptIn(models.Model):
    """第三方插件 inprocess 管理员授权状态（逐包唯一，由授权 / 撤销事件物化）."""

    package_id = models.CharField(max_length=128, unique=True, verbose_name="Package ID")
    enabled = models.BooleanField(default=False, verbose_name="Enabled")
    actor = models.CharField(max_length=128, blank=True, default="", verbose_name="Actor")
    reason = models.TextField(blank=True, default="", verbose_name="Reason")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Updated at")

    class Meta:
        db_table = "devtools_runtime_inprocess_opt_in"
        ordering = ["package_id"]
        verbose_name = "Runtime inprocess opt-in"
        verbose_name_plural = "Runtime inprocess opt-ins"

    def __str__(self) -> str:
        return f"{self.package_id} ({'enabled' if self.enabled else 'disabled'})"
