#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin package purge / restore``：备份、确认、事务删除、恢复与审计。

- ``purge``：按 package id 或 app label 定位已发现包（未发现时回退到已卸载插件墓碑
  ``plugins/.removed/<id>``，临时注册其模型），收集 ``manifest.backend.apps``
  对应已装配 AppConfig 的 concrete managed 模型；``--dry-run`` 只读统计各模型行数，
  不写盘不删除；非 dry-run 必须提供 ``--backup <dir>`` 与精确匹配 ``manifest.id`` 的
  ``--confirm <package_id>``（否则 ``XADM-PKG-407``），先用 ``dumpdata`` 生成 fixture
  与带 sha256 的 ``.meta.json`` sidecar，再在事务内删除模型数据并写操作审计；
  备份失败 ``408`` 不删除，删除失败回滚 ``425``。
- ``restore``：校验备份文件存在且为 fixture JSON 列表、sidecar ``sha256`` 与备份内容一致
  （否则 ``408``），事务内 ``loaddata`` 恢复（失败回滚 ``425``），成功后写审计日志。
"""

from __future__ import annotations

import datetime
import hashlib
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from django.apps import apps as django_apps
from django.core.management import call_command
from django.db import transaction
from django.utils import timezone

from audit.contracts import OperationLog
from common.core.package import PackageManifest, PackageRecord, Problem, discover_package_records
from common.utils import get_logger
from devtools.services.plugin_runtime_control import (
    ControlPlaneBusyError,
    control_plane_lock,
    control_plane_problem,
)

from .output import CliResult
from .package_purge_output import (
    purge_failure,
    purge_success_result,
    restore_failure,
    restore_lines,
    restore_payload,
)
from .package_purge_removed import activate_removed_models, resolve_removed_record

logger = get_logger(__name__)

_CHANGES_MAX_LENGTH = 4096


def _resolve_record(raw_id: str) -> PackageRecord | None:
    """按 package id 或 app label 定位已发现包记录。"""

    for record in discover_package_records():
        if record.manifest.id == raw_id or raw_id in record.manifest.backend.apps:
            return record
    return None


def _collect_installed_models(app_labels: tuple[str, ...]) -> tuple[list[str], list[Any]]:
    """收集已装配 app 的 concrete managed 非代理模型，返回（已装配 app，排序后模型）。"""

    installed: list[str] = []
    by_label: dict[str, Any] = {}
    for raw in app_labels:
        label = str(raw).split(".", 1)[0]
        if not label or label in installed:
            continue
        try:
            config = django_apps.get_app_config(label)
        except LookupError:
            continue
        installed.append(label)
        for model in config.get_models():
            meta = model._meta
            if meta.auto_created or meta.proxy or not meta.managed:
                continue
            by_label[str(meta.label)] = model
    return installed, [by_label[label] for label in sorted(by_label)]


def _count_rows(models: list[Any]) -> dict[str, int]:
    """只读统计各模型当前行数（键为 ``app_label.ModelName``）。"""

    return {str(model._meta.label): int(model.objects.count()) for model in models}


def _create_backup(
    raw_backup_dir: str,
    manifest: PackageManifest,
    installed_apps: list[str],
    models: list[Any],
    tables: list[str],
    row_counts: dict[str, int],
) -> Path:
    """生成 fixture 备份文件与 sidecar 元数据（含 sha256），返回备份文件路径。"""

    now = timezone.now().astimezone(datetime.UTC)
    backup_dir = Path(raw_backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_file = backup_dir / f"{manifest.id}-{now.strftime('%Y%m%dT%H%M%SZ')}.json"
    if installed_apps:
        # dumpdata 在 TTY 下会往 stdout 打进度；重定向兜底保证 --json stdout 纯净
        with redirect_stdout(io.StringIO()):
            call_command("dumpdata", *installed_apps, output=str(backup_file), indent=2, natural_foreign=True)
    else:
        backup_file.write_text("[]\n", encoding="utf-8")
    digest = hashlib.sha256(backup_file.read_bytes()).hexdigest()
    meta = {
        "package_id": manifest.id,
        "version": manifest.version,
        "apps": list(manifest.backend.apps),
        "models": [str(model._meta.label) for model in models],
        "tables": tables,
        "row_counts": row_counts,
        "backup_file": str(backup_file),
        "sha256": digest,
        "created_at": now.isoformat(),
    }
    sidecar = Path(f"{backup_file}.meta.json")
    sidecar.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return backup_file


def _delete_models(models: list[Any]) -> int:
    """事务内逐个删除模型全部数据并返回删除总数（异常整体回滚）。"""

    total = 0
    with transaction.atomic():
        for model in models:
            deleted, _rows = model.objects.all().delete()
            total += int(deleted)
    return total


def _write_audit(
    *,
    module: str,
    object_pk: str | None,
    path: str | None,
    summary: str,
    changes: dict[str, Any],
) -> int | None:
    """写入操作审计日志；失败仅告警并返回 None，不阻断主操作。"""

    try:
        with transaction.atomic():
            log = OperationLog.objects.create(
                module=module[:64],
                object_pk=(object_pk or "")[:64] or None,
                path=(path or "")[:400] or None,
                method="CLI",
                body=summary,
                response_result=summary,
                changes=json.dumps(changes, ensure_ascii=False, default=str)[:_CHANGES_MAX_LENGTH],
            )
            pk: Any = log.pk
            return int(pk) if pk is not None else None
    except Exception:  # noqa: BLE001 审计旁路失败仅告警，不阻断主操作
        logger.warning("写入包 purge/restore 审计日志失败", exc_info=True)
        return None


def _validate_purge_options(manifest: PackageManifest, options: dict[str, Any]) -> tuple[str, Problem | None]:
    """校验非 dry-run 的 ``--backup`` 与 ``--confirm``；返回（备份目录，问题或 None）。"""

    raw_backup = str(options.get("backup") or "").strip()
    if options.get("dry_run"):
        return raw_backup, None
    confirm = options.get("confirm")
    missing: list[str] = []
    if not raw_backup:
        missing.append("--backup <dir>")
    if (str(confirm) if confirm is not None else "") != manifest.id:
        missing.append(f"--confirm {manifest.id}（当前：{confirm if confirm else '未提供'}）")
    if not missing:
        return raw_backup, None
    message = f"危险操作缺少或未匹配确认参数：{'；'.join(missing)}"
    return raw_backup, Problem(code="XADM-PKG-407", message=message, package=manifest.id)


def _execute_purge(
    *,
    manifest: PackageManifest,
    installed_apps: list[str],
    models: list[Any],
    labels: list[str],
    tables: list[str],
    row_counts: dict[str, int],
    raw_backup: str,
    options: dict[str, Any],
) -> CliResult:
    """执行备份 → 事务删除 → 审计；失败按 408/425 返回且不丢备份。"""

    try:
        backup_file = _create_backup(raw_backup, manifest, installed_apps, models, tables, row_counts)
    except Exception as exc:  # noqa: BLE001 备份/IO 失败统一转 XADM-PKG-408 且不删除
        message = f"备份失败（未删除任何数据）：{exc}"
        problem = Problem(code="XADM-PKG-408", message=message, package=manifest.id, path=raw_backup)
        return purge_failure(
            package_id=manifest.id,
            dry_run=False,
            problem=problem,
            models=labels,
            tables=tables,
            row_counts=row_counts,
        )

    backup_path = str(backup_file)
    try:
        deleted_rows = _delete_models(models)
    except Exception as exc:  # noqa: BLE001 删除失败已回滚，统一转 XADM-PKG-425 并保留备份
        message = f"删除包数据失败（已回滚，备份保留）：{exc}"
        problem = Problem(code="XADM-PKG-425", message=message, package=manifest.id, path=backup_path)
        return purge_failure(
            package_id=manifest.id,
            dry_run=False,
            problem=problem,
            backup=backup_path,
            models=labels,
            tables=tables,
            row_counts=row_counts,
        )

    summary = f"xadmin package purge {manifest.id} {manifest.version} backup={backup_path} deleted_rows={deleted_rows}"
    audit_log_id = _write_audit(
        module="devtools:package:purge",
        object_pk=manifest.id,
        path=backup_path,
        summary=summary,
        changes={
            "action": "purge",
            "package_id": manifest.id,
            "version": manifest.version,
            "apps": list(manifest.backend.apps),
            "models": labels,
            "tables": tables,
            "row_counts": row_counts,
            "backup": backup_path,
            "deleted_rows": deleted_rows,
        },
    )
    logger.info(
        "xadmin package purge 完成：package=%s version=%s backup=%s deleted_rows=%s",
        manifest.id,
        manifest.version,
        backup_path,
        deleted_rows,
    )
    return purge_success_result(
        manifest=manifest,
        dry_run=False,
        models=models,
        tables=tables,
        row_counts=row_counts,
        backup=backup_path,
        deleted_rows=deleted_rows,
        audit_log_id=audit_log_id,
        options=options,
    )


def _run_purge_for_record(record: PackageRecord, dry_run: bool, options: dict[str, Any]) -> CliResult:
    manifest = record.manifest
    installed_apps, models = _collect_installed_models(manifest.backend.apps)
    labels = [str(model._meta.label) for model in models]
    tables = [str(model._meta.db_table) for model in models]

    raw_backup, option_problem = _validate_purge_options(manifest, options)
    if option_problem is not None:
        return purge_failure(
            package_id=manifest.id,
            dry_run=dry_run,
            problem=option_problem,
            models=labels,
            tables=tables,
        )

    try:
        row_counts = _count_rows(models)
    except Exception as exc:  # noqa: BLE001 数据库统计异常统一转 XADM-PKG-001
        problem = Problem(code="XADM-PKG-001", message=f"统计模型行数失败：{exc}", package=manifest.id)
        return purge_failure(
            package_id=manifest.id,
            dry_run=dry_run,
            problem=problem,
            models=labels,
            tables=tables,
        )

    if dry_run:
        return purge_success_result(
            manifest=manifest,
            dry_run=True,
            models=models,
            tables=tables,
            row_counts=row_counts,
            backup=None,
            deleted_rows=0,
            audit_log_id=None,
            options=options,
        )
    return _execute_purge(
        manifest=manifest,
        installed_apps=installed_apps,
        models=models,
        labels=labels,
        tables=tables,
        row_counts=row_counts,
        raw_backup=raw_backup,
        options=options,
    )


def run_package_purge_command(options: dict[str, Any]) -> CliResult:
    """``xadmin package purge <package_id>``：备份后事务删除包所属 app 的模型数据。"""

    raw_id = str(options.get("package_id") or "").strip()
    dry_run = bool(options.get("dry_run"))
    record = _resolve_record(raw_id)
    tombstone = None
    if record is None:
        record, tombstone = resolve_removed_record(raw_id)
    if record is None:
        problem = Problem(code="XADM-PKG-301", message=f"未找到已安装包：{raw_id}", package=raw_id)
        return purge_failure(package_id=raw_id, dry_run=dry_run, problem=problem)

    with activate_removed_models(record, tombstone):
        if dry_run:
            return _run_purge_for_record(record, dry_run, options)
        try:
            with control_plane_lock(owner=f"package-purge:{record.manifest.id}"):
                return _run_purge_for_record(record, dry_run, options)
        except ControlPlaneBusyError as exc:
            problem = control_plane_problem(exc, record.manifest.id)
            return purge_failure(package_id=record.manifest.id, dry_run=False, problem=problem)


def _read_backup_meta(backup_file: Path) -> dict[str, Any]:
    """读取 purge 备份 sidecar 元数据（缺失/非法返回空字典，仅供审计摘要使用）。"""

    sidecar = Path(f"{backup_file}.meta.json")
    if not sidecar.is_file():
        return {}
    try:
        meta: Any = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def _verify_backup_checksum(backup_file: Path, backup_raw: str) -> Problem | None:
    """按 sidecar 的 sha256 校验备份内容；sidecar 缺失 / 无 sha256 时跳过校验（兼容旧备份）。"""

    meta = _read_backup_meta(backup_file)
    expected = str(meta.get("sha256") or "").strip().lower()
    if not expected:
        return None
    try:
        actual = hashlib.sha256(backup_file.read_bytes()).hexdigest()
    except OSError as exc:
        return Problem(code="XADM-PKG-408", message=f"读取备份文件失败：{exc}", path=backup_raw)
    if actual != expected:
        return Problem(
            code="XADM-PKG-408",
            message=(
                f"备份文件 sha256 校验失败：sidecar 记录 {expected}，实际 {actual}；"
                "备份可能被篡改或损坏，请停止恢复并重新执行 purge 生成备份"
            ),
            path=backup_raw,
        )
    return None


def run_package_restore_command(options: dict[str, Any]) -> CliResult:
    """``xadmin package restore <backup_file>``：事务内从 purge 备份 fixture 恢复数据。"""

    raw_backup = str(options.get("backup_file") or "")
    backup_path = Path(raw_backup)
    if not raw_backup or not backup_path.is_file():
        problem = Problem(
            code="XADM-PKG-408",
            message=f"备份文件不存在或不可读：{raw_backup or '未提供路径'}",
            path=raw_backup,
        )
        return restore_failure(raw_backup, problem)

    checksum_problem = _verify_backup_checksum(backup_path, raw_backup)
    if checksum_problem is not None:
        return restore_failure(raw_backup, checksum_problem)

    try:
        content: Any = json.loads(backup_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problem = Problem(code="XADM-PKG-408", message=f"备份文件读取或 JSON 解析失败：{exc}", path=raw_backup)
        return restore_failure(raw_backup, problem)
    if not isinstance(content, list):
        problem = Problem(
            code="XADM-PKG-408",
            message="备份文件格式非法：顶层必须是 fixture JSON 列表",
            path=raw_backup,
        )
        return restore_failure(raw_backup, problem)

    try:
        if content:
            with transaction.atomic():
                call_command("loaddata", str(backup_path), verbosity=0)
    except Exception as exc:  # noqa: BLE001 装载失败已回滚，统一转 XADM-PKG-425
        problem = Problem(code="XADM-PKG-425", message=f"恢复备份失败（已回滚）：{exc}", path=raw_backup)
        return restore_failure(raw_backup, problem)

    meta = _read_backup_meta(backup_path)
    package_id = str(meta.get("package_id") or "")
    version = str(meta.get("version") or "")
    summary = (
        f"xadmin package restore backup={raw_backup} "
        f"package_id={package_id or '-'} version={version or '-'} restored=true"
    )
    changes: dict[str, Any] = {"action": "restore", "backup": raw_backup, "restored": True}
    if package_id:
        changes["package_id"] = package_id
    if version:
        changes["version"] = version
    audit_log_id = _write_audit(
        module="devtools:package:restore",
        object_pk=package_id or backup_path.name,
        path=raw_backup,
        summary=summary,
        changes=changes,
    )
    logger.info("xadmin package restore 完成：backup=%s audit_log_id=%s", raw_backup, audit_log_id)
    payload = restore_payload(ok=True, backup=raw_backup, audit_log_id=audit_log_id)
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.extend(restore_lines(payload))
    return result
