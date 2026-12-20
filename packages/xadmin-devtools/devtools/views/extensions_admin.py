#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""runtime 扩展托管 HTTP 管理端点（与 ``xadmin extension`` CLI 能力对齐）.

路由（无尾斜杠，统一挂在 ``/api/xadmin/extensions-admin`` 下）：

- ``GET  /api/xadmin/extensions-admin`` 列出已安装扩展（id / 版本 / 路径 / 布局 / 信任状态）；
- ``POST /api/xadmin/extensions-admin/install`` 上传 zip 归档校验并原子安装（可选 ``force``）；
- ``POST /api/xadmin/extensions-admin/remove`` 移除指定版本或该 id 全部扩展。

鉴权：走项目默认 DRF 权限链（``IsAuthenticated`` + 菜单权限点），权限点由
``system/seeds/menu.json`` 手工维护在 ``SystemCodeGen`` 页面下（``api/xadmin/extensions-admin``
不在 ``PERMISSION_SHOW_PREFIX`` 的自动生成面内）；上传落盘到独立临时目录并随请求结束清理。
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from django.conf import settings
from django.utils.translation import gettext_lazy as _
from drf_spectacular.plumbing import build_basic_type, build_object_type
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiRequest, extend_schema
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.routers import SimpleRouter

from common.core.package import Problem
from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema
from devtools.services import trust_store
from devtools.services.extensions_archive import extract_extension_archive, locate_built_extension_dir
from devtools.services.extensions_install import (
    ExtensionInstallResult,
    install_built_extension,
    list_installed_extensions,
    remove_extension,
)
from devtools.services.extensions_package import ExtensionVerifyResult, verify_built_extension
from devtools.services.extensions_store import EXTENSIONS_DIR_NAME
from devtools.services.extensions_trust import SIGNATURE_STATUS_UNSIGNED
from devtools.services.plugin_audit import record_extension_audit
from devtools.services.plugin_runtime_store import problem_dict
from devtools.views.plugin_runtime_upload import UploadRejected, save_uploaded_archive

__all__ = ["ExtensionAdminViewSet", "router", "urlpatterns"]

#: 上传请求校验失败（缺文件 / 过大 / 空文件）使用的通用问题码
UPLOAD_PROBLEM_CODE = "XADM-PKG-001"
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})

_ARCHIVE_FILE_PROPERTY = {"file": build_basic_type(OpenApiTypes.BINARY)}
_INSTALL_REQUEST = OpenApiRequest(
    build_object_type(
        properties={
            **_ARCHIVE_FILE_PROPERTY,
            "force": build_basic_type(OpenApiTypes.BOOL),
        },
        required=["file"],
    )
)
_REMOVE_REQUEST = OpenApiRequest(
    build_object_type(
        properties={
            "id": build_basic_type(OpenApiTypes.STR),
            "version": build_basic_type(OpenApiTypes.STR),
        },
        required=["id"],
    )
)


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in _TRUE_VALUES


def _extensions_dir() -> Path:
    return Path(str(settings.BASE_DIR)) / EXTENSIONS_DIR_NAME


def _failure_codes(payload: dict[str, Any]) -> set[str]:
    return {str(item.get("code") or "") for item in payload.get("problems") or [] if isinstance(item, dict)}


def _failure_status(payload: dict[str, Any]) -> int:
    """问题码 → HTTP 状态：未找到 404、冲突 / 写入失败 409，其余（401/402/403）按请求失败 400。"""

    codes = _failure_codes(payload)
    if "XADM-PKG-301" in codes:
        return 404
    if codes & {"XADM-PKG-409", "XADM-PKG-428"}:
        return 409
    return 400


def _failure_detail(payload: dict[str, Any]) -> str:
    error = str(payload.get("error") or "").strip()
    if error:
        return error
    for item in payload.get("problems") or []:
        if isinstance(item, dict) and item.get("message"):
            return str(item["message"])
    return str(_("Operation failed"))


def _operation_response(payload: dict[str, Any]) -> Response:
    if payload.get("ok"):
        return ApiResponse(data=payload)
    return ApiResponse(
        code=1001,
        detail=_failure_detail(payload),
        data=payload,
        status=_failure_status(payload),
    )


def _upload_rejection_response(rejected: UploadRejected) -> Response:
    payload = {
        "ok": False,
        "error": rejected.detail,
        "problems": [{"code": UPLOAD_PROBLEM_CODE, "message": rejected.detail}],
    }
    return ApiResponse(code=1001, detail=rejected.detail, data=payload, status=rejected.status)


def _install_payload(result: ExtensionInstallResult, extensions_dir: Path) -> dict[str, Any]:
    return {
        "ok": result.ok,
        "action": "install",
        "id": result.extension_id,
        "version": result.version,
        "path": result.path,
        "manifest_path": result.manifest_path,
        "dir": str(extensions_dir),
        "trust": result.trust,
        "signed": result.signed,
        "policy": result.policy,
        "warnings": list(result.warnings),
        "problems": [problem_dict(item) for item in result.problems],
    }


def _install_failure_payload(
    problem: Problem, extensions_dir: Path, policy: str, *, extension_id: str = "", version: str = ""
) -> dict[str, Any]:
    return {
        "ok": False,
        "action": "install",
        "id": extension_id,
        "version": version,
        "path": "",
        "manifest_path": "",
        "dir": str(extensions_dir),
        "trust": SIGNATURE_STATUS_UNSIGNED,
        "signed": False,
        "policy": policy,
        "warnings": [],
        "problems": [problem_dict(problem)],
    }


def _verify_failure_payload(verified: ExtensionVerifyResult, extensions_dir: Path) -> dict[str, Any]:
    return {
        "ok": False,
        "action": "install",
        "id": verified.extension_id,
        "version": verified.version,
        "path": "",
        "manifest_path": str(verified.manifest_path),
        "dir": str(extensions_dir),
        "trust": verified.trust,
        "signed": verified.signed,
        "policy": verified.policy,
        "warnings": list(verified.warnings),
        "problems": [problem_dict(item) for item in verified.problems],
    }


def _audit_extension(
    request: Any,
    action: str,
    extension_id: str = "",
    *,
    version: str = "",
    ok: bool = True,
    error: str = "",
    detail: dict[str, Any] | None = None,
) -> None:
    record_extension_audit(
        action,
        extension_id,
        version=version,
        ok=ok,
        error=error,
        detail={"source": "http", **(detail or {})},
        actor=getattr(request, "user", None),
    )


class ExtensionAdminViewSet(viewsets.ViewSet):
    """运行时扩展管理

    runtime 扩展已安装清单查询、zip 归档上传安装与移除。
    """

    @extend_schema(responses=get_default_response_schema())
    def list(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """运行时扩展列表

        只读扫描扩展目录（版本化 + 一级兼容布局），返回条目、数量与目录。
        """
        extensions_dir = _extensions_dir()
        entries = list_installed_extensions(extensions_dir)
        payload = {
            "ok": True,
            "dir": str(extensions_dir),
            "count": len(entries),
            "extensions": entries,
            "problems": [],
        }
        return ApiResponse(data=payload)

    @extend_schema(request=_INSTALL_REQUEST, responses=get_default_response_schema())
    @action(  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
        methods=["post"],
        detail=False,
        url_path="install",
        parser_classes=(MultiPartParser,),
    )
    def install(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """安装运行时扩展

        ``multipart/form-data`` 上传 ``file``（zip 归档，默认上限 20 MB）：安全解包到
        临时目录 → 定位构建产物 → 清单 / 哈希 / 签名策略校验 → 原子安装到
        ``<BASE_DIR>/extensions/<id>/<version>/``；同版本已存在且未传 ``force=true``
        返回 409（``XADM-PKG-409``）。
        """
        uploaded = request.FILES.get("file")
        if uploaded is None:
            detail = _("No file uploaded")
            _audit_extension(
                request, "extension-install", ok=False, error=str(detail), detail={"dir": str(_extensions_dir())}
            )
            return _upload_rejection_response(UploadRejected(detail, status=400))
        data = request.data or {}
        extensions_dir = _extensions_dir()
        keys = trust_store.trusted_keys()
        policy = trust_store.package_signature_policy()
        with tempfile.TemporaryDirectory(prefix="xadmin-extension-upload-") as temp_dir:
            root = Path(temp_dir)
            try:
                archive_path = save_uploaded_archive(uploaded, root)
            except UploadRejected as rejected:
                _audit_extension(
                    request, "extension-install", ok=False, error=rejected.detail, detail={"dir": str(extensions_dir)}
                )
                return _upload_rejection_response(rejected)
            extract_root = root / "extract"
            problem = extract_extension_archive(archive_path, extract_root)
            if problem is not None:
                payload = _install_failure_payload(problem, extensions_dir, policy)
                _audit_extension(
                    request,
                    "extension-install",
                    ok=False,
                    error=problem.message,
                    detail={"dir": str(extensions_dir), "code": problem.code},
                )
                return _operation_response(payload)
            built_dir = locate_built_extension_dir(extract_root)
            if built_dir is None:
                missing = Problem(
                    code="XADM-PKG-401",
                    message="归档中未找到唯一的 runtime 扩展清单",
                    path=str(archive_path),
                )
                payload = _install_failure_payload(missing, extensions_dir, policy)
                _audit_extension(
                    request,
                    "extension-install",
                    ok=False,
                    error=missing.message,
                    detail={"dir": str(extensions_dir), "code": missing.code},
                )
                return _operation_response(payload)
            verified = verify_built_extension(built_dir, trusted_keys=keys, policy=policy)
            if not verified.ok:
                detail = {
                    "dir": str(extensions_dir),
                    "trust": verified.trust,
                    "signed": verified.signed,
                    "policy": verified.policy,
                    "problems": [problem_dict(item) for item in verified.problems],
                }
                _audit_extension(
                    request,
                    "extension-install",
                    verified.extension_id,
                    version=verified.version,
                    ok=False,
                    error=verified.problems[0].message if verified.problems else "",
                    detail=detail,
                )
                return _operation_response(_verify_failure_payload(verified, extensions_dir))
            result = install_built_extension(
                built_dir,
                extensions_dir=extensions_dir,
                force=_as_bool(data.get("force")),
                trusted_keys=keys,
                policy=policy,
            )
            detail = {
                "dir": str(extensions_dir),
                "path": result.path,
                "trust": result.trust,
                "signed": result.signed,
                "policy": result.policy,
                "warnings": list(result.warnings),
                "problems": [problem_dict(item) for item in result.problems],
            }
            _audit_extension(
                request,
                "extension-install",
                result.extension_id,
                version=result.version,
                ok=result.ok,
                error=result.problems[0].message if result.problems else "",
                detail=detail,
            )
            return _operation_response(_install_payload(result, extensions_dir))

    @extend_schema(request=_REMOVE_REQUEST, responses=get_default_response_schema())
    @action(  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
        methods=["post"],
        detail=False,
        url_path="remove",
    )
    def remove(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """移除运行时扩展

        JSON 请求体 ``{"id": "<extension_id>", "version": "<可选版本>"}``：指定版本只移除
        该版本，省略版本移除该 id 全部版本；不存在返回 404（``XADM-PKG-301``），
        成功返回被移除路径列表。
        """
        data = request.data or {}
        extension_id = str(data.get("id") or "").strip()
        raw_version = data.get("version")
        if raw_version is None:
            version: str | None = None
        elif isinstance(raw_version, str):
            version = raw_version.strip() or None
        else:
            version = str(raw_version)
        extensions_dir = _extensions_dir()
        result = remove_extension(extension_id, extensions_dir=extensions_dir, version=version)
        _audit_extension(
            request,
            "extension-remove",
            result.extension_id,
            version=result.version,
            ok=result.ok,
            error=result.problems[0].message if result.problems else "",
            detail={
                "dir": str(extensions_dir),
                "path": result.path,
                "removed": list(result.removed),
                "problems": [problem_dict(item) for item in result.problems],
            },
        )
        payload = {
            "ok": result.ok,
            "action": "remove",
            "id": result.extension_id,
            "version": result.version,
            "path": result.path,
            "removed": list(result.removed),
            "dir": str(extensions_dir),
            "problems": [problem_dict(item) for item in result.problems],
        }
        return _operation_response(payload)


router = SimpleRouter(False)
router.register("extensions-admin", ExtensionAdminViewSet, basename="extension_admin")
urlpatterns = router.urls
