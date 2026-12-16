#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""MCP 客户端（Streamable HTTP）：外接 MCP 服务器的 initialize / tools.list / tools.call。

协议要点（MCP Streamable HTTP transport）：

- 客户端向端点 POST JSON-RPC 2.0 消息，``Accept: application/json, text/event-stream``；
- 服务端可用 JSON 或 SSE（``text/event-stream``，``data: {...}`` 行）承载响应；
- 服务端可在 initialize 响应携带 ``Mcp-Session-Id`` 头，后续请求须回带；
- initialize 后发送 ``notifications/initialized`` 通知（失败不阻断）；
- 每次会话（同步/调用）先 initialize（协议要求），方法级错误归一为 McpClientError。

安全（与出站 Webhook 同一守卫 ``packages/xadmin-common/common/utils/outbound.py``）：

- 写入侧（保存配置）https 强制；http 仅允许 loopback 或经 ``OUTBOUND_ALLOWED_HOSTS``
  白名单登记的目标（白名单 = 显式授权的内网自建服务）；
- 发送侧走 ``pinned_request`` 固定解析结果连接（消除 DNS rebinding）；
- 响应体读取设上限；SSE 行按 bytes 自行 utf-8 解码（响应头缺 charset 时
  requests 会按 ISO-8859-1 推断导致乱码——历史教训）。
"""

import json
import time
from typing import Any

import requests
from django.utils.translation import gettext_lazy as _

from common.utils import get_logger
from common.utils.outbound import OutboundBlocked, loopback_allowed, pinned_request, validate_outbound_config_url

from .mcp_audit import MCP_AUDIT_MODULE
from .mcp_audit import audit_mcp_call as audit_mcp_call
from .schema import (  # noqa: F401  (schema 清洗拆出，再导出保持调用面)
    MAX_SCHEMA_BYTES,
    MAX_SCHEMA_DEPTH,
    MAX_SCHEMA_DESCRIPTION,
    MAX_SCHEMA_ENUM,
    MAX_SCHEMA_PROPERTIES,
    SCHEMA_KEEP_KEYS,
    bound_input_schema,
)

logger = get_logger(__name__)

MCP_PROTOCOL_VERSION = "2025-06-18"
CLIENT_NAME = "xadmin"
CLIENT_VERSION = "1.0"
#: 单次响应体读取上限（防超大响应拖垮工作进程）
MAX_BODY_BYTES = 2 * 1024 * 1024
#: tools/list 翻页上限（防异常服务端用无限 cursor/空行拖住调用链）
MAX_TOOL_PAGES = 50
MAX_TOOLS = 5000
#: SSE 行数上限（空行同样计入，避免持续空行绕过字节上限）
MAX_SSE_LINES = 200_000
#: 调用结果回传前文本截断长度
RESULT_TEXT_LIMIT = 4000
#: 工具调用参数 JSON 体积上限（AI 动作链路与 mcp-servers/call 端点同一口径）
MAX_ARGUMENTS_BYTES = 32 * 1024


class McpClientError(Exception):
    """MCP 交互错误（消息可直接作为 API detail 下发）。"""

    def __init__(self, message: Any, *, code: int = 1001) -> None:
        self.message = str(message)
        self.code = code
        super().__init__(self.message)


def outbound_allowed_hosts() -> tuple[Any, ...]:
    """出站白名单（与 Webhook 同源：``OUTBOUND_ALLOWED_HOSTS``）。"""
    from common.utils.outbound import outbound_allowed_hosts as _load_allowed_hosts

    typed_value: tuple[Any, ...] = _load_allowed_hosts()
    return typed_value


def validate_server_url(url: str) -> str:
    """写入侧 URL 校验（与 Webhook 同口径 + 白名单可放行 http 内网目标）。

    - https：允许（域名写入侧不解析，发送侧严格校验）；
    - http：仅允许 loopback（联调）或白名单登记的主机（内网自建 MCP 服务）；
    - 其余协议与 IP 字面量私网目标按 outbound 守卫拒绝（元数据地址等任何模式都拒绝）。
    """
    typed_value: str = validate_outbound_config_url(
        url,
        allowed_hosts=outbound_allowed_hosts(),
        scheme_message=_(
            "MCP server url must use https (http is allowed for loopback or OUTBOUND_ALLOWED_HOSTS targets)"
        ),
    )
    return typed_value


def _error_text(exc: Any) -> str:
    """OutboundBlocked/ValidationError → 可读消息。"""
    messages = getattr(exc, "messages", None)
    if messages:
        return str(messages[0])
    return str(exc)


class McpClient:
    """单会话 MCP 客户端：initialize → tools/list / tools/call（同步阻塞，调用方控制线程）。"""

    def __init__(self, url: str, *, auth_header: str = "", auth_token: str = "", timeout: int = 30):
        self.url = str(url or "").strip()
        self.auth_header = str(auth_header or "").strip()
        self.auth_token = str(auth_token or "")
        self.timeout = max(5, min(int(timeout or 30), 120))
        self.session_id = ""
        self._seq = 0

    # -- 传输 ---------------------------------------------------------------

    def _headers(self) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.auth_header and self.auth_token:
            headers[self.auth_header] = self.auth_token
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    def _read_limited(self, response: Any, deadline: float) -> str:
        chunks, total = [], 0
        for chunk in response.iter_content(chunk_size=65536):
            if time.monotonic() > deadline:
                raise McpClientError(_("MCP server response timed out"))
            total += len(chunk)
            if total > MAX_BODY_BYTES:
                raise McpClientError(_("MCP server response exceeds the size limit"))
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8", errors="replace")

    def _read_sse(self, response: Any, request_id: Any, deadline: float) -> dict[str, Any]:
        """SSE 响应：逐行取 ``data:`` 负载，返回 id 匹配的 JSON-RPC message。

        累计字节上限与 JSON 分支共用 ``MAX_BODY_BYTES``：远端可持续流式输出，
        不能让它把 worker 内存/连接占满。
        """
        total = 0
        lines = 0
        for raw_line in response.iter_lines(decode_unicode=False):
            if time.monotonic() > deadline:
                raise McpClientError(_("MCP server response timed out"))
            lines += 1
            # 空行也计入累计（服务端可持续发送空行绕过纯字节上限，长期占用 worker）
            total += len(raw_line) + 1
            if total > MAX_BODY_BYTES or lines > MAX_SSE_LINES:
                raise McpClientError(_("MCP server response exceeds the size limit"))
            if not raw_line:
                continue
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if not data:
                continue
            try:
                message = json.loads(data)
            except json.JSONDecodeError:
                continue
            if isinstance(message, dict) and (request_id is None or message.get("id") == request_id):
                return message
        return {}

    @staticmethod
    def _parse_message(text: str) -> dict[str, Any]:
        if not text.strip():
            return {}
        try:
            message = json.loads(text)
        except json.JSONDecodeError as exc:
            raise McpClientError(_("MCP server returned invalid JSON")) from exc
        if isinstance(message, list):  # batch 响应：取首个含 result/error 的条目
            for item in message:
                if isinstance(item, dict) and ("result" in item or "error" in item):
                    return item
            return {}
        return message if isinstance(message, dict) else {}

    def _request(self, payload: dict[str, Any]) -> dict[str, Any]:
        """发送 JSON-RPC 消息并返回响应 message（通知类返回 {}）。"""
        deadline = time.monotonic() + float(self.timeout)
        try:
            response = pinned_request(
                "POST",
                self.url,
                allow_private=False,
                allow_loopback=loopback_allowed(),
                allowed_hosts=outbound_allowed_hosts(),
                headers=self._headers(),
                json=payload,
                timeout=self.timeout,
                stream=True,
            )
        except OutboundBlocked as exc:
            raise McpClientError(_("MCP server url is blocked: {}").format(_error_text(exc))) from exc
        except requests.RequestException as exc:
            raise McpClientError(_("MCP server connection failed: {}").format(exc.__class__.__name__)) from exc
        try:
            with response:
                if response.headers.get("Mcp-Session-Id"):
                    self.session_id = response.headers["Mcp-Session-Id"]
                if response.status_code >= 400:
                    raise McpClientError(_("MCP server returned HTTP {}").format(response.status_code))
                content_type = str(response.headers.get("Content-Type") or "").lower()
                if "text/event-stream" in content_type:
                    return self._read_sse(response, payload.get("id"), deadline)
                return self._parse_message(self._read_limited(response, deadline))
        except requests.RequestException as exc:
            raise McpClientError(_("MCP server response read failed: {}").format(exc.__class__.__name__)) from exc

    # -- 协议 ---------------------------------------------------------------

    def _call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self._seq += 1
        rpc_id = self._seq
        message = self._request({"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params or {}})
        if not message:
            raise McpClientError(_("MCP server did not return a response for {}").format(method))
        if message.get("id") != rpc_id:
            raise McpClientError(_("MCP server returned an unexpected response"))
        error = message.get("error")
        if error:
            detail = error.get("message") if isinstance(error, dict) else error
            raise McpClientError(_("MCP server error: {}").format(detail))
        return message.get("result")

    def _notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self._request({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def initialize(self) -> dict[str, Any]:
        result = self._call(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
            },
        )
        try:
            self._notify("notifications/initialized")
        except McpClientError:
            pass  # 通知失败不阻断（部分服务端对通知返回空体/405）
        return result if isinstance(result, dict) else {}

    def list_tools(self) -> list[Any]:
        """拉取工具清单（initialize → tools/list，含 cursor 翻页）。

        MCP 允许服务端分页返回 ``nextCursor``；只取第一页会让白名单里的后续工具
        在动作目录 fail-closed 跳过（表现为「同步成功但工具不可用」）。翻页设
        页数/条数上限，异常服务端不会无限循环。
        """
        self.initialize()
        tools: list[Any] = []
        cursor: Any = None
        seen_cursors: set[str] = set()
        for _page in range(MAX_TOOL_PAGES):
            params = {"cursor": cursor} if cursor else {}
            result = self._call("tools/list", params)
            batch = (result or {}).get("tools") if isinstance(result, dict) else None
            tools.extend(self._tool_summary(item) for item in batch or [] if isinstance(item, dict))
            if len(tools) >= MAX_TOOLS:
                logger.warning("MCP tools/list truncated at %s tools", MAX_TOOLS)
                return tools[:MAX_TOOLS]
            cursor = result.get("nextCursor") if isinstance(result, dict) else None
            if not cursor or str(cursor) in seen_cursors:
                break
            seen_cursors.add(str(cursor))
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """调用工具（initialize → tools/call），返回原始 result。"""
        self.initialize()
        result = self._call("tools/call", {"name": name, "arguments": arguments or {}})
        if not isinstance(result, dict):
            raise McpClientError(_("MCP server returned an invalid tool result"))
        return result

    @staticmethod
    def _tool_summary(item: dict[str, Any]) -> dict[str, Any]:
        """工具快照条目：展示字段 + 有界 ``input_schema``（AI 动作目录的数据源）。

        完整 inputSchema 不直接落快照（$ref/oneOf 等对 LLM 不友好且可能递归/超大），
        经 ``bound_input_schema`` 白名单化 + 三级尺寸收敛；``schema_truncated`` 标记
        发生过截断。历史快照（本字段出现前同步的）没有 ``input_schema`` 键——动作
        目录侧对其 fail-closed 跳过，重新 sync 后恢复可见。
        """
        raw_schema = item.get("inputSchema")
        schema = raw_schema if isinstance(raw_schema, dict) else {}
        raw_properties = schema.get("properties")
        properties = raw_properties if isinstance(raw_properties, dict) else {}
        raw_annotations = item.get("annotations")
        annotations = raw_annotations if isinstance(raw_annotations, dict) else {}
        raw_required = schema.get("required")
        required_values = raw_required if isinstance(raw_required, list) else []
        required = [str(entry) for entry in required_values if isinstance(entry, (str, int))]
        input_schema, schema_truncated = bound_input_schema(schema)
        return {
            "name": str(item.get("name") or ""),
            "description": str(item.get("description") or "")[:500],
            "read_only": bool(annotations.get("readOnlyHint")),
            "params": [str(key) for key in properties][:50],
            "required": required[:50],
            "input_schema": input_schema,
            "schema_truncated": schema_truncated,
        }


def client_for(server: Any, *, timeout: Any = None) -> McpClient:
    """按 McpServer 配置构建客户端（令牌解密在此发生）。

    ``timeout`` 覆盖 ``server.timeout``：AI 动作链路用它把同步等待钳到更短上限
    （执行 HTTP 请求在等结果，不能吃满管理面配置的长超时）。
    """
    return McpClient(
        server.url,
        auth_header=server.auth_header,
        auth_token=server.auth_token_plain,
        timeout=server.timeout if timeout is None else timeout,
    )


def summarize_tool_result(result: dict[str, Any], limit: int = RESULT_TEXT_LIMIT) -> dict[str, Any]:
    """调用结果摘要（回传管理页展示 + 审计）：文本内容拼接截断 + isError。"""
    texts = []
    content = result.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                texts.append(str(item.get("text") or ""))
    text = "\n".join(texts)
    if len(text) > limit:
        text = text[:limit] + "..."
    return {"is_error": bool(result.get("isError")), "text": text}


def tools_with_callable(server: Any, tools: Any) -> list[Any]:
    """工具快照逐条补 callable 标记（列表序列化时计算，不落库）。

    准入规则与 call 端点同口径：服务器启用 + 工具在白名单内
    （``allowed_tools`` 为空 = 全部禁止，fail-closed）。规则变更后
    标记随下一次列表读取即时生效；快照原条目原样保留，仅追加布尔键。
    """
    allowed = set(server.tool_names)
    enabled = bool(server.enabled)
    rows = []
    for tool in tools or []:
        if isinstance(tool, dict):
            row = dict(tool)
            row["callable"] = enabled and str(row.get("name") or "") in allowed
            rows.append(row)
        else:
            rows.append(tool)
    return rows


def daily_quota_error(server: Any) -> str:
    """服务器级日调用配额：超限返回可读拒绝文案（空串 = 放行）。

    计数源 = 审计流水（``OperationLog`` module=AI:mcp:client、object_pk=server.pk
    的当日行数）——与 ``audit_mcp_call`` 同一落点，成功与被拒的调用都计数，
    Redis 重启不丢配额口径；配额为 0（缺省不限）时零查询成本直接放行。
    管理面直调（mcp-servers/call）与 AI 动作链路（McpActionSpec.execute）
    共用本函数，两条入口同一配额。
    """
    limit = int(getattr(server, "daily_call_limit", 0) or 0)
    if limit <= 0:
        return ""
    import datetime as dt

    from django.utils import timezone

    from audit.contracts import OperationLog

    # 本地零点作为下界（sargable：可走 created_time 索引；__date= 会在列上套函数）。
    # 「先查后调」的并发超发窗口作为治理护栏可接受：配额是成本护栏而非硬性事务约束。
    since = timezone.make_aware(dt.datetime.combine(timezone.localdate(), dt.time.min))
    used = OperationLog.objects.filter(
        module=MCP_AUDIT_MODULE,
        object_pk=str(getattr(server, "pk", "")),
        created_time__gte=since,
    ).count()
    if used >= limit:
        return str(_("MCP daily call quota reached ({}/{}); it resets tomorrow").format(used, limit))
    return ""
