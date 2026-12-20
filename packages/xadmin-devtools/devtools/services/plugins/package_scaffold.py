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

from common.core.package import (
    MANIFEST_FILENAME,
    PackageManifest,
    PackageManifestError,
    Problem,
    host_version,
    load_package_manifest,
    validate_package_manifest,
)
from common.plugin_sdk import PLUGIN_SDK_VERSION

from .package_manifest_scaffold import (
    FRONTEND_SDK_VERSION,
    FULLSTACK_RUNTIME_CAPABILITIES,
    FULLSTACK_RUNTIME_PERMISSIONS,
    INPROCESS_RUNTIME_PERMISSIONS,
    RUNTIME_PERMISSIONS,
    SANDBOX_TEMPLATES,
    WIDGET_PERMISSIONS,
    build_package_manifest,
    manifest_path,
    manifest_payload,
    sdk_backend_range,
)
from .package_templates import (
    LOCALE_EN_TEMPLATE,
    LOCALE_ZH_TEMPLATE,
    PACKAGE_INIT_V2_TEMPLATE,
    PYPROJECT_V2_TEMPLATE,
    README_V2_TEMPLATE,
    TESTS_V2_TEMPLATE,
)
from .rendering import dump_json, readme_context, render, template_context, with_imports
from .request import Artifact, ScaffoldRequest
from .scaffold import (
    FULLSTACK_RUNTIME_PLUGIN_INPROCESS_TEMPLATE,
    PLUGIN_ENTRY_INPROCESS_TEMPLATE,
    _model_files,
    _seed_files,
    frontend_page_dir,
)
from .templates_backend import (
    APPS_TEMPLATE,
    CONFIG_TEMPLATE,
)
from .templates_frontend import (
    API_TEMPLATE,
    FRONTEND_ENTRY_TEMPLATE,
    FRONTEND_README_TEMPLATE,
    FRONTEND_STYLE_TEMPLATE,
    HOOK_TEMPLATE,
    INDEX_TEMPLATE,
)
from .templates_readme import (
    ADAPTER_README_TEMPLATE,
    FULLSTACK_RUNTIME_README_TEMPLATE,
    RUNTIME_README_TEMPLATE,
    WIDGET_README_TEMPLATE,
)
from .templates_runtime import (
    ADAPTER_TEMPLATE,
    ADAPTER_TESTS_TEMPLATE,
    APPS_ADAPTER_TEMPLATE,
    FULLSTACK_RUNTIME_PLUGIN_TEMPLATE,
    FULLSTACK_RUNTIME_TESTS_TEMPLATE,
    PLUGIN_ENTRY_TEMPLATE,
    WIDGET_BACKEND_TESTS_TEMPLATE,
    WIDGET_COMPONENT_TEMPLATE,
    WIDGET_FRONTEND_README_TEMPLATE,
    WIDGET_INDEX_TEMPLATE,
    WIDGET_STYLE_TEMPLATE,
)

__all__ = [
    "FRONTEND_SDK_VERSION",
    "FULLSTACK_RUNTIME_CAPABILITIES",
    "FULLSTACK_RUNTIME_PERMISSIONS",
    "INPROCESS_RUNTIME_PERMISSIONS",
    "RUNTIME_PERMISSIONS",
    "SANDBOX_TEMPLATES",
    "WIDGET_PERMISSIONS",
    "build_package_manifest",
    "check_manifest",
    "manifest_path",
    "manifest_payload",
    "package_artifacts",
    "sdk_backend_range",
    "verify_written_manifest",
]

# --------------------------------------------------------------------- 产物


def package_artifacts(request: ScaffoldRequest) -> list[Artifact]:
    """全部 v2 产物（分发根 + 后端包 / 种子 + 可选前端扩展页），路径均为绝对路径。"""

    template = request.template
    if template == "adapter":
        files = _adapter_artifacts(request)
    elif template == "widget":
        files = _widget_artifacts(request)
    elif template == "fullstack-runtime":
        files = (
            _distribution_files(request)
            + _backend_files(request)
            + _runtime_entry_files(request)
            + _seed_files(request)
            + _standalone_frontend_files(request)
        )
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
    "fullstack-runtime": FULLSTACK_RUNTIME_README_TEMPLATE,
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
    if request.template == "fullstack-runtime":
        names = (FULLSTACK_RUNTIME_PLUGIN_TEMPLATE, FULLSTACK_RUNTIME_PLUGIN_INPROCESS_TEMPLATE)
    else:
        names = (PLUGIN_ENTRY_TEMPLATE, PLUGIN_ENTRY_INPROCESS_TEMPLATE)
    template = names[1] if request.trusted_inprocess else names[0]
    return [(package / "plugin.py", render(template, ctx))]


def _standalone_frontend_files(request: ScaffoldRequest) -> list[tuple[Path, str]]:
    """fullstack-runtime 的独立前端扩展源码（包根 ``frontend/``，不依赖宿主前端仓）。"""

    from . import request as request_module

    names = request.names
    ctx = template_context(request)
    frontend = request.package_root / "frontend"
    extension_manifest = {
        "schemaVersion": 1,
        "id": names.frontend_dir,
        "name": names.display_name,
        "version": request_module.PLUGIN_VERSION,
        "host": request.host,
        "sdk": f"^{FRONTEND_SDK_VERSION}",
        "entry": "entry.ts",
        "styles": ["style.css"],
        "locales": {"zh-CN": "locales/zh-CN.json", "en": "locales/en.json"},
    }
    zh_payload = {
        names.locale_name: {
            "title": names.display_name,
            "permissions": {"list": "列表", "create": "新建", "retrieve": "详情", "update": "更新", "destroy": "删除"},
        }
    }
    en_payload = {
        names.locale_name: {
            "title": names.display_name,
            "permissions": {
                "list": "List",
                "create": "Create",
                "retrieve": "View",
                "update": "Update",
                "destroy": "Delete",
            },
        }
    }
    return [
        (frontend / "xadmin.extension.json", dump_json(extension_manifest)),
        (frontend / "entry.ts", render(FRONTEND_ENTRY_TEMPLATE, ctx)),
        (frontend / "style.css", render(FRONTEND_STYLE_TEMPLATE, ctx)),
        (frontend / "locales" / "zh-CN.json", dump_json(zh_payload)),
        (frontend / "locales" / "en.json", dump_json(en_payload)),
        (frontend / "README.md", render(FRONTEND_README_TEMPLATE, ctx)),
    ]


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
        (package / "migrations" / "__init__.py", ""),
        (
            package / "tests" / "test_plugin_smoke.py",
            render(
                FULLSTACK_RUNTIME_TESTS_TEMPLATE if request.template == "fullstack-runtime" else TESTS_V2_TEMPLATE,
                ctx,
            ),
        ),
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
