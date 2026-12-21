#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""第三方包词条对称、前端导入边界与四向对账校验。

- 后端词条（``locales/*.json``）：以 ``zh`` / ``zh-CN`` / ``zh_CN`` 为中文、``en`` /
  ``en-US`` / ``en_US`` 为英文，每对同时存在时展平嵌套键并比较集合；仅存在单语种文件时
  只校验 JSON 结构与顶层对象（问题码 ``XADM-PKG-503``）。
- 前端导入边界（``XADM-PKG-503``）：扫描前端扩展源码与 ``frontend/`` 下构建产物的
  import / export / require 说明符，禁止宿主内部路径（``@/`` 仅允许 ``@/sdk/``、
  ``@build/``、宿主顶层模块与相对路径越界）。
- 四向对账（``XADM-PKG-504``）：菜单种子（``component`` / ``name`` / ``path``）↔
  权限点（``<action>:<Component>``）↔ 前端扩展 ``pages`` / 页面源码 ↔ 清单
  ``frontend.extensions`` / ``seeds`` / ``modules[].menus`` 声明。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from common.core.package import MANIFEST_FILENAME, PackageManifest, Problem
from common.core.plugin.host_import_boundary import BLOCKED_HOST_MODULES
from devtools.services.package_frontend_pages import pages_keys
from devtools.services.package_host_roots import host_extension_dirs

#: 问题码：前端贡献与词条问题（与 package_deep_check 保持一致）
FRONTEND_CODE = "XADM-PKG-503"
#: 问题码：菜单 / 权限点 / 前端 pages / 清单声明四向对账问题
RECONCILE_CODE = "XADM-PKG-504"
_SKIP_DIRS = frozenset({"tests", "__pycache__"})
#: 前端扫描跳过的目录（构建产物目录 dist/build 仍扫描，确保边界不外泄）
_FRONTEND_SKIP_DIRS = frozenset({"node_modules", "__pycache__", "tests", ".git"})
#: 前端源码 / 构建产物后缀
_FRONTEND_SOURCE_SUFFIXES = frozenset({".ts", ".tsx", ".js", ".jsx", ".vue", ".mjs", ".cjs"})
#: 前端禁止导入的宿主顶层模块（与 worker 导入边界共用单一规范名单）
_HOST_MODULE_ROOTS = BLOCKED_HOST_MODULES
_IMPORT_SPEC_PATTERNS = (
    re.compile(r"""\bfrom\s*["']([^"']+)["']"""),
    re.compile(r"""\bimport\s*["']([^"']+)["']"""),
    re.compile(r"""\b(?:require|import)\s*\(\s*["']([^"']+)["']\s*\)"""),
)
_PERMISSION_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*:[A-Za-z][A-Za-z0-9_]*$")

#: 归一化后的语言标识 → 英文候选优先顺序
_EN_CANDIDATES: dict[str, tuple[str, ...]] = {
    "zh-cn": ("en-us", "en"),
    "zh": ("en", "en-us"),
}


def _problem(message: str, manifest: PackageManifest, path: str) -> Problem:
    return Problem(code=FRONTEND_CODE, message=message, package=manifest.id, path=path)


def _flatten_keys(data: dict[str, Any], prefix: str = "") -> set[str]:
    keys: set[str] = set()
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            keys |= _flatten_keys(value, path)
        else:
            keys.add(path)
    return keys


def _normalize_locale(stem: str) -> str:
    return stem.strip().lower().replace("_", "-")


def _locale_dirs(manifest: PackageManifest) -> list[Path]:
    root = Path(manifest.root)
    direct = root / "locales"
    dirs: list[Path] = [direct] if direct.is_dir() else []
    for path in sorted(root.rglob("locales")):
        if not path.is_dir() or (direct.exists() and path.resolve() == direct.resolve()):
            continue
        parts = path.relative_to(root).parts[:-1]
        if any(part in _SKIP_DIRS or part.startswith(".") for part in parts):
            continue
        dirs.append(path)
    return dirs


def _json_files(locales_dir: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(locales_dir.rglob("*.json")):
        if not path.is_file():
            continue
        parts = path.relative_to(locales_dir).parts[:-1]
        if any(part in _SKIP_DIRS or part.startswith(".") for part in parts):
            continue
        files.append(path)
    return files


def _load_json_keys(path: Path, manifest: PackageManifest, problems: list[Problem]) -> set[str] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(_problem(f"词条 JSON 无法解析：{exc}", manifest, str(path)))
        return None
    if not isinstance(data, dict):
        problems.append(_problem("词条 JSON 顶层必须是键值对象", manifest, str(path)))
        return None
    return _flatten_keys(data)


def _check_locale_dir(manifest: PackageManifest, locales_dir: Path, problems: list[Problem]) -> None:
    zh_files: dict[str, Path] = {}
    en_files: dict[str, Path] = {}
    for path in _json_files(locales_dir):
        normalized = _normalize_locale(path.stem)
        if normalized in _EN_CANDIDATES:
            zh_files.setdefault(normalized, path)
        elif normalized in ("en", "en-us"):
            en_files.setdefault(normalized, path)
    loaded: dict[Path, set[str] | None] = {}

    def keys_of(path: Path) -> set[str] | None:
        if path not in loaded:
            loaded[path] = _load_json_keys(path, manifest, problems)
        return loaded[path]

    for normalized in sorted(zh_files):
        zh_file = zh_files[normalized]
        zh_keys = keys_of(zh_file)
        en_file = next((en_files[name] for name in _EN_CANDIDATES[normalized] if name in en_files), None)
        if en_file is None:
            continue
        en_keys = keys_of(en_file)
        if zh_keys is None or en_keys is None:
            continue
        only_zh = sorted(zh_keys - en_keys)
        only_en = sorted(en_keys - zh_keys)
        if only_zh or only_en:
            message = f"后端词条键集合不对称：{zh_file.name} 独有 {only_zh}，{en_file.name} 独有 {only_en}"
            problems.append(_problem(message, manifest, str(zh_file)))
    # 只有英文文件时也要做结构校验
    for en_file in en_files.values():
        keys_of(en_file)


def check_backend_locales(manifest: PackageManifest) -> list[Problem]:
    """校验后端包级 ``locales/*.json`` 的 JSON 结构与 zh/en 键集合对称。"""

    problems: list[Problem] = []
    for locales_dir in _locale_dirs(manifest):
        _check_locale_dir(manifest, locales_dir, problems)
    return problems


# ---------------------------------------------------------------- 前端导入边界


def _code_problem(code: str, message: str, manifest: PackageManifest, path: str) -> Problem:
    return Problem(code=code, message=message, package=manifest.id, path=path)


def _frontend_roots(manifest: PackageManifest) -> list[Path]:
    """前端根目录：包根，以及（包根下含 frontend/src 时）其父目录（宿主前端仓布局）。"""

    root = Path(manifest.root)
    roots = [root]
    parent = root.parent
    if parent != root and parent.is_dir() and any((parent / name).is_dir() for name in ("frontend", "src")):
        roots.append(parent)
    return roots


def _frontend_scan_roots(manifest: PackageManifest) -> list[Path]:
    """实际扫描目录：``frontend/`` 与 ``src/extensions/``（含宿主前端仓扩展目录，去重）。"""

    dirs: list[Path] = []
    seen: set[Path] = set()
    for root in _frontend_roots(manifest):
        for candidate in (root / "frontend", root / "src" / "extensions"):
            if not candidate.is_dir():
                continue
            resolved = candidate.resolve()
            if resolved not in seen:
                seen.add(resolved)
                dirs.append(candidate)
    for host_dir in host_extension_dirs(manifest.frontend.extensions):
        resolved = host_dir.resolve()
        if resolved not in seen:
            seen.add(resolved)
            dirs.append(host_dir)
    return dirs


def _skip_frontend_relative(parts: tuple[str, ...]) -> bool:
    return any(part in _FRONTEND_SKIP_DIRS or part.startswith(".") for part in parts)


def _extension_allowed_root(path: Path, scan_root: Path) -> Path:
    """文件所属扩展目录（``.../extensions/<dir>``）；不在扩展目录内时为扫描根。"""

    parts = path.parts
    for index, part in enumerate(parts):
        if part == "extensions" and index + 1 < len(parts) - 1:
            return Path(*parts[: index + 2])
    return scan_root


def _iter_import_specs(source: str) -> list[tuple[str, int]]:
    """提取 import / export / require 说明符与行号（去重、按位置排序）。"""

    found: dict[tuple[int, str], int] = {}
    for pattern in _IMPORT_SPEC_PATTERNS:
        for match in pattern.finditer(source):
            spec = match.group(1)
            line = source.count("\n", 0, match.start(1)) + 1
            found.setdefault((line, spec), match.start(1))
    return [(spec, line) for (line, spec), _pos in sorted(found.items(), key=lambda item: item[1])]


def _forbidden_specifier(spec: str, *, file: Path, allowed_root: Path, allow_host: bool = False) -> str | None:
    """判断前端导入说明符是否越界；``allow_host`` 时允许宿主内部路径（官方 bundled 源码插件）。"""

    if spec.startswith("."):
        resolved = (file.parent / spec).resolve()
        base = allowed_root.resolve()
        if resolved != base and base not in resolved.parents:
            return f"相对路径越界（{spec} 逃出扩展目录）"
        return None
    if allow_host:
        return None
    if spec.startswith("@/"):
        if spec == "@/sdk" or spec.startswith("@/sdk/"):
            return None
        return "宿主内部路径 @/（仅允许 @/sdk/）"
    if spec.startswith("@build/"):
        return "宿主构建期别名 @build/"
    cleaned = spec.split("?", 1)[0].split("#", 1)[0]
    head = cleaned.split("/", 1)[0].split(".", 1)[0]
    if head in _HOST_MODULE_ROOTS:
        return f"宿主内部模块 {spec}"
    return None


def check_frontend_boundaries(manifest: PackageManifest) -> list[Problem]:
    """扫描前端扩展源码与 ``frontend/`` 构建产物的导入边界（问题码 503）。"""

    problems: list[Problem] = []
    allow_host = manifest.kind == "official" and manifest.frontend.mode == "bundled"
    for scan_root in _frontend_scan_roots(manifest):
        for path in sorted(scan_root.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in _FRONTEND_SOURCE_SUFFIXES:
                continue
            if _skip_frontend_relative(path.relative_to(scan_root).parts[:-1]):
                continue
            try:
                source = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            allowed_root = _extension_allowed_root(path, scan_root)
            for spec, line in _iter_import_specs(source):
                reason = _forbidden_specifier(spec, file=path, allowed_root=allowed_root, allow_host=allow_host)
                if reason is None:
                    continue
                message = f"前端导入边界违规：{reason}（第 {line} 行）"
                problems.append(_code_problem(FRONTEND_CODE, message, manifest, str(path)))
    return problems


# ---------------------------------------------------------------- 四向对账


def _load_json_file(path: Path) -> Any | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _seed_menu_entries(manifest: PackageManifest) -> list[dict[str, Any]]:
    """读取种子目录的 ``menu.json`` 条目（含来源路径）。"""

    root = Path(manifest.root)
    dirs: list[Path] = []
    for declared in manifest.seeds:
        candidate = root / declared
        if candidate.is_dir() and candidate.resolve() not in {item.resolve() for item in dirs}:
            dirs.append(candidate)
    default = root / "seeds"
    if default.is_dir() and default.resolve() not in {item.resolve() for item in dirs}:
        dirs.append(default)
    entries: list[dict[str, Any]] = []
    for seed_dir in dirs:
        menu_file = seed_dir / "menu.json"
        if not menu_file.is_file():
            continue
        data = _load_json_file(menu_file)
        if not isinstance(data, list):
            continue
        for item in data:
            if isinstance(item, dict) and isinstance(item.get("fields"), dict):
                entries.append({"pk": str(item.get("pk") or ""), "fields": item["fields"], "path": str(menu_file)})
    return entries


def _runtime_extension_info(manifest: PackageManifest) -> dict[str, tuple[Path, set[str]]]:
    """发现包内 runtime 扩展清单（``xadmin.extension.json``）及其 ``pages`` 键集合。"""

    result: dict[str, tuple[Path, set[str]]] = {}
    for scan_root in _frontend_scan_roots(manifest):
        for path in sorted(scan_root.rglob("xadmin.extension.json")):
            if _skip_frontend_relative(path.relative_to(scan_root).parts[:-1]):
                continue
            data = _load_json_file(path)
            if not isinstance(data, dict):
                continue
            ext_id = data.get("id")
            if not isinstance(ext_id, str) or not ext_id or ext_id in result:
                continue
            source = _extension_entry_source(path, data)
            result[ext_id] = (path, pages_keys(source))
    return result


def _extension_entry_source(path: Path, data: dict[str, Any]) -> str:
    entry = data.get("entry")
    if isinstance(entry, str) and entry:
        try:
            return (path.parent / entry).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return ""
    chunks: list[str] = []
    for candidate in sorted(path.parent.rglob("*")):
        if candidate.is_file() and candidate.suffix.lower() in _FRONTEND_SOURCE_SUFFIXES:
            try:
                chunks.append(candidate.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                continue
    return "\n".join(chunks)


def _record_extension_sources(found: dict[str, set[str]], name: str, directory: Path) -> None:
    """登记扩展目录内源码文件的 stem 与相对无后缀路径（支持单页 index.vue 与嵌套页面）。"""

    keys = found.setdefault(name, set())
    for path in directory.rglob("*"):
        if path.is_file() and path.suffix.lower() in _FRONTEND_SOURCE_SUFFIXES:
            keys.add(path.stem)
            keys.add(path.relative_to(directory).with_suffix("").as_posix())


def _bundled_extension_dirs(manifest: PackageManifest) -> dict[str, set[str]]:
    """包内 bundled 前端扩展目录：目录名 → 源码文件 stem / 相对路径集合（含宿主前端仓扩展目录）。"""

    found: dict[str, set[str]] = {}
    for root in _frontend_roots(manifest):
        extensions_dirs: list[Path] = []
        direct = root / "src" / "extensions"
        if direct.is_dir():
            extensions_dirs.append(direct)
        frontend = root / "frontend"
        if frontend.is_dir():
            extensions_dirs.extend(path for path in sorted(frontend.rglob("extensions")) if path.is_dir())
        for extensions_dir in extensions_dirs:
            for child in sorted(extensions_dir.iterdir()):
                if not child.is_dir() or child.name.startswith("."):
                    continue
                _record_extension_sources(found, child.name, child)
        if manifest.frontend.mode == "bundled" and frontend.is_dir():
            has_nested = any(path.is_dir() for path in frontend.rglob("extensions"))
            if not has_nested and not (frontend / "xadmin.extension.json").is_file():
                name = manifest.frontend.extensions.strip() or frontend.name
                _record_extension_sources(found, name, frontend)
    for host_dir in host_extension_dirs(manifest.frontend.extensions):
        _record_extension_sources(found, host_dir.name, host_dir)
    return found


def _collect_menu_facts(manifest: PackageManifest) -> dict[str, Any]:
    page_names: set[str] = set()
    pk_to_name: dict[str, str] = {}
    components: list[tuple[str, str, str]] = []
    permissions: list[tuple[str, dict[str, Any], str]] = []
    for entry in _seed_menu_entries(manifest):
        fields = entry["fields"]
        name = fields.get("name")
        pk = entry["pk"]
        if pk and isinstance(name, str) and name:
            pk_to_name[pk] = name
        if isinstance(name, str) and name:
            if fields.get("menu_type") == 2:
                permissions.append((name, fields, entry["path"]))
            else:
                page_names.add(name)
        component = fields.get("component")
        if isinstance(component, str) and component:
            components.append((name if isinstance(name, str) else "", component, entry["path"]))
    return {
        "page_names": page_names,
        "pk_to_name": pk_to_name,
        "components": components,
        "permissions": permissions,
    }


def _check_permission_points(manifest: PackageManifest, facts: dict[str, Any], problems: list[Problem]) -> None:
    known = facts["page_names"] | {menu for module in manifest.modules for menu in module.menus}
    for name, fields, path in facts["permissions"]:
        if not _PERMISSION_NAME.match(name):
            problems.append(
                _code_problem(RECONCILE_CODE, f"权限点 name {name} 必须形如 <action>:<Component>", manifest, path)
            )
            continue
        suffix = name.split(":", 1)[1]
        parent = fields.get("parent")
        if parent:
            parent_name = facts["pk_to_name"].get(str(parent))
            if parent_name is None:
                problems.append(
                    _code_problem(RECONCILE_CODE, f"权限点 {name} 的父菜单 {parent} 不存在", manifest, path)
                )
            elif suffix != parent_name:
                message = f"权限点 {name} 的组件后缀 {suffix} 与父菜单 name {parent_name} 不一致"
                problems.append(_code_problem(RECONCILE_CODE, message, manifest, path))
        elif suffix not in known:
            message = f"权限点 {name} 未对应任何菜单 name / modules[].menus 声明"
            problems.append(_code_problem(RECONCILE_CODE, message, manifest, path))


def _check_menu_frontend(
    manifest: PackageManifest,
    facts: dict[str, Any],
    runtime: dict[str, tuple[Path, set[str]]],
    bundled: dict[str, set[str]],
    problems: list[Problem],
) -> None:
    declared = manifest.frontend.extensions.strip()
    has_frontend = bool(runtime or bundled)
    for name, component, path in facts["components"]:
        if not component.startswith("extensions/"):
            if declared:
                message = (
                    f"菜单 {name} 的 component {component} 未使用清单声明的扩展前缀 "
                    f"extensions/{declared}/（源码插件页面应位于对应前端扩展目录）"
                )
                problems.append(_code_problem(RECONCILE_CODE, message, manifest, path))
            continue
        parts = component.split("/")
        if len(parts) < 2 or not parts[1]:
            continue
        ext_dir = parts[1]
        if declared and ext_dir != declared:
            message = f"菜单 {name} 的 component {component} 引用的扩展 {ext_dir} 与清单 frontend.extensions={declared} 不一致"
            problems.append(_code_problem(RECONCILE_CODE, message, manifest, path))
        if not has_frontend:
            continue
        if ext_dir in runtime:
            ext_path, keys = runtime[ext_dir]
            if component not in keys:
                message = f"菜单 {name} 的 component {component} 在前端扩展 {ext_dir} 的 pages 中不存在"
                problems.append(_code_problem(RECONCILE_CODE, message, manifest, str(ext_path)))
            continue
        if ext_dir in bundled:
            remainder = parts[2:]
            relative = "/".join(remainder)
            if remainder and relative not in bundled[ext_dir] and remainder[-1] not in bundled[ext_dir]:
                message = f"菜单 {name} 的 component {component} 在扩展目录 {ext_dir} 中缺少页面文件 {relative}.*"
                problems.append(_code_problem(RECONCILE_CODE, message, manifest, path))
            continue
        message = f"菜单 {name} 的 component {component} 找不到对应的前端扩展 {ext_dir}"
        problems.append(_code_problem(RECONCILE_CODE, message, manifest, path))


def check_reconciliation(manifest: PackageManifest) -> list[Problem]:
    """四向对账：菜单种子 / 权限点 / 前端扩展 pages / 清单声明（问题码 504）。"""

    problems: list[Problem] = []
    root = Path(manifest.root)
    declared_seeds = {(root / item).resolve() for item in manifest.seeds}
    if (root / "seeds").is_dir() and (root / "seeds").resolve() not in declared_seeds:
        message = "包内存在 seeds/ 目录但清单 seeds 未声明"
        problems.append(_code_problem(RECONCILE_CODE, message, manifest, str(root / MANIFEST_FILENAME)))
    facts = _collect_menu_facts(manifest)
    _check_permission_points(manifest, facts, problems)
    runtime = _runtime_extension_info(manifest)
    bundled = _bundled_extension_dirs(manifest)
    declared = manifest.frontend.extensions.strip()
    if declared:
        for ext_id, (path, _keys) in runtime.items():
            if ext_id != declared:
                message = f"前端扩展清单 id {ext_id} 与清单 frontend.extensions={declared} 不一致"
                problems.append(_code_problem(RECONCILE_CODE, message, manifest, str(path)))
    _check_menu_frontend(manifest, facts, runtime, bundled, problems)
    menu_components = {component for _name, component, _path in facts["components"]}
    for ext_id, (path, keys) in runtime.items():
        for key in sorted(keys):
            if key not in menu_components:
                message = f"前端扩展 {ext_id} 的 pages 键 {key} 没有对应的菜单 component"
                problems.append(_code_problem(RECONCILE_CODE, message, manifest, str(path)))
    return problems
