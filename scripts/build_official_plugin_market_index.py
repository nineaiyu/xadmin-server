#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""构建官方插件市场索引（签名 ``.xadminpkg`` + ``xadmin-plugin-index.json``）.

输出目录布局（确定性、可重复构建）::

    <output-dir>/
      xadmin-plugin-index.json
      <package-id>-<version>.xadminpkg

默认输入为官方示例 runtime 插件 ``examples/plugins/xadmin-runtime-plugin``：使用
``--sign-key`` 指定的 Ed25519 私钥签名归档，再用 ``--trusted-keys`` 可信公钥目录
（默认 ``extensions/trusted_keys``，含 ``official-market.pub``）强制验签通过后，
复用 ``xadmin market index build/verify`` 生成并校验索引（不复制第二套索引协议逻辑）。

用法::

    python scripts/build_official_plugin_market_index.py --output-dir /tmp/official-plugin-market-out \\
        --sign-key ~/.config/xadmin/official-market.key --force --json
    python scripts/build_official_plugin_market_index.py --output-dir /tmp/out \\
        --sign-key ~/.config/xadmin/official-market.key --docs-dir ../xadmin-docs --force --json

脚本独立于宿主 Django 配置与数据库：仅在进程内装配最小 Django app registry 供
``devtools`` 归档 / 索引模块加载内核模型类；宿主版本与 SDK 版本直接从仓库文件读取。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent
for _import_path in (
    str(SCRIPTS_DIR),
    str(REPO_ROOT),
    str(REPO_ROOT / "packages" / "xadmin-common"),
    str(REPO_ROOT / "packages" / "xadmin-devtools"),
):
    if _import_path not in sys.path:
        sys.path.insert(0, _import_path)


def _configure_minimal_django() -> None:
    """装配独立脚本所需的最小 Django app registry（不读宿主配置、不连接数据库）."""

    try:
        from django.conf import settings
    except ImportError:
        return
    if settings.configured:
        return
    settings.configure(
        INSTALLED_APPS=["django.contrib.contenttypes", "django.contrib.auth"],
        DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
        SECRET_KEY="xadmin-official-market-index-builder",
        USE_TZ=True,
        DEFAULT_AUTO_FIELD="django.db.models.BigAutoField",
    )
    import django

    django.setup()


_configure_minimal_django()

from build_plugin_source import _host_version, _sdk_backend_version  # noqa: E402

from common.core.package import (  # noqa: E402
    PackageManifestError,
    load_package_manifest,
    validate_package_manifest,
)
from devtools.services.trust_store import trusted_keys  # noqa: E402
from devtools.services.xadmin_cli.market import run_market_command  # noqa: E402
from devtools.services.xadmin_cli.output import format_problem  # noqa: E402
from devtools.services.xadmin_cli.package_archive import build_archive, verify_archive  # noqa: E402

DEFAULT_PLUGIN_DIR = REPO_ROOT / "examples" / "plugins" / "xadmin-runtime-plugin"
DEFAULT_TRUSTED_KEYS = REPO_ROOT / "extensions" / "trusted_keys"
DEFAULT_BASE_URL = "https://docs.dvcloud.xin/plugins"
DEFAULT_SOURCE_ID = "official"
DEFAULT_SOURCE_NAME = "xadmin 官方插件源"
DEFAULT_KEY_ID = "official-market"
INDEX_FILENAME = "xadmin-plugin-index.json"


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


def _load_trusted_keys(trusted_dir: Path, key_id: str) -> dict[str, Any]:
    keys = trusted_keys(trusted_dir)
    if not keys:
        raise SystemExit(f"可信公钥目录为空或不存在：{trusted_dir}")
    if key_id not in keys:
        raise SystemExit(f"可信公钥目录缺少 keyId={key_id} 的公钥（可用：{', '.join(sorted(keys))}）：{trusted_dir}")
    return keys


def _docs_plugin_dir(docs_dir: str) -> Path | None:
    raw = str(docs_dir or "").strip()
    if not raw:
        return None
    root = Path(raw).expanduser().resolve()
    if root.exists() and not root.is_dir():
        raise SystemExit(f"--docs-dir 不是目录：{root}")
    return root / "public" / "plugins"


def _preflight_docs_sync(docs_plugin_dir: Path | None, filenames: list[str], force: bool) -> None:
    if docs_plugin_dir is None:
        return
    if docs_plugin_dir.exists() and not docs_plugin_dir.is_dir():
        raise SystemExit(f"文档站插件目录已存在且不是目录：{docs_plugin_dir}")
    if docs_plugin_dir.is_dir() and not force:
        conflicts = [name for name in filenames if (docs_plugin_dir / name).exists()]
        if conflicts:
            raise SystemExit(f"文档站插件目录已存在文件（加 --force 覆盖）：{'、'.join(conflicts)}")


def _sync_to_docs(docs_plugin_dir: Path | None, output_root: Path, filenames: list[str]) -> list[str]:
    if docs_plugin_dir is None:
        return []
    try:
        docs_plugin_dir.mkdir(parents=True, exist_ok=True)
        copied: list[str] = []
        for name in filenames:
            target = docs_plugin_dir / name
            shutil.copy2(output_root / name, target)
            copied.append(str(target))
    except OSError as exc:
        raise SystemExit(f"同步文档站插件目录失败：{exc}") from exc
    return copied


def _build_plugin_archive(
    plugin_dir: Path,
    staging_dir: Path,
    sign_key: Path,
    key_id: str,
    trusted: dict[str, Any],
    host_version: str,
    sdk_version: str,
) -> dict[str, Any]:
    if not plugin_dir.is_dir():
        raise SystemExit(f"插件目录不存在：{plugin_dir}")
    try:
        manifest = load_package_manifest(plugin_dir)
    except PackageManifestError as exc:
        raise SystemExit(f"读取插件清单失败：[{exc.code}] {exc}") from exc
    validation = [
        item
        for item in validate_package_manifest(manifest, host_version=host_version, sdk_backend_version=sdk_version)
        if item.severity != "warning"
    ]
    if validation:
        raise SystemExit("；".join(f"[{item.code}] {item.message}" for item in validation))
    result, problems = build_archive(manifest, sign_key=sign_key, key_id=key_id)
    if problems or result is None:
        raise SystemExit("；".join(format_problem(item) for item in problems) or "构建插件归档失败")
    if result.signature != "ed25519":
        raise SystemExit("归档未签名：必须提供 --sign-key 生成 Ed25519 签名归档")
    archive_name = f"{manifest.id}-{manifest.version}.xadminpkg"
    archive_path = staging_dir / archive_name
    try:
        archive_path.write_bytes(result.data)
    except OSError as exc:
        raise SystemExit(f"写入插件归档失败：{exc}") from exc
    verified = verify_archive(
        archive_path,
        trusted_keys=trusted,
        policy="signed-only",
        host_version=host_version,
        sdk_backend_version=sdk_version,
    )
    if verified.problems or verified.signature_ok is not True or verified.signature != "ed25519":
        detail = "；".join(format_problem(item) for item in verified.problems) or "签名未通过可信公钥验证"
        raise SystemExit(f"归档签名校验失败：{detail}")
    if verified.signer_key_id != key_id:
        raise SystemExit(f"归档签名 keyId={verified.signer_key_id!r} 与 --key-id={key_id!r} 不一致")
    return {
        "package_id": manifest.id,
        "version": manifest.version,
        "filename": archive_name,
        "sha256": hashlib.sha256(result.data).hexdigest(),
        "size": len(result.data),
        "signature_key_id": key_id,
    }


def _build_and_verify_index(
    staging_dir: Path,
    *,
    base_url: str,
    source_id: str,
    source_name: str,
    generated_at: str,
) -> tuple[Path, dict[str, Any]]:
    index_path = staging_dir / INDEX_FILENAME
    built = run_market_command(
        "index",
        {
            "index_action": "build",
            "dir": str(staging_dir),
            "output": str(index_path),
            "source_id": source_id,
            "source_name": source_name,
            "base_url": base_url,
            "generated_at": generated_at,
            "force": True,
        },
    )
    if built.exit_code != 0 or not built.payload.get("ok"):
        message = str(built.payload.get("error") or "生成插件市场索引失败")
        details = [
            f"[{item.get('code', '')}] {item.get('message', '')}"
            for item in built.payload.get("problems") or []
            if isinstance(item, dict)
        ]
        raise SystemExit(f"{message}（{'；'.join(details)}）" if details else message)
    verified = run_market_command("index", {"index_action": "verify", "file": str(index_path)})
    if verified.exit_code != 0 or not verified.payload.get("ok"):
        raise SystemExit(str(verified.payload.get("error") or "插件市场索引校验失败"))
    payload = json.loads(index_path.read_text(encoding="utf-8"))
    return index_path, payload


def _version_download_url(index_payload: dict[str, Any], package_id: str, version: str) -> str:
    for plugin in index_payload.get("plugins") or []:
        if not isinstance(plugin, dict) or plugin.get("id") != package_id:
            continue
        for item in plugin.get("versions") or []:
            if isinstance(item, dict) and item.get("version") == version:
                return str(item.get("downloadUrl") or "")
    return ""


def build_official_plugin_market_index(
    *,
    output_dir: Path,
    sign_key: Path,
    key_id: str = DEFAULT_KEY_ID,
    trusted_keys_dir: Path = DEFAULT_TRUSTED_KEYS,
    plugin_dir: Path = DEFAULT_PLUGIN_DIR,
    base_url: str = DEFAULT_BASE_URL,
    source_id: str = DEFAULT_SOURCE_ID,
    source_name: str = DEFAULT_SOURCE_NAME,
    generated_at: str = "",
    docs_dir: str = "",
    force: bool = False,
) -> dict[str, Any]:
    output_root = Path(output_dir).expanduser().resolve()
    _preflight_output_root(output_root, force=bool(force))
    docs_plugin_dir = _docs_plugin_dir(docs_dir)
    resolved_key_id = str(key_id).strip()
    if not resolved_key_id:
        raise SystemExit("--key-id 不能为空")
    trusted = _load_trusted_keys(Path(trusted_keys_dir).expanduser().resolve(), resolved_key_id)
    key_path = Path(sign_key).expanduser().resolve()
    if not key_path.is_file():
        raise SystemExit(f"签名私钥不存在：{key_path}")
    host_version = _host_version()
    sdk_version = _sdk_backend_version()
    output_root.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(
        tempfile.mkdtemp(prefix=f".{output_root.name or 'xadmin-output'}.staging-", dir=output_root.parent)
    )
    os.chmod(staging_dir, 0o755)
    published = False
    try:
        archive = _build_plugin_archive(
            Path(plugin_dir).expanduser().resolve(),
            staging_dir,
            key_path,
            resolved_key_id,
            trusted,
            host_version,
            sdk_version,
        )
        _preflight_docs_sync(docs_plugin_dir, [INDEX_FILENAME, str(archive["filename"])], bool(force))
        _index_path, index_payload = _build_and_verify_index(
            staging_dir,
            base_url=base_url,
            source_id=source_id,
            source_name=source_name,
            generated_at=generated_at,
        )
        _publish_staging(staging_dir, output_root, force=bool(force))
        published = True
    finally:
        if not published and staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
    docs_synced = _sync_to_docs(docs_plugin_dir, output_root, [INDEX_FILENAME, str(archive["filename"])])
    plugins = index_payload.get("plugins") or []
    version_count = sum(len(plugin.get("versions") or []) for plugin in plugins if isinstance(plugin, dict))
    archive_entry = {
        "package_id": archive["package_id"],
        "version": archive["version"],
        "file": str(output_root / str(archive["filename"])),
        "sha256": archive["sha256"],
        "size": archive["size"],
        "signature_key_id": archive["signature_key_id"],
        "download_url": _version_download_url(index_payload, str(archive["package_id"]), str(archive["version"])),
    }
    return {
        "ok": True,
        "output_dir": str(output_root),
        "index": str(output_root / INDEX_FILENAME),
        "base_url": base_url,
        "source": {"id": source_id, "name": source_name},
        "generated_at": str(index_payload.get("generatedAt") or ""),
        "host_version": host_version,
        "sdk_version": sdk_version,
        "plugins": len(plugins),
        "versions": version_count,
        "archives": [archive_entry],
        "docs_synced": docs_synced,
        "problems": [],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建官方插件市场索引（签名 .xadminpkg + xadmin-plugin-index.json）")
    parser.add_argument("--output-dir", required=True, help="输出目录（非空需 --force 覆盖）")
    parser.add_argument("--sign-key", required=True, help="Ed25519 签名私钥路径（PEM PKCS8 或 32 字节 raw）")
    parser.add_argument("--key-id", default=DEFAULT_KEY_ID, help=f"签名 keyId（默认 {DEFAULT_KEY_ID}）")
    parser.add_argument(
        "--trusted-keys",
        default=str(DEFAULT_TRUSTED_KEYS),
        help="可信公钥目录（*.pub，默认 extensions/trusted_keys）",
    )
    parser.add_argument(
        "--plugin",
        default=str(DEFAULT_PLUGIN_DIR),
        help="输入插件目录（默认 examples/plugins/xadmin-runtime-plugin）",
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="归档下载地址前缀")
    parser.add_argument("--source-id", default=DEFAULT_SOURCE_ID, help="索引 source.id")
    parser.add_argument("--source-name", default=DEFAULT_SOURCE_NAME, help="索引 source.name")
    parser.add_argument("--generated-at", default="", help="索引 generatedAt（缺省当前 UTC；传固定值可复现构建）")
    parser.add_argument(
        "--docs-dir", default="", help="可选：同步索引与归档到 <docs-dir>/public/plugins/（覆盖需 --force）"
    )
    parser.add_argument("--force", action="store_true", help="允许覆盖已存在的非空输出目录或文档站产物")
    parser.add_argument("--json", action="store_true", dest="json_output", help="以 JSON 输出结果")
    args = parser.parse_args(argv)
    try:
        payload = build_official_plugin_market_index(
            output_dir=Path(args.output_dir),
            sign_key=Path(args.sign_key),
            key_id=args.key_id,
            trusted_keys_dir=Path(args.trusted_keys),
            plugin_dir=Path(args.plugin),
            base_url=args.base_url,
            source_id=args.source_id,
            source_name=args.source_name,
            generated_at=args.generated_at,
            docs_dir=args.docs_dir,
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
    print(
        f"[build_official_plugin_market_index] {payload['plugins']} 个插件 / "
        f"{payload['versions']} 个版本 → {payload['output_dir']}"
    )
    for entry in payload["archives"]:
        print(
            f"  - {entry['package_id']} {entry['version']} file={entry['file']} "
            f"sha256={entry['sha256']} size={entry['size']} keyId={entry['signature_key_id']}"
        )
    print(f"  index: {payload['index']}")
    if payload["docs_synced"]:
        print(f"  docs: {', '.join(payload['docs_synced'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
