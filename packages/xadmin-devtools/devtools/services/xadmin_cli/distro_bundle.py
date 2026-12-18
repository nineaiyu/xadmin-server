#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin distro export / inspect``：``xadmin.lock`` 离线介质导出与只读检视（不访问数据库）.

- ``export_bundle``：校验 ``xadmin.lock`` 后产出确定性 tar.gz（固定条目顺序 / mtime / 属主），
  包含 ``xadmin.lock``、注册表可解析的官方包清单快照 ``packages/<id>/xadmin.json``、
  可选 ``--artifacts <dir>`` 中的 ``.xadminpkg`` 文件（落 ``artifacts/...``）与
  ``bundle-manifest.json``（逐文件 sha256 与大小）；
- ``inspect_bundle``：只读解包检视，校验清单结构、逐文件摘要与大小、多余/缺失文件与
  ``xadmin.lock`` 结构，输出锁摘要、制品清单与校验结果；
- ``verify_lock``：读取并校验锁结构（复用 ``distro_lock.validate_lock_payload``），
  缺文件 / 非法 JSON / 结构非法统一返回 ``XADM-PKG-406``。
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from common.core.package import Problem, discover_package_records

from .distro_lock import LOCK_FILENAME, validate_lock_payload
from .output import CliResult, problem_to_dict, problems_to_error_lines

BUNDLE_MANIFEST_FILENAME = "bundle-manifest.json"
BUNDLE_SCHEMA_VERSION = 1
PACKAGES_DIR = "packages"
ARTIFACTS_DIR = "artifacts"
ARTIFACT_SUFFIX = ".xadminpkg"
_HEX_DIGITS = set("0123456789abcdef")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value) <= _HEX_DIGITS


def verify_lock(lock_path: str | Path) -> tuple[dict[str, Any] | None, list[Problem]]:
    """读取并校验 ``xadmin.lock`` 结构；成功返回锁对象，失败返回结构化问题列表。"""

    path = Path(lock_path)
    problem_path = str(path)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        return None, [Problem(code="XADM-PKG-406", message=f"无法读取锁文件：{exc}", path=problem_path)]
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, [Problem(code="XADM-PKG-406", message=f"锁文件不是合法 JSON：{exc}", path=problem_path)]
    errors = validate_lock_payload(data)
    if errors or not isinstance(data, dict):
        message = "锁文件结构非法：" + "；".join(errors or ["顶层必须是 JSON 对象"])
        return None, [Problem(code="XADM-PKG-406", message=message, path=problem_path)]
    return data, []


def _discover_manifests() -> dict[str, Path]:
    try:
        records = discover_package_records()
    except (OSError, ValueError, ImportError, ImproperlyConfigured):
        return {}
    manifests: dict[str, Path] = {}
    for record in records:
        path = Path(record.manifest_path) if record.manifest_path else None
        if path is not None and path.is_file():
            manifests[str(record.manifest.id)] = path
    return manifests


def _collect_package_entries(
    lock: dict[str, Any],
    manifests: dict[str, Path],
) -> tuple[list[dict[str, Any]], dict[str, bytes]]:
    entries: list[dict[str, Any]] = []
    files: dict[str, bytes] = {}
    for item in sorted(lock.get("packages") or [], key=lambda entry: str(entry.get("id"))):
        package_id = str(item.get("id") or "")
        relative = f"{PACKAGES_DIR}/{package_id}/xadmin.json"
        source = manifests.get(package_id)
        present = source is not None
        if source is not None:
            try:
                files[relative] = source.read_bytes()
            except OSError:
                present = False
        entries.append(
            {
                "id": package_id,
                "version": str(item.get("version") or ""),
                "kind": str(item.get("kind") or ""),
                "checksum": str(item.get("checksum") or ""),
                "manifest": relative if present else "",
                "present": present,
            }
        )
    return entries, files


def _infer_package_id(filename: str, package_ids: list[str]) -> str:
    stem = Path(filename).stem
    for package_id in sorted(package_ids, key=len, reverse=True):
        if stem == package_id or stem.startswith(f"{package_id}-") or stem.startswith(f"{package_id}_"):
            return package_id
    return ""


def _collect_artifacts(
    artifacts_dir: Path,
    lock: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, bytes], Problem | None]:
    if not artifacts_dir.is_dir():
        problem = Problem(code="XADM-PKG-401", message=f"制品目录不存在：{artifacts_dir}", path=str(artifacts_dir))
        return [], {}, problem
    package_ids = [str(item.get("id") or "") for item in lock.get("packages") or []]
    entries: list[dict[str, Any]] = []
    files: dict[str, bytes] = {}
    for source in sorted(path for path in artifacts_dir.rglob(f"*{ARTIFACT_SUFFIX}") if path.is_file()):
        relative_source = source.relative_to(artifacts_dir).as_posix()
        relative = f"{ARTIFACTS_DIR}/{relative_source}"
        try:
            data = source.read_bytes()
        except OSError as exc:
            problem = Problem(code="XADM-PKG-401", message=f"读取制品失败：{exc}", path=str(source))
            return [], {}, problem
        files[relative] = data
        entries.append(
            {
                "path": relative,
                "sha256": _sha256_hex(data),
                "size": len(data),
                "package_id": _infer_package_id(source.name, package_ids),
            }
        )
    return entries, files, None


def _build_bundle_manifest(
    lock: dict[str, Any],
    lock_bytes: bytes,
    packages: list[dict[str, Any]],
    artifacts: list[dict[str, Any]],
    files: dict[str, bytes],
) -> dict[str, Any]:
    recorded = [{"path": path, "sha256": _sha256_hex(files[path]), "size": len(files[path])} for path in sorted(files)]
    return {
        "schemaVersion": BUNDLE_SCHEMA_VERSION,
        "lock": {
            "path": LOCK_FILENAME,
            "sha256": _sha256_hex(lock_bytes),
            "size": len(lock_bytes),
            "preset": str(lock.get("preset") or ""),
            "hostVersion": str(lock.get("hostVersion") or ""),
            "packageIds": sorted(str(item.get("id") or "") for item in lock.get("packages") or []),
        },
        "packages": packages,
        "artifacts": artifacts,
        "files": recorded,
    }


def _write_bundle(target: Path, entries: dict[str, bytes]) -> bytes:
    tar_buffer = io.BytesIO()
    with tarfile.open(fileobj=tar_buffer, mode="w") as archive:
        for path in sorted(entries):
            data = entries[path]
            info = tarfile.TarInfo(name=path)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            archive.addfile(info, io.BytesIO(data))
    gzip_buffer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=gzip_buffer, mtime=0) as compressed:
        compressed.write(tar_buffer.getvalue())
    bundle_bytes = gzip_buffer.getvalue()
    target.write_bytes(bundle_bytes)
    return bundle_bytes


def _export_failure(payload: dict[str, Any], problems: list[Problem]) -> CliResult:
    payload.update({"ok": False, "problems": [problem_to_dict(item) for item in problems]})
    return CliResult(payload=payload, error_lines=problems_to_error_lines(problems), exit_code=1)


def export_bundle(
    lock_path: str | Path,
    output_path: str | Path,
    artifacts_dir: str | Path | None = None,
    *,
    force: bool = False,
) -> CliResult:
    """校验锁文件并导出确定性 tar.gz 离线介质。"""

    lock, problems = verify_lock(lock_path)
    target = Path(output_path)
    payload: dict[str, Any] = {
        "ok": False,
        "output": None,
        "sha256": None,
        "bytes": 0,
        "files": [],
        "artifacts": [],
        "lock": None,
        "problems": [],
    }
    if lock is None:
        return _export_failure(payload, problems)
    if target.exists() and not force:
        problem = Problem(
            code="XADM-PKG-404", message=f"离线介质已存在：{target}（使用 --force 覆盖）", path=str(target)
        )
        return _export_failure(payload, [problem])
    try:
        lock_bytes = Path(lock_path).read_bytes()
    except OSError as exc:
        problem = Problem(code="XADM-PKG-406", message=f"无法读取锁文件：{exc}", path=str(lock_path))
        return _export_failure(payload, [problem])
    packages, package_files = _collect_package_entries(lock, _discover_manifests())
    artifacts: list[dict[str, Any]] = []
    artifact_files: dict[str, bytes] = {}
    if artifacts_dir is not None and str(artifacts_dir).strip():
        artifacts, artifact_files, artifact_problem = _collect_artifacts(Path(artifacts_dir), lock)
        if artifact_problem is not None:
            return _export_failure(payload, [artifact_problem])
    files: dict[str, bytes] = {LOCK_FILENAME: lock_bytes}
    files.update(package_files)
    files.update(artifact_files)
    manifest = _build_bundle_manifest(lock, lock_bytes, packages, artifacts, files)
    entries = dict(files)
    entries[BUNDLE_MANIFEST_FILENAME] = (
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    try:
        bundle_bytes = _write_bundle(target, entries)
    except OSError as exc:
        problem = Problem(code="XADM-PKG-001", message=f"写入离线介质失败：{exc}", path=str(target))
        return _export_failure(payload, [problem])
    lock_modules = lock.get("modules") or {}
    payload.update(
        {
            "ok": True,
            "output": str(target),
            "sha256": _sha256_hex(bundle_bytes),
            "bytes": len(bundle_bytes),
            "files": sorted(entries),
            "artifacts": artifacts,
            "lock": {
                "preset": str(lock.get("preset") or ""),
                "hostVersion": str(lock.get("hostVersion") or ""),
                "enabledModules": list(lock_modules.get("enabled") or []),
                "disabledModules": list(lock_modules.get("disabled") or []),
                "packageCount": len(lock.get("packages") or []),
                "packageIds": [str(item.get("id") or "") for item in lock.get("packages") or []],
            },
            "problems": [],
        }
    )
    return CliResult(payload=payload)


def _safe_entry_name(name: str) -> bool:
    if not name or name.startswith("/") or "\\" in name:
        return False
    return all(part not in ("", ".", "..") for part in name.split("/"))


def _read_bundle_entries(bundle_path: Path) -> tuple[dict[str, bytes] | None, list[Problem]]:
    problem_path = str(bundle_path)
    try:
        raw = bundle_path.read_bytes()
    except OSError as exc:
        return None, [Problem(code="XADM-PKG-401", message=f"无法读取离线介质：{exc}", path=problem_path)]
    problems: list[Problem] = []
    entries: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
            for member in archive.getmembers():
                name = member.name
                if member.isdir() and _safe_entry_name(name):
                    continue
                if not member.isfile() or not _safe_entry_name(name):
                    problems.append(
                        Problem(code="XADM-PKG-401", message=f"离线介质包含非法条目：{name!r}", path=problem_path)
                    )
                    continue
                if name in entries:
                    problems.append(
                        Problem(code="XADM-PKG-401", message=f"离线介质包含重复条目：{name}", path=problem_path)
                    )
                    continue
                extracted = archive.extractfile(member)
                if extracted is None:
                    problems.append(
                        Problem(code="XADM-PKG-401", message=f"读取离线介质条目失败：{name}", path=problem_path)
                    )
                    continue
                entries[name] = extracted.read()
    except (OSError, tarfile.TarError, EOFError) as exc:
        return None, [Problem(code="XADM-PKG-401", message=f"无法读取离线介质 {bundle_path}：{exc}", path=problem_path)]
    if problems:
        return None, problems
    return entries, []


def _validate_manifest_structure(manifest: Any) -> tuple[dict[str, dict[str, Any]] | None, list[Problem]]:
    problems: list[Problem] = []

    def add(message: str) -> None:
        problems.append(Problem(code="XADM-PKG-401", message=message))

    if not isinstance(manifest, dict):
        return None, [Problem(code="XADM-PKG-401", message="bundle-manifest.json 顶层必须是 JSON 对象")]
    schema = manifest.get("schemaVersion")
    if not isinstance(schema, int) or isinstance(schema, bool) or schema != BUNDLE_SCHEMA_VERSION:
        add(f"bundle-manifest.json 的 schemaVersion 必须为 {BUNDLE_SCHEMA_VERSION}")
    files = manifest.get("files")
    if not isinstance(files, list):
        return None, [Problem(code="XADM-PKG-401", message="bundle-manifest.json 缺少数组字段 files")]
    recorded: dict[str, dict[str, Any]] = {}
    for index, entry in enumerate(files):
        if not isinstance(entry, dict):
            add(f"files[{index}] 必须是 JSON 对象")
            continue
        path = entry.get("path")
        sha256 = entry.get("sha256")
        size = entry.get("size")
        if not isinstance(path, str) or not _safe_entry_name(path):
            add(f"files[{index}].path 非法")
            continue
        if not _is_sha256(sha256):
            add(f"files[{index}].sha256 非法")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            add(f"files[{index}].size 非法")
        if path in recorded:
            add(f"bundle-manifest.json 重复登记文件：{path}")
            continue
        recorded[path] = entry
    if problems:
        return None, problems
    return recorded, []


def _verify_bundle_files(
    entries: dict[str, bytes],
    recorded: dict[str, dict[str, Any]],
    problem_path: str,
) -> list[Problem]:
    problems: list[Problem] = []

    def add(message: str) -> None:
        problems.append(Problem(code="XADM-PKG-402", message=message, path=problem_path))

    for path, entry in sorted(recorded.items()):
        data = entries.get(path)
        if data is None:
            add(f"bundle-manifest.json 登记的文件不存在：{path}")
            continue
        expected_size = int(entry.get("size") or 0)
        if len(data) != expected_size:
            add(f"文件大小不一致：{path}（记录 {expected_size}，实际 {len(data)}）")
        if _sha256_hex(data) != str(entry.get("sha256") or ""):
            add(f"文件摘要不一致：{path}")
    for path in sorted(entries):
        if path == BUNDLE_MANIFEST_FILENAME:
            continue
        if path not in recorded:
            add(f"离线介质包含未登记文件：{path}")
    return problems


def _parse_bundle_lock(
    entries: dict[str, bytes],
    problem_path: str,
) -> tuple[dict[str, Any] | None, list[Problem]]:
    raw = entries.get(LOCK_FILENAME)
    if raw is None:
        return None, [Problem(code="XADM-PKG-401", message="离线介质缺少 xadmin.lock", path=problem_path)]
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, [Problem(code="XADM-PKG-406", message=f"xadmin.lock 不是合法 JSON：{exc}", path=problem_path)]
    errors = validate_lock_payload(data)
    if errors or not isinstance(data, dict):
        message = "xadmin.lock 结构非法：" + "；".join(errors or ["顶层必须是 JSON 对象"])
        return None, [Problem(code="XADM-PKG-406", message=message, path=problem_path)]
    return data, []


def _lock_summary(lock: dict[str, Any]) -> dict[str, Any]:
    modules = lock.get("modules") or {}
    packages = lock.get("packages") or []
    return {
        "preset": str(lock.get("preset") or ""),
        "hostVersion": str(lock.get("hostVersion") or ""),
        "enabledModules": list(modules.get("enabled") or []),
        "disabledModules": list(modules.get("disabled") or []),
        "packageCount": len(packages),
        "packageIds": sorted(str(item.get("id") or "") for item in packages),
    }


def _inspect_failure(payload: dict[str, Any], problems: list[Problem]) -> CliResult:
    payload.update({"ok": False, "verified": False, "problems": [problem_to_dict(item) for item in problems]})
    return CliResult(payload=payload, error_lines=problems_to_error_lines(problems), exit_code=1)


def inspect_bundle(bundle_path: str | Path) -> CliResult:
    """只读检视离线介质：校验清单摘要/大小、多余或缺失文件与锁结构。"""

    path = Path(bundle_path)
    problem_path = str(path)
    payload: dict[str, Any] = {
        "ok": False,
        "bundle": problem_path,
        "sha256": None,
        "bytes": 0,
        "lock": None,
        "packages": [],
        "artifacts": [],
        "files": [],
        "verified": False,
        "problems": [],
    }
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return _inspect_failure(
            payload,
            [Problem(code="XADM-PKG-401", message=f"无法读取离线介质：{exc}", path=problem_path)],
        )
    payload.update({"sha256": _sha256_hex(raw), "bytes": len(raw)})
    entries, problems = _read_bundle_entries(path)
    if entries is None:
        return _inspect_failure(payload, problems)
    payload["files"] = sorted(entries)
    manifest_bytes = entries.get(BUNDLE_MANIFEST_FILENAME)
    if manifest_bytes is None:
        return _inspect_failure(
            payload,
            [Problem(code="XADM-PKG-401", message="离线介质缺少 bundle-manifest.json", path=problem_path)],
        )
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return _inspect_failure(
            payload,
            [Problem(code="XADM-PKG-401", message=f"bundle-manifest.json 不是合法 JSON：{exc}", path=problem_path)],
        )
    recorded, manifest_problems = _validate_manifest_structure(manifest)
    if recorded is None:
        return _inspect_failure(payload, manifest_problems)
    problems = _verify_bundle_files(entries, recorded, problem_path)
    lock, lock_problems = _parse_bundle_lock(entries, problem_path)
    problems.extend(lock_problems)
    if lock is not None:
        payload["lock"] = _lock_summary(lock)
    if isinstance(manifest, dict):
        payload["packages"] = list(manifest.get("packages") or [])
        payload["artifacts"] = list(manifest.get("artifacts") or [])
    if problems:
        return _inspect_failure(payload, problems)
    payload.update({"ok": True, "verified": True, "problems": []})
    return CliResult(payload=payload)
