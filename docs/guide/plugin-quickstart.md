# 插件三步接入指南（第三方开发者 · 零宿主改码）

> 面向**不改宿主源码**的第三方开发者：用 3 步把插件跑起来——**脚手架 → 本地调试 → 安装 / 托管启用**。
> 本文是「最短闭环」；完整 CRUD / 审批 / AI 模板与发布流程见 [plugin-15min.md](plugin-15min.md)，
> 机制与边界见 [plugin-development.md](plugin-development.md)，
> 架构设计见 [plugin-framework.md](../architecture/plugin-framework.md)，
> 全量 API 见 [plugin-api-reference.md](plugin-api-reference.md) 与 [plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md)，
> CLI / HTTP 管理端点与环境变量见 [plugin-api-reference-cli.md](plugin-api-reference-cli.md)，前端 SDK 见
> [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)。

## 零、前置条件（约 1 分钟）

| 项 | 要求 | 自检 |
| --- | --- | --- |
| 宿主版本 | 6.0.0（事实源 `server/const.py` 的 `VERSION`）；清单 `host` 默认 `>=6.0,<7` | `uv run python manage.py xadmin package validate <插件目录> --json` |
| Python / uv | Python 3.14 + `uv` | `uv --version` |
| Node / pnpm（仅前端产物） | Node ≥ 26、pnpm ≥ 11 | `node -v && pnpm -v` |
| 前端仓 | `--template fullstack` / `widget` 需同级 `xadmin-client`（否则 `--frontend-root` 或 `XADMIN_CLIENT_DIR`）；`--template fullstack-runtime` 自带独立前端源码，**不需要宿主前端仓** | `ls ../xadmin-client/package.json` |
| 前端扩展构建工具 | `@xadmin-io/cli` 的 `xadmin-ext`（`npm i -g @xadmin-io/cli` 后直接用；`xadmin-client/` 内可用 `pnpm build:runtime-extension`；宿主根目录无该 bin，`pnpm exec xadmin-ext` 不可用，npmjs latest 1.0.2） | `xadmin-ext --help` |


以下命令默认在 `xadmin-server/` 目录执行；用 `uv run python manage.py xadmin ...` 或已安装的 `xadmin ...`
console script（由独立分发包 `xadmin-cli` 唯一声明，实现与 `manage.py xadmin` 同源）。**文件类命令零宿主可用**：未显式设置
`DJANGO_SETTINGS_MODULE` 且无法发现 `server.settings` 时自动回退 `xadmin_cli.minimal_settings`（`package create/validate/build/verify`、
`dev init`、`dev <dir> --once` 等可在任意目录执行）；依赖宿主模型 / DB 的命令与 `dev up` 在无宿主 `manage.py` 时走最小运行时（见下）。
`xadmin package create` 把 `my-notes` / `my_notes` 归一为：包 id `my_notes`、组件名 `MyNotes`、前端目录 `my-notes`，缺省输出到 `plugins/my-notes`。

## 一、三步主路径

### 第 1 步：生成骨架

> 可选第 0 步：`uv run python manage.py xadmin dev init --dir ./xadmin-dev` 生成最小开发工作区；
> 或 `uv run python manage.py xadmin dev up --dir ./xadmin-dev --with-demo [--isolated-db] [--container]` 一键补齐工作区 → `migrate` /
> `load_init_json` / 演示数据（`admin/admin123`）→ 本地子进程或独立容器启动宿主（`--isolated-db` 使用独立开发库，`xadmin dev clean` 清理；
> `--container` 用 `xadmin-server:latest` 拉起独立容器；`--dry-run` 只看计划、`--no-serve` 只准备不启动）。
> 工作区没有宿主 `manage.py` 时自动走最小运行时：镜像按 `--runtime-image` > `XADMIN_RUNTIME_IMAGE` > `nineaiyu/xadmin-server:<VERSION>` 解析，
> DB 步骤与 `runserver` 经 `docker exec` 在常驻容器内执行；`--host-repo <path>` 可显式指定宿主仓库；Docker 不可用会给出结构化问题与指引。

```bash
# 完整插件（后端 CRUD 示例 + 运行时入口 plugin.py + 前端扩展页 + 种子/测试）
uv run python manage.py xadmin package create my-notes --template fullstack --with-demo-model

# 先看将生成哪些文件（不落盘）
uv run python manage.py xadmin package create my-notes --template fullstack --with-demo-model --dry-run
```

产物（`fullstack` + `--with-demo-model` + 找到前端仓根）：

```text
plugins/my-notes/                     # 分发包根（pyproject.toml 在此）
├── pyproject.toml                    # [project.entry-points."xadmin.packages"] my_notes = "my_notes:package_manifest"
├── README.md
└── my_notes/                         # 包目录（xadmin.json 与 apps.py / plugin.py 同级）
    ├── xadmin.json                   # v2 清单：id / version / host / sdk / permissions / sandbox / modules / backend / frontend / seeds
    ├── plugin.py                     # 运行时入口：register(ctx) / on_load / on_enable / on_disable / on_unload / on_activate / on_deactivate
    ├── apps.py  config.py  modules.py
    ├── models.py  serializers.py  views.py  urls.py
    ├── migrations/0001_initial.py
    ├── seeds/{manifest,menu,menumeta}.json
    └── tests/test_plugin_smoke.py
../xadmin-client/src/extensions/my-notes/   # 前端扩展页：index.vue / utils/{api.ts,hook.tsx} / locales/{zh-CN,en}.yaml
```

**分支模板**（只需其它形态时替换 `--template`，差异见 §二）：

```bash
uv run python manage.py xadmin package create my-notes --template fullstack-runtime  # 独立前端源码 + 运行时后端（不需宿主前端仓）
uv run python manage.py xadmin package create my-notes --template backend   # 仅后端 + plugin.py（强制无前端）
uv run python manage.py xadmin package create my-notes --template adapter   # 能力适配器（无路由 / 模型）
uv run python manage.py xadmin package create my-notes --template widget    # 前端 defineExtension 扩展（需前端仓根）
```

**`fullstack-runtime` 主路径**（第三方最简闭环，不依赖宿主前端仓）：骨架在包根生成 `frontend/`（`xadmin.extension.json` / `entry.ts` / `style.css` / `locales/{zh-CN,en}.json`）与 `xadmin.json` / `plugin.py`（默认 `backend.apps=()`、`runtime.capabilities=["menus","extensions","frontend"]`）。清单 `sandbox.mode` **默认 `subprocess`**（安全默认）：`plugin.py` 采用子进程契约（`import xadmin_host` + `on_load` / `on_enable` / `on_disable` / `on_unload`，`on_enable` 经 `xadmin_host.register_menu` 登记菜单）；`--trusted-inprocess` / `XADMIN_PACKAGE_TRUSTED_INPROCESS=1` 仅生成期声明；严格模式运行时仍须管理员逐包 `xadmin package inprocess-opt-in <id>`。
构建独立前端产物并打入统一归档（`package create fullstack-runtime --with-demo-model` 的 `plugin.py` 同时提供后端 `models` 时再按路线 A / 授权说明处理）：

```bash
# ① 构建前端 runtime 扩展产物：<out>/<id>/<version>/xadmin.extension.json + entry.js + style.css + locales
xadmin-ext plugins/my-notes/frontend --out dist-ext --version 0.1.0
# ② 统一归档：写入 frontend/ 条目（校验和 / sbom 一并覆盖）
uv run python manage.py xadmin package build plugins/my-notes/my_notes \
  --frontend-dir dist-ext/my-notes/0.1.0 --output my_notes-0.1.0.xadminpkg --force
# ③ 校验并安装（含前端扩展装到 <extensions_dir>/my-notes/0.1.0/）
uv run python manage.py xadmin package verify my_notes-0.1.0.xadminpkg --json
uv run python manage.py xadmin runtime install my_notes-0.1.0.xadminpkg --json
# ④ 严格模式：先授权（托管包），再启用（grant 后热重载收敛）
uv run python manage.py xadmin package grant my_notes extension.register --json
uv run python manage.py xadmin runtime enable my_notes --json
```

**已有 Django app / v1 清单迁移**：存量 app 目录可 `xadmin package adopt <app_label|目录> [--output <xadmin.json>]` 生成 v2 清单草案（默认仅预览，不访问 DB）；v1 旧插件清单用 `xadmin package migrate-plugin <旧清单文件|目录> [--output ...]` 映射为 v2（缺省字段补默认并告警、未知字段记 `diff: dropped`、原文件只读），产物再用 `xadmin package validate <输出> --deep` 校验（问题码 `101/102/103/301/409`）。**v1 旧清单不再被发现**，旧格式只告警 `XADM-PKG-LEGACY-V1`，须先迁移为 v2 `xadmin.json`。

> 模板的完整生成产物样例见 [`examples/plugin-templates/`](../../examples/plugin-templates/README.md)（可直接对照或复制）。

### 第 2 步：本地验证（不装库、不重启）

```bash
# 清单校验（可选，dev 也会先校验）；--deep 追加深度校验（默认即严格：导入边界含延迟导入 / 种子权限点 / 前端贡献与导入边界 / 四向对账）
uv run python manage.py xadmin package validate plugins/my-notes --json
uv run python manage.py xadmin package validate plugins/my-notes --deep --json
# --strict 单独使用也隐含 --deep（等价写法）
uv run python manage.py xadmin package validate plugins/my-notes --strict --json

# 校验 → 独立运行时管理器加载并启用 → 输出状态 / 扩展点贡献 / 服务 / 能力 / health，然后退出清理
uv run python manage.py xadmin dev plugins/my-notes --once --json

# 持续监听：修改插件文件后自动热重载（默认 0.5 秒轮询；--json 按行输出 JSONL 事件）
uv run python manage.py xadmin dev plugins/my-notes --json
uv run python manage.py xadmin dev plugins/my-notes --interval 1
```

`xadmin dev` 使用**独立的** `PluginRuntimeManager`，不写 `.runtime-state.json`、不访问数据库、不修改宿主配置；
退出时移除插件并清理模块缓存与线程。`--once` 成功退出码 `0` / 失败 `1`；监听模式 `Ctrl-C` 优雅退出（`0`）。

一次成功的 `--once --json` 关键字段：

```json
{
  "ok": true,
  "package_id": "my_notes",
  "state": "enabled",
  "enabled": true,
  "registered": {"services": 1, "extensions": 1, "events": 0, "capabilities": 0, "extension_points": 0, "lifecycle_hooks": 0, "routes": 0},
  "services": {"count": 1},
  "extensions": [{"point_id": "core.search.provider", "contribution_id": "my_notes.search", "priority": 0}],
  "capabilities": [],
  "health": {"counts": {"total": 1, "by_state": {"enabled": 1, "...": 0}}},
  "problems": []
}
```

### 第 3 步：安装或托管启用 + 验收

插件有两条落位路线，按需要选一条（可同时使用）：

**路线 A：装进 Django 应用（完整插件 / CRUD / 菜单 / 权限点 / 迁移）**

```bash
# ① 预演（只打印计划：不写 config / 不装包 / 不迁移 / 不写库）
uv run python manage.py xadmin package install plugins/my-notes --dry-run

# ② 正式执行：校验 → 可编辑安装 → 写 XADMIN_APPS → migrate → load_init_json + 权限缺口扫描 → doctor
uv run python manage.py xadmin package install plugins/my-notes

# ③ 让装配期配置生效（路由 / 模块声明 / 种子 / 周期任务在启动期读取）
docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy
```

**路线 B：运行时托管（`plugin.py` 生命周期 / 扩展点 / 服务 / 热更新，免迁移与种子）**

运行时根目录约定：`<root>/<package_id>/xadmin.json` **直接位于插件子目录下**（与 `package create`
的分发包根不同，需拷贝内层包目录或使用离线包安装）。根目录缺省为 `XADMIN_PLUGIN_RUNTIME_DIR`，
再回落 `<PROJECT_DIR>/plugins_runtime`。

```bash
# 方式 1：目录托管
mkdir -p plugins_runtime
cp -R plugins/my-notes/my_notes plugins_runtime/my_notes
uv run python manage.py xadmin runtime list --json
uv run python manage.py xadmin runtime enable my_notes --json
uv run python manage.py xadmin runtime status my_notes --json
uv run python manage.py xadmin runtime health --json

# 方式 2：离线包（.xadminpkg）
uv run python manage.py xadmin package build plugins/my-notes --output /tmp/my_notes-0.1.0.xadminpkg
uv run python manage.py xadmin runtime install /tmp/my_notes-0.1.0.xadminpkg --json
uv run python manage.py xadmin package grant my_notes extension.register --json
uv run python manage.py xadmin runtime enable my_notes --json
```

说明：`xadmin runtime <动作>` 在**当前 CLI 进程**内完成发现 / 校验 / 加载或热更新，并把启用意图持久化到
`<root>/.runtime-state.json`（`auto` 探测到 DB 控制面时写 DB 期望状态，首次启用自动导入存量文件意图）。**长驻服务进程默认启用**启动期 `sync()` + 文件轮询（`XADMIN_PLUGIN_RUNTIME_WATCH`
缺省开启，显式设 `0/false/no/off` 可关闭；pytest / `migrate` / `test` / `xadmin` / `load_init_json` 等命令自动跳过），
因此服务运行中执行 `xadmin runtime enable/disable/reload/install/upgrade` 或修改 `plugins_runtime` 文件后自动热生效；也可由宿主显式调用 `get_runtime_host().sync()`。

**运行时插件还能注册什么（`inprocess`）**：`ctx.register_route(pattern, handler, ...)` 登记进程内 HTTP 路由（权限 `route.register`，**pattern 必须以宿主保留前缀 `^/api/xadmin-ext/<package_id>/` 开头**，否则抛 `RuntimeRouteError`；metadata 支持 `permission`（权限点，中间件 403 拒绝）与 `public`（须清单 `runtime.publicRoutes` 声明，匿名放行）；其余先走 DRF 认证（cookie 写方法要求同源 Origin / 可信 Referer，否则 403；未认证 401 JSON），再执行 `enforce_auth_policy`（fail-closed）与 `permission`；`XADMIN_RUNTIME_ROUTE_AUTH=0` 仅 `DEBUG`/`XADMIN_DEV_MODE` 生效；由 `RuntimePluginRouteMiddleware` 分发，处理器返回 `HttpResponse` 或 DRF `Response`；只读路由表 `GET /api/xadmin/plugins/routes`（权限点 `routes:SystemCodeGen`）与 `xadmin runtime routes [--json]`）；`ctx.register_menu(...)` / `ctx.register_menu_provider(...)` 向 `core.menu.provider` 贡献菜单（权限 `extension.register`）；`ctx.translate(key)` 读取包根 `locales/<lang>.json` 词条；`ctx.storage` 提供 runtime 插件 JSON 存储与声明式种子（`get` / `list` / `set` / `delete` / `clear` / `seed`，读 `data.read` / 写 `data.write`，按 `package_id` 隔离；`seed(collection, items, *, key_field="key", overwrite=False)` 幂等灌入；默认内存后端，宿主可切 Django ORM 后端 `devtools_runtime_plugin_record`；`cleanup()` / 卸载不清数据，需显式 `clear` 或 `xadmin runtime clear-storage <id> --confirm <id>`；详见 [生命周期与上下文 API §六](plugin-api-reference-lifecycle.md)）。清单 `runtime.seeds`（`[{collection, file, keyField?="key", overwrite?=false}]`）在加载 / 启用 / 热更新回调前自动幂等灌入。`subprocess` 插件走声明式扩展点 / 能力代理，并可经 `xadmin_host.register_menu` / `register_route`（worker 顶层函数代理）注册静态菜单与路由；runtime 插件仍不支持 Django 模型 / 迁移（走 Django-app 形态）。

**验收命令清单**：

```bash
uv run python manage.py xadmin package validate plugins/my-notes --json   # 清单 0 问题
uv run python manage.py xadmin dev plugins/my-notes --once --json         # 状态 enabled、problems 为空
uv run python manage.py xadmin runtime list --json                        # 插件出现、顺序正确
uv run python manage.py xadmin runtime status my_notes --json             # state / extensions / service_count
uv run python manage.py xadmin runtime health --json                      # ok=true、无 errors
uv run python manage.py xadmin package list --json                        # 路线 A：registered=true
uv run python manage.py doctor --plugin my_notes                          # 路线 A：插件自检
uv run python manage.py sync_menu_permissions --dry-run                   # 路线 A：期望「缺口 0 条」
uv run pytest plugins/my-notes/tests -q                                   # 骨架自带冒烟
```

## 二、模板选择矩阵

| 模板 | 产出 | 清单默认声明 | 需要前端仓根 | 推荐场景 |
| --- | --- | --- | --- | --- |
| `fullstack` | 后端 v2 骨架 + `plugin.py` + 种子 + 冒烟测试；找到前端仓根时生成 `src/extensions/<dir>/`；`--with-demo-model` 追加示例模型 / CRUD / 迁移 / 权限点 | `permissions=["service.register","extension.register","event.subscribe"]`；`sandbox` 默认声明；`modules` 1 个、`seeds=("seeds",)` | 可选（缺失时只生成后端并告警） | 完整插件（后端 CRUD + 前端页 + 运行时入口） |
| `fullstack-runtime` | 包根独立 `frontend/` 源码（`xadmin.extension.json` / `entry.ts` / `style.css` / `locales/{zh-CN,en}.json` / `README.md`，`entry.ts` 仅用 `vue` 的 `defineComponent`/`h` + `@xadmin-io/sdk` 的 `defineExtension`，贡献 `pages["extensions/<dir>/index"]`）+ 运行时 `plugin.py`（默认 `subprocess` 契约：`import xadmin_host` + `on_load/on_enable/on_disable/on_unload`）+ 冒烟测试；`--with-demo-model` 追加示例模型 / CRUD / 迁移 / 权限点 | 默认 `sandbox.mode="subprocess"`、`backend.apps=()`（纯 runtime 热加载，`requiresRestart=false`）、`frontend.mode="runtime"`、`permissions=["extension.register"]`、`runtime.capabilities=["menus","extensions","frontend"]`；`--with-demo-model` 时 `backend.apps=(id,)`；`XADMIN_PACKAGE_TRUSTED_INPROCESS=1` 生成 `inprocess` 契约版本 | **不需要**（`--no-frontend` 同用报 `XADM-PKG-001`） | 独立前端 + 运行时后端的一体包（免宿主前端仓 / 免迁移） |
| `backend` | 同 `fullstack` 后端 + `plugin.py` | 同上（`frontend.extensions=""`） | 强制不生成（忽略前端根） | 纯后端 API / 运行时扩展 |
| `adapter` | `pyproject.toml` / `README.md` / `xadmin.json` / `apps.py` / `adapter.py` / 冒烟测试（`adapter.py` 提供 `adapter_handle()` 与 `register_adapter()`，`apps.py::ready()` 装配登记能力） | `backend.apps=(id,)`、无 `modules` / `seeds`；`permissions=["capability.register","extension.register"]`；`sandbox` 默认声明 | 不需要 | 轻量能力适配（无路由 / 模型） |
| `widget` | 后端最小清单包（无 apps）+ `src/extensions/<dir>/`：`index.ts`（`defineExtension` + `registerExtension` 贡献 `shellSlots: navbar-actions`）、`Widget.vue`、`style.css`、`locales`、`README.md` | `frontend.extensions=<dir>`、`sdk.frontend="^1"`、`permissions=["extension.register"]`、`sandbox` 默认声明 | **必须**（`--no-frontend` 或缺前端根直接报 `XADM-PKG-001`） | 只加前端扩展贡献（顶栏动作等） |
| 省略 `--template` | 既有 v2 骨架（无 `plugin.py`） | 无 `permissions`；`sandbox` 省略（默认） | 可选 | 兼容既有 15 分钟主路径 |

通用参数：`--with-demo-model`、`--no-frontend`、`--path <输出根>`、`--frontend-root <根>`、`--host <版本区间>`、
`--force`（覆盖非空目标目录中的同名文件）、`--dry-run`、`--json`。

## 三、最小权限与沙箱声明

`xadmin.json` 的 `permissions` 声明插件**最小权限**。信任等级由**宿主判定**（清单自声明的 `kind: "official"` 不参与授权）：
仅宿主判定为 `builtin` 的内置 / 官方包（`PROJECT_DIR` 下官方清单扫描 + `XADMIN_OFFICIAL_PACKAGES` 追加）或 `allow_all` 授予 `*`；
`verified` / `unverified` 只获得清单声明 + 宿主 `trusted_permissions`，未声明的受控调用会抛 `XADM-PKG-410`。

**生产严格模式与授权**：宿主严格模式默认开启（`XADMIN_PLUGIN_STRICT_SECURITY` 合法真 / 假值优先；pytest 或 Django `DEBUG` / `DEBUG_DEV` 自动关闭；其余保守开启）。开启时：第三方默认须 `subprocess` 且实测到生效隔离（`bwrap`/`wrapper`）；`inprocess` 仅管理员逐包 `xadmin package inprocess-opt-in <id>` 授权，否则 `load()` 被 `execution_denial` 拒绝；非 builtin 插件需经归档安装成为**托管包**（`xadmin runtime install` 写入 `PackageInstallation`），并用 `xadmin package grant <package_id> <permissions...> [--actor] [--reason]` 显式授予所需权限（与清单声明求交集，未托管包 `XADM-PKG-301`）；`grant`/`revoke` 推进代次，`sync()` 使权限热收敛（不重复 `on_activate`）。未托管插件在严格模式下按空授权 fail-closed；开发调试可设 `XADMIN_PLUGIN_STRICT_SECURITY=0` 关闭（不建议生产使用）。`security_posture_summary()` 与 `doctor`「插件运行时安全」显示 strict / 签名策略 / 实测 worker 隔离（`effective`）/ `inprocess_opt_in`；strict 且 `effective=none` 时 doctor fail 并拒绝第三方 subprocess；**Worker 隔离**：默认 `XADMIN_PLUGIN_WORKER_ISOLATION=auto`（有 `bwrap` 启最小只读绑定 + 断网，缺则告警回退无隔离），`off` 关闭；`XADMIN_PLUGIN_WORKER_WRAPPER` 优先。

**敏感扩展点 host opt-in**：`core.auth.policy`（可拒绝超管）与 `core.http.interceptor`（可短路 / 改写任意响应）属于强能力点，第三方插件即使持有 `extension.register` 也不能直接注册——`PluginContext.register_extension`（含 subprocess `xadmin_host.register_extension`）在未获宿主显式开启时抛 `PluginPermissionError`（`XADM-PKG-410`）且无副作用。宿主在部署层以环境变量或同名 Django settings 项 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS`（逗号分隔点 id，如 `core.auth.policy,core.http.interceptor`）按点放行；`builtin` 信任等级与 `dev_mode=True` 本地调试上下文免开关；宿主直接 `ExtensionHub.register` 不受限。

```json
{
  "schemaVersion": 2,
  "id": "my_notes",
  "version": "0.1.0",
  "kind": "third-party",
  "permissions": [
    "service.register",
    "extension.register",
    "event.subscribe"
  ],
  "sandbox": {
    "mode": "inprocess",
    "timeoutMs": 5000,
    "maxConcurrency": 4,
    "circuitBreakerThreshold": 5,
    "resetMs": 30000
  }
}
```

| 权限名 | 对应受控 API（`PluginContext`） | 何时需要 |
| --- | --- | --- |
| `service.register` | `provide_service` | 注册插件本地服务 |
| `extension.register` | `register_extension` / `define_extension_point` / `register_lifecycle_hook` | 贡献或定义扩展点、注册生命周期钩子 |
| `event.subscribe` | `on_event` | 订阅领域事件（如 `core.plugin.lifecycle`） |
| `event.publish` | `emit_event` | 广播领域事件 |
| `capability.register` | `provide_capability` | 登记单提供方能力（adapter 模板默认声明） |
| `sandbox.spawn` | `execute_remote` | 在子进程沙箱执行外部目标 |
| `settings.read` / `settings.write` | 读取 / 写入宿主设置（按能力约定校验） | 使用宿主配置键时 |
| `data.read` / `data.write` | `context.storage` 读 / 写与种子（及数据能力） | 使用 runtime 插件 JSON 存储时 |
| `network.outbound` | 发起外部网络请求 | 调用外部 API 时 |
| `filesystem.read` / `filesystem.write` | 读写文件 | 访问文件面时 |
| `lifecycle.manage` | 生命周期管理能力 | 显式参与生命周期操作 |

清单 `permissions` 只允许具体权限名或 `prefix.*`（如 `event.*`）；顶层 `*` 被拒绝（`XADM-PKG-103`，全部权限仅由宿主 `grant *` 或官方信任授予）。权限名必须小写点分至少两段，重复声明是错误
（`XADM-PKG-103`）。

**沙箱字段**：`mode`（`inprocess` 默认 / `subprocess`）、`timeoutMs`（默认 `5000`）、`maxConcurrency`（默认 `4`）、
`circuitBreakerThreshold`（默认 `5`）、`resetMs`（默认 `30000`）、`memoryMb`（默认 `0` = 不设）、
`cpuSeconds`（默认 `0` = 不设）。前三项正整数，后两项非负整数；未知字段 / 类型错误报 `XADM-PKG-102`。

- `inprocess`：由**有界 daemon 工作线程池**执行（按 `maxConcurrency` 懒扩容、线程数有界），超时后立即返回但**不能强杀线程**；适合绝大多数可信插件。
- `subprocess`：真子进程 + JSON 协议，超时直接 `kill` 并回收，可选 POSIX 资源限制；此时运行时管理器不在
  进程内导入 `plugin.py`，不调用 `register(ctx)`。`on_load` / `on_enable` 可返回
  `{"extensions": [{"point_id","contribution_id","handler","priority","version","metadata","replace"}], "capabilities": [{"name","provider","version","metadata","replace"}], "events": [{"event","handler","priority"}]}`
  声明扩展点贡献 / 能力 / 事件订阅，宿主按清单权限校验后注册代理，调用时经持久 worker `invoke` 执行入口顶层导出函数（受 `timeoutMs` 约束，
  参数 / 返回值须 JSON 可序列化，宿主 `context` 参数被丢弃；事件 handler 收 `{name,payload,version,source}` 字典，需声明 `event.subscribe` 权限），
  `on_disable` / `unload` 逆序撤销；服务注册面仍需 `inprocess`。
- 熔断 / 超时 / 并发满 / 异常都返回 `SandboxResult` 而不是向宿主抛异常；提供 `fallback` 时降级为
  `ok=true, degraded=true, value=fallback`。

最小 `plugin.py` 示例（可用 `--template backend` 直接生成同构骨架）：

```python
from typing import Any

VALUE = "v1"


def greet(name: str = "world") -> str:
    return f"{VALUE}: {name}"


def search(query: str, context: Any = None) -> list[dict[str, Any]]:
    return [{"title": "My Notes", "value": f"{VALUE}:{query}"}]


def register(ctx: Any) -> None:
    """启用时装配（权限作用域内执行；卸载/禁用时自动逆序撤销）。"""
    ctx.provide_service("my_notes.greeter", lambda: greet, lifetime="singleton", replace=True)
    ctx.register_extension("core.search.provider", "my_notes.search", search, priority=0, replace=True)


def on_load(ctx: Any) -> None: ...
def on_enable(ctx: Any) -> None: ...
def on_disable(ctx: Any) -> None: ...
def on_unload(ctx: Any) -> None: ...
def on_activate(ctx: Any) -> None:
    """全局一次性副作用（写库 / 外部注册 / 一次性初始化）放这里；托管宿主 sync() 调用，失败隔离不改状态。"""


def on_deactivate(ctx: Any) -> None: ...
```

**回调语义分工**：`register` / `on_enable` / `on_disable` 保持进程本地、幂等、快速的注册 / 撤销；`on_activate` / `on_deactivate` 由托管宿主在启用后 / 停用前执行，DB 控制面下同一代次只由 leader 进程执行一次（文件后端仅单进程语义），全局一次性副作用放这两个回调。

## 四、热加载 / 热更新 / 热卸载

| 场景 | 操作 | 生效方式 |
| --- | --- | --- |
| 本地开发 | `xadmin dev <插件目录>`（缺省监听）或 `--interval <秒>` | 文件变化（忽略 `__pycache__` / `.git` / `node_modules` / `*.pyc`）触发管理器 `reload()`，输出 `reload` 事件 |
| 托管重载 | `xadmin runtime reload <id> --json` | 重新读取磁盘清单与 `plugin.py`；失败回滚旧版本；保留启用状态 |
| 托管启停 | `xadmin runtime enable <id>` / `disable <id>` | 持久化启用意图并同步（状态后端 `auto`：DB 控制面可用走 DB 期望状态与代次，否则文件状态；`XADMIN_PLUGIN_RUNTIME_STATE_BACKEND` 可显式指定）；失败按后端回滚本次意图 |
| 托管自动监听 | 默认开启（`XADMIN_PLUGIN_RUNTIME_WATCH=0` 可关闭；仅 `web` 角色启动，`XADMIN_PROCESS_ROLE` 可显式指定） | 启动时 `sync()` + 后台轮询（默认 1 秒）；文件变化或 DB 代次变化重载 / 对账；文件状态读改写经 `.runtime-state.lock` 串行化 |
| 离线包升级 | 改代码 / 提升 `version` → `package build --output ... --force` → `xadmin runtime upgrade <包> --json` | 覆盖落盘并保留启用状态；版本变化触发热更新、同版本重装触发热重载；安装 / 升级经控制面单写者租约锁互斥（忙时 `XADM-PKG-409`） |
| 热卸载 | `xadmin runtime disable <id>`；或删除插件目录后 `sync` | 清理注册（扩展点 / 事件 / 能力 / 服务）并卸载模块；无残留 |
| 前端 runtime 扩展 | `await reloadRuntimeExtension(id, options?)` / `unloadRuntimeExtension(id)` | 新版本完整成功后才替换旧版本；失败保留旧版本；同 id 串行执行 |

## 五、打包上传与版本升级

```bash
# 构建确定性 .xadminpkg（可选 Ed25519 签名：--sign-key <私钥文件>；--frontend-dir 打入前端扩展产物）
uv run python manage.py xadmin package build plugins/my-notes \
  --output /tmp/my_notes-0.1.0.xadminpkg --force
# 前后端一体归档：--frontend-dir 指向含 xadmin.extension.json 的 xadmin-ext 产物目录
uv run python manage.py xadmin package build plugins/my-notes/my_notes \
  --frontend-dir dist-ext/my-notes/0.1.0 --output /tmp/my_notes-0.1.0.xadminpkg --force --json

# 校验归档完整性与签名（--key <Ed25519 公钥文件>；也可 --trusted-keys <可信公钥目录>；载荷 frontend_files）
uv run python manage.py xadmin package verify /tmp/my_notes-0.1.0.xadminpkg --key /path/to/pubkey

# 安装（目标已存在需 --force）/ 升级（保留启用状态）；含 frontend/ 时同时安装前端扩展
# 严格模式顺序：runtime install <pkg> → package grant <id> <permissions...> → runtime enable <id>
uv run python manage.py xadmin runtime install /tmp/my_notes-0.1.0.xadminpkg --json
uv run python manage.py xadmin package grant my_notes extension.register --json
uv run python manage.py xadmin runtime enable my_notes --json
uv run python manage.py xadmin runtime upgrade /tmp/my_notes-0.2.0.xadminpkg --json

# 可信公钥目录（默认 <BASE_DIR>/extensions/trusted_keys/*.pub）与签名策略
# 生产语义默认 signed-only；测试 / DEBUG 环境默认 allow-unsigned；生产安装未签名包需显式 allow-unsigned
XADMIN_PACKAGE_SIGNATURE_POLICY=signed-only uv run python manage.py xadmin runtime upgrade /tmp/my_notes-0.2.0.xadminpkg \
  --trusted-keys /path/to/trusted_keys --json

# 目标宿主兼容性检查 / 归属反查（按包 id / app / 模块 / 权限 / 路由 / 契约）
uv run python manage.py xadmin package check --host 6.0.0 --json
uv run python manage.py xadmin package why my_notes --json
```

签名策略：`XADMIN_PACKAGE_SIGNATURE_POLICY` 取 `signed-only`（拒绝未签名归档，`XADM-PKG-403`）/ `allow-unsigned`
（放行未签名；带签名归档仍必须验签通过）；也可用 `--signature-policy` 单次覆盖。**默认值按环境判定**（`DEFAULT_SIGNATURE_POLICY = "signed-only"`）：
优先级 ① 环境变量合法值 → ② Django settings 同名属性合法值 → ③ pytest 环境 `allow-unsigned` → ④ Django `DEBUG` / `DEBUG_DEV` 为真 `allow-unsigned` →
⑤ 生产语义（两者均假）`signed-only` → ⑥ 无 Django 配置的独立脚本 `signed-only`；非法值告警忽略继续后续优先级。
生产部署如需安装未签名 `.xadminpkg` 必须显式配置 `XADMIN_PACKAGE_SIGNATURE_POLICY=allow-unsigned`。`--key` 优先于可信公钥目录；
带签名归档无 `--key` 且无可信公钥仍 `XADM-PKG-403`。HTTP `install/upgrade` 自动使用可信公钥目录与签名策略（不接受本地路径）。

**第三方前端扩展发布路径**：runtime 扩展源码目录（含 `xadmin.extension.json` 与入口 / 样式 / 词条）用独立工具包 `@xadmin-io/cli` 的
`xadmin-ext <source-dir> --out <out-dir> [--version x.y.z] [--minify] [--sign-key <pem>] [--key-id <id>] [--json]`（宿主仓用 `pnpm build:runtime-extension`；`xadmin-ext` 来自 `@xadmin-io/cli`，根目录无此 bin；包在 `xadmin-client/packages/xadmin-cli/`，共享运行时 7 项外置，其它裸模块含 `@/`、`@build/` 报错）
构建出 `<out-dir>/<id>/<version>/` 的 `xadmin.extension.json` / `entry.js` / `style.css` / `locales/*.json` 产物（清单 `entry` 重写为 `entry.js`、
`files` 重算 SHA-256、可 Ed25519 签名）；把 `<out-dir>/<id>/<version>/` 交给 `xadmin extension install` / 宿主扩展资产目录，或经 `xadmin package build --frontend-dir` 打入统一归档随 `runtime install/upgrade` 安装（默认 `<extensions_dir>/<id>/<version>/`，`<extensions_dir>` 默认 `settings.BASE_DIR/extensions`）。
`@xadmin-io/sdk` 另有自包含构建 `pnpm build:sdk:bundle`（输出 `dist-bundle/` 的 `index.js` + `style.css` + `THIRD_PARTY_NOTICES.md` + **自包含** `index.d.ts`；
`build-sdk-types.mjs` 生成并校验类型、`pnpm verify:sdk:package` 校验发布包内容；已发 npmjs 1.0.1，bundle 只外置 6 个共享包、其余 66 个内联），
细节与边界见 [前端 SDK API 参考](plugin-api-reference-frontend.md) §一。

版本升级纪律：

1. **版本号对齐**：`xadmin.json` 的 `version` ↔ `pyproject.toml` 的 `version`（`package install --dry-run` 回显）；
   不兼容旧宿主时改 `host` 区间，不兼容旧 SDK 时改 `sdk.backend` 区间。
2. **不改 package id**：`runtime upgrade` / 管理器 `update` 均拒绝更改 package id。
3. **迁移**（路线 A 有模型时）：`makemigrations <id>` 生成新迁移，不修改已发布迁移；依赖写到宿主已发布迁移。
4. **回滚**：热更新 / 归档安装失败不触碰旧版本或旧目录（原子替换 + 旧目录备份）；`runtime disable` 保留数据与目录。

## 六、失败排查与错误码

先跑 `xadmin dev <插件目录> --once`（验证清单与生命周期）或 `xadmin runtime health --json`（验证托管状态）。

| 现象 / 退出码 | 可能原因 | 处理 |
| --- | --- | --- |
| `dev` 退出码 1，`state="invalid"`，`problems` 含 `XADM-PKG-101/102/103` | 清单缺失 / 坏 JSON / 字段或权限 / sandbox 声明非法 | 按问题码修正 `xadmin.json` 后重跑 `xadmin package validate <目录> --json` |
| `state="failed"`，错误含 `XADM-PKG-409` 或 `PluginLoadError` | `plugin.py` 导入失败、回调抛错 / 超时 / 熔断，或回调缺权限抛 `XADM-PKG-410` | 查看 stderr / `problems`；补 `permissions` 声明；检查回调逻辑与沙箱超时 |
| 注册 `core.auth.policy` / `core.http.interceptor` 抛 `XADM-PKG-410` | 敏感扩展点默认拒绝第三方注册，需宿主显式 opt-in | 宿主配置 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS=core.auth.policy,core.http.interceptor`（或同名 Django settings）；本地调试 `dev_mode=True` 免开关 |
| `runtime enable` 报 `XADM-PKG-301` | 插件 id 不在运行时根目录（或目录下无直接 `xadmin.json` / 清单非法） | 确认 `<root>/<package_id>/xadmin.json` 与 `xadmin runtime list --json` |
| `runtime` 报 `XADM-PKG-203/206/207` | `requires` 依赖缺失 / host 或 SDK 区间不匹配 / 依赖成环 | 补齐依赖插件、修正 `host` / `sdk.backend`、打破环 |
| `runtime install` / `package install` / `upgrade` / `remove` / `purge` 报 `XADM-PKG-409` | 目标已存在且未 `--force`、状态文件 / 替换失败，或插件控制面单写者写锁被其他操作占用（租约默认 300s） | 升级用 `runtime upgrade`；重装加 `--force`；写锁忙时等待前序安装 / 升级结束后重试（dry-run 不取锁） |
| `package validate --deep` 报 `XADM-PKG-501` | 包源码（含函数 / 类内延迟导入）import 了宿主内部 app 或 `common.core.*` 内部路径（或源码语法错误） | 改用 `xadmin.sdk` / `common.plugin_sdk` / `common.core.modules` 公开面 |
| `package validate --deep` 报 `XADM-PKG-502` / `503` / `504` | 种子目录 / JSON 结构 / 权限点 `path` / 模块菜单声明对不上；前端扩展目录缺源码、`zh-CN`↔`en` 词条键不对称或前端导入越界；菜单 `component` ↔ 前端 `pages` ↔ 权限点 ↔ 清单四向对账不一致 | 补齐 `seeds/` 与菜单声明；前端扩展放页面源码并对称补齐中英词条、只从 `@xadmin-io/sdk` 导入；核对菜单 `component` 与 `pages` key |
| 升级到 DB 状态后端后启用列表不符预期 | DB 控制面首次使用会自动导入存量 `.runtime-state.json`（置 `state_imported`）；DB 已有状态行时只置标记不覆盖，以 DB 为准 | 查看 `sync()` 载荷 `state_imported` / `migrated_from_file`；重新 `runtime enable` 写入 DB，或 Python 侧 `import_file_state(root, force=True)` 强制重导 |
| `runtime install/upgrade` 报 `XADM-PKG-401/402/403` | 归档损坏 / 校验和或 sbom 不一致 / 签名或密钥失败；或策略为 `signed-only`（生产语义默认）但归档未签名 | 重建归档；核对 `--key` / `--trusted-keys` 与签名私钥；未签名包需签名，或生产环境显式配置 `XADMIN_PACKAGE_SIGNATURE_POLICY=allow-unsigned` |
| 子进程插件 `on_load` / `on_enable` 返回声明未生效或调用失败 | 声明字段非法 / 缺权限 / 返回值或参数不可 JSON 序列化 / 宿主 `context` 参数被丢弃 | 按 §三 声明格式返回；补齐清单 `permissions`；只传 JSON 可序列化参数与返回值 |
| 非超管官方包权限不足 | 清单 `kind="official"` 不再授予 `*`；包未被宿主判定为 `builtin` | 补齐清单 `permissions`，或由宿主扫描官方清单 / 配置 `XADMIN_OFFICIAL_PACKAGES` 追加官方 id |
| `xadmin dev` 后插件未在长驻服务生效 | 服务进程显式关闭了 watcher（`XADMIN_PLUGIN_RUNTIME_WATCH=0`），或服务与 CLI 指向不同 `XADMIN_PLUGIN_RUNTIME_DIR` | 取消禁用并确认根目录一致，或由宿主调用 `get_runtime_host().sync()` |
| 修改 `plugins_runtime` 文件后服务未重载 | 显式关闭 `XADMIN_PLUGIN_RUNTIME_WATCH=0`，或改动在忽略目录（`__pycache__` 等） | 开启 watcher 或手动 `runtime reload <id>` |
| 路线 A：菜单不出现 / 接口 404 | 未重启进程或 `XADMIN_APPS` 未写入 | `xadmin package list --json` 看 `registered`；重启服务进程 |
| 路线 A：非超管 403 | 权限点未入库 | `sync_menu_permissions --update-seed` → `load_init_json` → `--dry-run` 缺口 0 |
| `widget` 模板报 `XADM-PKG-001` | 缺前端仓根或与 `--no-frontend` 同用 | 传 `--frontend-root` 或放到同级 `xadmin-client`；去掉 `--no-frontend` |

**问题码速查**：`001` 参数/写盘/未知子命令；`101` 清单缺失或坏 JSON；`102` 类型/必填/未知字段；
`103` 身份/版本区间/权限名/sandbox 枚举非法；`201`/`202` 包 id 或模块/app 重复；`203`/`204`/`205` 依赖问题；
`206`/`207` 兼容区间不满足 / 依赖成环；`301` 目标不存在；`401`/`402`/`403` 归档 / 校验和或本地完整性 / 签名失败；
`404`/`405`/`406` 缺制品 / 漏洞审计或 distro 依赖阻断 / 锁文件非法；`407`/`408` 缺确认 / 备份读取失败；
`409` 操作失败 / 目标冲突 / 控制面写锁忙；`410` 插件越权（缺权限）；
`501` 导入边界违规或源码语法错误；`502` 种子 / 权限点对账问题；`503` 前端贡献 / 词条 / 导入边界问题；`504` 四向对账问题。

## 七、与既有文档的分工

| 文档 | 定位 | 什么时候看 |
| --- | --- | --- |
| **本文** `plugin-quickstart.md` | 三步接入指南：模板创建 → 本地调试 → 安装/托管启用、权限沙箱、热更新与排障 | 第一次接入 / 新插件起手 |
| [plugin-15min.md](plugin-15min.md) | **15 分钟全流程**：装包落库、`generate_crud --plugin`、前端页、审批终态回写、AI 受限动作、仓外插件安装与回滚 | 需要完整 CRUD / 业务模板 / 上架 |
| [plugin-development.md](plugin-development.md) | **机制与边界**：契约注入、应用级扩展点、模块声明与六层裁剪、发行预设、种子决策树 | 要理解「为什么这么设计」 |
| [plugin-limitations-and-roadmap.md](plugin-limitations-and-roadmap.md) | **已知限制与能力边界**：进程内 / 子进程 / 快照 / watcher / 前端 / 存储 / 扩展点等客观限制 | 评估限制 / 查边界 |
| [plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md) | **专项验证、待办与复跑命令**：实机验证结论、待决策项、覆盖空白与复跑命令 | 查未验证面与待办 |
| [plugin-framework.md](../architecture/plugin-framework.md) | **架构设计**：内核五层、关键流程、安全边界、兼容策略 | 二次开发框架 / 排障定位层 |
| [plugin-security-and-trust.md](../architecture/plugin-security-and-trust.md) | **安全与信任**：严格模式、授权收敛、worker 隔离与 bwrap 绑定、本地完整性、路由权限、扩展点执行策略、深度校验与供应链 | 安全评估 / 配置部署 |
| [plugin-distribution-and-ops.md](plugin-distribution-and-ops.md) | **分发与运维**：零宿主与 `dev up` 最小运行时、打包签名、离线介质、安装升级回滚卸载、出箱运维与工具链现状 | 发布 / 运维 / 平台管理 |
| [plugin-api-reference.md](plugin-api-reference.md) / [plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md) / [plugin-api-reference-cli.md](plugin-api-reference-cli.md) / [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md) | **API 与命令参考**（四篇）：后端 SDK 签名、沙箱 / 权限 / 清单 / 问题码；生命周期、隔离导入、持久 worker 与全文件快照；CLI（含独立 `xadmin-cli`）、HTTP 管理端点、环境变量 / watcher 指标与浸泡脚本；前端 `@xadmin-io/sdk`、取消语义、词条与动态扩展点 | 查参数 / 查签名 / 查错误码 |
| [recipes.md](recipes.md) / [secondary-dev-quickref.md](secondary-dev-quickref.md) | 逐条任务处方 / 场景到权威入口索引 | 做具体改造时 |
