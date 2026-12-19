# -*- coding: utf-8 -*-
"""归档信任解析的流式读取测试：仅保留小元数据 / 限额 / 坏档与重复成员."""

from __future__ import annotations

import hashlib
import io
import zipfile

from devtools.services import plugin_runtime_integrity_trust as trust


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def test_scan_archive_streams_members_and_keeps_only_metadata():
    big = b"x" * 200_000
    content = _zip_bytes(
        {
            "manifest.json": b'{"id": "acme", "version": "0.1.0"}',
            "checksums.txt": b"deadbeef  files/plugin.py\n",
            "sbom.json": b"{}",
            "files/plugin.py": big,
            "frontend/xadmin.extension.json": b'{"id": "acme-ext"}',
            "frontend/assets/entry.js": b"y" * 1024,
            "signature.ed25519": b"signature-bytes",
        }
    )

    archive, problem = trust._scan_archive(content, "acme")

    assert problem is None and archive is not None
    assert set(archive.digests) == {
        "manifest.json",
        "checksums.txt",
        "sbom.json",
        "files/plugin.py",
        "frontend/xadmin.extension.json",
        "frontend/assets/entry.js",
        "signature.ed25519",
    }
    assert archive.digests["files/plugin.py"] == hashlib.sha256(big).hexdigest()
    assert set(archive.metadata) == {
        "manifest.json",
        "checksums.txt",
        "signature.ed25519",
        "frontend/xadmin.extension.json",
    }
    assert archive.metadata["manifest.json"] == b'{"id": "acme", "version": "0.1.0"}'
    assert "files/plugin.py" not in archive.metadata
    assert "frontend/assets/entry.js" not in archive.metadata


def test_scan_archive_rejects_bad_and_truncated_archives():
    archive, problem = trust._scan_archive(b"not a zip archive", "acme")
    assert archive is None and problem is not None
    assert problem.code == "XADM-PKG-402"
    assert "读取制品归档失败" in problem.message

    content = _zip_bytes({"manifest.json": b"{}", "files/plugin.py": b"z" * 4096})
    archive, problem = trust._scan_archive(content[: len(content) // 2], "acme")
    assert archive is None and problem is not None
    assert problem.code == "XADM-PKG-402"


def test_scan_archive_enforces_entry_total_and_count_limits(monkeypatch):
    content = _zip_bytes({"manifest.json": b"{}", "files/plugin.py": b"z" * 128})

    monkeypatch.setattr(trust, "MAX_ENTRY_BYTES", 64)
    archive, problem = trust._scan_archive(content, "acme")
    assert archive is None and problem is not None
    assert "单成员解压大小超过上限" in problem.message

    monkeypatch.setattr(trust, "MAX_ENTRY_BYTES", 1024)
    monkeypatch.setattr(trust, "MAX_TOTAL_BYTES", 100)
    archive, problem = trust._scan_archive(content, "acme")
    assert archive is None and problem is not None
    assert "累计解压大小超过上限" in problem.message

    monkeypatch.setattr(trust, "MAX_TOTAL_BYTES", 1024 * 1024)
    monkeypatch.setattr(trust, "MAX_ARCHIVE_ENTRIES", 1)
    archive, problem = trust._scan_archive(content, "acme")
    assert archive is None and problem is not None
    assert "条目数量超过上限" in problem.message


def test_scan_archive_rejects_duplicate_members():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", b"{}")
        archive.writestr("manifest.json", b"{}")

    result, problem = trust._scan_archive(buffer.getvalue(), "acme")

    assert result is None and problem is not None
    assert problem.code == "XADM-PKG-402"
    assert "重复成员" in problem.message
