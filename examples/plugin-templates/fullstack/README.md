# Plugin Template Fullstack

由 `python manage.py xadmin package create plugin-template-fullstack --template fullstack` 生成的 xadmin 插件骨架：
v2 统一包清单（`xadmin.json`）+ 可选运行时入口 `plugin.py`（`on_load` / `on_enable` / `on_disable` /
`on_unload`）+ 最小模块 / 种子 / 测试。

| 模板 | 信任模型 | 启用命令 | 是否需要重启 |
| --- | --- | --- | --- |
| 省略（默认）/ `backend` | 宿主源码 Django app（`backend` 另含 `plugin.py`） | `python manage.py xadmin package install <插件目录>` | 需要重启 |
| `fullstack` | 宿主源码 Django app + runtime 插件（两者，二选一） | 路线 A：`package install`；路线 B：`package build` + `runtime install --enable` | 路线 A 需重启；路线 B 热加载 |
| `fullstack-runtime` | runtime 插件（`--with-demo-model` 时另含 Django app） | `package build` + `runtime install --enable`（带模型时再 `package install`） | 默认否；带模型需重启 |
| `adapter` | 宿主源码 Django app（`apps.py::ready()` 登记） | `python manage.py xadmin package install <插件目录>` | 需要重启 |
| `widget` | 前端扩展（bundled，随宿主前端构建；附最小清单包） | `cd xadmin-client && pnpm dev`（或 `pnpm build`） | 重新构建宿主前端 |

说明：清单 `permissions` / `sandbox` 只约束 runtime `plugin.py` 通道；宿主源码 Django app 以宿主 app 全权限运行。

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
mkdir -p plugins_runtime && cp -R <插件目录>/plugin_template_fullstack plugins_runtime/plugin_template_fullstack
python manage.py xadmin runtime enable plugin_template_fullstack --dir plugins_runtime --json
```

两条路线不建议对同一插件同时启用：同一清单会被 Django app 与运行时管理器各加载一次。
**严格模式隔离前提**：默认 `sandbox.mode="subprocess"`（安全默认）；生产严格模式下第三方 subprocess
需要宿主实测生效的 OS 隔离（`bwrap` 或 `XADMIN_PLUGIN_WORKER_WRAPPER`），否则会被拒绝加载；
按环境满足隔离前提，或管理员逐包 `xadmin package inprocess-opt-in plugin_template_fullstack`，口径见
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
  `xadmin package inprocess-opt-in plugin_template_fullstack` 逐包授权。
- 生产发布需签名归档（可信公钥）并在安装后显式授权（`xadmin package grant`），严格模式才会放行。
- 模块默认 `optional`：`core` / `standard` 预设下默认关闭，需 `python manage.py xadmin module enable <模块 id>`
  后重启生效；`full` 预设默认开启。
- 插件从 `common.plugin_sdk`（或 `xadmin.sdk`）导入稳定面，不依赖宿主内部实现路径。
- 权限点是数据：新增 action 后同步 `seeds/menu.json` / `seeds/menumeta.json`，再跑
  `python manage.py sync_menu_permissions --dry-run` 确认「缺口 0 条」。
- 停用 / 卸载默认保留数据；彻底移除统一走
  `python manage.py xadmin package remove <package_id> --confirm <package_id>`（按输出提示重启）。
