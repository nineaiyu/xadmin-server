#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一包 CLI 种子声明对账：``xadmin package seeds``（只读文件与 app 配置，不访问数据库）。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from django.apps import apps as django_apps
from django.conf import settings

from common.core.package import PackageRecord, Problem, discover_package_records

from .output import CliResult, format_table, problem_to_dict, problems_to_error_lines

SEED_DIR_NAME = "seeds"
SEED_MANIFEST_NAME = "manifest.json"
SEED_MANIFEST_VERSION = 1
SEED_KINDS = ("contract", "generated", "sample")
STR_FIELDS = ("depends", "url_prefixes", "menu_roots", "config_keys", "dict_codes")
DECLARATION_FIELDS = ("url_prefixes", "config_keys", "dict_codes")
ENTRY_PROBLEM_CODES = frozenset(("XADM-SEED-001", "XADM-SEED-002", "XADM-SEED-003"))


@dataclass(frozen=True)
class _SeedManifestData:
    """已通过结构校验的种子清单声明。"""

    app: str
    files: tuple[str, ...]
    sample: tuple[str, ...]
    grants: str
    url_prefixes: tuple[str, ...]
    config_keys: tuple[str, ...]
    dict_codes: tuple[str, ...]


@dataclass(frozen=True)
class _ParsedSeedManifest:
    """参与跨清单声明冲突检查的种子清单。"""

    package: str
    manifest_file: Path
    data: _SeedManifestData


@dataclass(frozen=True)
class _EntryResult:
    """单条种子声明的对账结果。"""

    entry: dict[str, Any]
    problems: tuple[Problem, ...]
    manifest_file: Path | None
    parsed: _ParsedSeedManifest | None


@dataclass
class _ReconcileState:
    """一次对账的累积结果。"""

    entries: list[dict[str, Any]] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    parsed: list[_ParsedSeedManifest] = field(default_factory=list)
    declared_manifests: set[Path] = field(default_factory=set)


def _problem(code: str, message: str, *, package: str = "", path: str = "") -> Problem:
    return Problem(code=code, message=message, package=package, path=path)


def _display_path(path: Path) -> str:
    """展示路径：可相对 ``settings.BASE_DIR`` 时用相对 posix 路径，否则用绝对路径。"""

    resolved = path.resolve()
    try:
        return resolved.relative_to(Path(str(settings.BASE_DIR)).resolve()).as_posix()
    except ValueError:
        return str(resolved)


def _config_label(config: Any) -> str:
    label = str(getattr(config, "label", "") or "")
    if label:
        return label
    name = str(getattr(config, "name", "") or "")
    return name.rsplit(".", 1)[-1]


def _config_path(config: Any) -> Path | None:
    value = getattr(config, "path", None)
    return Path(str(value)) if value else None


def _package_root(record: PackageRecord) -> Path | None:
    """解析包根：清单文件父目录 → ``backend.apps`` 的 AppConfig.path → 清单 root。"""

    if record.manifest_path:
        return Path(record.manifest_path).parent
    for label in record.manifest.backend.apps:
        try:
            config = django_apps.get_app_config(label)
        except LookupError:
            continue
        directory = _config_path(config)
        if directory is not None:
            return directory
    root = record.manifest.root
    if root != Path() and root.is_dir():
        return Path(str(root))
    return None


def _validate_str_list(value: Any, field_name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        return [f"{field_name} 必须是字符串数组"]
    return []


def _validate_file_entries(entries: Any, field_name: str, *, sample: bool) -> list[str]:
    if entries is None:
        return []
    if not isinstance(entries, list):
        return ["files / sample 必须是数组"]
    errors: list[str] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(f"{field_name} 第 {index + 1} 个条目不是对象")
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            errors.append("种子文件名必须是非空字符串")
            continue
        if name.startswith("/") or ".." in Path(name).parts:
            errors.append(f"种子文件必须是层内相对路径：{name}")
            continue
        if not name.endswith(".json"):
            errors.append(f"种子文件必须是 .json：{name}")
            continue
        if sample and not name.startswith("sample/"):
            errors.append(f"示例种子必须放在 sample/ 下：{name}")
            continue
        if name in seen:
            errors.append(f"重复声明的种子文件：{name}")
            continue
        seen.add(name)
        model = entry.get("model")
        if not isinstance(model, str) or "." not in model:
            errors.append(f"{name} 的 model 必须是 app_label.model")
        if not sample and entry.get("kind", "contract") not in SEED_KINDS:
            errors.append(f"{name} 的 kind 不在 {SEED_KINDS} 内：{entry.get('kind')}")
        if not isinstance(entry.get("order", 10), int):
            errors.append(f"{name} 的 order 必须是整数")
    return errors


def _validate_grants(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        name: Any = value
        order_ok = True
    elif isinstance(value, dict):
        name = value.get("name")
        order_ok = isinstance(value.get("order", 900), int)
    else:
        return ["grants 必须是字符串或对象"]
    errors: list[str] = []
    if not order_ok:
        errors.append("grants.order 必须是整数")
    if not isinstance(name, str) or not name:
        errors.append("种子文件名必须是非空字符串")
    elif name.startswith("/") or ".." in Path(name).parts:
        errors.append(f"种子文件必须是层内相对路径：{name}")
    elif not name.endswith(".json"):
        errors.append(f"种子文件必须是 .json：{name}")
    return errors


def _manifest_schema_errors(raw: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    version = raw.get("version")
    if version != SEED_MANIFEST_VERSION:
        errors.append(f"version 必须为 {SEED_MANIFEST_VERSION}，实际 {version!r}")
    app = raw.get("app")
    if not isinstance(app, str) or not app:
        errors.append("app 必须是非空字符串")
    if "files" not in raw and "sample" not in raw:
        errors.append("至少声明 files 或 sample 之一")
    for field_name in STR_FIELDS:
        errors.extend(_validate_str_list(raw.get(field_name), field_name))
    errors.extend(_validate_file_entries(raw.get("files"), "files", sample=False))
    errors.extend(_validate_file_entries(raw.get("sample"), "sample", sample=True))
    errors.extend(_validate_grants(raw.get("grants")))
    return errors


def _str_tuple(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))


def _manifest_names(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    names: list[str] = []
    for entry in value:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str):
            names.append(entry["name"])
    return tuple(names)


def _grants_name(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and isinstance(value.get("name"), str):
        return str(value["name"])
    return ""


def _manifest_data(raw: dict[str, Any]) -> _SeedManifestData:
    app = raw.get("app")
    return _SeedManifestData(
        app=app if isinstance(app, str) else "",
        files=_manifest_names(raw.get("files")),
        sample=_manifest_names(raw.get("sample")),
        grants=_grants_name(raw.get("grants")),
        url_prefixes=_str_tuple(raw.get("url_prefixes")),
        config_keys=_str_tuple(raw.get("config_keys")),
        dict_codes=_str_tuple(raw.get("dict_codes")),
    )


def _missing_declared_file_problems(
    data: _SeedManifestData,
    manifest_file: Path,
    package_id: str,
) -> list[Problem]:
    base = manifest_file.parent
    declared = [*data.files, *data.sample]
    if data.grants:
        declared.append(data.grants)
    problems: list[Problem] = []
    for name in declared:
        target = base / name
        if target.is_file():
            continue
        problems.append(
            _problem(
                "XADM-SEED-002",
                f"种子清单声明的种子文件缺失：{name}",
                package=package_id,
                path=_display_path(target),
            )
        )
    return problems


def _load_seed_manifest(
    manifest_file: Path,
    package_id: str,
    manifest_display: str,
) -> tuple[_SeedManifestData | None, list[Problem]]:
    try:
        raw = json.loads(manifest_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, [
            _problem(
                "XADM-SEED-002",
                f"种子清单无法解析：{exc}",
                package=package_id,
                path=manifest_display,
            )
        ]
    if not isinstance(raw, dict):
        return None, [_problem("XADM-SEED-002", "种子清单必须是 JSON 对象", package=package_id, path=manifest_display)]
    errors = _manifest_schema_errors(raw)
    if errors:
        return None, [
            _problem(
                "XADM-SEED-002",
                f"种子清单非法：{error}",
                package=package_id,
                path=manifest_display,
            )
            for error in errors
        ]
    data = _manifest_data(raw)
    problems = _missing_declared_file_problems(data, manifest_file, package_id)
    return data, problems


def _entry_dto(
    package: str,
    app: str,
    path: str,
    manifest: str | None,
    files: int,
    *,
    ok: bool,
) -> dict[str, Any]:
    return {
        "package": package,
        "app": app,
        "path": path,
        "manifest": manifest,
        "files": files,
        "ok": ok,
    }


def _reconcile_entry(record: PackageRecord, root: Path | None, declared: str) -> _EntryResult:
    package_id = record.manifest.id
    apps = record.manifest.backend.apps
    fallback_app = apps[0] if apps else ""
    seed_dir = (root / declared) if root is not None else Path(declared)
    seed_display = _display_path(seed_dir)
    manifest_file = seed_dir / SEED_MANIFEST_NAME
    manifest_display = _display_path(manifest_file)
    if not seed_dir.is_dir():
        problem = _problem(
            "XADM-SEED-001",
            f"声明的种子目录不存在：{declared}",
            package=package_id,
            path=seed_display,
        )
        entry = _entry_dto(package_id, fallback_app, seed_display, None, 0, ok=False)
        return _EntryResult(entry=entry, problems=(problem,), manifest_file=None, parsed=None)
    if not manifest_file.is_file():
        problem = _problem(
            "XADM-SEED-001",
            f"种子目录缺少 {SEED_MANIFEST_NAME}：{seed_display}",
            package=package_id,
            path=manifest_display,
        )
        entry = _entry_dto(package_id, fallback_app, seed_display, None, 0, ok=False)
        return _EntryResult(entry=entry, problems=(problem,), manifest_file=None, parsed=None)
    data, problems = _load_seed_manifest(manifest_file, package_id, manifest_display)
    app = data.app if data is not None and data.app else fallback_app
    if data is not None and data.app not in set(apps):
        allowed = ",".join(apps) or "-"
        problems.append(
            _problem(
                "XADM-SEED-003",
                f"种子清单 app={data.app!r} 不属于所属包 backend.apps（{allowed}）",
                package=package_id,
                path=manifest_display,
            )
        )
    files = len(data.files) if data is not None else 0
    ok = not any(problem.code in ENTRY_PROBLEM_CODES for problem in problems)
    parsed = (
        _ParsedSeedManifest(package=package_id, manifest_file=manifest_file, data=data) if data is not None else None
    )
    entry = _entry_dto(package_id, app, seed_display, manifest_display, files, ok=ok)
    return _EntryResult(entry=entry, problems=tuple(problems), manifest_file=manifest_file, parsed=parsed)


def _reconcile_records(records: list[PackageRecord]) -> _ReconcileState:
    state = _ReconcileState()
    for record in records:
        root = _package_root(record)
        for declared in record.manifest.seeds:
            outcome = _reconcile_entry(record, root, declared)
            state.entries.append(outcome.entry)
            state.problems.extend(outcome.problems)
            if outcome.manifest_file is not None:
                state.declared_manifests.add(outcome.manifest_file.resolve())
            if outcome.parsed is not None:
                state.parsed.append(outcome.parsed)
    return state


def _uncovered_app_problems(declared_manifests: set[Path]) -> list[Problem]:
    problems: list[Problem] = []
    seen: set[Path] = set()
    for config in django_apps.get_app_configs():
        directory = _config_path(config)
        if directory is None:
            continue
        manifest_file = directory / SEED_DIR_NAME / SEED_MANIFEST_NAME
        if not manifest_file.is_file():
            continue
        resolved = manifest_file.resolve()
        if resolved in declared_manifests or resolved in seen:
            continue
        seen.add(resolved)
        label = _config_label(config)
        manifest_display = _display_path(manifest_file)
        problems.append(
            _problem(
                "XADM-SEED-004",
                f"已装配 app {label} 存在 {SEED_DIR_NAME}/{SEED_MANIFEST_NAME} 但未被任何包清单声明：{manifest_display}",
                package=label,
                path=manifest_display,
            )
        )
    return problems


def _normalize_url_prefix(value: str) -> str:
    normalized = value.strip().strip("/")
    return f"{normalized}/" if normalized else ""


def _declared_keys(data: _SeedManifestData, field_name: str) -> tuple[str, ...]:
    if field_name == "url_prefixes":
        keys = (_normalize_url_prefix(raw) for raw in data.url_prefixes)
        return tuple(key for key in keys if key)
    raw_values = data.config_keys if field_name == "config_keys" else data.dict_codes
    return tuple(value for value in raw_values if value)


def _declaration_conflicts(parsed: list[_ParsedSeedManifest]) -> list[Problem]:
    problems: list[Problem] = []
    for field_name in DECLARATION_FIELDS:
        owners: dict[str, list[tuple[str, str]]] = {}
        for manifest in parsed:
            display = _display_path(manifest.manifest_file)
            for key in _declared_keys(manifest.data, field_name):
                owners.setdefault(key, []).append((manifest.package, display))
        for key, sources in sorted(owners.items()):
            if len(sources) < 2:
                continue
            paths = "、".join(dict.fromkeys(path for _package, path in sources))
            package, path = sources[0]
            problems.append(
                _problem(
                    "XADM-SEED-005",
                    f"{field_name} 重复声明：{key}（来源：{paths}）",
                    package=package,
                    path=path,
                )
            )
    return problems


def _human_lines(
    records: list[PackageRecord],
    entries: list[dict[str, Any]],
    problems: list[Problem],
) -> list[str]:
    if not entries:
        return ["未发现种子声明：包清单未声明 seeds 目录（可在 xadmin.json 的 seeds 中声明）"]
    apps_by_package = {record.manifest.id: ",".join(record.manifest.backend.apps) or "-" for record in records}
    columns = ("包", "APPS", "种子目录", "APP", "种子数", "状态")
    rows = [
        (
            str(entry["package"]),
            apps_by_package.get(str(entry["package"]), "-"),
            str(entry["path"]),
            str(entry["app"] or "-"),
            str(entry["files"]),
            "通过" if entry["ok"] else "失败",
        )
        for entry in entries
    ]
    status = "通过" if not problems else "失败"
    summary = (
        f"[xadmin package seeds] 对账 {len(records)} 个包、{len(entries)} 条种子声明："
        f"问题 {len(problems)} 个（{status}）"
    )
    return [summary, format_table(columns, rows)]


def run_seeds_command(options: dict[str, Any]) -> CliResult:
    """对账包清单 ``seeds`` 声明与磁盘种子清单（只读、不访问数据库）。"""

    records = discover_package_records()
    state = _reconcile_records(records)
    problems = [
        *state.problems,
        *_uncovered_app_problems(state.declared_manifests),
        *_declaration_conflicts(state.parsed),
    ]
    problems.sort(key=lambda problem: (problem.code, problem.package, problem.path))
    payload = {
        "ok": not problems,
        "checked": len(records),
        "declared": len(state.entries),
        "entries": state.entries,
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    result = CliResult(payload=payload, exit_code=0 if not problems else 1)
    result.error_lines.extend(problems_to_error_lines(problems))
    if not options.get("json_output"):
        result.lines.extend(_human_lines(records, state.entries, problems))
    return result
