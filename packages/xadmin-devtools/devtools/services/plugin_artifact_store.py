#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件归档制品库：把已安装归档的字节写入控制面数据库，供多节点自动拉取.

- 大小上限：``XADMIN_PLUGIN_ARTIFACT_MAX_BYTES``（env > settings > 默认 20 MiB，与上传上限一致）。
- 共享制品目录回退：``XADMIN_PLUGIN_ARTIFACT_DIR`` 配置后，超限或 DB 不可用时原子写入
  ``<dir>/<package_id>/<sha256>.xadminpkg``；读写删清理均做路径安全校验（拒 ``..``/斜杠/符号链接）。
- 写入 :func:`store_package_artifact`（容错返回 ``None``）/ :func:`store_package_artifact_checked`
  （失败返回 ``XADM-PKG-427`` 等结构化问题，供安装阶段 fail-closed）；读取 / 清理 / 版本匹配见
  :func:`fetch_package_artifact`、:func:`delete_package_artifacts`、:func:`prune_package_artifacts`、
  :func:`find_package_artifact_sha`；所有 DB 访问容错，未就绪 / 未迁移 / 异常返回空值不抛出。
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from common.core.package import Problem
from common.utils import get_logger
from devtools.services.plugin_archive_records import (
    ARTIFACT_FILE_SUFFIX as ARTIFACT_FILE_SUFFIX,
)
from devtools.services.plugin_archive_records import (
    artifact_file_meta,
    artifact_file_mtime,
    artifact_file_path,
    artifact_file_sha256,
    artifact_files,
    delete_artifact_dir,
    delete_artifact_file,
    find_artifact_sha_in_dir,
    list_dir_artifacts,
    read_artifact_file,
    write_artifact_file,
)

logger = get_logger(__name__)

#: 制品大小上限环境变量（正整数，单位字节）
ARTIFACT_MAX_BYTES_ENV = "XADMIN_PLUGIN_ARTIFACT_MAX_BYTES"
#: 制品大小上限缺省值（20 MiB，与上传上限默认口径一致）
DEFAULT_ARTIFACT_MAX_BYTES = 20 * 1024 * 1024
#: 制品入库失败问题码（无法建立完整性锚点）
ARTIFACT_ANCHOR_PROBLEM_CODE = "XADM-PKG-427"
#: 制品入库失败处置提示
ARTIFACT_ANCHOR_HINT = (
    "请调大 XADMIN_PLUGIN_ARTIFACT_MAX_BYTES 或配置 XADMIN_PLUGIN_ARTIFACT_DIR 共享制品目录，"
    "确保安装节点与其它节点都能取得制品锚点"
)
#: 共享制品目录环境变量（可选；配置后作为超大归档 / DB 不可用时的回退存储）
ARTIFACT_DIR_ENV = "XADMIN_PLUGIN_ARTIFACT_DIR"
#: 多节点版本强收敛开关环境变量（默认开启）
ARTIFACT_SYNC_VERSION_ENV = "XADMIN_PLUGIN_ARTIFACT_SYNC_VERSION"
#: 升级后默认保留的最近制品数量
DEFAULT_ARTIFACT_KEEP_COUNT = 2


def _django_ready() -> bool:
    """Django 是否已配置且模型可用（``AppConfig.ready()`` 期间 ``models_ready`` 已为 True，未就绪时制品库按容错语义返回空）。"""

    try:
        from django.apps import apps as django_apps
        from django.conf import settings

        return bool(settings.configured and django_apps.models_ready)
    except Exception:  # noqa: BLE001 未配置 Django 时按未就绪处理
        return False


def _positive_int(raw: Any) -> int | None:
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def artifact_max_bytes() -> int:
    """制品大小上限（字节）：环境变量优先，其次 Django settings 同名项，默认 20 MiB。"""

    env_value = _positive_int(os.environ.get(ARTIFACT_MAX_BYTES_ENV, ""))
    if env_value is not None:
        return env_value
    try:
        from django.conf import settings

        if settings.configured:
            configured = _positive_int(getattr(settings, "XADMIN_PLUGIN_ARTIFACT_MAX_BYTES", ""))
            if configured is not None:
                return configured
    except Exception:  # noqa: BLE001 未配置 Django 时回落默认上限
        return DEFAULT_ARTIFACT_MAX_BYTES
    return DEFAULT_ARTIFACT_MAX_BYTES


def _bool_text(raw: Any) -> bool | None:
    text = str(raw).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return None


def artifact_sync_version_enabled() -> bool:
    """是否开启多节点版本强收敛：环境变量优先，其次同名 settings，默认开启。"""

    parsed = _bool_text(os.environ.get(ARTIFACT_SYNC_VERSION_ENV, ""))
    if parsed is not None:
        return parsed
    try:
        from django.conf import settings

        if settings.configured:
            configured = _bool_text(getattr(settings, "XADMIN_PLUGIN_ARTIFACT_SYNC_VERSION", ""))
            if configured is not None:
                return configured
    except Exception:  # noqa: BLE001 未配置 Django 时回落默认开启
        return True
    return True


def artifact_dir() -> Path | None:
    """共享制品目录：环境变量优先，其次同名 settings；为空 / 非法返回 ``None``（不自动创建）。"""

    raw = str(os.environ.get(ARTIFACT_DIR_ENV, "") or "").strip()
    if not raw:
        try:
            from django.conf import settings

            if settings.configured:
                raw = str(getattr(settings, "XADMIN_PLUGIN_ARTIFACT_DIR", "") or "").strip()
        except Exception:  # noqa: BLE001 未配置 Django 时按未配置目录处理
            raw = ""
    if not raw or "\x00" in raw:
        return None
    try:
        return Path(raw).expanduser()
    except (OSError, ValueError):
        return None


def _artifact_meta(row: Any) -> dict[str, Any]:
    return {
        "package_id": row.package_id,
        "version": row.version,
        "artifact_sha256": row.artifact_sha256,
        "size": int(row.size),
        "created_at": row.created_at.isoformat() if row.created_at else "",
        "updated_at": row.updated_at.isoformat() if row.updated_at else "",
    }


def get_package_artifact_record(package_id: str, sha256: str) -> dict[str, Any] | None:
    """读取指定包 + sha256 的制品元数据（不含内容；无记录 / 不可用返回 ``None``）。"""

    package_text = str(package_id or "").strip()
    sha_text = str(sha256 or "").strip().lower()
    if not package_text or not sha_text:
        return None
    if _django_ready():
        try:
            from devtools.models import PackageArtifact

            row = (
                PackageArtifact.objects.filter(package_id=package_text, artifact_sha256=sha_text)
                .only("package_id", "version", "artifact_sha256", "size", "created_at", "updated_at")
                .first()
            )
            if row is not None:
                return _artifact_meta(row)
        except Exception as exc:  # noqa: BLE001 查询失败仅告警
            logger.warning("读取插件制品记录失败：package=%s error=%s", package_text, str(exc))
    base = artifact_dir()
    path = artifact_file_path(base, package_text, sha_text)
    if path is None:
        return None
    try:
        if path.is_symlink() or not path.is_file():
            return None
        return artifact_file_meta(package_text, "", sha_text, path.stat().st_size, path)
    except OSError:
        return None


def _store_artifact_db(package_text: str, version: str, sha_text: str, data: bytes) -> dict[str, Any] | None:
    try:
        from devtools.models import PackageArtifact

        row, _created = PackageArtifact.objects.update_or_create(
            package_id=package_text,
            artifact_sha256=sha_text,
            defaults={
                "version": str(version or "")[:64],
                "size": len(data),
                "content": data,
            },
        )
        return {
            "package_id": row.package_id,
            "version": row.version,
            "artifact_sha256": row.artifact_sha256,
            "size": int(row.size),
        }
    except Exception as exc:  # noqa: BLE001 制品写入是旁路，失败不阻断安装
        logger.warning("写入插件制品库失败：package=%s error=%s", package_text, str(exc))
        return None


def _artifact_anchor_problem(package_id: str, message: str, *, path: str = "") -> Problem:
    return Problem(
        code=ARTIFACT_ANCHOR_PROBLEM_CODE, message=f"{message}（{ARTIFACT_ANCHOR_HINT}）", package=package_id, path=path
    )


def store_package_artifact_checked(
    package_id: str,
    version: str,
    sha256: str,
    archive_path: str | Path,
    *,
    require_anchor: bool = True,
) -> tuple[dict[str, Any] | None, Problem | None]:
    """写入归档到制品库并返回 ``(元数据, 失败问题)``；失败问题为专用锚点码 ``XADM-PKG-427``.

    ``require_anchor=False`` 表示当前进程控制面 DB 不可用（如无 DB 的单机文件状态场景）：
    此时 DB 写入失败退化为告警不阻断，超限 / 摘要冲突仍返回失败问题。
    """

    package_text = str(package_id or "").strip()
    sha_text = str(sha256 or "").strip().lower()
    if not package_text or not sha_text:
        return None, _artifact_anchor_problem(package_text, "制品入库参数不完整，无法建立完整性锚点")
    path = Path(archive_path)
    if not path.is_file():
        logger.warning("归档制品写入失败：归档不存在 %s（package=%s）", path, package_text)
        return None, _artifact_anchor_problem(package_text, "归档不存在，无法建立完整性锚点", path=str(path))
    limit = artifact_max_bytes()
    try:
        size = path.stat().st_size
    except OSError as exc:
        logger.warning("读取归档制品失败：package=%s path=%s error=%s", package_text, path, str(exc))
        return None, _artifact_anchor_problem(package_text, f"读取归档失败：{exc}", path=str(path))
    if size > limit:
        try:
            actual = artifact_file_sha256(path)
        except OSError as exc:
            logger.warning("读取归档制品失败：package=%s path=%s error=%s", package_text, path, str(exc))
            return None, _artifact_anchor_problem(package_text, f"读取归档失败：{exc}", path=str(path))
        if actual != sha_text:
            message = f"归档制品摘要不一致：package={package_text} expected={sha_text} actual={actual}"
            logger.warning("%s", message)
            return None, Problem(code="XADM-PKG-402", message=message, package=package_text, path=str(path))
        stored_file = write_artifact_file(artifact_dir(), package_text, version, sha_text, path)
        if stored_file is not None:
            logger.info(
                "归档制品超过大小上限，已写入共享制品目录：package=%s size=%s path=%s",
                package_text,
                size,
                stored_file["path"],
            )
            return stored_file, None
        logger.warning(
            "归档制品超过大小上限未写入制品库：package=%s size=%s limit=%s（安装节点自身最先无法通过完整性复核，"
            "其它节点（节点 B）随后无法自动拉取；可调大 %s 或配置 %s）",
            package_text,
            size,
            limit,
            ARTIFACT_MAX_BYTES_ENV,
            ARTIFACT_DIR_ENV,
        )
        return None, _artifact_anchor_problem(
            package_text,
            f"归档超过制品库上限（size={size} > limit={limit}），完整性锚点无法建立",
            path=str(path),
        )
    try:
        data = path.read_bytes()
    except OSError as exc:
        logger.warning("读取归档制品失败：package=%s path=%s error=%s", package_text, path, str(exc))
        return None, _artifact_anchor_problem(package_text, f"读取归档失败：{exc}", path=str(path))
    actual = hashlib.sha256(data).hexdigest()
    if actual != sha_text:
        message = f"归档制品摘要不一致：package={package_text} expected={sha_text} actual={actual}"
        logger.warning("%s", message)
        return None, Problem(code="XADM-PKG-402", message=message, package=package_text, path=str(path))
    stored = _store_artifact_db(package_text, version, sha_text, data) if _django_ready() else None
    if stored is not None:
        return stored, None
    stored_file = write_artifact_file(artifact_dir(), package_text, version, sha_text, path)
    if stored_file is not None:
        return stored_file, None
    if not require_anchor:
        logger.warning(
            "归档制品未写入控制面制品库（控制面不可用且未配置共享制品目录）：package=%s version=%s",
            package_text,
            version,
        )
        return None, None
    return None, _artifact_anchor_problem(
        package_text, "制品库不可用且未配置共享制品目录，完整性锚点无法建立", path=str(path)
    )


def store_package_artifact(
    package_id: str,
    version: str,
    sha256: str,
    archive_path: str | Path,
) -> dict[str, Any] | None:
    """把已校验归档写入制品库；超限 / 摘要不一致 / 写入失败均告警返回 ``None``.

    超过大小上限或数据库不可用时，若配置了共享制品目录则回退写入目录文件
    （返回 ``storage="file"`` 元数据）；目录也未配置 / 不可写时返回 ``None``。
    """

    stored, _problem = store_package_artifact_checked(package_id, version, sha256, archive_path)
    return stored


def fetch_package_artifact(package_id: str, sha256: str) -> bytes | None:
    """按包 + sha256 读取制品字节（DB 优先，目录回退；无记录 / 异常返回 ``None``）。"""

    package_text = str(package_id or "").strip()
    sha_text = str(sha256 or "").strip().lower()
    if not package_text or not sha_text:
        return None
    if _django_ready():
        try:
            from devtools.models import PackageArtifact

            row = (
                PackageArtifact.objects.filter(package_id=package_text, artifact_sha256=sha_text)
                .only("content")
                .first()
            )
            if row is not None:
                content = row.content
                return bytes(content) if content is not None else b""
        except Exception as exc:  # noqa: BLE001 查询失败回退共享制品目录
            logger.warning("读取插件制品内容失败：package=%s error=%s", package_text, str(exc))
    return read_artifact_file(artifact_dir(), package_text, sha_text)


def delete_package_artifacts(package_id: str, sha256: str | None = None) -> int:
    """删除指定包（或指定 sha256）的制品行与共享目录文件，返回删除数量（异常返回已删数）。"""

    package_text = str(package_id or "").strip()
    if not package_text:
        return 0
    removed = 0
    if _django_ready():
        try:
            from devtools.models import PackageArtifact

            query = PackageArtifact.objects.filter(package_id=package_text)
            sha_text = str(sha256 or "").strip().lower()
            if sha_text:
                query = query.filter(artifact_sha256=sha_text)
            deleted, _detail = query.delete()
            removed += int(deleted)
        except Exception as exc:  # noqa: BLE001 删除失败仅告警
            logger.warning("删除插件制品失败：package=%s error=%s", package_text, str(exc))
    sha_text = str(sha256 or "").strip().lower()
    if sha_text:
        removed += delete_artifact_file(artifact_dir(), package_text, sha_text)
    else:
        removed += delete_artifact_dir(artifact_dir(), package_text)
    return removed


def _artifact_candidates(package_id: str) -> list[tuple[float, str, str]]:
    """收集 DB 行与共享目录文件的 (时间戳, sha256, 来源) 候选，按时间倒序。"""

    candidates: list[tuple[float, str, str]] = []
    if _django_ready():
        try:
            from devtools.models import PackageArtifact

            rows = PackageArtifact.objects.filter(package_id=package_id).values_list(
                "artifact_sha256", "updated_at", "created_at"
            )
            for sha, updated, created in rows:
                stamp = updated or created
                timestamp = stamp.timestamp() if stamp is not None else 0.0
                candidates.append((timestamp, str(sha).strip().lower(), "db"))
        except Exception as exc:  # noqa: BLE001 读取候选失败仅告警
            logger.warning("读取插件制品候选失败：package=%s error=%s", package_id, str(exc))
    for path in artifact_files(artifact_dir(), package_id):
        candidates.append((artifact_file_mtime(path), path.stem.strip().lower(), "file"))
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates


def _delete_db_artifact_shas(package_id: str, shas: set[str]) -> int:
    if not shas or not _django_ready():
        return 0
    try:
        from devtools.models import PackageArtifact

        deleted, _detail = PackageArtifact.objects.filter(
            package_id=package_id, artifact_sha256__in=sorted(shas)
        ).delete()
        return int(deleted)
    except Exception as exc:  # noqa: BLE001 清理失败仅告警
        logger.warning("清理旧插件制品失败：package=%s error=%s", package_id, str(exc))
        return 0


def prune_package_artifacts(
    package_id: str,
    keep_sha256: str | Iterable[str] = "",
    *,
    keep_count: int = DEFAULT_ARTIFACT_KEEP_COUNT,
    keep_sha256s: Iterable[str] | None = None,
) -> int:
    """保留显式指定与最近 ``keep_count`` 个制品，清理其余 DB 行与目录文件，返回删除数量。"""

    package_text = str(package_id or "").strip()
    if not package_text:
        return 0
    keep: set[str] = set()
    if isinstance(keep_sha256, str):
        text = keep_sha256.strip().lower()
        if text:
            keep.add(text)
    else:
        keep.update(str(item).strip().lower() for item in keep_sha256 if str(item).strip())
    for item in keep_sha256s or ():
        text = str(item or "").strip().lower()
        if text:
            keep.add(text)
    candidates = _artifact_candidates(package_text)
    if not candidates:
        return 0
    latest: set[str] = set()
    limit = max(0, int(keep_count))
    for _timestamp, sha, _origin in candidates:
        if len(latest) >= limit:
            break
        latest.add(sha)
    keep.update(latest)
    db_stale = {sha for _ts, sha, origin in candidates if origin == "db" and sha not in keep}
    file_stale = {sha for _ts, sha, origin in candidates if origin == "file" and sha not in keep}
    removed = _delete_db_artifact_shas(package_text, db_stale)
    for sha in sorted(file_stale):
        removed += delete_artifact_file(artifact_dir(), package_text, sha)
    return removed


def list_package_artifacts(package_id: str | None = None) -> list[dict[str, Any]]:
    """列出制品元数据（诊断 / 测试用，不返回 content；合并共享目录项并标注 ``storage="file"``）。"""

    package_text = str(package_id or "").strip()
    records: list[dict[str, Any]] = []
    if _django_ready():
        try:
            from devtools.models import PackageArtifact

            query = PackageArtifact.objects.all()
            if package_text:
                query = query.filter(package_id=package_text)
            rows = query.order_by("package_id", "-created_at", "-id")
            records.extend(_artifact_meta(row) for row in rows)
        except Exception as exc:  # noqa: BLE001 查询失败仅告警
            logger.warning("列出插件制品失败：error=%s", str(exc))
    records.extend(list_dir_artifacts(artifact_dir(), package_text))
    return records


def find_package_artifact_sha(package_id: str, version: str) -> str:
    """按包 id + 版本匹配最近写入的制品 sha（DB 优先，其次共享制品目录内归档清单）。"""

    package_text = str(package_id or "").strip()
    version_text = str(version or "").strip()
    if not package_text or not version_text:
        return ""
    if _django_ready():
        try:
            from devtools.models import PackageArtifact

            found = (
                PackageArtifact.objects.filter(package_id=package_text, version=version_text)
                .order_by("-updated_at", "-created_at", "-id")
                .values_list("artifact_sha256", flat=True)
                .first()
            )
            if found:
                return str(found).strip().lower()
        except Exception as exc:  # noqa: BLE001 查询失败回退共享制品目录
            logger.warning("按版本匹配插件制品失败：package=%s error=%s", package_text, str(exc))
    return find_artifact_sha_in_dir(artifact_dir(), package_text, version_text)
