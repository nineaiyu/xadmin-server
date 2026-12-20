#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""本地安装树完整扫描与私有快照切换.

扫描不只复核清单里声明过的文件：逐层遍历整个落位目录，任何额外文件/目录、
缺失文件、非常规文件、符号链接、逃出安装根的解析路径都记为 ``XADM-PKG-402``。
前端扩展目录按同样口径复核。首次加载前在上述扫描前另做一份私有快照，在快照上
复核通过后原子替换落位目录，再只从已复核快照对应的路径加载。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import uuid
from pathlib import Path

from common.core.package import Problem

from .plugin_runtime_integrity_trust import TrustedInstallTree
from .xadmin_cli.package_archive_files import BYTECODE_DIR_NAMES, BYTECODE_SUFFIXES

_SCAN_READ_SIZE = 65536


def _problem(package_id: str, message: str, path: Path | str = "") -> Problem:
    return Problem(code="XADM-PKG-402", message=message, package=package_id, path=str(path))


def _hash_nofollow(path: Path) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(f"非常规文件：{path}")
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, _SCAN_READ_SIZE)
            if not chunk:
                break
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(fd)


def _walk_actual(package_id: str, root: Path, base: Path, problems: list[Problem], label: str) -> dict[str, str]:
    actual: dict[str, str] = {}

    def visit(directory: Path, prefix: str) -> None:
        try:
            children = sorted(os.scandir(directory), key=lambda item: item.name)
        except OSError as exc:
            problems.append(_problem(package_id, f"{label}目录无法读取：{prefix or '.'}（{exc}）", directory))
            return
        for child in children:
            rel = f"{prefix}{child.name}"
            path = directory / child.name
            try:
                mode = child.stat(follow_symlinks=False).st_mode
            except OSError as exc:
                problems.append(_problem(package_id, f"{label}条目无法读取：{rel}（{exc}）", path))
                continue
            if stat.S_ISLNK(mode):
                problems.append(_problem(package_id, f"{label}包含符号链接：{rel}", path))
                continue
            if stat.S_ISDIR(mode) and child.name in BYTECODE_DIR_NAMES:
                continue
            if stat.S_ISREG(mode) and child.name.endswith(BYTECODE_SUFFIXES):
                continue
            try:
                resolved = path.resolve(strict=True)
            except OSError as exc:
                problems.append(_problem(package_id, f"{label}路径无法解析：{rel}（{exc}）", path))
                continue
            if not resolved.is_relative_to(base):
                problems.append(_problem(package_id, f"{label}路径逃出安装根目录：{rel}", path))
                continue
            if stat.S_ISDIR(mode):
                visit(path, f"{rel}/")
                continue
            if not stat.S_ISREG(mode):
                problems.append(_problem(package_id, f"{label}包含非常规文件：{rel}", path))
                continue
            try:
                actual[rel] = _hash_nofollow(path)
            except OSError as exc:
                problems.append(_problem(package_id, f"{label}文件无法读取：{rel}（{exc}）", path))

    visit(root, "")
    return actual


def _compare_expected(
    package_id: str, root: Path, expected: dict[str, str], actual: dict[str, str], problems: list[Problem], label: str
) -> None:
    for rel in sorted(set(expected) | set(actual)):
        target = root / rel
        if rel not in actual:
            problems.append(_problem(package_id, f"{label}文件缺失：{rel}", target))
        elif rel not in expected:
            problems.append(_problem(package_id, f"{label}存在未登记的多余文件：{rel}", target))
        elif actual[rel] != expected[rel]:
            problems.append(
                _problem(
                    package_id,
                    f"{label}文件摘要不一致：{rel}（期望 {expected[rel][:12]}，实际 {actual[rel][:12]}）",
                    target,
                )
            )


def _scan_backend(package_id: str, root: Path, tree: TrustedInstallTree, problems: list[Problem]) -> None:
    if root.is_symlink() or not root.is_dir():
        problems.append(_problem(package_id, f"插件本地目录不存在或不是普通目录：{root}", root))
        return
    try:
        base = root.resolve(strict=True)
    except OSError as exc:
        problems.append(_problem(package_id, f"插件本地目录无法解析：{root}（{exc}）", root))
        return
    actual = _walk_actual(package_id, root, base, problems, "插件")
    _compare_expected(package_id, root, tree.backend, actual, problems, "插件")


def _scan_frontend(package_id: str, tree: TrustedInstallTree, problems: list[Problem]) -> None:
    if tree.frontend_root is None:
        return
    root = tree.frontend_root
    for checked, name in ((root, "前端扩展版本目录"), (root.parent, "前端扩展 id 目录")):
        if checked.is_symlink():
            problems.append(_problem(package_id, f"{name}是符号链接：{checked}", checked))
            return
    if not root.is_dir():
        problems.append(_problem(package_id, f"前端扩展目录不存在：{root}", root))
        return
    try:
        base = root.resolve(strict=True)
    except OSError as exc:
        problems.append(_problem(package_id, f"前端扩展目录无法解析：{root}（{exc}）", root))
        return
    actual = _walk_actual(package_id, root, base, problems, "前端扩展")
    _compare_expected(package_id, root, tree.frontend, actual, problems, "前端扩展")


def scan_verified_tree(package_id: str, install_root: Path, tree: TrustedInstallTree, problems: list[Problem]) -> None:
    """复核后端落位目录与前端扩展目录；问题全部追加到 ``problems``。"""

    _scan_backend(package_id, install_root / package_id, tree, problems)
    _scan_frontend(package_id, tree, problems)


def _cleanup(path: Path) -> None:
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def promote_verified_snapshot(package_id: str, install_dir: Path, tree: TrustedInstallTree) -> list[Problem]:
    """复制到私有快照 → 在快照上复核 → 原子切换落位目录；失败返回问题且不切换."""

    problems: list[Problem] = []
    if install_dir.is_symlink() or not install_dir.is_dir():
        return [_problem(package_id, f"插件本地目录不存在或不是普通目录：{install_dir}", install_dir)]
    work_dir = install_dir.parent / ".integrity-work"
    try:
        work_dir.mkdir(mode=0o700, exist_ok=True)
        snapshot = work_dir / f"snapshot-{uuid.uuid4().hex}"
    except OSError as exc:
        return [_problem(package_id, f"创建私有完整性快照目录失败：{exc}", work_dir)]
    try:
        shutil.copytree(install_dir, snapshot, symlinks=True)
    except (OSError, shutil.Error) as exc:
        _cleanup(snapshot)
        return [_problem(package_id, f"复制插件到私有完整性快照失败：{exc}", install_dir)]
    _scan_backend(package_id, snapshot, tree, problems)
    _scan_frontend(package_id, tree, problems)
    if problems:
        _cleanup(snapshot)
        return problems
    backup = work_dir / f"previous-{uuid.uuid4().hex}"
    try:
        os.replace(install_dir, backup)
        try:
            os.replace(snapshot, install_dir)
        except OSError:
            os.replace(backup, install_dir)
            raise
    except OSError as exc:
        _cleanup(snapshot)
        return [_problem(package_id, f"原子切换已验证快照失败：{exc}", install_dir)]
    _cleanup(backup)
    try:
        work_dir.rmdir()
    except OSError:
        pass
    return []


__all__ = ["promote_verified_snapshot", "scan_verified_tree"]
