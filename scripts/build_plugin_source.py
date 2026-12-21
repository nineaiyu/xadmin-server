#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""把官方包后端源码与 client 扩展源码合成「源码插件归档」供 ``xadmin plugin install`` 使用.

归档根目录布局（与第三方源码插件一致）::

    pyproject.toml
    <app>/xadmin.json + 源码
    frontend/                 # 可选：客户端 src/extensions/<ext>/ 原样放入

用法::

    python scripts/build_plugin_source.py --package packages/xadmin-market --output /tmp/xadmin-market-src.zip
    python scripts/build_plugin_source.py --package packages/xadmin-market --output /tmp/xadmin-market-src.tar.gz --client-dir ../xadmin-client --json

脚本独立运行（不依赖 Django settings / 数据库）；默认 zip，输出名以 ``.tar.gz`` / ``.tgz`` 结尾时生成 tar.gz。
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
for _import_path in (str(REPO_ROOT), str(REPO_ROOT / "packages" / "xadmin-common")):
    if _import_path not in sys.path:
        sys.path.insert(0, _import_path)

from common.core.package import (  # noqa: E402
    PackageManifest,
    PackageManifestError,
    load_package_manifest,
    validate_package_manifest,
)

SKIP_NAMES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".venv",
        "node_modules",
        "dist",
        "build",
        ".DS_Store",
        ".idea",
        ".vscode",
    }
)


def _host_version() -> str:
    path = REPO_ROOT / "server" / "const.py"
    try:
        match = re.search(r'(?m)^VERSION\s*=\s*["\']([^"\']+)["\']', path.read_text(encoding="utf-8"))
    except OSError:
        return ""
    return match.group(1).strip() if match else ""


def _sdk_backend_version() -> str:
    path = REPO_ROOT / "packages" / "xadmin-common" / "common" / "plugin_sdk.py"
    try:
        match = re.search(r'(?m)^PLUGIN_SDK_VERSION\s*=\s*["\']([^"\']+)["\']', path.read_text(encoding="utf-8"))
    except OSError:
        return ""
    return match.group(1).strip() if match else ""


def _ignore(_directory: str, names: list[str]) -> set[str]:
    return {
        name
        for name in names
        if name in SKIP_NAMES or name.endswith(".egg-info") or name.endswith(".pyc") or name == "frontend"
    }


def _resolve_client_root(root: Path, explicit: str) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get("XADMIN_CLIENT_DIR", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return (root / ".." / "xadmin-client").resolve()


def _frontend_source(package_dir: Path, manifest: PackageManifest, client_root: Path, explicit: str) -> Path | None:
    direct = package_dir / "frontend"
    if direct.is_dir():
        return direct
    extension = manifest.frontend.extensions.strip()
    if not extension:
        return None
    client = Path(explicit).expanduser().resolve() if explicit else client_root
    candidate = client / "src" / "extensions" / extension
    if not candidate.is_dir():
        raise SystemExit(
            f"清单声明 frontend.extensions={extension}，但找不到前端扩展目录：{candidate}"
            f"（检查 --client-dir 或 XADMIN_CLIENT_DIR）"
        )
    return candidate


def _archive_files(staging: Path) -> list[tuple[str, bytes]]:
    files: list[tuple[str, bytes]] = []
    for path in sorted(staging.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        files.append((path.relative_to(staging).as_posix(), path.read_bytes()))
    return files


def _write_zip(output: Path, files: list[tuple[str, bytes]]) -> None:
    with zipfile.ZipFile(output, "w") as archive:
        for relative, data in files:
            info = zipfile.ZipInfo(relative, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100644 & 0xFFFF) << 16
            archive.writestr(info, data)


def _write_tar_gz(output: Path, files: list[tuple[str, bytes]]) -> None:
    with output.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w") as archive:
            for relative, data in files:
                info = tarfile.TarInfo(relative)
                info.size = len(data)
                info.mode = 0o644
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                archive.addfile(info, io.BytesIO(data))


def _write_archive_atomic(output_path: Path, files: list[tuple[str, bytes]]) -> None:
    lower = output_path.name.lower()
    if lower.endswith((".tar.gz", ".tgz")):
        writer = _write_tar_gz
    elif lower.endswith(".zip"):
        writer = _write_zip
    else:
        raise SystemExit("输出文件扩展名需为 .zip / .tar.gz / .tgz")
    fd, temp_name = tempfile.mkstemp(prefix=f".{output_path.name}.", suffix=".tmp", dir=output_path.parent)
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        writer(temp_path, files)
        os.replace(temp_path, output_path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def build_source_archive(
    *,
    package_dir: Path,
    output: Path,
    client_dir: str = "",
    force: bool = False,
) -> dict[str, Any]:
    package_root = Path(package_dir).expanduser().resolve()
    if not package_root.is_dir():
        raise SystemExit(f"包目录不存在：{package_root}")
    try:
        manifest = load_package_manifest(package_root)
    except PackageManifestError as exc:
        raise SystemExit(f"读取包清单失败：[{exc.code}] {exc}") from exc
    problems = validate_package_manifest(
        manifest,
        host_version=_host_version(),
        sdk_backend_version=_sdk_backend_version(),
    )
    errors = [item for item in problems if item.severity != "warning"]
    if errors:
        raise SystemExit("；".join(f"[{item.code}] {item.message}" for item in errors))
    client_root = _resolve_client_root(REPO_ROOT, client_dir)
    frontend = _frontend_source(package_root, manifest, client_root, client_dir)
    output_path = Path(output).expanduser().resolve()
    if output_path.exists() and output_path.is_dir():
        raise SystemExit(f"输出路径是目录，需提供归档文件路径：{output_path}")
    if output_path.exists() and not force:
        raise SystemExit(f"输出已存在（加 --force 覆盖）：{output_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="xadmin-plugin-source-") as temp_dir:
        staging = Path(temp_dir) / "plugin"
        shutil.copytree(package_root, staging, ignore=_ignore, symlinks=False, dirs_exist_ok=True)
        if frontend is not None:
            shutil.copytree(frontend, staging / "frontend", ignore=_ignore, symlinks=False, dirs_exist_ok=True)
        files = _archive_files(staging)
        if not files:
            raise SystemExit("插件目录为空，无法归档")
        _write_archive_atomic(output_path, files)
    digest = hashlib.sha256(output_path.read_bytes()).hexdigest()
    sidecar = output_path.with_name(output_path.name + ".sha256")
    sidecar.write_text(f"{digest}  {output_path.name}\n", encoding="utf-8")
    return {
        "ok": True,
        "package_id": manifest.id,
        "version": manifest.version,
        "output": str(output_path),
        "sha256": digest,
        "sha256_file": str(sidecar),
        "files": [relative for relative, _data in files],
        "frontend_included": frontend is not None,
        "frontend_source": str(frontend) if frontend is not None else "",
        "problems": [],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建 xadmin 源码插件归档（后端 + client 扩展源码）")
    parser.add_argument("--package", required=True, help="官方包分发根目录（含 pyproject.toml 与 <app>/xadmin.json）")
    parser.add_argument("--output", required=True, help="输出归档路径（.zip / .tar.gz / .tgz）")
    parser.add_argument(
        "--client-dir", default="", help="xadmin-client 目录（默认 XADMIN_CLIENT_DIR 或同级 xadmin-client）"
    )
    parser.add_argument("--force", action="store_true", help="覆盖已存在的输出文件")
    parser.add_argument("--json", action="store_true", dest="json_output", help="以 JSON 输出结果")
    args = parser.parse_args(argv)
    try:
        payload = build_source_archive(
            package_dir=Path(args.package),
            output=Path(args.output),
            client_dir=args.client_dir,
            force=bool(args.force),
        )
    except SystemExit as exc:
        if args.json_output:
            print(json.dumps({"ok": False, "error": str(exc), "problems": []}, ensure_ascii=False, indent=2))
            return 1
        print(str(exc), file=sys.stderr)
        return 1
    if args.json_output:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"[build_plugin_source] {payload['package_id']} {payload['version']} → {payload['output']}")
        print(f"  sha256: {payload['sha256']}")
        print(f"  files: {len(payload['files'])}；frontend: {payload['frontend_source'] or '无'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
