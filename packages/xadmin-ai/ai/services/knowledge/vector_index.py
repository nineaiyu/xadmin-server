#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""知识库向量索引生命周期（自 ``ai_embeddings`` 拆出）：可用性探针、查询向量短缓存与 SQL 余弦排名。

- **可用性**：存在 ``purpose=embedding`` 的激活档案 + 已向量化总量未超容量 + 新鲜条数
  达到最小可用条数，三者同时成立才算可用（``vector_index``）；
- **检索本体**：``embedding_vector <=> query`` 升序（``CosineDistance``），新鲜度
  （``embedding_hash == content_hash``）、模型一致性、维度一致性都在 SQL WHERE 内收敛；
- **缓存**：查询向量短缓存（评测集连跑 / 重复提问省一次远端调用）+ ``index_meta``
  元数据行 TTL 缓存（可用性判定不再每次全表拉元数据），二者由
  ``invalidate_vector_index`` 一并失效。

构建（``build_embeddings``）与混合融合入口仍在 ``ai_embeddings``，本模块只负责
索引侧的读取与失效。
"""

import threading
from typing import Any

from django.db.models import F

from common.utils import get_logger

logger = get_logger(__name__)

#: 向量通道容量上限：超过即停用向量通道（与分词索引同口径，避免异常规模拖垮查询）
MAX_INDEXED_VECTORS = 20000
#: 查询向量短缓存条数（评测集连跑 / 重复提问省一次远端调用）
QUERY_CACHE_SIZE = 128
#: 向量通道的最小可用条数（低于该值向量排名噪声大，直接走词频）
MIN_INDEXED_VECTORS = 5

_LOCK = threading.Lock()
_QUERY_CACHE: dict[tuple[Any, str], Any] = {}
_OVERFLOW_WARNED = False


# ------------------------------------------------------------------ 可用性判定


def _load_meta_rows() -> Any:
    from ai.models.ai import AiKnowledgeChunk

    return list(
        AiKnowledgeChunk.objects.exclude(embedding_vector__isnull=True)
        .order_by("source_path", "chunk_index")
        .values_list("pk", "content_hash", "embedding_hash", "embedding_model", "embedding_dim")
    )


def vector_index() -> Any:
    """新鲜向量可用性探针：``{pk: dim}``（键序稳定）；不可用时返回 None。

    可用性判据与内存索引时代一致（迁移前的口径原样保留）：
    存在 embedding 档案 + 已向量化总量未超容量 + 新鲜条数达到最小可用条数。
    新鲜 = ``embedding_hash == content_hash`` 且模型与当前档案一致（陈旧向量
    不参与向量通道，避免用旧正文的语义召回当前问题）。

    返回值只作为「向量通道是否可用 + 候选集合规模」的判定面（检索本体走 SQL，
    不再经该 dict 逐块算余弦）；元数据行经 ``index_meta`` 短 TTL 缓存。
    """
    from ai.services.assistant.ai_config import embedding_credentials
    from ai.services.knowledge.index_meta import SCOPE_VECTOR_META, cached_meta_rows

    global _OVERFLOW_WARNED

    credentials = embedding_credentials()
    if credentials is None:
        return None
    model = str(credentials.get("model") or "")
    rows = cached_meta_rows(SCOPE_VECTOR_META, _load_meta_rows)
    if len(rows) > MAX_INDEXED_VECTORS:
        if not _OVERFLOW_WARNED:
            logger.warning(
                "knowledge vector channel disabled: %s vectors exceed capacity %s", len(rows), MAX_INDEXED_VECTORS
            )
            _OVERFLOW_WARNED = True
        return None

    usable = {
        pk: int(dim or 0)
        for pk, content_hash, embedding_hash, embedding_model, dim in rows
        if embedding_hash == content_hash and embedding_model == model
    }
    if len(usable) < MIN_INDEXED_VECTORS:
        return None
    return usable


def invalidate_vector_index() -> None:
    """清查询向量缓存与元数据签名缓存（构建完成后调用，本进程立即生效）。

    进程内向量索引已随 pgvector 落地退役（SQL 直查永远读到最新已提交数据，
    无需索引失效）；本函数保留原调用面，只清仍存在的两层短缓存。
    """
    from ai.services.knowledge.index_meta import SCOPE_VECTOR_META, invalidate_index_meta

    with _LOCK:
        _QUERY_CACHE.clear()
    invalidate_index_meta(SCOPE_VECTOR_META)


# ------------------------------------------------------------------ 查询向量与排名


def _embed_query(client: Any, question: str) -> Any:
    """查询向量（带条数上限的短缓存；失败返回 None，由调用方回退词频）。"""
    key = (client.model, question)
    with _LOCK:
        cached = _QUERY_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        vectors = client.embed([question])
    except Exception as exc:  # noqa: BLE001 向量链路任一异常都回退词频（可用性优先）
        logger.warning("ai embedding query failed: %s", exc)
        return None
    if not vectors or not vectors[0]:
        return None
    vector = vectors[0]
    with _LOCK:
        if len(_QUERY_CACHE) >= QUERY_CACHE_SIZE:
            _QUERY_CACHE.clear()
        _QUERY_CACHE[key] = vector
    return vector


def _rank_vectors(*, model: str, query_vector: list[Any], top_k: int) -> list[Any]:
    """SQL 余弦排名本体（独立成函数便于测试注入）。"""
    from pgvector.django import CosineDistance

    from ai.models.ai import AiKnowledgeChunk

    qs = (
        AiKnowledgeChunk.objects.exclude(embedding_vector__isnull=True)
        .filter(embedding_hash=F("content_hash"), embedding_model=model, embedding_dim=len(query_vector))
        .annotate(distance=CosineDistance("embedding_vector", query_vector))
        .order_by("distance", "pk")
    )
    return [pk for pk in qs.values_list("pk", flat=True)[: max(1, top_k)]]
