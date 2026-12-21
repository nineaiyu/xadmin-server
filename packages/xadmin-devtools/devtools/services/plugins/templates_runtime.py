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
``extension.register`` / ``event.subscribe``，宿主按权限校验执行）。
需要 ``ctx.provide_service`` 等进程内能力的受信插件可用 ``xadmin package create
--trusted-inprocess``（或等价环境变量 ``XADMIN_PACKAGE_TRUSTED_INPROCESS=1``）生成 inprocess 版本。
"""

$imports

import xadmin_host

VALUE = "v1"


def search(query: str, context: Any = None) -> list[dict[str, Any]]:
    """示例搜索扩展点贡献（core.search.provider）：按查询返回一条命中。"""
    return [{"title": "$display_name", "value": f"{VALUE}:{query}"}]


def on_load(ctx: Any = None) -> None:
    """模块加载完成回调。"""


def on_enable(ctx: Any = None) -> None:
    """插件启用回调：经宿主代理登记搜索扩展点贡献（权限 extension.register）。"""
    xadmin_host.register_extension(
        "core.search.provider",
        "$package.search",
        "search",
        priority=0,
        replace=True,
    )


def on_disable(ctx: Any = None) -> None:
    """插件禁用回调（宿主按上下文自动撤销贡献）。"""


def on_unload(ctx: Any = None) -> None:
    """插件卸载回调。"""
'''

APPS_ADAPTER_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""$display_name 适配器 AppConfig：应用装配时注册适配器扩展点贡献。"""

$imports


class $config_class(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "$package"
    verbose_name = "$display_name"

    def ready(self) -> None:
        """应用就绪时注册适配器扩展点贡献（幂等，``replace=True``）。"""
        register_adapter()
'''

ADAPTER_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""$display_name 适配器示例：自定义扩展点定义与贡献。

最小适配器形态：本模板经 ``apps.py::ready()``（宿主源码 Django app 装配）定义扩展点并登记
贡献，以宿主 app 全权限运行（清单不声明 runtime 权限 / 沙箱）；若后续增加 ``plugin.py``
走运行时，再改用 ``register(ctx)`` 并在清单声明所需 ``permissions`` / ``sandbox``。
"""

$imports

EXTENSION_POINT_ID = "$package.adapter"
PACKAGE_ID = "$package"


def adapter_handle(payload: Any = None, context: Any = None) -> dict[str, Any]:
    """示例适配器处理函数：返回统一回执结构。"""
    return {"adapter": PACKAGE_ID, "ok": True, "payload": payload}


def register_adapter() -> Any:
    """向宿主定义示例扩展点并登记贡献（重复调用幂等：``replace=True``）。"""
    hub = get_extension_hub()
    hub.registry.define(
        EXTENSION_POINT_ID,
        category="adapter",
        description="$display_name 适配器扩展点",
        metadata={"contract": "provider(payload=None, context=None) -> dict"},
        replace=True,
    )
    return hub.register(
        EXTENSION_POINT_ID,
        f"{PACKAGE_ID}.adapter",
        adapter_handle,
        package=PACKAGE_ID,
        replace=True,
    )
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
    assert manifest["version"] == "$plugin_version"
    # 宿主源码 Django app 通道：不声明只对 runtime plugin.py 生效的 permissions / sandbox
    assert "permissions" not in manifest
    assert "sandbox" not in manifest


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
    assert manifest["version"] == "$plugin_version"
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
  version: "$plugin_version",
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
