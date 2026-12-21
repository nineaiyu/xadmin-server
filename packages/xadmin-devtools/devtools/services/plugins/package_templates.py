#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""v2 包脚手架模板（``xadmin package create`` 专用产物：清单 / 分发根 / 前端词条）。

产物以 ``xadmin.json``（schemaVersion 2）作为身份声明，其余后端模块模型
（apps / config / modules / 模型 / 种子）复用 :mod:`.templates_backend`；
占位符沿用 ``string.Template`` 的 ``$name`` / ``${name}``。
"""

PYPROJECT_V2_TEMPLATE = """\
# $display_name：xadmin 插件包（由 `python manage.py xadmin package create` 生成）。
#
# 安装与启用（在宿主工程 xadmin-server 目录内执行）：
#   1. python manage.py xadmin package install <插件目录>
#      （一条命令完成：校验 → 可编辑安装 → 写 XADMIN_APPS → 迁移 → 灌种子 → doctor 自检；
#       首次安装若 app 尚未进入当前进程 INSTALLED_APPS 会自动子进程续跑，否则提示 pending-restart）
#   2. 重启进程（装配与模块声明在启动期解析）
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "$frontend_dir"
version = "$plugin_version"
description = "$display_name：xadmin 插件"
readme = "README.md"
requires-python = ">=3.14"
# 宿主提供 Django / DRF 与框架内核 common：插件不重复声明宿主依赖
dependencies = []

[project.entry-points."xadmin.packages"]
# 条目名 = 包 id（与 xadmin.json 的 id 一致）；条目值 = 统一包清单提供方（返回包内 xadmin.json 路径）
$package = "$package:package_manifest"

[tool.hatch.build.targets.wheel]
packages = ["$package"]
"""

PACKAGE_INIT_V2_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""$display_name（xadmin 插件，由 ``manage.py xadmin package create`` 生成）。

插件身份声明在包内 ``xadmin.json``（schemaVersion 2 统一包清单）：
``package_manifest()`` 是 ``pyproject.toml`` 里
``[project.entry-points."xadmin.packages"]`` 的提供方，供宿主工具链与分发包元数据
识别插件身份（id / 版本 / 宿主版本区间 / app / 模块 / 前端扩展点 / seeds）。
"""

$imports

__version__ = "$plugin_version"


def package_manifest() -> Path:
    """返回包内统一包清单 ``xadmin.json`` 的路径。"""
    return Path(__file__).with_name("xadmin.json")
'''

TESTS_V2_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件骨架冒烟测试：v2 清单 / 种子 / 包结构自洽（不依赖数据库）。

在宿主工程内执行：``uv run pytest <插件目录>/tests -q``。
"""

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
    assert manifest["backend"]["apps"] == ["$package"]
    assert manifest["version"] == "$plugin_version"


def test_seed_manifest_lists_seed_files() -> None:
    manifest = _load_json(PACKAGE_DIR / "seeds" / "manifest.json")
    assert manifest["app"] == "$package"
    assert [item["name"] for item in manifest["files"]] == ["menu.json", "menumeta.json"]


def test_seed_files_are_json_arrays() -> None:
    assert isinstance(_load_json(PACKAGE_DIR / "seeds" / "menu.json"), list)
    assert isinstance(_load_json(PACKAGE_DIR / "seeds" / "menumeta.json"), list)
'''

README_V2_TEMPLATE = """\
# $display_name

由 `python manage.py xadmin package create $frontend_dir` 生成的 xadmin 插件骨架：宿主仓内
Django app 插件包 + v2 统一包清单（`xadmin.json`，schemaVersion 2）、独立迁移、静态种子与可选前端扩展页。

$trust_table
## 一、安装与启用

在宿主工程 `xadmin-server` 目录执行（`xadmin plugin install` 会复制后端到 `plugins/<id>/`、
前端 `frontend/` 到 `xadmin-client/src/extensions/<dir>/`，再安装依赖 / 注册 / 迁移 / 种子 / 自检）：

```bash
python manage.py xadmin plugin install <插件目录> --server-dir . --client-dir ../xadmin-client
# 仅后端：python manage.py xadmin package install <插件目录>
$migrate_step
```

首次安装时 `XADMIN_APPS` 在进程启动期装配：命令会自动用子进程续跑迁移 / 种子 / 自检；
若输出 `pending-restart`（子进程不可用或已重跑仍缺 app），重启宿主进程后重跑同一条命令即可续完。
结束后按输出提示重启进程（装配期读取的配置 / 路由 / 模块声明随之生效）。
`load_init_json` 已由 `install` 内置执行，无需单独再跑。
可编辑安装的插件不在 `uv.lock` 内：后续同步依赖请用 `uv sync --all-groups --inexact`（或 `uv sync --inexact`），
标准 `uv sync` 会卸载它（`XADMIN_APPS` 仍保留，需重跑 `xadmin package install <插件目录>` 或按 doctor 提示恢复）。
清单自检：`python manage.py xadmin package validate <插件目录> --deep --json`。

## 二、验证

$verify_block

## 三、前端页面

$frontend_block

## 四、约定与边界

- 宿主源码 Django app 以宿主 app 全权限运行（无运行时权限 / 沙箱隔离）；清单 `permissions` / `sandbox`
  只约束 runtime `plugin.py` 通道（本默认模板不生成 `plugin.py`，也不输出这两个字段）。
- 权限点是数据：新增 action 后同步 `seeds/menu.json` / `seeds/menumeta.json`，再跑
  `python manage.py sync_menu_permissions --dry-run` 确认「缺口 0 条」——**未入库的权限点 = 非超管恒 403**。
- `xadmin.json` 是 v2 统一包清单（`schemaVersion: 2`）：`id` / `name` / `version` / `kind` /
  `host` 版本区间 / `sdk.backend` / `sdk.frontend` / `requires` / `contracts` / `modules` /
  `backend.apps` / `frontend.extensions` / `seeds` / `data`，形状与宿主
  `common/core/package/manifest.py` 的校验口径一致。
- 后端从 `common.plugin_sdk`、前端从 `@/sdk/plugin` 导入稳定面，不依赖会随宿主重构移动的内部路径；
  稳定面清单见宿主 `docs/guide/plugin-15min.md`。
- 视图类与 `@action` 方法的 docstring 首行即菜单显示名（≤24 字、不带句号）。
- 同一 `(path, method)` 只登记一个权限码；共享端点用 `@shared_permissions` 在视图声明处登记。
- 停用 ≠ 卸载：模块停用只做隐藏与拦截（路由 404 / 菜单权限点不可见 / 任务不注册），
  彻底移除统一走 `python manage.py xadmin package remove $package --confirm $package`（保留数据，按输出提示重启）。
"""

LOCALE_ZH_TEMPLATE = """\
# $display_name 扩展词条（顶层键为扩展命名空间；zh-CN / en 键集合保持对称）
$locale_name:
  title: $display_name
  permissions:
    list: 列表
    create: 新建
    retrieve: 详情
    update: 更新
    destroy: 删除
"""

LOCALE_EN_TEMPLATE = """\
# $display_name extension messages (top-level key is the extension namespace; zh-CN / en keys must stay symmetric)
$locale_name:
  title: $display_name
  permissions:
    list: List
    create: Create
    retrieve: View
    update: Update
    destroy: Delete
"""
