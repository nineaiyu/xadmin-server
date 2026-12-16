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

宿主 ``PluginRuntimeManager`` 按约定加载本模块，在权限作用域与沙箱内调用：
``register(ctx)``（启用时装配）/ ``on_load`` / ``on_enable`` / ``on_disable`` / ``on_unload``。
清单已声明最小权限（service.register / extension.register / event.subscribe）与默认沙箱声明。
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
v2 统一包清单（`xadmin.json`）+ 运行时入口 `plugin.py`（`register` / `on_load` / `on_enable` /
`on_disable` / `on_unload`）+ 最小模块 / 种子 / 测试。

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
  `sandbox` 声明默认执行策略（inprocess / 5000ms / 4 并发）；插件内受控注册面会自动校验权限。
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

- 清单 `permissions` 含 `capability.register` / `extension.register`，`sandbox` 为默认声明。
- `adapter.py` 的 `register_adapter()` 幂等登记能力 `<包名>.adapter`；需要更多扩展点时改用
  `ctx.provide_capability` / `ctx.register_extension`（权限作用域内）。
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
"""
