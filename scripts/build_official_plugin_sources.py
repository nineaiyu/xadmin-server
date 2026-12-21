#!/usr/bin/env python
"""批量构建全部「可选官方源码插件包」归档与汇总索引。

输出目录布局（确定性、无时间戳）::

    <output-dir>/
      index.json
      <dist>/<dist>-src.zip
      <dist>/<dist>-src.zip.sha256

包清单来源：``PACKAGE_PROFILES["minimal"]`` 的可选官方包 id 与
``release_pypi_artifacts.PACKAGE_SPECS`` 的官方分发包规格，不另存硬编码清单。

用法::

    python scripts/build_official_plugin_sources.py --output-dir /tmp/xadmin-official-plugin-sources --force --json
    python scripts/build_official_plugin_sources.py --output-dir /tmp/xadmin-official-plugin-sources --format tar.gz

脚本独立运行（不依赖 Django settings / 数据库）；单个归档与
``scripts/build_plugin_source.py`` 使用同一归档器与确定性约定。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent
for _import_path in (str(SCRIPTS_DIR), str(REPO_ROOT), str(REPO_ROOT / "packages" / "xadmin-common")):
    if _import_path not in sys.path:
        sys.path.insert(0, _import_path)

from build_plugin_source import (  # noqa: E402
    _host_version,
    _sdk_backend_version,
    build_source_archive,
)
from release_pypi_artifacts import PACKAGE_SPECS, PackageSpec  # noqa: E402

from common.core.package import (  # noqa: E402
    ASSEMBLY_OPTIONAL,
    PACKAGE_PROFILES,
    PackageManifest,
    PackageManifestError,
    load_package_manifest,
    validate_package_manifest,
)

OPTIONAL_PACKAGE_PROFILE = "minimal"
FORMAT_EXTENSIONS = {"zip": "zip", "tar.gz": "tar.gz", "tgz": "tgz"}


def _normalize_format(value: str) -> str:
    normalized = str(value).strip().lower().lstrip(".")
    if normalized not in FORMAT_EXTENSIONS:
        allowed = ", ".join(FORMAT_EXTENSIONS)
        raise SystemExit(f"不支持的归档格式：{value!r}（可选：{allowed}）")
    return normalized


def _specs_by_package_id() -> dict[str, PackageSpec]:
    specs: dict[str, PackageSpec] = {}
    for spec in PACKAGE_SPECS.values():
        if spec.version_kind != "xadmin_json":
            continue
        for package in spec.packages:
            specs.setdefault(package, spec)
    return specs


def _manifest_problems(
    package_id: str,
    spec: PackageSpec,
    manifest: PackageManifest,
    host_version: str,
    sdk_version: str,
) -> list[str]:
    problems: list[str] = []
    if manifest.id != package_id:
        problems.append(f"可选官方包 {package_id} 清单 id 不一致：{manifest.id!r}")
    if manifest.kind != "official":
        problems.append(f"可选官方包 {package_id} 清单 kind 应为 official，实际 {manifest.kind!r}")
    if manifest.backend.assembly != ASSEMBLY_OPTIONAL:
        problems.append(
            f"可选官方包 {package_id} 清单 backend.assembly 应为 {ASSEMBLY_OPTIONAL}，"
            f"实际 {manifest.backend.assembly!r}"
        )
    validation = validate_package_manifest(
        manifest,
        host_version=host_version,
        sdk_backend_version=sdk_version,
    )
    for item in validation:
        if item.severity != "warning":
            problems.append(f"可选官方包 {package_id}（{spec.name}）清单校验失败：[{item.code}] {item.message}")
    return problems


def _optional_package_entries() -> tuple[list[dict[str, Any]], list[str]]:
    """按 profile + 发布规格解析可选官方包，并预校验所有清单，不遗漏缺包。"""
    expected_ids = list(PACKAGE_PROFILES[OPTIONAL_PACKAGE_PROFILE])
    specs = _specs_by_package_id()
    host_version = _host_version()
    sdk_version = _sdk_backend_version()
    entries: list[dict[str, Any]] = []
    problems: list[str] = []
    seen_dists: set[str] = set()
    for package_id in expected_ids:
        spec = specs.get(package_id)
        if spec is None:
            problems.append(f"可选官方包 {package_id} 缺少发布规格（scripts/release_pypi_artifacts.py::PACKAGE_SPECS）")
            continue
        if spec.name in seen_dists:
            problems.append(f"可选官方包 {package_id} 的分发名重复：{spec.name}")
            continue
        seen_dists.add(spec.name)
        manifest_path = REPO_ROOT / spec.member_dir / package_id / "xadmin.json"
        if not manifest_path.is_file():
            problems.append(
                f"可选官方包 {package_id} 缺少清单：{spec.member_dir}/{package_id}/xadmin.json（分发 {spec.name}）"
            )
            continue
        try:
            manifest = load_package_manifest(manifest_path)
        except PackageManifestError as exc:
            problems.append(f"读取可选官方包 {package_id} 清单失败：[{exc.code}] {exc}")
            continue
        problems.extend(_manifest_problems(package_id, spec, manifest, host_version, sdk_version))
        entries.append(
            {
                "package_id": manifest.id,
                "version": manifest.version,
                "dist": spec.name,
                "app": manifest.backend.apps[0] if manifest.backend.apps else spec.import_package,
                "apps": list(spec.packages),
                "member_dir": spec.member_dir,
            }
        )
    return sorted(entries, key=lambda item: str(item["dist"])), problems


def _frontend_descriptor(member_dir: str, manifest: PackageManifest, payload: dict[str, Any]) -> dict[str, Any]:
    included = bool(payload.get("frontend_included"))
    extensions = manifest.frontend.extensions.strip()
    source = ""
    if included:
        if (REPO_ROOT / member_dir / "frontend").is_dir():
            source = f"{member_dir}/frontend"
        elif extensions:
            source = f"src/extensions/{extensions}"
    return {"included": included, "extensions": extensions, "source": source}


def _build_one(
    item: dict[str, Any],
    staging_dir: Path,
    extension: str,
    client_dir: str,
    format_name: str,
    host_version: str,
    sdk_version: str,
) -> dict[str, Any]:
    dist = str(item["dist"])
    package_dir = REPO_ROOT / str(item["member_dir"])
    target_dir = staging_dir / dist
    target_dir.mkdir(parents=True, exist_ok=False)
    archive_path = target_dir / f"{dist}-src.{extension}"
    try:
        payload = build_source_archive(
            package_dir=package_dir,
            output=archive_path,
            client_dir=client_dir,
            force=True,
        )
    except SystemExit as exc:
        raise SystemExit(f"构建 {dist} 失败：{exc}") from exc
    manifest = load_package_manifest(package_dir / str(item["package_id"]) / "xadmin.json")
    return {
        "package_id": item["package_id"],
        "version": item["version"],
        "dist": dist,
        "app": item["app"],
        "apps": item["apps"],
        "member_dir": item["member_dir"],
        "frontend": _frontend_descriptor(str(item["member_dir"]), manifest, payload),
        "sha256": payload["sha256"],
        "path": f"{dist}/{archive_path.name}",
        "sha256_file": f"{dist}/{archive_path.name}.sha256",
        "format": format_name,
        "file_count": len(payload["files"]),
        "archive_bytes": archive_path.stat().st_size,
        "host_version": host_version,
        "sdk_version": sdk_version,
    }


def _preflight_output_root(output_root: Path, force: bool) -> None:
    if output_root == output_root.parent or output_root == REPO_ROOT or output_root in REPO_ROOT.parents:
        raise SystemExit(f"输出目录不能是仓库根、其父目录或文件系统根：{output_root}")
    if output_root.exists() and not output_root.is_dir():
        raise SystemExit(f"输出目录路径已存在且不是目录：{output_root}")
    parent = output_root.parent
    if parent.exists() and not parent.is_dir():
        raise SystemExit(f"输出目录的父路径不是目录：{parent}")
    if output_root.is_dir() and any(output_root.iterdir()) and not force:
        raise SystemExit(f"输出目录非空（加 --force 覆盖）：{output_root}")


def _publish_staging(staging_dir: Path, output_root: Path, *, force: bool) -> None:
    backup_container: Path | None = None
    backup_dir: Path | None = None
    removed_empty_dir = False
    if output_root.exists():
        if not output_root.is_dir():
            raise SystemExit(f"输出目录路径已存在且不是目录：{output_root}")
        if any(output_root.iterdir()):
            if not force:
                raise SystemExit(f"输出目录非空（加 --force 覆盖）：{output_root}")
            backup_container = Path(tempfile.mkdtemp(prefix=f".{output_root.name}.backup-", dir=output_root.parent))
            backup_dir = backup_container / "previous"
            output_root.rename(backup_dir)
        else:
            output_root.rmdir()
            removed_empty_dir = True
    try:
        staging_dir.rename(output_root)
    except OSError as exc:
        if backup_dir is not None and backup_dir.exists() and not output_root.exists():
            backup_dir.rename(output_root)
        elif removed_empty_dir and not output_root.exists():
            output_root.mkdir(exist_ok=True)
        if backup_container is not None:
            shutil.rmtree(backup_container, ignore_errors=True)
        raise SystemExit(f"发布输出目录失败：{output_root}：{exc}") from exc
    if backup_container is not None:
        shutil.rmtree(backup_container, ignore_errors=True)


def build_all_official_plugin_sources(
    *,
    output_dir: Path,
    format: str = "zip",
    client_dir: str = "",
    force: bool = False,
) -> dict[str, Any]:
    format_name = _normalize_format(format)
    extension = FORMAT_EXTENSIONS[format_name]
    entries, problems = _optional_package_entries()
    if problems:
        raise SystemExit("可选官方包校验失败：\n" + "\n".join(f"  - {problem}" for problem in problems))
    output_root = Path(output_dir).expanduser().resolve()
    _preflight_output_root(output_root, force=bool(force))
    output_root.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(
        tempfile.mkdtemp(prefix=f".{output_root.name or 'xadmin-output'}.staging-", dir=output_root.parent)
    )
    os.chmod(staging_dir, 0o755)
    published = False
    try:
        host_version = _host_version()
        sdk_version = _sdk_backend_version()
        built = [
            _build_one(
                item,
                staging_dir,
                extension,
                client_dir,
                format_name,
                host_version,
                sdk_version,
            )
            for item in entries
        ]
        index_payload = {
            "schema_version": 1,
            "kind": "official-source-plugins",
            "format": format_name,
            "host_version": host_version,
            "sdk_version": sdk_version,
            "count": len(built),
            "packages": built,
        }
        index_file = staging_dir / "index.json"
        index_file.write_text(
            json.dumps(index_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        _publish_staging(staging_dir, output_root, force=bool(force))
        published = True
    finally:
        if not published and staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
    return {
        "ok": True,
        "output_dir": str(output_root),
        "index_file": str(output_root / "index.json"),
        "format": format_name,
        "count": len(built),
        "host_version": host_version,
        "sdk_version": sdk_version,
        "packages": built,
        "problems": [],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="批量构建全部可选官方源码插件归档（输出 index.json 与 sha256 旁路文件）"
    )
    parser.add_argument("--output-dir", required=True, help="输出目录（非空需 --force 覆盖）")
    parser.add_argument(
        "--client-dir", default="", help="xadmin-client 目录（默认 XADMIN_CLIENT_DIR 或同级 xadmin-client）"
    )
    parser.add_argument(
        "--format",
        default="zip",
        choices=tuple(FORMAT_EXTENSIONS),
        help="归档格式（默认 zip）",
    )
    parser.add_argument("--force", action="store_true", help="允许覆盖已存在的非空输出目录或文件")
    parser.add_argument("--json", action="store_true", dest="json_output", help="以 JSON 输出结果")
    args = parser.parse_args(argv)
    try:
        payload = build_all_official_plugin_sources(
            output_dir=Path(args.output_dir),
            format=args.format,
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
        return 0
    print(f"[build_official_plugin_sources] {payload['count']} 个可选官方源码插件 → {payload['output_dir']}")
    for entry in payload["packages"]:
        print(
            f"  - {entry['dist']} ({entry['package_id']} {entry['version']}) "
            f"sha256={entry['sha256']} path={entry['path']} frontend={entry['frontend']['included']}"
        )
    print(f"  index: {payload['index_file']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
