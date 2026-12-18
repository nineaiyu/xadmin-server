#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件宿主安装级矩阵：在真实宿主镜像容器中安装 ``.xadminpkg`` 并采集证据。

用法::

    python scripts/run_plugin_host_matrix.py \\
        --host-images registry.example.com/xadmin-server:5.1.0,registry.example.com/xadmin-server:5.1.1 \\
        --package /path/matrix-demo.xadminpkg --public-key /path/signing.pub \\
        --incompatible-package /path/matrix-demo-incompatible.xadminpkg --json

    python scripts/run_plugin_host_matrix.py --image repo:tag=5.1.0 --image repo:tag=5.1.1 ...

每个宿主版本都会：在测试栈 PG 创建独立库（测后 DROP）、启动唯一命名的临时容器
（``xadmin-verify-matrix-*``，默认接入测试栈网络）、挂载临时 ``config.yml`` 与离线包，
执行 ``migrate`` / ``load_init_json``，探测 ``xadmin`` 插件命令并执行
``runtime install`` / ``package grant`` / ``runtime status|health|verify`` 与不兼容包拒绝验证。
容器、临时目录与独立库无论成败都会清理（``--keep`` 可保留现场排查）。
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from plugin_host_matrix_common import (  # noqa: E402
    DEFAULT_NETWORK,
    DEFAULT_PG_CONTAINER,
    DEFAULT_PG_HOST,
    DEFAULT_PG_PORT,
    DEFAULT_PG_USER,
    DEFAULT_REDIS_HOST,
    DEFAULT_REDIS_PORT,
    WORK_MOUNT,
    HostPlan,
    build_host_plans,
    create_database,
    docker_inspect_env,
    drop_database,
    evaluate_outcome,
    exec_host,
    host_record,
    json_step,
    parse_host_image_specs,
    probe_host_version,
    read_archive_manifest,
    remove_container,
    render_host_config,
    sanitize_tail,
    start_container,
    xadmin_args,
)


def _attempt_incompatible(container: str, key_args: Sequence[str], *, timeout: int) -> dict[str, Any]:
    """尝试安装不兼容包，预期在清单校验阶段被拒。"""

    raw = exec_host(
        container,
        xadmin_args("runtime", "install", f"{WORK_MOUNT}/incompatible.xadminpkg", *key_args, "--json"),
        timeout=timeout,
    )
    step = json_step(raw)
    payload = step.get("payload") or {}
    codes = [str(item.get("code", "")) for item in payload.get("problems", []) if isinstance(item, dict)]
    return {
        "checked": True,
        "rejected": (not raw["ok"]) and not payload.get("ok", False),
        "returncode": raw["returncode"],
        "problem_codes": codes,
        "error": step["error"],
    }


def _attempt_plugin_commands(
    container: str,
    *,
    package_id: str,
    public_key: bool,
    incompatible_package: bool,
    grant_permissions: Sequence[str],
    timeout: int,
) -> dict[str, Any]:
    """执行插件 CLI 探测与安装 / 授权 / 状态 / 健康 / 完整性 / 不兼容拒绝。"""

    key_args = ["--key", f"{WORK_MOUNT}/signing.pub"] if public_key else []
    probe = exec_host(container, xadmin_args("--help"), timeout=min(timeout, 60))
    probe_text = sanitize_tail(probe["stderr"] or probe["stdout"], 400)
    available = bool(probe["ok"] and "runtime" in probe["stdout"])
    record: dict[str, Any] = {
        "plugin_cli": {"available": available, "returncode": probe["returncode"], "message": probe_text},
        "incompatible": {"checked": False, "rejected": None, "reason": ""},
        "install": {"ok": False, "returncode": None, "payload": None, "error": ""},
        "grants": {"ok": None, "payload": None, "error": ""},
        "enable": {"ok": False, "payload": None, "error": ""},
        "status": {"ok": False, "payload": None, "error": ""},
        "health": {"ok": False, "payload": None, "error": ""},
        "verify": {"ok": False, "payload": None, "error": ""},
    }
    if available and incompatible_package:
        record["incompatible"] = _attempt_incompatible(container, key_args, timeout=timeout)
    install_cmd = xadmin_args("runtime", "install", f"{WORK_MOUNT}/package.xadminpkg", *key_args, "--json")
    record["install"] = json_step(exec_host(container, install_cmd, timeout=timeout))
    if available and grant_permissions:
        grant_cmd = xadmin_args(
            "package",
            "grant",
            package_id,
            *grant_permissions,
            "--actor",
            "matrix-verify",
            "--reason",
            "安装级矩阵实测授权",
            "--json",
        )
        record["grants"] = json_step(exec_host(container, grant_cmd, timeout=timeout))
    if available:
        enable_cmd = xadmin_args("runtime", "enable", package_id, "--json")
        record["enable"] = json_step(exec_host(container, enable_cmd, timeout=timeout))
    for key, command in (
        ("status", xadmin_args("runtime", "status", package_id, "--json")),
        ("health", xadmin_args("runtime", "health", "--json")),
        ("verify", xadmin_args("runtime", "verify", package_id, "--json")),
    ):
        record[key] = json_step(exec_host(container, command, timeout=timeout))
    return record


def _write_host_config(plan: HostPlan, context: dict[str, Any], work_root: Path) -> Path:
    config_path = work_root / f"config-{plan.slug}.yml"
    config_text = render_host_config(
        plan,
        db_password=context["db_password"],
        secret_key=secrets.token_hex(32),
        captcha_secret=secrets.token_hex(24),
        pg_host=context["pg_host"],
        pg_port=context["pg_port"],
        pg_user=context["pg_user"],
        redis_host=context["redis_host"],
        redis_port=context["redis_port"],
    )
    config_path.write_text(config_text, encoding="utf-8")
    os.chmod(config_path, 0o644)
    return config_path


def _step_result(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": result["ok"],
        "returncode": result["returncode"],
        "error": "" if result["ok"] else sanitize_tail(result["stderr"] or result["stdout"], 400),
    }


def run_host(
    plan: HostPlan,
    context: dict[str, Any],
    *,
    manifest: dict[str, Any],
    grant_permissions: Sequence[str],
    timeout: int,
    keep: bool,
) -> dict[str, Any]:
    """执行单个宿主版本的完整矩阵步骤（保证容器 / 独立库清理）。"""

    has_incompatible = context["incompatible_path"] is not None
    record = host_record(plan, manifest, incompatible_package=has_incompatible)
    work_root = context["work_root"]
    config_path = work_root / f"config-{plan.slug}.yml"
    try:
        config_path = _write_host_config(plan, context, work_root)
        db_result = create_database(context["pg_container"], plan.database)
        if not db_result["ok"]:
            record["errors"].append(f"创建独立库失败：{db_result['stderr']}")
            return record
        started = start_container(
            plan,
            config_path=config_path,
            package_path=context["package_path"],
            public_key_path=context["public_key_path"],
            incompatible_path=context["incompatible_path"],
            network=context["network"],
        )
        if not started["ok"]:
            record["errors"].append(f"启动宿主容器失败：{started['stderr']}")
            return record
        record["host_version"] = probe_host_version(plan.container, timeout)
        migrate = exec_host(plan.container, ["python", "manage.py", "migrate", "--noinput"], timeout=timeout)
        record["migrate"] = _step_result(migrate)
        load = exec_host(plan.container, ["python", "manage.py", "load_init_json"], timeout=timeout)
        record["load_init_json"] = _step_result(load)
        plugin = _attempt_plugin_commands(
            plan.container,
            package_id=context["package_id"],
            public_key=context["public_key_path"] is not None,
            incompatible_package=has_incompatible,
            grant_permissions=grant_permissions,
            timeout=timeout,
        )
        record.update(plugin)
        if not record["plugin_cli"]["available"]:
            record["errors"].append("宿主镜像缺少 xadmin 插件命令（runtime install / verify 不可用）")
            record["incompatible"]["reason"] = "宿主缺少 xadmin 命令，无法执行容器内不兼容拒绝验证"
        record["outcome"] = evaluate_outcome(record, incompatible_package=has_incompatible)
        if record["outcome"] == "failed" and not record["errors"]:
            record["errors"].append("插件安装 / 启用 / 健康 / 完整性检查未全部通过")
        return record
    finally:
        if keep:
            record["kept"] = {"container": plan.container, "database": plan.database, "config": str(config_path)}
        else:
            remove_container(plan.container)
            drop_database(context["pg_container"], plan.database)


def _build_context(args: argparse.Namespace) -> dict[str, Any]:
    package_path = Path(args.package).expanduser().resolve()
    if not package_path.is_file():
        raise ValueError(f"离线包不存在：{package_path}")
    public_key_path = Path(args.public_key).expanduser().resolve() if args.public_key else None
    if public_key_path is not None and not public_key_path.is_file():
        raise ValueError(f"公钥文件不存在：{public_key_path}")
    incompatible_path = Path(args.incompatible_package).expanduser().resolve() if args.incompatible_package else None
    if incompatible_path is not None and not incompatible_path.is_file():
        raise ValueError(f"不兼容包不存在：{incompatible_path}")
    manifest = read_archive_manifest(package_path)
    package_id = str(manifest.get("id") or "").strip()
    if not package_id:
        raise ValueError("归档清单缺少 id")
    permissions = [str(item) for item in manifest.get("permissions") or [] if str(item).strip()]
    if args.grant_permissions == "auto":
        grants = permissions
    elif args.grant_permissions:
        grants = [item.strip() for item in args.grant_permissions.split(",") if item.strip()]
    else:
        grants = []
    env = docker_inspect_env(args.pg_container)
    return {
        "package_path": package_path,
        "public_key_path": public_key_path,
        "incompatible_path": incompatible_path,
        "manifest": manifest,
        "package_id": package_id,
        "grant_permissions": grants,
        "db_password": env.get("POSTGRES_PASSWORD", ""),
        "pg_user": args.pg_user or env.get("POSTGRES_USER", DEFAULT_PG_USER),
        "pg_host": args.pg_host,
        "pg_port": args.pg_port,
        "pg_container": args.pg_container,
        "redis_host": args.redis_host,
        "redis_port": args.redis_port,
        "network": args.network,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="插件宿主安装级矩阵（真实镜像容器 + 独立测试库）")
    parser.add_argument(
        "--host-images", action="append", default=[], help="逗号分隔宿主镜像（repo:tag 或 repo:tag=version）"
    )
    parser.add_argument(
        "--image", action="append", default=[], dest="images", help="宿主镜像 repo:tag=version（可重复）"
    )
    parser.add_argument("--package", required=True, help="待安装 .xadminpkg 路径")
    parser.add_argument("--public-key", default="", help="Ed25519 公钥文件（挂载为 /work/signing.pub）")
    parser.add_argument("--incompatible-package", default="", help="预期被拒的不兼容 .xadminpkg 路径")
    parser.add_argument(
        "--grant-permissions", default="auto", help="安装后授权权限（逗号分隔；auto=取清单声明；空=跳过）"
    )
    parser.add_argument("--network", default=DEFAULT_NETWORK, help=f"容器接入网络（默认 {DEFAULT_NETWORK}）")
    parser.add_argument(
        "--pg-container", default=DEFAULT_PG_CONTAINER, help=f"测试栈 PG 容器（默认 {DEFAULT_PG_CONTAINER}）"
    )
    parser.add_argument("--pg-host", default=DEFAULT_PG_HOST, help=f"容器内 PG 主机名（默认 {DEFAULT_PG_HOST}）")
    parser.add_argument(
        "--pg-port", type=int, default=DEFAULT_PG_PORT, help=f"容器内 PG 端口（默认 {DEFAULT_PG_PORT}）"
    )
    parser.add_argument("--pg-user", default="", help="PG 用户（默认取测试容器环境 POSTGRES_USER）")
    parser.add_argument(
        "--redis-host", default=DEFAULT_REDIS_HOST, help=f"容器内 Redis 主机名（默认 {DEFAULT_REDIS_HOST}）"
    )
    parser.add_argument(
        "--redis-port", type=int, default=DEFAULT_REDIS_PORT, help=f"容器内 Redis 端口（默认 {DEFAULT_REDIS_PORT}）"
    )
    parser.add_argument("--timeout", type=int, default=300, help="单步容器命令超时秒数（默认 300）")
    parser.add_argument("--keep", action="store_true", help="保留容器 / 独立库 / 临时配置现场（默认清理）")
    parser.add_argument("--json", action="store_true", help="输出 JSON 证据（stdout 只含一个 JSON 文档）")
    return parser


def _render_text(payload: dict[str, Any]) -> str:
    lines = [
        f"插件宿主安装级矩阵：包 {payload['package']['id']} {payload['package']['version']}（host {payload['package']['host']}）",
        f"结果：{payload['summary']['ok']} 通过 / {payload['summary']['host_unsupported']} 宿主不支持 / {payload['summary']['failed']} 失败",
    ]
    for host in payload["hosts"]:
        lines.append(
            f"- {host['expected_version']}（{host['image']}）：outcome={host['outcome']}，"
            f"实际版本={host['host_version'] or '-'}，migrate={host['migrate']['ok']}，"
            f"load_init_json={host['load_init_json']['ok']}，插件CLI={host['plugin_cli']['available']}，"
            f"install={host['install']['ok']}，enable={host['enable']['ok']}，"
            f"health={host['health']['ok']}，verify={host['verify']['ok']}，"
            f"不兼容拒绝={host['incompatible']['rejected']}"
        )
        for error in host["errors"]:
            lines.append(f"  ! {error}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        plans = build_host_plans(parse_host_image_specs(args.host_images, args.images))
        context = _build_context(args)
    except ValueError as exc:
        print(f"[run_plugin_host_matrix] 参数错误：{exc}", file=sys.stderr)
        return 2
    work_root = Path(tempfile.mkdtemp(prefix="xadmin-plugin-matrix-"))
    os.chmod(work_root, 0o755)
    context["work_root"] = work_root
    manifest = context["manifest"]
    hosts: list[dict[str, Any]] = []
    try:
        for plan in plans:
            hosts.append(
                run_host(
                    plan,
                    context,
                    manifest=manifest,
                    grant_permissions=context["grant_permissions"],
                    timeout=args.timeout,
                    keep=args.keep,
                )
            )
    finally:
        if not args.keep:
            shutil.rmtree(work_root, ignore_errors=True)
    summary = {
        "ok": sum(1 for item in hosts if item["outcome"] == "ok"),
        "host_unsupported": sum(1 for item in hosts if item["outcome"] == "host_unsupported"),
        "failed": sum(1 for item in hosts if item["outcome"] == "failed"),
        "total": len(hosts),
    }
    incompatible_manifest = None
    if context["incompatible_path"] is not None:
        try:
            incompatible_manifest = read_archive_manifest(context["incompatible_path"])
        except ValueError as exc:
            incompatible_manifest = {"error": str(exc)}
    payload = {
        "ok": bool(hosts) and all(item["outcome"] == "ok" for item in hosts),
        "package": {
            "path": str(context["package_path"]),
            "id": context["package_id"],
            "version": manifest.get("version"),
            "host": manifest.get("host"),
            "permissions": manifest.get("permissions") or [],
        },
        "incompatible_package": incompatible_manifest,
        "summary": summary,
        "hosts": hosts,
        "kept": args.keep,
        "work_root": str(work_root) if args.keep else "",
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(_render_text(payload))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
