#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin distro verify --runtime-dir`` 运行期对账与 ``xadmin distro apply`` 消费端.

- :func:`run_apply`：消费 ``xadmin.lock`` / 离线介质目录 / ``distro export`` 生成的
  ``tar.gz`` 介质；先复用锁结构校验与锁漂移校验（与 ``distro verify`` 同口径），再按锁内
  官方包逐个复用 :class:`RuntimePluginHost` 的归档安装 / 升级服务落位到运行时根
  （``--enable`` 走运行时启用流程，严格策略 / 授权 / 隔离门禁照常生效），同版本已装跳过。
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from common.core.package import (
    PackageManifestError,
    Problem,
    load_package_manifest,
)
from devtools.services.plugin_runtime_host import RuntimePluginHost

from .archive_safety import read_tar_gz_bounded
from .distro_bundle import _infer_package_id, _safe_entry_name, inspect_bundle
from .distro_lock import LOCK_FILENAME, validate_lock_payload
from .output import CliResult, problem_to_dict, problems_to_error_lines, resolve_cli_actor

__all__ = ["run_apply"]

_BUNDLE_SUFFIXES = (".tar.gz", ".tgz")
_APPLY_MISSING_CODE = "XADM-PKG-401"
_APPLY_LOCK_CODE = "XADM-PKG-406"
_APPLY_INPUT_CODE = "XADM-PKG-001"
_ARTIFACT_SUFFIX = ".xadminpkg"


def _problem_from_dict(item: Any) -> Problem:
    if not isinstance(item, dict):
        return Problem(code=_APPLY_INPUT_CODE, message=str(item))
    return Problem(
        code=str(item.get("code") or _APPLY_INPUT_CODE),
        message=str(item.get("message") or ""),
        package=str(item.get("package") or ""),
        module=str(item.get("module") or ""),
        path=str(item.get("path") or ""),
    )


def _parse_lock_text(raw: bytes, path_text: str) -> tuple[dict[str, Any] | None, list[Problem]]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return None, [Problem(code=_APPLY_LOCK_CODE, message=f"xadmin.lock 不是合法 JSON：{exc}", path=path_text)]
    errors = validate_lock_payload(data)
    if errors or not isinstance(data, dict):
        message = "xadmin.lock 结构非法：" + "；".join(errors or ["顶层必须是 JSON 对象"])
        return None, [Problem(code=_APPLY_LOCK_CODE, message=message, path=path_text)]
    return data, []


def _collect_artifacts(artifacts_dir: Path, lock: dict[str, Any]) -> dict[str, Path]:
    package_ids = [str(item.get("id") or "") for item in lock.get("packages") or [] if isinstance(item, dict)]
    mapping: dict[str, Path] = {}
    if not artifacts_dir.is_dir():
        return mapping
    for path in sorted(item for item in artifacts_dir.rglob(f"*{_ARTIFACT_SUFFIX}") if item.is_file()):
        package_id = _infer_package_id(path.name, package_ids)
        if package_id and package_id not in mapping:
            mapping[package_id] = path
    return mapping


def _load_bundle_source(
    source: Path,
    temp_dir: Path,
) -> tuple[dict[str, Any] | None, dict[str, Path], list[Problem]]:
    inspected = inspect_bundle(source)
    if inspected.exit_code != 0:
        inspect_problems = [_problem_from_dict(item) for item in inspected.payload.get("problems") or []]
        return (
            None,
            {},
            inspect_problems or [Problem(code=_APPLY_MISSING_CODE, message="离线介质校验失败", path=str(source))],
        )
    entries, read_messages = read_tar_gz_bounded(source, safe_name=_safe_entry_name, label="离线介质")
    if entries is None:
        return (
            None,
            {},
            [Problem(code=_APPLY_MISSING_CODE, message=message, path=str(source)) for message in read_messages],
        )
    raw_lock = entries.get(LOCK_FILENAME)
    if raw_lock is None:
        return None, {}, [Problem(code=_APPLY_MISSING_CODE, message="离线介质缺少 xadmin.lock", path=str(source))]
    lock, lock_problems = _parse_lock_text(raw_lock, str(source))
    if lock is None:
        return None, {}, lock_problems
    artifacts: dict[str, Path] = {}
    problems: list[Problem] = []
    artifact_dir = temp_dir / "artifacts"
    for index, item in enumerate(inspected.payload.get("artifacts") or []):
        if not isinstance(item, dict):
            continue
        package_id = str(item.get("package_id") or "")
        relative = str(item.get("path") or "")
        data = entries.get(relative)
        if not package_id or data is None:
            problems.append(
                Problem(
                    code=_APPLY_MISSING_CODE,
                    message=f"离线介质缺少登记制品：{relative or '（未知路径）'}",
                    package=package_id,
                    path=str(source),
                )
            )
            continue
        artifact_dir.mkdir(parents=True, exist_ok=True)
        target = artifact_dir / f"{index}-{package_id}{_ARTIFACT_SUFFIX}"
        target.write_bytes(data)
        artifacts[package_id] = target
    return lock, artifacts, problems


def _is_bundle_path(source: Path) -> bool:
    lowered = source.name.lower()
    return lowered.endswith(_BUNDLE_SUFFIXES) or source.suffix.lower() == ".gz"


def _installed_version(root: Path, package_id: str) -> str | None:
    target = root / package_id
    if not target.exists():
        return None
    try:
        manifest = load_package_manifest(target)
    except (PackageManifestError, OSError, ValueError):
        return ""
    return str(manifest.version or "")


def _apply_failure(payload: dict[str, Any], problems: list[Problem], json_output: bool) -> CliResult:
    data = {
        **payload,
        "ok": False,
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    result = CliResult(payload=data, error_lines=problems_to_error_lines(problems), exit_code=1)
    if not json_output:
        result.lines = []
    return result


def _resolve_apply_source(
    source: Path,
    artifacts_option: str | None,
    temp_dir: Path,
) -> tuple[dict[str, Any] | None, dict[str, Path], str, list[Problem]]:
    """返回 ``(lock, artifacts_map, lock_text, problems)``；支持 bundle 介质 / 目录 / 锁文件."""

    if source.is_dir():
        lock_path = source / LOCK_FILENAME
        from .distro_bundle import verify_lock

        lock, problems = verify_lock(lock_path)
        if lock is None:
            return None, {}, str(lock_path), problems
        if artifacts_option:
            artifacts_dir = Path(artifacts_option).expanduser()
        else:
            artifacts_dir = source / "artifacts" if (source / "artifacts").is_dir() else source
        if not artifacts_dir.is_dir():
            return (
                None,
                {},
                str(lock_path),
                [
                    Problem(
                        code=_APPLY_MISSING_CODE, message=f"制品目录不存在：{artifacts_dir}", path=str(artifacts_dir)
                    )
                ],
            )
        return lock, _collect_artifacts(artifacts_dir, lock), str(lock_path), []
    if _is_bundle_path(source):
        lock, artifacts, problems = _load_bundle_source(source, temp_dir)
        return lock, artifacts, str(source), problems
    from .distro_bundle import verify_lock

    lock, problems = verify_lock(source)
    if lock is None:
        return None, {}, str(source), problems
    if artifacts_option:
        artifacts_dir = Path(artifacts_option).expanduser()
    else:
        sibling = source.parent / "artifacts"
        artifacts_dir = sibling if sibling.is_dir() else source.parent
    if not artifacts_dir.is_dir():
        return (
            None,
            {},
            str(source),
            [Problem(code=_APPLY_MISSING_CODE, message=f"制品目录不存在：{artifacts_dir}", path=str(artifacts_dir))],
        )
    return lock, _collect_artifacts(artifacts_dir, lock), str(source), []


def _missing_artifacts(lock: dict[str, Any], mapping: dict[str, Path]) -> list[Problem]:
    problems: list[Problem] = []
    for item in lock.get("packages") or []:
        if not isinstance(item, dict):
            continue
        package_id = str(item.get("id") or "")
        if package_id and package_id not in mapping:
            problems.append(
                Problem(
                    code=_APPLY_MISSING_CODE,
                    message=f"缺少锁内包 {package_id}（{item.get('version')}）对应的 {_ARTIFACT_SUFFIX} 制品",
                    package=package_id,
                )
            )
    return problems


def _ensure_enabled(host: RuntimePluginHost, package_id: str, actor: Any) -> tuple[bool, dict[str, Any]]:
    status = host.status(package_id)
    if status.get("ok") and status.get("enabled"):
        return True, {}
    result = host.enable(package_id, actor=actor)
    return bool(result.get("ok")), result


def _apply_entry(package_id: str, version: str, status: str, archive: Path, **extra: Any) -> dict[str, Any]:
    entry = {
        "package_id": package_id,
        "id": package_id,
        "version": version,
        "status": status,
        "archive": str(archive),
    }
    entry.update(extra)
    return entry


def _result_problems(result: dict[str, Any], fallback: str, package_id: str, archive: str = "") -> list[Problem]:
    problems = [_problem_from_dict(item) for item in result.get("problems") or []]
    if problems:
        return problems
    return [
        Problem(code="XADM-PKG-409", message=str(result.get("error") or fallback), package=package_id, path=archive)
    ]


def _enable_problems(host: RuntimePluginHost, package_id: str, actor: Any) -> list[Problem]:
    ok, result = _ensure_enabled(host, package_id, actor)
    if ok:
        return []
    return _result_problems(result, f"启用运行时插件失败：{package_id}", package_id)


def _apply_one(
    host: RuntimePluginHost,
    root: Path,
    package_id: str,
    version: str,
    archive: Path,
    *,
    enable: bool,
    actor: Any,
) -> tuple[dict[str, Any], list[Problem], bool]:
    """处理单个锁内包：同版本跳过，已有其他版本升级，否则安装；返回 ``(entry, problems, is_enabled)``."""

    existing = _installed_version(root, package_id)
    if existing == version:
        enabled_now = False
        if enable:
            enable_problems = _enable_problems(host, package_id, actor)
            if enable_problems:
                return _apply_entry(package_id, version, "failed", archive), enable_problems, False
            enabled_now = True
        entry = _apply_entry(package_id, version, "skipped", archive, reason="同版本已安装")
        return entry, [], enabled_now
    if existing is not None:
        result = host.upgrade_archive(archive, actor=actor)
        status = "upgraded"
    else:
        result = host.install_archive(archive, enable=enable, overwrite=False, actor=actor)
        status = "installed"
    if not result.get("ok"):
        problems = _result_problems(result, f"{status} 失败：{package_id}", package_id, str(archive))
        return _apply_entry(package_id, version, "failed", archive), problems, False
    raw_plugin = result.get("plugin")
    plugin: dict[str, Any] = raw_plugin if isinstance(raw_plugin, dict) else {}
    enabled_now = bool(plugin.get("enabled"))
    if enable and not enabled_now:
        enable_problems = _enable_problems(host, package_id, actor)
        if enable_problems:
            return _apply_entry(package_id, version, "failed", archive), enable_problems, False
        enabled_now = True
    return _apply_entry(package_id, version, status, archive, enabled=enabled_now), [], enabled_now


def _plan_action(root: Path, package_id: str, version: str) -> str:
    existing = _installed_version(root, package_id)
    if existing == version:
        return "skip"
    return "upgrade" if existing is not None else "install"


def _apply_human_lines(payload: dict[str, Any], plan: list[dict[str, Any]] | None = None) -> list[str]:
    root = payload.get("dir")
    if payload.get("dry_run"):
        lines = [f"[xadmin distro apply] 计划：{payload.get('source')} → {root}（dry-run，不落盘）"]
        for item in plan or []:
            lines.append(
                f"  - {item['package_id']}@{item['version']}：{item['action']}（{Path(str(item['archive'])).name}）"
            )
        return lines
    lines = [f"[xadmin distro apply] 已处理 {len(payload.get('applied') or [])} 个包 → {root}"]
    for item in payload.get("applied") or []:
        suffix = f"（{item.get('reason')}）" if item.get("reason") else ""
        lines.append(f"  - {item.get('package_id')}@{item.get('version')}：{item.get('status')}{suffix}")
    if payload.get("enabled"):
        lines.append(f"  已启用：{', '.join(payload['enabled'])}")
    return lines


def _base_apply_payload(source_text: str, dir_text: str, dry_run: bool, enable: bool) -> dict[str, Any]:
    return {
        "ok": False,
        "action": "apply",
        "source": source_text,
        "dir": dir_text,
        "dry_run": dry_run,
        "enable": enable,
        "drift": [],
        "applied": [],
        "enabled": [],
        "problems": [],
    }


def _validate_apply_inputs(
    base_payload: dict[str, Any], source_text: str, dir_text: str, *, json_output: bool
) -> tuple[CliResult | None, Path | None, Path | None]:
    if not source_text or not dir_text:
        missing = []
        if not source_text:
            missing.append(Problem(code=_APPLY_INPUT_CODE, message="缺少源路径（xadmin.lock / 离线介质 / 目录）"))
        if not dir_text:
            missing.append(Problem(code=_APPLY_INPUT_CODE, message="缺少 --dir 运行时根目录"))
        return _apply_failure(base_payload, missing, json_output), None, None
    source = Path(source_text).expanduser()
    if not source.exists():
        problem = Problem(code=_APPLY_LOCK_CODE, message=f"源路径不存在：{source}", path=source_text)
        return _apply_failure(base_payload, [problem], json_output), None, None
    root = Path(dir_text).expanduser()
    if root.exists() and not root.is_dir():
        problem = Problem(code=_APPLY_MISSING_CODE, message=f"运行时根路径不是目录：{root}", path=str(root))
        return _apply_failure(base_payload, [problem], json_output), None, None
    return None, source, root


def _dry_run_apply(
    base_payload: dict[str, Any], root: Path, packages: list[tuple[str, str, Path]], *, json_output: bool
) -> CliResult:
    plan = [
        {
            "package_id": package_id,
            "version": version,
            "archive": str(archive),
            "action": _plan_action(root, package_id, version),
        }
        for package_id, version, archive in packages
    ]
    payload = {**base_payload, "ok": True, "plan": plan}
    result = CliResult(payload=payload)
    if not json_output:
        result.lines.extend(_apply_human_lines(payload, plan))
    return result


def _apply_packages(
    base_payload: dict[str, Any],
    root: Path,
    packages: list[tuple[str, str, Path]],
    *,
    enable: bool,
    json_output: bool,
    actor: Any,
) -> CliResult:
    host = RuntimePluginHost(root, state_backend="auto")
    applied: list[dict[str, Any]] = []
    enabled: list[str] = []
    for package_id, version, archive in packages:
        try:
            entry, entry_problems, enabled_now = _apply_one(
                host, root, package_id, version, archive, enable=enable, actor=actor
            )
        except Exception as exc:  # noqa: BLE001 归档安装服务异常转结构化失败，保留已完成结果
            entry = _apply_entry(package_id, version, "failed", archive)
            entry_problems = [
                Problem(code="XADM-PKG-409", message=f"应用失败：{exc}", package=package_id, path=str(archive))
            ]
            enabled_now = False
        applied.append(entry)
        if enabled_now:
            enabled.append(package_id)
        if entry_problems:
            payload = {
                **base_payload,
                "ok": False,
                "applied": applied,
                "enabled": enabled,
                "problems": [problem_to_dict(item) for item in entry_problems],
            }
            result = CliResult(payload=payload, error_lines=problems_to_error_lines(entry_problems), exit_code=1)
            if not json_output:
                result.lines.extend(_apply_human_lines(payload))
            return result
    payload = {**base_payload, "ok": True, "applied": applied, "enabled": enabled, "problems": []}
    result = CliResult(payload=payload)
    if not json_output:
        result.lines.extend(_apply_human_lines(payload))
    return result


def run_apply(options: dict[str, Any]) -> CliResult:
    """``xadmin distro apply <source> --dir <runtime_root> [--enable] [--dry-run] [--json]``."""

    from .distro import lock_drift_problems

    json_output = bool(options.get("json_output"))
    source_text = str(options.get("source") or "").strip()
    dir_text = str(options.get("dir") or "").strip()
    dry_run = bool(options.get("dry_run"))
    enable = bool(options.get("enable"))
    base_payload = _base_apply_payload(source_text, dir_text, dry_run, enable)
    failure, source, root = _validate_apply_inputs(base_payload, source_text, dir_text, json_output=json_output)
    if failure is not None or source is None or root is None:
        return failure or _apply_failure(base_payload, [], json_output)
    artifacts_option = options.get("artifacts")
    with tempfile.TemporaryDirectory(prefix="xadmin-distro-apply-") as temp_dir:
        lock, artifact_map, lock_text, problems = _resolve_apply_source(
            source, str(artifacts_option) if artifacts_option else None, Path(temp_dir)
        )
        if lock is None or problems:
            return _apply_failure(base_payload, problems, json_output)
        drift, drift_problems = lock_drift_problems(lock, lock_text)
        if drift_problems:
            return _apply_failure({**base_payload, "drift": drift}, drift_problems, json_output)
        missing = _missing_artifacts(lock, artifact_map)
        if missing:
            return _apply_failure(base_payload, missing, json_output)
        packages = [
            (str(item.get("id") or ""), str(item.get("version") or ""), artifact_map[str(item.get("id") or "")])
            for item in lock.get("packages") or []
            if isinstance(item, dict)
        ]
        if dry_run:
            return _dry_run_apply(base_payload, root, packages, json_output=json_output)
        return _apply_packages(
            base_payload, root, packages, enable=enable, json_output=json_output, actor=resolve_cli_actor(options)
        )
