#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin package upgrade / remove``：包升级预检执行与保留数据卸载。

- ``upgrade``：加载并校验目标包清单，按已安装记录对比版本并做注册表级依赖/契约校验；
  输出 ``validate`` / ``contracts`` / ``migrate`` / ``seeds`` 步骤计划。默认拒绝降级
  （``XADM-PKG-426``，显式 ``--allow-downgrade`` 放行）。``--dry-run`` 只输出计划，
  不执行命令、不写库、不写盘；非 dry-run 依次执行 ``migrate`` 与 ``load_init_json``，
  步骤失败统一转 ``XADM-PKG-422``，成功写审计日志。已知限制：升级不自动安装新版新增依赖，
  需在新版本包根手工执行依赖安装（如 ``uv pip install -e <包根>`` / ``uv sync``）。
- ``remove``：按 package id 或 app label 定位已安装包，读取配置计算 ``XADMIN_APPS`` 中待移除项；
  ``--dry-run`` 只输出计划；非 dry-run 要求 ``--confirm <package_id>`` 精确匹配（否则
  ``XADM-PKG-407``），写回配置时仅移除匹配项并保留其它配置；不删除任何数据/模型/文件，
  并在持久化插件目录写入墓碑登记供 ``purge`` / ``upgrade_check`` 定位已卸载包。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management import call_command
from packaging.version import InvalidVersion, Version

from common.core.package import (
    MANIFEST_FILENAME,
    PackageManifest,
    PackageManifestError,
    PackageRecord,
    Problem,
    discover_package_records,
    host_version,
    load_package_manifest,
    validate_package_manifest,
    validate_package_registry,
)
from common.core.package.removed import record_removed_package
from common.plugin_sdk import PLUGIN_SDK_VERSION
from common.utils import get_logger
from devtools.services.plugin_runtime_control import (
    ControlPlaneBusyError,
    control_plane_lock,
    control_plane_problem,
)

from .output import CliResult, format_table, problem_to_dict, problems_to_error_lines
from .package_config import ConfigError, find_default_config, matches_app, read_config, write_removed_config
from .package_remove_cli import remove_failure as _remove_failure
from .package_remove_cli import remove_lines as _remove_lines
from .package_remove_cli import remove_payload as _remove_payload
from .package_remove_locator import (
    RemoveSubject,
    locate_unimportable_subject,
    subject_from_config,
    subject_from_record,
)

logger = get_logger(__name__)


def _resolve_host(options: dict[str, Any]) -> str:
    host = options.get("host")
    if host:
        return str(host).strip()
    return str(host_version() or "").strip()


def _manifest_file(manifest: PackageManifest) -> str:
    return str(Path(manifest.root) / MANIFEST_FILENAME)


def _dedupe_problems(problems: list[Problem]) -> list[Problem]:
    seen: set[tuple[str, str, str, str, str]] = set()
    unique: list[Problem] = []
    for problem in problems:
        key = (problem.code, problem.message, problem.package, problem.module, problem.path)
        if key in seen:
            continue
        seen.add(key)
        unique.append(problem)
    return unique


def _manifest_problems(manifest: PackageManifest, host: str) -> list[Problem]:
    manifest_file = _manifest_file(manifest)
    return [
        Problem(
            code=problem.code,
            message=problem.message,
            package=problem.package or manifest.id,
            module=problem.module,
            path=problem.path or manifest_file,
        )
        for problem in validate_package_manifest(manifest, host_version=host, sdk_backend_version=PLUGIN_SDK_VERSION)
    ]


def _matches_record(record: PackageRecord, manifest: PackageManifest) -> bool:
    if record.manifest.id == manifest.id:
        return True
    return bool(set(record.manifest.backend.apps) & set(manifest.backend.apps))


def _merged_records(
    records: list[PackageRecord],
    manifest: PackageManifest,
    manifest_file: str,
) -> list[PackageRecord]:
    """用新清单替换同 id / 同 app 记录，供注册表级校验复用现有包集合。"""

    merged: list[PackageRecord] = []
    replaced = False
    for record in records:
        if _matches_record(record, manifest):
            if not replaced:
                merged.append(
                    PackageRecord(
                        manifest=manifest,
                        source="xadmin.json",
                        entry=record.entry,
                        manifest_path=manifest_file,
                        registered=record.registered,
                    )
                )
                replaced = True
            continue
        merged.append(record)
    return merged


def _plan_steps(manifest: PackageManifest) -> list[dict[str, Any]]:
    return [
        {"step": "validate", "status": "planned", "detail": "清单字段与宿主/SDK 兼容"},
        {"step": "contracts", "status": "planned", "detail": "契约/依赖闭合"},
        {"step": "migrate", "status": "planned", "apps": list(manifest.backend.apps)},
        {"step": "seeds", "status": "planned", "paths": list(manifest.seeds)},
    ]


def _run_step(
    manifest: PackageManifest,
    step: dict[str, Any],
    action: Callable[[], None],
    problems: list[Problem],
) -> bool:
    try:
        action()
    except Exception as exc:  # noqa: BLE001 统一转 XADM-PKG-422 问题码并保留原始错误文案
        step["status"] = "failed"
        step["detail"] = f"执行失败：{exc}"
        problems.append(
            Problem(
                code="XADM-PKG-422",
                message=f"包升级步骤 {step['step']} 执行失败：{exc}",
                package=manifest.id,
                path=_manifest_file(manifest),
            )
        )
        return False
    step["status"] = "done"
    return True


def _execute_upgrade_steps(
    manifest: PackageManifest,
    steps: list[dict[str, Any]],
    options: dict[str, Any],
    problems: list[Problem],
) -> None:
    by_name = {step["step"]: step for step in steps}
    migrate_step = by_name["migrate"]
    apps = list(manifest.backend.apps)
    if options.get("skip_migrate"):
        migrate_step["status"] = "skipped"
        migrate_step["detail"] = "--skip-migrate：跳过迁移"
    elif not apps:
        migrate_step["status"] = "skipped"
        migrate_step["detail"] = "清单未声明 apps，跳过迁移"
    else:
        migrate_step["detail"] = f"迁移应用：{', '.join(apps)}"
        if not _run_step(
            manifest,
            migrate_step,
            lambda: call_command("migrate", *apps, interactive=False, verbosity=0),
            problems,
        ):
            return

    seed_step = by_name["seeds"]
    if options.get("skip_seeds"):
        seed_step["status"] = "skipped"
        seed_step["detail"] = "--skip-seeds：跳过种子装载"
    elif not manifest.seeds:
        seed_step["status"] = "skipped"
        seed_step["detail"] = "清单未声明 seeds，跳过种子装载"
    else:
        seed_step["detail"] = f"装载种子：{', '.join(manifest.seeds)}"
        _run_step(
            manifest,
            seed_step,
            lambda: call_command("load_init_json", verbosity=0),
            problems,
        )


def _upgrade_payload(
    package_id: str,
    from_version: str,
    to_version: str,
    dry_run: bool,
    steps: list[dict[str, Any]],
    problems: list[Problem],
) -> dict[str, Any]:
    return {
        "ok": not problems,
        "package_id": package_id,
        "from_version": from_version,
        "to_version": to_version,
        "dry_run": dry_run,
        "steps": steps,
        "problems": [problem_to_dict(problem) for problem in problems],
    }


def _upgrade_failure(
    package_id: str,
    from_version: str,
    to_version: str,
    dry_run: bool,
    problems: list[Problem],
    steps: list[dict[str, Any]] | None = None,
) -> CliResult:
    payload = _upgrade_payload(package_id, from_version, to_version, dry_run, steps or [], problems)
    return CliResult(payload=payload, error_lines=problems_to_error_lines(problems), exit_code=1)


def _upgrade_lines(payload: dict[str, Any]) -> list[str]:
    mode = "dry-run（未执行命令、未写盘）" if payload["dry_run"] else "执行"
    lines = [
        f"[xadmin package upgrade] {payload['package_id']} "
        f"{payload['from_version'] or '-'} -> {payload['to_version'] or '-'}（{mode}）"
    ]
    rows = []
    for step in payload["steps"]:
        extras = []
        if step.get("apps"):
            extras.append(f"apps={','.join(step['apps'])}")
        if step.get("paths"):
            extras.append(f"paths={','.join(step['paths'])}")
        detail = step.get("detail") or "-"
        if extras:
            detail = f"{detail}（{'；'.join(extras)}）"
        rows.append((str(step["step"]), str(step["status"]), detail))
    if rows:
        lines.append(format_table(("步骤", "状态", "详情"), rows))
    return lines


def _is_downgrade(from_version: str, to_version: str) -> bool:
    try:
        return Version(to_version) < Version(from_version)
    except (InvalidVersion, TypeError):
        return False


def run_package_upgrade_command(options: dict[str, Any]) -> CliResult:
    """``xadmin package upgrade <target>``：校验、规划并执行包升级步骤。"""

    raw_target = str(options.get("target") or "")
    dry_run = bool(options.get("dry_run"))
    host = _resolve_host(options)
    try:
        manifest = load_package_manifest(raw_target)
    except PackageManifestError as exc:
        problem = Problem(code=exc.code, message=str(exc), path=raw_target)
        return _upgrade_failure("", "", "", dry_run, [problem])

    problems = _manifest_problems(manifest, host)
    if problems:
        return _upgrade_failure(manifest.id, "", manifest.version, dry_run, problems)

    records = discover_package_records()
    installed = next((record for record in records if _matches_record(record, manifest)), None)
    if installed is None:
        problem = Problem(code="XADM-PKG-301", message=f"未找到已安装包：{manifest.id}", package=manifest.id)
        return _upgrade_failure(manifest.id, "", manifest.version, dry_run, [problem])

    from_version = installed.manifest.version
    if _is_downgrade(from_version, manifest.version) and not options.get("allow_downgrade"):
        problem = Problem(
            code="XADM-PKG-426",
            message=(
                f"不支持降级：当前版本 {from_version} → 目标版本 {manifest.version}"
                "（确需降级请显式加 --allow-downgrade）"
            ),
            package=manifest.id,
            path=_manifest_file(manifest),
        )
        return _upgrade_failure(manifest.id, from_version, manifest.version, dry_run, [problem])
    merged = _merged_records(records, manifest, _manifest_file(manifest))
    registry_problems = [
        problem for problem in validate_package_registry(merged, host_version=host) if problem.package == manifest.id
    ]
    all_problems = _dedupe_problems([*problems, *registry_problems])
    if all_problems:
        return _upgrade_failure(manifest.id, from_version, manifest.version, dry_run, all_problems)

    steps = _plan_steps(manifest)
    execution_problems: list[Problem] = []
    if not dry_run:
        steps[0]["status"] = "done"
        steps[1]["status"] = "done"
        try:
            with control_plane_lock(owner=f"package-upgrade:{manifest.id}"):
                _execute_upgrade_steps(manifest, steps, options, execution_problems)
        except ControlPlaneBusyError as exc:
            problem = control_plane_problem(exc, manifest.id)
            return _upgrade_failure(manifest.id, from_version, manifest.version, dry_run, [problem], steps=steps)
        if execution_problems:
            return _upgrade_failure(
                manifest.id, from_version, manifest.version, dry_run, execution_problems, steps=steps
            )
        summary = ",".join(f"{step['step']}:{step['status']}" for step in steps)
        logger.info(
            "xadmin package upgrade 完成：package=%s from=%s to=%s steps=%s",
            manifest.id,
            from_version,
            manifest.version,
            summary,
        )

    payload = _upgrade_payload(manifest.id, from_version, manifest.version, dry_run, steps, [])
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.extend(_upgrade_lines(payload))
    return result


# ---------------------------------------------------------------------- remove


def _resolve_config_path(options: dict[str, Any]) -> tuple[Path | None, Problem | None]:
    explicit = options.get("config")
    if explicit:
        path = Path(str(explicit))
        if not path.is_file():
            return None, Problem(code="XADM-PKG-001", message=f"配置文件不存在：{path}", path=str(path))
        return path, None
    default_path = find_default_config()
    if default_path is None:
        project = Path(str(settings.PROJECT_DIR))
        return None, Problem(
            code="XADM-PKG-001",
            message=(
                f"未找到 config.yml / config.yaml（{project}）；"
                "可先 cp config_example.yml config.yml 或用 --config <path> 指定"
            ),
        )
    return default_path, None


def _resolve_remove_subject(
    raw_id: str,
    options: dict[str, Any],
) -> tuple[RemoveSubject | None, Path | None, tuple[str, dict[str, Any], list[str]] | None, Problem | None]:
    """定位待移除目标并读取配置：优先可发现包，其次墓碑 / 插件目录清单 / config 条目。"""

    records = discover_package_records()
    record = next(
        (item for item in records if item.manifest.id == raw_id or raw_id in item.manifest.backend.apps),
        None,
    )
    subject = subject_from_record(record) if record is not None else locate_unimportable_subject(raw_id)
    config_path, path_problem = _resolve_config_path(options)
    if subject is not None:
        if path_problem is not None:
            return None, None, None, path_problem
        if config_path is None:
            return None, None, None, Problem(code="XADM-PKG-001", message="未找到配置文件")
    if config_path is None:
        return None, None, None, path_problem or Problem(code="XADM-PKG-001", message="未找到配置文件")
    try:
        original, data, current = read_config(config_path)
    except ConfigError as exc:
        problem = Problem(code="XADM-PKG-001", message=str(exc), path=str(config_path))
        return subject, config_path, None, problem
    if subject is None:
        matched = [entry for entry in current if matches_app(entry, {raw_id})]
        if not matched:
            return (
                None,
                config_path,
                (original, data, current),
                Problem(code="XADM-PKG-301", message=f"未找到已安装包：{raw_id}", package=raw_id),
            )
        subject = subject_from_config(raw_id, [str(entry) for entry in matched])
    return subject, config_path, (original, data, current), None


def run_package_remove_command(options: dict[str, Any]) -> CliResult:
    """``xadmin package remove <package_id>``：从 XADMIN_APPS 移除注册并保留数据。"""

    raw_id = str(options.get("package_id") or "").strip()
    dry_run = bool(options.get("dry_run"))
    subject, config_path, config_data, problem = _resolve_remove_subject(raw_id, options)
    if problem is not None:
        package_id = subject.package_id if subject is not None else raw_id
        apps = list(subject.apps) if subject is not None else None
        return _remove_failure(package_id, dry_run, problem, apps=apps)
    if subject is None or config_path is None or config_data is None:
        return _remove_failure(raw_id, dry_run, Problem(code="XADM-PKG-001", message="未找到配置文件"))

    original, data, current = config_data
    apps = list(subject.apps)
    labels = set(apps)
    removed = [entry for entry in current if matches_app(entry, labels)]
    remaining = [entry for entry in current if not matches_app(entry, labels)]
    if not dry_run:
        confirm = options.get("confirm")
        if (str(confirm) if confirm is not None else "") != subject.package_id:
            problem = Problem(
                code="XADM-PKG-407",
                message=(
                    f"危险操作需要 --confirm {subject.package_id} 与 package id 完全一致"
                    f"（当前：{confirm if confirm else '未提供'}）"
                ),
                package=subject.package_id,
            )
            return _remove_failure(subject.package_id, dry_run, problem, apps=apps, removed=removed)
        try:
            with control_plane_lock(owner=f"package-remove:{subject.package_id}"):
                if removed:
                    try:
                        write_removed_config(config_path, original, data, labels, remaining)
                    except ConfigError as exc:
                        problem = Problem(
                            code="XADM-PKG-001",
                            message=str(exc),
                            package=subject.package_id,
                            path=str(config_path),
                        )
                        return _remove_failure(subject.package_id, dry_run, problem, apps=apps, removed=removed)
                if subject.manifest_path and subject.code_root:
                    record_removed_package(
                        package_id=subject.package_id,
                        version=subject.version,
                        apps=tuple(apps),
                        manifest_file=subject.manifest_path,
                        code_root=subject.code_root,
                    )
                logger.info(
                    "xadmin package remove 完成：package=%s apps=%s removed_from_config=%s config=%s",
                    subject.package_id,
                    ",".join(apps) or "-",
                    ",".join(removed) or "-",
                    config_path,
                )
        except ControlPlaneBusyError as exc:
            problem = control_plane_problem(exc, subject.package_id)
            return _remove_failure(subject.package_id, dry_run, problem, apps=apps, removed=removed)

    payload = _remove_payload(subject.package_id, dry_run, apps, removed, [])
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.extend(_remove_lines(payload, config_path))
    return result
