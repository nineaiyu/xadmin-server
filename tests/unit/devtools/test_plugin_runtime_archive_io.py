# -*- coding: utf-8 -*-
"""运行时插件归档读取辅助测试：有界读取 / 成员筛选 / 与 verify_archive 一致."""

from __future__ import annotations

import zipfile
from pathlib import Path

from devtools.services.plugin_runtime_archive_io import read_archive_members
from tests.unit.devtools._plugin_runtime_helpers import (  # noqa: F401 自动清理插件进程级单例
    build_plugin_archive,
    clean_runtime_globals,
    plugin_source,
    write_plugin,
)


def _zip_entries(path: Path, entries: list[tuple[str, bytes]]) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return path


def test_read_archive_members_returns_only_selected_members(tmp_path):
    staging = write_plugin(tmp_path / "staging", "acme_io", version="0.1.0", source=plugin_source("v1"))
    archive = build_plugin_archive(staging, tmp_path / "archives" / "acme_io.xadminpkg")

    members, problem = read_archive_members(archive)

    assert problem is None and members is not None
    assert "manifest.json" in members
    assert "checksums.txt" in members
    assert "files/plugin.py" in members
    assert "files/xadmin.json" in members
    assert "sbom.json" not in members
    assert all(
        name in {"manifest.json", "checksums.txt"} or name.startswith(("files/", "frontend/")) for name in members
    )


def test_read_archive_members_reports_bad_zip_with_compatible_problem(tmp_path):
    archive = tmp_path / "bad.xadminpkg"
    archive.write_bytes(b"not a zip archive")

    members, problem = read_archive_members(archive)

    assert members is None and problem is not None
    assert problem.code == "XADM-PKG-401"
    assert problem.message.startswith("读取归档失败")
    assert problem.path == str(archive)


def test_read_archive_members_requires_manifest(tmp_path):
    archive = _zip_entries(tmp_path / "no-manifest.xadminpkg", [("checksums.txt", b"")])

    members, problem = read_archive_members(archive)

    assert members is None and problem is not None
    assert problem.code == "XADM-PKG-401"
    assert problem.message == "归档缺少 manifest.json"


def test_read_archive_members_rejects_unsafe_folder_and_duplicate_entries(tmp_path):
    unsafe = _zip_entries(
        tmp_path / "unsafe.xadminpkg",
        [("manifest.json", b"{}"), ("../evil.py", b"x")],
    )
    members, problem = read_archive_members(unsafe)
    assert members is None and problem is not None
    assert problem.code == "XADM-PKG-401"
    assert "非法条目" in problem.message

    folder = _zip_entries(
        tmp_path / "folder.xadminpkg",
        [("manifest.json", b"{}"), ("files/", b"")],
    )
    members, problem = read_archive_members(folder)
    assert members is None and problem is not None
    assert problem.code == "XADM-PKG-401"
    assert "非法条目" in problem.message

    duplicate = _zip_entries(
        tmp_path / "duplicate.xadminpkg",
        [("manifest.json", b"{}"), ("files/plugin.py", b"a"), ("files/plugin.py", b"b")],
    )
    members, problem = read_archive_members(duplicate)
    assert members is None and problem is not None
    assert problem.code == "XADM-PKG-401"
    assert "重复条目" in problem.message


def test_archive_install_file_lock_serializes_and_releases_on_error(tmp_path):
    import threading
    import time

    import pytest

    from devtools.services.plugin_runtime_lease import ControlPlaneBusyError, archive_install_file_lock

    root = tmp_path / "runtime"
    ready = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with archive_install_file_lock(root, "acme", timeout=2.0):
            ready.set()
            release.wait(2.0)

    thread = threading.Thread(target=holder)
    thread.start()
    try:
        assert ready.wait(2.0)
        with pytest.raises(ControlPlaneBusyError):
            with archive_install_file_lock(root, "acme", timeout=0.1):
                pass
    finally:
        release.set()
        thread.join(2.0)

    with archive_install_file_lock(root, "acme", timeout=1.0):
        pass
    time.sleep(0.01)
    with pytest.raises(RuntimeError, match="boom"):
        with archive_install_file_lock(root, "acme", timeout=1.0):
            raise RuntimeError("boom")
    with archive_install_file_lock(root, "acme", timeout=1.0):
        pass
    lock_file = root / ".control-plane" / "install-acme.lock"
    assert lock_file.is_file()
