#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件脚手架：产物清单与落盘（``manage.py plugin_create`` 的实现层）。

定位：一条命令生成**可运行**的插件骨架——独立分发的后端包（入口点身份声明
``plugin.json`` + AppConfig + 路由 + 模块声明 + 独立迁移 + 静态种子 + 冒烟测试）
与前端扩展页（``xadmin-client/src/extensions/<插件>/``），形态对齐活样本
``examples/plugins/xadmin-demo-plugin`` 与 ``xadmin-client/src/extensions/demo-plugin``。

约定：

- **命名一次归一**（见 :mod:`.request`）：``my-plugin`` / ``my_plugin`` / ``MyPlugin``
  都收成同一组命名，避免页面 ``defineOptions({ name })``、菜单种子 ``component``、
  权限点后缀各写一套；
- **种子 JSON 由代码构造**（``json.dumps`` 保序、pk 用固定 uuid5 派生）：同插件
  重复生成得到同一批 pk，重复 ``loaddata`` 即覆盖同一批行；
- **源码走模板**（:mod:`.templates_backend` / :mod:`.templates_frontend`，渲染见
  :mod:`.rendering`）：产物含大量 ``{}`` 与 ``{{ }}``，不用 ``str.format``；
- **不静默覆盖**：目标目录已存在且非空时需 ``--force``；``--dry-run`` 只打印清单。
"""

import os
import uuid
from pathlib import Path
from typing import Any

from django.conf import settings

from .rendering import dump_json, readme_context, render, template_context, with_imports
from .request import (
    DEFAULT_HOST,
    PLUGIN_VERSION,
    Artifact,
    PluginNames,
    ScaffoldError,
    ScaffoldRequest,
    parse_names,
)
from .templates_backend import (
    APPS_TEMPLATE,
    CONFIG_TEMPLATE,
    MIGRATION_0001_TEMPLATE,
    MODELS_PLACEHOLDER,
    MODELS_TEMPLATE,
    MODULES_TEMPLATE,
    PACKAGE_INIT_TEMPLATE,
    PYPROJECT_TEMPLATE,
    README_TEMPLATE,
    SERIALIZERS_PLACEHOLDER,
    SERIALIZERS_TEMPLATE,
    TESTS_TEMPLATE,
    URLS_PLACEHOLDER,
    URLS_TEMPLATE,
    VIEWS_PLACEHOLDER,
    VIEWS_TEMPLATE,
)
from .templates_frontend import API_TEMPLATE, HOOK_TEMPLATE, INDEX_TEMPLATE

__all__ = [
    "DEFAULT_HOST",
    "Artifact",
    "PluginNames",
    "ScaffoldError",
    "ScaffoldRequest",
    "build_artifacts",
    "build_plugin_manifest",
    "default_package_root",
    "frontend_page_dir",
    "next_steps_lines",
    "occupied_targets",
    "parse_names",
    "plan_lines",
    "resolve_frontend_root",
    "write_artifacts",
]

# 菜单种子的固定 meta 字段脚手架（键序即 loaddata 产物键序，与 generate_crud 同源）
MENU_META_FIELDS: dict[str, Any] = {
    "title": "",
    "icon": "ep:document",
    "r_svg_name": "",
    "is_show_menu": True,
    "is_show_parent": False,
    "is_keepalive": True,
    "frame_url": "",
    "frame_loading": False,
    "transition_enter": "",
    "transition_leave": "",
    "is_hidden_tag": False,
    "fixed_tag": False,
    "dynamic_level": 0,
}
# 标准动作权限点：动作名 → (HTTP 方法, 路径正则)；路径口径与宿主种子一致（无前导 ^，$ 收尾）
STANDARD_ACTIONS = (
    ("list", "GET", "{prefix}$"),
    ("create", "POST", "{prefix}$"),
    ("retrieve", "GET", "{prefix}/(?P<pk>[^/.]+)$"),
    ("update", "PUT", "{prefix}/(?P<pk>[^/.]+)$"),
    ("destroy", "DELETE", "{prefix}/(?P<pk>[^/.]+)$"),
)
# 种子 pk 的 uuid5 命名空间（固定常量，保证同插件重复生成得到同一批 pk）
SEED_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/nineaiyu/xadmin-server/plugin-scaffold")


# --------------------------------------------------------------------- 位置解析


def default_package_root(names: PluginNames) -> Path:
    """后端包输出根缺省值：宿主工程目录下的 ``plugins/<插件 id>``。"""

    return Path(settings.PROJECT_DIR) / "plugins" / names.dir_name


def resolve_frontend_root(flag: str = "") -> Path | None:
    """前端仓库根：``--frontend-root`` > ``XADMIN_CLIENT_DIR`` > 同级 ``xadmin-client``。

    指定的目录不存在时返回 ``None``（调用方降级为「不生成前端页」并告警），
    不静默回落到另一个根。
    """

    candidate = Path(flag) if flag else None
    if candidate is None:
        env_dir = os.environ.get("XADMIN_CLIENT_DIR", "")
        candidate = Path(env_dir) if env_dir else Path(settings.PROJECT_DIR).parent / "xadmin-client"
    return candidate if candidate.is_dir() else None


def frontend_page_dir(request: ScaffoldRequest) -> Path | None:
    """前端扩展页目录（``<client>/src/extensions/<插件 id>``）。"""

    if not request.with_frontend or request.frontend_root is None:
        return None
    return request.frontend_root / "src" / "extensions" / request.names.frontend_dir


# --------------------------------------------------------------------- 产物清单


def build_plugin_manifest(request: ScaffoldRequest) -> dict[str, Any]:
    """``plugin.json``：插件身份声明（入口点提供方 ``plugin_manifest()`` 返回它的路径）。

    形状与 ``common.core.plugin_manifest`` 的校验口径对齐：``id`` 与 ``apps`` 是 app
    label 形态（``^[a-z][a-z0-9_]*$``）、``frontend.extensions`` 是相对宿主
    ``src/extensions/`` 的目录字符串、``contracts`` 只允许已声明的契约名（此处为空）。
    """

    names = request.names
    return {
        "id": names.package,
        "name": names.display_name,
        "version": PLUGIN_VERSION,
        "host": request.host,
        "apps": [names.package],
        "frontend": {"extensions": names.frontend_dir if request.with_frontend else ""},
        "contracts": [],
        "modules": [names.package],
        "requires": [],
    }


def build_artifacts(request: ScaffoldRequest) -> list[Artifact]:
    """全部产物（后端包 + 种子 + 前端扩展页），路径均为绝对路径、内容已渲染。"""

    files = _backend_files(request) + _seed_files(request) + _frontend_files(request)
    return [Artifact(path=path, content=content) for path, content in files]


def _backend_files(request: ScaffoldRequest) -> list[tuple[Path, str]]:
    names = request.names
    ctx = template_context(request)
    package = request.package_root / names.package
    files: list[tuple[Path, str]] = [
        (request.package_root / "pyproject.toml", render(PYPROJECT_TEMPLATE, ctx)),
        (
            request.package_root / "README.md",
            render(README_TEMPLATE, readme_context(request, frontend_page_dir(request))),
        ),
        (package / "__init__.py", render(PACKAGE_INIT_TEMPLATE, with_imports(ctx, [], ["from pathlib import Path"]))),
        (package / "plugin.json", dump_json(build_plugin_manifest(request))),
        (package / "apps.py", render(APPS_TEMPLATE, with_imports(ctx, ["from django.apps import AppConfig"], []))),
        (
            package / "config.py",
            render(CONFIG_TEMPLATE, with_imports(ctx, ["from django.urls import include, path"], [])),
        ),
        (
            package / "modules.py",
            render(MODULES_TEMPLATE, with_imports(ctx, [], ["from common.plugin_sdk import OPTIONAL, ModuleSpec"])),
        ),
        (package / "migrations" / "__init__.py", ""),
        (package / "tests" / "test_plugin_smoke.py", render(TESTS_TEMPLATE, ctx)),
    ]
    files.extend(_model_files(request, package, ctx))
    return files


def _model_files(request: ScaffoldRequest, package: Path, ctx: dict[str, str]) -> list[tuple[Path, str]]:
    """模型 / 序列化器 / 视图 / 路由（``--with-demo-model`` 决定示例 CRUD 还是空骨架）。"""

    name = request.names.package
    if not request.with_demo_model:
        return [
            (package / "models.py", render(MODELS_PLACEHOLDER, ctx)),
            (package / "serializers.py", render(SERIALIZERS_PLACEHOLDER, ctx)),
            (package / "views.py", render(VIEWS_PLACEHOLDER, ctx)),
            (package / "urls.py", render(URLS_PLACEHOLDER, ctx)),
        ]
    return [
        (
            package / "models.py",
            render(
                MODELS_TEMPLATE,
                with_imports(ctx, ["from django.db import models"], ["from common.plugin_sdk import DbAuditModel"]),
            ),
        ),
        (
            package / "serializers.py",
            render(
                SERIALIZERS_TEMPLATE,
                with_imports(
                    ctx,
                    [],
                    [
                        "from common.plugin_sdk import BaseModelSerializer",
                        f"from {name}.models import PluginNote",
                    ],
                ),
            ),
        ),
        (
            package / "views.py",
            render(
                VIEWS_TEMPLATE,
                with_imports(
                    ctx,
                    ["from django_filters import rest_framework as filters"],
                    [
                        "from common.plugin_sdk import BaseFilterSet, BaseModelSet, DynamicPageNumber",
                        f"from {name}.models import PluginNote",
                        f"from {name}.serializers import PluginNoteSerializer",
                    ],
                ),
            ),
        ),
        (
            package / "urls.py",
            render(
                URLS_TEMPLATE,
                with_imports(
                    ctx,
                    ["from rest_framework.routers import SimpleRouter"],
                    [f"from {name}.views import PluginNoteViewSet"],
                ),
            ),
        ),
        (package / "migrations" / "0001_initial.py", render(MIGRATION_0001_TEMPLATE, ctx)),
    ]


def _seed_files(request: ScaffoldRequest) -> list[tuple[Path, str]]:
    """静态种子：``manifest.json`` 自声明 + 页面菜单（有示例模型时带 5 个标准动作权限点）。"""

    seeds = request.package_root / request.names.package / "seeds"
    menu_entries, meta_entries = _menu_seed(request)
    return [
        (seeds / "manifest.json", dump_json(_seed_manifest(request))),
        (seeds / "menu.json", dump_json(menu_entries)),
        (seeds / "menumeta.json", dump_json(meta_entries)),
    ]


def _frontend_files(request: ScaffoldRequest) -> list[tuple[Path, str]]:
    """前端扩展页（``--no-frontend`` 或未找到前端仓根时为空）。"""

    page_dir = frontend_page_dir(request)
    if page_dir is None:
        return []
    ctx = template_context(request)
    return [
        (page_dir / "index.vue", render(INDEX_TEMPLATE, ctx)),
        (page_dir / "utils" / "api.ts", render(API_TEMPLATE, ctx)),
        (page_dir / "utils" / "hook.tsx", render(HOOK_TEMPLATE, ctx)),
    ]


# --------------------------------------------------------------------- 种子构造


def _seed_pk(names: PluginNames, role: str) -> str:
    return str(uuid.uuid5(SEED_NAMESPACE, f"{names.package}:{role}"))


def _seed_manifest(request: ScaffoldRequest) -> dict[str, Any]:
    names = request.names
    return {
        "version": 1,
        "app": names.package,
        "depends": ["system", "identity"],
        "url_prefixes": [f"api/{names.package}/"],
        "config_keys": [],
        "files": [
            {"name": "menu.json", "model": "system.menu", "kind": "contract", "order": 40},
            {"name": "menumeta.json", "model": "system.menumeta", "kind": "contract", "order": 41},
        ],
    }


def _menu_seed(request: ScaffoldRequest) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """页面菜单 + 权限点；无示例模型时只有页面菜单（没有接口就没有可登记的权限点）。"""

    names = request.names
    menu_pk = _seed_pk(names, "menu")
    meta_pk = _seed_pk(names, "meta")
    page_meta = dict(MENU_META_FIELDS)
    page_meta["title"] = names.display_name
    menus: list[dict[str, Any]] = [
        {
            "model": "system.menu",
            "pk": menu_pk,
            "fields": {
                "parent": None,
                "menu_type": 1,
                "name": names.component,
                "rank": 1,
                "path": f"/{names.frontend_dir}/index",
                "component": f"extensions/{names.frontend_dir}/index",
                "is_active": True,
                "meta": meta_pk,
                "method": "",
                "model": [],
            },
        }
    ]
    metas: list[dict[str, Any]] = [{"model": "system.menumeta", "pk": meta_pk, "fields": page_meta}]
    if not request.with_demo_model:
        return menus, metas
    for rank, (action, method, path_template) in enumerate(STANDARD_ACTIONS, start=1):
        action_meta_pk = _seed_pk(names, action)
        menus.append(
            {
                "model": "system.menu",
                "pk": action_meta_pk,
                "fields": {
                    "parent": menu_pk,
                    "menu_type": 2,
                    "name": f"{action}:{names.component}",
                    "rank": rank,
                    "path": path_template.format(prefix=names.note_prefix),
                    "component": None,
                    "is_active": True,
                    "meta": action_meta_pk,
                    "method": method,
                    "model": [],
                },
            }
        )
        metas.append(
            {
                "model": "system.menumeta",
                "pk": action_meta_pk,
                "fields": {"title": f"{names.display_name}-{action}"},
            }
        )
    return menus, metas


# --------------------------------------------------------------------- 落盘


def occupied_targets(request: ScaffoldRequest) -> list[Path]:
    """已存在且非空的目标目录（未加 ``--force`` 时据此拒绝覆盖）。"""

    candidates = [request.package_root]
    page_dir = frontend_page_dir(request)
    if page_dir is not None:
        candidates.append(page_dir)
    return [path for path in candidates if path.is_dir() and any(path.iterdir())]


def write_artifacts(artifacts: list[Artifact]) -> list[Path]:
    """按清单落盘（父目录自动创建；只写本次生成的同名文件，不清理其他文件）。"""

    written: list[Path] = []
    for artifact in artifacts:
        artifact.path.parent.mkdir(parents=True, exist_ok=True)
        artifact.path.write_text(artifact.content, encoding="utf-8")
        written.append(artifact.path)
    return written


def plan_lines(request: ScaffoldRequest, artifacts: list[Artifact]) -> list[str]:
    """文件清单（``--dry-run`` 与正式生成共用）。"""

    names = request.names
    page_dir = frontend_page_dir(request)
    lines = [
        f"插件骨架：{names.package}（组件 {names.component} / 前端目录 {names.frontend_dir}）",
        f"  后端包：{request.package_root}",
        f"  前端页：{page_dir if page_dir is not None else '不生成（--no-frontend 或未找到前端仓根）'}",
        f"  产物 {len(artifacts)} 个文件：",
    ]
    lines.extend(f"    - {artifact.path}" for artifact in artifacts)
    return lines


def next_steps_lines(request: ScaffoldRequest) -> list[str]:
    """生成后的下一步（插件落库 → 灌种子 → 前端开发服务器）。"""

    names = request.names
    lines = [
        "下一步：",
        f"  1. python manage.py plugin_install {request.package_root}",
        "  2. python manage.py load_init_json",
        "  3. cd xadmin-client && pnpm dev",
    ]
    extra = f"首次还需：config.yml 的 XADMIN_APPS 追加 {names.package} 并重启进程"
    if request.with_demo_model:
        extra += f"；建表 python manage.py migrate {names.package}"
    lines.append(f"{extra}。")
    return lines
