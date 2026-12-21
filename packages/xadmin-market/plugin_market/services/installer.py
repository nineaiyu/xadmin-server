#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件市场在线安装 / 升级：下载校验后经契约调用宿主安装信任链.

链路：选源 / 条目 / 兼容版本（缺省最新兼容，找不到或不兼容 ``XADM-PKG-442``）→ fetcher 有界下载
到临时目录 → 比对索引 sha256（不一致 ``XADM-PKG-443``）→ zipfile 有界读取归档清单并强制
``id`` / ``version`` 与请求条目一致（不一致 ``XADM-PKG-443``）→ 经 ``devtools.contracts``
的 ``plugin_runtime_admin`` 调用宿主 ``install_archive`` / ``upgrade_archive``（失败透传既有
problems / 状态）→ 写市场审计（``market_install`` / ``market_upgrade``）。临时目录随请求清理。
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .catalog import pick_compatible_version, runtime_contract
from .errors import CODE_ARCHIVE_MISMATCH, CODE_NOT_FOUND, PluginMarketError
from .fetcher import Fetcher, allowed_hosts_for_source, archive_max_bytes

MANIFEST_MAX_BYTES = 1024 * 1024
MANIFEST_MEMBER_NAMES = ("manifest.json", "xadmin.json")
ARCHIVE_FILENAME = "archive.xadminpkg"
ACTION_INSTALL = "market_install"
ACTION_UPGRADE = "market_upgrade"

__all__ = ["install_from_catalog", "upgrade_from_catalog"]


def _resolve_source(source_id: Any) -> Any:
    from plugin_market.models import PluginMarketSource

    if source_id in (None, ""):
        raise PluginMarketError(CODE_NOT_FOUND, "缺少 source_id")
    try:
        source = PluginMarketSource.objects.filter(pk=source_id).first()
    except (TypeError, ValueError) as exc:
        raise PluginMarketError(CODE_NOT_FOUND, f"插件源不存在：{source_id}") from exc
    if source is None:
        raise PluginMarketError(CODE_NOT_FOUND, f"插件源不存在：{source_id}")
    if not source.enabled:
        raise PluginMarketError(CODE_NOT_FOUND, f"插件源未启用：{source.name}")
    return source


def _resolve_target(source_id: Any, package_id: str, version: Any) -> tuple[Any, Any, dict[str, Any]]:
    source = _resolve_source(source_id)
    package_text = str(package_id or "").strip()
    if not package_text:
        raise PluginMarketError(CODE_NOT_FOUND, "缺少 package_id")
    entry = source.entries.filter(package_id=package_text).first()
    if entry is None:
        raise PluginMarketError(CODE_NOT_FOUND, f"源 {source.name} 中不存在插件条目：{package_text}")
    selected = pick_compatible_version(entry.versions, version)
    if selected is None:
        if version not in (None, ""):
            raise PluginMarketError(
                CODE_NOT_FOUND,
                f"插件版本不存在、与当前宿主不兼容或缺少摘要：{package_text}@{version}",
            )
        raise PluginMarketError(CODE_NOT_FOUND, f"插件 {package_text} 没有与当前宿主兼容且可安装的版本")
    return source, entry, selected


def _download_archive(source: Any, version_entry: dict[str, Any], temp_dir: str, fetcher: Any) -> tuple[Path, str]:
    url = str(version_entry.get("download_url") or "").strip()
    if not url:
        raise PluginMarketError(CODE_NOT_FOUND, "索引版本缺少 downloadUrl，无法安装")
    expected = str(version_entry.get("sha256") or "").strip().lower()
    if not expected:
        raise PluginMarketError(CODE_ARCHIVE_MISMATCH, "索引条目缺少 sha256 摘要，拒绝安装")
    target = Path(temp_dir) / ARCHIVE_FILENAME
    client = fetcher or Fetcher()
    result = client.download(
        url,
        target,
        allow_private_network=bool(source.allow_private_network),
        allowed_hosts=allowed_hosts_for_source(source),
        max_bytes=archive_max_bytes(),
    )
    actual = str(getattr(result, "sha256", "") or "").strip().lower()
    if actual != expected:
        raise PluginMarketError(
            CODE_ARCHIVE_MISMATCH,
            f"下载归档 sha256 与索引不一致（期望 {expected}，实际 {actual or '空'}）",
        )
    return target, actual


def _manifest_member(archive: zipfile.ZipFile) -> str:
    names = archive.namelist()
    for candidate in MANIFEST_MEMBER_NAMES:
        if candidate in names:
            return candidate
    for name in names:
        if Path(name).name in MANIFEST_MEMBER_NAMES:
            return name
    raise PluginMarketError(CODE_ARCHIVE_MISMATCH, "归档缺少清单文件（manifest.json）")


def _read_archive_manifest(archive_path: Path) -> tuple[str, str]:
    try:
        with zipfile.ZipFile(archive_path) as archive:
            name = _manifest_member(archive)
            info = archive.getinfo(name)
            if info.file_size > MANIFEST_MAX_BYTES:
                raise PluginMarketError(CODE_ARCHIVE_MISMATCH, "归档清单体积超过上限 1 MiB")
            with archive.open(info) as handle:
                raw = handle.read(MANIFEST_MAX_BYTES + 1)
    except PluginMarketError:
        raise
    except (zipfile.BadZipFile, KeyError, OSError, RuntimeError) as exc:
        raise PluginMarketError(CODE_ARCHIVE_MISMATCH, f"归档无法读取：{exc}") from exc
    if len(raw) > MANIFEST_MAX_BYTES:
        raise PluginMarketError(CODE_ARCHIVE_MISMATCH, "归档清单体积超过上限 1 MiB")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PluginMarketError(CODE_ARCHIVE_MISMATCH, f"归档清单不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise PluginMarketError(CODE_ARCHIVE_MISMATCH, "归档清单顶层必须是 JSON 对象")
    return str(data.get("id") or "").strip(), str(data.get("version") or "").strip()


def _verify_manifest(archive_path: Path, expected_id: str, expected_version: str) -> None:
    package_id, version = _read_archive_manifest(archive_path)
    if package_id != expected_id or version != expected_version:
        raise PluginMarketError(
            CODE_ARCHIVE_MISMATCH,
            f"归档清单与请求不一致：请求 {expected_id}@{expected_version}，归档 {package_id or '-'}@{version or '-'}",
        )


def _record_market_audit(
    action: str,
    payload: dict[str, Any],
    *,
    source: Any,
    package_id: str,
    version: str,
    sha256: str,
    actor: Any,
) -> None:
    state = "failed"
    if payload.get("ok"):
        state = "installed" if action == ACTION_INSTALL else "upgraded"
    problems = payload.get("problems") if isinstance(payload.get("problems"), list) else []
    detail = {
        "source_id": source.pk,
        "package_id": package_id,
        "version": version,
        "sha256": sha256,
        "problems": problems,
    }
    try:
        runtime_contract().record_plugin_audit(
            action,
            package_id,
            state=state,
            error=str(payload.get("error") or ""),
            detail=detail,
            actor=actor,
        )
    except Exception:  # noqa: BLE001 审计是旁路，失败不阻断安装结果返回
        pass


def _execute(
    *,
    action: str,
    upgrade: bool,
    source_id: Any,
    package_id: str,
    version: Any,
    enable: bool,
    force: bool,
    actor: Any,
    fetcher: Any,
) -> dict[str, Any]:
    source, entry, selected = _resolve_target(source_id, package_id, version)
    selected_version = str(selected.get("version") or "")
    with TemporaryDirectory(prefix="xadmin-plugin-market-") as temp_dir:
        archive_path, sha256 = _download_archive(source, selected, temp_dir, fetcher)
        _verify_manifest(archive_path, str(entry.package_id), selected_version)
        contract = runtime_contract()
        if upgrade:
            payload = contract.runtime_upgrade_archive(str(archive_path), actor=actor)
        else:
            payload = contract.runtime_install_archive(
                str(archive_path),
                enable=bool(enable),
                overwrite=bool(force),
                actor=actor,
            )
    if not isinstance(payload, dict):
        payload = {
            "ok": False,
            "package_id": entry.package_id,
            "version": selected_version,
            "error": "宿主安装返回结果非法",
            "problems": [{"code": CODE_ARCHIVE_MISMATCH, "message": "宿主安装返回结果非法"}],
        }
    _record_market_audit(
        action,
        payload,
        source=source,
        package_id=str(entry.package_id),
        version=selected_version,
        sha256=sha256,
        actor=actor,
    )
    return payload


def install_from_catalog(
    source_id: Any,
    package_id: str,
    version: Any = None,
    *,
    enable: bool = False,
    force: bool = False,
    actor: Any = None,
    fetcher: Any = None,
) -> dict[str, Any]:
    """从市场目录下载并安装插件（返回宿主安装载荷：ok / package_id / version / problems）。"""

    return _execute(
        action=ACTION_INSTALL,
        upgrade=False,
        source_id=source_id,
        package_id=package_id,
        version=version,
        enable=enable,
        force=force,
        actor=actor,
        fetcher=fetcher,
    )


def upgrade_from_catalog(
    source_id: Any,
    package_id: str,
    version: Any = None,
    *,
    actor: Any = None,
    fetcher: Any = None,
) -> dict[str, Any]:
    """从市场目录下载并升级已装插件（保留启用状态，返回宿主升级载荷）。"""

    return _execute(
        action=ACTION_UPGRADE,
        upgrade=True,
        source_id=source_id,
        package_id=package_id,
        version=version,
        enable=False,
        force=False,
        actor=actor,
        fetcher=fetcher,
    )
