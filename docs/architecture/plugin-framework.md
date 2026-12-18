# 插件运行时框架架构（DI / 扩展点 / 沙箱 / 权限 / 生命周期）

> 本文描述 xadmin 插件**运行时框架**的分层设计、扩展点体系、权限与兼容策略。
> 决策：[ADR-109](../adr/ADR-109-plugin-runtime-framework.md)；上手：[plugin-quickstart.md](../guide/plugin-quickstart.md)；
> API：[plugin-api-reference.md](../guide/plugin-api-reference.md)；流程：[plugin-runtime-lifecycle.md](plugin-runtime-lifecycle.md)；
> 安全：[plugin-security-and-trust.md](plugin-security-and-trust.md)；分发：[plugin-distribution-and-ops.md](../guide/plugin-distribution-and-ops.md)；
> 包/契约/模块声明：[plugin-development.md](../guide/plugin-development.md)。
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
| Domain Events（`common.core.events`） | 进程内领域事件广播 + 出箱 sink | 生命周期转换广播 `core.plugin.lifecycle`；`on_event` 订阅自动撤销；outbox sink 在 `emit_event` 本地分发前调用（见 §3.6） |
| 模块裁剪（`ModuleSpec`） | 停用模块时六层裁剪 | 仍由 `modules.py` 声明；运行时 enable/disable 与模块裁剪正交 |
| 插件 JSON 存储（`context.storage`） | runtime 无迁移持久化 + 声明式种子 | 与 Django 模型 / 迁移并行；按 `package_id` 隔离，默认内存后端、宿主可切 ORM 后端 |

### 1.2 设计约束

- 内核实现集中在 `packages/xadmin-common/common/core/plugin/`，不新增平行注册表；宿主接入（CLI / 托管 / 观测）只消费管理器与稳定 SDK，不直接访问内部辅助模块。
- 插件作者只依赖 `xadmin.sdk`（`common.plugin_sdk` 门面）与 `@xadmin-io/sdk`（前端），不依赖内核内部实现路径。
- 内核与管理器不访问数据库；托管宿主默认文件状态，DB 控制面为可选后端（不可用回落文件）；`xadmin dev` 不访问数据库、可脱离迁移与种子运行。
- 模块拆分遵守行数门禁（单文件 ≤ 500 行、单函数有效代码 ≤ 100 行）。

## 二、分层架构总览

```text
┌────────────────────────────────────────────────────────────────────────────┐
│ 宿主接入层（devtools / xadmin-client）                                      │
│  CLI：xadmin dev / xadmin runtime / xadmin package *                       │
│  托管：RuntimePluginHost（发现·同步·启停·归档安装·文件轮询）+ 启动期 watcher │
│  前端：@xadmin-io/sdk（runtime 扩展加载/热重载、动态扩展点）                    │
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
| 扩展点 | `extension_points.py` / `hub.py` / `extension_point_models.py` | 定义 / 贡献 / 别名 / 适配器 / `remove_point` / 报告 / 隔离；`stability`；`ExtensionHub` 统一调用 / 注册 / 能力查询 / `describe`，默认懒绑定 `get_sandbox_manager()` 作统一执行器，`XADMIN_DISABLED_EXTENSION_POINTS` 应急旁路 |
| 标准扩展点 | `standard_points.py` | 9 个标准点声明 / 幂等登记 / 成熟度（**9 个全部 `stable`**）/`STABLE_EXTENSION_POINTS`/摘要 |
| runtime 路由 | `routes.py` | 宿主保留前缀 `^/api/xadmin-ext/<package_id>/`（`PluginContext`/`xadmin_host` 强制并附加 `requires_auth=True`）；`RuntimeRouteRegistry`（`register(..., enforce_prefix=False)`/`match`/`unregister`/`discard`/`describe`/`has_routes`/`clear`）、`RuntimeRouteError`/`RouteRecord`/`RouteMatch`、`get_runtime_route_registry`/`reset_runtime_routes`；菜单节点规整与上下文注册实现 |
| 包级 i18n | `package/i18n.py` | `locales/<lang>.json` 加载 / 展平 / 语言回退、`PackageTranslator`（延迟加载 + `RLock` + `reload`/`translate`/`has_key`/`catalog`）、`available_languages`/`load_package_locales`/`translate_package_message` |
| 插件 JSON 存储 | `storage.py` | `StorageBackend` ABC、`InMemoryStorageBackend`、`PluginStorage`（`get`/`list`/`set`/`delete`/`clear`/`seed`）、`StorageContextMixin`（`context.storage`）、`get_storage_backend`/`register_storage_backend`/`reset_storage_backend` |
| 沙箱 | `sandbox_core.py` / `sandbox_inprocess.py` / `sandbox_subprocess.py` / `sandbox_worker.py` / `sandbox.py` | 策略 / 结果 / 熔断 / 统计；有界 daemon 线程池；一次性子进程 JSON 协议与源码加载；`SandboxManager`（按 `plugin_id` 隔离熔断 / 统计）+ 单例 |
| 权限与信任 | `permissions.py` / `package/trust.py` | 15 个权限常量、风险分级 `PERMISSION_RISKS`/`HIGH_RISK_PERMISSIONS`/`is_high_risk_permission`、安全上下文、`PermissionPolicy`（`grant_resolver`/`enforce_grants`/`enforce_trust`、`execution_denial`）、默认授权解析器、通配、审计回调、`XADM-PKG-410`；`TrustLevel`/`TrustResolver`/`default_trust_resolver`/`resolve_trust_level`（官方清单扫描 + `XADMIN_OFFICIAL_PACKAGES`） |
| 扩展点安全 | `point_security.py` | 敏感扩展点宿主 opt-in：`SENSITIVE_EXTENSION_POINTS_ENV="XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS"`（环境变量或同名 settings，逗号/空白或 list/tuple/set，懒读取）、`enabled_sensitive_points`、`is_host_opt_in_point`、`ensure_point_registration_allowed`；`core.auth.policy`/`core.http.interceptor` 声明 `host_opt_in=True`，未开启时注册抛 `XADM-PKG-410` 且无副作用 |
| 严格模式策略 | `services/plugin_trust_policy.py` | `DynamicTrustResolver`（官方条目 + `PackageInstallation.trust_level="verified"` 实时读取）、`runtime_strict_security_enabled()`（`XADMIN_PLUGIN_STRICT_SECURITY` 优先，pytest / 调试模式关闭，其余保守开启）、`build_runtime_permission_policy()`（动态信任 + DB 授权解析 + 严格开关）；`default_runtime_manager` 缓存复用 |
| 生命周期并发锁 | `lifecycle_locks.py` | `PluginLockMixin`：全局短锁 + per-plugin `RLock`，同插件串行、不同插件不阻塞 |
| 依赖求解 | `dependencies.py` | `requires` 拓扑排序（Kahn + 最小堆）、缺失 / 环 / 兼容问题 |
| 插件上下文 | `context.py` | 本地容器 + 权限作用域 + 受控注册面（含 `register_route`/`register_menu`/`register_menu_provider`/`translate`/`storage`）+ 撤销回调 + 沙箱执行 |
| 生命周期 | `lifecycle_errors.py` / `lifecycle_models.py` / `lifecycle_loader.py` / `lifecycle_runtime.py` / `lifecycle.py` | 状态 / 迁移 / 异常；`PluginDescriptor`/`PluginStatus`/`PluginRecord`；`plugin.py` 查找与私有模块清理；`PluginRuntimeManager`（注册 / 加载 / 启停 / 卸载 / reload / update / `activate`/`deactivate` 旁路回调 / 查询与健康）；`load` 执行 `policy.execution_denial`；默认单例 |
| 隔离导入 | `lifecycle_imports.py` | 私有命名空间 `compile + exec`、自定义 `__import__`、不改全局 `sys.path`/`meta_path`、同名隔离、无 `.pyc` |
| 热更新与快照 | `lifecycle_hotswap.py` / `lifecycle_snapshot.py` / `lifecycle_snapshot_store.py` | `reload`/`update` 先暂存后切换、失败用全文件快照物化回滚（含子进程 worker）；快照采集插件根常规文件并物化到独立临时目录 |
| 子进程 worker | `lifecycle_subprocess.py` / `lifecycle_worker.py` / `lifecycle_worker_server.py` / `lifecycle_worker_env.py` / `lifecycle_callbacks.py` | AST 预检、声明式代理；JSON lines RPC、同周期复用、超时进程组 SIGKILL、pid/generation/restarts；rlimit、stdout 重定向 stderr；`lifecycle_worker_env.py`：最小环境白名单、隔离数据目录、默认 `auto` bwrap 最小只读绑定（`XADMIN_PLUGIN_WORKER_WRAPPER` 优先） |
| 查询 / 观测 | `lifecycle_queries.py` / `lifecycle_events.py` / `lifecycle_observability.py` | 只读查询与审计回调；扩展点钩子 / `handle_hook` / 事件广播；描述与健康快照 |
| SDK 稳定面 | `common/plugin_sdk.py` / `xadmin/sdk/__init__.py` | 全部二开稳定导出（只增不删，惰性解析业务域符号）；`xadmin.sdk` 门面（对象恒等、按需解析） |
| 清单安全扩展 | `package/security.py` | `permissions`/`sandbox` 解析与校验 |
| 运行时托管 | `services/plugin_runtime_host.py` 等 `services/plugin_runtime_*.py` | `RuntimePluginHost`：默认 `build_runtime_permission_policy()`；发现 / 同步 / 启停持久化 / 归档安装 / 轮询；`sync()` 先拉取缺失或版本不一致制品、复核本地完整性，再执行 `on_activate`（`claim_activation` 单写）与停用 `on_deactivate`；`remove_archive` 卸载清理；状态 / 健康快照；`.xadminpkg` 校验 / 解包 / 原子替换；详见 [plugin-runtime-lifecycle.md §三](plugin-runtime-lifecycle.md#三运行时托管与-watcher) |
| 控制面模型 | `devtools/models.py` + `migrations/0001`~`0005` | `RuntimePluginState`（含 `activated_generation` 默认 `-1`）、`RuntimePluginControl`、`RuntimePluginRecord`；`PackageInstallation`（版本 / 来源 / `trust_level` / `signature_algorithm` / `artifact_sha256` / `enabled` / `generation` / `requires_restart` / `last_error`）、`PackagePermissionGrant`（`package_id`+`permission` 唯一）、`PackageLifecycleEvent`；`PackageArtifact`（`content` 二进制）；`DomainEventOutbox`（`event_id` 唯一，`dead` 即 DLQ） |
| 制品库与事件出箱 | `services/plugin_artifact_store.py` / `services/event_outbox.py` / `devtools/management/commands/xadmin_outbox.py` | 制品存取 / 清理 / 上限（`XADMIN_PLUGIN_ARTIFACT_MAX_BYTES` 默认 8 MiB，目录回退 `XADMIN_PLUGIN_ARTIFACT_DIR`）；出箱：`enqueue_domain_event`（事务内 `on_commit`）、`dispatch_outbox`、`replay_dead_letter`、`maybe_dispatch_outbox`、`outbox_enqueue_failure_stats`；CLI `xadmin_outbox list\|dispatch\|dead-letters\|replay` |
| 控制面服务 | `services/plugin_runtime_control.py` / `plugin_control_plane.py` / `services/xadmin_cli/package_grants.py` | 状态后端 / 代次 / 批量查询 / 文件→DB 导入 / `control_plane_lock`；安装记录（验签通过写 `verified` + `ed25519`，否则 `unverified`）、授权账本 `grant_permissions`/`revoke_permissions`/`list_grants`/`package_granted_permissions`（变更 bump 代次）、事件 `record_lifecycle_event`（带 generation）、激活单写 `claim_activation`/`reset_activation`；CLI `xadmin package grant\|revoke\|grants`（拒 `*`；未托管 `XADM-PKG-301`） |
| 存储后端服务 | `services/plugin_runtime_storage.py` | `DjangoPluginStorageBackend`（ORM 实现 `RuntimePluginRecord`：`update_or_create` / `get_or_create` / 事务 `seed` / 唯一约束冲突回退）与幂等 `register_django_storage_backend()`（`DevtoolsConfig.ready()` 注册，严格模式失败 fail-fast（非严格仅告警）） |
| 深度校验与归属 | `services/package_deep_check.py` / `package_locale_check.py` | `check_package_deep(..., strict=False)`（501/502/503；`strict=True` 含延迟导入）；`package_locale_check` 校验后端 `locales/*.json` 对称（503）；`find_package_matches`（`package why` 反查） |
| 启动期接入 | `services/plugin_runtime_startup.py` | `XADMIN_PLUGIN_RUNTIME_WATCH` 门控、`process_role()`（仅 web 启动）、单例宿主（`auto`）、atexit 清理 |
| 持久化审计 / 信任库 | `services/plugin_audit.py` / `services/trust_store.py` | 审计 `OperationLog`（`module="plugin:lifecycle"`，异常只告警）；`package_signature_policy`（生产语义默认 `signed-only`，含 `policy_source`）、`trusted_keys`（`extensions/trusted_keys/*.pub`）、`verify_archive_with_trust`/`verify_signature` |
| CLI / 脚手架 | `services/xadmin_cli/`（`dev`/`runtime`/`runtime_cli`/`runtime_routes`/`package*`/`distro*`）/ `devtools/management/commands/xadmin.py` / `packages/xadmin-cli/xadmin_cli/entrypoint.py` / `services/plugins/{templates_runtime,templates_frontend,package_scaffold}.py` | `xadmin dev` / `runtime` / `package`（`validate --deep` 默认严格、`check`、`why`、`adopt`、`migrate-plugin`、`grant\|revoke\|grants`、`build --frontend-dir`、`verify`）/ `distro`（`export`/`inspect`）；`sbom.json` 含 `files` 与锁文件依赖；`fullstack-runtime` 默认 `subprocess`；详见 [plugin-distribution-and-ops.md](../guide/plugin-distribution-and-ops.md) |
| 前端 | `client/runtime.ts` / `runtimeReload.ts` / `runtimeAbort.ts` / `runtimeCancellation.ts` / `runtimeLoader.ts` | runtime 扩展加载 / 卸载 / 查询；`reloadRuntimeExtension` 热重载（失败保留旧版本）；AbortController 链接信号、取消竞速、代次与同 id 串行（`XADM-EXT-009`）；单阶段超时、校验和；词条默认 5000ms |
| 前端 | `client/extensionPoints.ts` / `extensionRegistry.ts` / `runtimeVersion.ts` | 动态扩展点定义 / 注册 / 贡献查询 / 隔离调用 / 版本适配；`pages` 查询 `getRegisteredPage`；宿主版本解析（`__XADMIN_HOST_VERSION__` > `VITE_APP_VERSION` > `"0.0.0"`） |
| 前端构建 | `xadmin-client/packages/xadmin-cli/` / `xadmin-client/scripts/build-runtime-extension.mjs`（兼容转发）/ `build-sdk-bundle.mjs` / `build-sdk-types.mjs` / `verify-sdk-package.mjs` | 独立 `@xadmin-io/cli`（bin `xadmin-ext`）构建 runtime 扩展（`entry.js`/`style.css`/`locales` + 清单 SHA-256 + 可选 Ed25519 签名，共享运行时 7 项外置，其它裸模块含 `@/`、`@build/` 构建期报错）；`@xadmin-io/sdk` 自包含 bundle（只外置 6 个运行时包，其余 66 个内联）与发布包校验 |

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
各阶段要点：`load` 先执行 `policy.execution_denial`（严格模式拒绝第三方 `inprocess` / 无生效隔离的 `subprocess`，详见下文 4），再导入（或 AST 预检）并执行 `on_load`、固化快照；`enable` 依次 `register(ctx)`、`on_enable(ctx)`；`disable` 执行 `on_disable` + `context.cleanup()`；`unload` 卸载模块并清理快照临时目录（不清 JSON 存储）；`reload` / `update` 先暂存再切换，失败物化旧快照回滚。**激活回调**独立于状态机：`sync()` 对已启用插件执行 `on_activate`（失败隔离不改状态；DB 经 `claim_activation` 同代次单写），停用 / 移除仅实际激活过的进程执行 `on_deactivate` 并 `reset_activation`。每次转换广播 `core.lifecycle.hook` / `handle_hook` / `core.plugin.lifecycle`。入口查找序与隔离导入见 [plugin-runtime-lifecycle.md §一](plugin-runtime-lifecycle.md#一生命周期发现--装载--启用--禁用--热更新回滚--卸载)。

### 3.2 扩展点调用与异常隔离

- **先定义后使用**：`register` / `call` 要求点已定义，否则 `unknown_point`。
- **排序**：贡献按 `priority` 降序，同级按登记顺序。
- **版本兼容**：贡献与扩展点主版本一致直接生效；否则查找 `(point_id, 贡献主版本)` 适配器 `register_adapter(point_id, from_major, adapter)`，登记时包装为 `adapter(provider, *args, **kwargs)`；无适配器抛 `version_incompatible`。
- **别名**：`define_alias(alias_id, point_id)` 让旧点 id 指向新点（解析链检测环 `alias_cycle`）。
- **异常策略**：`error_policy` 取 `isolate`（默认）/ `collect` / `fail`；`call()` 默认隔离并收集异常进 `failures`；`fail_fast=True` 或 `fail` 时首个异常即停、剩余计入 `skipped`；`call_or_raise` 首个失败抛 `ExtensionPointError(code="provider_failed")`。
- **调用形态**：`call`（聚合报告）、`call_first`（首个非 `None` 结果，失败跳过）、`chain`（值依次转换，出错保留上一值并继续，返回 `(值, 报告)`）、`call_contribution`（按贡献定向调用，未登记返回 `None`，异常不吞由调用方隔离）；均支持 `context` / `executor`。
- **上下文透传**：仅当提供方签名声明 `context` 参数或 `**kwargs` 时透传 `context`。
- **沙箱执行器**：`executor` 可注入沙箱执行函数，异常/超时转为 `ExtensionFailure`；`PluginContext.execute` 让回调统一走沙箱与权限作用域。`ExtensionHub` 默认懒获取 `get_sandbox_manager()` 作统一执行器（显式 `sandbox_manager=None` 关闭），按扩展点 `metadata["execution"]` 构造 `SandboxPolicy`（9 个标准点均已声明，缺省 5000ms；`executor: "inline"` 直连），执行键 `extension.<point_id>.<contribution_id>`（贡献级熔断），单次 ≥1000ms 告警慢调用，provider 失败转 `RuntimeError`。
- **应急旁路**：环境变量 / settings 同名项 `XADMIN_DISABLED_EXTENSION_POINTS`（逗号 / 空白分隔）禁用扩展点；`call` 返回空报告、`call_first` 返回 `default`、`chain` 返回 `(initial, 空报告)`、`call_contribution` 返回 `None`；`disabled_extension_points()` 查询集合。
- **成熟度（9 个标准点全部 `stable`）**：`ExtensionPointSpec.stability` 取 `stable` / `experimental` / `internal`（默认 `experimental`，非法 `invalid_stability`）；`STABLE_EXTENSION_POINTS` 现为全部 9 个标准点；各点契约见 [plugin-api-reference.md §三](plugin-api-reference.md)。
- **runtime 路由 / 菜单**：`RuntimeRouteRegistry`（`re.match`、首个匹配、冲突抛 `RuntimeRouteError`、`replace=True`）为进程级单例；`PluginContext.register_route` / `xadmin_host.register_route` 强制 `^/api/xadmin-ext/<package_id>/`；metadata `permission` 与 `public`（须清单 `runtime.publicRoutes`）。`RuntimePluginRouteMiddleware`：public 放行（Cookie 非安全方法先过同源 CSRF）；否则宿主 DRF 认证器（非 Django session）→ 401（`WWW-Authenticate`）→ `enforce_auth_policy`（失败 / 超时 / 熔断 / 并发满 / 显式拒绝 403，含超管）→ `permission`（403，超管放行，通配）；`XADMIN_RUNTIME_ROUTE_AUTH=0` 仅 `DEBUG` / `XADMIN_DEV_MODE`，位于 `ApiLoggingMiddleware` 后、`EndMiddleware` 前；`RuntimePluginHttpInterceptorMiddleware` 在认证后、路由前；普通 handler 不执行视图级 `permission_classes` / throttling。菜单经 `core.menu.provider`；只读路由表 `GET /api/xadmin/plugins/routes` / `xadmin runtime routes`（详见 [plugin-security-and-trust.md](plugin-security-and-trust.md) §五）。仅 `inprocess` 可用；runtime 模型 / 迁移 / 种子走 installed 形态。
- **统一门面**：`ExtensionHub` / `get_extension_hub()` 统一 `call` / `call_first` / `chain` / `call_contribution` / `register` / `unregister` / `provide_capability` / `get_capability` / `describe`；经 `xadmin.sdk` 导出。

### 3.3 沙箱执行与降级语义

`InProcessSandbox`（按调用 key 分桶、超时归还名额的有界 daemon 线程池，线程不可强杀）与 `SubprocessSandbox`（一次性子进程 JSON 协议，超时 `kill`，可选 POSIX `RLIMIT_AS` / `RLIMIT_CPU`）；熔断器按 key 分键（点级 `CircuitBreaker.configure` 生效）；降级语义 `ok` / `degraded` / `timed_out` / `circuit_open` / `busy` / `fallback`；`subprocess` 插件走持久 worker（同周期复用状态、超时进程组 SIGKILL、声明式 Host 代理）；`XADMIN_PLUGIN_WORKER_ISOLATION` 默认 `auto`（有 `bwrap` 启用最小只读隔离，缺则告警回退；`off` 关闭），`XADMIN_PLUGIN_WORKER_WRAPPER` 优先；默认 256 MB / 300 秒、`_HostImportBlocker`；隔离挂载面见 [plugin-security-and-trust.md](plugin-security-and-trust.md) §三。完整表格见 [plugin-runtime-lifecycle.md §二](plugin-runtime-lifecycle.md#二沙箱执行与降级语义)。
[plugin-runtime-lifecycle.md §二](plugin-runtime-lifecycle.md#二沙箱执行与降级语义)。

### 3.4 权限策略与拒绝路径

1. **权限名**：小写点分至少两段（如 `service.register`），支持 `*` 与 `prefix.*`。
2. **上下文**（`PluginSecurityContext`，frozen）：`package_id`、生效权限集、`trust_level`（默认 `unverified`）、`mode`、元数据；存于 `contextvars.ContextVar`（可嵌套），`current_security_context()` 返回 `None` 表示宿主上下文。
3. **策略**（`PermissionPolicy`；**清单 `kind` 不参与授权**，仅作 `claimed_kind` 留痕）：宿主 `TrustResolver` 判 `builtin` 或 `allow_all=True` → `*`；`verified` / `unverified` 仅清单 `permissions` + 宿主 `trusted_permissions`（签名信任 ≠ 执行信任）；`dev_mode` 只写入元数据、不自动提权；非法权限名只告警不授予（fail-safe）；`default_trust_resolver()` 扫描 `PROJECT_DIR` 官方清单并以 `XADMIN_OFFICIAL_PACKAGES` 追加；元数据留 `kind` / `claimed_kind` / `trust_level` / `granted_permissions` / `enforced_grants`。
4. **授权账本与严格策略**：`PermissionPolicy` 支持 `grant_resolver`（缺省 `set_default_grant_resolver`）、`enforce_grants`（集合则与清单声明求交集；`None` 未托管保持 legacy；`True` 按空授权 fail-closed）与 `enforce_trust`（`execution_denial()`：第三方须 `subprocess` + 生效隔离 `bwrap`/`wrapper`；`inprocess` 仅管理员逐包 `package inprocess-opt-in`；`builtin` 放行）。**风险分级**：`PERMISSION_RISKS` / `HIGH_RISK_PERMISSIONS` / `is_high_risk_permission`（见沙箱 API）。托管包 = `PackageInstallation` 有记录，授权经账本 + `xadmin package grant`（变更 bump 代次并触发热重载）。严格模式 `runtime_strict_security_enabled()`：`XADMIN_PLUGIN_STRICT_SECURITY` 优先；pytest / `DEBUG` / `DEBUG_DEV` 关闭；其余开启；`security_posture_summary()` / `runtime_security_findings()` 供启动告警与 `doctor`。
5. **校验入口**：`require_permission(permission)`——宿主上下文直接放行；插件不足时先通知越权审计回调（`register_permission_audit_hook`）并写告警，再抛 `PluginPermissionError`（`XADM-PKG-410`）；`permission_guard` 是其 `with` 形态。
6. **拒绝路径与敏感点 opt-in**：`PluginContext` 受控注册面进入 `security_scope(self.security_context)` 后校验权限；非受控调用（`resolve_service` / `scope` / `execute` 内用户函数）不额外提权；`core.auth.policy` / `core.http.interceptor` 的 `metadata.security.host_opt_in=True`，第三方插件经 `PluginContext.register_extension` / `xadmin_host.register_extension` 注册须宿主显式开启 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS`（`builtin` / `dev_mode=True` 免开关），否则抛 `XADM-PKG-410` 且无副作用；宿主直接 `ExtensionHub.register` 不受限。
7. **`core.auth.policy` 接入**：`IsAuthenticated.has_permission` 在 PAT scope 校验后、超管 / 白名单出口前调用 `_check_auth_policy`，任一贡献返回 `False` 或 `"deny"`（大小写不敏感）即 `PermissionDenied`（**超管同样生效**）；无贡献零额外行为；`enforce_auth_policy` fail-closed：`report.failures` 非空 / `report.degraded`（超时 / 熔断 / 并发满 / 贡献异常）/ `hub.call` 抛错 / 显式 `False` / `"deny"` 均 403（含超管）。

### 3.5 运行时托管与 watcher

根目录 = 显式 `root` > `XADMIN_PLUGIN_RUNTIME_DIR` > `<PROJECT_DIR>/plugins_runtime`；状态后端 `file` / `db` / `auto`；`discover()` / `sync()` / 启停 / 归档安装（`verify_archive_with_trust`；验签 + 可信公钥通过写 `verified`，否则 `unverified`；事件写 `OperationLog` 与 `PackageLifecycleEvent`；归档含 `frontend/` 时联动安装、失败回滚）/ 回滚（`.history` 最近 2 份）/ 轮询（1 秒 + ±10% 抖动）/ 仅 `web` 启动 watcher；归档安装以制品摘要锚定完整性，`sync()` / reload 前快照复核（`XADMIN_PLUGIN_LOCAL_VERIFY=strict|warn|off`，`XADM-PKG-402`）；`grant/revoke` 只推进包级 `permission_generation`，`sync()` 仅热重载受影响包、不重跑 `on_activate`；runtime 扩展经 `xadmin extension *` 与 `/api/xadmin/extensions-admin` 托管；完整流程见
[plugin-runtime-lifecycle.md §三](plugin-runtime-lifecycle.md#三运行时托管与-watcher)。

### 3.6 多节点制品分发与事件出箱

- **制品分发**：归档安装 / 升级成功写 `PackageArtifact`（升级按最新 sha 清理旧制品）；DB 后端 `sync()` 在发现前对已启用 `runtime_archive` 记录：本节点缺失有效目录时拉取制品、校验 sha256 并以 `record_installation=False` 落位（不覆盖 `path`、不调 `claim_activation`）；本地已有有效目录但版本与控制面 `version` 不一致时**版本强收敛**（`overwrite=True` 覆盖，旧版本入 `.history`；`XADMIN_PLUGIN_ARTIFACT_SYNC_VERSION=0` 关闭仅补缺失）；问题码 `XADM-PKG-404` / `402` / `409`。
- **事件出箱**：`enqueue_domain_event` 登记为 outbox sink，事务块内经 `transaction.on_commit` 延迟入箱（回滚不产生行），非事务立即入箱；入箱失败计数见 `outbox_enqueue_failure_stats()`；`dispatch_outbox()` 回收过期租约、仅领取本地有订阅方的事件（`skip_locked` 竞争消费）→ 成功 `delivered` / 失败退避 / 达上限进 `dead`（DLQ）；watcher 经 `maybe_dispatch_outbox()` 节流自动分派，运维用 `xadmin_outbox list|dispatch|dead-letters|replay`（`dispatch --loop` 可独立循环）。详见 [plugin-runtime-lifecycle.md §四](plugin-runtime-lifecycle.md#四领域事件出箱与多节点制品分发)。

## 四、安全边界与已知限制

> 边界、验证结论与遗留待办见 [plugin-limitations-and-roadmap.md](../guide/plugin-limitations-and-roadmap.md) 与
> [plugin-verification-and-roadmap.md](../guide/plugin-verification-and-roadmap.md)。

| 边界 / 限制 | 说明 |
| --- | --- |
| 进程内超时不能强杀线程 | 有界 daemon 线程池按 `maxConcurrency` 懒扩容；超时立即返回但无法终止线程，并发名额任务真正结束时归还 |
| 子进程硬超时与平台限制 | 一次性 `SubprocessSandbox` 超时 `kill`；持久 worker 超时 POSIX 进程组 `SIGKILL`（非 POSIX `proc.kill()`）；资源限制 best-effort（POSIX `RLIMIT_AS`/`RLIMIT_CPU`，默认 256 MB / 300 秒）。**内置 bwrap 隔离**：`XADMIN_PLUGIN_WORKER_ISOLATION` 默认 `auto`，bwrap 可用时空根 `--tmpfs /` + `--unshare-all`（断网 / 独立 PID）+ 最小只读绑定（系统必要路径、Python 运行时、worker 脚本、`module_root`，数据目录可写），不绑定宿主根 / 项目目录 / 配置；无 bwrap 告警回退（同用户可读宿主文件、可联网），**严格模式下 doctor fail 且第三方 subprocess 拒绝加载**；`XADMIN_PLUGIN_WORKER_WRAPPER` 优先；镜像含 `bubblewrap`（默认容器不可用；`--privileged` 7/7） |
| 快照与临时目录 | 快照含插件根常规文件（`.py` + 资源；上限 2 MB / 1000 个 / 总 16 MB；跳过隐藏 / 缓存 / 符号链接），物化到独立临时目录，成功切换 / 卸载清理 |
| 子进程模式下的回调 | 仅 `on_load` / `on_enable` / `on_disable` / `on_unload` / `on_activate` / `on_deactivate` / `handle_hook` 与 `xadmin_host` 代理；不调用 `register(ctx)`、无 `PluginContext`；`on_load` / `on_enable` 可返回 `extensions` / `capabilities` / `events` 声明；详见限制页 §1.2 |
| 信任模型与隐式权限 | 清单 `kind="official"` 不参与授权；`TrustResolver` 判 `builtin` 才授予 `*`；`verified` / `unverified` 仅清单 `permissions` + 宿主 `trusted_permissions`；托管宿主用 `DynamicTrustResolver`（官方条目 + `PackageInstallation.trust_level="verified"`）与授权账本交集；非托管包保持 legacy，严格模式按空授权 fail-closed |
| 权限拒绝 | fail-closed：`XADM-PKG-410`；宿主上下文放行；`dev_mode` 不自动提权；敏感扩展点（`core.auth.policy` / `core.http.interceptor`）须宿主显式开启 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS`；严格模式 `enforce_trust` 拒绝第三方 inprocess / 无生效隔离 subprocess（inprocess 须管理员逐包 opt-in） |
| 清单校验 | 登记 / 加载 / 热更新 / 归档安装前均校验清单（含 `permissions` / `sandbox`），未知字段拒收（`XADM-PKG-102`） |
| 归档与签名 | `.xadminpkg` 安装前校验条目路径安全、sbom / 校验和、清单兼容与 Ed25519 签名（优先 `--key`，否则可信公钥目录）；策略：环境变量 `XADMIN_PACKAGE_SIGNATURE_POLICY` → Django settings → pytest / `DEBUG` / `DEBUG_DEV` `allow-unsigned` → 生产与独立脚本 `signed-only`（拒绝未签名 `XADM-PKG-403`）；临时目录解包后原子替换 |
| 启动期热加载默认开启 | watcher 为 daemon 线程（1s 轮询 + ±10% 抖动或可选 watchdog 事件驱动），仅 `web` 角色启动，`atexit` 停止；`XADMIN_PLUGIN_RUNTIME_WATCH=0` 关闭，pytest 与管理命令跳过 |
| 状态容错与并发 | 文件状态损坏 / 缺失回退空；写入失败返回 `XADM-PKG-409` 并回滚；未知 id 保留；读改写经 `.runtime-state.lock` 串行合并，无 `fcntl` 降级无锁。DB 控制面：`auto` 可用选 DB 否则文件；行锁写状态 + 全局代次 + 租约单写锁（默认 300s，后台续租；退出 / 强杀后到期失效）；首次启用导入存量状态文件 |
| runtime 路由 / 拦截 / 菜单边界 | 仅 `inprocess` 可注册路由 / 菜单；pattern 强制 `^/api/xadmin-ext/<package_id>/`；DRF 认证 + `enforce_auth_policy` + 权限点（public 须 `runtime.publicRoutes`）；拦截器零开销旁路；路由表进程内单例；不支持模型 / 迁移 / 种子 |
| runtime JSON 存储与种子 | `context.storage` 按 `package_id` 隔离并深拷贝；读 `data.read` / 写 `data.write`（缺权限 `XADM-PKG-410`）；`data` 可 JSON 序列化 dict；`seed` 幂等；`cleanup()` / 卸载不清数据；默认内存后端（重启丢失），Django ORM 后端落 `devtools_runtime_plugin_record`；清单 `runtime` 段可声明 `capabilities` 与 `requiresRestart`（`models`/`migrations` 报 `XADM-PKG-102`） |
| 后端插件 i18n 边界 | 仅包根 `locales/<lang>.json`（不支持 YAML / `.po`），与宿主 gettext 独立；坏 JSON / 非对象告警跳过；导入期不读 Django settings；无 root 的 `translate` 返回 `default` / `key` |
| 持久化审计 | 生命周期转换与启停 / 重载 / 安装 / 授权写 `OperationLog`（`module="plugin:lifecycle"`），失败只告警不阻断 |
| 前端 runtime 扩展 | 清单白名单、安全相对路径、同源 URL、SHA-256 校验和；热重载失败保留旧版本；同 id 串行；取消返回 `XADM-EXT-009` 且无副作用；`hostVersion` 取 `__XADMIN_HOST_VERSION__`；`pages` 动态宿主响应式渲染；产物经 `xadmin extension verify/install/remove` 托管；索引 / 安装信任按 `is_manifest_trusted`（已签名仅 `trusted` 可信；未签名仅 `allow-unsigned` 显式允许时可信，pytest / DEBUG 默认） |
| 第三方深度校验 | `package validate --deep` 默认严格（`--strict` 隐含 `--deep`）：`501` 导入边界/ `502` 种子权限点 / `503` 前端贡献、词条对称与导入边界（禁 `@/`（`@/sdk/` 除外）、`@build/`、宿主模块、越界相对路径）/ `504` 四向对账；注册表模式不深度校验；`sbom.json` 优先解析锁文件，`XADMIN_PACKAGE_AUDIT=1` 接 pip-audit/npm audit，`_STRICT=1` 以 `405` 阻断 |
| 分发与独立运行边界 | `xadmin-cli` 文件命令零宿主可用；`xadmin dev up` 无宿主 `manage.py` 时走最小运行时（镜像 / `--runtime-image` / `--host-repo`）；`@xadmin-io/sdk` 发布工作流就绪（需凭据）；`@xadmin-io/cli` 已独立；`.xadminpkg` 前后端一体装配、`adopt` / `migrate-plugin`、制品分发与版本强收敛、outbox / DLQ、bwrap 隔离、前端构建期裁剪、兼容矩阵门禁已实现；剩余：真实发布凭据、制品级多宿主矩阵（见 [plugin-distribution-and-ops.md](../guide/plugin-distribution-and-ops.md)） |
| 通知渠道扩展边界 | `core.notification.channel` 不扩 `BACKEND` 枚举，经 `PluginBackend(str)` + `resolve_backend(code)` 动态解析；运行期 `register_channel` / `register_channel_provider`（贡献优先 → 运行期 provider → 告警跳过，进程级内存态）；报表渠道动态叠加（`report_notify_channel_codes` / `report_im_channel_codes` / `report_notify_channel_labels`）；出站配置页仍只覆盖内置渠道 |
| 自定义导出格式边界 | 仅 `type` 非 `xlsx` / `csv` 时匹配扩展点贡献；provider 异常返回 HTTP 400 JSON（`code=1001`），不回落内置格式；xlsx/csv 链路与 OpenAPI 枚举不变；异步导出兼容非流式 `HttpResponse` |

## 五、兼容性与版本策略

1. **SDK 稳定面只增不删**：新增能力先进入 `common.plugin_sdk`，`xadmin.sdk` 同步收录；废弃保留至少两个小版本过渡期。`PLUGIN_SDK_VERSION`（当前 `1`）仅在破坏性变更时递增。
2. **扩展点版本兼容**：扩展点与贡献均带版本（默认 `1`，格式 `^\d+(?:\.\d+)*$`），主版本一致即兼容；不一致须登记 `register_adapter` 适配器，否则登记被拒；`define_alias` 支持旧点 id 迁移；`define(..., replace=True)` 重定义点按新版本重新绑定既有贡献。
3. **清单向后兼容**：schemaVersion 2 不变；`permissions`（非空输出）与 `sandbox`（非默认稀疏输出）为可选扩展，既有清单往返结果不变；未知字段仍拒收。
4. **生命周期与状态兼容**：`PluginStatus.to_dict()` 输出稳定字段（`package_id/version/state/path/module_name/module_path/loaded_at/last_error/restart_count/mode/permissions/sandbox/metadata/callbacks/worker`），新增字段只增不删；`SubprocessSandbox.execute` / `SandboxManager.execute_subprocess` 仅追加可选关键字参数。
5. **前端协议**：runtime 扩展错误码 `XADM-EXT-001~009` 与清单 `schemaVersion: 1` 协议不变（`009` 为卸载 / 重置 / 外部 `options.signal` 取消）；动态扩展点主版本兼容规则与后端一致（`apiVersion ?? version`）。
6. **独立分发包位置**：后端 `xadmin-cli`（`packages/xadmin-cli`，唯一声明 `xadmin` console script）、`xadmin-common`、官方 app 均为 uv 工作区成员；前端 `@xadmin-io/sdk` 在 `xadmin-client/packages/xadmin-sdk/`（`pnpm build:sdk` / `check:sdk` / `build:sdk:bundle` / `verify:sdk:package`）；前端工具包 `@xadmin-io/cli` 在 `xadmin-client/packages/xadmin-cli/`（bin `xadmin-ext`，导出 `.` / `./extension` / `./manifest`）。

## 六、参考

- 决策记录：[ADR-109 生产级插件运行时框架](../adr/ADR-109-plugin-runtime-framework.md)
- 三步接入指南：[plugin-quickstart.md](../guide/plugin-quickstart.md)
- 完整 API 参考：[plugin-api-reference.md](../guide/plugin-api-reference.md)
- 生命周期与托管细节：[plugin-runtime-lifecycle.md](plugin-runtime-lifecycle.md)
- 安全、信任与隔离：[plugin-security-and-trust.md](plugin-security-and-trust.md)
- 分发、离线介质与运维：[plugin-distribution-and-ops.md](../guide/plugin-distribution-and-ops.md)
- 二开插件机制（契约 / 模块 / 种子 / 发行预设）：[plugin-development.md](../guide/plugin-development.md)
- 15 分钟插件全流程：[plugin-15min.md](../guide/plugin-15min.md)
- 内核包布局与宿主接线：[kernel-package.md](kernel-package.md)
- 可运行示例：`examples/plugins/xadmin-runtime-plugin/README.md`、`examples/plugins/xadmin-demo-plugin/README.md`
