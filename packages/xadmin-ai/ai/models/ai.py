#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 助手知识库：文档登记 + 分块入库。不触生产数据。

两类来源：
- repo：仓库 docs/**/*.md + 根 README/CONTRIBUTING，由 sync_ai_knowledge 命令扫描维护；
- upload：管理端「知识库」页上传/编辑的文档，存全文于 DB（不落文件系统）。

检索面仍是 AiKnowledgeChunk（source_path 关联文档路径，upload 前缀 upload/ 区分来源）；
文档停用/删除即移除其分块（检索索引 = 有块的文档集合），无需改检索链路。
"""

import hashlib
from typing import Any

from django.core.serializers.json import DjangoJSONEncoder
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from pgvector.django import VectorField

from common.base.crypto import signer
from common.core.models import DbAuditModel, DbUuidModel

# 上传文档的存储路径前缀（与仓库文档路径隔离，同步清理时不越界）
UPLOAD_PATH_PREFIX = "upload/"


def upload_document_path(name: str, creator_pk: Any = None) -> str:
    """上传文档的稳定存储路径：同一名称重复上传落到同一 path（覆盖更新语义）。

    带 ``creator_pk`` 时路径按上传者命名空间隔离（``upload/{pk}/{name}.md``）——
    不同用户同名文档并存互不覆盖（同名覆盖仅限本人文档）；不传 creator_pk
    为 legacy 全局路径（``upload/{name}.md``，无归属上下文调用方的兼容口径）。
    """
    if creator_pk is not None:
        return f"{UPLOAD_PATH_PREFIX}{creator_pk}/{name}.md"
    return f"{UPLOAD_PATH_PREFIX}{name}.md"


class AiKnowledgeDocument(DbAuditModel, DbUuidModel):
    """知识库文档：管理端上传 + 仓库同步统一登记，内容存 DB 供预览。"""

    class SourceType(models.TextChoices):
        REPO = "repo", _("Repository docs")
        UPLOAD = "upload", _("Uploaded document")

    class IngestStatus(models.TextChoices):
        PENDING = "PENDING", _("Pending")
        PROCESSING = "PROCESSING", _("Processing")
        SUCCESS = "SUCCESS", _("Succeeded")
        FAILED = "FAILED", _("Failed")

    source_type = models.CharField(
        _("Source type"), max_length=16, choices=SourceType.choices, default=SourceType.REPO, db_index=True
    )
    path = models.CharField(_("Storage path"), max_length=255, unique=True)
    title = models.CharField(_("Title"), max_length=255, blank=True, default="")
    # 管理端自定义分组（自由文本，空 = 未分类）：列表筛选与识别用，不参与检索
    category = models.CharField(_("Category"), max_length=64, blank=True, default="", db_index=True)
    content = models.TextField(_("Content"), blank=True, default="")
    content_hash = models.CharField(_("Content hash"), max_length=64, blank=True, default="")
    chunk_count = models.IntegerField(_("Chunk count"), default=0)
    is_active = models.BooleanField(_("Active"), default=True, db_index=True)
    synced_at = models.DateTimeField(_("Synced at"), auto_now=True)
    # 上传文档的分块摄取状态（异步任务）；存量/仓库文档默认 SUCCESS。
    ingest_status = models.CharField(
        _("Ingest status"), max_length=16, choices=IngestStatus.choices, default=IngestStatus.SUCCESS, db_index=True
    )
    ingest_error = models.CharField(_("Ingest error"), max_length=500, blank=True, default="")

    class Meta:
        verbose_name = _("AI knowledge document")
        verbose_name_plural = _("AI knowledge documents")
        ordering = ("-synced_at",)

    def __str__(self) -> str:
        typed_value: str = self.path
        return typed_value

    @property
    def is_upload(self) -> bool:
        typed_value: bool = self.source_type == self.SourceType.UPLOAD
        return typed_value

    @staticmethod
    def hash_content(content: str) -> str:
        return hashlib.sha256((content or "").encode("utf-8")).hexdigest()


class AiKnowledgeChunk(DbAuditModel, DbUuidModel):
    """文档知识块：按 ## 边界切分（长块滑动窗口），检索的最小单元。

    可选向量列（embedding*）：配置 ``purpose=embedding`` 的激活档案后由管理端显式
    构建（页面按钮 / ``build_ai_embeddings`` 命令），供混合检索的向量通道使用；
    未构建 = 词频检索零变化。``embedding_hash`` 记录向量化时的正文 hash（与
    ``content_hash`` 不一致即判定陈旧，检索时跳过该块、由词频通道兜底）。
    """

    source_path = models.CharField(_("Source path"), max_length=255, db_index=True)
    title = models.CharField(_("Title"), max_length=255, blank=True, default="")
    chunk_index = models.IntegerField(_("Chunk index"), default=0)
    content = models.TextField(_("Content"))
    content_hash = models.CharField(_("Content hash"), max_length=64)
    # pgvector 向量列：检索走 SQL 余弦（embedding_vector <=> query），维度不固定
    # （embedding 模型可换档），列保持无维度 `vector`；维度稳定后由 ensure_vector_index
    # （ai_vector_ddl.py）定型列并建 HNSW 索引，运行期 DDL 不进迁移状态
    embedding_vector = VectorField(_("Embedding vector"), null=True, blank=True, editable=False)
    embedding_model = models.CharField(_("Embedding model"), max_length=128, blank=True, default="")
    embedding_hash = models.CharField(_("Embedding source hash"), max_length=64, blank=True, default="")
    embedding_dim = models.IntegerField(_("Embedding dimension"), default=0)
    synced_at = models.DateTimeField(_("Synced at"), auto_now=True)

    class Meta:
        verbose_name = _("AI knowledge chunk")
        verbose_name_plural = _("AI knowledge chunks")
        ordering = ("source_path", "chunk_index")
        constraints = [models.UniqueConstraint(fields=["source_path", "chunk_index"], name="uniq_ai_chunk_path_index")]

    def __str__(self) -> str:
        return f"{self.source_path}#{self.chunk_index}"


class AiProfile(DbAuditModel, DbUuidModel):
    """AI 配置档案：多套凭据 + 采样/行为参数，每种用途至多一个激活。

    激活档案供对应用途的 AI 链路使用（``purpose`` 分流：``chat`` 供问答/聊天，
    ``structured`` 供 NL 查数/动作草稿等结构化链路）；未配 ``structured`` 激活档案
    时结构化链路回落 ``chat`` 激活档案（单档案场景零变化）；
    未激活任何档案时回落 Setting 体系（category=ai）的历史配置。
    api_key 值级加密落库（signer），回显只给 api_key_set 布尔。
    ``capabilities`` 为能力探测结果，可人工修正覆盖。
    """

    class Purpose(models.TextChoices):
        CHAT = "chat", _("Chat / Q&A")
        STRUCTURED = "structured", _("Structured output")
        EMBEDDING = "embedding", _("Text embedding")

    name = models.CharField(_("Profile name"), max_length=64, unique=True)
    base_url = models.CharField(_("Base URL"), max_length=256)
    api_key = models.TextField(_("API Key"), blank=True, default="")
    model = models.CharField(_("Model"), max_length=128)
    temperature = models.FloatField(_("Temperature"), null=True, blank=True)
    max_tokens = models.IntegerField(_("Max tokens"), null=True, blank=True)
    top_p = models.FloatField(_("Top P"), null=True, blank=True)
    frequency_penalty = models.FloatField(_("Frequency penalty"), null=True, blank=True)
    presence_penalty = models.FloatField(_("Presence penalty"), null=True, blank=True)
    stop = models.CharField(_("Stop sequences"), max_length=255, blank=True, default="")
    seed = models.IntegerField(_("Seed"), null=True, blank=True)
    timeout = models.IntegerField(_("Timeout (seconds)"), default=60)
    max_retries = models.IntegerField(_("Max retries"), default=0)
    context_limit = models.IntegerField(_("Context messages"), default=20)
    persona = models.TextField(_("Persona"), blank=True, default="")
    purpose = models.CharField(
        _("Purpose"), max_length=16, choices=Purpose.choices, default=Purpose.CHAT, db_index=True
    )
    # 能力探测结果：{json/tool_calls/reasoning/vision: {ok, detail, at}} + model/probed_at
    capabilities = models.JSONField(_("Capabilities"), default=dict, blank=True)
    probed_at = models.DateTimeField(_("Probed at"), null=True, blank=True)
    is_active = models.BooleanField(_("Is active"), default=False, db_index=True)
    remark = models.CharField(_("Remark"), max_length=255, blank=True, default="")

    class Meta:
        verbose_name = _("AI profile")
        verbose_name_plural = _("AI profiles")
        ordering = ("-is_active", "name")
        constraints = [
            # 每种用途至多一个激活档案（chat / structured 可各配一个，单档案场景零变化）
            models.UniqueConstraint(
                fields=["purpose", "is_active"], condition=Q(is_active=True), name="uniq_ai_profile_purpose_active"
            )
        ]

    def __str__(self) -> str:
        typed_value: str = self.name
        return typed_value

    @property
    def api_key_plain(self) -> str:
        """解密后的 API Key（容错：解密失败按未配置处理，不炸调用链）。"""
        if not self.api_key:
            return ""
        try:
            typed_value: str = signer.decrypt(self.api_key)
            return typed_value
        except Exception:  # noqa: BLE001 密文损坏 / 密钥轮换按未配置处理，不阻断 AI 调用链
            return ""

    @api_key_plain.setter
    def api_key_plain(self, value: str) -> None:
        value = (value or "").strip()
        self.api_key = signer.encrypt(value.encode("utf-8")).decode("utf-8") if value else ""

    @property
    def stop_list(self) -> list[Any]:
        return [item.strip() for item in (self.stop or "").split(",") if item.strip()]

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url and self.api_key_plain and self.model)


class AiUsageRecord(DbAuditModel, DbUuidModel):
    """AI 调用用量账本：逐次记录 token / 耗时 / 成败，供用量端点与配额判定。

    写入口收敛（``ai/services/assistant/ai_usage.py`` 的 ``tracked_chat`` / ``tracked_chat_stream``），
    不在各链路散落；保留期随 ``MONITOR_RETENTION_DAYS`` 由周期任务清理。
    ``feature`` 区分链路（文档问答 / 聊天室 / NL 查数 / 动作草稿），用于成本归因。
    """

    class Feature(models.TextChoices):
        DOCS = "docs", _("Document Q&A")
        CHAT = "chat", _("Chat")
        NL = "nl", _("NL query")
        ACTION = "action", _("Action execution")
        EMBEDDING = "embedding", _("Knowledge embedding")
        DAILY = "daily", _("AI daily report")
        CODEGEN = "codegen", _("Codegen field draft")

    class Track(models.TextChoices):
        """草稿链路轨道（双轨对照）：原生 function calling / prompt-JSON。"""

        PROMPT = "prompt", _("Prompt JSON")
        NATIVE = "native", _("Native tools")

    feature = models.CharField(_("Feature"), max_length=16, choices=Feature.choices, db_index=True)
    # 双轨对照：仅动作草稿链路写轨道标记（其余链路留空），供成功率对比复核
    track = models.CharField(_("Track"), max_length=16, blank=True, default="")
    profile_name = models.CharField(_("Profile"), max_length=64, blank=True, default="")
    model = models.CharField(_("Model"), max_length=128, blank=True, default="")
    tokens_in = models.IntegerField(_("Tokens in"), default=0)
    tokens_out = models.IntegerField(_("Tokens out"), default=0)
    tokens_total = models.IntegerField(_("Tokens total"), default=0)
    duration_ms = models.IntegerField(_("Duration (ms)"), default=0)
    ok = models.BooleanField(_("Success"), default=True, db_index=True)
    detail = models.CharField(_("Detail"), max_length=255, blank=True, default="")

    class Meta:
        verbose_name = _("AI usage record")
        verbose_name_plural = _("AI usage records")
        ordering = ("-created_time",)
        indexes = [
            models.Index(fields=["creator", "-created_time"], name="ai_usage_user_time_idx"),
            models.Index(fields=["feature", "-created_time"], name="ai_usage_feat_time_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.feature}#{self.pk}({self.tokens_total})"


class AiConversation(DbAuditModel, DbUuidModel):
    """AI 助手会话：同一用户同一入口下的独立话题（多会话管理的最小单元）。

    - 入口（feature）归属：docs / nl / action，三入口各自独立的会话列表；
    - ``title`` 首条提问自动截取，可重命名；空标题显示为「新对话」；
    - 消息经 ``AiChatMessage.conversation`` 挂载；追问上下文按会话隔离
      （``conversation_history`` 只带本会话最近消息）。
    """

    class Feature(models.TextChoices):
        DOCS = "docs", _("Document Q&A")
        NL = "nl", _("NL query")
        ACTION = "action", _("Action execution")

    feature = models.CharField(_("Feature"), max_length=16, choices=Feature.choices, db_index=True)
    title = models.CharField(_("Title"), max_length=120, blank=True, default="")

    class Meta:
        verbose_name = _("AI conversation")
        verbose_name_plural = _("AI conversations")
        ordering = ("-updated_time",)
        indexes = [models.Index(fields=["creator", "feature", "-updated_time"], name="ai_conv_user_feat_idx")]

    def __str__(self) -> str:
        return f"{self.feature}#{self.pk}({self.title or '-'})"


class AiChatMessage(DbAuditModel):
    """AI 助手对话消息（助手页三入口的持久化消息流）。

    按 ``(creator, feature, conversation)`` 组织：同一会话内连续消息流；
    自增主键即游标（``before_id`` 倒序翻页）。``conversation`` 为空的历史
    消息（多会话上线前的存量）在数据迁移中归入自动创建的「历史对话」。
    与聊天室 ChatMessage 的差异：无未读语义，仅承载助手页的问答、
    NL 查询与动作执行记录（操作本身另有 OperationLog 审计）。
    """

    class Feature(models.TextChoices):
        DOCS = "docs", _("Document Q&A")
        NL = "nl", _("NL query")
        ACTION = "action", _("Action execution")

    class Role(models.TextChoices):
        USER = "user", _("User")
        ASSISTANT = "assistant", _("Assistant")
        SYSTEM = "system", _("System")

    class Feedback(models.TextChoices):
        UP = "up", _("Helpful")
        DOWN = "down", _("Not helpful")

    conversation = models.ForeignKey(
        "ai.AiConversation",
        verbose_name=_("Conversation"),
        on_delete=models.CASCADE,
        related_name="messages",
        null=True,
        blank=True,
        db_index=True,
    )
    feature = models.CharField(_("Feature"), max_length=16, choices=Feature.choices, db_index=True)
    role = models.CharField(_("Role"), max_length=16, choices=Role.choices)
    content = models.TextField(_("Content"), blank=True, default="")
    reasoning = models.TextField(_("Reasoning"), blank=True, default="")
    # 答案反馈（仅 assistant 消息有意义）：空 = 未评价
    feedback = models.CharField(_("Feedback"), max_length=8, choices=Feedback.choices, blank=True, default="")
    # 结构化附加信息：引用来源 / NL 查询与结果 / 动作草稿与执行结果 / 错误标记
    # encoder：NL 结果行可能含 UUID/Decimal/datetime（查询 values 原样），
    # DjangoJSONEncoder 覆盖这些类型，避免落库序列化失败
    extra = models.JSONField(_("Extra"), default=dict, blank=True, encoder=DjangoJSONEncoder)

    class Meta:
        verbose_name = _("AI chat message")
        verbose_name_plural = _("AI chat messages")
        ordering = ("-id",)
        indexes = [models.Index(fields=["creator", "feature", "-id"], name="ai_chat_msg_user_feat_idx")]

    def __str__(self) -> str:
        return f"{self.feature}#{self.pk}({self.role})"
