#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""知识库块级分词缓存：检索加速（不改变检索结果）。

背景：词频检索原先每次问答都对全库块重新分词（O(块数 × 块长) 的 CPU 热点，
实测 535 块 / 平均 30ms）。本模块缓存每块的「去重 token 集合 + 未去重
token 总数 + 标题 token 集合」，以 ``content_hash + title`` 为签名增量维护
（新增 / 修改 / 删除块自动重建），检索侧只做集合查找。

约束：
- 结果一致性：命中判定与长度归一使用与历史实现相同的分词口径（``_tokenize``：
  CJK 二元组 + ASCII 词）；条目顺序按 (source_path, chunk_index)（与模型
  Meta.ordering 一致），同分块的相对顺序不变；
- 内存：token 经 ``sys.intern`` 去重（不同块的相同词元共享同一字符串对象）；
  块数超过 ``MAX_INDEXED_CHUNKS`` 时返回 None，调用方退回逐块分词（不缓存）。
"""

import re
import sys
import threading
from collections.abc import Mapping
from typing import Any, NamedTuple

from common.utils import get_logger

logger = get_logger(__name__)

# 缓存容量上限：超过即停用缓存（退回逐块分词），避免异常规模下内存失控
MAX_INDEXED_CHUNKS = 20000
# 变更块批量回填分片大小（避免超长 IN 查询）
LOAD_BATCH_SIZE = 200

_LOCK = threading.Lock()
_INDEX: dict[str, Any] = {}
_OVERFLOW_WARNED = False


class ChunkTokens(NamedTuple):
    """单块分词结果（token 集合为 interned 字符串，可安全跨线程共享）。"""

    signature: str
    total_tokens: int  # 未去重 token 总数（评分长度归一）
    tokens: frozenset[str]  # 去重 token 集合（命中判定）
    title_tokens: frozenset[str]


def _tokenize(text: str) -> list[Any]:
    """CJK 二元组 + ASCII 词。"""
    tokens = []
    for word in re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+", text.lower()):
        if re.fullmatch(r"[a-z0-9_]+", word):
            tokens.append(word)
        else:
            tokens.extend(word[i : i + 2] for i in range(len(word) - 1))
    return tokens


def _intern(tokens: Any) -> frozenset[str]:
    return frozenset(sys.intern(token) for token in tokens)


def _build_entry(signature: str, content: str, title: str) -> ChunkTokens:
    tokens = _tokenize(content or "")
    return ChunkTokens(
        signature=signature,
        total_tokens=len(tokens),
        tokens=_intern(tokens),
        title_tokens=_intern(_tokenize(title or "")),
    )


def _load_meta_rows() -> Any:
    from ai.models.ai import AiKnowledgeChunk

    return list(
        AiKnowledgeChunk.objects.order_by("source_path", "chunk_index").values_list("pk", "content_hash", "title")
    )


#: 陈旧键占位条目：迭代与取值之间被并发重建弹出 ``_INDEX`` 的 pk 返回它，
#: 检索侧按 ``total_tokens`` 为 0 跳过（等价于「该块本轮不参与评分」）
STALE_ENTRY = ChunkTokens(signature="", total_tokens=0, tokens=frozenset(), title_tokens=frozenset())


class _OrderedIndexView(Mapping[Any, ChunkTokens]):
    """只读映射：按元数据行顺序迭代 ``_INDEX``，不复制 2 万条 dict（检索每次调用）。"""

    def __init__(self, rows: Any, index: dict[Any, ChunkTokens]) -> None:
        self._rows = rows
        self._index = index

    def __getitem__(self, pk: Any) -> ChunkTokens:
        # 迭代（__iter__ 判存在）与取值之间可能被并发重建弹出该 pk：返回占位条目而不是
        # 抛 KeyError，否则竞态会让检索接口整体 500（检索侧跳过空条目）
        return self._index.get(pk, STALE_ENTRY)

    def __iter__(self) -> Any:
        for pk, _content_hash, _title in self._rows:
            if pk in self._index:
                yield pk

    def __len__(self) -> int:
        return sum(1 for _pk, _hash, _title in self._rows if _pk in self._index)


def chunk_token_index() -> Any:
    """块 pk → ChunkTokens（增量刷新后返回只读视图）；超容量停用缓存时返回 None。

    每次调用做一次轻量签名比对（pk + content_hash + title，按模型 ordering），
    仅变化块回读全文重新分词；块删除自动清理。

    元数据行经 ``index_meta`` 短 TTL 缓存（同 scope 的签名比对在窗口内复用），
    块写入路径会显式清缓存（见 ``invalidate_chunk_index``）。
    """
    from ai.models.ai import AiKnowledgeChunk
    from ai.services.knowledge.index_meta import SCOPE_CHUNK_META, cached_meta_rows

    global _OVERFLOW_WARNED

    rows = cached_meta_rows(SCOPE_CHUNK_META, _load_meta_rows)
    if len(rows) > MAX_INDEXED_CHUNKS:
        if not _OVERFLOW_WARNED:
            logger.warning(
                "knowledge chunk index disabled: %s chunks exceed capacity %s", len(rows), MAX_INDEXED_CHUNKS
            )
            _OVERFLOW_WARNED = True
        return None

    with _LOCK:
        signatures = {pk: f"{content_hash}:{title or ''}" for pk, content_hash, title in rows}
        changed = [
            pk
            for pk, signature in signatures.items()
            if (entry := _INDEX.get(pk)) is None or entry.signature != signature
        ]
        for pk in [pk for pk in _INDEX if pk not in signatures]:
            _INDEX.pop(pk, None)
        for start in range(0, len(changed), LOAD_BATCH_SIZE):
            batch = changed[start : start + LOAD_BATCH_SIZE]
            for pk, content, title in AiKnowledgeChunk.objects.filter(pk__in=batch).values_list(
                "pk", "content", "title"
            ):
                _INDEX[pk] = _build_entry(signatures[pk], content, title)
        # 只读视图按模型 ordering 迭代：检索侧遍历顺序 = 历史实现的 DB 顺序，
        # 且不再为每次检索复制整份 dict（2 万块上限下约数 MB 临时对象）
        return _OrderedIndexView(rows, _INDEX)


def invalidate_chunk_index() -> None:
    """清空缓存（写入路径可选调用；签名比对本身能发现变化，此入口供测试/运维）。

    同时清本进程的元数据签名缓存：块集合变化后无需等短 TTL。
    """
    from ai.services.knowledge.index_meta import SCOPE_CHUNK_META, invalidate_index_meta

    with _LOCK:
        _INDEX.clear()
    invalidate_index_meta(SCOPE_CHUNK_META)
