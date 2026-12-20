#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin runtime routes`` 只读动作：输出当前 CLI 进程内 runtime 路由表快照或远端服务路由表.

- 不带 ``--url``：仅读取进程级 :class:`RuntimeRouteRegistry`（不访问数据库、不改状态、不加载插件）；
  ``--json`` 时载荷为 ``{"ok": true, "routes": [...], "perspective": ..., "note": ...}``，每条含
  pattern / methods / package_id / name / requires_auth / public / permission / metadata。
- 带 ``--url <base_url>``：标准库 ``urllib`` GET ``<base_url>/api/xadmin/plugins/routes``
  （DRF 登录认证 / PAT，Header ``Authorization: Pat <token>``；令牌优先 ``--token`` >
  环境变量 ``XADMIN_API_TOKEN``），返回远端载荷并附 ``perspective: "server"`` /
  ``source_url`` / ``endpoint``；HTTP 4xx/5xx / 连接失败 / 非法 JSON 返回
  ``XADM-PKG-439`` 与非零退出码。
"""

from __future__ import annotations

import http.client
import json
import os
import urllib.error
import urllib.request
from typing import Any

from common.core.package import Problem
from common.core.plugin.routes import describe_runtime_routes

from .output import CliResult, format_problem, format_table, problem_to_dict

__all__ = [
    "API_TOKEN_ENV",
    "DEFAULT_REMOTE_TIMEOUT_SECONDS",
    "PERSPECTIVE",
    "REMOTE_PERSPECTIVE",
    "ROUTES_NOTE",
    "ROUTES_REMOTE_NOTE",
    "fetch_remote_json",
    "fetch_remote_text",
    "remote_error_result",
    "resolve_remote_token",
    "run_runtime_routes",
]

PERSPECTIVE = "current-cli-process"
REMOTE_PERSPECTIVE = "server"
ROUTES_NOTE = "当前 CLI 进程视角（本进程未加载插件时为空属正常）；查看运行中服务请调用 GET /api/xadmin/plugins/routes"
ROUTES_REMOTE_NOTE = "运行中服务视角（远端只读快照，不加载插件、不改状态）"
ROUTES_ENDPOINT = "/api/xadmin/plugins/routes"
API_TOKEN_ENV = "XADMIN_API_TOKEN"
DEFAULT_REMOTE_TIMEOUT_SECONDS = 10.0
REMOTE_PROBLEM_CODE = "XADM-PKG-439"
_MAX_ERROR_DETAIL = 300


def _routes_table(routes: list[dict[str, Any]]) -> str:
    columns = ("PACKAGE", "METHODS", "PATTERN", "NAME", "鉴权", "公开", "权限点")
    rows = [
        (
            str(item.get("package_id") or "-"),
            ",".join(str(method) for method in item.get("methods") or []) or "*",
            str(item.get("pattern") or "-"),
            str(item.get("name") or "-"),
            "是" if item.get("requires_auth") else "否",
            "是" if item.get("public") else "否",
            str(item.get("permission") or "-"),
        )
        for item in routes
    ]
    return format_table(columns, rows)


def resolve_remote_token(options: dict[str, Any], *, env_names: tuple[str, ...] = (API_TOKEN_ENV,)) -> str:
    """远端令牌：显式 ``--token`` > 首个非空环境变量（默认 ``XADMIN_API_TOKEN``）。"""

    explicit = str(options.get("token") or "").strip()
    if explicit:
        return explicit
    for name in env_names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def _remote_problem(message: str, url: str) -> Problem:
    return Problem(code=REMOTE_PROBLEM_CODE, message=message, path=url)


def _response_detail(raw: bytes) -> str:
    """从远端错误响应提取可读详情（统一响应壳 ``detail`` / ``problems`` 或纯文本片段）。"""

    text = raw.decode("utf-8", errors="replace").strip() if raw else ""
    try:
        parsed = json.loads(text) if text else None
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        detail = parsed.get("detail") or parsed.get("message") or parsed.get("error")
        if not detail and isinstance(parsed.get("problems"), list):
            problems = [item for item in parsed["problems"] if isinstance(item, dict)]
            if problems:
                detail = "; ".join(str(item.get("message") or "") for item in problems if item.get("message"))
        if detail:
            text = str(detail)
    return text[:_MAX_ERROR_DETAIL]


def _http_problem(
    url: str,
    status: int,
    raw: bytes,
    *,
    auth_hint: str,
) -> Problem:
    detail = _response_detail(raw)
    suffix = f"：{detail}" if detail else ""
    if status == 401:
        return _remote_problem(f"远端鉴权失败（HTTP 401）{suffix}{auth_hint}", url)
    if status == 403:
        return _remote_problem(f"远端拒绝访问（HTTP 403）{suffix}{auth_hint}", url)
    return _remote_problem(f"远端请求失败（HTTP {status}）{suffix}", url)


def _open_remote(
    base_url: str,
    endpoint: str,
    *,
    token: str = "",
    auth_scheme: str = "Pat",
    accept: str = "application/json",
    auth_hint: str = "",
    timeout: float = DEFAULT_REMOTE_TIMEOUT_SECONDS,
) -> tuple[bytes | None, Problem | None]:
    """GET 远端端点并返回响应字节；连接 / HTTP 错误统一转 ``XADM-PKG-439`` 问题。"""

    base = str(base_url or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        return None, _remote_problem(f"--url 需以 http:// 或 https:// 开头：{base or '（空）'}", base)
    url = f"{base}{endpoint}"
    headers = {"Accept": accept}
    if token:
        headers["Authorization"] = f"{auth_scheme} {token}"
    request = urllib.request.Request(url, method="GET", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", None) or response.getcode() or 0)
            raw = response.read()
    except urllib.error.HTTPError as exc:
        try:
            raw_error = exc.read()
        except OSError:
            raw_error = b""
        return None, _http_problem(url, int(exc.code), raw_error, auth_hint=auth_hint)
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, TimeoutError):
            return None, _remote_problem(f"请求远端服务超时（>{timeout}s）：{url}", url)
        return None, _remote_problem(f"无法连接远端服务：{url}（{reason}）", url)
    except TimeoutError:
        return None, _remote_problem(f"请求远端服务超时（>{timeout}s）：{url}", url)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return None, _remote_problem(f"远端请求失败：{url}（{exc}）", url)
    if status < 200 or status >= 300:
        return None, _remote_problem(f"远端请求失败（HTTP {status}）：{url}", url)
    return raw, None


def _unwrap_payload(data: Any, url: str) -> tuple[dict[str, Any] | None, Problem | None]:
    if not isinstance(data, dict):
        return None, _remote_problem(f"远端响应格式非法（顶层必须是 JSON 对象）：{url}", url)
    if "data" in data and "code" in data and isinstance(data.get("data"), dict):
        code = data.get("code")
        if code not in (1000, None):
            detail = str(data.get("detail") or data.get("message") or f"code={code}")
            return None, _remote_problem(f"远端接口返回业务失败：{detail}", url)
        return dict(data["data"]), None
    return data, None


def fetch_remote_json(
    base_url: str,
    endpoint: str,
    *,
    token: str = "",
    auth_scheme: str = "Pat",
    auth_hint: str = "",
    timeout: float = DEFAULT_REMOTE_TIMEOUT_SECONDS,
) -> tuple[dict[str, Any] | None, Problem | None]:
    """GET 远端 JSON 端点并解包统一响应壳；失败返回结构化 ``XADM-PKG-439`` 问题。"""

    base = str(base_url or "").strip().rstrip("/")
    url = f"{base}{endpoint}"
    raw, problem = _open_remote(
        base_url,
        endpoint,
        token=token,
        auth_scheme=auth_scheme,
        accept="application/json",
        auth_hint=auth_hint,
        timeout=timeout,
    )
    if problem is not None or raw is None:
        return None, problem
    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else None
    except (UnicodeDecodeError, ValueError) as exc:
        return None, _remote_problem(f"远端响应不是合法 JSON（HTTP 200）：{url}（{exc}）", url)
    return _unwrap_payload(parsed, url)


def fetch_remote_text(
    base_url: str,
    endpoint: str,
    *,
    token: str = "",
    auth_scheme: str = "Bearer",
    accept: str = "text/plain",
    auth_hint: str = "",
    timeout: float = DEFAULT_REMOTE_TIMEOUT_SECONDS,
) -> tuple[str | None, Problem | None]:
    """GET 远端文本端点（Prometheus 指标）；失败返回结构化 ``XADM-PKG-439`` 问题。"""

    raw, problem = _open_remote(
        base_url,
        endpoint,
        token=token,
        auth_scheme=auth_scheme,
        accept=accept,
        auth_hint=auth_hint,
        timeout=timeout,
    )
    if problem is not None or raw is None:
        return None, problem
    try:
        return raw.decode("utf-8"), None
    except UnicodeDecodeError as exc:
        base = str(base_url or "").strip().rstrip("/")
        return None, _remote_problem(f"远端响应无法按 UTF-8 解码：{base}{endpoint}（{exc}）", f"{base}{endpoint}")


def remote_error_result(
    problem: Problem,
    *,
    payload: dict[str, Any],
    json_output: bool = False,
) -> CliResult:
    """远端失败统一结果：载荷含 problems / perspective / source_url / endpoint，诊断走 stderr。"""

    body = {**payload, "ok": False, "problems": [problem_to_dict(problem)]}
    result = CliResult(payload=body, error_lines=[format_problem(problem)], exit_code=1)
    if not json_output:
        result.lines = []
    return result


def _remote_routes(options: dict[str, Any]) -> CliResult:
    base = str(options.get("url") or "").strip().rstrip("/")
    base_payload: dict[str, Any] = {
        "perspective": REMOTE_PERSPECTIVE,
        "source_url": base,
        "endpoint": ROUTES_ENDPOINT,
    }
    token = resolve_remote_token(options)
    data, problem = fetch_remote_json(
        base,
        ROUTES_ENDPOINT,
        token=token,
        auth_scheme="Pat",
        auth_hint="；请通过 --token 或环境变量 XADMIN_API_TOKEN 提供 PAT 凭证",
    )
    if problem is not None or data is None:
        result = remote_error_result(
            problem or _remote_problem("远端路由响应为空", f"{base}{ROUTES_ENDPOINT}"),
            payload=base_payload,
            json_output=bool(options.get("json_output")),
        )
        return result
    routes = data.get("routes")
    if not isinstance(routes, list):
        result = remote_error_result(
            _remote_problem(f"远端路由响应缺少 routes 数组：{base}{ROUTES_ENDPOINT}", f"{base}{ROUTES_ENDPOINT}"),
            payload=base_payload,
            json_output=bool(options.get("json_output")),
        )
        return result
    payload = {
        "ok": True,
        "routes": routes,
        **base_payload,
        "note": ROUTES_REMOTE_NOTE,
    }
    result = CliResult(payload=payload, exit_code=0)
    if options.get("json_output"):
        return result
    result.lines.append(f"[xadmin runtime routes] 共 {len(routes)} 条（远端：{base}{ROUTES_ENDPOINT}）")
    if routes:
        result.lines.append(_routes_table(routes))
    else:
        result.lines.append("远端服务未登记任何 runtime 路由")
    return result


def run_runtime_routes(options: dict[str, Any]) -> CliResult:
    """返回 runtime 路由表只读快照（本地进程或 ``--url`` 远端服务；文本表或 ``--json`` 载荷）。"""

    if str(options.get("url") or "").strip():
        return _remote_routes(options)
    routes = describe_runtime_routes()
    result = CliResult(
        payload={"ok": True, "routes": routes, "perspective": PERSPECTIVE, "note": ROUTES_NOTE},
        exit_code=0,
    )
    if options.get("json_output"):
        return result
    result.lines.append(f"[xadmin runtime routes] 共 {len(routes)} 条（{ROUTES_NOTE}）")
    if routes:
        result.lines.append(_routes_table(routes))
    else:
        result.lines.append("当前进程未登记任何 runtime 路由")
    return result
