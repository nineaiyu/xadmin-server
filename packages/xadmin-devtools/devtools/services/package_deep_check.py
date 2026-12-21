#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""第三方包深度校验与归属查询（只读文件，不访问数据库）。

- 导入边界（``XADM-PKG-501``）：AST 扫描模块级 import，禁止导入宿主内部 app 与 ``common.core.*`` 内部路径
  （公共面只允许 ``xadmin.sdk`` / ``common.plugin_sdk`` / ``common.core.modules``）；函数内延迟导入默认豁免，``strict=True`` 一并拦截。
- 种子/权限点对账（``XADM-PKG-502``）：校验种子清单与菜单 JSON 结构、菜单 name 唯一性、权限点 path 非空，
  以及模块声明的菜单在种子或平台菜单中存在。
- 前端贡献与词条（``XADM-PKG-503``）：声明的前端扩展目录若在包内存在则校验含页面源码；``locales`` 下 zh/en
  成对 YAML 做键集合对称校验；后端包级 ``locales/*.json`` 的 zh/en 键集合对称校验见 ``package_locale_check``；
  前端源码 / ``frontend/`` 构建产物的导入边界扫描（禁止宿主内部路径，允许 ``@xadmin-io/sdk`` 等外部包）同用 ``503``。
- 四向对账（``XADM-PKG-504``）：菜单种子（``component`` / ``name``）↔ 权限点（``<action>:<Component>``）↔
  前端扩展 ``pages`` / 页面源码 ↔ 清单 ``frontend.extensions`` / ``seeds`` / ``modules[].menus`` 声明。
- 归属查询：按包 id / app label / 模块 id / 权限 / 路由 / 契约名反查所属包与模块（实现见 ``package_query``）。
"""

from __future__ import annotations

import ast
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from common.core.package import MANIFEST_FILENAME, PackageManifest, Problem
from common.core.plugin.host_import_boundary import ALWAYS_BLOCKED_MODULES, HOST_APP_MODULES
from devtools.services.package_host_roots import host_extension_dirs as host_extension_dirs
from devtools.services.package_host_roots import runtime_extension_ids
from devtools.services.package_locale_check import RECONCILE_CODE as RECONCILE_CODE
from devtools.services.package_locale_check import (
    check_backend_locales,
    check_frontend_boundaries,
    check_reconciliation,
)
from devtools.services.package_query import find_package_matches as find_package_matches

#: 问题码：导入边界违规 / 源码语法错误
IMPORT_BOUNDARY_CODE = "XADM-PKG-501"
#: 问题码：种子清单与权限点对账问题
SEED_CODE = "XADM-PKG-502"
#: 问题码：前端贡献与词条问题
FRONTEND_CODE = "XADM-PKG-503"

#: 禁止第三方包导入的宿主模块（与 worker 沙箱共用单一规范名单：common / server + 宿主 app）
FORBIDDEN_HOST_MODULES = frozenset(ALWAYS_BLOCKED_MODULES | HOST_APP_MODULES)
#: 宿主公开面允许的导入前缀（``common`` 内只放行这两个公开面）
ALLOWED_COMMON_CORE_PREFIXES = ("common.core.modules", "common.plugin_sdk")
#: 扫描时跳过的目录名（隐藏目录另按前缀跳过）
_SKIP_DIRS = frozenset({"tests", "migrations", "__pycache__", "node_modules", "dist", "build"})
#: 前端扩展源码后缀
_FRONTEND_CODE_SUFFIXES = frozenset({".vue", ".ts", ".tsx", ".js", ".jsx"})
#: zh/en 词条文件配对
_LOCALE_PAIRS = (
    ("zh-CN.yaml", "en.yaml"),
    ("zh-CN.yml", "en.yml"),
    ("zh.yaml", "en.yaml"),
    ("zh.yml", "en.yml"),
)


def _problem(code: str, message: str, manifest: PackageManifest, path: str = "") -> Problem:
    return Problem(code=code, message=message, package=manifest.id, path=path)


# ---------------------------------------------------------------- 导入边界


def _skip_relative(parts: tuple[str, ...]) -> bool:
    return any(part in _SKIP_DIRS or part.startswith(".") for part in parts)


def _iter_python_files(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    files: list[Path] = []
    for path in sorted(root.rglob("*.py")):
        if _skip_relative(path.relative_to(root).parts[:-1]):
            continue
        files.append(path)
    return files


def _is_forbidden_module(name: str) -> bool:
    if not name:
        return False
    if any(name == prefix or name.startswith(prefix + ".") for prefix in ALLOWED_COMMON_CORE_PREFIXES):
        return False
    root = name.split(".", 1)[0]
    return root in FORBIDDEN_HOST_MODULES


def _import_targets(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        if node.level or not node.module:
            return []
        if node.module in ("common", "common.core"):
            targets = [f"{node.module}.{alias.name}" for alias in node.names if alias.name != "*"]
            return targets or [node.module]
        return [node.module]
    return []


def _iter_module_level_imports(tree: ast.Module) -> list[ast.Import | ast.ImportFrom]:
    """收集模块级 import（含 if/try/with 块内）；函数与类内部的延迟导入不检查。"""

    stack: list[ast.AST] = list(tree.body)
    imports: list[ast.Import | ast.ImportFrom] = []
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imports.append(node)
            continue
        if isinstance(node, (ast.If, ast.Try, ast.With)):
            stack.extend(node.body)
            stack.extend(getattr(node, "orelse", []))
            stack.extend(getattr(node, "finalbody", []))
            for handler in getattr(node, "handlers", []):
                stack.extend(handler.body)
        elif hasattr(ast, "TryStar") and isinstance(node, ast.TryStar):
            stack.extend(node.body)
            stack.extend(getattr(node, "orelse", []))
            stack.extend(getattr(node, "finalbody", []))
            for handler in getattr(node, "handlers", []):
                stack.extend(handler.body)
    return imports


def _iter_all_imports(tree: ast.Module) -> list[ast.Import | ast.ImportFrom]:
    """递归收集全部 import（含函数 / 类 / 条件内的延迟导入），按源码位置排序。"""

    imports = [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
    imports.sort(key=lambda node: (getattr(node, "lineno", 0), getattr(node, "col_offset", 0)))
    return imports


def _parse_source(path: Path) -> tuple[ast.Module | None, str]:
    try:
        source = path.read_text(encoding="utf-8")
    except OSError as exc:
        return None, f"源码无法读取：{exc}"
    try:
        return ast.parse(source, filename=str(path)), ""
    except SyntaxError as exc:
        return None, f"源码语法错误：{exc.msg}（第 {exc.lineno} 行）"
    except ValueError as exc:
        return None, f"源码无法解析：{exc}"


def check_import_boundaries(manifest: PackageManifest, *, strict: bool = False) -> list[Problem]:
    """检查包源码的导入是否越过宿主公开面；``strict`` 时含函数 / 类内延迟导入。"""

    problems: list[Problem] = []
    for path in _iter_python_files(Path(manifest.root)):
        tree, error = _parse_source(path)
        if tree is None:
            problems.append(_problem(IMPORT_BOUNDARY_CODE, error, manifest, str(path)))
            continue
        module_imports = _iter_module_level_imports(tree)
        module_ids = {id(node) for node in module_imports}
        candidates = _iter_all_imports(tree) if strict else module_imports
        seen: set[tuple[int, str]] = set()
        for node in candidates:
            line = getattr(node, "lineno", 0)
            lazy = id(node) not in module_ids
            for target in _import_targets(node):
                if not _is_forbidden_module(target) or (line, target) in seen:
                    continue
                seen.add((line, target))
                where = "函数/类内延迟导入" if strict and lazy else ""
                message = f"禁止{where}导入宿主内部模块 {target}（第 {line} 行）；请改用 xadmin.sdk / common.plugin_sdk 等公开面"
                problems.append(_problem(IMPORT_BOUNDARY_CODE, message, manifest, str(path)))
    return problems


# ---------------------------------------------------------------- 种子对账


def _load_seed_json(path: Path, manifest: PackageManifest, problems: list[Problem]) -> Any | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(_problem(SEED_CODE, f"种子 JSON 无法解析：{exc}", manifest, str(path)))
        return None


def _check_seed_manifest(path: Path, manifest: PackageManifest, problems: list[Problem]) -> None:
    data = _load_seed_json(path, manifest, problems)
    if data is None:
        return
    if not isinstance(data, dict):
        problems.append(_problem(SEED_CODE, "种子清单顶层必须是 JSON 对象", manifest, str(path)))
        return
    config_keys = data.get("config_keys")
    if config_keys is not None and (
        not isinstance(config_keys, list) or any(not isinstance(item, str) or not item for item in config_keys)
    ):
        problems.append(_problem(SEED_CODE, "种子清单 config_keys 必须是字符串数组", manifest, str(path)))


def _check_menumeta(path: Path, manifest: PackageManifest, problems: list[Problem]) -> None:
    data = _load_seed_json(path, manifest, problems)
    if data is None:
        return
    if not isinstance(data, (list, dict)):
        problems.append(_problem(SEED_CODE, "menumeta.json 顶层必须是数组或对象", manifest, str(path)))
        return
    if isinstance(data, list) and any(not isinstance(item, dict) for item in data):
        problems.append(_problem(SEED_CODE, "menumeta.json 每项必须是对象", manifest, str(path)))


def _check_menu_item(index: int, item: Any, manifest: PackageManifest, path: Path, problems: list[Problem]) -> str:
    if not isinstance(item, dict) or not isinstance(item.get("fields"), dict):
        problems.append(_problem(SEED_CODE, f"menu.json 第 {index} 项缺少 fields 对象", manifest, str(path)))
        return ""
    fields = item["fields"]
    name = fields.get("name")
    if not isinstance(name, str) or not name.strip():
        problems.append(_problem(SEED_CODE, f"menu.json 第 {index} 项缺少 name", manifest, str(path)))
        return ""
    menu_type = fields.get("menu_type")
    if menu_type == 2 or "path" in fields:
        path_value = fields.get("path")
        if not isinstance(path_value, str) or not path_value.strip():
            problems.append(_problem(SEED_CODE, f"menu.json 权限点 {name} 的 path 不能为空", manifest, str(path)))
    return name


def _check_menu_seed(path: Path, manifest: PackageManifest, problems: list[Problem]) -> set[str]:
    data = _load_seed_json(path, manifest, problems)
    if data is None:
        return set()
    if not isinstance(data, list):
        problems.append(_problem(SEED_CODE, "menu.json 顶层必须是数组", manifest, str(path)))
        return set()
    names: set[str] = set()
    for index, item in enumerate(data, start=1):
        name = _check_menu_item(index, item, manifest, path, problems)
        if not name:
            continue
        if name in names:
            problems.append(_problem(SEED_CODE, f"menu.json 菜单 name 重复：{name}", manifest, str(path)))
        names.add(name)
    return names


def _seed_dirs(manifest: PackageManifest, problems: list[Problem]) -> list[Path]:
    root = Path(manifest.root)
    dirs: list[Path] = []
    seen: set[Path] = set()
    for declared in manifest.seeds:
        candidate = root / declared
        if not candidate.is_dir():
            problems.append(_problem(SEED_CODE, f"清单声明的种子目录不存在：{declared}", manifest, str(candidate)))
            continue
        resolved = candidate.resolve()
        if resolved not in seen:
            seen.add(resolved)
            dirs.append(candidate)
    default_dir = root / "seeds"
    if default_dir.is_dir() and default_dir.resolve() not in seen:
        dirs.append(default_dir)
    return dirs


def load_platform_menu_names() -> set[str]:
    """读取平台共享层 ``loadjson/menu.json`` 的菜单 name 集合（只读文件）。"""

    try:
        from django.core.exceptions import ImproperlyConfigured

        from common.settings_contract import kernel_required_setting

        project_dir = Path(str(kernel_required_setting("PROJECT_DIR")))
    except (ImportError, ImproperlyConfigured, AttributeError):
        return set()
    menu_file = project_dir / "loadjson" / "menu.json"
    try:
        data = json.loads(menu_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(data, list):
        return set()
    names: set[str] = set()
    for item in data:
        fields = item.get("fields") if isinstance(item, dict) else None
        name = fields.get("name") if isinstance(fields, dict) else None
        if isinstance(name, str) and name:
            names.add(name)
    return names


def check_seeds(manifest: PackageManifest, *, platform_menus: set[str] | None = None) -> list[Problem]:
    """校验种子清单 / 菜单 / 菜单元数据与模块菜单声明的一致性。"""

    problems: list[Problem] = []
    declared_menus: set[str] = set()
    for seed_dir in _seed_dirs(manifest, problems):
        manifest_file = seed_dir / "manifest.json"
        if manifest_file.is_file():
            _check_seed_manifest(manifest_file, manifest, problems)
        menu_file = seed_dir / "menu.json"
        if menu_file.is_file():
            declared_menus |= _check_menu_seed(menu_file, manifest, problems)
        menumeta_file = seed_dir / "menumeta.json"
        if menumeta_file.is_file():
            _check_menumeta(menumeta_file, manifest, problems)
    required = [menu for module in manifest.modules for menu in module.menus]
    if not required:
        return problems
    known = declared_menus | (load_platform_menu_names() if platform_menus is None else platform_menus)
    manifest_path = str(Path(manifest.root) / MANIFEST_FILENAME)
    for menu in dict.fromkeys(required):
        if menu not in known:
            problems.append(
                _problem(
                    SEED_CODE,
                    f"模块声明的菜单 {menu} 未在种子 menu.json 或平台 loadjson/menu.json 中找到",
                    manifest,
                    manifest_path,
                )
            )
    return problems


# ---------------------------------------------------------------- 前端贡献与词条


def _frontend_roots(manifest: PackageManifest) -> list[Path]:
    root = Path(manifest.root)
    roots = [root]
    parent = root.parent
    if parent != root and parent.is_dir() and any((parent / name).is_dir() for name in ("frontend", "src")):
        roots.append(parent)
    return roots


def _host_extension_dirs(manifest: PackageManifest) -> list[Path]:
    """宿主前端仓里 ``src/extensions/<dir>`` 已存在的扩展目录。"""

    return host_extension_dirs(manifest.frontend.extensions)


def _iter_named_dirs(roots: Sequence[Path], name: str) -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob(name)):
            if not path.is_dir() or _skip_relative(path.relative_to(root).parts[:-1]):
                continue
            resolved = path.resolve()
            if resolved not in seen:
                seen.add(resolved)
                found.append(path)
    return found


def _check_extension_code(manifest: PackageManifest, candidate: Path, problems: list[Problem]) -> None:
    extension_name = manifest.frontend.extensions.strip() or candidate.name
    code_files = [
        path
        for path in candidate.rglob("*")
        if path.is_file()
        and path.suffix in _FRONTEND_CODE_SUFFIXES
        and not _skip_relative(path.relative_to(candidate).parts[:-1])
    ]
    if not code_files:
        problems.append(
            _problem(FRONTEND_CODE, f"前端扩展目录 {extension_name} 缺少页面/组件源码", manifest, str(candidate))
        )


def _check_extensions(manifest: PackageManifest, roots: Sequence[Path], problems: list[Problem]) -> list[Path]:
    extension_name = manifest.frontend.extensions.strip()
    if not extension_name:
        return []
    found: list[Path] = []
    for extensions_root in _iter_named_dirs(roots, "extensions"):
        candidate = extensions_root / extension_name
        if not candidate.is_dir():
            continue
        found.append(candidate)
        _check_extension_code(manifest, candidate, problems)
    if manifest.frontend.mode == "bundled":
        for root in roots:
            candidate = root / "frontend"
            if (
                candidate.is_dir()
                and candidate not in found
                and not (candidate / "xadmin.extension.json").is_file()
                and not any(path.is_dir() for path in candidate.rglob("extensions"))
            ):
                found.append(candidate)
                _check_extension_code(manifest, candidate, problems)
    return found


def _flatten_keys(data: dict[str, Any], prefix: str = "") -> set[str]:
    keys: set[str] = set()
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            keys |= _flatten_keys(value, path)
        else:
            keys.add(path)
    return keys


def _load_locale_keys(path: Path, manifest: PackageManifest, problems: list[Problem]) -> set[str] | None:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        problems.append(_problem(FRONTEND_CODE, f"词条文件无法解析：{exc}", manifest, str(path)))
        return None
    if data is None:
        return set()
    if not isinstance(data, dict):
        problems.append(_problem(FRONTEND_CODE, "词条文件顶层必须是键值映射", manifest, str(path)))
        return None
    return _flatten_keys(data)


def _check_locales(manifest: PackageManifest, locales_dir: Path, problems: list[Problem]) -> None:
    for zh_name, en_name in _LOCALE_PAIRS:
        zh_file = locales_dir / zh_name
        en_file = locales_dir / en_name
        has_zh, has_en = zh_file.is_file(), en_file.is_file()
        if has_zh and has_en:
            zh_keys = _load_locale_keys(zh_file, manifest, problems)
            en_keys = _load_locale_keys(en_file, manifest, problems)
            if zh_keys is None or en_keys is None:
                return
            only_zh = sorted(zh_keys - en_keys)
            only_en = sorted(en_keys - zh_keys)
            if only_zh or only_en:
                message = f"词条键集合不对称：{zh_name} 独有 {only_zh}，{en_name} 独有 {only_en}"
                problems.append(_problem(FRONTEND_CODE, message, manifest, str(zh_file)))
            return
        if has_zh or has_en:
            missing = en_file if has_zh else zh_file
            problems.append(_problem(FRONTEND_CODE, f"词条文件缺少配对：{missing.name}", manifest, str(missing)))
            return


def check_frontend(manifest: PackageManifest) -> list[Problem]:
    """校验前端扩展源码存在性与 zh/en 词条键集合对称（含宿主前端仓扩展目录）。"""

    problems: list[Problem] = []
    roots = _frontend_roots(manifest)
    declared = manifest.frontend.extensions.strip()
    found = _check_extensions(manifest, roots, problems)
    host_dirs = _host_extension_dirs(manifest) if declared else []
    for host_dir in host_dirs:
        if host_dir not in found:
            _check_extension_code(manifest, host_dir, problems)
    locale_roots = [*roots, *host_dirs]
    for locales_dir in _iter_named_dirs(locale_roots, "locales"):
        _check_locales(manifest, locales_dir, problems)
    if declared and not found and not host_dirs and declared not in runtime_extension_ids(roots):
        manifest_path = str(Path(manifest.root) / MANIFEST_FILENAME)
        problems.append(
            Problem(
                code=FRONTEND_CODE,
                message=(
                    f"未找到前端目录：清单声明 frontend.extensions={declared}，"
                    f"包内与宿主前端仓（XADMIN_CLIENT_DIR/src/extensions/{declared}）均未找到"
                ),
                package=manifest.id,
                path=manifest_path,
                severity="warning",
            )
        )
    return problems


def check_package_deep(
    manifest: PackageManifest,
    *,
    platform_menus: set[str] | None = None,
    strict: bool = False,
) -> list[Problem]:
    """对单个包执行深度校验：导入边界 / 种子权限点 / 前端贡献与词条 / 四向对账 / 后端词条对称。"""

    problems: list[Problem] = []
    problems.extend(check_import_boundaries(manifest, strict=strict))
    problems.extend(check_seeds(manifest, platform_menus=platform_menus))
    problems.extend(check_frontend(manifest))
    problems.extend(check_frontend_boundaries(manifest))
    problems.extend(check_reconciliation(manifest))
    problems.extend(check_backend_locales(manifest))
    return problems


# 归属查询实现拆分到 ``package_query``，此处通过顶部导入保留既有引用。
