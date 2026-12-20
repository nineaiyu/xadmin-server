#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin runtime ...`` 动作实现：运行时插件列表 / 状态 / 健康 / 启停 / 重载 / 回滚 / 安装升级.

只通过 :class:`devtools.services.plugin_runtime_host.RuntimePluginHost` 读写运行时目录与
状态（默认 ``auto``：DB 控制面可用时用控制面表与代次，否则回落文件状态）。``--json`` 时
stdout 只输出单个合法 JSON，错误与问题码走 stderr；``list`` 为只读命令（不改状态、不加载插件）。

问题码（与统一包协议一致）：``XADM-PKG-301`` 未找到插件、``XADM-PKG-409`` 操作失败 /
目标冲突 / 无可用历史版本、``XADM-PKG-407`` 清理存储 / 卸载确认不匹配、``XADM-PKG-401/402/403``
归档校验失败、``XADM-PKG-203/206/207`` 依赖或兼容问题。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from common.core.package import Problem
from common.core.plugin.storage import get_storage_backend, validate_collection_name
from devtools.services.plugin_audit import record_plugin_audit
from devtools.services.plugin_runtime_host import RuntimePluginHost

from .output import (
    CliResult,
    format_problem,
    format_table,
    payload_error_lines,
    problem_dicts_to_lines,
    problem_to_dict,
    resolve_cli_actor,
)
from .runtime_metrics import run_runtime_metrics
from .runtime_routes import (
    REMOTE_PERSPECTIVE,
    fetch_remote_json,
    remote_error_result,
    resolve_remote_token,
    run_runtime_routes,
)

__all__ = ["run_runtime_command"]

#: 控制面类命令的生效时机（JSON 字段 ``server_apply``）：运行中的服务在下一个轮询周期收敛
SERVER_APPLY_NEXT_POLL = "next-poll"
SERVER_APPLY_NOTE = "以上状态为当前 CLI 进程视角；运行中的服务将在下一个轮询周期生效（未开启热加载轮询时需重启服务）"
PERSPECTIVE = "current-cli-process"
HEALTH_NOTE = (
    "当前 CLI 进程视角（本进程未加载插件时 watching=false / polls=0 为空属正常）；"
    "查看运行中服务请调用 GET /api/xadmin/plugins/health"
)
HEALTH_ENDPOINT = "/api/xadmin/plugins/health"
HEALTH_REMOTE_NOTE = "运行中服务视角（远端只读健康快照；宿主存在插件问题时 ok=false）"


def _host(options: dict[str, Any]) -> RuntimePluginHost:
    raw = str(options.get("dir") or "").strip()
    return RuntimePluginHost(raw or None, state_backend="auto")


def _plugin_table(plugins: list[dict[str, Any]]) -> str:
    columns = ("ID", "版本", "状态", "启用", "可用", "运行时能力", "需重启", "路径", "错误")
    rows = [
        (
            str(item.get("id") or ""),
            str(item.get("version") or "-"),
            str(item.get("state") or "-"),
            "是" if item.get("enabled") else "否",
            "是" if item.get("available") else "否",
            ",".join(str(capability) for capability in item.get("runtime_capabilities") or []) or "-",
            "是" if item.get("requires_restart") else "否",
            str(item.get("path") or "-"),
            str(item.get("error") or "-"),
        )
        for item in plugins
    ]
    return format_table(columns, rows)


def run_list(options: dict[str, Any]) -> CliResult:
    host = _host(options)
    plugins = host.list_plugins()
    problems = [problem_to_dict(item) for item in host.problems]
    payload = {
        "ok": not problems,
        "dir": str(host.root),
        "order": list(host.order),
        "plugins": plugins,
        "problems": problems,
    }
    result = CliResult(payload=payload, exit_code=0 if not problems else 1)
    result.error_lines.extend(problem_dicts_to_lines(problems))
    if options.get("json_output"):
        return result
    result.lines.append(f"[xadmin runtime list] 目录：{host.root}")
    if plugins:
        result.lines.append(_plugin_table(plugins))
        result.lines.append(f"加载顺序：{', '.join(host.order) or '（无）'}")
    else:
        result.lines.append("未发现运行时插件（每个子目录需包含 xadmin.json）")
    return result


def _status_lines(data: dict[str, Any]) -> list[str]:
    plugin = data.get("plugin") or {}
    registered = data.get("registered") or {}
    extensions = data.get("extensions") or []
    lines = [
        f"[xadmin runtime status] {data.get('id')}",
        f"  名称：{data.get('name') or '-'}",
        f"  版本：{data.get('version') or '-'}",
        f"  类型：{data.get('kind') or '-'}",
        f"  路径：{data.get('path') or '-'}",
        f"  状态：{data.get('state') or '-'}（启用：{'是' if data.get('enabled') else '否'}）",
        f"  可用：{'是' if data.get('available') else '否'}",
        f"  运行时能力：{','.join(str(capability) for capability in data.get('runtime_capabilities') or []) or '-'}",
        f"  需重启：{'是' if data.get('requires_restart') else '否'}",
        f"  错误：{data.get('error') or '-'}",
        f"  登记计数：{registered or '-'}",
        f"  扩展贡献：{len(extensions)} 个",
    ]
    for item in extensions:
        lines.append(f"    - {item.get('point_id')} / {item.get('contribution_id')}（优先级 {item.get('priority')}）")
    if plugin and plugin.get("error") and not data.get("error"):
        lines.append(f"  插件错误：{plugin['error']}")
    return lines


def run_status(options: dict[str, Any]) -> CliResult:
    host = _host(options)
    plugin_id = str(options.get("plugin_id") or "")
    data = host.status(plugin_id)
    ok = bool(data.get("ok"))
    result = CliResult(payload=data, exit_code=0 if ok else 1)
    result.error_lines.extend(payload_error_lines(data))
    if not options.get("json_output") and ok:
        result.lines.extend(_status_lines(data))
    return result


def _health_lines(data: dict[str, Any]) -> list[str]:
    counts = data.get("counts") or {}
    lines = [
        f"[xadmin runtime health] 目录：{data.get('root')}（轮询：{'是' if data.get('watching') else '否'}）",
        f"  视角：{data.get('note') or HEALTH_NOTE}（perspective={data.get('perspective') or PERSPECTIVE}）",
        "  插件：总数 {total}，可用 {available}，启用 {enabled}，错误 {errors}".format(
            total=counts.get("total", 0),
            available=counts.get("available", 0),
            enabled=counts.get("enabled", 0),
            errors=counts.get("errors", 0),
        ),
        f"  顺序：{', '.join(data.get('order') or []) or '（无）'}",
    ]
    manager = data.get("manager") or {}
    manager_counts = manager.get("counts") or {}
    lines.append(f"  管理器插件数：{manager_counts.get('total', 0)}")
    watcher = data.get("watcher") or {}
    interval = watcher.get("interval")
    lines.append(
        f"  轮询统计：间隔 {f'{interval}s' if interval is not None else '-'}，"
        f"polls {watcher.get('polls', 0)}，变化 {watcher.get('changes', 0)}，"
        f"重载 {watcher.get('reloads', 0)}，同步 {watcher.get('syncs', 0)}，"
        f"失败 {watcher.get('failures', 0)}"
    )
    return lines


def _health_remote_result(data: dict[str, Any], options: dict[str, Any]) -> CliResult:
    ok = bool(data.get("ok"))
    result = CliResult(payload=data, exit_code=0 if ok else 1)
    result.error_lines.extend(payload_error_lines(data))
    for plugin in data.get("plugins") or []:
        if isinstance(plugin, dict) and plugin.get("error"):
            result.error_lines.append(f"[{plugin.get('id')}] {plugin.get('error')}")
    if not options.get("json_output"):
        result.lines.extend(_health_lines(data))
    return result


def _run_health_remote(options: dict[str, Any]) -> CliResult:
    base = str(options.get("url") or "").strip().rstrip("/")
    base_payload: dict[str, Any] = {
        "perspective": REMOTE_PERSPECTIVE,
        "source_url": base,
        "endpoint": HEALTH_ENDPOINT,
    }
    data, problem = fetch_remote_json(
        base,
        HEALTH_ENDPOINT,
        token=resolve_remote_token(options),
        auth_scheme="Pat",
        auth_hint="；请通过 --token 或环境变量 XADMIN_API_TOKEN 提供 PAT 凭证",
    )
    if problem is not None or data is None:
        fallback = Problem(code="XADM-PKG-439", message="远端健康响应为空", path=f"{base}{HEALTH_ENDPOINT}")
        return remote_error_result(
            problem or fallback, payload=base_payload, json_output=bool(options.get("json_output"))
        )
    payload = {**data, **base_payload, "note": HEALTH_REMOTE_NOTE}
    return _health_remote_result(payload, options)


def run_health(options: dict[str, Any]) -> CliResult:
    if str(options.get("url") or "").strip():
        return _run_health_remote(options)
    host = _host(options)
    data = host.health()
    data["perspective"] = PERSPECTIVE
    data["note"] = HEALTH_NOTE
    return _health_remote_result(data, options)


def _verify_lines(data: dict[str, Any]) -> list[str]:
    lines = [
        f"[xadmin runtime verify] {data.get('package_id')}",
        f"  完整性：{data.get('integrity') or 'skipped'}（策略：{data.get('mode') or '-'}）",
    ]
    for item in data.get("problems") or []:
        if isinstance(item, dict):
            lines.append(f"  [{item.get('code') or ''}] {item.get('message') or ''}")
    return lines


def run_verify(options: dict[str, Any]) -> CliResult:
    """只读复核本地插件目录完整性（不一致退出码非 0；未知插件返回 XADM-PKG-301）。"""

    host = _host(options)
    plugin_id = str(options.get("plugin_id") or "").strip()
    data = host.verify_installation(plugin_id)
    ok = bool(data.get("ok"))
    result = CliResult(payload=data, exit_code=0 if ok else 1)
    result.error_lines.extend(payload_error_lines(data))
    if not options.get("json_output") and ok:
        result.lines.extend(_verify_lines(data))
    return result


def _operation_result(data: dict[str, Any], json_output: bool) -> CliResult:
    ok = bool(data.get("ok"))
    result = CliResult(payload=data, exit_code=0 if ok else 1)
    result.error_lines.extend(payload_error_lines(data))
    if ok:
        # 命令在 CLI 进程内执行完毕即退出：结果里的状态是该进程视角，运行中的服务靠 watcher 轮询收敛
        data["server_apply"] = SERVER_APPLY_NEXT_POLL
    if not json_output and ok:
        plugin = data.get("plugin") or {}
        result.lines.append(
            f"[xadmin runtime {data.get('action')}] {data.get('id')}：状态 {plugin.get('state', '-')}"
            f"（启用：{'是' if plugin.get('enabled') else '否'}，版本 {plugin.get('version', '-')}）"
        )
        result.lines.append(f"  {SERVER_APPLY_NOTE}")
    return result


def _run_lifecycle(action: str, options: dict[str, Any]) -> CliResult:
    host = _host(options)
    plugin_id = str(options.get("plugin_id") or "")
    handler: Callable[..., dict[str, Any]] = getattr(host, action)
    return _operation_result(handler(plugin_id, actor=resolve_cli_actor(options)), bool(options.get("json_output")))


def run_enable(options: dict[str, Any]) -> CliResult:
    return _run_lifecycle("enable", options)


def run_disable(options: dict[str, Any]) -> CliResult:
    return _run_lifecycle("disable", options)


def run_reload(options: dict[str, Any]) -> CliResult:
    return _run_lifecycle("reload", options)


def run_rollback(options: dict[str, Any]) -> CliResult:
    return _run_lifecycle("rollback", options)


def _key_path(options: dict[str, Any]) -> Path | None:
    raw = str(options.get("key") or "").strip()
    return Path(raw) if raw else None


def _trusted_keys_dir(options: dict[str, Any]) -> Path | None:
    raw = str(options.get("trusted_keys") or "").strip()
    return Path(raw) if raw else None


def _signature_policy(options: dict[str, Any]) -> str | None:
    raw = str(options.get("signature_policy") or "").strip()
    return raw or None


def _archive_result(action: str, data: dict[str, Any], json_output: bool) -> CliResult:
    ok = bool(data.get("ok"))
    result = CliResult(payload=data, exit_code=0 if ok else 1)
    result.error_lines.extend(payload_error_lines(data))
    if not json_output and ok:
        plugin = data.get("plugin") or {}
        result.lines.append(
            f"[xadmin runtime {action}] {data.get('package_id')} {data.get('version')} → {data.get('path')}"
        )
        result.lines.append(f"  启用：{'是' if plugin.get('enabled') else '否'}")
        if not plugin.get("enabled"):
            result.lines.append(f"  下一步：python manage.py xadmin runtime enable {data.get('package_id')}")
    return result


def run_install(options: dict[str, Any]) -> CliResult:
    host = _host(options)
    data = host.install_archive(
        str(options.get("archive") or ""),
        enable=bool(options.get("enable")),
        overwrite=bool(options.get("force")),
        key_path=_key_path(options),
        trusted_keys=_trusted_keys_dir(options),
        policy=_signature_policy(options),
        actor=resolve_cli_actor(options),
    )
    return _archive_result("install", data, bool(options.get("json_output")))


def run_upgrade(options: dict[str, Any]) -> CliResult:
    host = _host(options)
    data = host.upgrade_archive(
        str(options.get("archive") or ""),
        key_path=_key_path(options),
        trusted_keys=_trusted_keys_dir(options),
        policy=_signature_policy(options),
        actor=resolve_cli_actor(options),
    )
    return _archive_result("upgrade", data, bool(options.get("json_output")))


def _clear_problem(code: str, message: str, package_id: str) -> dict[str, Any]:
    return problem_to_dict(Problem(code=code, message=message, package=package_id))


def _validate_clear_options(
    package_id: str,
    collection: str | None,
    *,
    dry_run: bool,
    confirm: str,
) -> list[dict[str, Any]]:
    problems: list[dict[str, Any]] = []
    if not package_id:
        return [_clear_problem("XADM-PKG-102", "package id 不能为空", package_id)]
    if collection is not None:
        try:
            validate_collection_name(collection)
        except ValueError as exc:
            problems.append(_clear_problem("XADM-PKG-409", f"collection 不合法：{exc}", package_id))
    if not problems and not dry_run and confirm != package_id:
        problems.append(
            _clear_problem(
                "XADM-PKG-407",
                f"清理存储需要 --confirm {package_id}（或使用 --dry-run 仅统计）",
                package_id,
            )
        )
    return problems


def _run_clear_storage_backend(
    package_id: str,
    collection: str | None,
    *,
    dry_run: bool,
) -> tuple[int, int, list[dict[str, Any]]]:
    try:
        backend = get_storage_backend()
        if dry_run:
            return int(backend.count_package(package_id, collection)), 0, []
        deleted = int(backend.clear_package(package_id, collection))
        return deleted, deleted, []
    except NotImplementedError as exc:
        return 0, 0, [_clear_problem("XADM-PKG-409", f"存储后端不支持按包清理：{exc}", package_id)]
    except Exception as exc:  # noqa: BLE001 后端清理失败转结构化结果
        return 0, 0, [_clear_problem("XADM-PKG-409", f"清理插件存储失败：{exc}", package_id)]


def run_clear_storage(options: dict[str, Any]) -> CliResult:
    """清理运行时插件持久化存储（允许插件目录已不存在；非 dry-run 需精确 --confirm）。"""

    package_id = str(options.get("plugin_id") or "").strip()
    raw_collection = options.get("collection")
    collection = str(raw_collection) if raw_collection is not None else None
    dry_run = bool(options.get("dry_run"))
    confirm = str(options.get("confirm") or "").strip()
    problems = _validate_clear_options(package_id, collection, dry_run=dry_run, confirm=confirm)
    matched = 0
    deleted = 0
    if not problems:
        matched, deleted, problems = _run_clear_storage_backend(package_id, collection, dry_run=dry_run)
    payload = {
        "ok": not problems,
        "action": "clear-storage",
        "package_id": package_id,
        "collection": collection,
        "dry_run": dry_run,
        "matched": matched,
        "deleted": deleted,
        "problems": problems,
    }
    result = CliResult(payload=payload, exit_code=0 if payload["ok"] else 1)
    result.error_lines.extend(problem_dicts_to_lines(problems))
    if payload["ok"] and not dry_run:
        record_plugin_audit(
            "clear-storage",
            package_id,
            state="cleared",
            detail={"collection": collection, "matched": matched, "deleted": deleted},
            actor=resolve_cli_actor(options),
        )
    if payload["ok"] and not options.get("json_output"):
        scope = f"集合 {collection}" if collection else "全部集合"
        if dry_run:
            result.lines.append(f"[xadmin runtime clear-storage] {package_id}（{scope}）：dry-run 命中 {matched} 条")
        else:
            result.lines.append(f"[xadmin runtime clear-storage] {package_id}（{scope}）：已清理 {deleted} 条")
    return result


def _remove_confirmation_problem(package_id: str, confirm: str) -> dict[str, Any] | None:
    if not package_id:
        return _clear_problem("XADM-PKG-102", "package id 不能为空", package_id)
    if confirm != package_id:
        return _clear_problem("XADM-PKG-407", f"卸载插件需要 --confirm {package_id}", package_id)
    return None


def run_remove(options: dict[str, Any]) -> CliResult:
    """卸载运行时插件（删除本地目录 / 历史 / 启用意图 / 安装记录 / 制品；需精确 --confirm）。"""

    package_id = str(options.get("plugin_id") or "").strip()
    confirm = str(options.get("confirm") or "").strip()
    problem = _remove_confirmation_problem(package_id, confirm)
    if problem is not None:
        payload = {
            "ok": False,
            "action": "remove",
            "package_id": package_id,
            "problems": [problem],
        }
        result = CliResult(payload=payload, exit_code=1)
        result.error_lines.extend(problem_dicts_to_lines([problem]))
        return result
    data = _host(options).remove_archive(package_id)
    ok = bool(data.get("ok"))
    payload = {**data, "action": "remove", "package_id": package_id}
    result = CliResult(payload=payload, exit_code=0 if ok else 1)
    result.error_lines.extend(payload_error_lines(payload))
    raw_problems = payload.get("problems")
    problems = list(raw_problems) if isinstance(raw_problems, list) else []
    record_plugin_audit(
        "remove",
        package_id,
        state="removed" if ok else "failed",
        error=str(payload.get("error") or ""),
        detail={"source": "cli", "ok": ok, "problems": problems},
        actor=resolve_cli_actor(options),
    )
    if ok and not options.get("json_output"):
        result.lines.append(f"[xadmin runtime remove] {package_id}：已卸载（目录 / 历史 / 状态 / 记录 / 制品）")
    return result


_HANDLERS: dict[str, Callable[[dict[str, Any]], CliResult]] = {
    "list": run_list,
    "status": run_status,
    "health": run_health,
    "verify": run_verify,
    "routes": run_runtime_routes,
    "metrics": run_runtime_metrics,
    "enable": run_enable,
    "disable": run_disable,
    "reload": run_reload,
    "rollback": run_rollback,
    "install": run_install,
    "upgrade": run_upgrade,
    "clear-storage": run_clear_storage,
    "remove": run_remove,
}


def run_runtime_command(action: str, options: dict[str, Any]) -> CliResult:
    """按 action 分发 ``runtime`` 子命令并返回统一结果对象。"""

    handler = _HANDLERS.get(action)
    if handler is None:
        from common.core.package import Problem

        problem = Problem(code="XADM-PKG-001", message=f"未知子命令：{action}")
        return CliResult(
            payload={"ok": False, "problems": [problem_to_dict(problem)]},
            error_lines=[format_problem(problem)],
            exit_code=2,
        )
    return handler(options)
