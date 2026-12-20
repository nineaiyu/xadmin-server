#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : modules
# author : ly_13
# date : 2026/09/17
"""功能模块注册表（可裁剪架构）。

模块声明的事实源是各包 ``xadmin.json`` 的 ``modules`` 字段（内置官方包与第三方 app 同一
口径）：本包负责加载 / 校验 / 解析这些声明，不另存一份模块清单。

- 每个模块声明：等级 / 依赖 / 菜单子树 / 请求路由前缀 / 补充权限路径；
- 装配开关来自 config.yml 的 ``MODULE_PRESET`` / ``MODULE_ENABLE`` / ``MODULE_DISABLE``；
- 官方包可经 ``PACKAGE_DISABLE`` 整包摘除（不进 ``INSTALLED_APPS``，名单合法性在 settings
  导入期由 ``common/core/package/assembly.py`` 校验；被摘包的模块在本包恒停用）；
- 所有裁剪动作都从声明派生，不允许在别处再写一份模块清单。

生效范围（软裁剪）：
    1. 请求路由：命中禁用模块前缀的 HTTP 请求直接 404（``ModuleGateMiddleware``）；
    2. WebSocket 通道：命中禁用模块 ``ws_routes`` 声明的 WS 连接在准入层拒绝
       （``ModuleTrimWebsocketMiddleware``，close 4404）；
    3. 菜单与权限点：禁用模块的菜单子树与权限码从用户路由/鉴权结果中隐藏；
    4. 周期任务：禁用模块声明的周期任务不再注册，历史注册条目一并清理。

裁剪语义（红线）：
    1. 关闭模块只隐藏与拦截，**不删除任何业务数据**；重新开启即恢复；
    2. ``core`` 等级模块不可关闭（装配、鉴权与菜单结构依赖它们）；
    3. 依赖未满足时启动期 fail-fast，不做隐式连带禁用；
    4. 默认 ``preset=full``（全部开启），与改造前行为零差异。

包级摘除是第 3 条的唯一例外：被 ``PACKAGE_DISABLE`` 摘除的官方包没有已装 AppConfig，
其模块声明仍进入索引并恒停用，依赖它的非内核模块级联停用；内核模块依赖它则 fail-fast
（见 ``registry._resolve`` 与 ``specs.resolve_module_set``）。

前端构建期脚手架构：``xadmin-client/build/modulePrune.ts`` 读取由官方清单派生的
``src/modules/manifest.json``，按 ``VITE_MODULE_*`` 裁剪视图 / 路由声明 / 语言包。
边界与后续计划见 docs/adr 模块化裁剪档案。

本包按职责拆分（specs / registry / gate / seeding），对外 API 由本文件统一再导出，
导入路径保持 ``common.core.modules`` 不变。
"""

from common.core.package.availability import disabled_package_ids

from .attribution import attribute_menu_rows, menu_module_info_map
from .gate import (
    ModuleTrimWebsocketMiddleware,
    compute_hidden_menu_pks,
    disabled_permission_prefixes,
    disabled_route_patterns,
    disabled_ws_patterns,
    filter_menu_queryset,
    invalidate_trimmed_caches,
    is_ws_path_trimmed,
    match_disabled_module,
    permission_prefixes_of,
)
from .override import (
    ModuleOverrideData,
    clear_override,
    load_override,
    save_override,
)
from .registry import (
    all_module_specs,
    config_snippet,
    deployment_config,
    desired_modules,
    disabled_module_ids,
    discovered_modules,
    enabled_module_ids,
    is_module_enabled,
    module_diff,
    module_index,
    module_signature,
    modules_report,
    official_module_specs,
    official_package_manifests,
    override_active,
    preset_module_ids,
    preview_modules,
    reset_module_state,
    resolve_modules,
    validate_deployment_config,
)
from .routes import derive_route_prefixes
from .scaffold import module_id_conflict, render_modules_source
from .seeding import ModuleSeedFilter
from .signature import module_combination_signature
from .specs import (
    CORE,
    DEFAULT_PRESET,
    MENU_TYPE_DIRECTORY,
    MENU_TYPE_MENU,
    MENU_TYPE_PERMISSION,
    OPTIONAL,
    PRESETS,
    STANDARD,
    ModuleResolution,
    ModuleSpec,
    module_owner_packages,
)

__all__ = [
    "CORE",
    "DEFAULT_PRESET",
    "MENU_TYPE_DIRECTORY",
    "MENU_TYPE_MENU",
    "MENU_TYPE_PERMISSION",
    "OPTIONAL",
    "PRESETS",
    "STANDARD",
    "ModuleOverrideData",
    "ModuleResolution",
    "ModuleSeedFilter",
    "ModuleSpec",
    "ModuleTrimWebsocketMiddleware",
    "all_module_specs",
    "attribute_menu_rows",
    "clear_override",
    "compute_hidden_menu_pks",
    "config_snippet",
    "deployment_config",
    "derive_route_prefixes",
    "desired_modules",
    "disabled_module_ids",
    "disabled_package_ids",
    "disabled_permission_prefixes",
    "disabled_route_patterns",
    "disabled_ws_patterns",
    "discovered_modules",
    "enabled_module_ids",
    "filter_menu_queryset",
    "invalidate_trimmed_caches",
    "is_module_enabled",
    "is_ws_path_trimmed",
    "match_disabled_module",
    "load_override",
    "menu_module_info_map",
    "module_diff",
    "module_combination_signature",
    "module_id_conflict",
    "module_index",
    "module_owner_packages",
    "module_signature",
    "modules_report",
    "official_module_specs",
    "official_package_manifests",
    "override_active",
    "permission_prefixes_of",
    "preset_module_ids",
    "preview_modules",
    "render_modules_source",
    "reset_module_state",
    "resolve_modules",
    "save_override",
    "validate_deployment_config",
]
