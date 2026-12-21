# -*- coding: utf-8 -*-
"""归档读取安全限额单测：zip/tar 炸弹、声明欺骗、路径穿越、嵌套与正常大包。"""

from __future__ import annotations

import gzip
import io
import json
import os
import struct
import tarfile
import warnings
import zipfile
import zlib
from pathlib import Path

from common.core.package import load_package_manifest
from devtools.services.xadmin_cli import archive_safety, distro_bundle, package_archive

VALID_MANIFEST = {
    "schemaVersion": 2,
    "id": "acme-safety",
    "name": "Acme Safety",
    "version": "0.1.0",
    "kind": "third-party",
    "backend": {"apps": ["acme_safety"]},
}


def _write_raw_zip(
    path: Path,
    *,
    name: str = "payload.bin",
    data: bytes,
    method: int,
    declared_size: int | None = None,
    extra_local: bytes = b"",
    extra_central: bytes = b"",
    version: int = 20,
) -> Path:
    """写出可控制压缩法/声明大小的最小 zip，用于构造声明欺骗与不支持压缩法。"""

    if method == zipfile.ZIP_DEFLATED:
        compressor = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
        payload = compressor.compress(data) + compressor.flush()
    else:
        payload = data
    crc = zlib.crc32(data) & 0xFFFFFFFF
    size = len(data) if declared_size is None else declared_size
    raw_name = name.encode("utf-8")
    local = (
        struct.pack(
            "<IHHHHHIIIHH",
            0x04034B50,
            version,
            0,
            method,
            0,
            0,
            crc,
            len(payload),
            size if size < 0xFFFFFFFF else 0xFFFFFFFF,
            len(raw_name),
            len(extra_local),
        )
        + raw_name
        + extra_local
        + payload
    )
    central = (
        struct.pack(
            "<IHHHHHHIIIHHHHHII",
            0x02014B50,
            45,
            version,
            0,
            method,
            0,
            0,
            crc,
            len(payload),
            size if size < 0xFFFFFFFF else 0xFFFFFFFF,
            len(raw_name),
            len(extra_central),
            0,
            0,
            0,
            0,
            0,
        )
        + raw_name
        + extra_central
    )
    trailer = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, 1, 1, len(central), len(local), 0)
    path.write_bytes(local + central + trailer)
    return path


def _write_tar_gz(path: Path, entries: list[tuple[str, bytes]]) -> Path:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in entries:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mtime = 0
            archive.addfile(info, io.BytesIO(data))
    path.write_bytes(buffer.getvalue())
    return path


def _write_patched_tar_gz(path: Path, size_field: bytes, *, data: bytes = b"hello") -> Path:
    """改写 USTAR 首条头的 size 字段并重算校验和，模拟声明大小欺骗。"""

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        info = tarfile.TarInfo("payload.bin")
        info.size = len(data)
        info.mtime = 0
        archive.addfile(info, io.BytesIO(data))
    raw = bytearray(buffer.getvalue())
    header = bytearray(raw[:512])
    header[124:136] = size_field
    header[148:156] = b"        "
    checksum = sum(header)
    header[148:156] = f"{checksum:06o}\0 ".encode("ascii")
    raw[:512] = header
    path.write_bytes(gzip.compress(bytes(raw), mtime=0))
    return path


def _pax_record(keyword: str, value: str) -> bytes:
    payload = f" {keyword}={value}\n".encode("ascii")
    length = len(payload) + 1
    while True:
        total = len(str(length)) + len(payload)
        if total == length:
            break
        length = total
    return str(length).encode("ascii") + payload


def _write_pax_tar_gz(path: Path, *, pax_size: int) -> Path:
    record = _pax_record("size", str(pax_size))
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        pax = tarfile.TarInfo("././@PaxHeader")
        pax.type = tarfile.XHDTYPE
        pax.size = len(record)
        archive.addfile(pax, io.BytesIO(record))
        regular = tarfile.TarInfo("file.txt")
        regular.size = 3
        archive.addfile(regular, io.BytesIO(b"abc"))
    path.write_bytes(gzip.compress(buffer.getvalue(), mtime=0))
    return path


def _write_pax_metadata_bomb(path: Path) -> Path:
    size = archive_safety.MAX_TAR_METADATA_BYTES + 1
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        pax = tarfile.TarInfo("././@PaxHeader")
        pax.type = tarfile.XHDTYPE
        pax.size = size
        archive.addfile(pax, io.BytesIO(b"\0" * size))
    path.write_bytes(gzip.compress(buffer.getvalue(), mtime=0))
    return path


def _make_package(root: Path, extra_files: dict[str, bytes] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "xadmin.json").write_text(json.dumps(VALID_MANIFEST, ensure_ascii=False), encoding="utf-8")
    (root / "app.py").write_text("print('safety')\n", encoding="utf-8")
    for relative, data in (extra_files or {}).items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return root


def _build_archive(tmp_path: Path, extra_files: dict[str, bytes] | None = None, name: str = "pkg.xadminpkg") -> Path:
    manifest = load_package_manifest(_make_package(tmp_path / "pkg", extra_files))
    result, problems = package_archive.build_archive(manifest)
    assert result is not None and not problems
    output = tmp_path / name
    output.write_bytes(result.data)
    return output


def _zip_bomb(tmp_path: Path) -> Path:
    path = tmp_path / "bomb.zip"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("payload.bin", b"\0" * (2 * 1024 * 1024))
    return path


def test_zip_rejects_declared_oversize_and_zip64_before_opening(tmp_path, monkeypatch):
    def _unexpected_read(*_args, **_kwargs):
        raise AssertionError("声明大小越界时不应进入解压读取")

    monkeypatch.setattr(archive_safety, "_read_member", _unexpected_read)
    oversized = _write_raw_zip(
        tmp_path / "oversized.zip",
        data=b"",
        method=zipfile.ZIP_STORED,
        declared_size=archive_safety.MAX_ENTRY_BYTES + 1,
    )
    entries, messages = archive_safety.read_zip_bounded(
        oversized, safe_name=package_archive._safe_entry_name, label="归档"
    )
    assert entries is None
    assert "单条目解压大小超过上限" in messages[0]
    assert str(archive_safety.MAX_ENTRY_BYTES + 1) in messages[0]

    huge = 1 << 40
    extra = struct.pack("<HHQQ", 1, 16, huge, 0)
    zip64 = _write_raw_zip(
        tmp_path / "zip64.zip",
        data=b"",
        method=zipfile.ZIP_STORED,
        declared_size=huge,
        extra_local=extra,
        extra_central=extra,
        version=45,
    )
    entries, messages = archive_safety.read_zip_bounded(zip64, safe_name=package_archive._safe_entry_name, label="归档")
    assert entries is None
    assert "单条目解压大小超过上限" in messages[0]
    assert str(huge) in messages[0]


def test_zip_rejects_declared_mismatch_and_unsupported_compression(tmp_path):
    mismatch = _write_raw_zip(
        tmp_path / "mismatch.zip",
        data=b"abc",
        method=zipfile.ZIP_STORED,
        declared_size=1000,
    )
    entries, messages = archive_safety.read_zip_bounded(
        mismatch, safe_name=package_archive._safe_entry_name, label="归档"
    )
    assert entries is None
    assert "实际解压大小与声明不一致" in messages[0]

    unsupported = _write_raw_zip(tmp_path / "unsupported.zip", data=b"abc", method=99)
    entries, messages = archive_safety.read_zip_bounded(
        unsupported, safe_name=package_archive._safe_entry_name, label="归档"
    )
    assert entries is None
    assert "读取归档条目 payload.bin 失败" in messages[0]


def test_zip_rejects_declared_ratio_bomb(tmp_path):
    path = _zip_bomb(tmp_path)
    entries, messages = archive_safety.read_zip_bounded(path, safe_name=package_archive._safe_entry_name, label="归档")
    assert entries is None
    assert "压缩比超过上限" in messages[0]


def test_zip_rejects_path_traversal_drive_and_duplicate_entries(tmp_path):
    names = ["../evil.txt", "/abs.txt", "a/../../b.txt", "a\\b.txt", "C:/evil.txt"]
    for name in names:
        assert package_archive._safe_entry_name(name) is False
    path = tmp_path / "bad-names.zip"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name in names:
                archive.writestr(name, b"x")
            archive.writestr("dup.txt", b"1")
            archive.writestr("dup.txt", b"2")
    entries, messages = archive_safety.read_zip_bounded(path, safe_name=package_archive._safe_entry_name, label="归档")
    assert entries is None
    assert sum("包含非法条目" in message for message in messages) == len(names)
    assert any("包含重复条目：dup.txt" in message for message in messages)


def test_zip_total_bytes_and_entry_count_limits(tmp_path, monkeypatch):
    total_path = tmp_path / "total.zip"
    with zipfile.ZipFile(total_path, "w", compression=zipfile.ZIP_STORED) as archive:
        for index in range(3):
            archive.writestr(f"files/part-{index}.txt", b"a" * 400)
    monkeypatch.setattr(archive_safety, "MAX_TOTAL_BYTES", 1000)
    entries, messages = archive_safety.read_zip_bounded(
        total_path, safe_name=package_archive._safe_entry_name, label="归档"
    )
    assert entries is None
    assert "累计解压大小超过上限：1200 > 1000 字节" in messages[0]

    monkeypatch.setattr(archive_safety, "MAX_ARCHIVE_ENTRIES", 2)
    monkeypatch.setattr(archive_safety, "MAX_TOTAL_BYTES", 128 * 1024 * 1024)
    entries, messages = archive_safety.read_zip_bounded(
        total_path, safe_name=package_archive._safe_entry_name, label="归档"
    )
    assert entries is None
    assert "条目数量超过上限：3 > 2" in messages[0]


def test_zip_compressed_file_size_limit_rejects_before_read(tmp_path, monkeypatch):
    path = tmp_path / "large-compressed.zip"
    with open(path, "wb") as handle:
        handle.truncate(archive_safety.MAX_COMPRESSED_BYTES + 1)
    entries, messages = archive_safety.read_zip_bounded(path, safe_name=package_archive._safe_entry_name, label="归档")
    assert entries is None
    assert "压缩包大小超过上限" in messages[0]


def test_normal_large_package_passes_verify(tmp_path):
    payload = os.urandom(4 * 1024 * 1024)
    output = _build_archive(tmp_path, {"big.bin": payload})
    verified = package_archive.verify_archive(output, policy="allow-unsigned")
    assert verified.problems == ()
    assert verified.checksums_ok is True
    assert verified.signature == "none"
    assert verified.files == 3
    entries, messages = archive_safety.read_zip_bounded(
        output, safe_name=package_archive._safe_entry_name, label="归档"
    )
    assert entries is not None and not messages
    assert entries["files/big.bin"] == payload


def test_verify_archive_rejects_bomb_and_traversal_with_401_before_signature(tmp_path, monkeypatch):
    def _unexpected_verify(*_args, **_kwargs):
        raise AssertionError("归档条目越界时不应进入验签")

    monkeypatch.setattr(package_archive, "verify_signature", _unexpected_verify)
    bomb = _write_raw_zip(
        tmp_path / "bomb-verify.zip",
        name="signature.ed25519",
        data=b"",
        method=zipfile.ZIP_STORED,
        declared_size=archive_safety.MAX_ENTRY_BYTES + 1,
    )
    result = package_archive.verify_archive(bomb, policy="signed-only")
    assert result.signature_ok is None
    assert {problem.code for problem in result.problems} == {"XADM-PKG-401"}
    assert "单条目解压大小超过上限" in result.problems[0].message

    traversal = tmp_path / "traversal-verify.xadminpkg"
    with zipfile.ZipFile(traversal, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("../evil.txt", b"x")
        archive.writestr("manifest.json", b"{}")
    result = package_archive.verify_archive(traversal, policy="allow-unsigned")
    assert {problem.code for problem in result.problems} == {"XADM-PKG-401"}
    assert "包含非法条目" in result.problems[0].message


def test_tar_rejects_declared_oversize_64bit_pax_and_mismatch(tmp_path):
    octal = f"{archive_safety.MAX_ENTRY_BYTES + 1:011o}\0".encode("ascii")
    oversized = _write_patched_tar_gz(tmp_path / "oversized.tar.gz", octal)
    entries, messages = archive_safety.read_tar_gz_bounded(
        oversized, safe_name=distro_bundle._safe_entry_name, label="离线介质"
    )
    assert entries is None
    assert "单条目解压大小超过上限" in messages[0]
    assert str(archive_safety.MAX_ENTRY_BYTES + 1) in messages[0]

    huge = 1 << 40
    binary_size = b"\x80" + huge.to_bytes(11, "big")
    oversized64 = _write_patched_tar_gz(tmp_path / "oversized64.tar.gz", binary_size)
    entries, messages = archive_safety.read_tar_gz_bounded(
        oversized64, safe_name=distro_bundle._safe_entry_name, label="离线介质"
    )
    assert entries is None
    assert "单条目解压大小超过上限" in messages[0]
    assert str(huge) in messages[0]

    pax = _write_pax_tar_gz(tmp_path / "pax-size.tar.gz", pax_size=8589934592)
    entries, messages = archive_safety.read_tar_gz_bounded(
        pax, safe_name=distro_bundle._safe_entry_name, label="离线介质"
    )
    assert entries is None
    assert "单条目解压大小超过上限：file.txt" in messages[0]
    assert "8589934592" in messages[0]

    mismatch = _write_patched_tar_gz(tmp_path / "mismatch.tar.gz", f"{10000:011o}\0".encode("ascii"))
    entries, messages = archive_safety.read_tar_gz_bounded(
        mismatch, safe_name=distro_bundle._safe_entry_name, label="离线介质"
    )
    assert entries is None
    assert messages


def test_tar_rejects_pax_metadata_bomb_and_ratio_bomb(tmp_path):
    metadata = _write_pax_metadata_bomb(tmp_path / "pax-bomb.tar.gz")
    entries, messages = archive_safety.read_tar_gz_bounded(
        metadata, safe_name=distro_bundle._safe_entry_name, label="离线介质"
    )
    assert entries is None
    assert "tar 元数据头非法或超过大小上限" in messages[0]

    ratio = _write_tar_gz(tmp_path / "ratio.tar.gz", [("payload.bin", b"\0" * (2 * 1024 * 1024))])
    entries, messages = archive_safety.read_tar_gz_bounded(
        ratio, safe_name=distro_bundle._safe_entry_name, label="离线介质"
    )
    assert entries is None
    assert "压缩包大小之比超过上限" in messages[0]


def test_tar_rejects_path_traversal_drive_links_and_duplicates(tmp_path):
    names = ["../evil.txt", "/abs.txt", "a/../../b.txt", "a\\b.txt", "C:/evil.txt"]
    for name in names:
        assert distro_bundle._safe_entry_name(name) is False
    path = tmp_path / "bad-names.tar.gz"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name in names:
            info = tarfile.TarInfo(name=name)
            info.size = 1
            archive.addfile(info, io.BytesIO(b"x"))
        link = tarfile.TarInfo(name="link")
        link.type = tarfile.SYMTYPE
        link.linkname = "payload.bin"
        archive.addfile(link)
        for data in (b"1", b"2"):
            duplicate = tarfile.TarInfo(name="dup.txt")
            duplicate.size = 1
            archive.addfile(duplicate, io.BytesIO(data))
    path.write_bytes(buffer.getvalue())
    entries, messages = archive_safety.read_tar_gz_bounded(
        path, safe_name=distro_bundle._safe_entry_name, label="离线介质"
    )
    assert entries is None
    assert sum("包含非法条目" in message for message in messages) == len(names) + 1
    assert any("包含重复条目：dup.txt" in message for message in messages)


def test_tar_total_bytes_and_entry_count_limits(tmp_path, monkeypatch):
    path = _write_tar_gz(
        tmp_path / "total.tar.gz",
        [(f"files/part-{index}.txt", b"a" * 400) for index in range(3)],
    )
    monkeypatch.setattr(archive_safety, "MAX_TOTAL_BYTES", 1000)
    entries, messages = archive_safety.read_tar_gz_bounded(
        path, safe_name=distro_bundle._safe_entry_name, label="离线介质"
    )
    assert entries is None
    assert "累计解压大小超过上限：1200 > 1000 字节" in messages[0]

    monkeypatch.setattr(archive_safety, "MAX_ARCHIVE_ENTRIES", 2)
    monkeypatch.setattr(archive_safety, "MAX_TOTAL_BYTES", 128 * 1024 * 1024)
    entries, messages = archive_safety.read_tar_gz_bounded(
        path, safe_name=distro_bundle._safe_entry_name, label="离线介质"
    )
    assert entries is None
    assert "条目数量超过上限：> 2" in messages[0]


def test_normal_large_tar_passes_and_inspect_rejects_bomb(tmp_path):
    payload = os.urandom(4 * 1024 * 1024)
    normal = _write_tar_gz(
        tmp_path / "normal.tar.gz",
        [("artifacts/acme-safety-0.1.0.xadminpkg", payload), ("xadmin.lock", b"{}")],
    )
    entries, messages = archive_safety.read_tar_gz_bounded(
        normal, safe_name=distro_bundle._safe_entry_name, label="离线介质"
    )
    assert entries is not None and not messages
    assert entries["artifacts/acme-safety-0.1.0.xadminpkg"] == payload

    octal = f"{archive_safety.MAX_ENTRY_BYTES + 1:011o}\0".encode("ascii")
    bomb = _write_patched_tar_gz(tmp_path / "bomb-bundle.tar.gz", octal)
    inspected = distro_bundle.inspect_bundle(bomb)
    assert inspected.exit_code == 1
    assert inspected.payload["ok"] is False
    assert inspected.payload["verified"] is False
    problems = inspected.payload["problems"]
    assert {problem["code"] for problem in problems} == {"XADM-PKG-401"}
    assert "单条目解压大小超过上限" in problems[0]["message"]


def test_inspect_bundle_reads_tar_bytes_only_once(tmp_path, monkeypatch):
    bundle = _write_tar_gz(tmp_path / "once.tar.gz", [("xadmin.lock", b"{}")])
    original = Path.read_bytes
    calls: list[Path] = []

    def _counting_read_bytes(self: Path) -> bytes:
        if self == bundle:
            calls.append(self)
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", _counting_read_bytes)
    inspected = distro_bundle.inspect_bundle(bundle)
    assert inspected.exit_code == 1
    assert len(calls) == 1
    assert inspected.payload["problems"][0]["code"] == "XADM-PKG-401"


def test_nested_archive_is_opaque_in_outer_verify_and_rejected_when_verified(tmp_path):
    nested_zip = _zip_bomb(tmp_path)
    nested_tar = _write_pax_metadata_bomb(tmp_path / "nested-pax-bomb.tar.gz")
    outer = _build_archive(
        tmp_path,
        {"nested.zip": nested_zip.read_bytes(), "nested.tar.gz": nested_tar.read_bytes()},
    )
    outer_verified = package_archive.verify_archive(outer, policy="allow-unsigned")
    assert outer_verified.problems == ()
    assert outer_verified.checksums_ok is True

    zip_verified = package_archive.verify_archive(nested_zip, policy="allow-unsigned")
    assert {problem.code for problem in zip_verified.problems} == {"XADM-PKG-401"}
    assert "压缩比超过上限" in zip_verified.problems[0].message

    tar_inspected = distro_bundle.inspect_bundle(nested_tar)
    assert tar_inspected.exit_code == 1
    assert {problem["code"] for problem in tar_inspected.payload["problems"]} == {"XADM-PKG-401"}
    assert "tar 元数据头非法或超过大小上限" in tar_inspected.payload["problems"][0]["message"]
