#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件脚手架共享实现：位置解析、种子构造与落盘（v2 ``xadmin package create`` 共用）。

命名归一在 :mod:`.request`，清单 / 分发根 / 前端词条模板在 :mod:`.package_templates`，
后端模块模板在 :mod:`.templates_backend`，渲染与占位符上下文在 :mod:`.rendering`。
本模块保留两类入口：位置解析（默认输出根 / 前端仓根 / 扩展页目录）与共享产物
（后端模块、种子、前端页面与落盘工具）。
"""

import os
import uuid
from pathlib import Path
from typing import Any

from django.conf import settings

from common.core.package import SandboxDeclaration

from .rendering import dump_json, render, with_imports
from .request import (
    DEFAULT_HOST,
    Artifact,
    PluginNames,
    ScaffoldError,
    ScaffoldRequest,
    parse_names,
)
from .templates_backend import (
    MIGRATION_0001_TEMPLATE,
    MODELS_PLACEHOLDER,
    MODELS_TEMPLATE,
    SERIALIZERS_PLACEHOLDER,
    SERIALIZERS_TEMPLATE,
    URLS_PLACEHOLDER,
    URLS_TEMPLATE,
    VIEWS_PLACEHOLDER,
    VIEWS_TEMPLATE,
)

__all__ = [
    "DEFAULT_HOST",
    "Artifact",
    "PluginNames",
    "ScaffoldError",
    "ScaffoldRequest",
    "default_package_root",
    "frontend_page_dir",
    "occupied_targets",
    "parse_names",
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
    """前端扩展页目录：``fullstack``/默认模板为包内 ``frontend/``（随源码插件分发，安装后复制到 client）；``widget`` 直接写宿主前端仓 ``<client>/src/extensions/<插件 id>``。"""

    if not request.with_frontend:
        return None
    if request.template in ("", "fullstack", "fullstack-runtime"):
        return request.package_root / "frontend"
    if request.frontend_root is None:
        return None
    return request.frontend_root / "src" / "extensions" / request.names.frontend_dir


# --------------------------------------------------------------------- 共享产物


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
    """页面菜单 + 权限点：仅生成前端页时产出页面菜单；无前端时不产生打不开的菜单。

    标题统一用扩展词条 key 风格（``<locale>.title`` / ``<locale>.permissions.<action>``），
    与扩展 locales 文件同名空间对应，由前端 ``transformI18n`` 翻译。
    """

    names = request.names
    menus: list[dict[str, Any]] = []
    metas: list[dict[str, Any]] = []
    page_menu_pk: str | None = None
    if frontend_page_dir(request) is not None:
        page_menu_pk = _seed_pk(names, "menu")
        meta_pk = _seed_pk(names, "meta")
        page_meta = dict(MENU_META_FIELDS)
        page_meta["title"] = f"{names.locale_name}.title"
        menus.append(
            {
                "model": "system.menu",
                "pk": page_menu_pk,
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
        )
        metas.append({"model": "system.menumeta", "pk": meta_pk, "fields": page_meta})
    if not request.with_demo_model:
        return menus, metas
    for rank, (action, method, path_template) in enumerate(STANDARD_ACTIONS, start=1):
        action_meta_pk = _seed_pk(names, action)
        menus.append(
            {
                "model": "system.menu",
                "pk": action_meta_pk,
                "fields": {
                    "parent": page_menu_pk,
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
                "fields": {"title": f"{names.locale_name}.permissions.{action}"},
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


# ---------------------------------------------------------------- 模板沙箱与受信 inprocess 模板
# 默认模板（templates_runtime）走 subprocess 安全模式；仅在显式 --trusted-inprocess /
# XADMIN_PACKAGE_TRUSTED_INPROCESS=1 时使用下面两份进程内 ctx 契约模板。

#: 第三方 runtime 模板默认沙箱模式（安全默认）
DEFAULT_SANDBOX_MODE = "subprocess"


def sandbox_mode_for(request: ScaffoldRequest) -> str:
    """模板沙箱执行模式：默认 ``subprocess``，仅显式 ``trusted_inprocess`` 时用 ``inprocess``。"""

    return "inprocess" if request.trusted_inprocess else DEFAULT_SANDBOX_MODE


def sandbox_declaration(request: ScaffoldRequest) -> SandboxDeclaration:
    """按请求构造模板清单的沙箱声明（5000ms / 4 并发保持既有默认）。"""

    return SandboxDeclaration(mode=sandbox_mode_for(request), timeout_ms=5000, max_concurrency=4)


def sandbox_declaration_payload(request: ScaffoldRequest) -> dict[str, Any]:
    """写入 ``xadmin.json`` 的沙箱声明字典。"""

    return {"mode": sandbox_mode_for(request), "timeoutMs": 5000, "maxConcurrency": 4}


PLUGIN_ENTRY_INPROCESS_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""$display_name 运行时入口：``plugin.py`` 生命周期回调示例（受信 inprocess）.

宿主 ``PluginRuntimeManager`` 按约定加载本模块，在权限作用域与沙箱内调用：
``register(ctx)``（启用时装配）/ ``on_load`` / ``on_enable`` / ``on_disable`` / ``on_unload``。
清单已声明最小权限（service.register / extension.register / event.subscribe）与 inprocess 沙箱声明。
"""

$imports

VALUE = "v1"


def greet(name: str = "world") -> str:
    """示例服务：返回当前版本问候语（修改 VALUE 后 reload 可热更新）。"""
    return f"{VALUE}: {name}"


def search(query: str, context: Any = None) -> list[dict[str, Any]]:
    """示例搜索扩展点贡献（core.search.provider）：按查询返回一条命中。"""
    return [{"title": "$display_name", "value": f"{VALUE}:{query}"}]


def register(ctx: Any) -> None:
    """启用时装配：登记示例服务与扩展点贡献。"""
    ctx.provide_service("$package.greeter", lambda: greet, lifetime="singleton", replace=True)
    ctx.register_extension("core.search.provider", "$package.search", search, priority=0, replace=True)


def on_load(ctx: Any) -> None:
    """模块加载完成回调。"""


def on_enable(ctx: Any) -> None:
    """插件启用回调（register 之后调用）。"""


def on_disable(ctx: Any) -> None:
    """插件禁用回调（撤销注册之前调用）。"""


def on_unload(ctx: Any) -> None:
    """插件卸载回调。"""
'''

FULLSTACK_RUNTIME_PLUGIN_INPROCESS_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""$display_name 运行时入口：登记动态菜单并指向独立前端扩展页面（受信 inprocess）.

宿主 ``PluginRuntimeManager`` 启用插件时调用 ``register(ctx)``：经 ``core.menu.provider``
（``ctx.register_menu``，权限 ``extension.register``）下发菜单节点；前端按
``component = "extensions/$frontend_dir/index"`` 命中 runtime 扩展的 ``pages`` 贡献。
"""

$imports

MENU_NAME = "$component"
MENU_PATH = "/$frontend_dir/index"
MENU_COMPONENT = "extensions/$frontend_dir/index"


def menu_node() -> dict[str, Any]:
    """返回动态菜单节点（由 ``core.menu.provider`` 提供给用户路由接口）。"""
    return {
        "name": MENU_NAME,
        "path": MENU_PATH,
        "component": MENU_COMPONENT,
        "meta": {
            "title": "$display_name",
            "icon": "ep:document",
            "component": MENU_COMPONENT,
            "showLink": True,
            "keepAlive": True,
        },
    }


def register(ctx: Any) -> None:
    """启用时装配：登记菜单贡献（权限 ``extension.register``）。"""
    ctx.register_menu(menu_node())


def on_load(ctx: Any) -> None:
    """模块加载完成回调。"""


def on_enable(ctx: Any) -> None:
    """插件启用回调（register 之后调用）。"""


def on_disable(ctx: Any) -> None:
    """插件禁用回调（撤销注册之前调用）。"""


def on_unload(ctx: Any) -> None:
    """插件卸载回调。"""
'''
