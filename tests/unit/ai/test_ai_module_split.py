# -*- coding: utf-8 -*-
"""AI 域模块拆分的边界守护：新模块可导入、原模块的公开调用面仍可取到同一实现。

拆分口径（单文件行数门禁驱动，行为不变）：

- ``ai.services.mcp.schema``：工具 ``inputSchema`` 白名单化与尺寸降级；
- ``ai.services.knowledge.vector_index``：向量索引可用性、查询向量短缓存与 SQL 余弦排名；
- ``ai.services.assistant.usage_summary``：用量统计聚合与延迟分位数。

守护三件事：①新模块导得到；②原模块仍能导入同名的公开入口（再导出，实现同一对象）；
③实现只在新模块定义一处（``__module__`` 指向新模块，避免双实现漂移）。
"""

from ai.services.assistant import ai_usage, usage_summary
from ai.services.knowledge import ai_embeddings, vector_index
from ai.services.mcp import mcp_client, schema

#: 拆分后仍须从原模块导入的公开名字（调用面不变）
MCP_CLIENT_PUBLIC = {
    "MAX_ARGUMENTS_BYTES",
    "MAX_BODY_BYTES",
    "MAX_SCHEMA_BYTES",
    "MAX_SCHEMA_DEPTH",
    "MAX_SCHEMA_DESCRIPTION",
    "MAX_SCHEMA_ENUM",
    "MAX_SCHEMA_PROPERTIES",
    "MAX_SSE_LINES",
    "MAX_TOOLS",
    "MAX_TOOL_PAGES",
    "MCP_PROTOCOL_VERSION",
    "RESULT_TEXT_LIMIT",
    "SCHEMA_KEEP_KEYS",
    "McpClient",
    "McpClientError",
    "audit_mcp_call",
    "bound_input_schema",
    "client_for",
    "daily_quota_error",
    "outbound_allowed_hosts",
    "summarize_tool_result",
    "tools_with_callable",
    "validate_server_url",
}

EMBEDDINGS_PUBLIC = {
    "EMBED_BATCH_SIZE",
    "MAX_INDEXED_VECTORS",
    "MIN_INDEXED_VECTORS",
    "QUERY_CACHE_SIZE",
    "RRF_K",
    "TOKEN_WEIGHT",
    "VECTOR_CANDIDATES",
    "VECTOR_WEIGHT",
    "build_embeddings",
    "cosine_similarity",
    "hybrid_rank",
    "invalidate_vector_index",
    "rrf_fuse",
    "schedule_auto_rebuild",
    "search_vectors",
    "vector_index",
    "vector_stats",
}

AI_USAGE_PUBLIC = {
    "P95_MIN_SAMPLES",
    "STREAM_SLOT_KEY",
    "STREAM_SLOT_TTL",
    "USAGE_CACHE_TTL",
    "USAGE_MAX_DAYS",
    "acquire_stream_slot",
    "auto_clean_ai_usage",
    "extract_tokens",
    "invalidate_usage_cache",
    "quota_error",
    "quota_limits",
    "record_usage",
    "refresh_stream_slot",
    "release_stream_slot",
    "stream_slot",
    "stream_slots_in_use",
    "today_usage",
    "tracked_chat",
    "tracked_chat_stream",
    "tracked_chat_tools",
    "usage_summary",
    "usage_tokens_since",
}


def test_moved_modules_are_importable():
    """三个新模块的模块对象就位（导入即证明无循环依赖）。"""
    assert schema.__name__ == "ai.services.mcp.schema"
    assert vector_index.__name__ == "ai.services.knowledge.vector_index"
    assert usage_summary.__name__ == "ai.services.assistant.usage_summary"


def test_mcp_client_public_api_unchanged():
    missing = sorted(name for name in MCP_CLIENT_PUBLIC if not hasattr(mcp_client, name))
    assert missing == []


def test_embeddings_public_api_unchanged():
    missing = sorted(name for name in EMBEDDINGS_PUBLIC if not hasattr(ai_embeddings, name))
    assert missing == []


def test_ai_usage_public_api_unchanged():
    missing = sorted(name for name in AI_USAGE_PUBLIC if not hasattr(ai_usage, name))
    assert missing == []


def test_schema_helpers_single_implementation():
    """schema 清洗实现在 schema 模块，mcp_client 只作再导出。"""
    assert schema.bound_input_schema.__module__ == "ai.services.mcp.schema"
    assert mcp_client.bound_input_schema is schema.bound_input_schema
    for name in ("_schema_bytes", "_sanitize_schema_node", "_strip_schema_descriptions", "_flatten_schema"):
        assert callable(getattr(schema, name)), name
    for name in ("MAX_SCHEMA_BYTES", "MAX_SCHEMA_DEPTH", "MAX_SCHEMA_DESCRIPTION", "MAX_SCHEMA_ENUM"):
        assert getattr(mcp_client, name) == getattr(schema, name), name
    assert mcp_client.MAX_SCHEMA_PROPERTIES == schema.MAX_SCHEMA_PROPERTIES
    assert mcp_client.SCHEMA_KEEP_KEYS == schema.SCHEMA_KEEP_KEYS


def test_vector_index_single_implementation():
    """索引生命周期在 vector_index 模块，ai_embeddings 只作再导出。"""
    assert vector_index.vector_index.__module__ == "ai.services.knowledge.vector_index"
    assert ai_embeddings.vector_index is vector_index.vector_index
    assert ai_embeddings.invalidate_vector_index is vector_index.invalidate_vector_index
    for name in ("_load_meta_rows", "_embed_query", "_rank_vectors"):
        assert callable(getattr(vector_index, name)), name
    for name in ("MAX_INDEXED_VECTORS", "MIN_INDEXED_VECTORS", "QUERY_CACHE_SIZE"):
        assert getattr(ai_embeddings, name) == getattr(vector_index, name), name


def test_usage_summary_single_implementation():
    """统计聚合与延迟分位数在 usage_summary 模块，ai_usage 只作再导出。"""
    assert usage_summary.usage_summary.__module__ == "ai.services.assistant.usage_summary"
    assert ai_usage.usage_summary is usage_summary.usage_summary
    for name in ("_PercentileDisc95", "_latency_fields", "_group_dimension"):
        assert callable(getattr(usage_summary, name)), name
    for name in ("P95_MIN_SAMPLES", "USAGE_MAX_DAYS"):
        assert getattr(ai_usage, name) == getattr(usage_summary, name), name
