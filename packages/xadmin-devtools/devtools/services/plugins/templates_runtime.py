#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件脚手架：运行时 / 适配器 / 前端扩展（widget）模板（``xadmin package create`` 专用）.

- ``backend`` / ``fullstack``：在既有 v2 骨架上追加运行时入口 ``plugin.py`` 与清单权限 /
  沙箱默认声明；
- ``adapter``：后端适配器最小结构（``adapter.py`` + ``apps.py`` 装配登记能力，无路由 / 模型）；
- ``widget``：前端 ``src/extensions/<dir>/`` 的 ``defineExtension`` 扩展骨架 + 最小后端清单包。

占位符沿用 ``string.Template`` 的 ``$name`` 形态；Python 模板满足 ruff format / check。
"""

PLUGIN_ENTRY_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""$display_name 运行时入口：``plugin.py`` 生命周期回调示例。

清单默认 ``sandbox.mode="subprocess"``（安全默认）：宿主在持久子进程 worker 中加载本模块，
不提供 ``ctx``；``on_enable`` 内通过 ``xadmin_host`` 宿主代理登记受控能力（清单已声明
``service.register`` / ``extension.register`` / ``event.subscribe``，宿主按权限校验执行）。
需要 ``ctx.provide_service`` 等进程内能力的受信插件可用 ``xadmin package create
--trusted-inprocess``（或环境变量 ``XADMIN_PACKAGE_TRUSTED_INPROCESS=1``）生成 inprocess 版本。
"""

$imports

import xadmin_host

VALUE = "v1"


def greet(name: str = "world") -> str:
    """示例服务：返回当前版本问候语（修改 VALUE 后 reload 可热更新）。"""
    return f"{VALUE}: {name}"


def search(query: str, context: Any = None) -> list[dict[str, Any]]:
    """示例搜索扩展点贡献（core.search.provider）：按查询返回一条命中。"""
    return [{"title": "$display_name", "value": f"{VALUE}:{query}"}]


def on_load(ctx: Any = None) -> None:
    """模块加载完成回调。"""


def on_enable(ctx: Any = None) -> None:
    """插件启用回调：经宿主代理登记搜索扩展点贡献（权限 extension.register）。"""
    xadmin_host.register_extension("core.search.provider", "$package.search", "search", priority=0, replace=True)


def on_disable(ctx: Any = None) -> None:
    """插件禁用回调（宿主按上下文自动撤销贡献）。"""


def on_unload(ctx: Any = None) -> None:
    """插件卸载回调。"""
'''

APPS_ADAPTER_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""$display_name 适配器 AppConfig：应用装配时登记适配器能力。"""

$imports


class $config_class(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "$package"
    verbose_name = "$display_name"

    def ready(self) -> None:
        """应用就绪时登记适配器能力（幂等，``replace=True``）。"""
        register_adapter()
'''

ADAPTER_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""$display_name 适配器示例：能力注册与统一回执。

最小适配器形态：在 ``apps.py::ready()``（应用装配）或 ``plugin.py::register(ctx)``
（运行时启用）调用 :func:`register_adapter`；清单 ``permissions`` 已声明
``capability.register`` / ``extension.register``，无需路由与模型产物。
"""

$imports

CAPABILITY_NAME = "$package.adapter"
PACKAGE_ID = "$package"


def adapter_handle(payload: Any = None, context: Any = None) -> dict[str, Any]:
    """示例适配器处理函数：返回统一回执结构。"""
    return {"adapter": PACKAGE_ID, "ok": True, "payload": payload}


def register_adapter() -> Any:
    """向宿主登记适配器能力（重复调用幂等：``replace=True``）。"""
    return register_capability(CAPABILITY_NAME, adapter_handle, version="1", package=PACKAGE_ID, replace=True)
'''

ADAPTER_TESTS_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""$display_name 适配器骨架冒烟测试：清单 / 适配器入口自洽（不依赖数据库）。"""

import json
from pathlib import Path
from typing import Any

PACKAGE_DIR = Path(__file__).resolve().parents[1]


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_package_manifest_declares_identity() -> None:
    manifest = _load_json(PACKAGE_DIR / "xadmin.json")
    assert manifest["schemaVersion"] == 2
    assert manifest["id"] == "$package"
    assert manifest["kind"] == "third-party"
    assert manifest["version"] == "0.1.0"
    assert manifest["permissions"] == ["capability.register", "extension.register"]


def test_adapter_entry_exists() -> None:
    assert (PACKAGE_DIR / "adapter.py").is_file()
'''

WIDGET_BACKEND_TESTS_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""$display_name widget 最小后端清单包冒烟测试（不依赖数据库）。"""

import json
from pathlib import Path
from typing import Any

PACKAGE_DIR = Path(__file__).resolve().parents[1]


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_package_manifest_declares_frontend_extension() -> None:
    manifest = _load_json(PACKAGE_DIR / "xadmin.json")
    assert manifest["schemaVersion"] == 2
    assert manifest["id"] == "$package"
    assert manifest["kind"] == "third-party"
    assert manifest["version"] == "0.1.0"
    assert manifest["frontend"]["extensions"] == "$frontend_dir"
'''

WIDGET_INDEX_TEMPLATE = """\
import { defineExtension, registerExtension } from "@/sdk/plugin";

import Widget from "./Widget.vue";
import "./style.css";

/** 最小扩展贡献：把 Widget 挂到宿主顶栏动作槽位（id 即扩展目录名）。 */
const widgetExtension = defineExtension({
  id: "$frontend_dir",
  name: "$display_name",
  version: "0.1.0",
  contributions: {
    shellSlots: [{ slot: "navbar-actions", component: Widget, order: 100 }]
  }
});

registerExtension(widgetExtension);

export default widgetExtension;
"""

WIDGET_COMPONENT_TEMPLATE = """\
<script lang="ts" setup>
import { transformI18n } from "@/sdk/plugin";

defineOptions({ name: "${component}Widget" });
</script>

<template>
  <span class="$frontend_dir-widget">{{ transformI18n("$locale_name.title") }}</span>
</template>
"""

WIDGET_STYLE_TEMPLATE = """\
/* $display_name 扩展样式：只使用宿主语义令牌，避免硬编码字号 / 颜色 */
.$frontend_dir-widget {
  display: inline-flex;
  align-items: center;
}
"""

WIDGET_FRONTEND_README_TEMPLATE = """\
# $display_name 前端扩展（$frontend_dir）

由 `python manage.py xadmin package create $frontend_dir --template widget` 生成的最小扩展贡献：

- `index.ts`：`defineExtension(...)` 声明贡献并 `registerExtension` 注册；
- `Widget.vue`：扩展组件（只从 `@/sdk/plugin` 稳定面导入）；
- `locales/{zh-CN,en}.yaml`：扩展词条（顶层键 `$locale_name`，zh/en 保持对称）；
- `style.css`：扩展样式（只使用宿主语义令牌）。

接入宿主：在宿主构建中引入本目录入口（`import "./extensions/$frontend_dir"`），或按扩展目录
自动装载；同目录的后端最小清单包（`xadmin.json`）供 `xadmin package validate` /
`xadmin package build` / `xadmin runtime install` 使用。
"""

RUNTIME_README_TEMPLATE = """\
# $display_name

由 `python manage.py xadmin package create $frontend_dir --template $template` 生成的 xadmin 插件骨架：
v2 统一包清单（`xadmin.json`）+ 运行时入口 `plugin.py`（`on_load` / `on_enable` / `on_disable` /
`on_unload`）+ 最小模块 / 种子 / 测试。

## 一、上手三步

```bash
# 1. 清单校验（宿主工程 xadmin-server 目录内）
python manage.py xadmin package validate <插件目录> --json

# 2. 本地调试：校验 → 独立 PluginRuntimeManager 加载 → 输出状态 / 扩展点 / 服务 / health
python manage.py xadmin dev <插件目录> --once --json

# 3. 托管启用：运行时根目录下启用（或先安装 .xadminpkg）
python manage.py xadmin runtime enable $package --dir <运行时根目录>
```

托管形态：把插件目录放到运行时根目录（默认 `<PROJECT_DIR>/plugins_runtime` 或
`XADMIN_PLUGIN_RUNTIME_DIR`），再执行 `xadmin runtime list` / `enable $package`；
`xadmin package install <插件目录>` 可完成可编辑安装、写 `XADMIN_APPS`、迁移与种子装载。

## 二、约定与边界

- 清单 `permissions` 声明最小权限（`service.register` / `extension.register` / `event.subscribe`），
  `sandbox` 默认 `mode="subprocess"`（5000ms / 4 并发，安全默认）：`plugin.py` 在子进程 worker 内运行，
  `on_enable` 经 `import xadmin_host` 调用受控宿主 API（`register_extension` / `provide_capability` /
  `register_menu` / `register_route` / `emit_event` / `get_config`），权限申请仍须管理员授权。
- 确需进程内 `ctx` 能力的受信插件才使用 `--trusted-inprocess`（或环境变量
  `XADMIN_PACKAGE_TRUSTED_INPROCESS=1`）生成 `mode="inprocess"` 版本。
- 生产发布需签名归档（可信公钥）并在安装后显式授权（`xadmin package grant`），严格模式才会放行。
- 插件从 `common.plugin_sdk`（或 `xadmin.sdk`）导入稳定面，不依赖宿主内部实现路径。
- 权限点是数据：新增 action 后同步 `seeds/menu.json` / `seeds/menumeta.json`，再跑
  `python manage.py sync_menu_permissions --dry-run` 确认「缺口 0 条」。
- 停用 / 卸载默认保留数据；静默移除目录由运行时宿主在下次同步时从管理器移除。
"""

ADAPTER_README_TEMPLATE = """\
# $display_name

由 `python manage.py xadmin package create $frontend_dir --template adapter` 生成的后端适配器骨架：
v2 统一包清单（`xadmin.json`）+ 能力注册示例 `adapter.py`（`register_capability`）+
`apps.py::ready()` 装配登记；不含路由与模型产物。

## 一、上手三步

```bash
# 1. 清单校验
python manage.py xadmin package validate <插件目录> --json

# 2. 本地调试：按 v2 清单加载并观测（无 plugin.py 时为声明式插件）
python manage.py xadmin dev <插件目录> --once --json

# 3. 安装 / 启用
python manage.py xadmin package install <插件目录> --dry-run
python manage.py xadmin runtime enable $package --dir <运行时根目录>
```

## 二、约定

- 清单 `permissions` 含 `capability.register` / `extension.register`，`sandbox` 默认
  `mode="subprocess"`（安全默认；确需 inprocess 的受信插件用 `--trusted-inprocess` 或环境变量
  `XADMIN_PACKAGE_TRUSTED_INPROCESS=1` 生成）。
- `adapter.py` 的 `register_adapter()` 幂等登记能力 `<包名>.adapter`；生产发布需签名归档并在安装后
  经 `xadmin package grant` 显式授权，严格模式才会放行。
"""

WIDGET_README_TEMPLATE = """\
# $display_name

由 `python manage.py xadmin package create $frontend_dir --template widget` 生成的前端扩展骨架
（`xadmin-client/src/extensions/$frontend_dir/`：`defineExtension` 贡献 + 组件 + 词条 + 样式 + README）
以及最小后端清单包（`xadmin.json`，无 Django app）。

## 一、上手三步

```bash
# 1. 校验清单（最小后端清单包可直接 validate / build / install）
python manage.py xadmin package validate <插件目录> --json

# 2. 本地调试清单加载结果
python manage.py xadmin dev <插件目录> --once --json

# 3. 接入宿主前端（pnpm dev 或 pnpm build）
cd xadmin-client && pnpm dev
```

前端扩展目录已按约定放在 `xadmin-client/src/extensions/$frontend_dir/`：`defineExtension` 的
`id` 与目录一致，`locales/{zh-CN,en}.yaml` 顶层键为 `$locale_name`（zh/en 对称）。
清单 `sandbox` 默认 `mode="subprocess"`（安全默认）；确需 inprocess 的受信插件用
`--trusted-inprocess`（或环境变量 `XADMIN_PACKAGE_TRUSTED_INPROCESS=1`）生成。生产发布需签名归档
并在安装后经 `xadmin package grant` 显式授权。
"""

FULLSTACK_RUNTIME_PLUGIN_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""$display_name 运行时入口：登记动态菜单并指向独立前端扩展页面。

清单默认 ``sandbox.mode="subprocess"``（安全默认）：宿主在持久子进程 worker 中加载本模块，
不提供 ``ctx``；启用回调 ``on_enable`` 内经 ``xadmin_host`` 宿主代理调用
``register_menu``（权限 ``extension.register``）下发菜单节点；前端按
``component = "extensions/$frontend_dir/index"`` 命中 runtime 扩展的 ``pages`` 贡献。
需要 ``ctx.register_menu`` 的受信插件可用 ``xadmin package create --trusted-inprocess``
（或环境变量 ``XADMIN_PACKAGE_TRUSTED_INPROCESS=1``）生成 inprocess 版本。
"""

$imports

import xadmin_host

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


def on_load(ctx: Any = None) -> None:
    """模块加载完成回调。"""


def on_enable(ctx: Any = None) -> None:
    """插件启用回调：经宿主代理登记菜单贡献（权限 ``extension.register``）。"""
    xadmin_host.register_menu(menu_node())


def on_disable(ctx: Any = None) -> None:
    """插件禁用回调（宿主按上下文自动撤销贡献）。"""


def on_unload(ctx: Any = None) -> None:
    """插件卸载回调。"""
'''

FULLSTACK_RUNTIME_TESTS_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""$display_name 骨架冒烟测试：v2 清单 / 独立前端源码 / 种子自洽（不依赖数据库）。

在宿主工程内执行：``uv run pytest <插件目录>/tests -q``。
"""

import json
from pathlib import Path
from typing import Any

PACKAGE_DIR = Path(__file__).resolve().parents[1]
FRONTEND_DIR = PACKAGE_DIR.parent / "frontend"


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_package_manifest_declares_runtime_frontend() -> None:
    manifest = _load_json(PACKAGE_DIR / "xadmin.json")
    assert manifest["schemaVersion"] == 2
    assert manifest["id"] == "$package"
    assert manifest["frontend"]["mode"] == "runtime"
    assert manifest["frontend"]["extensions"] == "$frontend_dir"
    assert "extension.register" in manifest["permissions"]


def test_seed_files_are_json_arrays() -> None:
    assert isinstance(_load_json(PACKAGE_DIR / "seeds" / "menu.json"), list)
    assert isinstance(_load_json(PACKAGE_DIR / "seeds" / "menumeta.json"), list)


def test_frontend_extension_sources_exist() -> None:
    extension = _load_json(FRONTEND_DIR / "xadmin.extension.json")
    assert extension["schemaVersion"] == 1
    assert extension["id"] == "$frontend_dir"
    assert (FRONTEND_DIR / extension["entry"]).is_file()
    for rel in extension["styles"]:
        assert (FRONTEND_DIR / rel).is_file(), rel
    for rel in extension["locales"].values():
        assert (FRONTEND_DIR / rel).is_file(), rel
'''

FULLSTACK_RUNTIME_README_TEMPLATE = """\
# $display_name

由 `python manage.py xadmin package create $frontend_dir --template fullstack-runtime` 生成的
独立前端 + 运行时后端插件骨架：后端 `plugin.py`（默认 `sandbox.mode="subprocess"`，`on_enable`
经 `import xadmin_host` 调 `register_menu` 注册 `core.menu.provider` 菜单）与包内独立前端源码
`frontend/`（不依赖宿主 `xadmin-client` 仓）。

## 一、产物结构

- `$package/xadmin.json`：v2 统一包清单（`frontend.mode="runtime"` / 前端扩展 `$frontend_dir`）；
- `$package/plugin.py`：运行时入口（默认 subprocess，经 `xadmin_host.register_menu` 登记菜单
  `extensions/$frontend_dir/index`）；确需进程内 `ctx.register_menu` 的受信插件用
  `--trusted-inprocess`（或环境变量 `XADMIN_PACKAGE_TRUSTED_INPROCESS=1`）生成 inprocess 版本；
- `frontend/`：独立前端扩展源码（`xadmin.extension.json` / `entry.ts` / `style.css` /
  `locales/{zh-CN,en}.json`），由 `xadmin-ext` 构建为 runtime 扩展产物。

## 二、上手步骤

```bash
# 1. 清单自检（含导入边界 / 种子 / 词条深度校验）
python manage.py xadmin package validate . --deep --json

# 2. 本地调试运行时插件（校验 → 加载 → 启用 → 输出状态与扩展点）
python manage.py xadmin dev . --once --json

# 3. 构建独立前端扩展（xadmin-ext 来自 @xadmin-io/cli；宿主仓内可用 pnpm build:runtime-extension）
xadmin-ext frontend --out dist-ext

# 4. 打包一体离线包（后端插件 + 前端扩展产物）
python manage.py xadmin package build . \\
  --frontend-dir dist-ext/$frontend_dir/0.1.0 \\
  --output $frontend_dir-0.1.0.xadminpkg --force --json

# 5. 安装并启用（同时落位后端 runtime 插件与前端扩展）
python manage.py xadmin runtime install $frontend_dir-0.1.0.xadminpkg --enable --json

# 6. 严格权限模式：显式授予菜单注册权限
python manage.py xadmin package grant $package extension.register
```

## 三、约定与边界

- 菜单由 `plugin.py` 经 `xadmin_host.register_menu` 登记（权限 `extension.register`，清单
  `sandbox` 默认 `mode="subprocess"`），前端按 `component="extensions/$frontend_dir/index"` 命中
  runtime 扩展 `pages` 贡献；权限申请须管理员授权，生产发布需签名归档并在安装后执行
  `xadmin package grant`，严格模式才会放行；
- `frontend/entry.ts` 仅用 `vue` 的 `h()` / `defineComponent` 编写页面组件，不依赖
  `@vitejs/plugin-vue`，`xadmin-ext` 只需 `vite` 即可构建；
- 前端扩展源码通过 `--frontend-dir` 单独打入 `.xadminpkg`（归档 `frontend/` 前缀）；
- 默认 `backend.apps` 为空（纯 runtime 热加载，`requires_restart=false`）；加
  `--with-demo-model` 时会装配 Django app 并写入 `backend.apps`，此时需 `xadmin package install`、
  迁移与种子装载。
"""
