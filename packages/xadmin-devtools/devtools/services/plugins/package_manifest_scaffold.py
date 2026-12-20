#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""v2 包清单构造（``xadmin.json`` schemaVersion 2）与模板默认权限 / 沙箱声明。

从 :mod:`.package_scaffold` 按域拆出（文件行数门禁）：产物编排在 ``package_scaffold``，
清单字段与默认信任相关声明集中在这里。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from common.core.package import (
    MANIFEST_FILENAME,
    MANIFEST_SCHEMA_VERSION,
    BackendDeclaration,
    ContractsDeclaration,
    DataDeclaration,
    FrontendDeclaration,
    ModuleDeclaration,
    PackageManifest,
    RuntimeDeclaration,
    manifest_to_dict,
)
from common.plugin_sdk import PLUGIN_SDK_VERSION

from . import request as request_module
from .request import ScaffoldRequest
from .scaffold import STANDARD_ACTIONS, frontend_page_dir, sandbox_declaration, sandbox_declaration_payload

#: 前端 SDK 代次（与后端 ``PLUGIN_SDK_VERSION`` 对齐，见前端 SDK 协议）
FRONTEND_SDK_VERSION = "1"

#: 模板默认权限声明（最小权限原则；subprocess 通道不含 service.register）
RUNTIME_PERMISSIONS = ("extension.register", "event.subscribe")
#: 受信 inprocess 模板额外声明 `ctx.provide_service` 所需权限
INPROCESS_RUNTIME_PERMISSIONS = ("service.register", "extension.register", "event.subscribe")
WIDGET_PERMISSIONS = ("extension.register",)
FULLSTACK_RUNTIME_PERMISSIONS = ("extension.register",)
FULLSTACK_RUNTIME_CAPABILITIES = ("menus", "extensions", "frontend")
#: 需要显式输出沙箱声明的模板（adapter 只走宿主源码 Django app，不声明沙箱）
SANDBOX_TEMPLATES = frozenset({"backend", "fullstack", "fullstack-runtime", "widget"})


def sdk_backend_range(sdk_version: str = PLUGIN_SDK_VERSION) -> str:
    """后端 SDK 兼容区间：``>=<当前>,<<下一主版本>``（当前 ``1`` → ``>=1,<2``）。"""

    major = sdk_version.split(".", 1)[0]
    if not major.isdigit():
        return f">={sdk_version}"
    return f">={sdk_version},<{int(major) + 1}"


def _base_manifest_kwargs(request: ScaffoldRequest) -> dict[str, Any]:
    names = request.names
    return {
        "id": names.package,
        "name": names.display_name,
        "version": request_module.PLUGIN_VERSION,
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "kind": "third-party",
        "description": f"{names.display_name}：xadmin 插件",
        "host": request.host,
        "sdk_backend": sdk_backend_range(),
        "requires": (),
        "contracts": ContractsDeclaration(),
    }


def _module_menus(request: ScaffoldRequest) -> tuple[str, ...]:
    """模块声明的菜单根：与种子实际生成的菜单保持一致（无前端页时不声明打不开的页面菜单）。"""

    names = request.names
    if frontend_page_dir(request) is not None:
        return (names.component,)
    if request.with_demo_model:
        return tuple(f"{action}:{names.component}" for action, _, _ in STANDARD_ACTIONS)
    return ()


def _runtime_module(request: ScaffoldRequest) -> tuple[ModuleDeclaration, ...]:
    names = request.names
    return (
        ModuleDeclaration(
            id=names.package,
            name=names.display_name,
            level="optional",
            owner=names.package,
            menus=_module_menus(request),
            routes=(f"^/api/{names.package}/",),
        ),
    )


def _runtime_permissions(request: ScaffoldRequest) -> tuple[str, ...]:
    return INPROCESS_RUNTIME_PERMISSIONS if request.trusted_inprocess else RUNTIME_PERMISSIONS


def build_package_manifest(request: ScaffoldRequest) -> PackageManifest:
    """按数据结构 §1.1 生成 v2 ``xadmin.json`` 清单（字段与 ``PackageManifest`` 同源）。"""

    names = request.names
    template = request.template
    kwargs = _base_manifest_kwargs(request)
    if template == "adapter":
        return PackageManifest(
            **kwargs,
            sdk_frontend="",
            modules=(),
            backend=BackendDeclaration(apps=(names.package,), settings_schema=""),
            frontend=FrontendDeclaration(),
            seeds=(),
            data=DataDeclaration(),
        )
    if template == "widget":
        return PackageManifest(
            **kwargs,
            sdk_frontend=f"^{FRONTEND_SDK_VERSION}",
            modules=(),
            backend=BackendDeclaration(settings_schema=""),
            frontend=FrontendDeclaration(
                package="",
                mode="bundled",
                i18n=names.locale_name,
                contributions="",
                extensions=names.frontend_dir,
            ),
            seeds=(),
            data=DataDeclaration(),
            permissions=WIDGET_PERMISSIONS,
            sandbox=sandbox_declaration(request),
        )
    extensions = names.frontend_dir if request.with_frontend else ""
    if template == "fullstack-runtime":
        apps = (names.package,) if request.with_demo_model else ()
        return PackageManifest(
            **kwargs,
            sdk_frontend=f"^{FRONTEND_SDK_VERSION}",
            modules=_runtime_module(request),
            backend=BackendDeclaration(apps=apps, settings_schema=""),
            frontend=FrontendDeclaration(
                package="",
                mode="runtime",
                i18n=names.locale_name,
                contributions="",
                extensions=names.frontend_dir,
            ),
            seeds=("seeds",),
            data=DataDeclaration(),
            permissions=FULLSTACK_RUNTIME_PERMISSIONS,
            sandbox=sandbox_declaration(request),
            runtime=RuntimeDeclaration(capabilities=FULLSTACK_RUNTIME_CAPABILITIES),
        )
    if template in ("backend", "fullstack"):
        return PackageManifest(
            **kwargs,
            sdk_frontend=f"^{FRONTEND_SDK_VERSION}" if request.with_frontend else "",
            modules=_runtime_module(request),
            backend=BackendDeclaration(apps=(names.package,), settings_schema=""),
            frontend=FrontendDeclaration(
                package="",
                mode="bundled",
                i18n=names.locale_name,
                contributions="",
                extensions=extensions,
            ),
            seeds=("seeds",),
            data=DataDeclaration(),
            permissions=_runtime_permissions(request),
            sandbox=sandbox_declaration(request),
        )
    return PackageManifest(
        **kwargs,
        sdk_frontend=f"^{FRONTEND_SDK_VERSION}",
        modules=_runtime_module(request),
        backend=BackendDeclaration(apps=(names.package,), settings_schema=""),
        frontend=FrontendDeclaration(
            package="",
            mode="bundled",
            i18n=names.locale_name,
            contributions="",
            extensions=extensions,
        ),
        seeds=("seeds",),
        data=DataDeclaration(),
    )


def manifest_payload(request: ScaffoldRequest, manifest: PackageManifest) -> dict[str, Any]:
    """写入 / 输出的清单字典：模板显式携带默认沙箱声明（``manifest_to_dict`` 为稀疏形式）。"""

    data: dict[str, Any] = manifest_to_dict(manifest)
    if request.template in SANDBOX_TEMPLATES:
        data["sandbox"] = sandbox_declaration_payload(request)
    return data


def manifest_path(request: ScaffoldRequest) -> Path:
    """包内 v2 清单路径（与 ``apps.py`` 同级）。"""

    return request.package_root / request.names.package / str(MANIFEST_FILENAME)


__all__ = [
    "FRONTEND_SDK_VERSION",
    "INPROCESS_RUNTIME_PERMISSIONS",
    "RUNTIME_PERMISSIONS",
    "WIDGET_PERMISSIONS",
    "FULLSTACK_RUNTIME_PERMISSIONS",
    "FULLSTACK_RUNTIME_CAPABILITIES",
    "SANDBOX_TEMPLATES",
    "build_package_manifest",
    "manifest_payload",
    "manifest_path",
    "sdk_backend_range",
]
