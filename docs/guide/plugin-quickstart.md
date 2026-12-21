# 插件三步接入指南（第三方开发者 · 零宿主改码）

> 三步接入最短闭环：脚手架 → 本地调试 → 安装 / 托管启用。详见 [plugin-15min.md](plugin-15min.md) / [plugin-development.md](plugin-development.md) / [plugin-framework.md](../architecture/plugin-framework.md) / [plugin-api-reference.md](plugin-api-reference.md) / [plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md) / [plugin-api-reference-cli.md](plugin-api-reference-cli.md) / [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)。
## 零、前置条件（约 1 分钟）

| 项 | 要求 | 自检 |
| --- | --- | --- |
| 宿主版本 | 6.0.0（事实源 `server/const.py` 的 `VERSION`）；清单 `host` 默认按当前宿主推导 `>=主.次,<下一主版本`（不可用回落 `>=6.0,<7`） | `uv run python manage.py xadmin package validate <插件目录> --json` |
| Python / uv | Python 3.14 + `uv` | `uv --version` |
| Node / pnpm（仅前端产物） | Node ≥ 26、pnpm ≥ 11 | `node -v && pnpm -v` |
| 前端仓 | `fullstack` 前端源码随包根 `frontend/`（安装时复制到客户端 `src/extensions/<dir>/`，无需前端仓根）；`widget` 仍需同级 `xadmin-client`；`fullstack-runtime` 自带独立前端源码，**不需要** | `ls ../xadmin-client/package.json` |
| 前端扩展构建 | `@xadmin-io/cli` 的 `xadmin-ext`（`npm i -g @xadmin-io/cli`；`xadmin-client/` 内 `pnpm build:runtime-extension`；宿主根无该 bin，npmjs latest 1.0.2） | `xadmin-ext --help` |

命令默认在 `xadmin-server/` 执行，用 `uv run python manage.py xadmin ...` 或 console script `xadmin ...`（`xadmin-cli` 唯一声明，与 `manage.py xadmin` 同源）。**文件类命令零宿主可用**：未设 `DJANGO_SETTINGS_MODULE` 且无 `server.settings` 时回退 `xadmin_cli.minimal_settings`（`package create/validate/build/verify`、`dev init`、`dev <dir> --once` 等）；依赖宿主模型 / DB 的命令与 `dev up` 无宿主 `manage.py` 走最小运行时。`xadmin package create` 把 `my-notes` / `my_notes` 归一为包 id `my_notes`、组件 `MyNotes`、前端目录 `my-notes`，缺省输出 `plugins/my-notes`。

## 一、三步主路径

### 第 1 步：生成骨架

> 可选第 0 步：`uv run python manage.py xadmin dev init --dir ./xadmin-dev` 生成最小工作区；`xadmin dev up --dir ./xadmin-dev --with-demo [--isolated-db] [--container]` 补齐工作区 → `migrate` / `load_init_json` / 演示数据（`admin/admin123`）→ 本地子进程或容器起宿主（`--isolated-db` 独立库、`xadmin dev clean` 清理；默认不隔离会告警改写当前库；`--container` 默认镜像 `nineaiyu/xadmin-server:<宿主版本>`，本地镜像 `--container-image xadmin-server:latest`；`--dry-run` 只看计划、`--no-serve` 只准备）。无宿主 `manage.py` 走最小运行时：镜像 `--runtime-image` > `XADMIN_RUNTIME_IMAGE` > `nineaiyu/xadmin-server:<宿主版本>`，DB 与 `runserver` 经 `docker exec` 在常驻容器执行；`--host-repo <path>` 指定宿主仓库。

```bash
# 完整插件
uv run python manage.py xadmin package create my-notes --template fullstack --with-demo-model
# 只看生成清单（不落盘）
uv run python manage.py xadmin package create my-notes --template fullstack --with-demo-model --dry-run
# 分支模板
uv run python manage.py xadmin package create my-notes --template fullstack-runtime
uv run python manage.py xadmin package create my-notes --template backend
uv run python manage.py xadmin package create my-notes --template adapter
uv run python manage.py xadmin package create my-notes --template widget
```

产物：分发包根 `plugins/my-notes/`（`pyproject.toml` 含 `[project.entry-points."xadmin.packages"] my_notes = "my_notes:package_manifest"`、`README.md`）；包目录 `my_notes/`（`xadmin.json`、`plugin.py`、`apps.py` / `config.py` / `models.py` / `serializers.py` / `views.py` / `urls.py`、`migrations/0001_initial.py`、`seeds/{manifest,menu,menumeta}.json`、`tests/test_plugin_smoke.py`）；前端源码 `frontend/`（`index.vue` / `utils/{api.ts,hook.tsx}` / `locales/{zh-CN,en}.yaml`，随源码插件包分发，安装后复制到 `xadmin-client/src/extensions/my-notes/`）；`plugin.py` 默认 subprocess（`import xadmin_host` + `on_load/on_enable/on_disable/on_unload`），`--trusted-inprocess` 为 `register(ctx)`。

**`fullstack-runtime` 主路径**（免宿主前端仓）：包根 `frontend/`（`xadmin.extension.json` / `entry.ts` / `style.css` / `locales/{zh-CN,en}.json`）+ `xadmin.json` / `plugin.py`（默认 `backend.apps=()`、`runtime.capabilities=["menus","extensions","frontend"]`、`sandbox.mode="subprocess"`）。`on_enable` 经 `xadmin_host.register_menu` 登记菜单；`core.menu.provider` 为敏感点，第三方生产注册菜单需 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS=core.menu.provider`；`--trusted-inprocess` / `XADMIN_PACKAGE_TRUSTED_INPROCESS=1` 仅生成期声明，严格模式仍须逐包 `xadmin package inprocess-opt-in <id>`。

```bash
# ① 构建前端 runtime 扩展产物
xadmin-ext plugins/my-notes/frontend --out dist-ext --version 0.1.0
# ② 统一归档（写入 frontend/，校验和 / sbom 一并覆盖）
uv run python manage.py xadmin package build plugins/my-notes/my_notes \
  --frontend-dir dist-ext/my-notes/0.1.0 --output my_notes-0.1.0.xadminpkg --force
# ③ 校验并安装（前端扩展装到 <extensions_dir>/my-notes/0.1.0/）
uv run python manage.py xadmin package verify my_notes-0.1.0.xadminpkg --json
uv run python manage.py xadmin runtime install my_notes-0.1.0.xadminpkg --json
# ④ 严格模式：先授权再启用
uv run python manage.py xadmin package grant my_notes extension.register --json
uv run python manage.py xadmin runtime enable my_notes --json
```

**存量 app / v1 清单迁移**：`xadmin package adopt <app_label|目录> [--output <xadmin.json>]` 生成 v2 草案（默认预览，不访问 DB）；`xadmin package migrate-plugin <旧清单文件|目录> [--output ...]` 将 v1 映射 v2（缺省补默认并告警、未知字段记 `diff: dropped`、原文件只读），再 `xadmin package validate <输出> --deep`（问题码 `101/102/103/301/409`）。**v1 旧清单不再被发现**（仅告警 `XADM-PKG-LEGACY-V1`），须先迁移 v2 `xadmin.json`。模板样例见 [`examples/plugin-templates/`](../../examples/plugin-templates/README.md)。

### 第 2 步：本地验证（不装库、不重启）

```bash
# 清单校验（dev 也会先校验）；--deep 追加深度校验（默认严格：导入边界含延迟导入 / 种子权限点 / 前端贡献与导入边界 / 四向对账）
uv run python manage.py xadmin package validate plugins/my-notes --json
uv run python manage.py xadmin package validate plugins/my-notes --deep --json
# --strict 单独使用也隐含 --deep
uv run python manage.py xadmin package validate plugins/my-notes --strict --json
# 校验 → 独立运行时管理器加载并启用 → 输出状态 / 扩展点贡献统计 / 服务 / health，再退出清理
uv run python manage.py xadmin dev plugins/my-notes --once --json
# 持续监听（默认 0.5 秒轮询；--json 按行输出 JSONL）
uv run python manage.py xadmin dev plugins/my-notes --json
uv run python manage.py xadmin dev plugins/my-notes --interval 1
```

`xadmin dev` 用**独立的** `PluginRuntimeManager`（默认 `--policy dev`：`PermissionPolicy(dev_mode=True)`，敏感扩展点免开关，**dev 通过不代表生产可启用**；交付前 `xadmin dev <插件> --once --policy strict` 自检，差异见 `strict_warnings`），不写 `.runtime-state.json`、不访问数据库、不改宿主配置；退出清理。`--once` 成功 `0` / 失败 `1`；`Ctrl-C` 退出 `0`。`--once --json` 输出 `ok` / `package_id` / `state` / `enabled` / `registered` / `services` / `extensions` / `extension_counts` / `health` / `problems`。

### 第 3 步：安装或托管启用 + 验收

**路线 A：装进 Django 应用（完整插件 / CRUD / 菜单 / 权限点 / 迁移）**

```bash
# 推荐：xadmin plugin install 复制后端/前端、更新配置并落库
uv run python manage.py xadmin plugin install plugins/my-notes \
  --server-dir . --client-dir ../xadmin-client
# 或分开执行（仅后端）
# ① 预演（只打印计划：不写 config / 不装包 / 不迁移 / 不写库）
uv run python manage.py xadmin package install plugins/my-notes --dry-run
# ② 正式执行：校验 → 可编辑安装 → 写 XADMIN_APPS → migrate → load_init_json + 权限缺口扫描 → doctor
uv run python manage.py xadmin package install plugins/my-notes
# 首次安装 app 写入 XADMIN_APPS 后尚未进入 INSTALLED_APPS：命令自动子进程续跑（XADMIN_PACKAGE_INSTALL_RERUN=1 防递归，--json 透传输出与退出码）；
# 子进程不可用或守卫态仍缺 app 时三步标 pending-restart、退出码非 0（JSON ok=false + pending_restart=true），重启宿主后重跑续完。
# ③ 让装配期配置生效（路由 / 模块声明 / 种子 / 周期任务）
docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy
```

收尾提示：- **uv sync**：可编辑安装插件不在 `uv.lock` 内，后续用 `uv sync --all-groups --inexact`（或 `uv sync --inexact`）保留；标准 `uv sync` 会卸载（`XADMIN_APPS` 仍保留）；`doctor --plugin <id>` 对无法导入 app 给出 `xadmin package install <目录>` / `uv pip install -e <目录>` / `xadmin package remove <id> --confirm`。 - **模块级别**：第三方模块默认 `optional`（`core` / `standard` 预设关闭）；收尾列出关闭模块与 `xadmin module enable <id>`（JSON `modules_notice` / `disabled_modules`）。

**路线 B：运行时托管（`plugin.py` 生命周期 / 扩展点 / 服务 / 热更新，免迁移与种子）**

运行时根目录：`<root>/<package_id>/xadmin.json` **直接位于插件子目录**（与 `package create` 分发包根不同）；`<root>` 缺省 `XADMIN_PLUGIN_RUNTIME_DIR` > `<PROJECT_DIR>/plugins_runtime`。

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

`xadmin runtime <动作>` 在**当前 CLI 进程**完成发现 / 校验 / 加载或热更新，启用意图持久化到 `<root>/.runtime-state.json`（`auto` 探测 DB 控制面时写 DB 期望状态，首次启用自动导入存量意图）。**长驻服务默认开启**启动期 `sync()` + 文件轮询（`XADMIN_PLUGIN_RUNTIME_WATCH` 缺省开，`0/false/no/off` 关；pytest / `migrate` / `xadmin` 等跳过），运行中执行 `xadmin runtime enable/disable/reload/install/upgrade` 或改 `plugins_runtime` 自动热生效；也可 `get_runtime_host().sync()`。

**运行时插件还能注册什么（`inprocess`）**：`ctx.register_route` / `ctx.register_menu` / `ctx.register_menu_provider` / `ctx.translate` / `ctx.storage`（`runtime.seeds` 幂等灌入，`cleanup()` 不清数据，显式 `clear` 或 `xadmin runtime clear-storage <id> --confirm <id>`）；路由须 `^/api/xadmin-ext/<package_id>/` 前缀、匿名须清单 `runtime.publicRoutes`；节点按字段白名单 / path / component / meta / 深度 ≤8 校验；`subprocess` 经 `xadmin_host.register_menu` / `register_route` 注册。完整语义见 [生命周期与上下文 API §六](plugin-api-reference-lifecycle.md) / §二。

**验收命令清单**：

```bash
uv run python manage.py xadmin package validate plugins/my-notes --json
uv run python manage.py xadmin dev plugins/my-notes --once --json
uv run python manage.py xadmin runtime list --json
uv run python manage.py xadmin runtime status my_notes --json
uv run python manage.py xadmin runtime health --json
uv run python manage.py xadmin package list --json
uv run python manage.py doctor --plugin my_notes
uv run python manage.py sync_menu_permissions --dry-run   # 期望「缺口 0 条」
uv run pytest plugins/my-notes/my_notes/tests -q
```

## 二、模板选择矩阵

> 信任模型 → 启用命令 → 是否重启见 `python manage.py xadmin package create --help` 与各模板 README 首段：宿主源码 Django app 以宿主 app 全权限运行（需重启）；清单 `permissions` / `sandbox` 只约束 runtime `plugin.py` 通道。

| 模板 | 信任模型 / 产出 | 清单默认声明 | 前端仓根 | 推荐场景 |
| --- | --- | --- | --- | --- |
| `fullstack` | 宿主源码 Django app + runtime 插件（二选一）：v2 骨架 + `plugin.py` + 种子 + 冒烟；前端源码随包根 `frontend/`（安装后复制到客户端 `src/extensions/`）；`--with-demo-model` 追加模型 / CRUD / 迁移 / 权限点 | `sandbox.mode="subprocess"`、`permissions=["extension.register","event.subscribe"]`（`--trusted-inprocess` 另含 `service.register`）、`modules` 1 个、`seeds=("seeds",)` | 不需要（前端随包） | 完整插件 |
| `fullstack-runtime` | runtime 插件（`--with-demo-model` 另含 Django app）：包根独立 `frontend/`（`xadmin.extension.json` / `entry.ts` / `style.css` / `locales/` / `README.md`，`entry.ts` 用 `vue` + `@xadmin-io/sdk`，贡献 `pages["extensions/<dir>/index"]`）+ `plugin.py`（默认 `subprocess`：`import xadmin_host` + `on_load/on_enable/on_disable/on_unload`）+ 冒烟；`--with-demo-model` 追加模型 / CRUD / 迁移 / 权限点 | `sandbox.mode="subprocess"`、`backend.apps=()`（纯 runtime 热加载，`requiresRestart=false`）、`frontend.mode="runtime"`、`permissions=["extension.register"]`、`runtime.capabilities=["menus","extensions","frontend"]`；`--with-demo-model` 时 `backend.apps=(id,)`；`--trusted-inprocess`（等价 `XADMIN_PACKAGE_TRUSTED_INPROCESS=1`）生成 `inprocess` | **不需要**（`--no-frontend` 同用报 `XADM-PKG-001`） | 独立前端 + 运行时后端一体包 |
| `backend` | 宿主源码 Django app（另含 `plugin.py`）：同 `fullstack` 后端 + `plugin.py` | 同 `fullstack`（`frontend.extensions=""`） | 强制不生成 | 纯后端 API / 运行时扩展 |
| `adapter` | 宿主源码 Django app（`apps.py::ready()` 定义示例扩展点并登记贡献，不走运行时）：`pyproject.toml` / `README.md` / `xadmin.json` / `apps.py` / `adapter.py` / 冒烟 | `backend.apps=(id,)`、无 `modules` / `seeds`；不声明 `permissions` / `sandbox` | 不需要 | 轻量扩展点适配（无路由 / 模型） |
| `widget` | 前端扩展（bundled，随宿主前端构建；附最小清单包）：无 Django app + `src/extensions/<dir>/`：`index.ts`（`defineExtension` + `registerExtension` 贡献 `shellSlots: navbar-actions`）、`Widget.vue`、`style.css`、`locales`、`README.md` | `frontend.extensions=<dir>`、`sdk.frontend="^1"`、`permissions=["extension.register"]`、`sandbox` 默认声明 | **必须**（缺根或 `--no-frontend` 报 `XADM-PKG-001`） | 只加前端贡献 |
| 省略 `--template` | 宿主源码 Django app：既有 v2 骨架（无 `plugin.py`） | 无 `permissions`；`sandbox` 省略 | 可选 | 兼容既有 15 分钟主路径 |

通用参数：`--with-demo-model`、`--no-frontend`、`--path <输出根>`、`--frontend-root <根>`（仅 `widget` 需要）、`--host <版本区间>`（省略按当前宿主推导）、`--trusted-inprocess`（等价 `XADMIN_PACKAGE_TRUSTED_INPROCESS=1`）、`--force`、`--dry-run`、`--json`。`package create` 提示默认模块级别 `optional`（`standard` / `core` 预设默认关闭，需 `xadmin module enable <id>` 后重启生效）。

## 三、最小权限与沙箱声明

`xadmin.json` 的 `permissions` 声明插件**最小权限**，信任等级由**宿主判定**（清单 `kind: "official"` 不参与授权）：仅 `builtin`（`OFFICIAL_PACKAGE_IDS` 白名单官方清单 + `XADMIN_OFFICIAL_PACKAGES` 追加）或 `allow_all` 授予 `*`；`verified` / `unverified` 仅清单声明 + 宿主 `trusted_permissions`，未声明受控调用抛 `XADM-PKG-410`。

**生产严格模式与授权**：宿主严格模式默认开启（`XADMIN_PLUGIN_STRICT_SECURITY` 真假值优先；pytest / `DEBUG` / `DEBUG_DEV` 关闭）。**前提（严格模式第三步前）**：第三方 `subprocess` 须实测生效 OS 隔离；官方镜像非特权容器（默认 seccomp、`uid=1001`）内 `bwrap` 探测失败（`No permissions to create a new namespace`），须先满足其一——宿主机 / 容器允许非特权 user namespace（Ubuntu 24.04 调整 `kernel.apparmor_restrict_unprivileged_userns`、`kernel.unprivileged_userns_clone` 后复测 `bwrap`）、安装器可选档 `./xadmin.sh config plugin-isolation 1`（仅追加 `seccomp=unconfined + systempaths=unconfined`，无特权 / 无 cap_add；无 AppArmor 限制的宿主 2026-12-20 非特权 `uid=1001` 实测 7/7；Ubuntu 24.04 需先放开 `kernel.apparmor_restrict_unprivileged_userns` 并用 `PLUGIN_ISOLATION=2` 追加 `apparmor=unconfined`）、配置实测生效的 `XADMIN_PLUGIN_WORKER_WRAPPER`、或管理员逐包 `xadmin package inprocess-opt-in <id>`；勿以 `--privileged` 或关闭 `XADMIN_PLUGIN_STRICT_SECURITY` 为默认（见 [plugin-distribution-and-ops.md](plugin-distribution-and-ops.md)）。开启时第三方须 `subprocess` + 实测隔离（`bwrap`/`wrapper`，wrapper 失败回退记 `probed=false`）；`inprocess` 仅逐包 `xadmin package inprocess-opt-in <id>`；非 builtin 需归档安装为**托管包**（`xadmin runtime install` 写 `PackageInstallation`）并 `xadmin package grant <id> <permissions...>`（未托管 `XADM-PKG-301`）；`grant`/`revoke` 推进代次并 `sync()` 热收敛（不重复 `on_activate`，重载失败 fail-closed）。调试可设 `XADMIN_PLUGIN_STRICT_SECURITY=0`；`doctor`「插件运行时安全」显示 strict / 签名策略 / 实测隔离 / `inprocess_opt_in`，strict 且 `effective=none` 时 fail 并拒第三方 subprocess；**Worker 隔离**默认 `auto`（有 `bwrap` 启最小只读绑定 + 断网，缺则告警回退），`off` 关闭，`XADMIN_PLUGIN_WORKER_WRAPPER` 优先。

**敏感扩展点 host opt-in**：`core.auth.policy`（可拒绝超管）、`core.http.interceptor`（可短路 / 改写响应）与 `core.menu.provider`（可注入路由菜单树）为强能力点，第三方即使持有 `extension.register` 也不能直接注册——`PluginContext.register_extension`（含 subprocess `xadmin_host.register_extension`）未获宿主开启时抛 `PluginPermissionError`（`XADM-PKG-410`）且无副作用。宿主用环境变量或同名 Django settings `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS`（逗号分隔点 id，如 `core.auth.policy,core.menu.provider`）按点放行；`builtin` 与 `dev_mode=True` 调试上下文免开关；宿主直接 `ExtensionHub.register` 不受限。

```json
{"schemaVersion": 2, "id": "my_notes", "version": "0.1.0", "kind": "third-party", "permissions": ["extension.register", "event.subscribe"], "sandbox": {"mode": "subprocess", "timeoutMs": 5000, "maxConcurrency": 4}}
```

| 权限名 | 对应受控 API（`PluginContext`） | 何时需要 |
| --- | --- | --- |
| `service.register` | `provide_service` | 注册插件本地服务 |
| `extension.register` | `register_extension` / `define_extension_point` / `register_lifecycle_hook` | 扩展点 / 生命周期钩子 |
| `event.subscribe` | `on_event` | 订阅领域事件（如 `core.plugin.lifecycle`） |
| `event.publish` | `emit_event` | 广播领域事件 |
| `sandbox.spawn` | `execute_remote` | 子进程沙箱执行外部目标 |
| `settings.read` / `settings.write` | 读写宿主设置（按能力约定校验） | 使用宿主配置键 |
| `data.read` / `data.write` | `context.storage` 读写与种子（及数据能力） | 使用 runtime 插件 JSON 存储 |
| `network.outbound` | 发起外部网络请求 | 调用外部 API |
| `filesystem.read` / `filesystem.write` | 读写文件 | 访问文件面 |
| `lifecycle.manage` | 生命周期管理能力 | 显式参与生命周期操作 |

`permissions` 只允许具体权限名或 `prefix.*`（如 `event.*`）；顶层 `*` 被拒（`XADM-PKG-103`）；权限名小写点分至少两段，重复声明报错（`XADM-PKG-103`）。

**沙箱字段**：`mode`（schema 默认 `inprocess`；脚手架默认 `subprocess`，`--trusted-inprocess` 生成 `inprocess`）、`timeoutMs`（`5000`）、`maxConcurrency`（`4`）、`circuitBreakerThreshold`（`5`）、`resetMs`（`30000`）、`memoryMb`（`0` 不设）、`cpuSeconds`（`0` 不设）；前三项正整数、后两项非负整数；未知字段 / 类型错误报 `XADM-PKG-102`。
- `inprocess`：**有界 daemon 工作线程池**（按 `maxConcurrency` 懒扩容），超时立即返回但**不能强杀线程**；池满以 `ConcurrencyLimit` 拒绝并取消未开始任务；适合可信插件。
- `subprocess`：真子进程 + JSON 协议，超时 `kill` 回收，可选 POSIX 资源限制；不导入 `plugin.py`、不调 `register(ctx)`。`on_load` / `on_enable` 可返回 `{"extensions":[{"point_id","contribution_id","handler","priority","version","metadata","replace"}],"events":[{"event","handler","priority"}]}` 声明代理（同一声明重复报冲突），宿主校验权限后注册，调用经持久 worker `invoke` 执行入口顶层函数（`timeoutMs` 约束，失效单飞重拉）。
- **subprocess 作者须知**：运行期 API 为 `import xadmin_host` 的 `emit_event` / `register_extension` / `register_menu` / `register_route` / `get_config` / `get_setting` / `storage_get` / `storage_set` / `storage_delete` / `storage_list` / `translate` / `host_call`；参数 / 返回值须 JSON 可序列化，`context` 丢弃；宿主对象入参的标准点（`core.auth.policy` / `core.menu.provider` / `core.approval.biz_renderer` / `core.notification.channel` / `core.http.interceptor`）跨进程只拿 `str()` / JSON 值，仅 JSON 入参的点（`core.lifecycle.hook` / `core.search.provider` / `core.ai.action`）可靠；路由 payload 含 `user` / `granted_permission` 与白名单请求头（不转发 Cookie / Authorization / CSRF）；事件 handler 收 `{name,payload,version,source}`，需 `event.subscribe`；`memoryMb` / `cpuSeconds` 为 0 不设限（worker 仅 `memoryMb > 0` 施加 `RLIMIT_AS`，不施累计 `RLIMIT_CPU`）；`on_disable` / `unload` 逆序撤销；服务注册面 / 本地 DI / `define_extension_point` / `register_menu_provider` / `register_lifecycle_hook` 仍需 `inprocess`。
- 熔断 / 超时 / 并发满 / 异常返回 `SandboxResult` 不抛异常；`fallback` 时 `ok=true, degraded=true, value=fallback`。

**运行期契约与宿主服务（inprocess）**：清单 `contracts.provides` / `contracts.requires` 声明后，在 `register(ctx)` 用 `ctx.provide_contract(name, provider)` / `ctx.require_contract(name)`（未声明提供 `XADM-PKG-214`、重复提供 `XADM-PKG-215`、缺失或主版本不满足 `XADM-PKG-205`；提供方禁用即失效、重新启用恢复）。宿主服务经 `ctx.resolve_service` 解析（`from xadmin.sdk import HOST_SETTINGS_READER_TOKEN`）；首批 token：`HOST_EVENT_PUBLISHER_TOKEN`（`event.publish`）、`HOST_SETTINGS_READER_TOKEN`（`settings.read`）、`HOST_REQUEST_SERVICE_TOKEN`（`data.read`）；未开放服务不可解析且报错列出可用 token。带 `from __future__ import annotations` 的模块用字符串 token 常量或同名参数名。骨架见 `--template backend --trusted-inprocess`（`register(ctx)` + `on_load` / `on_enable` / `on_disable` / `on_unload` / `on_activate(ctx)` / `on_deactivate(ctx)`）。详见 [DI / 沙箱 / 权限 / 依赖求解 API §四](plugin-api-reference-sandbox.md)。

**回调语义分工**：`register` / `on_enable` / `on_disable` 进程本地、幂等、快速；`on_activate` / `on_deactivate` 由托管宿主在启用后 / 停用前执行，DB 控制面下同一代次只由 leader 执行一次（文件后端仅单进程语义），全局一次性副作用放这两个回调。

## 四、热加载 / 热更新 / 热卸载

| 场景 | 操作 | 生效方式 |
| --- | --- | --- |
| 本地开发 | `xadmin dev <插件目录>`（缺省监听）或 `--interval <秒>` | 文件变化（忽略 `__pycache__` / `.git` / `node_modules` / `*.pyc`）触发 `reload()`，输出 `reload` 事件 |
| 托管重载 | `xadmin runtime reload <id> --json` | 重读磁盘清单与 `plugin.py`；失败回滚旧版；保留启用状态 |
| 托管启停 | `xadmin runtime enable <id>` / `disable <id>` | 持久化启用意图并同步（`auto`：DB 控制面可用走 DB 状态 / 代次，否则文件；`XADMIN_PLUGIN_RUNTIME_STATE_BACKEND` 可指定）；失败按后端回滚本次意图 |
| 托管自动监听 | 默认开启（`XADMIN_PLUGIN_RUNTIME_WATCH=0` 关；仅 `web` 角色，`XADMIN_PROCESS_ROLE` 可指定） | 启动 `sync()` + 后台轮询（默认 1 秒）；文件或 DB 代次变化重载 / 对账；文件状态经 `.runtime-state.lock` 串行 |
| 离线包升级 | 改代码 / 提升 `version` → `package build --output ... --force` → `xadmin runtime upgrade <包> --json` | 覆盖落盘并保留启用状态；版本变化热更新、同版本热重载；安装 / 升级经控制面单写者租约锁（忙 `XADM-PKG-409`） |
| 热卸载 | `xadmin runtime disable <id>`；或删插件目录后 `sync` | 清理注册（扩展点 / 事件 / 服务）并卸载模块，无残留 |
| 前端 runtime 扩展 | `await reloadRuntimeExtension(id, options?)` / `unloadRuntimeExtension(id)` | 新版本完整成功才替换旧版；失败保留旧版；同 id 串行 |

## 五、打包上传与版本升级

```bash
# 构建确定性 .xadminpkg（可选 Ed25519 签名：--sign-key <私钥文件>；--frontend-dir 打入前端扩展产物）
uv run python manage.py xadmin package build plugins/my-notes \
  --output /tmp/my_notes-0.1.0.xadminpkg --force
# 前后端一体归档（signed-only 下缺一不可）：先 xadmin-ext --sign-key 签内层 xadmin.extension.json
# （公钥放 <extensions_dir>/trusted_keys/），外层归档再 --sign-key 覆盖 checksums（含 frontend/）
uv run python manage.py xadmin package build plugins/my-notes/my_notes \
  --frontend-dir dist-ext/my-notes/0.1.0 --output /tmp/my_notes-0.1.0.xadminpkg --force \
  --sign-key /path/to/ed25519-private.pem --json

# 校验归档完整性与签名（--key <Ed25519 公钥文件>；也可 --trusted-keys <可信公钥目录>；载荷 frontend_files）
uv run python manage.py xadmin package verify /tmp/my_notes-0.1.0.xadminpkg --key /path/to/pubkey

# 安装（目标已存在需 --force）/ 升级（保留启用状态）；含 frontend/ 时同时安装前端扩展
# 严格模式顺序：runtime install <pkg> → package grant <id> <permissions...> → runtime enable <id>
# 第三方 inprocess 还需在 grant 后执行 `xadmin package inprocess-opt-in <id>`（开发态 / DEBUG 免严格开关）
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

签名策略 `XADMIN_PACKAGE_SIGNATURE_POLICY`：`signed-only`（拒绝未签，`XADM-PKG-403`）/ `allow-unsigned`（放行未签，带签名仍须验签）；`--signature-policy` 单次覆盖。默认：① 环境变量合法值 → ② settings 同名合法值 → ③ pytest → ④ `DEBUG` / `DEBUG_DEV` 为真 → ⑤ 生产与无 Django 独立脚本 `signed-only`（`DEFAULT_SIGNATURE_POLICY = "signed-only"`）；非法值告警忽略。生产装未签名包须显式 `allow-unsigned`；`--key` 优先可信公钥目录；带签名无 `--key` 且无可信公钥仍 `XADM-PKG-403`；HTTP `install/upgrade` 自动用可信公钥目录与策略（不接受本地路径）。
**统一归档签名**：外层 `signature.ed25519` 保证归档完整性；内层 `xadmin.extension.json` 的签名 + 可信公钥目录才是前端索引 / 资产的信任根。`package build --frontend-dir`、`runtime install/upgrade` 与托管侧同按策略：`signed-only` 下内层未签或公钥未受信直接 `XADM-PKG-403`（提示 `xadmin-ext --sign-key` 或开发 `allow-unsigned`，不落位一半）；`allow-unsigned` 下未签放行但告警，生产 `signed-only` 不进索引；载荷带 `frontend_trust` / `frontend_trusted` / `frontend_signer`。

**作者须知**：落位目录与 `<extensions_dir>/<frontend_id>/<frontend_version>/` 在完整性锚定范围，运行期数据放 `ctx.storage` / `xadmin_host.storage_set`，勿在包目录落文件（`__pycache__` / `*.pyc` / `*.pyo` 例外）；统一包前端只能随包重装 / 移除（独立覆盖或删除 `XADM-PKG-428`）。

**第三方前端扩展发布**：用 `@xadmin-io/cli` 的 `xadmin-ext <source-dir> --out <out-dir> [--version x.y.z] [--minify] [--sign-key <pem>] [--key-id <id>] [--json]`（宿主仓 `pnpm build:runtime-extension`；共享运行时 7 项外置，其它裸模块含 `@/`、`@build/` 报错）构建 `<out-dir>/<id>/<version>/` 的 `xadmin.extension.json` / `entry.js` / `style.css` / `locales/*.json`（`entry` 重写、`files` 重算 SHA-256、可 Ed25519 签名）；交 `xadmin extension install`，或 `xadmin extension pack --output <zip>` 后 `xadmin extension publish`，或 `xadmin package build --frontend-dir` 打入统一归档随 `runtime install/upgrade` 安装（内层清单须按策略签名）；终落 `<extensions_dir>/<id>/<version>/`（默认 `settings.BASE_DIR/extensions`）。`@xadmin-io/sdk` 另有 `pnpm build:sdk:bundle`（`dist-bundle/` 的 `index.js` + `style.css` + `THIRD_PARTY_NOTICES.md` + 自包含 `index.d.ts`；`pnpm verify:sdk:package` 校验；bundle 外部 6 共享包、其余 66 内联），见 [前端 SDK API 参考](plugin-api-reference-frontend.md) §一。

**清单兼容区间语法**（`host` / `sdk.backend` 与 `sdk.frontend` 不同方言）：

| 字段 | 语法 / 语义 | 官方包口径 |
| --- | --- | --- |
| `host` / `sdk.backend` | PEP 440（逗号 AND；`>=` `<=` `>` `<` `==` `!=` `~=`；**不支持 `^` / `||` / x-range**，写 `^6` 报 `XADM-PKG-103`） | `">=6.0,<7"` / `">=2,<3"` |
| `sdk.frontend` | npm semver（`^` `~` `>=` `<` `||`、x-range；矩阵脚本与前端 `runtimeVersion.ts` 落地，Python 侧只做字符白名单） | `"^1"` |

`check_plugin_compat_matrix.py` 只做**静态清单区间校验**（拦不住「区间没变但宿主 API 变了」）；自译器不支持 hyphen range 与裸 `x`；`plugin-compat-matrix.yml` 的 `host_versions` 是预发布宿主占位，不改变校验行为。

版本升级纪律：

1. **版本号对齐**：`xadmin.json` 的 `version` ↔ `pyproject.toml` 的 `version`（`package install --dry-run` 回显）；不兼容旧宿主改 `host`，不兼容旧 SDK 改 `sdk.backend`。
2. **不改 package id**：`runtime upgrade` / 管理器 `update` 均拒绝改 package id。
3. **迁移**（路线 A 有模型）：`makemigrations <id>` 生成新迁移，不改已发布迁移；依赖写宿主已发布迁移。
4. **回滚**：热更新 / 归档安装失败不触碰旧版或旧目录（原子替换 + 旧目录备份）；`runtime disable` 保留数据与目录。

## 六、失败排查与错误码

先跑 `xadmin dev <插件目录> --once`（验证清单与生命周期）或 `xadmin runtime health --json`（验证托管状态）。

| 现象 / 退出码 | 可能原因 | 处理 |
| --- | --- | --- |
| `dev` 退出码 1，`state="invalid"`，`problems` 含 `XADM-PKG-101/102/103` | 清单缺失 / 坏 JSON / 字段、权限或 sandbox 非法 | 按问题码修 `xadmin.json`，重跑 `xadmin package validate <目录> --json` |
| `state="failed"`，含 `XADM-PKG-409` 或 `PluginLoadError` | `plugin.py` 导入失败、回调抛错 / 超时 / 熔断，或缺权限 `XADM-PKG-410` | 查 stderr / `problems`；补 `permissions`；查回调逻辑与超时 |
| 注册 `core.auth.policy` / `core.http.interceptor` / `core.menu.provider` 抛 `XADM-PKG-410` | 敏感点默认拒绝第三方注册 | 宿主配 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS=core.auth.policy,core.http.interceptor,core.menu.provider`（或同名 settings）；本地 `dev_mode=True` 免开关 |
| `runtime enable` 报 `XADM-PKG-301` | id 不在运行时根目录，或目录下无直接 `xadmin.json` / 清单非法 | 核对 `<root>/<package_id>/xadmin.json` 与 `xadmin runtime list --json` |
| `runtime` 报 `XADM-PKG-203/206/207/213` | `requires` 缺失 / host 或 SDK 区间不匹配 / 模块环（`207`）/ 包环（`213`） | 补依赖、修 `host` / `sdk.backend`、破环 |
| `runtime install` / `package install` / `upgrade` / `remove` / `purge` 报 `XADM-PKG-409` | 控制面单写者写锁被占（租约默认 300s）或操作失败 / 冲突 | 等前序操作结束重试（dry-run 不取锁） |
| `package build` / `adopt` / `migrate-plugin` / `distro build|export` 报 `XADM-PKG-421` | 输出已存在且未 `--force`（`404` 不再表示已存在） | 加 `--force` 或换输出路径 |
| `validate` / `list` / `doctor` 报 `XADM-PKG-210/211/212` | `210`（告警）同契约同主版本多提供方；`211` 第三方与核心契约同名；`212` 模块 `routes` / `ws` 正则不可编译 | 多提供方按最高版本→包名序；第三方去掉核心契约；修正则 |
| `runtime install` / `package build --frontend-dir` 报 `XADM-PKG-403` | `signed-only` 下内层 `xadmin.extension.json` 未签 / 未受信或外层未签 | `xadmin-ext --sign-key` 签内层、公钥放 `<extensions_dir>/trusted_keys/`、外层 `package build --sign-key`；仅开发 `allow-unsigned` |
| `runtime install` 报 `XADM-PKG-427` | 超制品库上限（默认 20 MiB，与上传一致），完整性锚点无法建立 | 调大 `XADMIN_PLUGIN_ARTIFACT_MAX_BYTES` 或配 `XADMIN_PLUGIN_ARTIFACT_DIR` |
| `extension install/remove` / 管理端点报 `XADM-PKG-428` | 统一包托管前端扩展，拒绝独立覆盖 / 移除 | 重装或移除整个 `.xadminpkg`（`runtime install` / `runtime remove`） |
| `runtime upgrade` 报 `XADM-PKG-426` / 步骤失败 `422` | 目标版本低于已装（降级）；升级步骤失败 | 确认版本或 `--allow-downgrade`；按 `422` 步骤排查 |
| `package validate --deep` 报 `XADM-PKG-501` | 包源码（含函数 / 类内延迟导入）import 宿主内部 app 或 `common.core.*`（或语法错误） | 改用 `xadmin.sdk` / `common.plugin_sdk` / `common.core.modules` 公开面 |
| `package validate --deep` 报 `XADM-PKG-502` / `503` / `504` | 种子 / JSON / `path` / 模块菜单声明不符；前端缺源码、`zh-CN`↔`en` 词条不对称或导入越界；菜单 `component` ↔ `pages` ↔ 权限点 ↔ 清单四向对账不一致 | 补 `seeds/` 与菜单声明；前端放源码、对称补词条、只从 `@xadmin-io/sdk` 导入；核对 `component` 与 `pages` key |
| 升级 DB 状态后端后启用列表不符 | 首次自动导入存量 `.runtime-state.json`（置 `state_imported`）；DB 已有行只置标记不覆盖 | 看 `sync()` 载荷 `state_imported` / `migrated_from_file`；重新 `runtime enable`，或 `import_file_state(root, force=True)` |
| `runtime install/upgrade` 报 `XADM-PKG-401/402/403` | 归档损坏 / 校验和或 sbom 不一致 / 签名失败；或 `signed-only` 下未签名 | 重建归档；核对 `--key` / `--trusted-keys` 与私钥；签名或显式配 `XADMIN_PACKAGE_SIGNATURE_POLICY=allow-unsigned` |
| 子进程插件 `on_load` / `on_enable` 声明未生效或失败 | 声明字段非法 / 缺权限 / 返回值或参数不可 JSON 序列化 / `context` 被丢弃 | 按 §三 格式返回；补 `permissions`；只传 JSON 可序列化值 |
| 非超管官方包权限不足 | 清单 `kind="official"` 不授予 `*`；包未被判 `builtin` | 补清单 `permissions`，或扫描官方清单 / 配 `XADMIN_OFFICIAL_PACKAGES` 追加 id |
| `xadmin dev` 后插件未在长驻服务生效 | 服务关闭 watcher（`XADMIN_PLUGIN_RUNTIME_WATCH=0`），或服务与 CLI 的 `XADMIN_PLUGIN_RUNTIME_DIR` 不同 | 取消禁用并统一根目录，或调 `get_runtime_host().sync()` |
| 改 `plugins_runtime` 后服务未重载 | 显式 `XADMIN_PLUGIN_RUNTIME_WATCH=0`，或改动在忽略目录（`__pycache__` 等） | 开启 watcher 或手动 `runtime reload <id>` |
| 路线 A：菜单不出现 / 接口 404 | 未重启进程或 `XADMIN_APPS` 未写入 | `xadmin package list --json` 看 `registered`；重启服务 |
| 路线 A：非超管 403 | 权限点未入库 | `sync_menu_permissions --update-seed` → `load_init_json` → `--dry-run` 缺口 0 |
| `widget` 模板报 `XADM-PKG-001` | 缺前端仓根或与 `--no-frontend` 同用 | 传 `--frontend-root` 或放同级 `xadmin-client`；去掉 `--no-frontend` |

**问题码速查**：`001` 参数/写盘/未知子命令；`101` 清单缺失或坏 JSON；`102` 类型/必填/未知字段；
`103` 身份/版本区间/权限名/sandbox 枚举非法；`201`/`202` 包 id 或模块/app 重复；`203`/`204`/`205` 依赖问题；
`206`/`207` 兼容区间不满足 / 模块依赖成环；`210` 契约多提供方（告警）/ `211` 第三方提供核心契约 /
`212` 模块路由正则不可编译 / `213` 包依赖成环 / `214` 契约未声明或版本不符 / `215` 契约重复提供；
`301` 目标不存在；`401`/`402`/`403` 归档 / 校验和或本地完整性 / 签名失败（含统一归档内层清单）；
`404`/`405`/`406` 缺制品 / 漏洞审计或 distro 依赖阻断 / 锁文件非法；`407`/`408` 缺确认 / 备份读取失败；
`409` 操作失败 / 冲突 / 控制面写锁忙；`410` 插件越权（缺权限）；`411`~`414` 扩展点治理（宿主保留点 / 元数据 /
未知点 / 别名环）；`415`/`416` 路由 pattern / 入参非法；`417`~`420` DI 服务错误（基类 / 未注册 / 循环 / 解析）；
`421` 输出目标已存在；`422` 升级步骤失败；`423` 输出与源相同；`424` 授权记录写入失败；`425` purge / restore 失败；
`426` 拒绝降级（`--allow-downgrade`）；`427` 制品入库失败 / 超制品库上限；`428` 前端扩展受统一包托管；
`429`~`436` 开发栈（工作区 / 库名 / 建删库 / manage.py / Docker / 容器启动 / 数据库步骤 / 进程启动）；
`437` 扩展发布网络失败；`438` distro 锁漂移；`439` 远端只读请求（`--url`）失败；
`501` 导入边界违规或源码语法错误；`502` 种子 / 权限点对账问题；`503` 前端贡献 / 词条 / 导入边界问题；`504` 四向对账问题。

## 七、与既有文档的分工

| 文档 | 定位 |
| --- | --- |
| **本文** `plugin-quickstart.md` | 三步接入、权限沙箱、热更新与排障 |
| [plugin-15min.md](plugin-15min.md) | 15 分钟全流程（CRUD / 审批 / AI / 仓外安装回滚） |
| [plugin-development.md](plugin-development.md) | 机制与边界（契约 / 扩展点 / 模块裁剪 / 预设 / 种子） |
| [plugin-limitations-and-roadmap.md](plugin-limitations-and-roadmap.md) | 已知限制与能力边界 |
| [plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md) | 专项验证、待办与复跑命令 |
| [plugin-framework.md](../architecture/plugin-framework.md) | 架构设计 |
| [plugin-security-and-trust.md](../architecture/plugin-security-and-trust.md) | 安全与信任 |
| [plugin-distribution-and-ops.md](../architecture/plugin-distribution-and-ops.md) | 分发与运维 |
| [plugin-api-reference.md](plugin-api-reference.md) / [plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md) / [plugin-api-reference-cli.md](plugin-api-reference-cli.md) / [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md) | API 与命令参考（SDK / 生命周期 / CLI·HTTP·env / 前端） |
| [recipes.md](recipes.md) / [secondary-dev-quickref.md](secondary-dev-quickref.md) | 任务处方 / 场景索引 |
