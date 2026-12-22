---
name: xadmin-plugin-dev
description: xadmin 插件与扩展开发工作流（xadmin-server / xadmin-client）：不改宿主源码的二开插件、runtime 扩展与扩展点贡献，从扩展原语选型、脚手架、模型/CRUD/种子/权限、前端扩展、沙箱授权到打包安装、热更新和验收都从这里开始。Use when 新增或修改 xadmin 插件、运行时扩展、extension point/contract 贡献，或用 xadmin package/runtime 命令排查插件发现、校验、安装、启用、热重载与升级问题时。边界：宿主内建功能的后端/前端改动交 xadmin-backend-dev / xadmin-frontend-dev；平台发版交 xadmin-release；PyPI/npm 发布交对应 release skill；真实部署升级交 xadmin-deploy；纯故障分诊交 xadmin-troubleshoot。
---

# xadmin 插件与扩展开发

先判断是不是插件任务：**不 fork 宿主、不改宿主 `server/urls.py` / `loadjson/` / `src/views/`**，
把能力放进独立包，用宿主公开的扩展原语、清单、权限与运行时装起来。插件仍受根 `AGENTS.md`、
`xadmin-server/AGENTS.md`、`xadmin-client/AGENTS.md` 的全部硬红线约束；本 skill 只补充插件路线。

## 一、适用与不适用

**加载本 skill 的信号**：`plugin`、`插件`、`扩展`、`xadmin package`、`xadmin runtime`、`xadmin dev`、
`xadmin.extension.json`、`xadmin.json`、`.xadminpkg`、`extension point`、`contract`、
`fullstack-runtime`，或要“不改宿主加能力”。

**不适用**：改内建 app 的 ViewSet/模型/种子（`xadmin-backend-dev`）、改宿主 Vue 页面（`xadmin-frontend-dev`）、
发平台镜像（`xadmin-release`）、发布 PyPI/npm 包（`xadmin-pypi-release` / `xadmin-npm-release`）、
真实安装升级（`xadmin-deploy`）。**插件不是免契约通道**：宿主 API、权限点、种子与前端导入边界仍要过门禁。

## 二、开工前必读

按顺序，不要凭记忆敲命令：

1. 根 `AGENTS.md` → `xadmin-server/AGENTS.md` → 涉及前端时 `xadmin-client/AGENTS.md`；
   任务路由或验收不清先加载 `xadmin-dev`。
2. 第一次接入读 `xadmin-server/docs/guide/plugin-quickstart.md`（三步主路径）与
   `xadmin-server/docs/guide/plugin-15min.md`（完整 CRUD/前端/验收链路）。
3. 先选原语：`xadmin-server/docs/architecture/extension-primitives.md`；再按问题查
   `xadmin-server/docs/guide/plugin-development.md`（机制）、`docs/architecture/plugin-framework.md`（五层）、
   `docs/architecture/plugin-security-and-trust.md`（信任/授权/隔离）、
   `docs/architecture/plugin-runtime-lifecycle.md`（生命周期/持久 worker/快照）、
   `docs/guide/plugin-limitations-and-roadmap.md`（不要承诺不存在的热能力）。
4. 官方样例与模板是事实源：`xadmin-server/examples/plugins/xadmin-demo-plugin/`、
   `xadmin-server/examples/plugins/xadmin-runtime-plugin/`、`xadmin-server/examples/plugin-templates/README.md`。
   新增原语或改运行时，先看 `xadmin-server/tests/unit/common/plugin/` 与
   `xadmin-server/tests/integration/plugins/test_plugin_demo.py` 的守护。
5. 看现场：`git -C xadmin-server status --short`、`git -C xadmin-client status --short`、相关门禁；
   工作区里已有的未提交改动不是你的，不覆盖、不 stash。

### 先选对原语（不要自造机制）

| 你的需求 | 首选原语 | 关键点 |
|---|---|---|
| 替换全局单实现 | 契约（contract） | 单提供方，重复注册 fail-fast；只改白名单内的契约 |
| 按名消费一个提供方 / 内置与运行期登记 | 扩展点（extension point） | 标准三域（通知渠道 / AI 动作 / 审批渲染器）由标准扩展点统一承载；宿主内置 / 声明 / 运行期登记是宿主托管贡献 |
| 多贡献、可排序、可隔离 | 扩展点（extension point） | 贡献用 `register_extension` 等公开面，不要覆写标准点 |
| 单向通知 / 解耦 | 领域事件（event） | 订阅与发布按需申请最小权限 |
| 可裁剪的功能块 | 模块（module） | `xadmin.json` 的 `modules` / `{app}/xadmin.json` |
| 可安装、验签、授权、卸载 | 包（package） | `xadmin.json` schemaVersion 2 + `.xadminpkg` |
| 需要模型 / 迁移 / 种子 / WS / 周期任务 | **Django app 通道** | 必须 `backend.apps`，走路线 A，重启生效 |
| 只需要运行期扩展 / 热加载 | **runtime 通道** | inprocess 的 `plugin.py` 用 `register(ctx)` + 生命周期 + `PluginContext`；subprocess 走 `import xadmin_host` 声明式钩子，无 `ctx`；**不支持 Django 模型/迁移** |

两条通道可组合（runtime 轻量行为 + Django app 模型），要按能力成本选：
**模型、迁移、种子、WS、周期任务走 backend.apps；runtime 插件没有这些能力**。不要把宿主的
`ExtensionHub`、内部 import 或私有 API 当扩展面；宿主保留的标准扩展点不可替换，敏感扩展点需宿主 opt-in。

## 三、脚手架与你必须保持一致的四个身份

在 `xadmin-server/` 下：

```bash
# 首次跑通：完整插件 + 示例模型 + CRUD + 前端扩展页（推荐先跑通再改）
python manage.py xadmin package create my-notes --template fullstack --with-demo-model

# 其他模板
python manage.py xadmin package create my-notes --template fullstack-runtime  # 独立前端，免前端仓
python manage.py xadmin package create my-notes --template backend   # 仅后端
python manage.py xadmin package create my-notes --template adapter   # 扩展点适配器
python manage.py xadmin package create my-notes --template widget    # 仅前端扩展
python manage.py xadmin package create my-notes --dry-run           # 先看将生成的文件
```

模板矩阵、产物树与全部参数见 `docs/guide/plugin-quickstart.md` §二 / `plugin-15min.md` §二。
`my-notes` / `my_notes` 会被归一为：

| 身份 | 形态 | 必须一致的位置 |
|---|---|---|
| 插件 id / app label | `my_notes` | `xadmin.json.id`、`backend.apps`、`XADMIN_APPS`、`migrate <id>` |
| 组件名 | `MyNotes` | 前端 `name`、菜单 `name`、权限点后缀 `list:MyNotes` |
| 前端目录 | `my-notes` | `src/extensions/my-notes/`、菜单 `component` |
| 清单 | `xadmin.json`（schemaVersion 2） | 与 `apps.py` 同级，不是 `pyproject.toml` 所谓的分发包根 |

`xadmin.json` 放在插件包目录（与 `apps.py` 同级）；`pyproject.toml` 在分发包根（可含唯一一层
`*/xadmin.json`）。包身份与目录名不一致会造成发现 / 权限 / 路由错位。v1 旧清单不再被发现，
6.0 不提供自动迁移命令：按 `plugin-quickstart.md` 直接准备 v2 `xadmin.json`
（`schemaVersion: 2`）并执行 `xadmin package validate`；存量 Django app 用
`xadmin package adopt <app|目录>`。
**不要手写 v1 清单**，不要改 `xadmin.json` 的 package id 来做升级（`runtime upgrade` 拒绝）。

## 四、路线 A：Django app 插件（模型 / CRUD / 菜单 / 权限点）

适用于 `fullstack`、`backend`、`adapter` 或 `fullstack-runtime --with-demo-model` 的模型部分。

1. 起栈并保持热加载：`bash ops/dev_up.sh --hot`（web 容器热，celery/beat 不热）。
2. `python manage.py xadmin package create ...` 后改代码；`--with-demo-model` 的骨架先原样跑通。
3. 预演与落库：`python manage.py xadmin package install plugins/my-notes --dry-run` →
   `... install plugins/my-notes`。install 是幂等六步：校验 → uv pip install -e → 写
   `XADMIN_APPS` → migrate → `load_init_json` + 权限缺口扫描 → `doctor`。
4. **启动期装配的改动必须重启**：`docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy`
   （celery 配置再加 `xadmin-celery-beat`）。`--hot` 只让 web 重载；配置/种子/模型变更不要只看单测。
5. 模型与 CRUD：先完成 install 并重启，确认模型已进 `INSTALLED_APPS`，再运行
   `python manage.py generate_crud my_notes.MyNote --plugin my_notes`。`--plugin-path` 只用于
   定位尚未被发现的插件清单，**不能让未注册模型通过 `apps.get_model`**；模型取不到时仍会报
   `未找到模型 ...（模型需已注册在 INSTALLED_APPS）`。迁移用
   `python manage.py makemigrations my_notes`；**不改已发布迁移**。新增 action 同步本插件的种子权限点：
   `python manage.py sync_menu_permissions --update-seed` 后 `load_init_json`，再
   `--dry-run` 确认缺口 0。
6. 前端扩展页放 `xadmin-client/src/extensions/my-notes/`，不是 `src/views/`；菜单 `component`、
   `pages`、权限点、权限种子保持四向一致。前端只从 `@xadmin-io/sdk`（可及 `@/sdk/plugin` 的
   宿主别名）导入公开面，不深层 import 宿主内部；词条 zh-CN / en 对称。
7. 验收：`python manage.py xadmin package list --json`（registered=true）、
   `python manage.py doctor --plugin my_notes`、`python manage.py sync_menu_permissions --dry-run`、
   `python manage.py load_init_json --check`、`uv run pytest plugins/my-notes/my_notes/tests -q`；
   涉及接口/元数据/权限时按 E2E 口径跑相关 `*:fresh` 或说明为何不需要。

## 五、路线 B：runtime 扩展（生命周期 / 扩展点 / 热更新）

适用于 `fullstack-runtime`（默认无需宿主前端仓）或只走 `plugin.py` 的扩展。

1. 生成 → 独立前端（仅 `frontend/` 模板需要）：
   `xadmin-ext plugins/my-notes/frontend --out dist-ext --version 0.1.0`；
   宿主仓可用 `pnpm build:runtime-extension`。`xadmin-ext` 来自 `@xadmin-io/cli`，宿主根没有该 bin。
2. 本地验证不写库、不改 config：`python manage.py xadmin package validate plugins/my-notes --deep --json`；
   `python manage.py xadmin dev plugins/my-notes --once --json`（成功 `state=enabled`、`problems=[]`）；
   监听开发用 `xadmin dev plugins/my-notes`（完成后 Ctrl-C，勿留 watcher）。
3. 打包：`package build ... --output ... --force [--frontend-dir ...] [--sign-key ...]` →
   `package verify ... --json`。前端 runtime 贡献在 `xadmin.extension.json`，输出布局
   `<out>/<id>/<version>/`；只外置 SDK 约定的共享包，其余可外置导入会被 `XADM-PKG-501/503` 拒绝。
4. 严格模式顺序：`runtime install <包> --json` → `package grant <id> <permissions...> --json` →
   `runtime enable <id> --json`。`package grant` 对**未托管**包报 `XADM-PKG-301`；strict 下未托管
   runtime 插件按空授权 fail-closed，受控调用缺权限报 `XADM-PKG-410`。
   运行根目录是 `<root>/<package_id>/xadmin.json`，与分发根多一层，不要装错。晋升/重装：
   `runtime upgrade <包> --json` 保留启用状态并原子回滚；`runtime disable` 保留数据。
5. 热加载事实：默认 watcher 只在 long-running **web** 角色启动（约 1s；`XADMIN_PLUGIN_RUNTIME_WATCH=0`
   可关，`worker` / `beat` / `cli` / `test` 不启动）；`xadmin runtime reload <id>`、`enable/disable`、`upgrade` 会热收敛；
   `xadmin dev` 用独立管理器，
   `--once` 不写状态/不碰 DB。**改 `plugin.py`、清单、前端、模板或运行时实现先按对应门禁验证**；
   服务重启 / 配置变更仍需按 server AGENTS 重载。热更新失败保留旧版本，不手动删 `.runtime-state` 或 DB 状态。
6. 验收：`runtime status <id> --json`（state/enabled/registered/service_count/extensions）、
   `runtime health --json`（ok=true）、
   `runtime list --json`（顺序）、`package why <id> --json`（归属/文件）；完整错误码表见
   `docs/guide/plugin-quickstart.md` §六，禁止靠关闭 strict 或改宿主骗绿。

## 六、权限、沙箱与信任红线

- **最小权限**：清单 `permissions` 只写实际用到的具体名或前缀 `event.*`；顶层 `*` 被拒绝（`XADM-PKG-103`）。
  权限只是“可调用”，不是授予：宿主按内置/verified/unverified 与 `package grant` 求交集。
- **`kind` 不是信任**：清单自写 `official` 不授权；只有宿主内置白名单 / `XADMIN_OFFICIAL_PACKAGES` 才是
  builtin。不要声称、不要绕过。
- **严格模式默认开**（`XADMIN_PLUGIN_STRICT_SECURITY`，pytest/DEBUG 关）：第三方默认应走
  `subprocess` 且实测隔离；`inprocess` 需管理员逐包 `xadmin package inprocess-opt-in <id>`。
  生产不要设置 `XADMIN_PLUGIN_STRICT_SECURITY=0`；本地调试才可用。
  **默认容器前提**：官方镜像默认非特权容器（默认 seccomp、`uid=1001`）内 `bwrap` 探测失败、
  `effective=none` 属已记录事实，严格模式下第三方 `subprocess` 会被拒绝（`doctor --plugin <id>`
  报「插件隔离前提」阻断项）；部署前按环境已知事实满足其一：允许非特权 user namespace
  （Ubuntu 24.04 核对 `kernel.apparmor_restrict_unprivileged_userns` /
  `kernel.unprivileged_userns_clone` 后复测）、安装器可选档 `./xadmin.sh config plugin-isolation 1`
  （仅追加 `seccomp=unconfined + systempaths=unconfined`，无特权 / 无 cap_add；2026-12-20 非特权
  `uid=1001` 实测 bwrap 7/7）、配置经实测生效的 `XADMIN_PLUGIN_WORKER_WRAPPER`、
  或管理员逐包 `xadmin package inprocess-opt-in <id>`（隔离更弱，不推荐作为默认）。不要把
  `--privileged` 或关闭 `XADMIN_PLUGIN_STRICT_SECURITY` 当默认方案，详见
  `docs/guide/plugin-distribution-and-ops.md`。
- **敏感扩展点**：`core.auth.policy` / `core.http.interceptor` / `core.menu.provider` 需宿主显式
  `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS` opt-in；`dev_mode` 不免生产。
- **路由**：runtime 路由必须以 `^/api/xadmin-ext/<package_id>/` 开头；默认走 DRF 登录认证，
  权限点写在路由 `metadata.permission`（有则中间件 403），匿名需清单 `runtime.publicRoutes` 声明；
  `XADMIN_RUNTIME_ROUTE_AUTH=0` 只允许开发。不要绕过认证或权限中间件。
- **沙箱字段**：`mode` `inprocess`/`subprocess`，`timeoutMs`、`maxConcurrency`、
  `circuitBreakerThreshold`、`resetMs`、`memoryMb`、`cpuSeconds` 必须在上限内；未知字段报 102。
- **生命周期**：`register/on_enable/on_disable` 保持幂等、快速；一次性写库/外部注册副作用放
  `on_activate` / `on_deactivate`（托管宿主一次，DB 控制面 leader 语义）。不要把事件 handler 写成
  do 副作用的重活；超时/熔断按 `SandboxResult` 处理。
- **归档与签名**：默认 `signed-only`（pytest / DEBUG 默认 `allow-unsigned`）；生产安装未签名包须显式
  `XADMIN_PACKAGE_SIGNATURE_POLICY=allow-unsigned`；不关闭签名策略、不改可信公钥目录。
  `.xadminpkg` 的校验和 / SBOM / 签名不可改。下载安装前 `package verify`。

## 七、验证与收工

按改动风险选，不机械全跑；全量索引是 `xadmin-server/docs/ci-gates.md`。

```bash
# 插件自身（xadmin-server 根）
uv run python manage.py xadmin package validate plugins/my-notes --deep --json
uv run python manage.py xadmin dev plugins/my-notes --once --json
uv run python manage.py xadmin runtime health --json
uv run python manage.py xadmin runtime status my_notes --json
uv run python manage.py xadmin package list --json
uv run python manage.py doctor --plugin my_notes
uv run python manage.py sync_menu_permissions --dry-run
uv run python manage.py load_init_json --check
uv run pytest plugins/my-notes/my_notes/tests -q

# 改宿主插件内核 / 模板 / 文档时（在 xadmin-server 根）
uv run pytest tests/unit/common/plugin tests/integration/plugins -q
uv run python scripts/check_plugin_compat_matrix.py
uv run python scripts/check_plugin_watch_budget.py
uv run python scripts/check_ai_skills.py --sync && uv run python scripts/check_agent_guides.py

# 前端 runtime 扩展 / 宿主扩展源码（xadmin-client 根）
pnpm check:extension-boundary
pnpm check:menu-components && pnpm check:i18n
pnpm typecheck && pnpm lint && pnpm test:run
```

- **完成判据**：清单 `--deep` 零问题；`dev --once` / `runtime health` 正常；路径 A 的
  `package list`、`doctor --plugin`、权限缺口 0、migrate / seed / 测试通过；路径 B 的
  verify → install → grant → enable 状态与授权一致；前端贡献通过 extension-boundary；真实浏览器
 或 E2E 有证据（或写明为何不适用）；未验证项与失败项如实汇报。
- **发布前对齐**：`xadmin.json` 的 `version` ↔ `pyproject.toml` 的 `version`，`host` / `sdk` 兼容区间
  写对；路线 A 回滚从 `config.yml` 的 `XADMIN_APPS` 移除 app 并重启（插件表与数据默认保留），
  `migrate <id> zero` 不可逆、先备份。版本升级不改 package id。
- **改宿主运行时 / 模板 / 契约还要**：重载/重启对应服务，按 server AGENTS 与 E2E `*:fresh` 规则验证；
  跑 `check_plugin_compat_matrix.py` / `check_plugin_watch_budget.py` 与相关插件测试，别只跑插件冒烟。
- **必须在报告里写**：改了哪条通道（A/B）、清单 id/版本、授权了哪些权限、是否 strict/签名、
  用了哪些命令与关键输出；不要用「看起来可以」代替验收。

## 八、遇到这些就停，不要硬绕

- 需要改宿主路由 / 直接 import 宿主内部 / 改 core 源码才能实现：停下来对齐方案，优先用公开
  扩展原语、契约或事件；确实缺原语才升级为宿主开发任务（`xadmin-backend-dev`）。
- 需要绕过 strict、`package grant`、敏感点 opt-in、路由认证、签名策略才能跑通：停止，这是安全红线。
- 需要改 package id、兼容区间、已有迁移或宿主全局契约：先和用户确认兼容/升级策略。
- 需要真实发布、升级生产、清理运行时数据：按 release / deploy / 数据库操作规则，先确认授权。
- 问题码 101/102/103 → 清单；201/202 → 重复；203/204/205 → 依赖；206/207 → 兼容 / 依赖成环；
  301 → 目标不存在（未托管包做 grant 也报它）；401/402/403 → 归档 / 完整性 / 签名；
  409 → 写锁 / 冲突；410 → 权限；501/502/503/504 → 导入边界 / 种子对账 / 前端 / 四向对账；
  先读 `docs/guide/plugin-quickstart.md` §六，不猜日志。

## 九、跨 skill 路由

| 场景 | 切换到 | 说明 |
|---|---|---|
| 宿主业务改代码（非插件）或不确定任务 | `xadmin-dev` | 再由它路由；插件路线主责本 skill |
| 宿主内建后端接口 / 模型 / 迁移 / 种子 | `xadmin-backend-dev` | 插件依赖的宿主公开面变化按它走 |
| 宿主页面 / 组件 / 样式 / 前端 E2E | `xadmin-frontend-dev` | 插件前端只改 `src/extensions/` 或独立 `frontend/`，仍遵守前端红线 |
| 平台版本 / 五仓镜像 / 正式发布 | `xadmin-release` | 本 skill 不打包平台、不推 tag |
| PyPI / npm 包（含 `xadmin-ext` 发布） | `xadmin-pypi-release` / `xadmin-npm-release` | 插件 `.xadminpkg` 不是 npm / PyPI 发布 |
| 安装 / 升级 / 备份恢复 / 回滚 | `xadmin-deploy` | 生产运行与回滚交它，不在插件开发里直接动 |
| 现象不明、环境/数据/运行时故障 | `xadmin-troubleshoot` | 先保现场与证据，再回本 skill 最小修复 |
| 只读审查启动 | `xadmin-code-review-startup` | 审查协议由它定，本 skill 不做只读启动旁路 |

> 插件开发主责本 skill；宿主公共契约/权限模型要改时先停并交叉 `xadmin-backend-dev` / `xadmin-frontend-dev`。
