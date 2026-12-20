#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""归档安装的信任清单解析：从控制面 ``PackageArtifact`` 锚定归档与校验和清单.

本地 ``.xadminpkg-checksums`` 只是参考副本，不能作为信任根：这里按安装记录的
``artifact_sha256`` 读取制品库内归档字节，先核对归档摘要，再解析归档内
``manifest.json`` / ``checksums.txt`` 并逐条复核成员摘要，最后生成落位后应存在的
后端文件树与前端扩展文件树（相对路径 → SHA-256）。
"""

from __future__ import annotations

import hashlib
import io
import json
import lzma
import re
import zipfile
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from common.core.package import Problem

from .xadmin_cli.archive_safety import (
    MAX_ARCHIVE_ENTRIES,
    MAX_ENTRY_BYTES,
    MAX_TOTAL_BYTES,
    READ_CHUNK_BYTES,
)

CHECKSUM_LINE = re.compile(r"^([0-9a-f]{64})  (.+)$")
_FILES_PREFIX = "files/"
_FRONTEND_PREFIX = "frontend/"
_MANIFEST_ENTRY = "manifest.json"
_CHECKSUMS_ENTRY = "checksums.txt"
_SIGNATURE_ENTRY = "signature.ed25519"
_EXTENSION_MANIFEST = "xadmin.extension.json"
_INSTALLED_CHECKSUMS = ".xadminpkg-checksums"
_FRONTEND_MANIFEST_ENTRY = f"{_FRONTEND_PREFIX}{_EXTENSION_MANIFEST}"
#: 解析期需要保留原文的小体积元数据；其余成员只做流式摘要
_METADATA_ENTRIES = frozenset({_MANIFEST_ENTRY, _CHECKSUMS_ENTRY, _SIGNATURE_ENTRY, _FRONTEND_MANIFEST_ENTRY})
_ARCHIVE_READ_ERRORS = (
    OSError,
    zipfile.BadZipFile,
    RuntimeError,
    NotImplementedError,
    zlib.error,
    lzma.LZMAError,
    EOFError,
)
_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


def _field(installation: Any, key: str) -> str:
    if isinstance(installation, dict):
        return str(installation.get(key, "") or "")
    return str(getattr(installation, key, "") or "")


def _safe_relative(name: str) -> bool:
    """相对路径安全校验（与归档读写模块同口径，避免循环导入）."""

    if not name or name.startswith("/") or "\\" in name:
        return False
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    return not (len(parts[0]) == 2 and parts[0][1] == ":")


@dataclass(frozen=True)
class TrustedInstallTree:
    """由制品库归档推导出的期望文件树（后端 + 可选前端扩展）."""

    package_id: str
    backend: dict[str, str]
    frontend: dict[str, str]
    frontend_root: Path | None = None


@dataclass(frozen=True)
class TrustResolution:
    """信任清单解析结果；``missing_artifact`` 表示制品库缺少锚点记录."""

    tree: TrustedInstallTree | None = None
    problems: tuple[Problem, ...] = ()
    missing_artifact: bool = False


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _problem(package_id: str, message: str, path: Path | str = "") -> Problem:
    return Problem(code="XADM-PKG-402", message=message, package=package_id, path=str(path))


def _load_artifact_bytes(package_id: str, sha256: str) -> tuple[bytes | None, bool, Problem | None]:
    """按包 id + 摘要读取制品库原始字节；返回（字节, 是否缺记录, 问题）."""

    try:
        from django.apps import apps as django_apps
        from django.conf import settings

        # AppConfig.ready() 阶段 apps.ready 尚未置 True，但模型已就绪（models_ready）。
        if not (settings.configured and django_apps.models_ready):
            return None, True, _problem(package_id, "控制面未就绪，无法读取插件制品锚点")
        from devtools.models import PackageArtifact

        row = PackageArtifact.objects.filter(package_id=package_id, artifact_sha256=sha256).only("content").first()
    except Exception as exc:  # noqa: BLE001 制品表不可用或查询失败按缺失锚点处理
        return None, True, _problem(package_id, f"读取插件制品锚点失败：{exc}")
    if row is None:
        try:
            from devtools.services.plugin_artifact_store import fetch_package_artifact

            file_content = fetch_package_artifact(package_id, sha256)
        except Exception as exc:  # noqa: BLE001 文件制品回退读取异常按缺失锚点处理
            return None, True, _problem(package_id, f"读取插件制品锚点失败：{exc}")
        if file_content is not None:
            return bytes(file_content), False, None
        return None, True, _problem(package_id, f"制品库缺少归档安装锚点：{package_id}（sha256={sha256[:12]}）")
    try:
        return bytes(row.content or b""), False, None
    except (TypeError, ValueError) as exc:
        return None, False, _problem(package_id, f"读取插件制品内容失败：{exc}")


@dataclass(frozen=True)
class ArchiveDigests:
    """归档成员流式摘要与小体积元数据原文（避免整份解压内容驻留内存）."""

    digests: dict[str, str]
    metadata: dict[str, bytes]


def _stream_member(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    package_id: str,
    remaining: int,
    keep_bytes: bool,
) -> tuple[str, bytes | None, Problem | None]:
    name = info.filename
    declared = int(info.file_size or 0)
    if declared < 0:
        return "", None, _problem(package_id, f"归档成员声明大小非法：{name}")
    if declared > MAX_ENTRY_BYTES:
        return (
            "",
            None,
            _problem(package_id, f"归档单成员解压大小超过上限：{name}（{declared} > {MAX_ENTRY_BYTES} 字节）"),
        )
    if declared > remaining:
        return "", None, _problem(package_id, f"归档累计解压大小超过上限：{name}")
    digest = hashlib.sha256()
    chunks: list[bytes] = []
    total = 0
    try:
        with archive.open(info) as stream:
            while True:
                chunk = stream.read(READ_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > declared or total > MAX_ENTRY_BYTES:
                    return "", None, _problem(package_id, f"归档成员实际解压大小超过声明或上限：{name}")
                digest.update(chunk)
                if keep_bytes:
                    chunks.append(chunk)
    except _ARCHIVE_READ_ERRORS as exc:
        return "", None, _problem(package_id, f"读取制品归档成员失败：{name}（{exc}）")
    if total != declared:
        return "", None, _problem(package_id, f"归档成员实际解压大小与声明不一致：{name}（{total} != {declared}）")
    return digest.hexdigest(), (b"".join(chunks) if keep_bytes else None), None


def _scan_archive(content: bytes, package_id: str) -> tuple[ArchiveDigests | None, Problem | None]:
    """流式读取归档：逐成员分块计算摘要，仅保留少量元数据原文."""

    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ARCHIVE_ENTRIES:
                return None, _problem(package_id, f"归档条目数量超过上限：{len(infos)} > {MAX_ARCHIVE_ENTRIES}")
            digests: dict[str, str] = {}
            metadata: dict[str, bytes] = {}
            seen: set[str] = set()
            total = 0
            for info in infos:
                name = info.filename
                if name in seen:
                    return None, _problem(package_id, f"归档包含重复成员：{name}")
                seen.add(name)
                if info.is_dir():
                    continue
                keep = name in _METADATA_ENTRIES
                digest, data, problem = _stream_member(archive, info, package_id, MAX_TOTAL_BYTES - total, keep)
                if problem is not None:
                    return None, problem
                total += int(info.file_size or 0)
                digests[name] = digest
                if data is not None:
                    metadata[name] = data
            return ArchiveDigests(digests, metadata), None
    except (OSError, zipfile.BadZipFile, KeyError, RuntimeError, zipfile.LargeZipFile) as exc:
        return None, _problem(package_id, f"读取制品归档失败：{exc}")


def _parse_checksums(text: str, package_id: str) -> tuple[dict[str, str], list[Problem]]:
    entries: dict[str, str] = {}
    problems: list[Problem] = []
    for index, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        match = CHECKSUM_LINE.match(line)
        if match is None:
            problems.append(_problem(package_id, f"校验和清单第 {index} 行格式非法"))
            continue
        digest, name = match.groups()
        if not _safe_relative(name) or name in (_CHECKSUMS_ENTRY, _SIGNATURE_ENTRY):
            problems.append(_problem(package_id, f"校验和清单包含非法路径：{name!r}"))
            continue
        if name in entries:
            problems.append(_problem(package_id, f"校验和清单包含重复路径：{name}"))
            continue
        entries[name] = digest
    return entries, problems


def _verify_archive_entries(archive: ArchiveDigests, checksums: dict[str, str], package_id: str) -> list[Problem]:
    problems: list[Problem] = []
    expected = set(archive.digests) - {_CHECKSUMS_ENTRY, _SIGNATURE_ENTRY}
    for name in sorted(expected - set(checksums)):
        problems.append(_problem(package_id, f"校验和清单未登记归档成员：{name}"))
    for name in sorted(set(checksums) - expected):
        problems.append(_problem(package_id, f"校验和清单登记的成员不存在：{name}"))
    for name in sorted(set(checksums) & expected):
        if archive.digests[name] != checksums[name]:
            problems.append(_problem(package_id, f"归档成员摘要不一致：{name}"))
    return problems


def _manifest_identity(
    metadata: Mapping[str, bytes], package_id: str, installation: Any
) -> tuple[str, str, list[Problem]]:
    problems: list[Problem] = []
    try:
        data = json.loads(metadata[_MANIFEST_ENTRY].decode("utf-8"))
    except (KeyError, OSError, UnicodeDecodeError, ValueError) as exc:
        return "", "", [_problem(package_id, f"归档 manifest.json 无法解析：{exc}")]
    if not isinstance(data, dict):
        return "", "", [_problem(package_id, "归档 manifest.json 必须是 JSON 对象")]
    manifest_id = str(data.get("id") or "").strip()
    manifest_version = str(data.get("version") or "").strip()
    if manifest_id != package_id:
        problems.append(_problem(package_id, f"归档清单 id 与安装记录不一致：{manifest_id}"))
    expected_version = _field(installation, "version").strip()
    if expected_version and manifest_version != expected_version:
        problems.append(
            _problem(package_id, f"归档清单版本与安装记录不一致：清单 {manifest_version} / 记录 {expected_version}")
        )
    return manifest_id, manifest_version, problems


def _frontend_context(
    installation: Any, package_id: str, frontend_members: dict[str, str]
) -> tuple[Path | None, list[Problem]]:
    problems: list[Problem] = []
    extension_id = _field(installation, "frontend_id").strip()
    version = _field(installation, "frontend_version").strip()
    root_text = _field(installation, "extensions_dir").strip()
    if not frontend_members:
        if extension_id or version or root_text:
            problems.append(_problem(package_id, "安装记录声明了前端扩展，但归档信任清单不含 frontend/ 成员"))
        return None, problems
    if not extension_id or not version or not root_text:
        problems.append(_problem(package_id, "归档含前端扩展，但安装记录缺少前端标识 / 版本 / 扩展目录"))
        return None, problems
    if any(not _safe_relative(part) or "/" in part for part in (extension_id, version)):
        problems.append(_problem(package_id, "前端扩展标识或版本包含非法路径片段"))
        return None, problems
    manifest_raw = None
    for name in frontend_members:
        if name == _EXTENSION_MANIFEST:
            manifest_raw = name
            break
    if manifest_raw is None:
        problems.append(_problem(package_id, "归档前端扩展缺少 xadmin.extension.json"))
        return None, problems
    return Path(root_text).expanduser() / extension_id / version, problems


def _frontend_identity(
    metadata: Mapping[str, bytes], tree: TrustedInstallTree, extension_id: str, version: str
) -> list[Problem]:
    try:
        data = json.loads(metadata[_FRONTEND_MANIFEST_ENTRY].decode("utf-8"))
    except (KeyError, UnicodeDecodeError, ValueError) as exc:
        return [_problem(tree.package_id, f"前端扩展清单无法解析：{exc}")]
    if not isinstance(data, dict):
        return [_problem(tree.package_id, "前端扩展清单必须是 JSON 对象")]
    problems: list[Problem] = []
    if str(data.get("id") or "").strip() != extension_id:
        problems.append(_problem(tree.package_id, "前端扩展清单 id 与安装记录不一致"))
    if str(data.get("version") or "").strip() != version:
        problems.append(_problem(tree.package_id, "前端扩展清单版本与安装记录不一致"))
    return problems


def _expected_trees(
    archive: ArchiveDigests,
    checksums: dict[str, str],
    package_id: str,
    installation: Any,
) -> tuple[TrustedInstallTree | None, list[Problem]]:
    problems: list[Problem] = []
    backend: dict[str, str] = {}
    frontend: dict[str, str] = {}
    for name, digest in checksums.items():
        if name.startswith(_FILES_PREFIX):
            rel = name[len(_FILES_PREFIX) :]
            if not _safe_relative(rel):
                problems.append(_problem(package_id, f"后端文件路径非法：{name}"))
                continue
            backend[rel] = digest
        elif name.startswith(_FRONTEND_PREFIX):
            rel = name[len(_FRONTEND_PREFIX) :]
            if not _safe_relative(rel):
                problems.append(_problem(package_id, f"前端文件路径非法：{name}"))
                continue
            frontend[rel] = digest
    backend["xadmin.json"] = archive.digests.get(_MANIFEST_ENTRY, _EMPTY_SHA256)
    backend[_INSTALLED_CHECKSUMS] = archive.digests.get(_CHECKSUMS_ENTRY, _EMPTY_SHA256)
    frontend_root, ctx_problems = _frontend_context(installation, package_id, frontend)
    problems.extend(ctx_problems)
    if frontend and frontend_root is not None:
        problems.extend(
            _frontend_identity(
                archive.metadata,
                TrustedInstallTree(package_id, backend, frontend, frontend_root),
                _field(installation, "frontend_id").strip(),
                _field(installation, "frontend_version").strip(),
            )
        )
    tree = TrustedInstallTree(package_id, backend, frontend if frontend_root is not None else {}, frontend_root)
    return tree, problems


def _local_version_anchor(package_id: str, install_dir: Path, installation: Any) -> Any:
    """版本收敛关闭时，落位目录可能仍是旧版本；用该版本已验签的制品锚点复核.

    仅在安装记录已更新到另一版本且无前端扩展时尝试按版本匹配已存制品；匹配不到时
    仍使用安装记录，让版本不一致按 fail-closed 暴露。

    组合说明「版本收敛关闭 + 落位目录仍是旧版本 + 同版本重发」：制品库按
    ``(package_id, version)`` 取最新创建的一条，若同一版本号重发过（内容不同），
    反查锚点可能与落位目录的实际内容不一致，后续按 402 拒绝（fail-closed），
    不放行未经复核的本地文件。
    """

    if _field(installation, "frontend_id").strip() or _field(installation, "frontend_version").strip():
        return installation
    recorded_version = _field(installation, "version").strip()
    try:
        from common.core.package import load_package_manifest

        local_version = str(load_package_manifest(install_dir).version or "").strip()
    except Exception:  # noqa: BLE001 本地清单不可读时沿用安装记录，由后续复核报告问题
        return installation
    if not local_version or local_version == recorded_version:
        return installation
    try:
        from devtools.models import PackageArtifact

        anchor = (
            PackageArtifact.objects.filter(package_id=package_id, version=local_version)
            .exclude(artifact_sha256="")
            .order_by("-created_at", "-id")
            .first()
        )
    except Exception:  # noqa: BLE001 制品表不可用时沿用安装记录，按不通过处理
        return installation
    if anchor is None or not str(anchor.artifact_sha256 or "").strip():
        return installation
    if isinstance(installation, dict):
        matched = dict(installation)
        matched["version"] = local_version
        matched["artifact_sha256"] = anchor.artifact_sha256
        return matched
    import copy

    anchored: Any = copy.copy(installation)
    anchored.version = local_version
    anchored.artifact_sha256 = anchor.artifact_sha256
    return anchored


def load_trusted_installation(
    package_id: str, installation: Any, *, install_dir: Path | None = None
) -> TrustResolution:
    """按安装记录与制品库构造可信期望树；任何异常均 fail-closed 返回问题."""

    if install_dir is not None:
        installation = _local_version_anchor(package_id, Path(install_dir), installation)
    artifact_sha = _field(installation, "artifact_sha256").strip().lower()
    if not artifact_sha:
        return TrustResolution(problems=(_problem(package_id, "安装记录缺少制品摘要，无法锚定完整性复核"),))
    content, missing, load_problem = _load_artifact_bytes(package_id, artifact_sha)
    if load_problem is not None or content is None:
        return TrustResolution(problems=(load_problem,) if load_problem else (), missing_artifact=missing)
    if _sha256_bytes(content) != artifact_sha:
        return TrustResolution(problems=(_problem(package_id, "制品库归档摘要与安装记录不一致"),))
    archive, read_problem = _scan_archive(content, package_id)
    if read_problem is not None or archive is None:
        return TrustResolution(problems=(read_problem,) if read_problem else ())
    try:
        checksums_text = archive.metadata[_CHECKSUMS_ENTRY].decode("utf-8")
    except (KeyError, UnicodeDecodeError) as exc:
        return TrustResolution(problems=(_problem(package_id, f"制品归档缺少合法校验和清单：{exc}"),))
    checksums, parse_problems = _parse_checksums(checksums_text, package_id)
    if parse_problems:
        return TrustResolution(problems=tuple(parse_problems))
    if not checksums:
        return TrustResolution(problems=(_problem(package_id, "制品归档校验和清单为空"),))
    problems = _verify_archive_entries(archive, checksums, package_id)
    _manifest_id, _manifest_version, identity_problems = _manifest_identity(archive.metadata, package_id, installation)
    problems.extend(identity_problems)
    tree, tree_problems = _expected_trees(archive, checksums, package_id, installation)
    problems.extend(tree_problems)
    if problems or tree is None:
        return TrustResolution(problems=tuple(problems) or (_problem(package_id, "无法构造可信清单"),))
    return TrustResolution(tree=tree)


__all__ = [
    "TrustResolution",
    "TrustedInstallTree",
    "load_trusted_installation",
]
