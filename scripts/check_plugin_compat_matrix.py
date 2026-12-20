#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件兼容矩阵门禁：官方包 / 示例 / 模板与前端 runtime 扩展清单一致性校验（问题退出码 1）。

校验面：清单 / 注册表（字段、模块、依赖、契约、宿主与 SDK 区间、``load_order``）、前端 SDK 区间
（``../xadmin-client`` / ``<root>/xadmin-client`` 缺失以 ``XADM-PKG-209`` 失败，不得静默跳过）、
``xadmin.extension.json`` 的 ``host`` / ``sdk`` 区间；独立运行，不依赖 Django settings / 数据库。
静态清单区间校验：``host`` / ``sdk.backend`` 为 PEP 440（不支持 ``^`` / ``||`` / x-range），
``sdk.frontend`` 为 npm semver（自译器不支持 hyphen range 与裸 ``x``）；``--host-versions`` 的
``host_versions`` 是预发布宿主占位，不改变校验行为（拦不住「区间没变但宿主 API 变了」）。
用法:: python scripts/check_plugin_compat_matrix.py [--root DIR] [--json]（可加 --host-versions 6.0.0）
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

REPO_ROOT = Path(__file__).resolve().parent.parent
for _import_path in (str(REPO_ROOT), str(REPO_ROOT / "packages" / "xadmin-common")):
    if _import_path not in sys.path:
        sys.path.insert(0, _import_path)

from common.core.package import (  # noqa: E402
    PackageManifestError,
    PackageRecord,
    load_package_manifest,
    validate_package_registry,
)
from common.core.plugin.dependencies import resolve_plugin_order  # noqa: E402

#: 前端 runtime 扩展清单文件名
EXTENSION_MANIFEST_FILENAME = "xadmin.extension.json"
#: 扫描排除目录（虚拟环境 / 回收站 / 构建与测试产物）
SKIP_DIRS = frozenset(
    ".git .venv .mypy_cache .pytest_cache .ruff_cache __pycache__ _delete data dist "
    "migrations node_modules playwright-report test-results tests tmp".split()
)
_SEMVER_BASE = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-+].*)?$")


# ---------------------------------------------------------------- 版本事实源


def resolve_host_version() -> str:
    """宿主版本：直接解析 ``server/const.py`` 的 ``VERSION``（不触发 Django）。"""

    path = REPO_ROOT / "server" / "const.py"
    matched = re.search(r'^VERSION\s*=\s*["\']([^"\']+)["\']', path.read_text(encoding="utf-8"), re.MULTILINE)
    if not matched:
        raise SystemExit(f"无法从 server/const.py 解析 VERSION：{path}")
    return matched.group(1).strip()


def resolve_sdk_backend_version() -> str:
    """后端 SDK 版本：解析 ``plugin_sdk.py`` 的 ``PLUGIN_SDK_VERSION``（不触发 Django）。"""

    path = REPO_ROOT / "packages" / "xadmin-common" / "common" / "plugin_sdk.py"
    text = path.read_text(encoding="utf-8")
    matched = re.search(r'^PLUGIN_SDK_VERSION\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
    if not matched:
        raise SystemExit(f"无法从 plugin_sdk.py 解析 PLUGIN_SDK_VERSION：{path}")
    return matched.group(1).strip()


def resolve_client_root(root: Path) -> Path:
    """前端仓根：``XADMIN_CLIENT_DIR`` > 同级 / 子目录 ``xadmin-client``。"""
    override = os.environ.get("XADMIN_CLIENT_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    candidates = (root.parent / "xadmin-client", root / "xadmin-client")
    return next((item for item in candidates if item.is_dir()), candidates[0])


def resolve_frontend_sdk_version(client_root: Path) -> str | None:
    """前端 SDK 版本：优先 ``@xadmin-io/sdk`` 包版本，其次 ``PLUGIN_SDK_VERSION`` 声明。"""

    if not client_root.is_dir():
        return None
    sdk_package = client_root / "packages" / "xadmin-sdk" / "package.json"
    if sdk_package.is_file():
        try:
            payload = json.loads(sdk_package.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("version"), str) and payload["version"].strip():
            return payload["version"].strip()
    extension_source = client_root / "src" / "sdk" / "plugin" / "extension.ts"
    if extension_source.is_file():
        matched = re.search(
            r'PLUGIN_SDK_VERSION\s*=\s*["\']([^"\']+)["\']', extension_source.read_text(encoding="utf-8")
        )
        if matched:
            return matched.group(1).strip()
    return None


# ---------------------------------------------------------------- semver 约束


def _semver_upper(parts: tuple[int, ...], *, tilde: bool) -> str:
    """按 npm semver 语义计算上界（caret / tilde / x-range 共用）。"""

    major = parts[0]
    minor = parts[1] if len(parts) > 1 else None
    patch = parts[2] if len(parts) > 2 else None
    if tilde:
        return f"<{major}.{minor + 1}.0" if minor is not None else f"<{major + 1}.0.0"
    if major > 0 or minor is None:
        return f"<{major + 1}.0.0"
    if minor > 0 or patch is None:
        return f"<0.{minor + 1}.0"
    return f"<0.0.{patch + 1}"


def _version_parts(raw: str) -> tuple[int, ...]:
    matched = _SEMVER_BASE.match(raw.strip())
    if not matched:
        raise InvalidSpecifier(f"非法 semver 版本：{raw!r}")
    return tuple(int(group) for group in matched.groups() if group is not None)


def _expand_token(token: str) -> list[str]:
    """把单个 npm semver token 展开为 PEP 440 子句列表。"""

    token = token.strip()
    if not token or token == "*":
        return []
    if token.startswith("^") or token.startswith("~"):
        parts = _version_parts(token[1:])
        lower = ".".join(str(part) for part in parts)
        return [f">={lower}", _semver_upper(parts, tilde=token.startswith("~"))]
    for operator in (">=", "<=", "==", "!=", ">", "<", "="):
        if token.startswith(operator):
            raw = token[len(operator) :].strip()
            try:
                Version(raw)
            except InvalidVersion as exc:
                raise InvalidSpecifier(f"非法 semver 约束：{token!r}") from exc
            return [f"{'==' if operator == '=' else operator}{raw}"]
    if re.search(r"[xX*]", token.split(".")[-1]):
        base = token.split(".")[:-1]
        if not base or len(base) > 2 or any(not part.isdigit() for part in base):
            raise InvalidSpecifier(f"非法 semver 约束：{token!r}")
        parts = tuple(int(part) for part in base)
        lower = ".".join(str(part) for part in parts)
        return [f">={lower}", _semver_upper(parts, tilde=True)]
    if _SEMVER_BASE.match(token):
        parts = _version_parts(token)
        if len(parts) == 3:
            return [f"=={parts[0]}.{parts[1]}.{parts[2]}"]
        lower = ".".join(str(part) for part in parts)
        return [f">={lower}", _semver_upper(parts, tilde=True)]
    raise InvalidSpecifier(f"非法 semver 约束：{token!r}")


def parse_semver_range(spec: str) -> list[SpecifierSet]:
    """解析 npm semver 区间（支持 ``^`` / ``~`` / 比较符 / x-range / ``||``）。"""

    alternatives: list[SpecifierSet] = []
    for alternative in spec.split("||"):
        tokens = [token for token in re.split(r"[\s,]+", alternative.strip()) if token]
        if not tokens:
            raise InvalidSpecifier(f"空 semver 约束：{spec!r}")
        clauses: list[str] = []
        for token in tokens:
            clauses.extend(_expand_token(token))
        try:
            alternatives.append(SpecifierSet(",".join(clauses)))
        except InvalidSpecifier as exc:
            raise InvalidSpecifier(f"非法 semver 约束 {spec!r}：{exc}") from exc
    if not alternatives:
        raise InvalidSpecifier(f"空 semver 约束：{spec!r}")
    return alternatives


def semver_satisfies(version: str, spec: str) -> bool:
    """判断 npm semver 区间是否包含指定版本（非法区间抛 ``InvalidSpecifier``）。"""

    target = Version(version)
    return any(specifier.contains(target, prereleases=True) for specifier in parse_semver_range(spec))


# ---------------------------------------------------------------- 扫描与校验


def _iter_manifests(root: Path, filename: str):
    for path in sorted(root.rglob(filename)):
        if not path.is_file():
            continue
        if set(path.relative_to(root).parts[:-1]) & SKIP_DIRS:
            continue
        yield path


def _problem(code: str, message: str, package: str = "", module: str = "", path: str = "") -> dict[str, str]:
    return {"code": code, "message": message, "package": package, "module": module, "path": path}


def _owned_problem(code: str, message: str, entry: dict[str, Any]) -> dict[str, str]:
    return _problem(code, message, entry["id"], path=entry["source"])


def _base_entry(package_id: str, version: str, kind: str, source: str) -> dict[str, Any]:
    entry: dict[str, Any] = {"id": package_id, "version": version, "kind": kind, "source": source}
    entry.update(host="", sdk_backend="", sdk_frontend="", manifest=None, problems=[])
    return entry


def _load_manifest_entries(root: Path) -> tuple[list[dict[str, Any]], list[PackageRecord]]:
    entries: list[dict[str, Any]] = []
    records: list[PackageRecord] = []
    for path in _iter_manifests(root, "xadmin.json"):
        relative = path.relative_to(root).as_posix()
        try:
            manifest = load_package_manifest(path)
        except PackageManifestError as exc:
            fallback_id = path.parent.name
            entry = _base_entry(fallback_id, "", "", relative)
            entry["problems"].append(
                {"code": exc.code, "message": str(exc), "package": fallback_id, "module": "", "path": relative}
            )
            entries.append(entry)
            continue
        entry = _base_entry(manifest.id, manifest.version, manifest.kind, relative)
        entry.update(
            host=manifest.host, sdk_backend=manifest.sdk_backend, sdk_frontend=manifest.sdk_frontend, manifest=manifest
        )
        entries.append(entry)
        records.append(PackageRecord(manifest=manifest, source=relative, entry=manifest.id, manifest_path=str(path)))
    return entries, records


def _load_extension_entries(root: Path, host: str, frontend_version: str | None) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for path in _iter_manifests(root, EXTENSION_MANIFEST_FILENAME):
        relative = path.relative_to(root).as_posix()
        fallback_id = path.parent.parent.name if path.parent.name[:1].isdigit() else path.parent.name
        entry = _base_entry(fallback_id, "", "extension", relative)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            code = "XADM-PKG-101" if isinstance(exc, OSError) else "XADM-PKG-102"
            entry["problems"].append(_owned_problem(code, f"扩展清单解析失败：{exc}", entry))
            entries.append(entry)
            continue
        if not isinstance(payload, dict):
            entry["problems"].append(_owned_problem("XADM-PKG-102", "扩展清单顶层必须是 JSON 对象", entry))
            entries.append(entry)
            continue
        raw_id = payload.get("id")
        package_id = raw_id if isinstance(raw_id, str) else fallback_id
        raw_version = payload.get("version")
        version = raw_version if isinstance(raw_version, str) else ""
        raw_host = payload.get("host")
        host_spec = raw_host if isinstance(raw_host, str) else ""
        raw_sdk = payload.get("sdk")
        if isinstance(raw_sdk, str):
            sdk_spec = raw_sdk
        elif isinstance(raw_sdk, dict) and isinstance(raw_sdk.get("frontend"), str):
            sdk_spec = raw_sdk["frontend"]
        else:
            sdk_spec = ""
        entry = _base_entry(package_id, version, "extension", relative)
        entry.update(host=host_spec, sdk_frontend=sdk_spec)
        if not package_id or not version:
            entry["problems"].append(_owned_problem("XADM-PKG-102", "扩展清单缺少 id / version", entry))
        _check_extension_ranges(entry, host, frontend_version)
        entries.append(entry)
    return entries


def _check_extension_ranges(entry: dict[str, Any], host: str, frontend_version: str | None) -> None:
    host_spec = entry["host"].strip()
    if host_spec:
        try:
            specifier = SpecifierSet(host_spec)
        except InvalidSpecifier:
            entry["problems"].append(_owned_problem("XADM-PKG-103", f"host {host_spec!r} 不是合法的版本约束", entry))
        else:
            if not specifier.contains(Version(host), prereleases=True):
                entry["problems"].append(
                    _owned_problem("XADM-PKG-206", f"host 约束 {host_spec} 不包含当前版本 {host}", entry)
                )
    sdk_spec = entry["sdk_frontend"].strip()
    if sdk_spec and frontend_version:
        try:
            satisfied = semver_satisfies(frontend_version, sdk_spec)
        except InvalidSpecifier:
            entry["problems"].append(_owned_problem("XADM-PKG-103", f"sdk {sdk_spec!r} 不是合法的 semver 约束", entry))
        else:
            if not satisfied:
                message = f"sdk 约束 {sdk_spec} 不包含当前前端 SDK 版本 {frontend_version}"
                entry["problems"].append(_owned_problem("XADM-PKG-206", message, entry))


def _apply_registry_problems(
    entries: list[dict[str, Any]],
    records: list[PackageRecord],
    host: str,
    sdk_backend: str,
    global_problems: list[dict[str, str]],
) -> None:
    payloads: list[dict[str, str]] = [
        _problem(problem.code, problem.message, problem.package, problem.module, problem.path)
        for problem in validate_package_registry(records, host_version=host, sdk_backend_version=sdk_backend)
    ]
    resolution = resolve_plugin_order(
        [record.manifest for record in records], host_version=host, sdk_version=sdk_backend
    )
    for problem in resolution.problems:
        payloads.append(_problem(problem.code, problem.message, problem.package, problem.module))
    by_id: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        if entry["manifest"] is not None:
            by_id.setdefault(entry["id"], []).append(entry)
    seen: set[tuple[str, str, str, str]] = set()
    for payload in payloads:
        key = (payload["code"], payload["message"], payload["package"], payload["module"])
        if key in seen:
            continue
        seen.add(key)
        targets = by_id.get(payload["package"])
        if not targets:
            global_problems.append(payload)
            continue
        for entry in targets:
            entry["problems"].append(payload)


def _check_frontend_ranges(entries: list[dict[str, Any]], frontend_version: str | None) -> None:
    if not frontend_version:
        return
    for entry in entries:
        manifest = entry["manifest"]
        if manifest is None or not manifest.sdk_frontend.strip():
            continue
        spec = manifest.sdk_frontend.strip()
        try:
            satisfied = semver_satisfies(frontend_version, spec)
        except InvalidSpecifier as exc:
            entry["problems"].append(_owned_problem("XADM-PKG-103", f"sdk.frontend 约束非法：{exc}", entry))
            continue
        except InvalidVersion as exc:
            entry["problems"].append(_owned_problem("XADM-PKG-206", f"前端 SDK 版本不可解析：{exc}", entry))
            continue
        if not satisfied:
            message = f"sdk.frontend 约束 {spec} 不包含当前前端 SDK 版本 {frontend_version}"
            entry["problems"].append(_owned_problem("XADM-PKG-206", message, entry))


def _check_for_host(
    root: Path, host: str, sdk_backend: str, frontend_version: str | None, skipped: list[str]
) -> dict[str, Any]:
    """按指定宿主版本执行一次兼容矩阵校验（默认输出结构与原 check_matrix 一致）。"""

    entries, records = _load_manifest_entries(root)
    entries.extend(_load_extension_entries(root, host, frontend_version))
    global_problems: list[dict[str, str]] = []
    if not entries:
        global_problems.append(_problem("XADM-PKG-101", f"未发现可校验的包清单或扩展清单：{root}"))
    _apply_registry_problems(entries, records, host, sdk_backend, global_problems)
    _check_frontend_ranges(entries, frontend_version)
    entries.sort(key=lambda item: (item["id"], item["source"]))
    keys = ("id", "version", "kind", "source", "host", "sdk_backend", "sdk_frontend")
    packages = [
        {**{key: entry[key] for key in keys}, "ok": not entry["problems"], "problems": entry["problems"]}
        for entry in entries
    ]
    ok = not global_problems and all(item["ok"] for item in packages)
    payload: dict[str, Any] = {"ok": ok, "checked": len(packages), "host": host, "sdk_backend": sdk_backend}
    payload.update(sdk_frontend=frontend_version or "", packages=packages, skipped=skipped)
    payload["problems"] = global_problems
    return payload


def _matrix_entry(
    root: Path, host: str, sdk_backend: str, frontend_version: str | None, skipped: list[str]
) -> dict[str, Any]:
    """单宿主版本的矩阵条目：仅保留 ok / checked / problems（含全局与逐包问题）。"""

    try:
        Version(host)
    except InvalidVersion:
        problem = _problem("XADM-PKG-103", f"宿主版本不可解析：{host}")
        return {"host": host, "ok": False, "checked": 0, "problems": [problem]}
    item = _check_for_host(root, host, sdk_backend, frontend_version, skipped)
    problems = [*item["problems"], *(problem for package in item["packages"] for problem in package["problems"])]
    return {"host": host, "ok": item["ok"], "checked": item["checked"], "problems": problems}


def check_matrix(
    root: Path, *, client_root: Path | None = None, host_versions: Sequence[str] | None = None
) -> dict[str, Any]:
    """执行完整兼容矩阵校验并返回机读结果（不打印、不退出）；可选多宿主版本矩阵。"""

    host = resolve_host_version()
    sdk_backend = resolve_sdk_backend_version()
    resolved_client = client_root if client_root is not None else resolve_client_root(root)
    frontend_version = resolve_frontend_sdk_version(resolved_client)
    skipped: list[str] = []
    frontend_problem: dict[str, str] | None = None
    if frontend_version is None:
        skipped.append(f"sdk.frontend：未找到前端 SDK 版本（{resolved_client}），前端兼容检查未执行")
        reason = "已检出但未解析到前端 SDK 版本" if resolved_client.is_dir() else "未检出 xadmin-client"
        frontend_problem = _problem(
            "XADM-PKG-209",
            f"{reason}（{resolved_client}）：请检出 xadmin-client 或设置 XADMIN_CLIENT_DIR，sdk.frontend 不得跳过",
        )
    result = _check_for_host(root, host, sdk_backend, frontend_version, skipped)
    if frontend_problem is not None:
        result["problems"].append(frontend_problem)
        result["ok"] = False
    if host_versions:
        matrix = [_matrix_entry(root, item, sdk_backend, frontend_version, skipped) for item in host_versions]
        result["matrix"] = matrix
        result["ok"] = result["ok"] and all(item["ok"] for item in matrix)
    return result


# ---------------------------------------------------------------- 输出


def _render_table(packages: list[dict[str, Any]]) -> list[str]:
    headers = ("ID", "VERSION", "KIND", "HOST", "SDK BACKEND", "RESULT")
    rows = [
        (
            str(item["id"]),
            str(item["version"] or "-"),
            str(item["kind"] or "-"),
            str(item["host"] or "-"),
            str(item["sdk_backend"] or "-"),
            "OK" if item["ok"] else "FAIL",
        )
        for item in packages
    ]
    widths = [max(len(headers[index]), *(len(row[index]) for row in rows)) for index in range(len(headers))]
    lines = ["  ".join(header.ljust(widths[index]) for index, header in enumerate(headers))]
    lines.append("  ".join("-" * width for width in widths))
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row)))
    return lines


def _render_text(result: dict[str, Any]) -> str:
    lines = [
        f"插件兼容矩阵：宿主 {result['host']} · 后端 SDK {result['sdk_backend']} · 前端 SDK {result['sdk_frontend'] or '（跳过）'}"
    ]
    lines.extend(_render_table(result["packages"]))
    for item in result.get("matrix", []):
        status = "通过" if item["ok"] else "失败"
        lines.append(f"宿主矩阵 {item['host']}：{status}（问题 {len(item['problems'])} 项）")
    for item in result["skipped"]:
        lines.append(f"[skip] {item}")
    issue_lines: list[str] = []
    for package in result["packages"]:
        for problem in package["problems"]:
            issue_lines.append(f"  - [{problem['code']}] {package['id']}: {problem['message']}")
    for problem in result["problems"]:
        issue_lines.append(f"  - [{problem['code']}] {problem['package'] or '(全局)'}: {problem['message']}")
    lines.append("问题清单：")
    lines.extend(issue_lines or ["  无"])
    status = "通过" if result["ok"] else "失败"
    lines.append(f"结果：{status}（检查 {result['checked']} 项，跳过 {len(result['skipped'])} 项）")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="插件兼容矩阵门禁（清单 / 宿主 / SDK / 依赖 / 契约）")
    parser.add_argument("--root", "--target", dest="root", default="", help="扫描根目录（默认当前仓库根）")
    parser.add_argument("--json", action="store_true", help="输出 JSON 结构")
    parser.add_argument("--host-versions", default="", help="多宿主版本（逗号分隔，如 6.0.0）")
    parser.add_argument("--host-version", action="append", default=[], help="宿主版本（可重复指定）")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else REPO_ROOT
    if not root.is_dir():
        print(f"扫描根目录不存在：{root}")
        return 1
    versions = [item.strip() for item in args.host_versions.split(",") if item.strip()]
    versions.extend(item.strip() for item in args.host_version if item.strip())
    result = check_matrix(root, host_versions=list(dict.fromkeys(versions)) or None)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(_render_text(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
