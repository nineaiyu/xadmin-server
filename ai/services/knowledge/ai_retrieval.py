#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""知识库检索：词频评分（基线）+ 向量通道 RRF 混合（可选）。

口径与历史实现一致：CJK 二元组 + ASCII 词、命中数（去重词元）+ 标题加成、
``boosted / sqrt(token 总数)`` 打分、阈值过滤、score 降序取 top_k。

加速路径：块级分词缓存（``ai_index.chunk_token_index``）只做集合查找，避免每次
问答全库重新分词；缓存不可用（块数超容量/缓存模块异常）时退回逐块分词全扫，
结果不变（守护测试对比两条路径）。

混合路径：配置了 ``purpose=embedding`` 激活档案且存在新鲜向量时，词频排名与向量
排名经 RRF 融合（``ai_embeddings.hybrid_rank``）；**未配置 = 与历史实现逐行等价**，
向量链路异常同样回退词频结果（问答可用性不被向量可用性绑定）。
"""

from typing import Any

from ai.services.knowledge.ai_index import (
    _tokenize as _tokenize,  # noqa: F401 显式再导出（PEP 484 语义）
)
from ai.services.knowledge.ai_index import (
    chunk_token_index,
)
from common.utils import get_logger

logger = get_logger(__name__)

TOP_K = 5
SCORE_THRESHOLD = 2
MAX_QUESTION_LENGTH = 500

#: 提问性停用词（bigram 粒度，仅用于**查询侧**）：疑问词/请求动词/泛化说明词
#: 与无关知识块凑够命中阈值会让「解释一下什么是 X」这类问题误命中（真模型
#: 冒烟中「解释量子纠缠」命中入职指南即此因）。文档侧索引不过滤——实义词
#: 可能出现在正文，只让查询里的提问词不贡献命中。
QUERY_STOP_TOKENS = frozenset(
    {
        "什么",
        "么是",
        "是什",
        "如何",
        "何是",
        "怎么",
        "怎样",
        "么样",
        "为什",
        "哪些",
        "哪个",
        "是否",
        "可否",
        "能否",
        "请问",
        "问一",
        "一下",
        "解释",
        "介绍",
        "帮我",
        "告诉",
        "我想",
        "想知",
        "知道",
        "一句",
        "句话",
        "用一",
        "简单",
        "说明",
    }
)


def _score_entry(query_tokens: set[Any], total_tokens: int, tokens: Any, title_tokens: Any) -> float:
    """命中数（去重词元）+ 标题加成 → 长度归一分数；未达阈值返回 0。"""
    raw_hits = sum(1 for token in query_tokens if token in tokens)
    title_hit = 1 if query_tokens & title_tokens else 0
    boosted = raw_hits + title_hit
    if boosted < SCORE_THRESHOLD:
        return 0.0
    score: float = boosted / (total_tokens**0.5)
    return score


def _load_chunks(pks: list[Any]) -> dict[str, Any]:
    from ai.models.ai import AiKnowledgeChunk

    return {
        chunk.pk: chunk
        for chunk in AiKnowledgeChunk.objects.filter(pk__in=pks).only(
            "id", "source_path", "title", "content", "chunk_index"
        )
    }


def _format(scored: list[Any], top_k: int) -> list[Any]:
    top = scored[:top_k]
    chunks = _load_chunks([pk for _score, pk in top])
    return [{"chunk": chunks[pk], "score": round(score, 4)} for score, pk in top if pk in chunks]


def retrieve(question: str, top_k: int = TOP_K) -> list[Any]:
    """检索，返回 [{chunk 实例, score}]（score 降序，阈值过滤）。

    词频为基线通道；向量通道可用时走 RRF 混合（score 语义为融合分，消费方只用
    ``chunk`` 与顺序，契约不变）。
    """
    question = (question or "").strip()[:MAX_QUESTION_LENGTH]
    if not question:
        return []
    # 查询侧剔除提问停用词：提问词不应贡献命中（向量通道用原句，不受影响）
    query_tokens = {token for token in _tokenize(question) if token not in QUERY_STOP_TOKENS}
    if not query_tokens:
        return []
    index = chunk_token_index()
    if index is None:
        # 超容量等场景停用缓存：退回逐块分词（与历史实现逐行等价）
        return _retrieve_full_scan(query_tokens, top_k)

    scored = []
    for pk, entry in index.items():
        if not entry.total_tokens:
            continue
        score = _score_entry(query_tokens, entry.total_tokens, entry.tokens, entry.title_tokens)
        if score:
            scored.append((score, pk))
    scored.sort(key=lambda item: item[0], reverse=True)
    fused = _hybrid(scored, question, top_k)
    if fused is not None:
        return _format(fused, top_k)
    return _format(scored, top_k)


def _hybrid(scored: list[Any], question: str, top_k: int) -> Any:
    """向量通道融合（不可用/异常返回 None，调用方走词频原路径）。"""
    from ai.services.knowledge.ai_embeddings import hybrid_rank

    try:
        return hybrid_rank(question, [pk for _score, pk in scored], top_k)
    except Exception as exc:  # noqa: BLE001 混合链路异常一律回退词频（可用性优先）
        logger.warning("ai hybrid retrieval failed, fallback to token ranking: %s", exc)
        return None


#: 兜底扫描候选上限：预筛后仍超过该行数时按模型默认排序截断（有界扫描，日志留痕）
_FALLBACK_SCAN_LIMIT = 5000
#: 预筛参与词元上限：中文长问题可产生数百个二元组，全量 OR 会生成近千个 ILIKE
_FALLBACK_MAX_TOKENS = 32


def _retrieve_full_scan(query_tokens: set[Any], top_k: int) -> list[Any]:
    """无缓存兜底：DB 侧 icontains 预筛 + 逐块分词评分（仅在缓存停用时走）。

    预筛条件 = 「任一查询词元出现」的 OR 组合：词元（CJK 二元组 / ASCII 词）恒为原文
    子串，预筛因此是命中集合的**超集**——评分与召回跟历史全表扫描逐行等价，但把
    Python 侧候选从「全库」收敛为「可能相关」，大语料下不再把整表读进内存。
    预筛后仍超 ``_FALLBACK_SCAN_LIMIT`` 时按模型默认排序截断（无界扫描不保留）。
    """
    from django.db.models import Q

    from ai.models.ai import AiKnowledgeChunk

    candidates = AiKnowledgeChunk.objects.all().only("id", "source_path", "title", "content", "chunk_index")
    prefilter = None
    # 词元越长越具体：按长度取前 N 个参与预筛，控制 OR 条件规模（评分仍用全量词元）
    ranked_tokens = sorted((token for token in query_tokens if len(token) >= 2), key=lambda item: (-len(item), item))
    for token in ranked_tokens[:_FALLBACK_MAX_TOKENS]:
        condition = Q(content__icontains=token) | Q(title__icontains=token)
        prefilter = condition if prefilter is None else (prefilter | condition)
    if prefilter is not None:
        candidates = candidates.filter(prefilter)

    chunks = list(candidates[: _FALLBACK_SCAN_LIMIT + 1])
    if len(chunks) > _FALLBACK_SCAN_LIMIT:
        logger.warning(
            "ai retrieval fallback scan truncated at %s chunks (corpus exceeds bound)",
            _FALLBACK_SCAN_LIMIT,
        )
        chunks = chunks[:_FALLBACK_SCAN_LIMIT]

    scored = []
    for chunk in chunks:
        content_tokens = _tokenize(chunk.content)
        if not content_tokens:
            continue
        score = _score_entry(query_tokens, len(content_tokens), set(content_tokens), set(_tokenize(chunk.title)))
        if score:
            scored.append((score, chunk.pk))
    scored.sort(key=lambda item: item[0], reverse=True)
    return _format(scored, top_k)
