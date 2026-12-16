#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""v2 包脚手架：生成 ``xadmin.json``（schemaVersion 2）清单的插件骨架。

复用 :mod:`.request` / :mod:`.rendering` / :mod:`.scaffold` 的命名归一、占位符上下文与
既有后端模板（apps / config / modules / 模型 / 序列化器 / 视图 / 路由 / 迁移 / 种子 /
前端扩展页），仅替换与清单强相关的产物：分发根 ``pyproject.toml`` / ``README.md``、
包内 ``xadmin.json``（由 ``common.core.package.PackageManifest`` 经 ``manifest_to_dict``
生成）、``__init__.py`` 与冒烟测试，并追加前端扩展词条 ``locales/{zh-CN,en}.yaml``。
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
    PackageManifestError,
    Problem,
    SandboxDeclaration,
    host_version,
    load_package_manifest,
    manifest_to_dict,
    validate_package_manifest,
)
from common.plugin_sdk import PLUGIN_SDK_VERSION

from .package_templates import (
    LOCALE_EN_TEMPLATE,
    LOCALE_ZH_TEMPLATE,
    PACKAGE_INIT_V2_TEMPLATE,
    PYPROJECT_V2_TEMPLATE,
    README_V2_TEMPLATE,
    TESTS_V2_TEMPLATE,
)
from .rendering import dump_json, readme_context, render, template_context, with_imports
from .request import PLUGIN_VERSION, Artifact, ScaffoldRequest
from .scaffold import _model_files, _seed_files, frontend_page_dir
from .templates_backend import (
    APPS_TEMPLATE,
    CONFIG_TEMPLATE,
    MODULES_TEMPLATE,
)
from .templates_frontend import API_TEMPLATE, HOOK_TEMPLATE, INDEX_TEMPLATE
from .templates_runtime import (
    ADAPTER_README_TEMPLATE,
    ADAPTER_TEMPLATE,
    ADAPTER_TESTS_TEMPLATE,
    APPS_ADAPTER_TEMPLATE,
    PLUGIN_ENTRY_TEMPLATE,
    RUNTIME_README_TEMPLATE,
    WIDGET_BACKEND_TESTS_TEMPLATE,
    WIDGET_COMPONENT_TEMPLATE,
    WIDGET_FRONTEND_README_TEMPLATE,
    WIDGET_INDEX_TEMPLATE,
    WIDGET_README_TEMPLATE,
    WIDGET_STYLE_TEMPLATE,
)

__all__ = [
    "FRONTEND_SDK_VERSION",
    "build_package_manifest",
    "check_manifest",
    "manifest_path",
    "manifest_payload",
    "package_artifacts",
    "sdk_backend_range",
    "verify_written_manifest",
]

#: 前端 SDK 代次（与后端 ``PLUGIN_SDK_VERSION`` 对齐，见前端 SDK 协议）
FRONTEND_SDK_VERSION = "1"

#: 模板默认权限声明（最小权限原则）
RUNTIME_PERMISSIONS = ("service.register", "extension.register", "event.subscribe")
ADAPTER_PERMISSIONS = ("capability.register", "extension.register")
WIDGET_PERMISSIONS = ("extension.register",)
#: 模板显式写入 xadmin.json 的默认沙箱声明
DEFAULT_SANDBOX_DECLARATION: dict[str, Any] = {"mode": "inprocess", "timeoutMs": 5000, "maxConcurrency": 4}
#: 需要显式输出沙箱声明的模板
SANDBOX_TEMPLATES = frozenset({"backend", "fullstack", "adapter", "widget"})
_DEFAULT_SANDBOX = SandboxDeclaration(mode="inprocess", timeout_ms=5000, max_concurrency=4)


# --------------------------------------------------------------------- 清单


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
        "version": PLUGIN_VERSION,
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "kind": "third-party",
        "description": f"{names.display_name}：xadmin 插件",
        "host": request.host,
        "sdk_backend": sdk_backend_range(),
        "requires": (),
        "contracts": ContractsDeclaration(),
    }


def _runtime_module(request: ScaffoldRequest) -> tuple[ModuleDeclaration, ...]:
    names = request.names
    return (
        ModuleDeclaration(
            id=names.package,
            name=names.display_name,
            level="optional",
            owner=names.package,
            menus=(names.component,),
            routes=(f"^/api/{names.package}/",),
        ),
    )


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
            permissions=ADAPTER_PERMISSIONS,
            sandbox=_DEFAULT_SANDBOX,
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
            sandbox=_DEFAULT_SANDBOX,
        )
    extensions = names.frontend_dir if request.with_frontend else ""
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
            permissions=RUNTIME_PERMISSIONS,
            sandbox=_DEFAULT_SANDBOX,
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

    data = manifest_to_dict(manifest)
    if request.template in SANDBOX_TEMPLATES:
        data["sandbox"] = dict(DEFAULT_SANDBOX_DECLARATION)
    return data


def manifest_path(request: ScaffoldRequest) -> Path:
    """包内 v2 清单路径（与 ``apps.py`` 同级）。"""

    return request.package_root / request.names.package / str(MANIFEST_FILENAME)


# --------------------------------------------------------------------- 产物


def package_artifacts(request: ScaffoldRequest) -> list[Artifact]:
    """全部 v2 产物（分发根 + 后端包 / 种子 + 可选前端扩展页），路径均为绝对路径。"""

    template = request.template
    if template == "adapter":
        files = _adapter_artifacts(request)
    elif template == "widget":
        files = _widget_artifacts(request)
    elif template in ("backend", "fullstack"):
        files = (
            _distribution_files(request)
            + _backend_files(request)
            + _runtime_entry_files(request)
            + _seed_files(request)
            + _frontend_files(request)
        )
    else:
        files = _distribution_files(request) + _backend_files(request) + _seed_files(request) + _frontend_files(request)
    return [Artifact(path=path, content=content) for path, content in files]


_README_TEMPLATES = {
    "backend": RUNTIME_README_TEMPLATE,
    "fullstack": RUNTIME_README_TEMPLATE,
    "adapter": ADAPTER_README_TEMPLATE,
    "widget": WIDGET_README_TEMPLATE,
}


def _distribution_files(request: ScaffoldRequest) -> list[tuple[Path, str]]:
    ctx = template_context(request)
    page_dir = frontend_page_dir(request)
    readme_template = _README_TEMPLATES.get(request.template, README_V2_TEMPLATE)
    return [
        (request.package_root / "pyproject.toml", render(PYPROJECT_V2_TEMPLATE, ctx)),
        (
            request.package_root / "README.md",
            render(readme_template, readme_context(request, page_dir)),
        ),
    ]


def _runtime_entry_files(request: ScaffoldRequest) -> list[tuple[Path, str]]:
    package = request.package_root / request.names.package
    ctx = with_imports(template_context(request), ["from typing import Any"], [])
    return [(package / "plugin.py", render(PLUGIN_ENTRY_TEMPLATE, ctx))]


def _adapter_artifacts(request: ScaffoldRequest) -> list[tuple[Path, str]]:
    names = request.names
    ctx = template_context(request)
    package = request.package_root / names.package
    manifest = build_package_manifest(request)
    return [
        (request.package_root / "pyproject.toml", render(PYPROJECT_V2_TEMPLATE, ctx)),
        (request.package_root / "README.md", render(ADAPTER_README_TEMPLATE, readme_context(request, None))),
        (
            package / "__init__.py",
            render(PACKAGE_INIT_V2_TEMPLATE, with_imports(ctx, [], ["from pathlib import Path"])),
        ),
        (package / MANIFEST_FILENAME, dump_json(manifest_payload(request, manifest))),
        (
            package / "apps.py",
            render(
                APPS_ADAPTER_TEMPLATE,
                with_imports(
                    ctx,
                    ["from django.apps import AppConfig"],
                    [f"from {names.package}.adapter import register_adapter"],
                ),
            ),
        ),
        (
            package / "adapter.py",
            render(
                ADAPTER_TEMPLATE,
                with_imports(ctx, ["from typing import Any"], ["from common.plugin_sdk import register_capability"]),
            ),
        ),
        (package / "tests" / "test_plugin_smoke.py", render(ADAPTER_TESTS_TEMPLATE, ctx)),
    ]


def _widget_artifacts(request: ScaffoldRequest) -> list[tuple[Path, str]]:
    names = request.names
    ctx = template_context(request)
    package = request.package_root / names.package
    manifest = build_package_manifest(request)
    page_dir = frontend_page_dir(request)
    if page_dir is None:  # 调用方（package create）预先校验，缺失前端根时不会走到这里
        return []
    return [
        (request.package_root / "pyproject.toml", render(PYPROJECT_V2_TEMPLATE, ctx)),
        (request.package_root / "README.md", render(WIDGET_README_TEMPLATE, readme_context(request, page_dir))),
        (
            package / "__init__.py",
            render(PACKAGE_INIT_V2_TEMPLATE, with_imports(ctx, [], ["from pathlib import Path"])),
        ),
        (package / MANIFEST_FILENAME, dump_json(manifest_payload(request, manifest))),
        (package / "tests" / "test_plugin_smoke.py", render(WIDGET_BACKEND_TESTS_TEMPLATE, ctx)),
        (page_dir / "index.ts", render(WIDGET_INDEX_TEMPLATE, ctx)),
        (page_dir / "Widget.vue", render(WIDGET_COMPONENT_TEMPLATE, ctx)),
        (page_dir / "style.css", render(WIDGET_STYLE_TEMPLATE, ctx)),
        (page_dir / "README.md", render(WIDGET_FRONTEND_README_TEMPLATE, ctx)),
        (page_dir / "locales" / "zh-CN.yaml", render(LOCALE_ZH_TEMPLATE, ctx)),
        (page_dir / "locales" / "en.yaml", render(LOCALE_EN_TEMPLATE, ctx)),
    ]


def _backend_files(request: ScaffoldRequest) -> list[tuple[Path, str]]:
    names = request.names
    ctx = template_context(request)
    package = request.package_root / names.package
    manifest = build_package_manifest(request)
    files: list[tuple[Path, str]] = [
        (
            package / "__init__.py",
            render(PACKAGE_INIT_V2_TEMPLATE, with_imports(ctx, [], ["from pathlib import Path"])),
        ),
        (package / MANIFEST_FILENAME, dump_json(manifest_payload(request, manifest))),
        (
            package / "apps.py",
            render(APPS_TEMPLATE, with_imports(ctx, ["from django.apps import AppConfig"], [])),
        ),
        (
            package / "config.py",
            render(CONFIG_TEMPLATE, with_imports(ctx, ["from django.urls import include, path"], [])),
        ),
        (
            package / "modules.py",
            render(MODULES_TEMPLATE, with_imports(ctx, [], ["from common.plugin_sdk import OPTIONAL, ModuleSpec"])),
        ),
        (package / "migrations" / "__init__.py", ""),
        (package / "tests" / "test_plugin_smoke.py", render(TESTS_V2_TEMPLATE, ctx)),
    ]
    files.extend(_model_files(request, package, ctx))
    return files


def _frontend_files(request: ScaffoldRequest) -> list[tuple[Path, str]]:
    """前端扩展页 + 扩展词条（``--no-frontend`` 或未找到前端仓根时为空）。"""

    page_dir = frontend_page_dir(request)
    if page_dir is None:
        return []
    ctx = template_context(request)
    return [
        (page_dir / "index.vue", render(INDEX_TEMPLATE, ctx)),
        (page_dir / "utils" / "api.ts", render(API_TEMPLATE, ctx)),
        (page_dir / "utils" / "hook.tsx", render(HOOK_TEMPLATE, ctx)),
        (page_dir / "locales" / "zh-CN.yaml", render(LOCALE_ZH_TEMPLATE, ctx)),
        (page_dir / "locales" / "en.yaml", render(LOCALE_EN_TEMPLATE, ctx)),
    ]


# --------------------------------------------------------------------- 自检


def _with_path(problems: list[Problem], target: Path) -> list[Problem]:
    return [
        Problem(
            code=problem.code,
            message=problem.message,
            package=problem.package,
            module=problem.module,
            path=problem.path or str(target),
        )
        for problem in problems
    ]


def check_manifest(manifest: PackageManifest, target: Path) -> list[Problem]:
    """校验内存中的清单（当前宿主 / 后端 SDK 版本）；问题路径补为将写入的清单文件。"""

    problems = validate_package_manifest(
        manifest,
        host_version=host_version(),
        sdk_backend_version=PLUGIN_SDK_VERSION,
    )
    return _with_path(problems, target)


def verify_written_manifest(package_dir: Path) -> list[Problem]:
    """写盘后自检：``load_package_manifest`` 重新加载 + ``validate_package_manifest`` 校验。"""

    try:
        manifest = load_package_manifest(package_dir)
    except PackageManifestError as exc:
        return [Problem(code=exc.code, message=str(exc), path=str(package_dir))]
    return check_manifest(manifest, Path(manifest.root) / MANIFEST_FILENAME)
