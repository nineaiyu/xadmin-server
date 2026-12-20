#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""runtime 扩展远端发布：本地校验 / 打包 / multipart 上传（CLI ``extension pack|publish`` 共用）.

打包布局 ``<id>/<version>/...`` 与 HTTP ``POST /api/xadmin/extensions-admin/install``
约定一致；上传使用标准库 ``urllib.request``，网络与响应解析集中在本模块，
:func:`send_extension_archive` 为可注入函数便于单测替换。本地网络 / 响应失败问题码
``XADM-PKG-437``（远端返回的问题码原样保留）。
"""

from __future__ import annotations

import http.client
import json
import tempfile
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from common.core.package import Problem
from devtools.services import trust_store
from devtools.services.extensions_archive import write_extension_zip
from devtools.services.extensions_package import verify_built_extension

#: 远端扩展安装端点路径（相对站点根地址）
PUBLISH_ENDPOINT_PATH = "/api/xadmin/extensions-admin/install"
DEFAULT_TIMEOUT_SECONDS = 60
NETWORK_PROBLEM_CODE = "XADM-PKG-437"
_UPLOAD_PROBLEM_CODE = "XADM-PKG-001"


@dataclass(frozen=True)
class ExtensionPackResult:
    """扩展打包结果（校验失败时不写出 zip，``problems`` 携带问题码）。"""

    ok: bool
    extension_id: str
    version: str
    built_dir: str
    output: str
    files: int
    signed: bool
    trust: str
    policy: str
    warnings: tuple[str, ...]
    problems: tuple[Problem, ...]


@dataclass(frozen=True)
class ExtensionPublishResult:
    """扩展远端发布结果（本地打包 + 上传响应解析后的结构化结论）。"""

    ok: bool
    extension_id: str
    version: str
    url: str
    status: int
    path: str
    trust: str
    signed: bool
    policy: str
    warnings: tuple[str, ...]
    problems: tuple[Problem, ...]
    response: dict[str, Any]


def pack_extension(
    built_dir: str | Path,
    output: str | Path,
    *,
    trusted_keys: Any = None,
    policy: str | None = None,
) -> ExtensionPackResult:
    """校验构建产物后打包为 zip（``<id>/<version>/...`` 布局）。"""

    verified = verify_built_extension(built_dir, trusted_keys=trusted_keys, policy=policy)
    output_text = str(output or "")
    if not verified.ok:
        return ExtensionPackResult(
            False,
            verified.extension_id,
            verified.version,
            str(verified.built_dir),
            output_text,
            0,
            verified.signed,
            verified.trust,
            verified.policy,
            verified.warnings,
            verified.problems,
        )
    if not output_text.strip():
        problem = Problem(code=_UPLOAD_PROBLEM_CODE, message="缺少 --output 输出路径", package=verified.extension_id)
        return ExtensionPackResult(
            False,
            verified.extension_id,
            verified.version,
            str(verified.built_dir),
            "",
            0,
            verified.signed,
            verified.trust,
            verified.policy,
            verified.warnings,
            (problem,),
        )
    write_problem = write_extension_zip(
        verified.built_dir,
        extension_id=verified.extension_id,
        version=verified.version,
        files=verified.files,
        output=output_text,
    )
    if write_problem is not None:
        return ExtensionPackResult(
            False,
            verified.extension_id,
            verified.version,
            str(verified.built_dir),
            output_text,
            0,
            verified.signed,
            verified.trust,
            verified.policy,
            verified.warnings,
            (write_problem,),
        )
    return ExtensionPackResult(
        True,
        verified.extension_id,
        verified.version,
        str(verified.built_dir),
        output_text,
        len(verified.files) + 1,
        verified.signed,
        verified.trust,
        verified.policy,
        verified.warnings,
        (),
    )


def _encode_multipart(
    fields: Mapping[str, str],
    file_field: str,
    filename: str,
    data: bytes,
    *,
    content_type: str = "application/zip",
) -> tuple[bytes, str]:
    boundary = f"----xadmin-extension-{uuid.uuid4().hex}"
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    header = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode()
    parts.append(header + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _decode_response(raw: bytes, status: int) -> dict[str, Any]:
    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else None
    except (UnicodeDecodeError, ValueError):
        parsed = None
    if isinstance(parsed, dict):
        return parsed
    return {
        "ok": False,
        "detail": f"HTTP {status}",
        "problems": [{"code": NETWORK_PROBLEM_CODE, "message": f"远端返回非 JSON 响应（HTTP {status}）"}],
    }


def send_extension_archive(
    *,
    url: str,
    token: str,
    archive_path: str | Path,
    force: bool = False,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[int, dict[str, Any]]:
    """POST 扩展 zip 到远端安装端点，返回 ``(http_status, response_json)``."""

    archive = Path(archive_path)
    data = archive.read_bytes()
    body, content_type = _encode_multipart(
        {"force": "true" if force else "false"},
        "file",
        archive.name,
        data,
    )
    target = f"{str(url).rstrip('/')}{PUBLISH_ENDPOINT_PATH}"
    request = urllib.request.Request(
        target,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": content_type,
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", None) or response.getcode() or 0)
            raw = response.read()
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        raw = exc.read()
    return status, _decode_response(raw, status)


def _problem_from_dict(item: Mapping[str, Any]) -> Problem:
    return Problem(
        code=str(item.get("code") or NETWORK_PROBLEM_CODE),
        message=str(item.get("message") or ""),
        package=str(item.get("package") or ""),
        path=str(item.get("path") or ""),
    )


def _payload_problems(payload: Mapping[str, Any]) -> tuple[Problem, ...]:
    items = payload.get("problems")
    if not isinstance(items, list):
        return ()
    return tuple(_problem_from_dict(item) for item in items if isinstance(item, Mapping))


def _unwrap_payload(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """兼容统一响应壳：业务载荷在 ``data`` 下时取出内层，平铺载荷原样返回。"""

    inner = payload.get("data")
    if isinstance(inner, Mapping) and any(key in inner for key in ("ok", "problems", "id")):
        return inner
    return payload


def _resolved_policy(policy: str | None) -> str:
    if policy is None:
        return trust_store.package_signature_policy()
    return trust_store.normalize_signature_policy(policy)


def _publish_input_failure(problem: Problem, url: str, policy: str | None) -> ExtensionPublishResult:
    return ExtensionPublishResult(
        ok=False,
        extension_id="",
        version="",
        url=url,
        status=0,
        path="",
        trust="unsigned",
        signed=False,
        policy=_resolved_policy(policy),
        warnings=(),
        problems=(problem,),
        response={},
    )


def publish_extension(
    built_dir: str | Path,
    *,
    url: str,
    token: str,
    force: bool = False,
    trusted_keys: Any = None,
    policy: str | None = None,
    sender: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> ExtensionPublishResult:
    """本地校验打包后上传到远端安装端点，返回结构化发布结果。"""

    base_url = str(url or "").strip()
    bearer = str(token or "").strip()
    if not base_url:
        return _publish_input_failure(
            Problem(code=_UPLOAD_PROBLEM_CODE, message="缺少 --url 远端站点地址"), base_url, policy
        )
    if not bearer:
        return _publish_input_failure(
            Problem(code=_UPLOAD_PROBLEM_CODE, message="缺少 --token 访问令牌"), base_url, policy
        )
    with tempfile.TemporaryDirectory(prefix="xadmin-extension-publish-") as temp_dir:
        output = Path(temp_dir) / "extension.zip"
        packed = pack_extension(built_dir, output, trusted_keys=trusted_keys, policy=policy)
        if not packed.ok:
            return ExtensionPublishResult(
                False,
                packed.extension_id,
                packed.version,
                base_url,
                0,
                "",
                packed.trust,
                packed.signed,
                packed.policy,
                packed.warnings,
                packed.problems,
                {},
            )
        send = sender or send_extension_archive
        try:
            status, payload = send(url=base_url, token=bearer, archive_path=output, force=force)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            problem = Problem(code=NETWORK_PROBLEM_CODE, message=f"发布请求失败：{exc}", package=packed.extension_id)
            return ExtensionPublishResult(
                False,
                packed.extension_id,
                packed.version,
                base_url,
                0,
                "",
                packed.trust,
                packed.signed,
                packed.policy,
                packed.warnings,
                (problem,),
                {},
            )
        if not isinstance(payload, dict):
            payload = {
                "ok": False,
                "problems": [{"code": NETWORK_PROBLEM_CODE, "message": "远端响应不是 JSON 对象"}],
            }
        inner = _unwrap_payload(payload)
        envelope_code = payload.get("code")
        code_ok = envelope_code is None or str(envelope_code) == "1000"
        server_ok = bool(inner.get("ok")) and 200 <= int(status) < 300 and code_ok
        problems = _payload_problems(inner)
        if not server_ok and not problems:
            detail = str(
                inner.get("detail") or payload.get("detail") or inner.get("error") or f"远端安装失败（HTTP {status}）"
            )
            problems = (Problem(code=NETWORK_PROBLEM_CODE, message=detail, package=packed.extension_id),)
        return ExtensionPublishResult(
            ok=server_ok,
            extension_id=str(inner.get("id") or packed.extension_id),
            version=str(inner.get("version") or packed.version),
            url=base_url,
            status=int(status),
            path=str(inner.get("path") or ""),
            trust=str(inner.get("trust") or packed.trust),
            signed=bool(inner.get("signed", packed.signed)),
            policy=str(inner.get("policy") or packed.policy),
            warnings=tuple(str(item) for item in (inner.get("warnings") or [])),
            problems=problems,
            response=payload,
        )
