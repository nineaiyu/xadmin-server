#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""OpenAI 兼容 chat/completions 客户端（凭据与采样参数由调用方注入）。"""

import json
import time
from collections.abc import Iterator
from typing import Any

from common.utils import get_logger

logger = get_logger(__name__)

# SDK 兜底采样温度（credentials 未提供 temperature 时生效）
DEFAULT_TEMPERATURE = 0.2
# 重试退避：0.5s 起指数退避，单次上限 2s
_RETRY_BASE_DELAY = 0.5
_RETRY_MAX_DELAY = 2.0


class AiSdkError(Exception):
    """LLM 调用失败（网络/协议/供应商拒绝）。message 面向日志与可读转换。"""


def outbound_allowed_hosts(configured: Any = None) -> tuple[str, ...]:
    """解析出站白名单：显式注入优先；缺省读系统配置 ``OUTBOUND_ALLOWED_HOSTS``。

    与 Webhook/MCP 同源；配置读取失败按空白名单降级（私网目标默认拒绝）。
    """
    if configured is not None:
        return tuple(str(item) for item in configured)
    from common.utils.outbound import outbound_allowed_hosts as _load_allowed_hosts

    return tuple(str(item) for item in _load_allowed_hosts())


def outbound_pinned_post(url: str, kwargs: dict[str, Any], *, allowed_hosts: Any = None) -> Any:
    """生产路径出站 POST：守卫校验 + 固定解析连接（Webhook/MCP 同口径）。

    私网目标默认拒绝；环回目标跟随 ``DEBUG`` / ``WEBHOOK_ALLOW_LOOPBACK`` 口径
    （与 Webhook 投递、开放平台回调、MCP 同源），生产环境不因 AI 档案配置放行
    本机内部服务。自建服务须登记 ``OUTBOUND_ALLOWED_HOSTS`` 白名单。
    域名固定为已校验 IP 连接，消除配置写入与发送之间的 DNS rebinding 窗口。
    """
    from common.utils.outbound import loopback_allowed, pinned_request

    return pinned_request(
        "POST",
        url,
        allow_private=False,
        allow_loopback=loopback_allowed(),
        allowed_hosts=outbound_allowed_hosts(allowed_hosts),
        **kwargs,
    )


def parse_chat_message(payload: dict[str, Any]) -> tuple[Any, str | None, Any, Any]:
    """choices[0].message → ``(content, reasoning, usage, tool_calls_raw)``（同步/异步共用）。

    reasoning 规范化为 str | None（缺省 None）；usage 仅在 dict 形态时透传；
    ``tool_calls_raw`` 为供应商原始列表（由调用方按各自口径规范化）。
    """
    choices = payload.get("choices") or []
    message = ((choices[0] or {}).get("message") or {}) if choices else {}
    content = message.get("content")
    reasoning = message.get("reasoning_content")
    usage = payload.get("usage")
    tool_calls_raw = message.get("tool_calls")
    return (
        content,
        (str(reasoning) if reasoning else None),
        (usage if isinstance(usage, dict) else None),
        tool_calls_raw,
    )


def raise_if_empty_answer(content: Any, reasoning: str | None, *, with_tools: bool, raw: dict[str, Any]) -> None:
    """空回答判定（同步/异步客户端共用）：既无内容又无（工具调用时）产出 → AiSdkError。

    思考型模型「只有 reasoning」与「彻底空回答」分开报错，供前端给出可操作提示。
    """
    if content:
        return
    if with_tools:
        logger.warning("ai chat tools rejected: %s", str(raw)[:300])
    else:
        logger.warning("ai chat rejected: %s", str(raw)[:300])
    if reasoning:
        raise AiSdkError("The AI provider returned only reasoning content without a final answer")
    raise AiSdkError("The AI provider returned an empty answer")


class ChatCompletionsClient:
    """凭据与采样参数由调用方注入（档案/Setting 读出的配置 dict）。

    请求体参数全集：model / messages / temperature / max_tokens / top_p /
    frequency_penalty / presence_penalty / stop / seed（流式再 + stream）。
    None 或缺省的参数不下发（走供应商默认；temperature 例外，兜底 DEFAULT_TEMPERATURE）。
    max_retries > 0 时对「未建立连接的网络异常」与「5xx/429 响应」重试（指数退避）；
    流式仅在收到响应前重试——已产出增量不重试，由调用方按部分回答处理。
    """

    def __init__(self, credentials: dict[str, Any], http_client: Any = None) -> None:
        self.base_url = str(credentials.get("base_url") or "").rstrip("/")
        self.api_key = str(credentials.get("api_key") or "")
        self.model = str(credentials.get("model") or "")
        self.timeout = int(credentials.get("timeout") or 60)
        self.max_retries = max(0, int(credentials.get("max_retries") or 0))
        self.temperature = credentials.get("temperature")
        self.max_tokens = credentials.get("max_tokens")
        self.top_p = credentials.get("top_p")
        self.frequency_penalty = credentials.get("frequency_penalty")
        self.presence_penalty = credentials.get("presence_penalty")
        self.seed = credentials.get("seed")
        stop = credentials.get("stop")
        if isinstance(stop, str):
            stop = stop.split(",")
        self.stop = [str(item).strip() for item in (stop or []) if str(item).strip()] if stop else []
        self.http = http_client
        # 出站白名单（None = 未显式注入：生产路径从系统配置 OUTBOUND_ALLOWED_HOSTS
        # 读取，与 Webhook/MCP 同源）；注入 http（测试）时不做任何出站校验
        self.allowed_hosts = credentials.get("allowed_hosts")
        # 最近一次成功 chat() 的 token 用量（供应商 payload.usage 原样，缺省 None）：
        # 供调用方写审计（成本维度观测），不改变 chat() 的返回契约
        self.last_usage: dict[str, Any] | None = None
        # 最近一次 chat() 的思考内容（reasoning_content，缺省 None）：用于「只有思考
        # 没有回答」的错误区分（见 chat() 的空回答判定）；流式场景由 chat_stream 逐段产出
        self.last_reasoning: str | None = None
        # 最近一次 chat_tools() 的原始 tool_calls（规范化后的列表，缺省 []）
        self.last_tool_calls: list[dict[str, Any]] = []

    def _outbound_allowed_hosts(self) -> tuple[str, ...]:
        """出站白名单：显式注入优先；未注入时读系统配置（读取失败按空白名单降级）。"""
        return outbound_allowed_hosts(self.allowed_hosts)

    def _request(self, url: str, kwargs: dict[str, Any]) -> Any:
        """POST 一次：注入 http（测试）原样透传；生产路径走出站守卫 + 固定解析连接。"""
        if self.http is not None:
            return self.http.post(url, **kwargs)
        return outbound_pinned_post(url, kwargs, allowed_hosts=self.allowed_hosts)

    @staticmethod
    def _close_quietly(response: Any) -> None:
        """释放响应：流式（stream=True）下消费中断时连接不会自动归还连接池。"""
        close = getattr(response, "close", None)
        if close is not None:
            close()

    def _body(self, messages: list[Any], stream: bool = False, **overrides: Any) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": DEFAULT_TEMPERATURE if self.temperature is None else self.temperature,
        }
        if self.max_tokens:
            body["max_tokens"] = int(self.max_tokens)
        if self.top_p is not None:
            body["top_p"] = self.top_p
        if self.frequency_penalty is not None:
            body["frequency_penalty"] = self.frequency_penalty
        if self.presence_penalty is not None:
            body["presence_penalty"] = self.presence_penalty
        if self.seed is not None:
            body["seed"] = int(self.seed)
        if self.stop:
            body["stop"] = self.stop
        if stream:
            body["stream"] = True
            # 多数 OpenAI 兼容供应商默认不在流中返回 usage：显式请求末帧用量
            body["stream_options"] = {"include_usage": True}
        for key, value in overrides.items():
            if value is not None:
                body[key] = value
        return body

    def _post(self, url: str, body: dict[str, Any], stream: bool = False) -> Any:
        """POST + 重试：网络异常与 5xx/429 指数退避重试；4xx 配置类错误不重试。"""
        from common.utils.outbound import OutboundBlocked

        attempts = self.max_retries + 1
        response: Any = None
        for attempt in range(attempts):
            kwargs = {
                "json": body,
                "headers": {"Authorization": f"Bearer {self.api_key}"},
                "timeout": self.timeout,
            }
            if stream:
                kwargs["stream"] = True
            try:
                response = self._request(url, kwargs)
            except OutboundBlocked as exc:
                # 出站守卫拒绝（私网/环回未登记）：配置类错误，重试无意义
                logger.warning("ai chat outbound blocked: %s", "; ".join(str(item) for item in exc.messages))
                raise AiSdkError("AI provider base_url is blocked by the outbound policy") from exc
            except Exception as exc:  # noqa: BLE001 重试包装：提供方异常类型不固定，统一重试/包装
                if attempt + 1 < attempts:
                    logger.warning("ai chat request failed (attempt %s/%s): %s", attempt + 1, attempts, exc)
                    time.sleep(min(_RETRY_BASE_DELAY * (2**attempt), _RETRY_MAX_DELAY))
                    continue
                logger.warning("ai chat request failed: %s", exc)
                raise AiSdkError("Failed to contact the AI provider") from exc
            if (response.status_code >= 500 or response.status_code == 429) and attempt + 1 < attempts:
                logger.warning("ai chat provider busy (%s), retrying", response.status_code)
                self._close_quietly(response)
                time.sleep(min(_RETRY_BASE_DELAY * (2**attempt), _RETRY_MAX_DELAY))
                continue
            return response
        return response

    def chat(self, messages: list[Any], **overrides: Any) -> str:
        """多轮消息 → 助手回复文本。失败抛 AiSdkError（可读、不含原始报文）。

        overrides：显式覆盖请求体参数（如 temperature=0.7），None 值忽略。
        思考型模型（reasoning_content）的思考内容采集到 ``last_reasoning``（供展示）；
        只有思考没有最终回答时报错文案会区分说明（便于前端给出可操作提示）。
        """
        if not (self.base_url and self.api_key and self.model):
            raise AiSdkError("AI client is not configured (base_url/api_key/model)")
        url = f"{self.base_url}/chat/completions"
        response = self._post(url, self._body(messages, **overrides))
        if getattr(response, "status_code", 200) != 200:
            # 4xx（鉴权/配额/模型不存在）不重试，也不能当成「空回答」——
            # 上层会按空回答提示「重试或换模型」，掩盖配置错误
            logger.warning("ai chat rejected: status=%s", response.status_code)
            self._close_quietly(response)
            raise AiSdkError("The AI provider rejected the request")
        try:
            payload = response.json()
        except (ValueError, TypeError) as exc:
            logger.warning("ai chat invalid json: %s", exc)
            raise AiSdkError("The AI provider returned an invalid response") from exc
        if not isinstance(payload, dict):
            raise AiSdkError("The AI provider returned an invalid response")
        content, reasoning, usage, _raw_calls = parse_chat_message(payload)
        self.last_reasoning = reasoning
        self.last_usage = usage
        raise_if_empty_answer(content, reasoning, with_tools=False, raw=payload)
        return str(content)

    @staticmethod
    def _normalize_tool_calls(raw: Any) -> list[dict[str, Any]]:
        """供应商 tool_calls → 统一形态 ``[{id, name, arguments}]``（arguments 保留原始字符串）。"""
        calls: list[dict[str, Any]] = []
        for item in raw or []:
            if not isinstance(item, dict):
                continue
            raw_function = item.get("function")
            function: dict[str, Any] = raw_function if isinstance(raw_function, dict) else {}
            name = str(function.get("name") or "").strip()
            if not name:
                continue
            arguments = function.get("arguments")
            if isinstance(arguments, (dict, list)):
                arguments = json.dumps(arguments, ensure_ascii=False)
            calls.append(
                {
                    "id": str(item.get("id") or ""),
                    "name": name,
                    "arguments": str(arguments or ""),
                }
            )
        return calls

    def chat_tools(
        self, messages: list[Any], tools: list[Any], tool_choice: str = "auto", **overrides: Any
    ) -> dict[str, Any]:
        """原生 function calling（OpenAI tools 协议）：返回 ``{content, tool_calls, usage, reasoning}``。

        ``tool_calls`` 规范化后为 ``[{id, name, arguments}]``（arguments 为 JSON 字符串，
        由调用方容错解析）。与 ``chat()`` 同源错误口径：未配置 / 协议异常 / 既无内容
        又无工具调用时抛 AiSdkError。``chat()`` / ``chat_stream()`` 行为零变化。
        """
        if not (self.base_url and self.api_key and self.model):
            raise AiSdkError("AI client is not configured (base_url/api_key/model)")
        if not tools:
            raise AiSdkError("AI client tools must not be empty")
        url = f"{self.base_url}/chat/completions"
        response = self._post(url, self._body(messages, tools=tools, tool_choice=tool_choice, **overrides))
        if getattr(response, "status_code", 200) != 200:
            logger.warning("ai chat tools rejected: status=%s", response.status_code)
            self._close_quietly(response)
            raise AiSdkError("The AI provider rejected the request")
        try:
            payload = response.json()
        except (ValueError, TypeError) as exc:
            logger.warning("ai chat tools invalid json: %s", exc)
            raise AiSdkError("The AI provider returned an invalid response") from exc
        if not isinstance(payload, dict):
            raise AiSdkError("The AI provider returned an invalid response")
        content, reasoning, usage, tool_calls_raw = parse_chat_message(payload)
        self.last_reasoning = reasoning
        self.last_usage = usage
        tool_calls = self._normalize_tool_calls(tool_calls_raw)
        self.last_tool_calls = tool_calls
        if not content and not tool_calls:
            raise_if_empty_answer(content, reasoning, with_tools=True, raw=payload)
        return {
            "content": str(content or ""),
            "tool_calls": tool_calls,
            "usage": self.last_usage,
            "reasoning": self.last_reasoning,
        }

    def chat_stream(self, messages: list[Any], **overrides: Any) -> Iterator[dict[str, Any]]:
        """流式多轮：产出结构化增量事件（OpenAI `stream=true` SSE 兼容）。

        产出 ``{"type": "reasoning"|"content", "text": <增量>}``：
        - ``reasoning``：思考型模型的思考过程增量（`delta.reasoning_content`），
          供前端「思考过程」面板实时展示；
        - ``content``：正式回答增量（`delta.content`）；
        - ``tool_calls``：带 ``tools`` 调用时，在流结束后一次性产出的完整工具调用
          列表（``[{id, name, arguments}]``；片段按 ``index`` 累积，arguments 为
          JSON 字符串）。工具调用本身不是散文，不逐字上屏。

        与 ``chat()`` 同源凭据与错误口径：连接/协议/空回答失败抛 AiSdkError；
        已经产出过增量后再失败（流中断）同样抛错，由调用方按部分回答处理；
        「只有思考/工具调用、没有正文」不算空回答。
        """
        if not (self.base_url and self.api_key and self.model):
            raise AiSdkError("AI client is not configured (base_url/api_key/model)")
        url = f"{self.base_url}/chat/completions"
        response = self._post(url, self._body(messages, stream=True, **overrides), stream=True)
        if response.status_code != 200:
            detail = response.text[:300]
            logger.warning("ai chat stream rejected: %s", detail)
            # stream=True 下连接不自动归还连接池：显式关闭再抛错（测试桩可能无 close）
            self._close_quietly(response)
            raise AiSdkError("The AI provider rejected the streaming request")

        produced = False
        produced_reasoning = False
        # tool_calls 分片累积：index → {id, function: {name, arguments}}
        tool_call_slots: dict[int, dict[str, Any]] = {}
        try:
            # 不依赖 requests 的 decode_unicode：SSE 响应头常见 `text/event-stream`
            # 不带 charset，requests 会按 text/* 把编码推断成 ISO-8859-1，导致中文
            # 增量全部 mojibake（数据库 → æ°æ®åº）；SSE 规范固定 UTF-8，这里自行解码。
            # 兼容测试桩可能返回 str 行（预解码），bytes 才需要 decode。
            for line in response.iter_lines():
                if not line:
                    continue
                if isinstance(line, bytes):
                    line = line.decode("utf-8", errors="replace")
                data = line[5:].strip() if line.startswith("data:") else ""
                if not data or data == "[DONE]":
                    if data == "[DONE]":
                        break
                    continue
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                choices = chunk.get("choices") or []
                delta = ((choices[0] or {}).get("delta") or {}) if choices else {}
                usage = chunk.get("usage")
                if isinstance(usage, dict):
                    self.last_usage = usage
                reasoning = delta.get("reasoning_content")
                if reasoning:
                    produced_reasoning = True
                    yield {"type": "reasoning", "text": str(reasoning)}
                content = delta.get("content")
                if content:
                    produced = True
                    yield {"type": "content", "text": str(content)}
                for call_delta in delta.get("tool_calls") or []:
                    if not isinstance(call_delta, dict):
                        continue
                    index = int(call_delta.get("index") or 0)
                    slot = tool_call_slots.setdefault(index, {"id": "", "function": {"name": "", "arguments": ""}})
                    if call_delta.get("id"):
                        slot["id"] = str(call_delta["id"])
                    function = call_delta.get("function") or {}
                    if isinstance(function, dict):
                        # name 通常只出现在首片；arguments 会跨多片拼接
                        if function.get("name") and not slot["function"]["name"]:
                            slot["function"]["name"] = str(function["name"])
                        arguments = function.get("arguments")
                        if arguments:
                            slot["function"]["arguments"] += str(arguments)
        except AiSdkError:
            raise
        except Exception as exc:  # noqa: BLE001 流式读取中断：记录后按已收内容降级
            logger.warning("ai chat stream interrupted: %s", exc)
            raise AiSdkError("The AI provider stream was interrupted") from exc
        finally:
            # 消费中断（调用方提前停止 / 读流异常）时连接不会自动归还连接池
            self._close_quietly(response)
        raw_tool_calls = [
            {
                "id": slot["id"],
                "function": {"name": slot["function"]["name"], "arguments": slot["function"]["arguments"]},
            }
            for __, slot in sorted(tool_call_slots.items())
        ]
        tool_calls = self._normalize_tool_calls(raw_tool_calls)
        if tool_calls:
            self.last_tool_calls = tool_calls
            yield {"type": "tool_calls", "tool_calls": tool_calls}
        if not produced and not produced_reasoning and not tool_calls:
            logger.warning("ai chat stream empty answer")
            raise AiSdkError("The AI provider returned an empty answer")
