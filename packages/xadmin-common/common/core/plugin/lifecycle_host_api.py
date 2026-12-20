#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""子进程插件宿主 API：把 worker 内 ``xadmin_host`` 调用绑定到当前插件上下文.

处理器覆盖六类受权限校验的宿主操作：

- ``emit_event``（``event.publish``）：``context.emit_event`` 广播领域事件，返回投递数；
- ``register_extension``（``extension.register``）：把入口模块顶层函数名包装成经持久
  worker ``invoke`` 的代理后登记贡献，随 ``context.cleanup()`` 自动撤销；
- ``provide_capability``（``capability.register``）：同上登记能力代理并自动撤销；
- ``get_config``（``settings.read``）：返回插件上下文 / 清单摘要（**不返回配置值**），按
  ``key`` 取顶层字段或 ``metadata`` 项，缺省返回 ``default``；
- ``get_setting``（``settings.read``）：按本包 ``settingsSchema`` 的键读取生效配置值（库中
  保存值 / env 回退 / 默认值，复用内核 ``get_package_setting``），未声明键报错；
- ``storage_get`` / ``storage_set`` / ``storage_delete`` / ``storage_list``（``data.read`` /
  ``data.write``）：经本包 :class:`PluginStorage` 读写 JSON 对象存储（ORM 后端持久化）；
- ``translate``（无敏感权限）：读本包 ``locales`` 词条，缺失回退 ``default`` / ``key``；
- ``register_menu``（``extension.register``）：把静态菜单节点登记到 ``core.menu.provider``，
  返回贡献 id，随 ``context.cleanup()`` 自动撤销；
- ``register_route``（``route.register``）：把 worker 顶层函数包装成宿主代理视图登记到
  进程级 runtime 路由表，随 ``context.cleanup()`` 自动撤销。

子进程路由代理约定：宿主以单个位置参数向 worker 顶层函数传入请求字典
（``method`` / ``path`` / ``query``（``dict[str, list[str]]``）/ ``headers``（默认白名单：
仅非凭据请求元数据，绝不转发 Cookie / Authorization / X-CSRFToken / hop-by-hop /
X-Forwarded-*）/ ``body``（文本；二进制为 base64 并带 ``body_encoding="base64"``）/
``content_type`` / ``path_params`` / ``user``（``id`` / ``username`` / ``is_superuser`` /
``is_staff`` / ``is_authenticated``，匿名或公开路由为 ``None``）/ ``granted_permission``
（本次请求经中间件校验通过的权限码，没有则 ``None``））；worker 返回 ``{"status": int,
"body": str | base64 | dict | list | None, "headers": {str: str}, "content_type": str,
"body_encoding": "base64"}``，宿主据此构造``HttpResponse`` / ``JsonResponse``。worker 不可用、
响应非法或序列化失败时记录告警并返回 HTTP 502 的 JSON 错误响应，不向中间件抛异常。

权限不足（``PluginPermissionError`` / ``XADM-PKG-410``）、参数非法与未知方法均以
``ok=false`` 错误响应返回给 worker 内插件，不终止 worker、不影响宿主主流程。
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from django.http import HttpResponse, JsonResponse

from common.core.plugin.lifecycle_host_data import DATA_HOST_HANDLERS
from common.core.plugin.lifecycle_host_protocol import HostCallHandler
from common.core.plugin.lifecycle_subprocess import _worker_function_proxy
from common.utils import get_logger

if TYPE_CHECKING:
    from common.core.plugin.context import PluginContext
    from common.core.plugin.lifecycle_models import PluginRecord
    from common.core.plugin.lifecycle_worker import PersistentPluginWorker


def _text_param(params: Mapping[str, Any], field: str, *, label: str) -> str:
    value = params.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 的 {field} 必须是非空字符串")
    return value


def _int_param(params: Mapping[str, Any], field: str, default: int, *, label: str) -> int:
    value = params.get(field, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} 的 {field} 必须是整数")
    return value


def _bool_param(params: Mapping[str, Any], field: str, default: bool, *, label: str) -> bool:
    value = params.get(field, default)
    if not isinstance(value, bool):
        raise ValueError(f"{label} 的 {field} 必须是布尔值")
    return value


def _version_param(params: Mapping[str, Any], *, label: str) -> str:
    value = params.get("version", "1")
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} 的 version 必须是非空字符串")
    return value


def _metadata_param(params: Mapping[str, Any], *, label: str) -> dict[str, Any] | None:
    value = params.get("metadata")
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} 的 metadata 必须是对象")
    return {str(key): item for key, item in value.items()}


def _optional_text_param(params: Mapping[str, Any], field: str, *, label: str) -> str | None:
    value = params.get(field)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 的 {field} 必须是非空字符串或 null")
    return value


def _str_param(params: Mapping[str, Any], field: str, default: str, *, label: str) -> str:
    value = params.get(field, default)
    if not isinstance(value, str):
        raise ValueError(f"{label} 的 {field} 必须是字符串")
    return value


def _menus_param(params: Mapping[str, Any], *, label: str) -> Any:
    value = params.get("menus")
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (list, tuple)):
        return list(value)
    raise ValueError(f"{label} 的 menus 必须是对象或对象列表")


def _methods_param(params: Mapping[str, Any], *, label: str) -> list[str] | None:
    value = params.get("methods")
    if value is None:
        return None
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValueError(f"{label} 的 methods 必须是字符串数组或 None")
    if not all(isinstance(item, str) for item in value):
        raise ValueError(f"{label} 的 methods 必须是字符串数组或 None")
    return list(value)


logger = get_logger(__name__)

_HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "content-length",
    }
)
#: 允许转发给 worker 的非凭据请求头白名单（缺省拒绝，绝不转发 Cookie / Authorization /
#: X-CSRFToken / Proxy-Authorization / hop-by-hop / X-Forwarded-* 等凭据与代理头）
_FORWARDED_REQUEST_HEADERS = frozenset(
    {
        "accept",
        "accept-language",
        "accept-encoding",
        "content-type",
        "content-length",
        "x-requested-with",
        "x-request-id",
    }
)


def _json_friendly(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    return str(value)


def _serialize_query(request: Any) -> dict[str, list[str]]:
    query = getattr(request, "GET", None)
    lists = getattr(query, "lists", None)
    if not callable(lists):
        return {}
    return {str(key): [str(item) for item in values] for key, values in lists()}


def _serialize_headers(request: Any) -> dict[str, str]:
    headers_obj = getattr(request, "headers", None)
    items = getattr(headers_obj, "items", None)
    if not callable(items):
        return {}
    headers: dict[str, str] = {}
    for key, value in items():
        name, text = str(key), str(value)
        lowered = name.strip().lower()
        if lowered not in _FORWARDED_REQUEST_HEADERS or lowered in _HOP_BY_HOP_HEADERS:
            continue
        try:
            name.encode("utf-8")
            text.encode("utf-8")
        except UnicodeEncodeError:
            continue
        headers[name] = text
    return headers


def _serialize_user(request: Any) -> dict[str, Any] | None:
    """把已认证用户摘要写入 payload（匿名 / 公开路由 / 无 user 返回 ``None``）."""

    user = getattr(request, "user", None)
    if user is None or not bool(getattr(user, "is_authenticated", False)):
        return None
    return {
        "id": _json_friendly(getattr(user, "id", None)),
        "username": str(getattr(user, "username", "") or ""),
        "is_superuser": bool(getattr(user, "is_superuser", False)),
        "is_staff": bool(getattr(user, "is_staff", False)),
        "is_authenticated": True,
    }


def _serialize_granted_permission(request: Any) -> str | None:
    value = getattr(request, "_xadmin_granted_permission", None)
    return value.strip() if isinstance(value, str) and value.strip() else None


def _serialize_body(request: Any) -> tuple[str, str | None]:
    raw = getattr(request, "body", b"")
    if isinstance(raw, str):
        return raw, None
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        return "", None
    data = bytes(raw)
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return base64.b64encode(data).decode("ascii"), "base64"


def _build_route_request_payload(request: Any, path_params: Mapping[str, Any]) -> dict[str, Any]:
    body, body_encoding = _serialize_body(request)
    payload: dict[str, Any] = {
        "method": str(getattr(request, "method", "") or ""),
        "path": str(getattr(request, "path", "") or ""),
        "query": _serialize_query(request),
        "headers": _serialize_headers(request),
        "body": body,
        "content_type": str(getattr(request, "content_type", "") or ""),
        "path_params": {str(key): _json_friendly(value) for key, value in path_params.items()},
        "user": _serialize_user(request),
        "granted_permission": _serialize_granted_permission(request),
    }
    if body_encoding is not None:
        payload["body_encoding"] = body_encoding
    return payload


def _validate_status(data: Mapping[str, Any]) -> int:
    status = data.get("status", 200)
    if isinstance(status, bool) or not isinstance(status, int) or not 100 <= status <= 599:
        raise ValueError("路由响应 status 必须是 100-599 的整数")
    return status


def _decode_route_body(data: Mapping[str, Any], status: int, content_type: str | None) -> HttpResponse:
    body = data.get("body")
    encoding = data.get("body_encoding")
    if encoding is not None and encoding != "base64":
        raise ValueError("路由响应 body_encoding 只支持 base64 或 null")
    if encoding == "base64":
        if not isinstance(body, str):
            raise ValueError("路由响应 body_encoding=base64 时 body 必须是 base64 字符串")
        try:
            raw = base64.b64decode(body, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError("路由响应 body 不是合法 base64") from exc
        return HttpResponse(raw, status=status, content_type=content_type or "application/octet-stream")
    if body is None:
        if content_type:
            return HttpResponse(status=status, content_type=content_type)
        return HttpResponse(status=status)
    if isinstance(body, (dict, list)):
        if content_type is None:
            return JsonResponse(body, status=status, safe=isinstance(body, dict))
        return HttpResponse(json.dumps(body, ensure_ascii=False), status=status, content_type=content_type)
    if isinstance(body, str):
        return HttpResponse(body, status=status, content_type=content_type or "text/plain; charset=utf-8")
    if isinstance(body, (bytes, bytearray)):
        return HttpResponse(bytes(body), status=status, content_type=content_type or "application/octet-stream")
    raise ValueError("路由响应 body 必须是字符串 / 对象 / 数组 / null")


def _apply_route_headers(response: HttpResponse, data: Mapping[str, Any]) -> None:
    headers = data.get("headers")
    if headers is None:
        return
    if not isinstance(headers, Mapping):
        raise ValueError("路由响应 headers 必须是对象或 null")
    for key, value in headers.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("路由响应 headers 的键必须是非空字符串")
        if key.strip().lower() in _HOP_BY_HOP_HEADERS:
            continue
        text = "" if value is None else str(value)
        if "\r" in key or "\n" in key or "\r" in text or "\n" in text:
            raise ValueError("路由响应 headers 不得包含换行符")
        response[key] = text


def _build_route_http_response(result: Any) -> HttpResponse:
    if not isinstance(result, Mapping):
        raise ValueError("插件路由处理器必须返回 JSON 对象")
    status = _validate_status(result)
    content_type = result.get("content_type")
    if content_type is not None and not isinstance(content_type, str):
        raise ValueError("路由响应 content_type 必须是字符串或 null")
    response = _decode_route_body(result, status, content_type or None)
    _apply_route_headers(response, result)
    return response


def _build_route_view(record: PluginRecord, handler_name: str) -> Callable[..., HttpResponse]:
    """构造宿主代理视图：请求转 JSON 经 worker 顶层函数处理，失败隔离为 502 JSON。"""

    worker_proxy = _worker_function_proxy(record, handler_name, kind="路由")
    package_id = record.descriptor.package_id

    def route_view(request: Any, **path_params: Any) -> HttpResponse:
        try:
            payload = _build_route_request_payload(request, path_params)
            return _build_route_http_response(worker_proxy(payload))
        except Exception as exc:  # noqa: BLE001 插件路由失败隔离：异常转为 502 响应，不向中间件抛出
            logger.warning("插件 %s 路由函数 %s 处理失败：%s", package_id, handler_name, exc)
            return JsonResponse({"code": 1001, "detail": "插件路由处理失败"}, status=502)

    route_view.__name__ = handler_name
    route_view.__qualname__ = f"plugin_worker_route_{package_id}_{handler_name}"
    route_view.__dict__["_xadmin_plugin_package"] = package_id
    return route_view


def _handle_register_menu(context: PluginContext, params: Mapping[str, Any]) -> dict[str, Any]:
    label = "register_menu"
    menus = _menus_param(params, label=label)
    contribution_id = _optional_text_param(params, "contribution_id", label=label)
    cid = context.register_menu(
        menus,
        contribution_id=contribution_id,
        priority=_int_param(params, "priority", 0, label=label),
        replace=_bool_param(params, "replace", False, label=label),
    )
    return {"contribution_id": str(cid)}


def _handle_register_route(record: PluginRecord, context: PluginContext, params: Mapping[str, Any]) -> dict[str, Any]:
    label = "register_route"
    pattern = _text_param(params, "pattern", label=label)
    handler_name = _text_param(params, "handler", label=label)
    methods = _methods_param(params, label=label)
    name = _str_param(params, "name", "", label=label)
    metadata = _metadata_param(params, label=label)
    replace = _bool_param(params, "replace", False, label=label)
    route = context.register_route(
        pattern,
        _build_route_view(record, handler_name),
        methods=methods,
        name=name,
        metadata=metadata,
        replace=replace,
    )
    return {
        "pattern": str(route.pattern),
        "methods": list(route.methods) if route.methods is not None else None,
        "package": str(route.package_id),
        "name": str(route.name),
        "metadata": dict(route.metadata),
    }


def _handle_emit_event(context: PluginContext, params: Mapping[str, Any]) -> int:
    name = _text_param(params, "name", label="emit_event")
    version = _version_param(params, label="emit_event")
    return int(context.emit_event(name, params.get("payload"), version=version))


def _handle_register_extension(
    record: PluginRecord, context: PluginContext, params: Mapping[str, Any]
) -> dict[str, Any]:
    label = "register_extension"
    point_id = _text_param(params, "point_id", label=label)
    contribution_id = _text_param(params, "contribution_id", label=label)
    handler = _text_param(params, "handler", label=label)
    contribution = context.register_extension(
        point_id,
        contribution_id,
        _worker_function_proxy(record, handler, kind="扩展点"),
        priority=_int_param(params, "priority", 0, label=label),
        version=_version_param(params, label=label),
        metadata=_metadata_param(params, label=label),
        replace=_bool_param(params, "replace", False, label=label),
    )
    return {
        "point_id": str(contribution.point_id),
        "contribution_id": str(contribution.contribution_id),
        "package": str(contribution.package),
        "priority": int(contribution.priority),
        "version": str(contribution.version),
        "metadata": dict(contribution.metadata),
    }


def _handle_provide_capability(
    record: PluginRecord, context: PluginContext, params: Mapping[str, Any]
) -> dict[str, Any]:
    label = "provide_capability"
    name = _text_param(params, "name", label=label)
    provider = _text_param(params, "provider", label=label)
    version = _version_param(params, label=label)
    metadata = _metadata_param(params, label=label)
    context.provide_capability(
        name,
        _worker_function_proxy(record, provider, kind="能力"),
        version=version,
        replace=_bool_param(params, "replace", False, label=label),
        metadata=metadata,
    )
    return {"name": name, "package": record.descriptor.package_id, "version": version, "metadata": metadata or {}}


def build_host_call_handler(record: PluginRecord, context: PluginContext | None = None) -> HostCallHandler:
    """构造绑定记录的宿主调用处理器（每次调用解析当前 ``record.context``）。"""

    def handler(method: str, params: dict[str, Any]) -> Any:
        active = record.context or context
        if active is None:
            raise RuntimeError(f"插件 {record.descriptor.package_id} 上下文不可用，无法执行宿主调用 {method}")
        data_handler = DATA_HOST_HANDLERS.get(method)
        if data_handler is not None:
            return data_handler(record, active, params)
        if method == "emit_event":
            return _handle_emit_event(active, params)
        if method == "register_extension":
            return _handle_register_extension(record, active, params)
        if method == "provide_capability":
            return _handle_provide_capability(record, active, params)
        if method == "register_menu":
            return _handle_register_menu(active, params)
        if method == "register_route":
            return _handle_register_route(record, active, params)
        raise ValueError(f"未知宿主方法 method={method!r}")

    return handler


def bind_host_call_handler(
    record: PluginRecord,
    worker: PersistentPluginWorker,
    context: PluginContext | None = None,
) -> None:
    """把宿主调用处理器绑定到记录当前 worker（load / enable / reload / update 后重新绑定）。"""

    worker.set_host_call_handler(build_host_call_handler(record, context))
