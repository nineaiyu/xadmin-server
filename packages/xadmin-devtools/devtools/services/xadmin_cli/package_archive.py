#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``.xadminpkg`` 离线包归档：确定性 zip 构建、Ed25519 签名与完整性校验。

纯文件操作，不访问数据库，也不依赖 Django 配置；问题码遵循接口协议
（``XADM-PKG-001/401/402/403``），由调用方转成 CLI 载荷与退出码。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import os
import re
import tempfile
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from common.core.package import (
    PackageManifest,
    PackageManifestError,
    Problem,
    load_package_manifest,
    manifest_to_dict,
    validate_package_manifest,
)

MANIFEST_ENTRY = "manifest.json"
SBOM_ENTRY = "sbom.json"
CHECKSUMS_ENTRY = "checksums.txt"
SIGNATURE_ENTRY = "signature.ed25519"
FILES_PREFIX = "files/"
_ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)
_EXCLUDED_DIRS = frozenset({"__pycache__", ".git", "node_modules"})
_EXCLUDED_SUFFIXES = (".pyc", ".pyo")
_EXCLUDED_NAMES = frozenset({".DS_Store"})
_CHECKSUM_LINE = re.compile(r"^([0-9a-f]{64})  (.+)$")
_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")


class ArchiveKeyError(RuntimeError):
    """签名/验签密钥不可用或解析失败（转成 ``XADM-PKG-403``）。"""


@dataclass(frozen=True)
class ArchiveBuildResult:
    """归档构建产物与摘要（``data`` 为确定性 zip 字节）。"""

    data: bytes
    files: int
    checksum: str
    signature: str


@dataclass(frozen=True)
class ArchiveVerifyResult:
    """归档校验结果（问题落在 ``problems``，由 CLI 转成载荷）。"""

    package_id: str
    version: str
    files: int
    checksums_ok: bool
    signature: str
    signature_ok: bool | None
    problems: tuple[Problem, ...]


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _safe_entry_name(name: str) -> bool:
    if not name or name.startswith("/") or "\\" in name or _DRIVE_PATTERN.match(name):
        return False
    parts = name.split("/")
    return all(part not in ("", ".", "..") for part in parts)


def _collect_files(root: Path) -> list[tuple[str, bytes]]:
    """收集包根下全部普通文件（按相对 POSIX 路径排序，跳过符号链接与排除项）。"""

    resolved_root = root.resolve()
    entries: list[tuple[str, bytes]] = []
    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = sorted(
            name for name in dirnames if name not in _EXCLUDED_DIRS and not (current / name).is_symlink()
        )
        for filename in sorted(filenames):
            if filename in _EXCLUDED_NAMES or filename.endswith(_EXCLUDED_SUFFIXES):
                continue
            path = current / filename
            if path.is_symlink() or not path.is_file():
                continue
            resolved = path.resolve()
            if resolved_root not in resolved.parents:
                continue
            entries.append((path.relative_to(resolved_root).as_posix(), path.read_bytes()))
    entries.sort(key=lambda item: item[0])
    return entries


def _load_ed25519_private(path: Path) -> Any:
    try:
        from cryptography.exceptions import UnsupportedAlgorithm
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError as exc:
        raise ArchiveKeyError("未安装 cryptography，无法使用 Ed25519 签名（请安装 cryptography）") from exc
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ArchiveKeyError(f"无法读取签名私钥 {path}：{exc}") from exc
    try:
        if len(raw) == 32:
            return Ed25519PrivateKey.from_private_bytes(raw)
        key = serialization.load_pem_private_key(raw, password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        raise ArchiveKeyError(f"签名私钥解析失败（需 32 字节 raw 或 PEM PKCS8）：{exc}") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise ArchiveKeyError("签名私钥不是 Ed25519 类型")
    return key


def _load_ed25519_public(path: Path) -> Any:
    try:
        from cryptography.exceptions import UnsupportedAlgorithm
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise ArchiveKeyError("未安装 cryptography，无法校验 Ed25519 签名（请安装 cryptography）") from exc
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ArchiveKeyError(f"无法读取验签公钥 {path}：{exc}") from exc
    try:
        if len(raw) == 32:
            return Ed25519PublicKey.from_public_bytes(raw)
        key = serialization.load_pem_public_key(raw)
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        raise ArchiveKeyError(f"验签公钥解析失败（需 32 字节 raw 或 PEM SubjectPublicKeyInfo）：{exc}") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise ArchiveKeyError("验签公钥不是 Ed25519 类型")
    return key


def _sign_checksums(checksums: bytes, sign_key: Path, package: str) -> tuple[bytes, Problem | None]:
    try:
        private_key = _load_ed25519_private(sign_key)
        signature = private_key.sign(checksums)
    except ArchiveKeyError as exc:
        return b"", Problem(code="XADM-PKG-403", message=str(exc), package=package, path=str(sign_key))
    except (ValueError, TypeError) as exc:
        return b"", Problem(
            code="XADM-PKG-403",
            message=f"Ed25519 签名失败：{exc}",
            package=package,
            path=str(sign_key),
        )
    text = base64.b64encode(signature).decode("ascii") + "\n"
    return text.encode("ascii"), None


def _decode_signature(raw: bytes) -> bytes:
    try:
        return base64.b64decode(raw.decode("utf-8").strip(), validate=True)
    except (UnicodeDecodeError, ValueError, binascii.Error) as exc:
        raise ArchiveKeyError(f"签名 base64 解析失败：{exc}") from exc


def _verify_signature(
    signature_raw: bytes,
    checksums: bytes,
    key_path: Path | None,
    archive: str,
    package: str,
) -> tuple[bool, Problem | None]:
    if key_path is None:
        return False, Problem(
            code="XADM-PKG-403",
            message="归档包含签名，必须通过 --key 提供 Ed25519 公钥",
            package=package,
            path=archive,
        )
    try:
        from cryptography.exceptions import InvalidSignature
    except ImportError:
        return False, Problem(
            code="XADM-PKG-403",
            message="未安装 cryptography，无法校验 Ed25519 签名（请安装 cryptography）",
            package=package,
            path=str(key_path),
        )
    try:
        public_key = _load_ed25519_public(key_path)
        public_key.verify(_decode_signature(signature_raw), checksums)
    except ArchiveKeyError as exc:
        return False, Problem(code="XADM-PKG-403", message=str(exc), package=package, path=str(key_path))
    except InvalidSignature:
        return False, Problem(
            code="XADM-PKG-403",
            message="Ed25519 签名校验失败：签名与 checksums.txt 不匹配",
            package=package,
            path=str(key_path),
        )
    except (ValueError, TypeError) as exc:
        return False, Problem(
            code="XADM-PKG-403",
            message=f"Ed25519 签名校验失败：{exc}",
            package=package,
            path=str(key_path),
        )
    return True, None


def _zip_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=_ZIP_DATE_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = 0o644 << 16
    return info


def _write_zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(entries):
            archive.writestr(_zip_info(name), entries[name])
    return buffer.getvalue()


def build_archive(
    manifest: PackageManifest,
    sign_key: Path | None = None,
) -> tuple[ArchiveBuildResult | None, list[Problem]]:
    """按清单根目录构建确定性 ``.xadminpkg`` 归档；可选 Ed25519 签名。"""

    package_id = manifest.id
    root = Path(manifest.root)
    try:
        files = _collect_files(root)
    except OSError as exc:
        problem = Problem(
            code="XADM-PKG-001",
            message=f"读取包目录失败：{exc}",
            package=package_id,
            path=str(root),
        )
        return None, [problem]
    manifest_bytes = _json_bytes(manifest_to_dict(manifest))
    sbom = {
        "schemaVersion": 1,
        "package": {"id": package_id, "version": manifest.version},
        "files": [
            {"path": f"{FILES_PREFIX}{rel}", "sha256": _sha256_hex(data), "size": len(data)} for rel, data in files
        ],
    }
    entries: dict[str, bytes] = {
        MANIFEST_ENTRY: manifest_bytes,
        SBOM_ENTRY: _json_bytes(sbom),
    }
    entries.update({f"{FILES_PREFIX}{rel}": data for rel, data in files})
    checksum_lines = [f"{_sha256_hex(entries[path])}  {path}" for path in sorted(entries)]
    checksums_bytes = ("\n".join(checksum_lines) + "\n").encode("utf-8")
    entries[CHECKSUMS_ENTRY] = checksums_bytes
    signature = "none"
    if sign_key is not None:
        signature_bytes, sign_problem = _sign_checksums(checksums_bytes, sign_key, package_id)
        if sign_problem is not None:
            return None, [sign_problem]
        entries[SIGNATURE_ENTRY] = signature_bytes
        signature = "ed25519"
    result = ArchiveBuildResult(
        data=_write_zip(entries),
        files=len(files),
        checksum=_sha256_hex(checksums_bytes),
        signature=signature,
    )
    return result, []


def _read_entries(archive_path: Path) -> tuple[dict[str, bytes] | None, list[Problem]]:
    problem_path = str(archive_path)
    try:
        raw = archive_path.read_bytes()
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except (OSError, zipfile.BadZipFile) as exc:
        return None, [Problem(code="XADM-PKG-401", message=f"无法读取归档 {archive_path}：{exc}", path=problem_path)]
    problems: list[Problem] = []
    entries: dict[str, bytes] = {}
    with archive:
        for info in archive.infolist():
            name = info.filename
            if not _safe_entry_name(name) or info.is_dir():
                problems.append(Problem(code="XADM-PKG-401", message=f"归档包含非法条目：{name!r}", path=problem_path))
                continue
            if name in entries:
                problems.append(Problem(code="XADM-PKG-401", message=f"归档包含重复条目：{name}", path=problem_path))
                continue
            try:
                entries[name] = archive.read(info)
            except (zipfile.BadZipFile, OSError, RuntimeError, zlib.error) as exc:
                problems.append(
                    Problem(code="XADM-PKG-401", message=f"读取归档条目 {name} 失败：{exc}", path=problem_path)
                )
    if problems:
        return None, problems
    return entries, []


def _verify_manifest(
    entries: dict[str, bytes],
    archive_path: Path,
) -> tuple[PackageManifest | None, list[Problem]]:
    problem_path = str(archive_path)
    problems: list[Problem] = []
    try:
        with tempfile.TemporaryDirectory(prefix="xadminpkg-") as tmp:
            target = Path(tmp) / "xadmin.json"
            target.write_bytes(entries[MANIFEST_ENTRY])
            os.chmod(target, 0o444)
            try:
                manifest = load_package_manifest(target)
            except PackageManifestError as exc:
                problems.append(
                    Problem(code="XADM-PKG-401", message=f"manifest.json 清单非法：{exc}", path=problem_path)
                )
                return None, problems
            for item in validate_package_manifest(manifest, host_version="", sdk_backend_version=""):
                problems.append(
                    Problem(
                        code="XADM-PKG-401",
                        message=f"manifest.json 字段非法：{item.message}",
                        package=manifest.id,
                        module=item.module,
                        path=problem_path,
                    )
                )
            return manifest, problems
    except OSError as exc:
        problems.append(Problem(code="XADM-PKG-401", message=f"写入临时目录失败：{exc}", path=problem_path))
        return None, problems


def _verify_checksums(entries: dict[str, bytes], archive_path: Path) -> tuple[bool, list[Problem]]:
    problems: list[Problem] = []
    problem_path = str(archive_path)

    def add(message: str) -> None:
        problems.append(Problem(code="XADM-PKG-402", message=message, path=problem_path))

    try:
        text = entries[CHECKSUMS_ENTRY].decode("utf-8")
    except UnicodeDecodeError as exc:
        add(f"checksums.txt 不是合法 UTF-8：{exc}")
        return False, problems
    recorded: dict[str, str] = {}
    for index, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        match = _CHECKSUM_LINE.match(line)
        if match is None:
            add(f"checksums.txt 第 {index} 行格式非法")
            continue
        digest, path = match.groups()
        if not _safe_entry_name(path) or path in (CHECKSUMS_ENTRY, SIGNATURE_ENTRY):
            add(f"checksums.txt 包含非法路径：{path!r}")
            continue
        if path in recorded:
            add(f"checksums.txt 包含重复路径：{path}")
            continue
        recorded[path] = digest
    actual = {name for name in entries if name not in (CHECKSUMS_ENTRY, SIGNATURE_ENTRY)}
    for path in sorted(set(recorded) - actual):
        add(f"checksums.txt 登记的文件不存在：{path}")
    for path in sorted(actual - set(recorded)):
        add(f"归档包含未登记文件：{path}")
    for path in sorted(set(recorded) & actual):
        if _sha256_hex(entries[path]) != recorded[path]:
            add(f"校验和不一致：{path}")
    return not problems, problems


def _verify_sbom(
    entries: dict[str, bytes],
    manifest: PackageManifest | None,
    archive_path: Path,
) -> list[Problem]:
    problems: list[Problem] = []
    problem_path = str(archive_path)

    def add(code: str, message: str) -> None:
        problems.append(Problem(code=code, message=message, path=problem_path))

    try:
        sbom = json.loads(entries[SBOM_ENTRY].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        add("XADM-PKG-401", f"sbom.json 不是合法 JSON：{exc}")
        return problems
    if not isinstance(sbom, dict) or sbom.get("schemaVersion") != 1:
        add("XADM-PKG-401", "sbom.json 缺少 schemaVersion=1")
        return problems
    package = sbom.get("package")
    files = sbom.get("files")
    if not isinstance(package, dict) or not isinstance(files, list):
        add("XADM-PKG-401", "sbom.json 的 package/files 结构非法")
        return problems
    if manifest is not None and (package.get("id") != manifest.id or package.get("version") != manifest.version):
        add("XADM-PKG-402", "sbom.json 的 package 与 manifest.json 不一致")
    sbom_map: dict[str, tuple[str, int]] = {}
    for index, item in enumerate(files):
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("path"), str)
            or not isinstance(item.get("sha256"), str)
            or not isinstance(item.get("size"), int)
            or isinstance(item.get("size"), bool)
        ):
            add("XADM-PKG-401", f"sbom.json 的 files[{index}] 结构非法")
            continue
        path = str(item["path"])
        if path in sbom_map:
            add("XADM-PKG-401", f"sbom.json 包含重复路径：{path}")
            continue
        sbom_map[path] = (str(item["sha256"]), int(item["size"]))
    actual = {name: data for name, data in entries.items() if name.startswith(FILES_PREFIX)}
    for path in sorted(set(sbom_map) - set(actual)):
        add("XADM-PKG-402", f"sbom.json 登记的文件不存在：{path}")
    for path in sorted(set(actual) - set(sbom_map)):
        add("XADM-PKG-402", f"归档包含 sbom.json 未登记文件：{path}")
    for path in sorted(set(sbom_map) & set(actual)):
        digest, size = sbom_map[path]
        data = actual[path]
        if digest != _sha256_hex(data) or size != len(data):
            add("XADM-PKG-402", f"sbom.json 摘要与归档文件不一致：{path}")
    return problems


def verify_archive(archive_path: Path, key_path: Path | None = None) -> ArchiveVerifyResult:
    """校验 ``.xadminpkg``：条目安全、必需文件、校验和、sbom、清单与可选签名。"""

    entries, read_problems = _read_entries(archive_path)
    if entries is None:
        return ArchiveVerifyResult("", "", 0, False, "none", None, tuple(read_problems))
    problems: list[Problem] = []
    missing = [name for name in (MANIFEST_ENTRY, SBOM_ENTRY, CHECKSUMS_ENTRY) if name not in entries]
    if missing:
        for name in missing:
            problems.append(Problem(code="XADM-PKG-401", message=f"归档缺少必需条目：{name}", path=str(archive_path)))
        return ArchiveVerifyResult("", "", 0, False, "none", None, tuple(problems))
    manifest, manifest_problems = _verify_manifest(entries, archive_path)
    problems.extend(manifest_problems)
    checksums_ok, checksum_problems = _verify_checksums(entries, archive_path)
    problems.extend(checksum_problems)
    problems.extend(_verify_sbom(entries, manifest, archive_path))
    package_id = manifest.id if manifest is not None else ""
    version = manifest.version if manifest is not None else ""
    signature = "ed25519" if SIGNATURE_ENTRY in entries else "none"
    signature_ok: bool | None = None
    if signature == "ed25519":
        signature_ok, signature_problem = _verify_signature(
            entries[SIGNATURE_ENTRY], entries[CHECKSUMS_ENTRY], key_path, str(archive_path), package_id
        )
        if signature_problem is not None:
            problems.append(signature_problem)
    files = sum(1 for name in entries if name.startswith(FILES_PREFIX))
    return ArchiveVerifyResult(
        package_id=package_id,
        version=version,
        files=files,
        checksums_ok=checksums_ok,
        signature=signature,
        signature_ok=signature_ok,
        problems=tuple(problems),
    )
