#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""归档安装记录辅助：归档元数据（sha256 / 信任等级）、安装态同步与共享制品目录文件操作.

从 ``plugin_control_plane`` 拆出的独立辅助模块，供归档安装与运行时宿主复用；
对控制面的依赖在函数内延迟导入，避免模块循环依赖。共享制品目录的文件读写 / 删除 /
清理均在此实现（路径安全校验 + 原子写 + 符号链接防护），由 ``plugin_artifact_store`` 调用。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import zipfile
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from django.db.models import Q

from common.utils import get_logger

logger = get_logger(__name__)


def _actor_text(actor: Any) -> str:
    if actor is None:
        return ""
    if isinstance(actor, str):
        return actor.strip()[:128]
    username = getattr(actor, "username", None)
    if username:
        return str(username).strip()[:128]
    return str(actor).strip()[:128]


def record_lifecycle_event(
    package_id: str,
    action: str,
    *,
    from_state: str = "",
    to_state: str = "",
    actor: Any = None,
    payload: Mapping[str, Any] | None = None,
    raise_on_error: bool = False,
) -> bool:
    """写入一条包生命周期结构化事件（默认旁路容错；``raise_on_error`` 供授权事务回滚）."""

    try:
        from devtools.models import PackageLifecycleEvent

        PackageLifecycleEvent.objects.create(
            package_id=str(package_id or "")[:128],
            action=str(action or "")[:64],
            from_state=str(from_state or "")[:32],
            to_state=str(to_state or "")[:32],
            actor=_actor_text(actor),
            payload=dict(payload or {}),
        )
        return True
    except Exception as exc:  # noqa: BLE001 事件写入是旁路，失败只告警
        if raise_on_error:
            raise
        logger.warning("写入包生命周期事件失败：package=%s action=%s error=%s", package_id, action, str(exc))
        return False


def sync_installations(
    enabled_ids: Iterable[str],
    generation: int,
    errors: Mapping[str, str],
    *,
    root: str = "",
    known_ids: Iterable[str] | None = None,
) -> int:
    """按控制面对账结果更新已有安装记录的启用态 / 代次 / 错误（不新建记录）。

    ``root`` 非空时只更新安装路径位于该运行时根下的记录，避免同一数据库内
    多个运行时根（如测试宿主 / 多环境共享库）互相把对方的插件标记为停用；
    ``known_ids`` 用于多节点共享控制面：本节点实际加载的包 id 也可更新
    ``enabled / generation / last_error``，但绝不改动其 ``path``（保留安装节点路径）。
    """

    from devtools.services.plugin_control_plane import _django_ready

    if not _django_ready():
        return 0
    try:
        from devtools.models import PackageInstallation

        enabled = set(enabled_ids)
        known = {str(item) for item in (known_ids or ()) if item}
        root_prefix = ""
        if root:
            root_prefix = root.rstrip("/") + "/"
        queryset = PackageInstallation.objects.all()
        if root_prefix:
            condition = Q(path__startswith=root_prefix)
            if known:
                condition |= Q(package_id__in=known)
            queryset = queryset.filter(condition)
        updated = 0
        for row in queryset:
            wanted_enabled = row.package_id in enabled
            wanted_error = str(errors.get(row.package_id, "") or "")
            changed: list[str] = []
            if row.enabled != wanted_enabled:
                row.enabled = wanted_enabled
                changed.append("enabled")
            if int(row.generation) != int(generation):
                row.generation = int(generation)
                changed.append("generation")
            if row.last_error != wanted_error:
                row.last_error = wanted_error
                changed.append("last_error")
            if changed:
                row.save(update_fields=[*changed, "updated_at"])
                updated += 1
        return updated
    except Exception as exc:  # noqa: BLE001 安装状态同步失败仅告警
        logger.warning("同步安装记录状态失败（已忽略）：%s", str(exc))
        return 0


def archive_install_metadata(archive_path: str | Path, verified: Any) -> dict[str, Any]:
    """计算归档 sha256、信任等级与签发者 keyId（ed25519 验签通过 → verified；旧裸签名签名者 None）。"""

    try:
        digest = hashlib.sha256()
        with open(archive_path, "rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
        sha256 = digest.hexdigest()
    except OSError as exc:
        logger.warning("计算归档 sha256 失败（按空值处理）：%s error=%s", archive_path, str(exc))
        sha256 = ""
    signer_key_id = getattr(verified, "signer_key_id", None)
    key_id_text = str(signer_key_id).strip() if signer_key_id else None
    if getattr(verified, "signature", "") == "ed25519" and getattr(verified, "signature_ok", None) is True:
        return {
            "trust_level": "verified",
            "signature_algorithm": "ed25519",
            "signer_key_id": key_id_text,
            "artifact_sha256": sha256,
        }
    return {
        "trust_level": "unverified",
        "signature_algorithm": "",
        "signer_key_id": None,
        "artifact_sha256": sha256,
    }


# ---------------------------------------------------------------- 共享制品目录文件操作

#: 共享制品目录内归档文件后缀
ARTIFACT_FILE_SUFFIX = ".xadminpkg"
_HEX_DIGITS = frozenset("0123456789abcdef")


def safe_artifact_package_id(package_id: str) -> bool:
    """包 id 作为目录名安全校验：拒绝空 / ``..`` / 斜杠 / 反斜杠 / 空字节。"""

    if not package_id or package_id in {".", ".."}:
        return False
    if ".." in package_id or "/" in package_id or "\\" in package_id or "\x00" in package_id:
        return False
    return True


def safe_artifact_sha256(sha256: str) -> bool:
    """sha256 作为文件名安全校验（64 位小写十六进制）。"""

    return len(sha256) == 64 and all(char in _HEX_DIGITS for char in sha256)


def artifact_file_path(base: Path | None, package_id: str, sha256: str) -> Path | None:
    """共享目录内单个制品文件路径；目录未配置 / 非法路径 / 包目录为符号链接返回 ``None``。"""

    if base is None or not safe_artifact_package_id(package_id) or not safe_artifact_sha256(sha256):
        return None
    package_dir = base / package_id
    if package_dir.is_symlink():
        return None
    return package_dir / f"{sha256}{ARTIFACT_FILE_SUFFIX}"


def artifact_file_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def artifact_files(base: Path | None, package_id: str) -> list[Path]:
    """列出共享目录下指定包的有效归档文件（按修改时间倒序，忽略符号链接）。"""

    if base is None or not safe_artifact_package_id(package_id):
        return []
    package_dir = base / package_id
    try:
        if package_dir.is_symlink() or not package_dir.is_dir():
            return []
        entries = [
            item
            for item in package_dir.iterdir()
            if item.suffix == ARTIFACT_FILE_SUFFIX
            and item.is_file()
            and not item.is_symlink()
            and safe_artifact_sha256(item.stem.strip().lower())
        ]
    except OSError:
        return []
    return sorted(entries, key=artifact_file_mtime, reverse=True)


def artifact_file_meta(package_id: str, version: str, sha256: str, size: int, path: Path) -> dict[str, Any]:
    stamp = datetime.fromtimestamp(artifact_file_mtime(path), tz=UTC).isoformat()
    return {
        "package_id": package_id,
        "version": str(version or "")[:64],
        "artifact_sha256": sha256,
        "size": int(size),
        "storage": "file",
        "path": str(path),
        "created_at": stamp,
        "updated_at": stamp,
    }


def artifact_file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_artifact_file(
    base: Path | None,
    package_id: str,
    version: str,
    sha256: str,
    source: Path,
) -> dict[str, Any] | None:
    """把归档原子写入共享制品目录（临时文件 + ``os.replace``）；失败仅告警返回 ``None``。"""

    target = artifact_file_path(base, package_id, sha256)
    if target is None:
        return None
    package_dir = target.parent
    temp: Path | None = None
    try:
        if package_dir.exists() and package_dir.is_symlink():
            return None
        package_dir.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f".{sha256[:12]}-", suffix=".tmp", dir=str(package_dir))
        temp = Path(temp_name)
        with os.fdopen(fd, "wb") as handle, source.open("rb") as reader:
            shutil.copyfileobj(reader, handle, length=1024 * 1024)
        os.chmod(temp, 0o600)
        if target.is_symlink():
            target.unlink()
        os.replace(temp, target)
        temp = None
    except OSError as exc:
        logger.warning("写入共享制品目录失败：package=%s path=%s error=%s", package_id, target, str(exc))
        return None
    finally:
        if temp is not None:
            try:
                temp.unlink()
            except OSError:
                pass
    try:
        size = target.stat().st_size
    except OSError:
        return None
    return artifact_file_meta(package_id, version, sha256, size, target)


def read_artifact_file(base: Path | None, package_id: str, sha256: str) -> bytes | None:
    path = artifact_file_path(base, package_id, sha256)
    if path is None:
        return None
    try:
        if path.is_symlink() or not path.is_file():
            return None
        return path.read_bytes()
    except OSError as exc:
        logger.warning("读取共享制品目录失败：package=%s path=%s error=%s", package_id, path, str(exc))
        return None


def delete_artifact_file(base: Path | None, package_id: str, sha256: str) -> int:
    path = artifact_file_path(base, package_id, sha256)
    if path is None:
        return 0
    try:
        if path.is_symlink() or not path.is_file():
            return 0
        path.unlink()
    except OSError as exc:
        logger.warning("删除共享制品文件失败：package=%s path=%s error=%s", package_id, path, str(exc))
        return 0
    try:
        path.parent.rmdir()
    except OSError:
        pass
    return 1


def delete_artifact_dir(base: Path | None, package_id: str) -> int:
    if base is None or not safe_artifact_package_id(package_id):
        return 0
    package_dir = base / package_id
    try:
        if package_dir.is_symlink() or not package_dir.is_dir():
            return 0
        count = sum(1 for item in package_dir.rglob("*") if item.is_file() and not item.is_symlink())
        shutil.rmtree(package_dir)
        return count
    except OSError as exc:
        logger.warning("删除共享制品目录失败：package=%s path=%s error=%s", package_id, package_dir, str(exc))
        return 0


def list_dir_artifacts(base: Path | None, package_id: str) -> list[dict[str, Any]]:
    """列出共享制品目录内的制品元数据（标注 ``storage="file"``）。"""

    if base is None:
        return []
    if package_id:
        package_ids = [package_id] if safe_artifact_package_id(package_id) else []
    else:
        try:
            package_ids = [
                item.name
                for item in base.iterdir()
                if item.is_dir() and not item.is_symlink() and safe_artifact_package_id(item.name)
            ]
        except OSError:
            return []
    records: list[dict[str, Any]] = []
    for pid in sorted(package_ids):
        for path in artifact_files(base, pid):
            try:
                size = path.stat().st_size
            except OSError:
                continue
            records.append(artifact_file_meta(pid, "", path.stem.strip().lower(), size, path))
    return records


def archive_manifest_version(path: Path) -> str:
    """读取归档内 ``manifest.json`` 的版本号（无 / 损坏返回空字符串）。"""

    try:
        with zipfile.ZipFile(path) as archive:
            raw = archive.read("manifest.json")
        data = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001 损坏归档按未匹配处理
        return ""
    if not isinstance(data, dict):
        return ""
    package = data.get("package")
    if isinstance(package, dict) and package.get("version"):
        return str(package["version"]).strip()
    return str(data.get("version") or "").strip()


def find_artifact_sha_in_dir(base: Path | None, package_id: str, version: str) -> str:
    """在共享制品目录内按归档清单版本匹配最近写入的制品 sha（最新修改时间优先）。"""

    if base is None or not version:
        return ""
    for path in artifact_files(base, package_id):
        if archive_manifest_version(path) == version:
            return path.stem.strip().lower()
    return ""


def record_archive_install(
    package_id: str,
    version: str,
    target_dir: str,
    *,
    trust_level: str,
    signature_algorithm: str,
    artifact_sha256: str,
    signer_key_id: str | None = None,
    frontend_id: str = "",
    frontend_version: str = "",
    extensions_dir: str = "",
) -> dict[str, Any] | None:
    """归档落位成功后写入安装记录（runtime 形态，保留既有启用态）。"""

    from devtools.services.plugin_control_plane import record_installation

    return record_installation(
        package_id,
        version=version,
        source="runtime_archive",
        mode="runtime",
        path=str(target_dir),
        trust_level=trust_level,
        signature_algorithm=signature_algorithm,
        signer_key_id=signer_key_id,
        artifact_sha256=artifact_sha256,
        frontend_id=frontend_id,
        frontend_version=frontend_version,
        extensions_dir=extensions_dir,
        requires_restart=False,
        last_error="",
    )


def delete_installation(package_id: str) -> bool:
    """删除安装记录（卸载清理时调用；无记录 / 表不可用返回 ``False``，异常仅告警）。"""

    from devtools.services.plugin_control_plane import _django_ready

    package_text = str(package_id or "").strip()
    if not package_text or not _django_ready():
        return False
    try:
        from devtools.models import PackageInstallation

        deleted, _detail = PackageInstallation.objects.filter(package_id=package_text).delete()
        if deleted:
            from devtools.services.plugin_trust_policy import reset_trust_resolver_cache

            reset_trust_resolver_cache()
        return int(deleted) > 0
    except Exception as exc:  # noqa: BLE001 删除失败仅告警
        logger.warning("删除包安装记录失败：package=%s error=%s", package_text, str(exc))
        return False


def record_archive_install_failure(package_id: str, message: str) -> bool:
    """归档安装失败时更新已有记录的 ``last_error``（运行中 / 已启用记录不覆盖，失败走返回值与审计）。"""

    text = str(message or "").strip()
    if not package_id or not text:
        return False

    from devtools.services.plugin_control_plane import _django_ready

    if not _django_ready():
        return False
    try:
        from devtools.models import PackageInstallation

        row = PackageInstallation.objects.filter(package_id=str(package_id).strip()).first()
        if row is None or row.enabled:
            return False
        row.last_error = text[:4000]
        row.save(update_fields=["last_error", "updated_at"])
        return True
    except Exception as exc:  # noqa: BLE001 失败信息写入仅旁路，不掩盖安装失败主结果
        logger.warning("更新归档安装失败信息失败：package=%s error=%s", package_id, str(exc))
        return False


def _record_archive_audit(action: str, result: Any, payload: dict[str, Any], *, actor: Any = None) -> None:
    """归档安装 / 升级的可选持久化审计（``plugin_audit`` 缺失或写入失败都不阻断主流程）。"""

    try:
        from devtools.services.plugin_audit import record_plugin_audit
    except ImportError:
        return
    if not callable(record_plugin_audit):
        return
    detail = {
        "ok": bool(payload.get("ok")),
        "path": str(payload.get("path") or ""),
        "problems": list(payload.get("problems") or []),
    }
    try:
        record_plugin_audit(
            action=action,
            package_id=result.package_id or str(payload.get("package_id") or ""),
            version=result.version or str(payload.get("version") or ""),
            error=str(payload.get("error") or ""),
            detail=detail,
            actor=actor,
        )
    except Exception as exc:  # noqa: BLE001 审计记录失败不得阻断安装 / 升级主流程
        logger.warning("运行时插件归档操作审计写入失败：%s", str(exc))
