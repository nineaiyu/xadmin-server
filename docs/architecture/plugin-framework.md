# 插件运行时框架架构（DI / 扩展点 / 沙箱 / 权限 / 生命周期）

> 本文描述 xadmin 插件**运行时框架**的分层设计、扩展点体系、权限与兼容策略。
> 决策依据见 [ADR-109](../adr/ADR-109-plugin-runtime-framework.md)；开发者上手见
> [plugin-quickstart.md](../guide/plugin-quickstart.md)；
> 全量 API 签名见 [plugin-api-reference.md](../guide/plugin-api-reference.md)，
> 沙箱 / 权限 / 依赖细节见 [plugin-api-reference-sandbox.md](../guide/plugin-api-reference-sandbox.md)，
> 生命周期 / 上下文见 [plugin-api-reference-lifecycle.md](../guide/plugin-api-reference-lifecycle.md)，
> CLI / HTTP 管理端点见 [plugin-api-reference-cli.md](../guide/plugin-api-reference-cli.md)，
> 前端 SDK 见 [plugin-api-reference-frontend.md](../guide/plugin-api-reference-frontend.md)；
> **生命周期 / 沙箱 / 托管流程细节**已拆至 [plugin-runtime-lifecycle.md](plugin-runtime-lifecycle.md)；
> 既有包/契约/模块声明机制见 [plugin-development.md](../guide/plugin-development.md)。
>
> **一句话模型**：统一包清单（`xadmin.json`）+ 运行时管理器（`PluginRuntimeManager`）
> 把「发现 → 装载 → 启用 → 禁用 → 热更新/回滚 → 卸载」变成可观测的状态机；
> 插件在**权限上下文**与**沙箱策略**内通过 `PluginContext` 注册服务、扩展点、事件与能力，
> 卸载或禁用时逆序自动撤销。

## 一、定位与边界

### 1.1 与既有 Package / Manifest / Contract / Capability / Event 的关系

| 既有能力 | 负责什么 | 与运行时框架的关系 |
| --- | --- | --- |
| Package / Manifest（`xadmin.json` v2） | 包身份、兼容区间、依赖、模块、种子、契约声明 | 运行时框架的**唯一输入**；新增可选 `permissions` / `sandbox` |
| Contract（`register_contract`） | 全局「单提供方」替换缝 | 继续独立工作；运行时**不建立第二套契约注册表** |
| Capability（`common.core.capability`） | 单提供方 SPI（通知渠道 / AI 动作 / 审批渲染器） | 保留不变；`PluginContext.provide_capability` 加权限校验与自动撤销 |
| Extension Points | **多贡献、可排序、可版本兼容**挂点 | Capability 换实现，扩展点加贡献；标准点目录为既有 SPI 提供兼容命名 |
| Domain Events（`common.core.events`） | 进程内领域事件广播 | 生命周期转换广播 `core.plugin.lifecycle`；`on_event` 订阅自动撤销 |
| 模块裁剪（`ModuleSpec`） | 停用模块时六层裁剪 | 仍由 `modules.py` 声明；运行时 enable/disable 与模块裁剪正交 |
| 插件 JSON 存储（`context.storage`） | runtime 插件无迁移持久化 + 声明式种子 | 与 Django 模型 / 迁移（installed 形态）并行；按 `package_id` 隔离，默认内存后端、宿主可切 Django ORM 后端 |

### 1.2 设计约束

- 内核实现集中在 `packages/xadmin-common/common/core/plugin/`，不新增平行注册表；宿主接入（CLI / 托管 / 观测）只消费管理器与稳定 SDK，不直接访问内部辅助模块。
- 插件作者只依赖 `xadmin.sdk`（`common.plugin_sdk` 门面）与 `@xadmin/sdk`（前端），不依赖内核内部实现路径。
- 内核与管理器不访问数据库；托管宿主默认文件状态，DB 控制面为可选后端（不可用回落文件）；`xadmin dev` 不访问数据库、可脱离迁移与种子运行。
- 模块拆分遵守行数门禁（单文件 ≤ 500 行、单函数有效代码 ≤ 100 行）。

## 二、分层架构总览

```text
┌────────────────────────────────────────────────────────────────────────────┐
│ 宿主接入层（devtools / xadmin-client）                                      │
│  CLI：xadmin dev / xadmin runtime / xadmin package *                       │
│  托管：RuntimePluginHost（发现·同步·启停·归档安装·文件轮询）+ 启动期 watcher │
│  前端：@xadmin/sdk（runtime 扩展加载/热重载、动态扩展点）                    │
├────────────────────────────────────────────────────────────────────────────┤
│ 生命周期与管理层（lifecycle*）                                              │
│  PluginRuntimeManager：状态机、注册/加载/启用/禁用/卸载、reload/update 回滚   │
│  PluginContext：本地 DI 容器 + 权限作用域 + 受控注册面 + 自动撤销 + JSON 存储 │
│  观测：core.lifecycle.hook / handle_hook / 审计回调 / core.plugin.lifecycle  │
├────────────────────────────────────────────────────────────────────────────┤
│ 依赖求解（dependencies）  │ 权限管控（permissions）  │ 沙箱隔离（sandbox*）    │
│ 包级拓扑排序 / 环检测     │ 上下文·策略·通配·审计    │ 进程内/子进程/熔断降级  │
├────────────────────────────────────────────────────────────────────────────┤
│ 扩展点层（extension_points / standard_points）                              │
│  动态 define/register、优先级、主版本适配器、别名、异常隔离、标准点 9 个      │
├────────────────────────────────────────────────────────────────────────────┤
│ 依赖注入层（container）                                                     │
│  singleton / transient / scoped、自动注入、循环检测、作用域释放、override    │
├────────────────────────────────────────────────────────────────────────────┤
│ 清单与发现层（common.core.package，既有）                                    │
│  xadmin.json 加载/校验（含 permissions/sandbox）、注册表、契约、启动期发现    │
└────────────────────────────────────────────────────────────────────────────┘
```

### 2.1 内核模块职责与依赖方向

路径简写：未注明者相对 `packages/xadmin-common/common/core/plugin/`；`package/` 相对 `common/core/package/`；`services/` 相对 `packages/xadmin-devtools/devtools/services/`；`client/` 相对 `xadmin-client/src/sdk/plugin/`；`devtools/management/commands/xadmin.py` 按 `devtools/` 别名；`common/plugin_sdk.py` 与 `xadmin/sdk/__init__.py` 按原路径。

| 模块 | 源码 | 职责 |
| --- | --- | --- |
| DI 容器 | `container.py` | 服务容器、生命周期、自动注入、循环检测、`override`、scope 释放；按 token 构造锁；无作用域 `SCOPED` 退化 transient |
| 扩展点 | `extension_points.py` / `hub.py` / `extension_point_models.py` | 定义 / 贡献 / 别名 / 适配器 / `remove_point` / 报告 / 隔离；`stability`；`ExtensionHub` 统一调用（含 `call_contribution`）/ 注册 / 能力查询 / `describe`；异常与模型类型 |
| 标准扩展点 | `standard_points.py` | 9 个标准点声明 / 幂等登记 / 成熟度（**9 个全部 `stable`**）/`STABLE_EXTENSION_POINTS`/摘要 |
| runtime 路由 | `routes.py` | 进程级 `RuntimeRouteRegistry`（`register`/`match`/`unregister`/`discard`/`describe`/`has_routes`/`clear`）、`RuntimeRouteError`/`RouteRecord`/`RouteMatch`、`get_runtime_route_registry`/`reset_runtime_routes`；菜单节点规整与上下文注册实现 |
| 包级 i18n | `package/i18n.py` | `locales/<lang>.json` 加载 / 展平 / 语言回退、`PackageTranslator`（延迟加载 + `RLock` + `reload`/`translate`/`has_key`/`catalog`）、`available_languages`/`load_package_locales`/`translate_package_message` |
| 插件 JSON 存储 | `storage.py` | `StorageBackend` ABC、`InMemoryStorageBackend`、`PluginStorage`（`get`/`list`/`set`/`delete`/`clear`/`seed`）、`StorageContextMixin`（`context.storage`）、`get_storage_backend`/`register_storage_backend`/`reset_storage_backend` |
| 沙箱 | `sandbox_core.py` / `sandbox_inprocess.py` / `sandbox_subprocess.py` / `sandbox_worker.py` / `sandbox.py` | 策略 / 结果 / 熔断 / 统计；有界 daemon 线程池；一次性子进程 JSON 协议与源码加载；`SandboxManager`（按 `plugin_id` 隔离熔断 / 统计）+ 单例 |
| 权限与信任 | `permissions.py` / `package/trust.py` | 15 个权限常量（含 `route.register`）、安全上下文、`PermissionPolicy`、通配、审计回调、`XADM-PKG-410`；`TrustLevel`/`TrustResolver`/`default_trust_resolver`/`resolve_trust_level`（官方清单扫描 + `XADMIN_OFFICIAL_PACKAGES`） |
| 生命周期并发锁 | `lifecycle_locks.py` | `PluginLockMixin`：全局短锁 + per-plugin `RLock`，同插件串行、不同插件不阻塞 |
| 依赖求解 | `dependencies.py` | `requires` 拓扑排序（Kahn + 最小堆）、缺失 / 环 / 兼容问题 |
| 插件上下文 | `context.py` | 本地容器 + 权限作用域 + 受控注册面（含 `register_route`/`register_menu`/`register_menu_provider`/`translate`/`storage`）+ 撤销回调 + 沙箱执行 |
| 生命周期 | `lifecycle_errors.py` / `lifecycle_models.py` / `lifecycle_loader.py` / `lifecycle_runtime.py` / `lifecycle.py` | 状态 / 迁移 / 异常；`PluginDescriptor`/`PluginStatus`/`PluginRecord`；`plugin.py` 查找与私有模块清理；`PluginRuntimeManager`（注册 / 加载 / 启停 / 卸载 / reload / update / 查询与健康）；默认单例 |
| 隔离导入 | `lifecycle_imports.py` | 私有命名空间 `compile + exec`、自定义 `__import__`、不改全局 `sys.path`/`meta_path`、同名隔离、无 `.pyc` |
| 热更新与快照 | `lifecycle_hotswap.py` / `lifecycle_snapshot.py` / `lifecycle_snapshot_store.py` | `reload`/`update` 先暂存后切换、失败用全文件快照物化回滚（含子进程 worker）；快照采集插件根常规文件并物化到独立临时目录 |
| 子进程 worker | `lifecycle_subprocess.py` / `lifecycle_worker.py` / `lifecycle_worker_server.py` / `lifecycle_callbacks.py` | AST 预检、声明式代理；JSON lines RPC（`load`/`call`/`invoke`/`shutdown`）、同周期复用、超时进程组 SIGKILL、pid/generation/restarts；跨回调状态、POSIX rlimit、stdout 重定向 stderr；回调执行与失败隔离 |
| 查询 / 观测 | `lifecycle_queries.py` / `lifecycle_events.py` / `lifecycle_observability.py` | 只读查询与审计回调；扩展点钩子 / `handle_hook` / 事件广播；描述与健康快照 |
| SDK 稳定面 | `common/plugin_sdk.py` / `xadmin/sdk/__init__.py` | 全部二开稳定导出（只增不删，惰性解析业务域符号）；`xadmin.sdk` 门面（对象恒等、按需解析） |
| 清单安全扩展 | `package/security.py` | `permissions`/`sandbox` 解析与校验 |
| 运行时托管 | `services/plugin_runtime_host.py` / `plugin_runtime_query.py` / `plugin_runtime_ops.py` / `plugin_runtime_archive.py` / `plugin_runtime_watch.py` / `plugin_runtime_store.py` | `RuntimePluginHost`：发现 / 同步 / 启停状态持久化 / 归档安装 / 轮询；列表 / 单插件状态 / 健康快照（`_enabled_ids_locked()` 批量启用映射）；启停 / 重载（按后端读改写、失败回滚、审计摘要）；`.xadminpkg` 校验 / 安全解包 / 原子替换；`RuntimeWatcher` 轮询 / 统计；状态文件原子读写与 `.runtime-state.lock` / `*_state_for` 后端分发 |
| 控制面模型 | `devtools/models.py` + `migrations/0001_initial.py` / `migrations/0002_runtimepluginrecord.py` | `RuntimePluginState`（`package_id` 唯一、`enabled`、`generation`）、单例 `RuntimePluginControl`（`pk=1`、`generation`、`leader_id`、`lease_expires_at`、`state_imported`）与 `RuntimePluginRecord`（`package_id`/`collection`/`record_key`/`data` JSONField，表 `devtools_runtime_plugin_record`，唯一约束 `uniq_devtools_runtime_plugin_record`） |
| 控制面服务 | `services/plugin_runtime_control.py` | `resolve_state_backend`（`file`/`db`/`auto`）、`db_*_state`（行锁 + 差异写 + 递增代次）、`db_generation`、`db_enabled_map`（单次批量查询）、`import_file_state`/`ensure_file_state_imported`（存量文件→DB 导入 + `state_imported`）、`control_plane_lock`（租约单写者锁 + 后台续租线程 `xadmin-plugin-runtime-lease-renewer`，忙 `XADM-PKG-409`） |
| 存储后端服务 | `services/plugin_runtime_storage.py` | `DjangoPluginStorageBackend`（ORM 实现 `RuntimePluginRecord`：`update_or_create` / `get_or_create` / 事务 `seed` / 唯一约束冲突回退）与幂等 `register_django_storage_backend()`（`DevtoolsConfig.ready()` 注册，失败只日志） |
| 深度校验与归属 | `services/package_deep_check.py` | `check_package_deep`（501/502/503）与 `find_package_matches`（`package why` 反查） |
| 启动期接入 | `services/plugin_runtime_startup.py` | `XADMIN_PLUGIN_RUNTIME_WATCH` 门控、`process_role()`（仅 web 启动）、单例宿主（`auto`）、atexit 清理 |
| 持久化审计 / 信任库 | `services/plugin_audit.py` / `services/trust_store.py` | 审计 `OperationLog`（`module="plugin:lifecycle"`，异常只告警）；`package_signature_policy`（生产语义默认 `signed-only`，含 `policy_source`）、`trusted_keys`（`extensions/trusted_keys/*.pub`）、`verify_archive_with_trust`/`verify_signature` |
| CLI / 脚手架 | `services/xadmin_cli/{dev,runtime,runtime_cli,package}.py` / `devtools/management/commands/xadmin.py` / `packages/xadmin-cli/xadmin_cli/entrypoint.py` / `services/plugins/{templates_runtime,package_scaffold}.py` | `xadmin dev`（含 `dev init`）/ `xadmin runtime ...`（状态后端 auto）/ `package validate --deep`、`check`、`why` 等；统一分发；`xadmin-cli` 唯一声明 console script；插件模板 |
| 前端 | `client/runtime.ts` / `runtimeReload.ts` / `runtimeAbort.ts` / `runtimeCancellation.ts` / `runtimeLoader.ts` | runtime 扩展加载 / 卸载 / 查询；`reloadRuntimeExtension` 热重载（失败保留旧版本）；AbortController 链接信号、取消竞速、代次与同 id 串行（`XADM-EXT-009`）；单阶段超时、校验和；词条默认 5000ms |
| 前端 | `client/extensionPoints.ts` / `extensionRegistry.ts` / `runtimeVersion.ts` | 动态扩展点定义 / 注册 / 贡献查询 / 隔离调用 / 版本适配；`pages` 查询 `getRegisteredPage`；宿主版本解析（`__XADMIN_HOST_VERSION__` > `VITE_APP_VERSION` > `"0.0.0"`） |
| 前端构建 | `xadmin-client/scripts/build-runtime-extension.mjs` / `build-sdk-bundle.mjs` / `build-sdk-types.mjs` / `verify-sdk-package.mjs` | runtime 扩展产物构建（`entry.js`/`style.css`/`locales` + 清单 SHA-256 + 可选 Ed25519 签名）；`@xadmin/sdk` 自包含 bundle（`dist-bundle/index.js` + `style.css` + 自包含 `index.d.ts`）；发布包内容校验（`pnpm verify:sdk:package`） |

**依赖方向**：`package`（清单）→ `plugin`（容器/扩展点/权限/沙箱/生命周期）→ `devtools`（CLI / 托管）。
`common` 内核不 import 业务 app；插件只依赖 `xadmin.sdk` / `common.plugin_sdk` 稳定面。

### 2.2 样例与守护测试

- 运行时示例：`examples/plugins/xadmin-runtime-plugin/README.md`（服务注册、`core.search.provider` 贡献、`core.plugin.lifecycle` 订阅与热重载演示）。
- 功能示例：`examples/plugins/xadmin-demo-plugin/README.md`（CRUD / 种子 / 前端页 / 模块声明）。
- 测试：`tests/unit/common/plugin`（内核各层）、`tests/unit/devtools/test_xadmin_dev_cli.py`、`test_xadmin_runtime_cli.py`、`test_plugin_runtime_host.py`、`test_runtime_plugin_example.py`。

## 三、关键流程（摘要）

> 生命周期各阶段、沙箱与持久 worker、运行时托管与 watcher 的完整细节见
> [plugin-runtime-lifecycle.md](plugin-runtime-lifecycle.md)。

### 3.1 生命周期：发现 → 装载 → 启用 → 禁用 → 热更新/回滚 → 卸载

状态机 `discovered → loaded → enabled → disabled`（失败可入 `failed`），非法迁移抛 `InvalidPluginTransitionError`；
每插件独立 `RLock` 串行同插件操作、全局短锁只保护记录 / 状态提交 / 审计回调（不持锁跑回调）。
各阶段要点：`load` 导入（或 AST 预检）入口并执行 `on_load`、固化全文件快照；`enable` 依次 `register(ctx)`、`on_enable(ctx)`；
`disable` 执行 `on_disable` + `context.cleanup()` 逆序撤销；`unload` 卸载模块并清理快照临时目录（不清插件 JSON 存储）；
`reload` / `update` 先暂存再切换，失败物化旧快照回滚。每次转换广播 `core.lifecycle.hook` / `handle_hook` /
`core.plugin.lifecycle`（全部故障隔离）。入口 `plugin.py` 查找序与私有命名空间隔离导入见
[plugin-runtime-lifecycle.md §一](plugin-runtime-lifecycle.md#一生命周期发现--装载--启用--禁用--热更新回滚--卸载)。

### 3.2 扩展点调用与异常隔离

- **先定义后使用**：`register` / `call` 要求点已定义，否则 `unknown_point`。
- **排序**：贡献按 `priority` 降序，同级按登记顺序。
- **版本兼容**：贡献与扩展点主版本一致直接生效；否则查找 `(point_id, 贡献主版本)` 适配器 `register_adapter(point_id, from_major, adapter)`，登记时包装为 `adapter(provider, *args, **kwargs)`；无适配器抛 `version_incompatible`。
- **别名**：`define_alias(alias_id, point_id)` 让旧点 id 指向新点（解析链检测环 `alias_cycle`）。
- **异常策略**：`error_policy` 取 `isolate`（默认）/ `collect` / `fail`；`call()` 默认隔离并收集异常进 `failures`；`fail_fast=True` 或 `fail` 时首个异常即停、剩余计入 `skipped`；`call_or_raise` 首个失败抛 `ExtensionPointError(code="provider_failed")`。
- **调用形态**：`call`（聚合报告）、`call_first`（首个非 `None` 结果，失败跳过）、`chain`（值依次转换，出错保留上一值并继续，返回 `(值, 报告)`）、`call_contribution`（按贡献定向调用，未登记返回 `None`，异常不吞由调用方隔离）；均支持 `context` / `executor`。
- **上下文透传**：仅当提供方签名声明 `context` 参数或 `**kwargs` 时透传 `context`。
- **沙箱执行器**：`executor` 可注入沙箱执行函数，异常/超时转为 `ExtensionFailure`；`PluginContext.execute` 让回调统一走沙箱与权限作用域。
- **成熟度（9 个标准点全部 `stable`）**：`ExtensionPointSpec.stability` 取 `stable` / `experimental` / `internal`（默认 `experimental`，非法 `invalid_stability`）；`STABLE_EXTENSION_POINTS` 现为全部 9 个标准点——`core.lifecycle.hook`、`core.search.provider`、`core.menu.provider`、`core.approval.biz_renderer`、`core.http.interceptor`（`server/middleware.py::RuntimePluginHttpInterceptorMiddleware`）、`core.auth.policy`（`common/core/permission.py::IsAuthenticated._check_auth_policy`）、`core.data.export_formatter`（同步 / 异步导出与任务产物后缀 / MIME）、`core.ai.action`（`ai_registry.action_specs` 实时叠加）、`core.notification.channel`（`ChannelSpec` 合并 + `PluginBackend` 动态解析），宿主真实消费点均已接线并带守护测试；各点契约见 [plugin-api-reference.md §三](plugin-api-reference.md)。
- **runtime 路由 / 菜单（双轨统一部分进展）**：`common.core.plugin.routes` 提供进程级线程安全 `RuntimeRouteRegistry`（`re.match` 语义、按注册顺序首个匹配、同 `(pattern, methods)` 冲突抛 `RuntimeRouteError`、`replace=True` 替换）；`RuntimePluginRouteMiddleware` 挂在 `ApiLoggingMiddleware` 之后、`EndMiddleware` 之前（外层仍有 `AuthenticationMiddleware` / `RuntimePluginHttpInterceptorMiddleware` / 会话 / 消息 / CSP / API 日志，sync / async 双模、无路由零开销旁路；命中响应经过外层响应阶段中间件、不吞异常）；`RuntimePluginHttpInterceptorMiddleware` 位于 `AuthenticationMiddleware` 之后、`RuntimePluginRouteMiddleware` 之前，request / response 两阶段拦截（见 §四）。菜单通过 `core.menu.provider` 贡献，路由缓存键含扩展点注册表修订号（贡献变更即换键）。仅 `inprocess` 可用；runtime 插件模型 / 迁移 / 种子仍走 installed 形态（无迁移持久化用 `context.storage`）。
- **统一门面**：`ExtensionHub` / `get_extension_hub()` 统一 `call` / `call_first` / `chain` / `call_contribution` / `register` / `unregister` / `provide_capability` / `get_capability` / `describe`，可选 `sandbox_manager` 默认执行器；经 `xadmin.sdk` 导出。

### 3.3 沙箱执行与降级语义

`InProcessSandbox`（有界 daemon 线程池，超时不能强杀线程）与 `SubprocessSandbox`（一次性子进程 JSON 协议，超时 `kill` 回收，可选 POSIX `RLIMIT_AS` / `RLIMIT_CPU`）；熔断器按 key 分键（`closed` / `open` / `half_open`）；降级语义统一为 `ok` / `degraded` / `timed_out` / `circuit_open` / `busy` / `fallback`；`sandbox.mode="subprocess"` 插件走**持久 worker**（同启用周期复用模块状态、超时进程组 SIGKILL、声明式 Host 代理）。完整表格、持久 worker 状态机与协议见
[plugin-runtime-lifecycle.md §二](plugin-runtime-lifecycle.md#二沙箱执行与降级语义)。

### 3.4 权限策略与拒绝路径

1. **权限名**：小写点分至少两段（如 `service.register`），支持 `*` 与 `prefix.*`。
2. **上下文**（`PluginSecurityContext`，frozen）：`package_id`、生效权限集、`trust_level`（默认 `unverified`）、`mode`、元数据；存于 `contextvars.ContextVar`（可嵌套），`current_security_context()` 返回 `None` 表示宿主上下文。
3. **策略**（`PermissionPolicy`；**清单 `kind` 不参与授权**，仅作 `claimed_kind` 留痕）：宿主 `TrustResolver` 判 `builtin` 或 `allow_all=True` → `*`；`verified` / `unverified` 仅清单 `permissions` + 宿主 `trusted_permissions`；`dev_mode` 只写入元数据、不自动提权；非法权限名只告警不授予（fail-safe）；`default_trust_resolver()` 扫描 `PROJECT_DIR` 官方清单并以 `XADMIN_OFFICIAL_PACKAGES` 追加；元数据留 `kind` / `claimed_kind` / `trust_level`。
4. **校验入口**：`require_permission(permission)`——宿主上下文直接放行；插件不足时先通知越权审计回调（`register_permission_audit_hook`）并写告警，再抛 `PluginPermissionError`（`XADM-PKG-410`）；`permission_guard` 是其 `with` 形态。
5. **拒绝路径**：`PluginContext` 受控注册面进入 `security_scope(self.security_context)` 后校验权限；非受控调用（`resolve_service` / `scope` / `execute` 内用户函数）不额外提权。
6. **`core.auth.policy` 接入**：`IsAuthenticated.has_permission` 在 PAT scope 校验后、超管 / 白名单出口前调用 `_check_auth_policy`，任一贡献返回 `False` 或字符串 `"deny"`（大小写不敏感）即 `PermissionDenied`（**超管同样生效**）；无贡献零额外行为；贡献异常由扩展点隔离。

### 3.5 运行时托管与 watcher

根目录 = 显式 `root` > `XADMIN_PLUGIN_RUNTIME_DIR` > `<PROJECT_DIR>/plugins_runtime`；状态后端 `file` / `db` / `auto`（DB 控制面提供期望状态、全局代次、文件→DB 自动导入、单写者租约锁 `control_plane_lock` 与后台续租）；`discover()` / `sync()` / 启停 / 归档安装（`verify_archive_with_trust`，策略默认生产语义 `signed-only`）/ 回滚（`.history` 最近 2 份）/ 文件轮询（默认 1 秒 + ±10% 抖动）/ `process_role()` 仅 `web` 启动 watcher / 持久化审计 `OperationLog(module="plugin:lifecycle")`；runtime 扩展另经 `xadmin extension pack|publish` 与 `/api/xadmin/extensions-admin`（`list|install|remove:ExtensionAdmin`）上传 / 校验 / 托管。完整流程、锁语义与边界见
[plugin-runtime-lifecycle.md §三](plugin-runtime-lifecycle.md#三运行时托管与-watcher)。

## 四、安全边界与已知限制

> 边界、验证结论与遗留待办见 [plugin-limitations-and-roadmap.md](../guide/plugin-limitations-and-roadmap.md) 与
> [plugin-verification-and-roadmap.md](../guide/plugin-verification-and-roadmap.md)。

| 边界 / 限制 | 说明 |
| --- | --- |
| 进程内超时不能强杀线程 | 有界 daemon 线程池按 `maxConcurrency` 懒扩容；超时立即返回但无法终止线程，并发名额在任务真正结束时归还 |
| 子进程硬超时与平台限制 | 一次性 `SubprocessSandbox` 超时 `kill` 回收；持久 worker 超时 POSIX 按进程组 `SIGKILL`，非 POSIX 仅 `proc.kill()`；资源限制 best-effort（POSIX `RLIMIT_AS` / `RLIMIT_CPU`，0 不设） |
| 快照与临时目录 | 快照含插件根常规文件（`.py` 文本 + 资源 bytes；上限 2 MB / 1000 个 / 总 16 MB；跳过隐藏 / 缓存 / 符号链接）；物化到独立临时目录（不写源码目录），成功切换 / 卸载清理 |
| 子进程模式下的回调 | `sandbox.mode="subprocess"` 不在进程内导入 `plugin.py`；`on_*` / `handle_hook` 经持久 worker（同周期复用，`disable`/`unload` 关闭，再次 `enable` 新 `generation`/`pid`），超时强杀、POSIX 资源限制生效；`register(ctx)` 不调用、无 `PluginContext`，`on_load`/`on_enable` 可返回 `extensions`/`capabilities`/`events` 声明代理（JSON 可序列化、`context` 丢弃，事件 handler 收 `{name,payload,version,source}` 字典）；worker 内可 `import xadmin_host` 经 `host_call` 运行期调用 `emit_event` / `register_extension` / `provide_capability` / `register_menu` / `register_route` / `get_config`（按清单权限校验、`cleanup()` 自动撤销、同 worker 重入保护、禁止 `import common.*`；`register_route` 为 worker 顶层函数代理，失败 502 JSON）；服务面需 `inprocess` |
| 信任模型与隐式权限 | 清单 `kind="official"` 不参与授权；`TrustResolver` 判 `builtin` 才授予 `*`（扫描 `PROJECT_DIR` 官方清单 + `XADMIN_OFFICIAL_PACKAGES`）；`verified` / `unverified` 仅清单 `permissions` + 宿主 `trusted_permissions`；元数据留 `kind` / `claimed_kind` / `trust_level` |
| 权限拒绝 | fail-closed：`XADM-PKG-410`；宿主上下文放行；`dev_mode` 不自动提权 |
| 清单校验 | 登记 / 加载 / 热更新 / 归档安装前均校验清单（含 `permissions` / `sandbox`），未知字段拒收（`XADM-PKG-102`） |
| 归档与签名 | `.xadminpkg` 安装前校验条目路径安全、sbom / 校验和、清单兼容与 Ed25519 签名（优先 `--key`，否则可信公钥目录）；策略优先级：环境变量 `XADMIN_PACKAGE_SIGNATURE_POLICY` → Django settings 同名项 → pytest 测试环境 `allow-unsigned` → Django `DEBUG` / `DEBUG_DEV` 为真 `allow-unsigned` → 生产语义与独立脚本默认 `signed-only`；`signed-only` 拒绝未签名 `XADM-PKG-403`；临时目录解包后原子替换；`policy_source()` 可查来源（不暴露密钥） |
| 启动期热加载默认开启 | watcher 为 daemon 线程（1s 轮询 + ±10% 抖动），仅 `web` 角色启动（`XADMIN_PROCESS_ROLE`），`atexit` 停止；`XADMIN_PLUGIN_RUNTIME_WATCH=0` 关闭，pytest 与管理命令跳过 |
| 状态容错与并发 | 文件状态损坏 / 缺失回退空；写入失败返回 `XADM-PKG-409` 并回滚；未知 id 保留；读改写经 `.runtime-state.lock` 串行合并，无 `fcntl` 降级无锁。DB 控制面可选（`XADMIN_PLUGIN_RUNTIME_STATE_BACKEND`）：`auto` 可用选 DB 否则文件；行锁写状态 + 全局代次 + 租约单写者锁（默认 300s，后台续租线程 `xadmin-plugin-runtime-lease-renewer`；退出 / 强杀后到期失效、续租异常只告警）；首次启用自动导入存量状态文件（`state_imported`，DB 已有行且非 `force` 不覆盖）；批量状态查询 `db_enabled_map()` |
| runtime 路由 / 拦截 / 菜单边界 | 仅 `inprocess` 插件可注册路由 / 菜单（`subprocess` 走声明式代理）；`RuntimePluginHttpInterceptorMiddleware` 无贡献零开销旁路，request 阶段首个 `HttpResponse` 短路、response 阶段可原地改或替换 `HttpResponse`、异常隔离、sync/async 双模；`RuntimePluginRouteMiddleware` 位于 `ApiLoggingMiddleware` 之后、`EndMiddleware` 之前，命中响应经过外层 CSP / X-Frame-Options / API 日志等响应阶段；不经 URL 解析与 view 中间件，CSRF `process_view` 不作用于 runtime 路由；`/api/system/routes` 缓存键含扩展点注册表修订号，菜单贡献注册 / 卸载即换键；路由表进程内单例、多 worker 各自注册；runtime 插件仍不支持模型 / 迁移 / 种子 |
| runtime JSON 存储与种子 | `context.storage` 按 `package_id` 隔离并深拷贝；读 `data.read` / 写 `data.write`（缺权限 `XADM-PKG-410`）；`collection ≤ 128`、`key ≤ 255`、`data` 必须可 JSON 序列化 dict；`seed` 幂等（`overwrite=False` 仅新增，`overwrite=True` 覆盖计写入数）；`context.cleanup()` / 卸载不清数据，需显式 `clear`；默认内存后端（进程重启丢失），Django ORM 后端落 `devtools_runtime_plugin_record`；清单可选 `runtime` 段声明 `capabilities`（`routes`/`menus`/`storage`/`extensions`/`capabilities`/`events`/`i18n`/`hooks`/`frontend`）与 `requiresRestart`，声明 `models`/`migrations` 报 `XADM-PKG-102`；宿主载荷输出 `runtime_capabilities` / `requires_restart`（显式或 `backend.apps` 非空）；Django 模型 / 迁移仍走 installed 形态 |
| 后端插件 i18n 边界 | 仅包根 `locales/<lang>.json`（不支持 YAML / `.po`），与宿主 gettext 独立；非法 JSON / 非对象 / 读取失败告警跳过，非 `str/int/float/bool` 叶子跳过告警；导入期不读 Django settings；无 root 的 `translate` 返回 `default` / `key` |
| 持久化审计 | 生命周期转换与 enable / disable / reload、install / upgrade 写 `OperationLog`（`module="plugin:lifecycle"`），失败只告警不阻断 |
| 前端 runtime 扩展 | 清单严格白名单、安全相对路径、同源 URL、SHA-256 校验和；热重载失败保留旧版本；同 id 串行；取消返回 `XADM-EXT-009` 且无副作用；`VITE_RUNTIME_EXTENSIONS` 默认开启，`hostVersion` 取 `__XADMIN_HOST_VERSION__`；`pages` 在静态路由未命中时由动态宿主组件响应式渲染（热重载自动切新页面、卸载回退兜底、异步 loader 代次守卫防迟到覆盖）；产物可经 `xadmin extension verify/install/remove` 离线校验与托管 |
| 第三方深度校验 | `package validate <path> --deep`（`501` 导入边界 / `502` 种子权限点 / `503` 前端贡献词条）：仅模块级 import 受约束（函数 / 类内延迟导入豁免）；注册表模式不深度校验；前端按包内文件校验，跨仓不定位 |
| 通知渠道扩展边界 | `core.notification.channel` 贡献不扩 `BACKEND` 枚举（序列化契约），经 `PluginBackend(str)` + `resolve_backend(code)` 动态解析走通渲染 / 订阅渠道清单 / 投递；运行期 `register_channel` / `register_channel_spec` 亦支持符合 `^[a-z][a-z0-9_]*$` 的非枚举自定义 code，并可用 `register_channel(spec, provider=...)` / `register_channel_provider` 挂运行期 provider（扩展点贡献优先 → 运行期 provider → 告警跳过；进程级内存态）；报表投递渠道经 `report_notify_channel_codes()` 动态叠加 `user_selectable=True` 的插件 / 运行期渠道（无扩展渠道时等于 `REPORT_NOTIFY_CHANNELS`），`report_im_channel_codes()` 同步扩展 IM 子集，`report_notify_channel_labels()` 经 `/reports/choices` 的 `choices_dict.notify_channel_labels` 下发渠道展示名（前端表单 / 投递计划消费，内置文案仍走 i18n）；`register_backend_msg` 接受内置枚举与合法渠道 code；订阅渠道选项来自 `/backends` 接口，出站配置页仍只覆盖内置渠道 |
| 自定义导出格式边界 | 仅 `type` 非 `xlsx` / `csv` 时匹配扩展点贡献（格式名 `^[a-z0-9][a-z0-9_-]{0,31}$`）；provider 异常返回 HTTP 400 JSON（`code=1001`，不暴露异常原文），不回落内置格式；xlsx/csv 链路与 OpenAPI `enum:["xlsx","csv"]` 保持不变；异步导出兼容非流式 `HttpResponse` |

## 五、兼容性与版本策略

1. **SDK 稳定面只增不删**：新增能力先进入 `common.plugin_sdk`，`xadmin.sdk` 同步收录；废弃保留至少两个小版本过渡期。`PLUGIN_SDK_VERSION`（当前 `1`）仅在破坏性变更时递增。
2. **扩展点版本兼容**：扩展点与贡献均带版本（默认 `1`，格式 `^\d+(?:\.\d+)*$`），主版本一致即兼容；不一致须登记 `register_adapter` 适配器，否则登记被拒；`define_alias` 支持旧点 id 迁移；`define(..., replace=True)` 重定义点按新版本重新绑定既有贡献。
3. **清单向后兼容**：schemaVersion 2 不变；`permissions`（非空输出）与 `sandbox`（非默认稀疏输出）为可选扩展，既有清单往返结果不变；未知字段仍拒收。
4. **生命周期与状态兼容**：`PluginStatus.to_dict()` 输出稳定字段（`package_id/version/state/path/module_name/module_path/loaded_at/last_error/restart_count/mode/permissions/sandbox/metadata/callbacks/worker`），新增字段只增不删；`SubprocessSandbox.execute` / `SandboxManager.execute_subprocess` 仅追加可选关键字参数（`module_file`/`module_source`/`module_root`/`adapt_arity`）。
5. **前端协议**：runtime 扩展错误码 `XADM-EXT-001~009` 与清单 `schemaVersion: 1` 协议不变（`009` 为卸载 / 重置 / 外部 `options.signal` 取消）；动态扩展点主版本兼容规则与后端一致（`apiVersion ?? version`，缺省 `1`）。
6. **独立分发包位置**：后端 `xadmin-cli`（`packages/xadmin-cli`，唯一声明 `xadmin` console script）、`xadmin-common`、官方 app 均为 uv 工作区成员；前端 `@xadmin/sdk` 在 `xadmin-client/packages/xadmin-sdk/`（`pnpm build:sdk` / `check:sdk` / `build:sdk:bundle` / `verify:sdk:package`；`dist-bundle/index.d.ts` 已自包含）。

## 六、参考

- 决策记录：[ADR-109 生产级插件运行时框架](../adr/ADR-109-plugin-runtime-framework.md)
- 三步接入指南：[plugin-quickstart.md](../guide/plugin-quickstart.md)
- 完整 API 参考：[plugin-api-reference.md](../guide/plugin-api-reference.md)
- 生命周期与托管细节：[plugin-runtime-lifecycle.md](plugin-runtime-lifecycle.md)
- 二开插件机制（契约 / 模块 / 种子 / 发行预设）：[plugin-development.md](../guide/plugin-development.md)
- 15 分钟插件全流程：[plugin-15min.md](../guide/plugin-15min.md)
- 内核包布局与宿主接线：[kernel-package.md](kernel-package.md)
- 可运行示例：`examples/plugins/xadmin-runtime-plugin/README.md`、`examples/plugins/xadmin-demo-plugin/README.md`
