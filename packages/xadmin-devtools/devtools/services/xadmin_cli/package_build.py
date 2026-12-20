#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin package build / verify`` 实现：离线包归档、摘要输出与退出码。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from common.core.package import (
    MANIFEST_FILENAME,
    PackageManifestError,
    Problem,
    host_version,
    load_package_manifest,
    validate_package_manifest,
)
from common.plugin_sdk import PLUGIN_SDK_VERSION

from .output import CliResult, problem_to_dict, problems_to_error_lines
from .package_archive import ArchiveVerifyResult, build_archive, verify_archive


def _build_payload(
    *,
    ok: bool,
    package_id: str = "",
    version: str = "",
    output: str | None = None,
    files: int = 0,
    checksum: str = "",
    signature: str = "none",
    problems: list[Problem] | None = None,
    frontend: bool = False,
    frontend_files: int = 0,
    audit: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "ok": ok,
        "package_id": package_id,
        "version": version,
        "output": output,
        "files": files,
        "frontend": frontend,
        "frontend_files": frontend_files,
        "checksum": checksum,
        "signature": signature,
        "audit": audit,
        "warnings": list(warnings or []),
        "problems": [problem_to_dict(problem) for problem in (problems or [])],
    }


def _build_failure(problems: list[Problem], package_id: str = "", version: str = "") -> CliResult:
    payload = _build_payload(ok=False, package_id=package_id, version=version, problems=problems)
    return CliResult(payload=payload, error_lines=problems_to_error_lines(problems), exit_code=1)


def _current_host() -> str:
    try:
        return host_version()
    except Exception:  # noqa: BLE001 无 Django 配置的独立脚本无法读取宿主版本时跳过版本比对
        return ""


def _manifest_problems(manifest: Any) -> list[Problem]:
    manifest_file = str(Path(manifest.root) / MANIFEST_FILENAME)
    return [
        Problem(
            code=item.code,
            message=item.message,
            package=item.package or manifest.id,
            module=item.module,
            path=item.path or manifest_file,
        )
        for item in validate_package_manifest(
            manifest,
            host_version=_current_host(),
            sdk_backend_version=PLUGIN_SDK_VERSION,
        )
    ]


def run_package_build_command(options: dict[str, Any]) -> CliResult:
    """``xadmin package build <package_dir> --output <file>``：构建确定性归档。"""

    raw_path = str(options.get("package_dir") or "")
    output = str(options.get("output") or "")
    if not output:
        return _build_failure([Problem(code="XADM-PKG-001", message="缺少 --output 输出路径", path=raw_path)])
    try:
        manifest = load_package_manifest(raw_path)
    except PackageManifestError as exc:
        return _build_failure([Problem(code=exc.code, message=str(exc), path=raw_path)])
    validation = _manifest_problems(manifest)
    if validation:
        return _build_failure(validation, manifest.id, manifest.version)
    target = Path(output)
    if target.exists() and not bool(options.get("force")):
        problem = Problem(
            code="XADM-PKG-421",
            message=f"输出路径已存在：{target}（使用 --force 覆盖）",
            package=manifest.id,
            path=str(target),
        )
        return _build_failure([problem], manifest.id, manifest.version)
    sign_raw = options.get("sign_key")
    sign_key = Path(str(sign_raw)) if sign_raw else None
    key_id_raw = options.get("key_id")
    key_id = str(key_id_raw).strip() if isinstance(key_id_raw, str) and key_id_raw.strip() else None
    frontend_raw = options.get("frontend_dir")
    frontend_dir = Path(str(frontend_raw)) if frontend_raw else None
    audit_option = options.get("audit")
    audit = None if audit_option is None else bool(audit_option)
    archive, problems = build_archive(
        manifest, sign_key=sign_key, key_id=key_id, frontend_dir=frontend_dir, audit=audit
    )
    if problems or archive is None:
        return _build_failure(problems, manifest.id, manifest.version)
    try:
        target.write_bytes(archive.data)
    except OSError as exc:
        problem = Problem(
            code="XADM-PKG-001",
            message=f"写入归档失败：{exc}",
            package=manifest.id,
            path=str(target),
        )
        return _build_failure([problem], manifest.id, manifest.version)
    payload = _build_payload(
        ok=True,
        package_id=manifest.id,
        version=manifest.version,
        output=str(target),
        files=archive.files,
        checksum=archive.checksum,
        signature=archive.signature,
        frontend=archive.frontend,
        frontend_files=archive.frontend_files,
        audit=archive.audit,
        warnings=list(archive.warnings),
    )
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.extend(
            [
                "[xadmin package build] 已生成离线包",
                f"  包：{manifest.id} {manifest.version}",
                f"  文件数：{archive.files}",
                f"  前端：{'是' if archive.frontend else '否'}（{archive.frontend_files} 个文件）",
                f"  签名：{archive.signature}",
                f"  校验和：{archive.checksum}",
                f"  输出：{target}",
            ]
        )
        for warning in archive.warnings:
            result.lines.append(f"  告警：{warning}")
    return result


def _verify_payload(verified: ArchiveVerifyResult) -> dict[str, Any]:
    return {
        "ok": not verified.problems,
        "package_id": verified.package_id,
        "version": verified.version,
        "files": verified.files,
        "frontend_files": verified.frontend_files,
        "checksums_ok": verified.checksums_ok,
        "signature": verified.signature,
        "signature_ok": verified.signature_ok,
        "signer_key_id": verified.signer_key_id,
        "problems": [problem_to_dict(problem) for problem in verified.problems],
    }


def run_package_verify_command(options: dict[str, Any]) -> CliResult:
    """``xadmin package verify <file> [--key <pubkey>] [--trusted-keys <dir>] [--host-version <ver>]``."""

    from devtools.services.trust_store import package_signature_policy, trusted_keys

    raw_path = str(options.get("file") or "")
    key_raw = options.get("key")
    key_path = Path(str(key_raw)) if key_raw else None
    trusted_raw = options.get("trusted_keys")
    trusted = trusted_keys(str(trusted_raw)) if trusted_raw else trusted_keys()
    host_raw = options.get("host_version")
    host_value = str(host_raw).strip() if isinstance(host_raw, str) and host_raw.strip() else None
    verified = verify_archive(
        Path(raw_path),
        key_path=key_path,
        trusted_keys=trusted,
        policy=package_signature_policy(),
        host_version=host_value,
    )
    ok = not verified.problems
    result = CliResult(payload=_verify_payload(verified), exit_code=0 if ok else 1)
    result.error_lines.extend(problems_to_error_lines(verified.problems))
    if not options.get("json_output") and ok:
        if verified.signature == "none":
            signature_text = "无"
        else:
            signer = f"，签发者 keyId={verified.signer_key_id}" if verified.signer_key_id else ""
            signature_text = f"ed25519（{'通过' if verified.signature_ok else '失败'}{signer}）"
        result.lines.extend(
            [
                f"[xadmin package verify] {raw_path}：通过",
                f"  包：{verified.package_id} {verified.version}",
                f"  文件数：{verified.files}",
                f"  校验和：{'一致' if verified.checksums_ok else '不一致'}",
                f"  签名：{signature_text}",
            ]
        )
    return result
