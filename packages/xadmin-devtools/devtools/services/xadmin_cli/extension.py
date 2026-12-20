#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin extension`` 子命令参数注册与动作实现（runtime 扩展离线发布 / 托管 CLI）.

命令形态::

    xadmin extension list    [--dir <extensions_dir>] [--json]
    xadmin extension verify  <built_dir> [--trusted-keys <dir>]
        [--signature-policy signed-only|allow-unsigned] [--json]
    xadmin extension install <built_dir> [--dir <extensions_dir>] [--force]
        [--trusted-keys <dir>] [--signature-policy signed-only|allow-unsigned] [--json]
    xadmin extension remove  <id> [--version <v>] [--dir <extensions_dir>] [--json]
    xadmin extension pack    <built_dir> --output <zip> [--trusted-keys <dir>]
        [--signature-policy signed-only|allow-unsigned] [--json]
    xadmin extension publish <built_dir> --url <host_base_url> [--token <bearer_token>] [--force]
        [--trusted-keys <dir>] [--signature-policy signed-only|allow-unsigned] [--json]

``--dir`` 省略时使用 ``<BASE_DIR>/extensions``；``--trusted-keys`` 省略时读
``<BASE_DIR>/extensions/trusted_keys/*.pub``；``--signature-policy`` 省略时按
``trust_store.package_signature_policy()`` 解析。``publish`` 令牌优先级：显式 ``--token`` >
环境变量 ``XADMIN_EXT_PUBLISH_TOKEN``（推荐用环境变量，避免进程列表可见）；本地网络 / 响应
失败问题码 ``XADM-PKG-437``（远端返回的问题码原样保留）。``--json`` 时 stdout 只输出单个
合法 JSON，错误与问题码走 stderr，退出码 0 / 1（未知子命令 2）。
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from common.core.package import Problem
from devtools.services.extensions_install import (
    ExtensionInstallResult,
    ExtensionRemoveResult,
    install_built_extension,
    list_installed_extensions,
    remove_extension,
)
from devtools.services.extensions_package import ExtensionVerifyResult, verify_built_extension
from devtools.services.extensions_publish import (
    ExtensionPackResult,
    ExtensionPublishResult,
    pack_extension,
    publish_extension,
)
from devtools.services.extensions_store import EXTENSIONS_DIR_NAME
from devtools.services.plugin_audit import record_extension_audit

from .output import CliResult, format_problem, format_table, problem_to_dict, resolve_cli_actor

__all__ = ["register_extension_parsers", "run_extension_command"]

_DIR_HELP = "扩展根目录（默认 <BASE_DIR>/extensions）"
_TRUSTED_KEYS_HELP = "可信公钥目录（*.pub，默认 <BASE_DIR>/extensions/trusted_keys）"
_POLICY_HELP = "签名策略（默认按 XADMIN_PACKAGE_SIGNATURE_POLICY / 运行环境解析）"
PUBLISH_TOKEN_ENV = "XADMIN_EXT_PUBLISH_TOKEN"


def _add_dir(parser: Any) -> None:
    parser.add_argument("--dir", default="", help=_DIR_HELP)


def _add_trust_options(parser: Any) -> None:
    parser.add_argument("--trusted-keys", default=None, dest="trusted_keys", help=_TRUSTED_KEYS_HELP)
    parser.add_argument(
        "--signature-policy",
        default=None,
        dest="signature_policy",
        choices=("signed-only", "allow-unsigned"),
        help=_POLICY_HELP,
    )


def register_extension_parsers(groups: Any, add_json_flag: Callable[[Any], None]) -> None:
    """向 ``xadmin`` 命令注册 ``extension`` 子命令组。"""

    parser = groups.add_parser(
        "extension",
        help="runtime 扩展：list / verify / install / remove / pack / publish（离线产物校验、托管与远端发布）",
    )
    actions = parser.add_subparsers(dest="action", required=True, metavar="<action>")
    list_parser = actions.add_parser("list", help="列出已安装 runtime 扩展与信任状态")
    _add_dir(list_parser)
    list_parser.add_argument("--trusted-keys", default=None, dest="trusted_keys", help=_TRUSTED_KEYS_HELP)
    add_json_flag(list_parser)
    verify_parser = actions.add_parser("verify", help="校验 runtime 扩展构建产物（清单 / 哈希 / 签名）")
    verify_parser.add_argument("built_dir", metavar="built_dir", help="构建产物目录（含 xadmin.extension.json）")
    _add_trust_options(verify_parser)
    add_json_flag(verify_parser)
    install_parser = actions.add_parser("install", help="校验并安装构建产物到扩展目录（同版本需 --force）")
    install_parser.add_argument("built_dir", metavar="built_dir", help="构建产物目录（含 xadmin.extension.json）")
    _add_dir(install_parser)
    install_parser.add_argument("--force", action="store_true", help="同版本已存在时覆盖")
    install_parser.add_argument("--actor", default="", help="审计操作者（默认 XADMIN_CLI_ACTOR 或 cli）")
    _add_trust_options(install_parser)
    add_json_flag(install_parser)
    remove_parser = actions.add_parser("remove", help="移除指定版本或该 id 全部扩展")
    remove_parser.add_argument("extension_id", metavar="id", help="runtime 扩展 id")
    remove_parser.add_argument("--version", default=None, help="只移除指定版本（省略则移除该 id 全部版本）")
    remove_parser.add_argument("--actor", default="", help="审计操作者（默认 XADMIN_CLI_ACTOR 或 cli）")
    _add_dir(remove_parser)
    add_json_flag(remove_parser)
    pack_parser = actions.add_parser("pack", help="校验构建产物并打包为可上传 zip（布局 <id>/<version>/...）")
    pack_parser.add_argument("built_dir", metavar="built_dir", help="构建产物目录（含 xadmin.extension.json）")
    pack_parser.add_argument("--output", required=True, help="输出的 zip 归档路径")
    _add_trust_options(pack_parser)
    add_json_flag(pack_parser)
    publish_parser = actions.add_parser("publish", help="校验打包并上传到远端扩展管理端点")
    publish_parser.add_argument("built_dir", metavar="built_dir", help="构建产物目录（含 xadmin.extension.json）")
    publish_parser.add_argument("--url", required=True, help="远端站点根地址（如 https://xadmin.example.com）")
    publish_parser.add_argument(
        "--token",
        default="",
        help="Bearer 访问令牌（不推荐：进程列表可见；优先用环境变量 XADMIN_EXT_PUBLISH_TOKEN；显式 --token 优先）",
    )
    publish_parser.add_argument("--force", action="store_true", help="远端同版本已存在时覆盖")
    _add_trust_options(publish_parser)
    add_json_flag(publish_parser)


def _extensions_dir(options: dict[str, Any]) -> Path:
    raw = str(options.get("dir") or "").strip()
    if raw:
        return Path(raw).expanduser()
    from django.conf import settings

    return Path(str(settings.BASE_DIR)) / EXTENSIONS_DIR_NAME


def _trusted_keys_dir(options: dict[str, Any]) -> Path | None:
    raw = str(options.get("trusted_keys") or "").strip()
    return Path(raw) if raw else None


def _signature_policy(options: dict[str, Any]) -> str | None:
    raw = str(options.get("signature_policy") or "").strip()
    return raw or None


def _problem_dicts(problems: tuple[Problem, ...]) -> list[dict[str, str]]:
    return [problem_to_dict(item) for item in problems]


def _error_lines(problems: tuple[Problem, ...]) -> list[str]:
    return [format_problem(item) for item in problems]


def _verify_payload(result: ExtensionVerifyResult) -> dict[str, Any]:
    return {
        "ok": result.ok,
        "action": "verify",
        "id": result.extension_id,
        "version": result.version,
        "path": str(result.built_dir),
        "manifest_path": str(result.manifest_path),
        "signed": result.signed,
        "trust": result.trust,
        "policy": result.policy,
        "checked_files": len(result.files),
        "files": dict(result.files),
        "warnings": list(result.warnings),
        "problems": _problem_dicts(result.problems),
    }


def run_verify(options: dict[str, Any]) -> CliResult:
    result = verify_built_extension(
        str(options.get("built_dir") or ""),
        trusted_keys=_trusted_keys_dir(options),
        policy=_signature_policy(options),
    )
    payload = _verify_payload(result)
    cli = CliResult(payload=payload, exit_code=0 if result.ok else 1)
    cli.error_lines.extend(_error_lines(result.problems))
    if not options.get("json_output"):
        if result.ok:
            cli.lines.append(
                f"[xadmin extension verify] {result.extension_id}@{result.version} 通过"
                f"（信任：{result.trust}，策略：{result.policy}，文件 {len(result.files)} 个）"
            )
        else:
            cli.lines.append(f"[xadmin extension verify] 校验失败：{result.built_dir}")
        for warning in result.warnings:
            cli.lines.append(f"  告警：{warning}")
    return cli


def _install_payload(result: ExtensionInstallResult, extensions_dir: Path) -> dict[str, Any]:
    return {
        "ok": result.ok,
        "action": "install",
        "id": result.extension_id,
        "version": result.version,
        "path": result.path,
        "manifest_path": result.manifest_path,
        "dir": str(extensions_dir),
        "trust": result.trust,
        "signed": result.signed,
        "policy": result.policy,
        "warnings": list(result.warnings),
        "problems": _problem_dicts(result.problems),
    }


def run_install(options: dict[str, Any]) -> CliResult:
    extensions_dir = _extensions_dir(options)
    result = install_built_extension(
        str(options.get("built_dir") or ""),
        extensions_dir=extensions_dir,
        force=bool(options.get("force")),
        trusted_keys=_trusted_keys_dir(options),
        policy=_signature_policy(options),
    )
    record_extension_audit(
        "extension-install",
        result.extension_id,
        version=result.version,
        ok=result.ok,
        error=result.problems[0].message if result.problems else "",
        detail={
            "source": "cli",
            "dir": str(extensions_dir),
            "path": result.path,
            "trust": result.trust,
            "signed": result.signed,
            "policy": result.policy,
            "warnings": list(result.warnings),
            "problems": _problem_dicts(result.problems),
        },
        actor=resolve_cli_actor(options),
    )
    payload = _install_payload(result, extensions_dir)
    cli = CliResult(payload=payload, exit_code=0 if result.ok else 1)
    cli.error_lines.extend(_error_lines(result.problems))
    if not options.get("json_output") and result.ok:
        cli.lines.append(f"[xadmin extension install] {result.extension_id}@{result.version} → {result.path}")
        for warning in result.warnings:
            cli.lines.append(f"  告警：{warning}")
    return cli


def _extension_table(entries: list[dict[str, Any]]) -> str:
    columns = ("ID", "版本", "信任", "已信任", "签名", "布局", "路径")
    rows = [
        (
            str(item.get("id") or ""),
            str(item.get("version") or "-"),
            str(item.get("trust") or "-"),
            "是" if item.get("trusted") else "否",
            "是" if item.get("signed") else "否",
            str(item.get("layout") or "-"),
            str(item.get("path") or "-"),
        )
        for item in entries
    ]
    return format_table(columns, rows)


def run_list(options: dict[str, Any]) -> CliResult:
    extensions_dir = _extensions_dir(options)
    entries = list_installed_extensions(extensions_dir, trusted_keys_dir=_trusted_keys_dir(options))
    payload = {
        "ok": True,
        "action": "list",
        "dir": str(extensions_dir),
        "count": len(entries),
        "extensions": entries,
        "problems": [],
    }
    cli = CliResult(payload=payload, exit_code=0)
    if not options.get("json_output"):
        cli.lines.append(f"[xadmin extension list] 目录：{extensions_dir}")
        if entries:
            cli.lines.append(_extension_table(entries))
        else:
            cli.lines.append("未发现已安装的 runtime 扩展")
    return cli


def _remove_payload(result: ExtensionRemoveResult, extensions_dir: Path) -> dict[str, Any]:
    return {
        "ok": result.ok,
        "action": "remove",
        "id": result.extension_id,
        "version": result.version,
        "path": result.path,
        "removed": list(result.removed),
        "dir": str(extensions_dir),
        "problems": _problem_dicts(result.problems),
    }


def run_remove(options: dict[str, Any]) -> CliResult:
    extensions_dir = _extensions_dir(options)
    version = str(options.get("version") or "").strip() or None
    result = remove_extension(
        str(options.get("extension_id") or ""),
        extensions_dir=extensions_dir,
        version=version,
    )
    record_extension_audit(
        "extension-remove",
        result.extension_id,
        version=result.version,
        ok=result.ok,
        error=result.problems[0].message if result.problems else "",
        detail={
            "source": "cli",
            "dir": str(extensions_dir),
            "path": result.path,
            "removed": list(result.removed),
            "problems": _problem_dicts(result.problems),
        },
        actor=resolve_cli_actor(options),
    )
    payload = _remove_payload(result, extensions_dir)
    cli = CliResult(payload=payload, exit_code=0 if result.ok else 1)
    cli.error_lines.extend(_error_lines(result.problems))
    if not options.get("json_output") and result.ok:
        target = f"{result.extension_id}@{result.version}" if result.version else result.extension_id
        cli.lines.append(f"[xadmin extension remove] {target} → {', '.join(result.removed)}")
    return cli


def _pack_payload(result: ExtensionPackResult) -> dict[str, Any]:
    return {
        "ok": result.ok,
        "action": "pack",
        "id": result.extension_id,
        "version": result.version,
        "path": result.built_dir,
        "output": result.output,
        "files": result.files,
        "signed": result.signed,
        "trust": result.trust,
        "policy": result.policy,
        "warnings": list(result.warnings),
        "problems": _problem_dicts(result.problems),
    }


def run_pack(options: dict[str, Any]) -> CliResult:
    result = pack_extension(
        str(options.get("built_dir") or ""),
        str(options.get("output") or ""),
        trusted_keys=_trusted_keys_dir(options),
        policy=_signature_policy(options),
    )
    cli = CliResult(payload=_pack_payload(result), exit_code=0 if result.ok else 1)
    cli.error_lines.extend(_error_lines(result.problems))
    if not options.get("json_output") and result.ok:
        cli.lines.append(f"[xadmin extension pack] {result.extension_id}@{result.version} → {result.output}")
    return cli


def _publish_payload(result: ExtensionPublishResult) -> dict[str, Any]:
    return {
        "ok": result.ok,
        "action": "publish",
        "id": result.extension_id,
        "version": result.version,
        "url": result.url,
        "status": result.status,
        "path": result.path,
        "trust": result.trust,
        "signed": result.signed,
        "policy": result.policy,
        "warnings": list(result.warnings),
        "problems": _problem_dicts(result.problems),
        "response": result.response,
    }


def _publish_token(options: dict[str, Any]) -> str:
    explicit = str(options.get("token") or "").strip()
    return explicit or os.environ.get(PUBLISH_TOKEN_ENV, "").strip()


def run_publish(options: dict[str, Any]) -> CliResult:
    result = publish_extension(
        str(options.get("built_dir") or ""),
        url=str(options.get("url") or ""),
        token=_publish_token(options),
        force=bool(options.get("force")),
        trusted_keys=_trusted_keys_dir(options),
        policy=_signature_policy(options),
    )
    cli = CliResult(payload=_publish_payload(result), exit_code=0 if result.ok else 1)
    cli.error_lines.extend(_error_lines(result.problems))
    if not options.get("json_output") and result.ok:
        cli.lines.append(
            f"[xadmin extension publish] {result.extension_id}@{result.version} → {result.url}（HTTP {result.status}）"
        )
    return cli


_HANDLERS: dict[str, Callable[[dict[str, Any]], CliResult]] = {
    "list": run_list,
    "verify": run_verify,
    "install": run_install,
    "remove": run_remove,
    "pack": run_pack,
    "publish": run_publish,
}


def run_extension_command(action: str, options: dict[str, Any]) -> CliResult:
    """按 action 分发 ``extension`` 子命令并返回统一结果对象。"""

    handler = _HANDLERS.get(action)
    if handler is None:
        problem = Problem(code="XADM-PKG-001", message=f"未知子命令：{action}")
        return CliResult(
            payload={"ok": False, "problems": [problem_to_dict(problem)]},
            error_lines=[format_problem(problem)],
            exit_code=2,
        )
    return handler(options)
