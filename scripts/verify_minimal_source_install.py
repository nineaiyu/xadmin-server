#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""最小核心源码树真实安装闭环冒烟脚本。

前置：已有可启动的最小核心导出目录（``export_minimal_source.py`` 产物），已按说明配置
隔离数据库 / Redis 并执行 ``uv sync --all-groups``；已用 ``build_official_plugin_sources.py``
生成官方源码插件归档目录（含 ``index.json``）。

脚本在指定最小树中依次：
1. 用 dry-run 依赖闭包解析安装顺序，逐个真实执行 ``xadmin plugin install``；
2. 校验后端 / 前端落位、config.yml 启用项与台账；
3. 对指定官方包（默认 ``ldap``，不存在时取首个包）执行 remove -> stub/配置/前端/台账校验 -> reinstall；
4. 输出 JSON 汇总。

脚本只操作 ``--minimal-dir`` 指定的树，不访问开发栈，也不修改仓库源码。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import yaml


class VerifyError(RuntimeError):
    """验证前置缺失或安装闭环断言失败。"""


def load_entries(archives_dir: Path) -> list[dict[str, Any]]:
    index_path = archives_dir / "index.json"
    if not index_path.is_file():
        raise VerifyError(f"归档目录缺少 index.json：{archives_dir}")
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise VerifyError(f"index.json 无法解析：{exc}") from exc
    entries = index.get("packages")
    if not isinstance(entries, list) or not entries:
        raise VerifyError("index.json 缺少非空 packages 列表")
    resolved: list[dict[str, Any]] = []
    root = archives_dir.resolve()
    for entry in entries:
        relative = Path(str(entry.get("path") or ""))
        archive = (archives_dir / relative).resolve()
        if archive != root and root not in archive.parents:
            raise VerifyError(f"归档路径逃出归档目录：{relative}")
        if not archive.is_file():
            raise VerifyError(f"归档文件不存在：{archive}")
        resolved.append({**entry, "resolved_archive": archive})
    return resolved


def _parse_payload(stdout: str, command: list[str]) -> dict[str, Any]:
    text = str(stdout or "").strip()
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise VerifyError(f"命令输出不是单一 JSON：{' '.join(command)}\n{text[:800]}") from exc
    if not isinstance(payload, dict):
        raise VerifyError(f"命令输出 JSON 顶层不是对象：{' '.join(command)}")
    return payload


def run_xadmin(
    python: str,
    server_dir: Path,
    args: list[str],
    *,
    require_ok: bool = True,
) -> dict[str, Any]:
    cmd = [python, "manage.py", "xadmin", *args, "--json"]
    env = dict(os.environ)
    env.pop("DJANGO_SETTINGS_MODULE", None)
    result = subprocess.run(cmd, cwd=str(server_dir), capture_output=True, text=True, check=False, env=env, timeout=600)
    try:
        payload = _parse_payload(result.stdout, cmd)
    except VerifyError:
        if result.returncode != 0:
            raise VerifyError(
                f"命令失败且 stdout 无 JSON（退出码 {result.returncode}）：{' '.join(cmd)}\n"
                f"stderr:\n{(result.stderr or '')[-2000:]}"
            ) from None
        raise
    if require_ok and (result.returncode != 0 or payload.get("ok") is False):
        raise VerifyError(
            f"命令未成功（退出码 {result.returncode}）：{' '.join(cmd)}\n"
            f"problems={payload.get('problems')}\nerror={payload.get('error')}\n"
            f"stderr:\n{(result.stderr or '')[-2000:]}"
        )
    return payload


def _verify_installed_state(
    *,
    server_dir: Path,
    client_dir: Path,
    entry: dict[str, Any],
    payload: dict[str, Any],
) -> None:
    package_id = str(entry["package_id"])
    backend_rel = str(payload.get("backend_path") or "")
    if not backend_rel or not (server_dir / backend_rel).is_dir():
        raise VerifyError(f"{package_id} 后端落位缺失：{backend_rel!r}")
    frontend_rel = str(payload.get("frontend_path") or "")
    if entry.get("frontend", {}).get("included") and not (client_dir / frontend_rel).is_dir():
        raise VerifyError(f"{package_id} 前端落位缺失：{frontend_rel!r}")
    config = yaml.safe_load((server_dir / "config.yml").read_text(encoding="utf-8")) or {}
    if package_id in (config.get("PACKAGE_DISABLE") or []):
        raise VerifyError(f"{package_id} 仍在 PACKAGE_DISABLE 中")
    enabled = set(config.get("MODULE_ENABLE") or [])
    missing_modules = set(payload.get("modules") or []) - enabled
    if missing_modules:
        raise VerifyError(f"{package_id} 模块未启用：{sorted(missing_modules)}")
    ledger_path = server_dir / "plugins" / ".xadmin-plugins.json"
    if not ledger_path.is_file():
        raise VerifyError("安装台账 plugins/.xadmin-plugins.json 不存在")
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    if package_id not in (ledger.get("plugins") or {}):
        raise VerifyError(f"{package_id} 未写入安装台账")


def install_all(
    *,
    python: str,
    server_dir: Path,
    client_dir: Path,
    archives_dir: Path,
) -> list[dict[str, Any]]:
    pending = load_entries(archives_dir)
    installed: list[dict[str, Any]] = []
    while pending:
        progressed = False
        for entry in list(pending):
            archive = str(entry["resolved_archive"])
            dry = run_xadmin(
                python,
                server_dir,
                [
                    "plugin",
                    "install",
                    archive,
                    "--server-dir",
                    str(server_dir),
                    "--client-dir",
                    str(client_dir),
                    "--dry-run",
                ],
                require_ok=False,
            )
            if not dry.get("ok") or dry.get("missing_packages"):
                continue
            payload = run_xadmin(
                python,
                server_dir,
                ["plugin", "install", archive, "--server-dir", str(server_dir), "--client-dir", str(client_dir)],
            )
            _verify_installed_state(server_dir=server_dir, client_dir=client_dir, entry=entry, payload=payload)
            installed.append(
                {"package_id": entry["package_id"], "dist": entry.get("dist"), "version": payload.get("version")}
            )
            pending.remove(entry)
            progressed = True
            break
        if not progressed:
            ids = [str(item["package_id"]) for item in pending]
            raise VerifyError(f"依赖闭包无法继续安装，剩余包：{ids}")
    return installed


def remove_and_reinstall(
    *,
    python: str,
    server_dir: Path,
    client_dir: Path,
    entries: list[dict[str, Any]],
    package_id: str,
) -> dict[str, Any]:
    entry = next((item for item in entries if str(item["package_id"]) == package_id), None)
    if entry is None:
        entry = entries[0]
        package_id = str(entry["package_id"])
    archive = str(entry["resolved_archive"])
    ledger_path = server_dir / "plugins" / ".xadmin-plugins.json"
    before = json.loads(ledger_path.read_text(encoding="utf-8")).get("plugins", {}).get(package_id, {})
    frontend_rel = str(before.get("frontend_path") or "")
    backend_rel = str(before.get("backend_path") or "")
    removed = run_xadmin(
        python,
        server_dir,
        [
            "plugin",
            "remove",
            package_id,
            "--confirm",
            package_id,
            "--server-dir",
            str(server_dir),
            "--client-dir",
            str(client_dir),
        ],
    )
    config = yaml.safe_load((server_dir / "config.yml").read_text(encoding="utf-8")) or {}
    if package_id not in (config.get("PACKAGE_DISABLE") or []):
        raise VerifyError(f"{package_id} 卸载后未写回 PACKAGE_DISABLE")
    if entry.get("frontend", {}).get("included") and frontend_rel and (client_dir / frontend_rel).exists():
        raise VerifyError(f"{package_id} 卸载后前端目录仍存在：{frontend_rel}")
    if backend_rel:
        backend_dir = server_dir / backend_rel
        files = [item.relative_to(backend_dir).as_posix() for item in backend_dir.rglob("*") if item.is_file()]
        if files != ["xadmin.json"] and not any(item.endswith("/xadmin.json") for item in files):
            raise VerifyError(f"{package_id} 卸载后未恢复官方包清单存根：{files[:5]}")
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    if package_id in (ledger.get("plugins") or {}):
        raise VerifyError(f"{package_id} 卸载后仍在安装台账中")
    reinstalled = run_xadmin(
        python,
        server_dir,
        ["plugin", "install", archive, "--server-dir", str(server_dir), "--client-dir", str(client_dir)],
    )
    _verify_installed_state(server_dir=server_dir, client_dir=client_dir, entry=entry, payload=reinstalled)
    return {
        "package_id": package_id,
        "removed": removed.get("ok") is True,
        "reinstalled": reinstalled.get("ok") is True,
    }


def verify(args: argparse.Namespace) -> dict[str, Any]:
    minimal_dir = Path(args.minimal_dir).expanduser().resolve()
    server_dir = minimal_dir / "xadmin-server"
    client_dir = minimal_dir / "xadmin-client"
    archives_dir = Path(args.archives_dir).expanduser().resolve()
    if not server_dir.is_dir() or not client_dir.is_dir():
        raise VerifyError(f"最小核心目录需包含 xadmin-server 与 xadmin-client：{minimal_dir}")
    python = args.python or str(server_dir / ".venv" / "bin" / "python")
    if not Path(python).is_file():
        raise VerifyError(f"未找到最小树 Python 解释器：{python}（可用 --python 指定）")
    entries = load_entries(archives_dir)
    installed = install_all(python=python, server_dir=server_dir, client_dir=client_dir, archives_dir=archives_dir)
    roundtrip = None
    if not args.skip_remove:
        roundtrip = remove_and_reinstall(
            python=python,
            server_dir=server_dir,
            client_dir=client_dir,
            entries=entries,
            package_id=args.remove_package,
        )
    ledger = json.loads((server_dir / "plugins" / ".xadmin-plugins.json").read_text(encoding="utf-8"))
    return {
        "ok": True,
        "minimal_dir": str(minimal_dir),
        "archives_dir": str(archives_dir),
        "installed": installed,
        "total_installed": len(installed),
        "ledger_total": len(ledger.get("plugins") or {}),
        "remove_reinstall": roundtrip,
        "problems": [],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="最小核心源码树官方源码插件安装闭环冒烟")
    parser.add_argument("--minimal-dir", required=True, help="最小核心导出目录（含 xadmin-server / xadmin-client）")
    parser.add_argument(
        "--archives-dir", required=True, help="build_official_plugin_sources.py 输出目录（含 index.json）"
    )
    parser.add_argument("--python", default="", help="最小树 Python（默认 <minimal>/xadmin-server/.venv/bin/python）")
    parser.add_argument("--remove-package", default="ldap", help="执行卸载/重装的官方包 id（默认 ldap）")
    parser.add_argument("--skip-remove", action="store_true", help="跳过卸载/重装检查")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)
    try:
        payload = verify(args)
    except VerifyError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"安装闭环通过：{payload['total_installed']} 个包，台账 {payload['ledger_total']} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
