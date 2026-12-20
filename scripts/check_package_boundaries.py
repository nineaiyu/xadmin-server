#!/usr/bin/env python
"""包边界门禁：可摘除（optional）官方包放行前，内核侧不得在模块级依赖它（只减不增）。
``backend.assembly="optional"`` 的官方包可经 ``PACKAGE_DISABLE`` 摘除；内核代码若在模块级 import 它，
或用 ``include("<包>...")`` 挂载其 URLConf，摘除即启动崩溃。门禁是强制函数：放行前先解耦完。
- 包发现：``apps.py`` 约定（根 / ``packages/*/<app>/``，不含 xadmin-common）；optional = ``kind=="official"``
  且 ``assembly=="optional"``；模块归属 = ``modules[].id``；内核根 = ``packages/xadmin-common/common``、
  ``server``、``ops`` 与 ``assembly=="core"`` 的官方 app；
- 规则 1：内核根下 ``.py``（排除 ``migrations/``、``tests/``、``test_*.py``）出现对可摘包的模块级 import
  或 ``include("<可摘包>...")`` 即违例；函数内（惰性）只列观察项；``if TYPE_CHECKING:`` 忽略；被函数外
  ``if is_package_enabled("<包 id>"):`` 包住且守卫包一致合法（守卫只认 availability 的纯调用）；
- 规则 2：非 optional 官方包的 ``core`` 模块 ``depends`` 不得指向 optional 包模块；规则 3：optional
  官方包须有非空、合法且与 ``backend.apps`` 等长的 ``backend.appConfigs``；
- 基线 ``scripts/package_boundary_baseline.json`` 按 ``(file, module)`` 登记规则 1 豁免（写原因与去向），
  只减不增；输入不可解析退出码 2；命令行 ``python scripts/check_package_boundaries.py``。
不启用 ``from __future__ import annotations``：守护测试按路径加载且不登记 sys.modules，字符串化注解会
让 dataclass 在类创建期回查模块而失败。
"""

import argparse
import ast
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = Path(__file__).resolve().parent / "package_boundary_baseline.json"
MANIFEST_FILENAME = "xadmin.json"
OFFICIAL_KIND, DEFAULT_KIND = "official", "third-party"
ASSEMBLY_CORE, ASSEMBLY_OPTIONAL, DEFAULT_ASSEMBLY = "core", "optional", "manual"
#: 官方装配语义闭集：新增取值时须同步本门禁对「常驻 / 可摘」的分类
KNOWN_ASSEMBLIES = frozenset({"core", "xadmin-apps", "demo-seed", "manual", "optional"})
MODULE_LEVEL_CORE, DEFAULT_MODULE_LEVEL = "core", "optional"
KNOWN_MODULE_LEVELS = frozenset({"core", "standard", "optional"})
#: 内核固定代码根（框架内核 / 工程装配 / 运维脚本）；KERNEL_DIST 是不参与 app 发现的内核分发包
KERNEL_ROOTS, KERNEL_DIST = ("packages/xadmin-common/common", "server", "ops"), "xadmin-common"
EXCLUDED_SEGMENTS = frozenset({"migrations", "tests", "__pycache__", ".venv", "node_modules"})
#: 官方 AppConfig 路径形态：<app>.apps.<Class>
APP_CONFIG_PATTERN = re.compile(r"^[a-z][a-z0-9_]*\.apps\.[A-Za-z_][A-Za-z0-9_]*$")
#: 包可用性守卫函数的唯一来源（common.core.package 再导出同名函数）
GUARD_FUNCTION, TYPE_CHECKING_NAME = "is_package_enabled", "TYPE_CHECKING"
GUARD_MODULES = ("common.core.package.availability", "common.core.package")
#: 命中类别：规则 1 违例（可经基线豁免）/ 规则 2 / 规则 3 / 观察项（函数内惰性 import）/ 守卫式 import
KERNEL_IMPORT, CORE_DEPENDS, APP_CONFIGS, LAZY_IMPORT, GUARDED_IMPORT = (
    "内核 import",
    "内核依赖",
    "放行前置",
    "观察项",
    "守卫",
)
PASS_LINE = "包边界门禁通过"
#: 基线索引键：(文件, 被 import 的包 id)
type BaselineKey = tuple[str, str]


class GateInputError(Exception):
    """门禁输入不可解析（官方清单 / 内核源码），无法判定。"""


class BaselineError(Exception):
    """基线文件缺失 / 不可读 / 格式非法时的可读错误。"""


@dataclass(frozen=True)
class OfficialPackage:
    """官方包清单（只取门禁关心的字段）；``manifest`` 为仓库相对路径，``modules`` 为 (id, level, depends)。"""

    id: str
    manifest: str
    assembly: str
    apps: tuple[str, ...]
    app_configs: tuple[str, ...]
    modules: tuple[tuple[str, str, tuple[str, ...]], ...]

    @property
    def import_roots(self) -> tuple[str, ...]:
        """包内各 app 的顶层导入名（包 id 与 ``backend.apps``；摘包时一并离场）。"""
        return tuple(dict.fromkeys((self.id, *self.apps)))


@dataclass(frozen=True)
class Violation:
    """一处命中；只有规则 1 的 ``(file, package)`` 可经基线豁免。"""

    kind: str
    file: str
    package: str
    message: str
    line: int = 0


@dataclass
class ScanResult:
    """一次扫描的现状与判定依据。"""

    violations: list[Violation] = field(default_factory=list)
    lazy_imports: list[Violation] = field(default_factory=list)  # 函数内惰性 import
    guarded_imports: list[Violation] = field(default_factory=list)  # 被包可用性守卫包住
    optional_ids: tuple[str, ...] = ()
    kernel_roots: tuple[str, ...] = ()


# ---------------------------------------------------------------- 官方清单


def discover_app_dirs(root: Path) -> dict[str, Path]:
    """按 apps.py 目录约定发现一级 Django app：app label → 目录（内核包 xadmin-common 不计入）。"""
    if not root.is_dir():
        return {}
    found = [path for path in root.iterdir() if path.is_dir() and (path / "apps.py").is_file()]
    found += [
        path for path in root.glob("packages/*/*") if path.parent.name != KERNEL_DIST and (path / "apps.py").is_file()
    ]
    mapping: dict[str, Path] = {}
    for path in sorted(found):  # 同名时仓库根目录优先
        mapping.setdefault(path.name, path)
    return mapping


def _text(container: dict[str, Any], key: str, context: str, default: str) -> str:
    """取非空字符串字段（缺省回落 default）；形态非法即抛 GateInputError。"""
    value = container.get(key)
    if value is None:
        return default
    if not isinstance(value, str) or not value.strip():
        raise GateInputError(f"{context} 的 {key} 必须是非空字符串")
    return value.strip()


def _string_list(container: dict[str, Any], key: str, context: str) -> tuple[str, ...]:
    """取字符串数组字段（缺省空元组）；形态非法即抛 GateInputError。"""
    value = container.get(key)
    if value is None:
        return ()
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise GateInputError(f"{context} 的 {key} 必须是非空字符串数组")
    return tuple(item.strip() for item in value)


def _read_json_object(path: Path, error: type[Exception], what: str) -> dict[str, Any]:
    """读取 JSON 对象文件（官方清单 / 基线共用）；失败抛调用方指定的异常类型。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise error(f"{what}不可读：{path}（{exc}）") from exc
    except ValueError as exc:
        raise error(f"{what}不是合法 JSON：{path}（{exc}）") from exc
    if not isinstance(payload, dict):
        raise error(f"{what}顶层必须是 JSON 对象：{path}")
    return payload


def _parse_manifest(path: Path, rel: str) -> OfficialPackage | None:
    """解析一份 app 目录下的清单；非官方包返回 None，字段形态非法抛 GateInputError。"""
    data = _read_json_object(path, GateInputError, f"清单 {rel} ")
    if _text(data, "kind", rel, DEFAULT_KIND) != OFFICIAL_KIND:
        return None
    backend, raw_modules = data.get("backend") or {}, data.get("modules") or []
    if not isinstance(backend, dict) or not isinstance(raw_modules, list):
        raise GateInputError(f"{rel} 的 backend 必须是 JSON 对象、modules 必须是数组")
    modules = []
    for index, item in enumerate(raw_modules):
        context = f"{rel} 的 modules[{index}]"
        if not isinstance(item, dict):
            raise GateInputError(f"{context} 必须是 JSON 对象")
        level = _text(item, "level", context, DEFAULT_MODULE_LEVEL)
        if level not in KNOWN_MODULE_LEVELS:
            raise GateInputError(f"{context} 的 level {level!r} 不合法：仅支持 {sorted(KNOWN_MODULE_LEVELS)}")
        modules.append((_text(item, "id", context, ""), level, _string_list(item, "depends", context)))
    context = f"{rel} 的 backend"
    assembly = _text(backend, "assembly", context, DEFAULT_ASSEMBLY)
    if assembly not in KNOWN_ASSEMBLIES:
        raise GateInputError(f"{context}.assembly {assembly!r} 不在已知取值内：{sorted(KNOWN_ASSEMBLIES)}")
    apps, app_configs = _string_list(backend, "apps", context), _string_list(backend, "appConfigs", context)
    return OfficialPackage(_text(data, "id", rel, ""), rel, assembly, apps, app_configs, tuple(modules))


def load_official_packages(root: Path | None = None) -> tuple[OfficialPackage, ...]:
    """读取官方清单（app 目录约定 + ``kind == "official"``）；任一清单不可解析即抛 GateInputError。"""
    base = REPO_ROOT if root is None else Path(root)
    packages: list[OfficialPackage] = []
    for directory in sorted(discover_app_dirs(base).values()):
        path = directory / MANIFEST_FILENAME
        if not path.is_file():
            continue
        rel = path.relative_to(base).as_posix()
        package = _parse_manifest(path, rel)
        if package is None:
            continue
        if any(item.id == package.id for item in packages):
            raise GateInputError(f"官方包 id 重复：{package.id}（{rel}）")
        packages.append(package)
    return tuple(packages)


def kernel_roots(root: Path, packages: tuple[OfficialPackage, ...]) -> dict[str, Path]:
    """内核代码根：固定三处 + 常驻（``assembly == "core"``）官方 app 目录；返回 {仓库相对路径: 目录}。"""
    app_dirs = discover_app_dirs(root)
    roots = {rel: root / rel for rel in KERNEL_ROOTS if (root / rel).is_dir()}
    for package in packages:
        for label in package.import_roots if package.assembly == ASSEMBLY_CORE else ():
            if label in app_dirs:
                roots[app_dirs[label].relative_to(root).as_posix()] = app_dirs[label]
    return roots


# ---------------------------------------------------------------- 规则 1：内核源码的模块级 import


def _dotted_name(node: ast.AST) -> str | None:
    """Name / Attribute 纯点号链 → 点分路径（非纯链返回 None）。"""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return ".".join([node.id, *reversed(parts)]) if isinstance(node, ast.Name) else None


def _guard_bindings(tree: ast.AST) -> tuple[frozenset[str], frozenset[str]]:
    """守卫函数 / 守卫模块在本文件的绑定名（守卫只能来自包可用性读取口）。"""
    names: set[str] = set()
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in GUARD_MODULES:
            for alias in node.names:
                if alias.name == GUARD_FUNCTION:
                    names.add(alias.asname or alias.name)
                elif node.module == GUARD_MODULES[1] and alias.name == "availability":
                    modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            modules.update(
                alias.asname or alias.name.split(".", 1)[0] for alias in node.names if alias.name in GUARD_MODULES
            )
    return frozenset(names), frozenset(modules)


def _guard_package(test: ast.AST, guard_names: frozenset[str], guard_modules: frozenset[str]) -> str | None:
    """测试表达式若是 ``is_package_enabled("<包 id>")`` 纯调用，返回该包 id。

    只认纯调用（``not`` / 布尔组合 / 非字符串常量参数都不算守卫），且调用名必须由守卫来源模块的
    import 绑定（同名局部函数不算）。
    """
    if not isinstance(test, ast.Call) or test.keywords or len(test.args) != 1:
        return None
    func = test.func
    if isinstance(func, ast.Name):
        if func.id not in guard_names:
            return None
    elif isinstance(func, ast.Attribute) and func.attr == GUARD_FUNCTION:
        owner = _dotted_name(func.value)
        if owner not in guard_modules and owner not in GUARD_MODULES:
            return None
    else:
        return None
    argument = test.args[0]
    return argument.value.strip() if isinstance(argument, ast.Constant) and isinstance(argument.value, str) else None


def _imported_roots(node: ast.Import | ast.ImportFrom) -> list[tuple[str, str]]:
    """import 语句 → [(顶层包名, 语句摘要)]；相对 import 不跨包，返回空。"""
    if isinstance(node, ast.ImportFrom):
        module = node.module or ""
        return [(module.split(".", 1)[0], f"from {module} import …")] if module and not node.level else []
    return [(alias.name.split(".", 1)[0], f"import {alias.name}") for alias in node.names]


def _include_root(node: ast.Call) -> str | None:
    """``include("<模块>")`` 字符串挂载的顶层包名；其余调用返回 None。"""
    func, first = node.func, node.args[0] if node.args else None
    named = (isinstance(func, ast.Name) and func.id == "include") or getattr(func, "attr", "") == "include"
    if named and isinstance(first, ast.Constant) and isinstance(first.value, str) and first.value.strip():
        return first.value.strip().split(".", 1)[0]
    return None


def scan_imports(
    file: str, source: str, optional_roots: dict[str, str]
) -> tuple[list[Violation], list[Violation], list[Violation]]:
    """判定一个源码文件对可摘包的 import，返回 (违例, 观察项, 守卫式 import)。

    遍历时维护三类上下文：函数体内（惰性，只观察）、``if TYPE_CHECKING:`` 块内（运行期不执行，忽略）、
    函数外 ``if is_package_enabled("<包 id>")`` 的生效守卫集合（守卫包 id 一致即豁免）。
    """
    tree = ast.parse(source)
    guard_names, guard_modules = _guard_bindings(tree)
    hits: dict[str, list[Violation]] = {KERNEL_IMPORT: [], LAZY_IMPORT: [], GUARDED_IMPORT: []}

    def visit(node: ast.AST, in_function: bool, in_type_checking: bool, guards: frozenset[str]) -> None:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for root, statement in () if in_type_checking else _imported_roots(node):  # TYPE_CHECKING 块不执行
                package = optional_roots.get(root)
                if package is not None:
                    kind = LAZY_IMPORT if in_function else GUARDED_IMPORT if package in guards else KERNEL_IMPORT
                    hits[kind].append(Violation(kind, file, package, statement, node.lineno))
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for statement in node.body:  # 函数体才是惰性范围（装饰器 / 默认值是表达式，不含 import 语句）
                visit(statement, True, in_type_checking, guards)
            return
        if isinstance(node, ast.If):
            visit(node.test, in_function, in_type_checking, guards)
            test = node.test
            # ``if TYPE_CHECKING:``（含 typing.TYPE_CHECKING）：运行期不执行的类型分支
            type_checking = in_type_checking or getattr(test, "id", getattr(test, "attr", None)) == TYPE_CHECKING_NAME
            # 守卫只对 if 体生效（else 分支 = 包已摘除，不豁免）；函数内不追踪守卫
            guard = _guard_package(test, guard_names, guard_modules)
            body_guards = guards | {guard} if guard is not None and not in_function else guards
            for statement in node.body:
                visit(statement, in_function, type_checking, body_guards)
            for statement in node.orelse:
                visit(statement, in_function, in_type_checking, guards)
            return
        if isinstance(node, ast.Call) and not in_type_checking:
            root = _include_root(node)  # include("<可摘包>") 字符串挂载：摘除即 URLConf 加载失败
            package = optional_roots.get(root or "")
            if package is not None:
                kind = LAZY_IMPORT if in_function else GUARDED_IMPORT if package in guards else KERNEL_IMPORT
                hits[kind].append(Violation(kind, file, package, f'include("{root}…")', node.lineno))
        for child in ast.iter_child_nodes(node):
            visit(child, in_function, in_type_checking, guards)

    for statement in tree.body:
        visit(statement, False, False, frozenset())
    return hits[KERNEL_IMPORT], hits[LAZY_IMPORT], hits[GUARDED_IMPORT]


def _core_module_dependencies(packages: tuple[OfficialPackage, ...], optional_ids: frozenset[str]) -> list[Violation]:
    """规则 2：非 optional 官方包的 core 模块不得 ``depends`` 可摘包拥有的模块。"""
    owners: dict[str, set[str]] = {}
    for package in packages:
        for module_id, _level, _depends in package.modules:
            owners.setdefault(module_id, set()).add(package.id)
    violations: list[Violation] = []
    for package in packages:
        if package.assembly == ASSEMBLY_OPTIONAL:
            continue
        for module_id, level, depends in package.modules:
            for dep in depends if level == MODULE_LEVEL_CORE else ():
                removable = sorted(owners.get(dep, set()) & optional_ids)
                if removable:
                    message = f"core 模块 {module_id} 依赖可摘包模块 {dep}（属 {'、'.join(removable)}）"
                    violations.append(Violation(CORE_DEPENDS, package.manifest, removable[0], message))
    return violations


def _optional_app_configs(optional: list[OfficialPackage]) -> list[Violation]:
    """规则 3：optional 官方包必须有非空、形态合法且与 ``backend.apps`` 数量一致的 appConfigs。"""
    violations: list[Violation] = []
    for package in optional:
        configs, apps = package.app_configs, package.apps
        invalid = [item for item in configs if not APP_CONFIG_PATTERN.match(item)]
        problems = [
            *(["backend.appConfigs 为空"] if not configs else []),
            *(f"backend.appConfigs 含非法项 {item!r}（须形如 <app>.apps.<Class>）" for item in invalid),
            *(["backend.appConfigs 数量与 backend.apps 不一致"] if len(configs) != len(apps) else []),
        ]
        for problem in problems:
            violations.append(
                Violation(APP_CONFIGS, package.manifest, package.id, f"optional 包 {package.id} {problem}")
            )
    return violations


def scan(root: Path | None = None) -> ScanResult:
    """扫描仓库：违例 = 内核 import（规则 1）+ 内核依赖（规则 2）+ 放行前置（规则 3）。"""
    base = REPO_ROOT if root is None else Path(root)
    packages = load_official_packages(base)
    optional = [package for package in packages if package.assembly == ASSEMBLY_OPTIONAL]
    optional_ids = frozenset(package.id for package in optional)
    roots = kernel_roots(base, packages)
    result = ScanResult(optional_ids=tuple(sorted(optional_ids)), kernel_roots=tuple(sorted(roots)))
    # 规则 1：没有可摘包时无从违例，跳过源码扫描
    if optional_ids:
        optional_roots = {label: package.id for package in optional for label in package.import_roots}
        for directory in sorted(roots.values()):
            for path in sorted(directory.rglob("*.py")):
                rel = path.relative_to(base)
                if set(rel.parts) & EXCLUDED_SEGMENTS or rel.name.startswith("test_"):  # 排除项见模块 docstring
                    continue
                try:
                    violations, lazy, guarded = scan_imports(
                        rel.as_posix(), path.read_text(encoding="utf-8"), optional_roots
                    )
                except (OSError, SyntaxError) as exc:
                    raise GateInputError(f"内核源码不可解析：{rel.as_posix()}（{exc}）") from exc
                result.violations.extend(violations)
                result.lazy_imports.extend(lazy)
                result.guarded_imports.extend(guarded)
    result.violations.extend(_core_module_dependencies(packages, optional_ids))
    result.violations.extend(_optional_app_configs(optional))
    return result


# ---------------------------------------------------------------- 基线、报告与入口


def load_baseline(path: Path) -> dict[BaselineKey, str]:
    """读取并校验基线：{(文件, 被 import 的包 id): 保留原因}；缺失 / 坏 JSON / 格式非法抛 BaselineError。"""
    if not path.exists():
        raise BaselineError(f"基线文件不存在：{path}")
    entries = _read_json_object(path, BaselineError, "基线文件").get("entries")
    if not isinstance(entries, list):
        raise BaselineError(f"基线文件缺少 entries 列表：{path}")
    index: dict[BaselineKey, str] = {}
    for entry in entries:
        if not isinstance(entry, dict) or [type(entry.get(key)) for key in ("file", "module")] != [str, str]:
            raise BaselineError(f"基线条目须含非空字符串 file / module：{entry!r}")
        file, module, reason = entry["file"], entry["module"], entry.get("reason", "")
        if not (file and module) or not isinstance(reason, str):
            raise BaselineError(f"基线条目须含非空 file / module 与字符串 reason：{entry!r}")
        key = (file, module)
        if key in index:
            raise BaselineError(f"基线条目重复：{file}: {module}")
        index[key] = reason
    return index


def compare(violations: list[Violation], baseline: dict[BaselineKey, str]) -> tuple[list[Violation], list[BaselineKey]]:
    """比较现状与基线，返回 (未登记违例, 已消失的基线条目)；基线只豁免规则 1 的 ``(file, 包 id)``。"""
    current = {(item.file, item.package) for item in violations if item.kind == KERNEL_IMPORT}
    unregistered = [
        item for item in violations if item.kind != KERNEL_IMPORT or (item.file, item.package) not in baseline
    ]
    return unregistered, sorted(set(baseline) - current)


def _grouped(hits: list[Violation]) -> list[str]:
    """观察项 / 守卫项按 (文件, 包) 聚合：同一文件同一包的多处行号合并为一行。"""
    grouped: dict[BaselineKey, list[int]] = {}
    for hit in hits:
        grouped.setdefault((hit.file, hit.package), []).append(hit.line)
    return [f"  {file}:{','.join(map(str, lines))}  {package}" for (file, package), lines in sorted(grouped.items())]


def _print_report(result: ScanResult, violations: list[Violation], shrunk: list[BaselineKey], notes: list[str]) -> None:
    """打印现状、违例、守卫式 import、观察项、基线差异与末行结论。"""
    kernel_imports = sum(item.kind == KERNEL_IMPORT for item in result.violations)
    print(
        f"包边界现状：optional 官方包 {len(result.optional_ids)} 个（{', '.join(result.optional_ids) or '无'}）；"
        f"内核代码根 {len(result.kernel_roots)} 个；模块级 import 可摘包 {kernel_imports} 处 / "
        f"守卫式 import {len(result.guarded_imports)} 处 / 函数内惰性 import {len(result.lazy_imports)} 处"
    )
    if violations:
        print(f"发现 {len(violations)} 处包边界违例：")
        for item in violations:
            location = f"{item.file}:{item.line}" if item.line else item.file
            print(f"  [{item.kind}] {location}  {item.message}")
        print(
            '处理：改为函数内惰性 import，或用 `if is_package_enabled("<包 id>"):` 守卫包住；确需保留的在 scripts/package_boundary_baseline.json 登记并写明原因（基线只减不增）。'
        )
    for title, hits in (
        ("守卫式模块级 import（已由包可用性守卫短路，合法例外）", result.guarded_imports),
        ("观察项（内核代码函数内惰性 import 可摘包，不阻断，建议定期收口）", result.lazy_imports),
    ):
        if hits:
            print(f"{title}：")
            print("\n".join(_grouped(hits)))
    if shrunk:
        print(f"提示：{len(shrunk)} 个基线条目已消失，请从 scripts/package_boundary_baseline.json 删除：")
        print("\n".join(f"  {file}: {module}" for file, module in shrunk))
    for note in notes:
        print(note)
    print(f"包边界门禁失败：{len(violations)} 处违例" if violations else PASS_LINE)


def main(argv: list[str] | None = None) -> int:
    """门禁入口：0 通过；1 未登记违例或基线不可用；2 清单或内核源码不可解析。"""
    parser = argparse.ArgumentParser(description="包边界门禁：可摘除官方包放行前，内核侧不得在模块级依赖它（只减不增）")
    parser.add_argument("--report", action="store_true", help="仅报告现状与差异，恒不失败")
    parser.add_argument("--root", default=None, help="仅用于单测：覆盖仓库根（默认仓库根）")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve() if args.root else REPO_ROOT
    baseline_path = root / "scripts" / BASELINE_PATH.name if args.root else BASELINE_PATH
    try:
        result = scan(root)
    except (GateInputError, OSError) as exc:
        print(f"包边界门禁无法判定：{exc}")
        print("包边界门禁失败：官方清单或内核源码不可解析")
        return 2
    notes: list[str] = []
    try:
        baseline = load_baseline(baseline_path)
    except BaselineError as exc:
        if not args.report:
            print(f"包边界基线校验失败：{exc}")
            print("包边界门禁失败：基线不可用")
            return 1
        baseline, notes = {}, [f"[report] 基线不可用：{exc}"]
    if args.report:
        notes.append("[report] 仅报告，不改变退出码")
    violations, shrunk = compare(result.violations, baseline)
    _print_report(result, violations, shrunk, notes)
    return 0 if args.report or not violations else 1


if __name__ == "__main__":
    sys.exit(main())
