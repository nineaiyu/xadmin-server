#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""官方包镜像硬剥离：按 ``PACKAGE_DISABLE`` 或 ``xadmin.lock`` 移除被摘包源码。

运行期 ``PACKAGE_DISABLE`` 只是「不装配」——被摘包代码仍在镜像盘上，模块仍可 import。
本脚本在镜像构建期（或离线分发准备期）把被摘包的 app 源码从磁盘剥离，只保留
``xadmin.json`` 清单（模块注册表仍需读取被摘包模块声明以隐藏遗留菜单与权限点）。

用法::

    python scripts/strip_disabled_packages.py --root . --disable open_platform,integrations
    python scripts/strip_disabled_packages.py --root . --lock xadmin.lock
    python scripts/strip_disabled_packages.py --root . --disable open_platform --dry-run --json

安全口径：
- 仅接受官方清单（id 命中官方白名单且与目录名一致、``kind=official``）；
- 仅 ``backend.assembly=optional`` 的包可摘除；
- 与运行期同口径校验 ``requires``：核心段（core + 未摘 optional）包的 requires 不得命中
  被摘包；
- 每个被摘包只保留 ``xadmin.json``，其余文件与子目录全部删除；同工作区成员若全部 app
  被摘除，同时移除成员 ``pyproject.toml``；
- 默认 dry-run 不写盘；``--apply`` 才真正删除（Dockerfile 构建期显式传 ``--apply``）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MANIFEST_FILENAME = "xadmin.json"
OFFICIAL_KIND = "official"
ASSEMBLY_CORE = "core"
ASSEMBLY_OPTIONAL = "optional"
CORE_SEGMENT_ASSEMBLIES = (ASSEMBLY_CORE, ASSEMBLY_OPTIONAL)
REQUIRES_ID_PATTERN = re.compile(r"^([a-z][a-z0-9_-]*)")
_SPLIT_PATTERN = re.compile(r"[,\s]+")

#: 官方包 id 白名单：与 common/core/package/assembly.py::OFFICIAL_PACKAGE_IDS 同源
#: （由 tests/unit/scripts/test_strip_disabled_packages.py 双向守护）。
OFFICIAL_PACKAGE_IDS: frozenset[str] = frozenset(
    {
        "ai",
        "approval",
        "audit",
        "captcha",
        "datamask",
        "dataset",
        "demo",
        "demo_seed",
        "devtools",
        "file",
        "identity",
        "integrations",
        "ldap",
        "message",
        "mfa",
        "notifications",
        "open_platform",
        "ops_monitor",
        "plugin_market",
        "settings",
        "system",
        "task",
    }
)


class StripError(Exception):
    """输入清单 / 摘包名单非法，无法安全执行剥离。"""


@dataclass
class PackageEntry:
    """官方包清单在磁盘上的位置与解析后的关键字段。"""

    package_id: str
    manifest_path: Path
    assembly: str
    requires: tuple[str, ...]
    apps: tuple[str, ...]

    @property
    def app_dir(self) -> Path:
        return self.manifest_path.parent


@dataclass
class StripReport:
    """一次剥离/演练的结果（CLI JSON 输出与测试断言共用）。"""

    disabled: list[str] = field(default_factory=list)
    applied: bool = False
    packages: list[dict[str, Any]] = field(default_factory=list)
    removed_files: int = 0
    removed_dirs: int = 0


def normalize_disable(value: Any) -> tuple[str, ...]:
    """``--disable`` 输入归一：逗号/空白分隔、去空、去重保序。"""

    if value is None:
        return ()
    items = value if isinstance(value, (list, tuple, set, frozenset)) else [value]
    parts: list[str] = []
    for item in items:
        if item is None:
            continue
        parts.extend(_SPLIT_PATTERN.split(str(item)))
    return tuple(dict.fromkeys(part for part in parts if part))


def _official_manifest_paths(root: Path) -> list[Path]:
    """扫描官方包清单：根目录 app 与 packages/*/* 工作区成员（目录名命中白名单）。"""

    found: set[Path] = set()
    for pattern in (f"*/{MANIFEST_FILENAME}", f"packages/*/*/{MANIFEST_FILENAME}"):
        for path in root.glob(pattern):
            if path.is_file() and path.parent.name in OFFICIAL_PACKAGE_IDS:
                found.add(path)
    return sorted(found)


def load_official_packages(root: Path) -> dict[str, PackageEntry]:
    """读取并校验官方清单；清单损坏 / id 与目录不符 / 重复即 ``StripError``。"""

    entries: dict[str, PackageEntry] = {}
    for manifest_path in _official_manifest_paths(root):
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StripError(f"无法解析官方清单 {manifest_path}：{exc}") from exc
        if not isinstance(payload, dict):
            raise StripError(f"官方清单顶层必须是 JSON 对象：{manifest_path}")
        package_id = str(payload.get("id") or "").strip()
        if payload.get("kind") != OFFICIAL_KIND:
            continue
        if package_id != manifest_path.parent.name:
            raise StripError(f"官方清单 id 与目录名不一致：{manifest_path}（id={package_id!r}）")
        if package_id in entries:
            raise StripError(f"官方包 id 重复：{package_id}（{entries[package_id].manifest_path} 与 {manifest_path}）")
        backend = payload.get("backend") or {}
        entries[package_id] = PackageEntry(
            package_id=package_id,
            manifest_path=manifest_path,
            assembly=str(backend.get("assembly") or ""),
            requires=tuple(str(item) for item in (payload.get("requires") or [])),
            apps=tuple(str(item) for item in (backend.get("apps") or [])),
        )
    return entries


def load_lock_disable(lock_path: Path) -> tuple[str, ...]:
    """读取 ``xadmin.lock`` 的 ``packageDisable`` 字段（缺省空）。"""

    try:
        payload = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StripError(f"无法读取锁文件 {lock_path}：{exc}") from exc
    if not isinstance(payload, dict):
        raise StripError(f"锁文件顶层必须是 JSON 对象：{lock_path}")
    raw = payload.get("packageDisable", [])
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise StripError(f"锁文件 packageDisable 必须是字符串数组：{lock_path}")
    return normalize_disable(raw)


def validate_disable(disable: tuple[str, ...], entries: dict[str, PackageEntry]) -> None:
    """与运行期同口径校验摘包名单：未知包 / 非 optional / 核心段 requires 冲突。"""

    if not disable:
        return
    detachable = sorted(pkg for pkg, entry in entries.items() if entry.assembly == ASSEMBLY_OPTIONAL)
    unknown = [pkg for pkg in disable if pkg not in entries]
    if unknown:
        raise StripError(
            f"PACKAGE_DISABLE 含未知官方包：{'、'.join(unknown)}；可摘除的包：{'、'.join(detachable) or '无'}"
        )
    locked = [
        f"{pkg}（assembly={entries[pkg].assembly}）" for pkg in disable if entries[pkg].assembly != ASSEMBLY_OPTIONAL
    ]
    if locked:
        raise StripError(
            f"PACKAGE_DISABLE 不可摘除包 {'、'.join(locked)}；仅 backend.assembly=optional 的官方包可摘除，"
            f"可摘除的包：{'、'.join(detachable) or '无'}"
        )
    disabled = frozenset(disable)
    conflicts: list[str] = []
    for package_id, entry in sorted(entries.items()):
        if package_id in disabled or entry.assembly not in CORE_SEGMENT_ASSEMBLIES:
            continue
        for raw in entry.requires:
            matched = REQUIRES_ID_PATTERN.match(raw.strip())
            if matched and matched.group(1) in disabled:
                conflicts.append(f"{package_id}→{matched.group(1)}")
    if conflicts:
        raise StripError(f"PACKAGE_DISABLE 与已装配包 requires 冲突：{'；'.join(sorted(conflicts))}")


def _remove_path(path: Path) -> tuple[int, int]:
    """删除单个文件或目录树，返回 (删除文件数, 删除目录数)。"""

    if path.is_symlink() or path.is_file():
        path.unlink()
        return 1, 0
    files = 0
    dirs = 0
    for child in sorted(path.rglob("*"), reverse=True):
        if child.is_dir() and not child.is_symlink():
            child.rmdir()
            dirs += 1
        else:
            child.unlink()
            files += 1
    path.rmdir()
    dirs += 1
    return files, dirs


def _strip_one(entry: PackageEntry, *, apply: bool) -> tuple[list[dict[str, Any]], int, int]:
    """剥离单个 app 目录（保留 xadmin.json），返回 (文件明细, 删除文件数, 删除目录数)。"""

    app_dir = entry.app_dir
    kept = app_dir / MANIFEST_FILENAME
    if not kept.is_file():
        raise StripError(f"被摘包缺少清单：{kept}")
    removed: list[dict[str, Any]] = []
    files = 0
    dirs = 0
    for child in sorted(app_dir.iterdir()):
        if child == kept:
            continue
        rel = child.relative_to(app_dir).as_posix()
        if child.is_dir() and not child.is_symlink():
            count_files = sum(1 for item in child.rglob("*") if not item.is_dir())
            count_dirs = sum(1 for item in child.rglob("*") if item.is_dir()) + 1
            removed.append({"path": rel, "type": "dir", "files": count_files})
            if apply:
                files += count_files
                dirs += count_dirs
                shutil.rmtree(child)
            continue
        removed.append({"path": rel, "type": "file", "files": 1})
        if apply:
            child.unlink()
            files += 1
    return removed, files, dirs


def _strip_member_pyproject(
    entry: PackageEntry,
    entries: dict[str, PackageEntry],
    disabled: frozenset[str],
    root: Path,
    *,
    apply: bool,
) -> dict[str, Any] | None:
    """工作区成员的全部 app 都被摘除时移除成员 pyproject.toml。"""

    member_dir = entry.app_dir.parent
    if member_dir.parent.name != "packages":
        return None
    member_entries = [item for item in entries.values() if item.app_dir.parent == member_dir]
    if not member_entries or any(item.package_id not in disabled for item in member_entries):
        return None
    pyproject = member_dir / "pyproject.toml"
    if not pyproject.is_file():
        return None
    if apply:
        pyproject.unlink()
    return {"path": pyproject.relative_to(root).as_posix(), "type": "file", "files": 1}


def strip_packages(
    root: Path,
    disable: tuple[str, ...],
    entries: dict[str, PackageEntry],
    *,
    apply: bool,
) -> StripReport:
    """执行剥离（或 dry-run），返回报告。"""

    report = StripReport(disabled=list(disable), applied=apply)
    if not disable:
        return report
    validate_disable(disable, entries)
    disabled = frozenset(disable)
    for package_id in disable:
        entry = entries[package_id]
        removed, files, dirs = _strip_one(entry, apply=apply)
        report.packages.append(
            {
                "id": package_id,
                "app_dir": entry.app_dir.relative_to(root).as_posix(),
                "kept_manifest": True,
                "removed": removed,
            }
        )
        report.removed_files += files
        report.removed_dirs += dirs
        pyproject_entry = _strip_member_pyproject(entry, entries, disabled, root, apply=apply)
        if pyproject_entry is not None:
            report.packages[-1]["removed"].append(pyproject_entry)
            if apply:
                report.removed_files += 1
    return report


def resolve_profile_disable(root: Path, profile: str) -> tuple[str, ...]:
    """按服务端 ``PACKAGE_PROFILE`` 单一事实源解析 profile（需要 Django 环境）。"""

    common_dir = root / "packages" / "xadmin-common"
    if common_dir.is_dir() and str(common_dir) not in sys.path:
        sys.path.insert(0, str(common_dir))
    try:
        from common.core.package.profiles import resolve_package_profile
    except Exception as exc:  # noqa: BLE001 无 Django / 包缺失时给出明确错误
        raise StripError(f"无法解析 PACKAGE_PROFILE={profile!r}：{exc}") from exc
    return resolve_package_profile(profile)


def resolve_disable(root: Path, options: argparse.Namespace) -> tuple[str, ...]:
    """合并 ``--disable`` / ``--profile`` / ``--lock`` 的摘包名单（保序去重）。"""

    disable = normalize_disable(options.disable)
    if options.profile:
        profile_disable = resolve_profile_disable(root, str(options.profile))
        disable = tuple(dict.fromkeys((*profile_disable, *disable)))
    if options.lock:
        lock_disable = load_lock_disable(Path(options.lock))
        disable = tuple(dict.fromkeys((*disable, *lock_disable)))
    return disable


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="按 PACKAGE_DISABLE / PACKAGE_PROFILE / xadmin.lock 剥离官方包源码（保留清单）"
    )
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent.parent), help="仓库/镜像内源码根目录")
    parser.add_argument(
        "--disable",
        default=os.environ.get("PACKAGE_DISABLE", ""),
        help="要摘除的官方包 id（逗号/空白分隔，可重复传；缺省读环境变量 PACKAGE_DISABLE）",
    )
    parser.add_argument(
        "--profile",
        default=os.environ.get("PACKAGE_PROFILE", ""),
        help="包级 profile 快捷档（full/standard/minimal；缺省读环境变量 PACKAGE_PROFILE）",
    )
    parser.add_argument(
        "--lock",
        default=os.environ.get("PACKAGE_LOCK") or None,
        help="从 xadmin.lock 读取 packageDisable 名单（缺省读环境变量 PACKAGE_LOCK）",
    )
    parser.add_argument("--apply", action="store_true", help="真正删除文件（缺省 dry-run 只打印计划）")
    parser.add_argument("--json", action="store_true", dest="json_output", help="输出 JSON 报告")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    options = parser.parse_args(argv)
    root = Path(options.root).resolve()
    if not root.is_dir():
        print(f"ERROR: 根目录不存在：{root}", file=sys.stderr)
        return 2
    try:
        entries = load_official_packages(root)
        disable = resolve_disable(root, options)
        report = strip_packages(root, disable, entries, apply=bool(options.apply))
    except StripError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if options.json_output:
        print(json.dumps(report.__dict__, ensure_ascii=False, indent=2, sort_keys=True))
    elif not disable:
        print("未指定要摘除的官方包（PACKAGE_DISABLE 为空），无需剥离。")
    else:
        mode = "已剥离" if options.apply else "dry-run"
        print(f"[{mode}] 官方包 {len(disable)} 个：{', '.join(disable)}")
        for item in report.packages:
            print(f"  - {item['id']}：{item['app_dir']}（保留 xadmin.json，删除 {len(item['removed'])} 项）")
        if options.apply:
            print(f"共删除 {report.removed_files} 个文件 / {report.removed_dirs} 个目录。")
        else:
            print("未写盘；加 --apply 执行实际剥离。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
