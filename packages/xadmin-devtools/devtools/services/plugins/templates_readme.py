#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件脚手架 README 模板（``xadmin package create`` 各模板生成的分发根 README）。

从 :mod:`.templates_runtime` 拆出（文件行数门禁）：正文含信任模型表、两条启用路线与
首次安装 / `uv sync` / 严格模式隔离前提口径。
"""

RUNTIME_README_TEMPLATE = """\
# $display_name

由 `python manage.py xadmin package create $frontend_dir --template $template` 生成的 xadmin 插件骨架：
v2 统一包清单（`xadmin.json`）+ 可选运行时入口 `plugin.py`（`on_load` / `on_enable` / `on_disable` /
`on_unload`）+ 最小模块 / 种子 / 测试。

$trust_table
## 一、两条启用路线（二选一，不建议同时启用）

`create` 默认输出到 `<PROJECT_DIR>/plugins/<插件名>`（分发包根含 `pyproject.toml` 与内层包目录），
**不是**运行时根目录 `plugins_runtime/`（运行时布局为 `<运行时根>/<package_id>/xadmin.json`）。

### 路线 A：宿主源码 Django app（模型 / 迁移 / 种子 / 菜单权限点）

含包内 `frontend/` 源码时推荐一条命令安装（后端复制到 `plugins/<id>/`、前端复制到
`xadmin-client/src/extensions/<dir>/`，随后自动安装依赖 / 注册 / 迁移 / 种子 / 自检）：

```bash
# 1. 清单校验与本地调试（宿主工程 xadmin-server 根目录执行）
python manage.py xadmin package validate <插件目录> --deep --json
python manage.py xadmin dev <插件目录> --once --json

# 2. 一条命令安装到 server/client（--restart 可选自动重启开发栈）
python manage.py xadmin plugin install <插件目录> --server-dir . --client-dir ../xadmin-client

# 仅后端落库 / 不安装前端时也可直接：
python manage.py xadmin package install <插件目录>

# 3. 重启进程（装配 / 路由 / 模块声明在启动期读取）
docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy
```

首次安装时 app 尚未进入当前进程 `INSTALLED_APPS`：`install` 会自动用子进程续跑迁移 / 种子 / 自检；
若输出 `pending-restart`（子进程不可用或已重跑仍缺 app），重启宿主后重跑同一条命令即可续完。
可编辑安装的插件不在 `uv.lock` 内：后续同步依赖请用 `uv sync --all-groups --inexact`（或 `uv sync --inexact`），
标准 `uv sync` 会卸载它（`XADMIN_APPS` 仍保留，按 doctor 提示或重跑 `package install` 恢复）。

### 路线 B：运行时托管（`plugin.py` 生命周期 / 扩展点 / 热加载，不适用模型与迁移）

```bash
# 打包后安装并启用（同时支持 --dir <运行时根>，默认 <PROJECT_DIR>/plugins_runtime）
python manage.py xadmin package build <插件目录> --output <插件目录>/<id>-<version>.xadminpkg --force
python manage.py xadmin runtime install <插件目录>/<id>-<version>.xadminpkg --enable --json

# 或目录托管：把内层包目录（含 xadmin.json 与 plugin.py）放到 <运行时根>/<package_id>/
mkdir -p plugins_runtime && cp -R <插件目录>/$package plugins_runtime/$package
python manage.py xadmin runtime enable $package --dir plugins_runtime --json
```

两条路线不建议对同一插件同时启用：同一清单会被 Django app 与运行时管理器各加载一次。
**严格模式隔离前提**：默认 `sandbox.mode="subprocess"`（安全默认）；生产严格模式下第三方 subprocess
需要宿主实测生效的 OS 隔离（`bwrap` 或 `XADMIN_PLUGIN_WORKER_WRAPPER`），否则会被拒绝加载；
按环境满足隔离前提，或管理员逐包 `xadmin package inprocess-opt-in $package`，口径见
`docs/guide/plugin-quickstart.md` §六 与 `docs/architecture/plugin-security-and-trust.md`。

## 二、约定与边界

- 清单 `permissions` 声明最小权限（subprocess：`extension.register` / `event.subscribe`；
  `--trusted-inprocess` 另外声明 `service.register`），`sandbox` 默认 `mode="subprocess"`
  （5000ms / 4 并发）：`plugin.py` 在子进程 worker 内运行，`on_enable` 经 `import xadmin_host`
  调用受控宿主 API（`register_extension` / `register_menu` / `register_route` /
  `emit_event` / `get_config`），权限申请仍须管理员授权。
- `permissions` / `sandbox` 只约束 runtime `plugin.py` 通道；路线 A 的宿主源码 Django app 以宿主 app
  全权限运行，不受沙箱与权限清单限制。
- 确需进程内 `ctx` 能力的受信插件才使用 `--trusted-inprocess`（或等价环境变量
  `XADMIN_PACKAGE_TRUSTED_INPROCESS=1`）生成 `mode="inprocess"` 版本；严格模式运行时仍须管理员
  `xadmin package inprocess-opt-in $package` 逐包授权。
- 生产发布需签名归档（可信公钥）并在安装后显式授权（`xadmin package grant`），严格模式才会放行。
- 模块默认 `optional`：`core` / `standard` 预设下默认关闭，需 `python manage.py xadmin module enable <模块 id>`
  后重启生效；`full` 预设默认开启。
- 插件从 `common.plugin_sdk`（或 `xadmin.sdk`）导入稳定面，不依赖宿主内部实现路径。
- 权限点是数据：新增 action 后同步 `seeds/menu.json` / `seeds/menumeta.json`，再跑
  `python manage.py sync_menu_permissions --dry-run` 确认「缺口 0 条」。
- 停用 / 卸载默认保留数据；彻底移除统一走
  `python manage.py xadmin package remove <package_id> --confirm <package_id>`（按输出提示重启）。
"""

ADAPTER_README_TEMPLATE = """\
# $display_name

由 `python manage.py xadmin package create $frontend_dir --template adapter` 生成的宿主源码适配器骨架：
v2 统一包清单（`xadmin.json`）+ 扩展点定义与贡献示例 `adapter.py`（自定义扩展点）+
`apps.py::ready()` 装配登记；不含路由与模型产物，不生成 `plugin.py`。

$trust_table
## 一、安装与启用（宿主源码 Django app）

```bash
# 1. 清单校验（宿主工程 xadmin-server 目录内）
python manage.py xadmin package validate <插件目录> --deep --json

# 2. 本地调试：按 v2 清单加载并观测（无 plugin.py 时为声明式插件）
python manage.py xadmin dev <插件目录> --once --json

# 3. 安装 / 启用
python manage.py xadmin package install <插件目录> --dry-run
python manage.py xadmin package install <插件目录>
# 结束后按输出提示重启进程（装配期读取 XADMIN_APPS / ready() 登记随之生效）
```

## 二、约定

- 本模板只走宿主源码 Django app 通道（`apps.py::ready()` 定义扩展点并登记贡献，宿主全权限），
  清单不声明 `permissions` / `sandbox`（这两项只对 runtime `plugin.py` 通道生效）；
  若后续增加 `plugin.py` 走运行时，再按需补清单 `permissions` 与 `sandbox`。
- `adapter.py` 的 `register_adapter()` 幂等定义示例扩展点 `<包名>.adapter` 并登记贡献 `<包名>.adapter`；
  需要更多扩展点时直接用 `ctx.register_extension` / `hub.register` 向标准或自定义扩展点贡献，权限作用域内 runtime 通道可用。
- 彻底移除统一走 `python manage.py xadmin package remove <package_id> --confirm <package_id>`（保留数据，按提示重启）。
"""

WIDGET_README_TEMPLATE = """\
# $display_name

由 `python manage.py xadmin package create $frontend_dir --template widget` 生成的前端扩展骨架
（`xadmin-client/src/extensions/$frontend_dir/`：`defineExtension` 贡献 + 组件 + 词条 + 样式 + README）
以及最小后端清单包（`xadmin.json`，无 Django app）。

$trust_table
## 一、上手三步

```bash
# 1. 校验清单（最小后端清单包可直接 validate / build / install）
python manage.py xadmin package validate <插件目录> --deep --json

# 2. 本地调试清单加载结果
python manage.py xadmin dev <插件目录> --once --json

# 3. 接入宿主前端（pnpm dev 或 pnpm build）
cd xadmin-client && pnpm dev
```

前端扩展目录已按约定放在 `xadmin-client/src/extensions/$frontend_dir/`：`defineExtension` 的
`id` 与目录一致，`locales/{zh-CN,en}.yaml` 顶层键为 `$locale_name`（zh/en 对称）。
清单中的 `permissions` / `sandbox` 只对 runtime `plugin.py` 通道生效（本模板为宿主前端 bundled 扩展，
不生成 `plugin.py`）；如后续改为运行时插件，生产严格模式需满足隔离前提（`bwrap` / `XADMIN_PLUGIN_WORKER_WRAPPER`
或管理员 `xadmin package inprocess-opt-in <id>`）并按需 `xadmin package grant` 授权。
彻底移除统一走 `python manage.py xadmin package remove <package_id> --confirm <package_id>`（保留数据，按提示重启）。
"""

FULLSTACK_RUNTIME_README_TEMPLATE = """\
# $display_name

由 `python manage.py xadmin package create $frontend_dir --template fullstack-runtime` 生成的
独立前端 + 运行时后端插件骨架：后端 `plugin.py`（默认 `sandbox.mode="subprocess"`，`on_enable`
经 `import xadmin_host` 调 `register_menu` 注册 `core.menu.provider` 菜单）与包内独立前端源码
`frontend/`（不依赖宿主 `xadmin-client` 仓）。

$trust_table
## 一、产物结构

- `$package/xadmin.json`：v2 统一包清单（`frontend.mode="runtime"` / 前端扩展 `$frontend_dir`）；
- `$package/plugin.py`：运行时入口（默认 subprocess，经 `xadmin_host.register_menu` 登记菜单
  `extensions/$frontend_dir/index`）；确需进程内 `ctx.register_menu` 的受信插件用
  `--trusted-inprocess`（或等价环境变量 `XADMIN_PACKAGE_TRUSTED_INPROCESS=1`）生成 inprocess 版本；
- `frontend/`：独立前端扩展源码（`xadmin.extension.json` / `entry.ts` / `style.css` /
  `locales/{zh-CN,en}.json`），由 `xadmin-ext` 构建为 runtime 扩展产物。

## 二、上手步骤

`manage.py` 只存在于宿主工程根：步骤 1-3 可用独立 `xadmin` / `xadmin-ext` CLI 在任意目录执行
（`<插件目录>` 替换为当前目录的绝对/相对路径）；步骤 4-6 依赖宿主 DB / 控制面，在宿主 `xadmin-server` 根执行。

```bash
# 1. 清单自检（含导入边界 / 种子 / 词条深度校验）
xadmin package validate <插件目录> --deep --json

# 2. 本地调试运行时插件（校验 → 加载 → 启用 → 输出状态与扩展点）
xadmin dev <插件目录> --once --json

# 3. 构建独立前端扩展（xadmin-ext 来自 @xadmin-io/cli；宿主仓内可用 pnpm build:runtime-extension）
xadmin-ext frontend --out dist-ext

# 4. 打包一体离线包（后端插件 + 前端扩展产物；宿主根执行）
python manage.py xadmin package build <插件目录> \\
  --frontend-dir dist-ext/$frontend_dir/$plugin_version \\
  --output $frontend_dir-$plugin_version.xadminpkg --force --json

# 5. 安装并启用（同时落位后端 runtime 插件与前端扩展）
python manage.py xadmin runtime install $frontend_dir-$plugin_version.xadminpkg --enable --json

# 6. 严格权限模式：显式授予菜单注册权限
python manage.py xadmin package grant $package extension.register
```

加 `--with-demo-model` 时会装配 Django app 并写入 `backend.apps`：需另走
`python manage.py xadmin package install <插件目录>` → 重启进程（首次安装可能提示 `pending-restart`，
重启后重跑同一条命令）。

## 三、约定与边界

- 菜单由 `plugin.py` 经 `xadmin_host.register_menu` 登记（权限 `extension.register`，清单
  `sandbox` 默认 `mode="subprocess"`），前端按 `component="extensions/$frontend_dir/index"` 命中
  runtime 扩展 `pages` 贡献；权限申请须管理员授权，生产发布需签名归档并在安装后执行
  `xadmin package grant`，严格模式才会放行。
- **严格模式隔离前提**：生产严格模式下第三方 subprocess 需宿主实测生效的 OS 隔离（`bwrap` 或
  `XADMIN_PLUGIN_WORKER_WRAPPER`），否则会被拒绝加载；按环境满足前提或管理员逐包
  `xadmin package inprocess-opt-in $package`（口径见 `docs/guide/plugin-quickstart.md` §六）。
- `frontend/entry.ts` 仅用 `vue` 的 `h()` / `defineComponent` 编写页面组件，不依赖
  `@vitejs/plugin-vue`，`xadmin-ext` 只需 `vite` 即可构建；
- 前端扩展源码通过 `--frontend-dir` 单独打入 `.xadminpkg`（归档 `frontend/` 前缀）；
- 默认 `backend.apps` 为空（纯 runtime 热加载，`requires_restart=false`）；加
  `--with-demo-model` 时会装配 Django app 并写入 `backend.apps`，此时需 `xadmin package install`、
  迁移与种子装载。
- 模块默认 `optional`：`core` / `standard` 预设下默认关闭；彻底移除统一走
  `python manage.py xadmin package remove <package_id> --confirm <package_id>`（保留数据）。
"""
