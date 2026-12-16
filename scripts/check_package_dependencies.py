#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""跨 app 服务/工具/SDK 模块级依赖边界门禁（基线只减不增）。

口径：

- 扫描面：一级 Django app（目录含 ``apps.py``）下的 ``.py`` 源码，排除
  ``migrations/``、``tests/``、``__pycache__``、``.venv``；
- 计数对象：**模块级顶层 import**——包含顶层 ``if`` / ``try`` 等控制流块内的 import，
  但跳过函数 / 类体内的惰性 import（惰性属既有逃生门）；
- 目标模块：``from <其他app>.services|utils|sdk... import ...`` 与
  ``import <其他app>.services|utils|sdk...``，目标模块键归一为
  ``<other_app>.<services|utils|sdk>``（如 ``integrations.sdk``）；
  同 app、相对 import、``<other_app>.contracts`` 以及标准库 / 三方库不计入；
- 计数规则：同一文件对同一目标模块的顶层 import 次数——``from`` 语句按语句计 1
  （不按导入名拆分），``import`` 按别名（alias）各计 1；
- 基线：``scripts/package_dependency_baseline.json`` 按 ``(file, module)`` 精确登记，
  ``count`` 为该文件对该目标模块的顶层 import 次数，``reason`` 说明保留原因。

用法::

    python scripts/check_package_dependencies.py                    # 门禁（CI 用）
    python scripts/check_package_dependencies.py --report           # 仅报告现状与差异，恒不失败
    python scripts/check_package_dependencies.py --update-baseline  # 按当前扫描重写基线（保留已有 reason）

出现基线外新 ``(file, module)`` 或计数大于基线即退出码 1；低于基线只提示不失败。
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = Path(__file__).resolve().parent / "package_dependency_baseline.json"
BASELINE_VERSION = 1
TARGET_SUBMODULES = ("services", "utils", "sdk")
DEFAULT_REASON = "迁移期存量依赖，待契约收口"
EXCLUDED_SEGMENTS = {"migrations", "tests", "__pycache__", ".venv", "node_modules"}


class BaselineError(Exception):
    """基线文件缺失 / 不可读 / 格式非法时的可读错误。"""


def discover_app_dirs(root: Path | None = None) -> dict[str, Path]:
    """按目录约定发现一级 Django 应用：app label → 应用目录。

    兼容根目录内置 app 与 ``packages/xadmin-<dist>/<app>/`` 工作区成员。
    """

    base = REPO_ROOT if root is None else Path(root)
    if not base.is_dir():
        return {}
    mapping: dict[str, Path] = {}
    for path in base.iterdir():
        if path.is_dir() and (path / "apps.py").is_file():
            mapping.setdefault(path.name, path)
    for path in sorted(base.glob("packages/*/*")):
        # 内核包（packages/xadmin-common/common）属框架层，不在业务 app 依赖门禁扫描面内
        if path.parent.name == "xadmin-common":
            continue
        if path.is_dir() and (path / "apps.py").is_file():
            mapping.setdefault(path.name, path)
    return mapping


def discover_apps(root: Path | None = None) -> set[str]:
    """按目录约定发现一级 Django 应用（含 apps.py 的仓库根目录）。"""

    return set(discover_app_dirs(root))


def _iter_top_level_imports(node: ast.AST) -> Iterator[ast.Import | ast.ImportFrom]:
    """遍历模块级顶层 import：进入顶层控制流块，跳过函数与类体（惰性 import）。"""

    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        yield node
        return
    for child in ast.iter_child_nodes(node):
        yield from _iter_top_level_imports(child)


def _target_module(module_name: str, source_app: str, apps: set[str]) -> str | None:
    """把模块路径归一为目标键 ``<other_app>.<services|utils|sdk>``；非目标返回 None。"""

    parts = module_name.split(".")
    if len(parts) < 2:
        return None
    app, submodule = parts[0], parts[1]
    if app == source_app or app not in apps or submodule not in TARGET_SUBMODULES:
        return None
    return f"{app}.{submodule}"


def extract_dependencies(source: str, source_app: str, apps: set[str]) -> dict[str, int]:
    """提取单个源码文件的跨 app 顶层依赖计数（模块键 → 次数）；语法错误返回空。"""

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    counts: dict[str, int] = {}
    for node in _iter_top_level_imports(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level or not node.module:
                continue
            target = _target_module(node.module, source_app, apps)
            if target is None:
                continue
            counts[target] = counts.get(target, 0) + 1
            continue
        for alias in node.names:
            target = _target_module(alias.name, source_app, apps)
            if target is None:
                continue
            counts[target] = counts.get(target, 0) + 1
    return counts


def scan(root: Path | None = None) -> dict[tuple[str, str], int]:
    """扫描全部一级 app，返回 {(相对路径, 目标模块): 计数}。"""

    base = REPO_ROOT if root is None else Path(root)
    dirs = discover_app_dirs(base)
    apps = set(dirs)
    result: dict[tuple[str, str], int] = {}
    for app in sorted(apps):
        app_dir = dirs[app]
        if not app_dir.is_dir():
            continue
        for path in sorted(app_dir.rglob("*.py")):
            rel_parts = path.relative_to(base).parts
            if set(rel_parts) & EXCLUDED_SEGMENTS:
                continue
            try:
                source = path.read_text(encoding="utf-8")
            except OSError:
                continue
            deps = extract_dependencies(source, app, apps)
            if not deps:
                continue
            rel = path.relative_to(base).as_posix()
            for module, count in deps.items():
                result[(rel, module)] = count
    return result


def _parse_entry(entry: Any) -> tuple[str, str, int, str]:
    if not isinstance(entry, dict):
        raise BaselineError(f"基线条目必须是对象：{entry!r}")
    file = entry.get("file")
    module = entry.get("module")
    count = entry.get("count")
    if not isinstance(file, str) or not file or not isinstance(module, str) or not module:
        raise BaselineError(f"基线条目缺少 file/module：{entry!r}")
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        raise BaselineError(f"基线条目 count 非法：{entry!r}")
    reason = entry.get("reason", "")
    return file, module, count, str(reason or "")


def load_baseline(path: Path = BASELINE_PATH) -> dict[tuple[str, str], dict[str, Any]]:
    """读取并校验基线；缺失 / 坏 JSON / 格式非法抛 BaselineError。"""

    if not path.exists():
        raise BaselineError(f"基线文件不存在：{path}")
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise BaselineError(f"基线文件不可读：{path}（{exc}）") from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BaselineError(f"基线文件不是合法 JSON：{path}（{exc}）") from exc
    if not isinstance(payload, dict) or payload.get("version") != BASELINE_VERSION:
        raise BaselineError(f"基线文件格式非法（version 必须为 {BASELINE_VERSION}）：{path}")
    entries = payload.get("entries")
    if not isinstance(entries, list):
        raise BaselineError(f"基线文件缺少 entries 列表：{path}")
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in entries:
        file, module, count, reason = _parse_entry(entry)
        key = (file, module)
        if key in index:
            raise BaselineError(f"基线条目重复：{file}: {module}")
        index[key] = {"count": count, "reason": reason}
    return index


def compare(
    current: dict[tuple[str, str], int],
    baseline: dict[tuple[str, str], dict[str, Any]],
) -> tuple[list[str], list[str]]:
    """比较现状与基线，返回 (违例描述, 低于基线提示)。"""

    violations: list[str] = []
    shrunk: list[str] = []
    for (file, module), count in sorted(current.items()):
        allowed = int((baseline.get((file, module)) or {}).get("count", 0))
        if count > allowed:
            violations.append(f"{file}: {module}（当前 {count}，基线 {allowed}）")
    for (file, module), entry in sorted(baseline.items()):
        current_count = current.get((file, module), 0)
        allowed = int(entry["count"])
        if current_count < allowed:
            shrunk.append(f"{file}: {module}（当前 {current_count}，基线 {allowed}）")
    return violations, shrunk


def build_entries(
    current: dict[tuple[str, str], int],
    previous: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """按当前扫描生成基线条目（file/module 排序；保留已有 reason，新条目给默认原因）。"""

    old_entries = previous or {}
    entries: list[dict[str, Any]] = []
    for (file, module), count in sorted(current.items()):
        old = old_entries.get((file, module)) or {}
        reason = str(old.get("reason") or "").strip() or DEFAULT_REASON
        entries.append({"file": file, "module": module, "count": int(count), "reason": reason})
    return entries


def write_baseline(path: Path, entries: list[dict[str, Any]]) -> None:
    """写出基线文件（indent=2 + 末尾换行）。"""

    payload = {"version": BASELINE_VERSION, "entries": entries}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _report(current: dict[tuple[str, str], int], baseline_path: Path) -> int:
    total = sum(current.values())
    print(f"跨 app 服务依赖现状：{len(current)} 个 (文件, 模块) 条目 / 共 {total} 次顶层 import")
    for (file, module), count in sorted(current.items()):
        print(f"{file}: {module}（当前 {count}）")
    try:
        baseline = load_baseline(baseline_path)
    except BaselineError as exc:
        print(f"[report] 基线不可用：{exc}")
        return 0
    violations, shrunk = compare(current, baseline)
    if violations:
        print("超出基线：")
        for item in violations:
            print(item)
    if shrunk:
        print("低于基线：")
        for item in shrunk:
            print(item)
    if not violations and not shrunk:
        print("与基线一致")
    return 0


def _update_baseline(current: dict[tuple[str, str], int], baseline_path: Path) -> int:
    previous: dict[tuple[str, str], dict[str, Any]] | None = {}
    if baseline_path.exists():
        try:
            previous = load_baseline(baseline_path)
        except BaselineError as exc:
            print(f"基线更新失败：{exc}")
            return 1
    entries = build_entries(current, previous)
    try:
        write_baseline(baseline_path, entries)
    except OSError as exc:
        print(f"基线写入失败：{baseline_path}（{exc}）")
        return 1
    print(f"依赖边界基线已更新：{len(entries)} 个 (文件, 模块) 条目 -> {baseline_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="跨 app 服务/工具/SDK 模块级依赖边界门禁（只减不增）")
    parser.add_argument("--report", action="store_true", help="仅报告现状与差异，恒不失败")
    parser.add_argument("--update-baseline", action="store_true", help="按当前扫描重写基线（保留已有原因）")
    parser.add_argument("--root", default=None, help="仅用于单测：覆盖仓库根（默认仓库根）")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve() if args.root else REPO_ROOT
    baseline_path = root / "scripts" / "package_dependency_baseline.json" if args.root else BASELINE_PATH
    current = scan(root)

    if args.report:
        return _report(current, baseline_path)
    if args.update_baseline:
        return _update_baseline(current, baseline_path)

    try:
        baseline = load_baseline(baseline_path)
    except BaselineError as exc:
        print(f"依赖边界基线校验失败：{exc}")
        return 1
    violations, shrunk = compare(current, baseline)
    if violations:
        print("发现超出依赖基线的跨 app 模块级 import：")
        for item in violations:
            print(item)
        print(
            "处理：改走 <app>.contracts 或函数内惰性 import；确需保留的在 "
            "scripts/package_dependency_baseline.json 登记并写明原因（基线只减不增）。"
        )
        return 1
    if shrunk:
        print(f"提示：{len(shrunk)} 个条目低于基线，可跑 --update-baseline 收缩基线：")
        for item in shrunk:
            print(item)
    print(f"[ok] 跨 app 服务依赖门禁通过（基线条目 {len(baseline)} 个 / 当前 {len(current)} 个，只减不增）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
