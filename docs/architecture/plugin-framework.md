# 插件运行时框架架构（DI / 扩展点 / 沙箱 / 权限 / 生命周期）

> 本文描述 xadmin 插件**运行时框架**的分层设计、关键流程、安全边界与兼容策略。
> 决策依据见 [ADR-109](../adr/ADR-109-plugin-runtime-framework.md)；开发者上手见
> [plugin-quickstart.md](../guide/plugin-quickstart.md)；
> 全量 API 签名见 [plugin-api-reference.md](../guide/plugin-api-reference.md)，CLI / HTTP 管理端点见 [plugin-api-reference-cli.md](../guide/plugin-api-reference-cli.md)，
> 前端 SDK 见 [plugin-api-reference-frontend.md](../guide/plugin-api-reference-frontend.md)；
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
| Package / Manifest（`xadmin.json` v2） | 包身份、宿主/SDK 兼容区间、依赖、模块、种子、契约声明 | 运行时框架的**唯一输入**；新增可选字段 `permissions` 与 `sandbox`（向后兼容扩展） |
| Contract（`register_contract`） | 全局「单提供方」替换缝 | 继续独立工作，不变；插件运行时**不建立第二套契约注册表** |
| Capability（`common.core.capability`） | 单提供方 SPI（通知渠道 / AI 动作 / 审批渲染器） | 保留不变；`PluginContext.provide_capability` 在其上增加权限校验与自动撤销 |
| Extension Points（本次） | **多贡献、可排序、可版本兼容**的挂点 | 与 Capability 分工：Capability 表达「换实现」，扩展点表达「加贡献」；标准点目录为既有 SPI 提供向前兼容命名 |
| Domain Events（`common.core.events`） | 进程内领域事件广播 | 生命周期转换广播 `core.plugin.lifecycle`；插件 `on_event` 订阅自动撤销 |
| 模块裁剪（`ModuleSpec`） | 停用模块时六层裁剪 | 仍由插件 `modules.py` 声明；运行时的 enable/disable 与模块裁剪是两套正交开关 |

### 1.2 设计约束

- 内核实现集中在 `packages/xadmin-common/common/core/plugin/`，不新增平行注册表；宿主接入（CLI / 托管 / 观测）
  只消费管理器与稳定 SDK，不直接访问内部辅助模块。
- 插件作者只依赖 `xadmin.sdk`（`common.plugin_sdk` 的命名空间门面）与 `@xadmin/sdk`（前端），
  不依赖内核内部实现路径。
- 运行时管理器与运行时托管宿主**不访问数据库**；`xadmin dev` / `xadmin runtime` 可脱离迁移与种子独立运行。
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
│  PluginContext：本地 DI 容器 + 权限作用域 + 受控注册面 + 自动撤销             │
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

| 模块 | 源码路径 | 职责 | 依赖 |
| --- | --- | --- | --- |
| DI 容器 | `packages/xadmin-common/common/core/plugin/container.py` | 线程安全服务容器、生命周期、自动注入、循环依赖检测、`override` 热替换、scope 逆序释放 | 仅标准库与日志 |
| 扩展点 | `packages/xadmin-common/common/core/plugin/extension_points.py` | 扩展点定义/贡献注册/别名/适配器/移除（`remove_point`）/调用报告/异常隔离 | 扩展点模型、日志 |
| 扩展点模型 | `packages/xadmin-common/common/core/plugin/extension_point_models.py` | 异常、声明 / 贡献 / 报告数据类型、校验与适配包装（由 `extension_points` 再导出） | 仅标准库 |
| 标准扩展点 | `packages/xadmin-common/common/core/plugin/standard_points.py` | 9 个标准点声明与幂等登记、目录摘要 | `extension_points` |
| 沙箱原语 | `packages/xadmin-common/common/core/plugin/sandbox_core.py` | `SandboxPolicy` / `SandboxResult` / `CircuitBreaker` / 统计 / 并发闸门 | 仅标准库 |
| 进程内沙箱 | `packages/xadmin-common/common/core/plugin/sandbox_inprocess.py` | 并发上限、超时、异常归一化、熔断 | `sandbox_core` |
| 子进程沙箱 | `packages/xadmin-common/common/core/plugin/sandbox_subprocess.py` | **一次性子进程** JSON 协议、硬超时 kill、POSIX 资源限制、按 `moduleFile`/`moduleSource` 源码加载；`record_result` 登记持久 worker 结果 | `sandbox_core` |
| 沙箱子进程入口 | `packages/xadmin-common/common/core/plugin/sandbox_worker.py` | 一次性脚本：stdin/stdout JSON 执行 `module:function` 或插件入口源码属性（自身进程内调整搜索路径）；生命周期持久 worker 见 `lifecycle_worker*` | 标准库（不经包导入） |
| 沙箱门面 | `packages/xadmin-common/common/core/plugin/sandbox.py` | 再导出 + `SandboxManager`（按 `plugin_id` 隔离熔断/统计）+ 单例 | 上述沙箱模块 |
| 权限 | `packages/xadmin-common/common/core/plugin/permissions.py` | 权限常量、安全上下文、`PermissionPolicy`、通配匹配、`contextvars` 作用域、审计回调、`XADM-PKG-410` | `package.models` |
| 依赖求解 | `packages/xadmin-common/common/core/plugin/dependencies.py` | 包级 `requires` 求解、拓扑排序（Kahn + 最小堆）、缺失/环/兼容问题 | `common.core.package` |
| 插件上下文 | `packages/xadmin-common/common/core/plugin/context.py` | 本地容器 + 权限作用域 + 受控注册面 + 撤销回调 + 沙箱执行 | 容器/扩展点/权限/沙箱/能力/事件 |
| 生命周期模型 | `packages/xadmin-common/common/core/plugin/lifecycle_errors.py` | 状态枚举、迁移表、异常类型、问题码提取 | `common.core.package` |
| 生命周期模型 | `packages/xadmin-common/common/core/plugin/lifecycle_models.py` | `PluginDescriptor` / `PluginStatus` / `PluginRecord` | `context`、`package` |
| 生命周期加载器 | `packages/xadmin-common/common/core/plugin/lifecycle_loader.py` | `plugin.py` 查找顺序、唯一 generation 模块名加载、`PluginImportContext` 隔离导入、回调读取与私有模块清理 | 标准库、隔离导入 |
| 隔离导入 | `packages/xadmin-common/common/core/plugin/lifecycle_imports.py` | 私有命名空间 `compile + exec`、自定义 `__import__`、不修改全局 `sys.path`/`meta_path`、同名模块隔离、无 `.pyc` | 标准库 |
| 热更新 | `packages/xadmin-common/common/core/plugin/lifecycle_hotswap.py` | `reload` / `update` 先暂存后切换、失败用全文件快照物化回滚旧版本（含子进程 worker） | 加载器、快照、配套 worker |
| 全文件快照 | `packages/xadmin-common/common/core/plugin/lifecycle_snapshot.py` | 插件根全部常规文件（`.py` 文本 + 资源 bytes；忽略规则 / 上限）捕获与回滚物化 | 加载器、快照存储 |
| 快照存储 | `packages/xadmin-common/common/core/plugin/lifecycle_snapshot_store.py` | 快照物化到独立临时目录（相对布局、路径安全）、入口路径解析与失败隔离清理 | 标准库 |
| 子进程回调 | `packages/xadmin-common/common/core/plugin/lifecycle_subprocess.py` | subprocess 预检（AST）、上下文 payload、持久 worker 管理（`ensure_*` / `stop_record_worker` / `run_subprocess_hook`） | 错误、worker |
| 持久 worker 宿主 | `packages/xadmin-common/common/core/plugin/lifecycle_worker.py` | 持久子进程句柄：JSON lines RPC、同启用周期复用、超时按进程组 SIGKILL、pid/generation/restarts 状态 | 沙箱核心 |
| 持久 worker 服务端 | `packages/xadmin-common/common/core/plugin/lifecycle_worker_server.py` | 子进程侧脚本：保留入口模块对象、跨回调模块状态、POSIX rlimit、stdout 重定向 stderr | 标准库（脚本执行） |
| 回调适配 | `packages/xadmin-common/common/core/plugin/lifecycle_callbacks.py` | 进程内 / 子进程回调执行、失败隔离与旧快照激活 | 加载器、子进程、快照存储 |
| 查询 mixin | `packages/xadmin-common/common/core/plugin/lifecycle_queries.py` | 管理器只读查询、依赖求解与审计回调登记 | 模型、观测 |
| 生命周期观测 | `packages/xadmin-common/common/core/plugin/lifecycle_events.py` | 扩展点钩子 / `handle_hook` / 审计回调 / 领域事件广播（全部故障隔离） | 事件、扩展点 |
| 生命周期观测 | `packages/xadmin-common/common/core/plugin/lifecycle_observability.py` | 单插件描述与健康快照（JSON 友好） | 模型、错误 |
| 生命周期管理器 | `packages/xadmin-common/common/core/plugin/lifecycle_runtime.py` | `PluginRuntimeManager`：注册、加载、启用、禁用、卸载、reload、update、查询与健康 | 上述全部 |
| 公共入口 | `packages/xadmin-common/common/core/plugin/lifecycle.py` | 统一再导出 + 进程级默认管理器单例 | `lifecycle_runtime` |
| SDK 稳定面 | `packages/xadmin-common/common/plugin_sdk.py` | 全部二开稳定导出（只增不删，惰性解析业务域符号） | 各内核模块 |
| SDK 命名空间 | `packages/xadmin-common/xadmin/sdk/__init__.py` | `xadmin.sdk` 门面（对象恒等、按需解析） | `common.plugin_sdk` |
| 清单安全扩展 | `packages/xadmin-common/common/core/package/security.py` | `permissions` / `sandbox` 解析与校验 | `package.models` |
| 运行时托管 | `packages/xadmin-devtools/devtools/services/plugin_runtime_host.py` | `RuntimePluginHost`：发现、同步、启停状态持久化、归档安装、轮询 | 内核 + package |
| 运行时托管 mixin | `packages/xadmin-devtools/devtools/services/plugin_runtime_query.py` | 列表 / 单插件状态 / 健康快照 | 内核 + 存储 |
| 运行时托管 mixin | `packages/xadmin-devtools/devtools/services/plugin_runtime_ops.py` | 启用 / 禁用 / 重载（状态文件失败回滚） | 内核 + 存储 |
| 运行时托管 mixin | `packages/xadmin-devtools/devtools/services/plugin_runtime_archive.py` | `.xadminpkg` 校验、安全解包、原子替换目录 | 内核 + CLI 归档校验 |
| 运行时托管 mixin | `packages/xadmin-devtools/devtools/services/plugin_runtime_watch.py` | 文件快照比较、`RuntimeWatcher` daemon 轮询（可选间隔抖动）、`watch_stats` 统计与 `reset_watch_stats` | 存储 |
| 运行时托管存储 | `packages/xadmin-devtools/devtools/services/plugin_runtime_store.py` | 根目录解析、状态文件原子读写、文件快照与问题序列化 | 标准库 + package |
| 启动期接入 | `packages/xadmin-devtools/devtools/services/plugin_runtime_startup.py` | `XADMIN_PLUGIN_RUNTIME_WATCH` 门控、单例宿主、atexit 清理 | 宿主 |
| CLI | `packages/xadmin-devtools/devtools/services/xadmin_cli/dev.py` | `xadmin dev`：校验 → 独立管理器加载 → 观测 → 可选热重载 | 内核 + 存储 |
| CLI | `packages/xadmin-devtools/devtools/services/xadmin_cli/runtime.py` | `xadmin runtime ...` 动作实现（JSON / 人类输出、退出码） | 托管宿主 |
| CLI 参数 | `packages/xadmin-devtools/devtools/services/xadmin_cli/runtime_cli.py` | `runtime` 子命令参数注册 | `runtime` |
| CLI 入口 | `packages/xadmin-devtools/devtools/management/commands/xadmin.py` | `package` / `module` / `distro` / `runtime` / `dev` 统一分发 | 各 CLI 实现 |
| 独立 CLI 分发 | `packages/xadmin-cli/xadmin_cli/entrypoint.py` | `xadmin-cli` 分发包唯一声明 `xadmin` console script（薄桥接 `devtools...xadmin_cli.entrypoint:main`） | devtools |
| 脚手架 | `packages/xadmin-devtools/devtools/services/plugins/templates_runtime.py` | `plugin.py` / `adapter.py` / widget 前端扩展模板 | 脚手架 |
| 脚手架 | `packages/xadmin-devtools/devtools/services/plugins/package_scaffold.py` | 按 `--template` 生成清单（含权限/沙箱默认声明）与产物 | 模板 |
| 前端 | `xadmin-client/src/sdk/plugin/runtime.ts` | runtime 扩展加载/卸载/查询 | 前端加载器 |
| 前端 | `xadmin-client/src/sdk/plugin/runtimeReload.ts` | `reloadRuntimeExtension` 热重载（失败保留旧版本） | 前端加载器 |
| 前端 | `xadmin-client/src/sdk/plugin/runtimeAbort.ts` / `runtimeCancellation.ts` | AbortController 链接信号、取消竞速、代次与同 id 串行队列（取消不悬挂）；`XADM-EXT-009` | 前端加载器 |
| 前端 | `xadmin-client/src/sdk/plugin/runtimeLoader.ts` | 单阶段超时、校验和、动态加载与取消检查；词条默认 5000ms 见 `runtimeExtensionLocales.ts` | 前端加载器、词条 |
| 前端 | `xadmin-client/src/sdk/plugin/extensionPoints.ts` | 动态扩展点定义/注册/贡献查询/隔离调用/版本适配 | 前端扩展注册表 |

**依赖方向**：`package`（清单）→ `plugin`（容器/扩展点/权限/沙箱/生命周期）→ `devtools`（CLI / 托管）。
`common` 内核不 import 业务 app；插件只依赖 `xadmin.sdk` / `common.plugin_sdk` 稳定面。

### 2.2 样例与守护测试

- 运行时示例：`examples/plugins/xadmin-runtime-plugin/README.md`（`plugin.py` 展示服务注册、
  `core.search.provider` 贡献、`core.plugin.lifecycle` 订阅与热重载演示）。
- 功能示例：`examples/plugins/xadmin-demo-plugin/README.md`（CRUD / 种子 / 前端页 / 模块声明）。
- 测试：`tests/unit/common/plugin`（内核各层）、`tests/unit/devtools/test_xadmin_dev_cli.py`、
  `tests/unit/devtools/test_xadmin_runtime_cli.py`、`tests/unit/devtools/test_plugin_runtime_host.py`、
  `tests/unit/devtools/test_runtime_plugin_example.py`。

## 三、关键流程

### 3.1 生命周期：发现 → 装载 → 启用 → 禁用 → 热更新/回滚 → 卸载

状态机（`PluginState`）：

```text
discovered ──load──▶ loaded ──enable──▶ enabled ──disable──▶ disabled
    │                  │  ▲                 │                   │
    │                  │  └──────────unload─┼───────────────────┘
    │                  ▼                    ▼
    └──────────────▶ failed ◀──────────────┘
```

| 当前状态 | 允许迁移到 |
| --- | --- |
| `discovered` | `loaded` / `failed` |
| `loaded` | `enabled` / `discovered` / `failed` |
| `enabled` | `disabled` / `discovered` / `failed` |
| `disabled` | `enabled` / `loaded` / `discovered` / `failed` |
| `failed` | `loaded` / `discovered` |

非法迁移 fail-fast 抛 `InvalidPluginTransitionError`（携带包 id、当前状态、目标状态）。

**各阶段动作**：

1. **发现**（宿主导入 / `xadmin package list`；运行时宿主 `RuntimePluginHost.discover()`）：
   扫描运行时根下每个子目录的 `xadmin.json`，`load_package_manifest` + `validate_package_manifest`
   （含 `permissions` / `sandbox`），再用 `resolve_plugin_order` 求拓扑序；非法清单记问题（`XADM-PKG-101/102/103/...`），
   不阻断其它插件。
2. **登记**（`register`）：再次校验清单（宿主版本 + 后端 SDK 版本），构造 `PluginDescriptor`，
   初始状态 `discovered`；重复 package id 抛 `PluginRegistrationError`（`XADM-PKG-201`）。
3. **装载**（`load`）：`disabled → loaded` 仅恢复状态不重新导入；`failed → loaded` 先清理旧上下文/模块；解析入口（3.1.1）；
   `subprocess` **不在进程内导入**（仅 AST 预检）；创建 `PluginContext`；调用 `on_load`（subprocess 经持久 worker）；成功后固化
   **全文件快照**并刷新 `callbacks`，`subprocess` 且入口声明回调时启动持久 worker 并写 `status.worker`；失败清理置 `failed`（`stage="load"`）。
4. **启用**（`enable`）：`discovered` 先自动 `load`；`inprocess` 依次 `register(ctx)`、`on_enable(ctx)`；`subprocess` 跳 `register`，
   复用 / 启动持久 worker 后执行 `on_enable`；失败清理置 `failed`（`stage="enable"`）。
5. **禁用**（`disable`）：`on_disable(ctx)`（异常隔离）+ `context.cleanup()` 逆序撤销；`subprocess` 持久 worker 优雅关闭并保留句柄
   （`status.worker.alive=false`）；状态 `disabled`（进程内模块 / 上下文保留便于重新启用）。
6. **卸载**（`unload`）：`on_unload(ctx)` → `context.cleanup()` → 关闭并丢弃持久 worker → 移除生成模块及私有辅助模块 → 清理快照临时目录；
   回到 `discovered`，`callbacks` 清空；`remove` / `unregister` 再移除记录（幂等）。
7. **热重载 / 热更新**（`reload` / `update`）：重读 / 加载并校验新清单（id 不变）→ **先暂存再切换**：切换前固化旧版本插件根
   **全部常规文件**（`ModuleSnapshot.files`：`.py` 为 `str`、清单 / 配置 / 模板 / 词条 JSON 等资源为 `bytes`；跳过符号链接 /
   `__pycache__` / `node_modules` / 隐藏项 / `xadmin_plugin_snapshot_*` / `.pyc` / `.pyo`；单文件 2 MB / 1000 个 / 总 16 MB 上限），
   `subprocess` 先物化旧快照；新版本模块导入 / AST 预检在旧版本运行时完成，前置失败不触碰旧运行态；切换清理旧上下文 / 模块 / worker
   后装配新版本（原为 `enabled` 再调 `register` + `on_enable`，`subprocess` 启动新 worker）；切换失败清理新产物并把快照物化到
   独立临时目录（`tempfile.mkdtemp(prefix="xadmin_plugin_snapshot_")`）重建全新 generation 模块 / 旧快照目录 worker（`cwd` /
   `__file__` / 上下文 `path` 指向快照根，资源与 helper 按旧内容恢复），回滚再失败才置 `failed`；临时目录在成功切换 / 卸载清理；
   成功保留原状态、`restart_count += 1` 并刷新描述符 / 状态 / 回调 / 快照；`discovered` 仅刷新描述符，`failed` 重新 `load`。

**生命周期广播（每次转换，全部故障隔离）**：

| 观测面 | 载荷 / 调用 | 失败处理 |
| --- | --- | --- |
| 扩展点 `core.lifecycle.hook` | `provider(payload)`，`error_policy="isolate"` | 日志，不阻断迁移 |
| 插件自身 `handle_hook(event, payload)` | 权限作用域 + 沙箱执行 | 日志，不阻断迁移 |
| 管理器审计回调 | `manager.register_lifecycle_audit_hook(cb)` | 逐项隔离 |
| 领域事件 `core.plugin.lifecycle` | `version="1"`、`source="xadmin"` | 日志，不阻断迁移 |

载荷结构：`{"hook": "<动作>", "package_id": "...", "version": "...", "state": "<状态>"}`
（失败时附带 `"error"`；`hook` 取值为 `load` / `enable` / `disable` / `unload` / `failed` / `reload` / `update`）。

**3.1.1 插件入口 `plugin.py` 查找顺序**：

1. 描述符显式 `module`（存在但缺失即 `PluginLoadError(stage="resolve")`）；
2. `<root>/plugin.py`；
3. `<root>/<package-id>/plugin.py`；
4. `<root>/<backend.apps[0]>/plugin.py`。

自动候选都不存在时返回 `None`：声明式插件允许没有运行时模块，以空上下文完成 load / enable。
模块导入使用唯一 generation 名 `_xadmin_runtime_plugin_<safe_id>_<generation>`，由 `PluginImportContext` 在**私有命名空间**
`compile + exec` 为独立 package（`spec_from_file_location(..., submodule_search_locations=[入口目录])`；**不写 `.pyc`**）：
自定义 `__builtins__.__import__` 优先在入口目录 / 插件根解析绝对导入（命中则加载私有副本 `<module>.__xadmin_abs__.<name>`），
未命中回落宿主标准导入；相对导入在同一私有命名空间解析（含子包与辅助模块内部导入）。**不修改全局 `sys.path` / `sys.meta_path`**，
插件目录不暴露给宿主线程，插件同名顶层模块不与宿主或其他插件共享 `sys.modules`（宿主 `import` 仍命中宿主模块）；
卸载 / 重载 / 失败按前缀清理私有模块。**残余边界**：插件内显式 `importlib.import_module(...)` 仍走宿主标准导入。

### 3.2 扩展点调用与异常隔离

- **先定义后使用**：`register` / `call` 要求点已定义（`define` 或标准点），否则
  `ExtensionPointError(code="unknown_point")`。
- **排序**：贡献按 `priority` 降序，同级按登记顺序（稳定快照）。
- **版本兼容**：贡献版本与扩展点版本主版本一致直接生效；否则查找 `(point_id, 贡献主版本)`
  的适配器 `register_adapter(point_id, from_major, adapter)`，登记时包装为
  `adapter(provider, *args, **kwargs)`；无适配器抛 `version_incompatible`。
- **别名**：`define_alias(alias_id, point_id)` 让旧点 id 指向新点（解析链检测环 `alias_cycle`）。
- **异常策略**：`error_policy` 取 `isolate`（默认）/ `collect` / `fail`。`call()` 默认隔离并把异常收集进
  `ExtensionCallReport.failures`，继续执行其余贡献；`fail_fast=True` 或 `error_policy="fail"` 时
  首个异常即停，剩余贡献计入 `skipped`。`call_or_raise` 首个失败即抛
  `ExtensionPointError(code="provider_failed")`。
- **调用形态**：`call`（聚合报告）、`call_first`（首个非 `None` 结果，失败跳过）、`chain`（值依次转换，
  出错保留上一值并继续，返回 `(值, 报告)`）。
- **上下文透传**：仅当提供方签名声明 `context` 参数或 `**kwargs` 时透传 `context`。
- **沙箱执行器**：`executor` 参数可注入沙箱执行函数（如 `sandbox_manager.execute` 包装），异常/超时
  转为 `ExtensionFailure`；`PluginContext.execute` 让回调统一走沙箱与权限作用域。

### 3.3 沙箱执行与降级语义

| 维度 | `InProcessSandbox` | `SubprocessSandbox`（一次性） |
| --- | --- | --- |
| 隔离方式 | 独立线程池执行，共享进程内存 | `sys.executable` 启动 `sandbox_worker.py`，stdin/stdout JSON |
| 超时 | `Future.result(timeout)`；超时 `cancel()` 并立即返回，**无法强杀线程** | `proc.communicate(timeout)`；超时 `kill()` 并回收，不遗留子进程 |
| 并发上限 | 非阻塞并发闸门，满则拒绝（`busy`） | 同左 |
| 资源限制 | 无 | 可选 `memoryMb`（`RLIMIT_AS`）/ `cpuSeconds`（`RLIMIT_CPU`），POSIX 且设置成功才生效，非 POSIX 安静跳过 |
| 调用约定 | `fn(*args, **kwargs)` | `target="module:function"`（支持 `Class.method`），`payload` 单参数或 `args` / `kwargs`；返回值须 JSON 可序列化，否则 `str(value)` |
| 统计 | `stats()` 含 `executed/succeeded/failed/timed_out/circuit_open/busy/degraded` | 同左；持久 worker 回调经 `record_subprocess_result` 计入同口径统计 / 熔断 |

**熔断器**（`CircuitBreaker`，按 `key`；管理器按 `plugin_id` 分键）：
`closed` →（连续失败达到 `threshold`）→ `open` →（经过 `reset_ms`）→ `half_open`（仅放行一次试探）→
成功回 `closed`，试探失败立即回 `open` 并重新计时。

**降级语义**（两层一致）：正常 `ok=True, degraded=False`；异常 `ok=False`；超时 `ok=False, timed_out=True`；
熔断打开 `ok=False, degraded=True, circuit_open=True`；并发已满 `ok=False, degraded=True`；任一失败提供 `fallback`
则 `ok=True, value=fallback, degraded=True` 并保留原因字段。`SandboxManager.health_snapshot()` 输出策略、
熔断状态与两层统计，供健康检查与运维探针。

**子进程协议扩展（源码加载）**：请求可选 `moduleFile` / `moduleSource` / `moduleRoot`；一次性 `sandbox_worker.py`
在自身进程把入口以独立 package 载入（入口目录 / 插件根加入其进程搜索路径，禁用 `.pyc`），`adaptArity=true` 时用
`inspect.signature` 适配无参回调；旧 `module:function` 协议、`payload` / `args` / `kwargs`、超时 kill、POSIX 资源限制
与非 JSON 返回值 `str(value)` 语义保持不变。子进程 `SandboxManager.execute_subprocess` 用于 `execute_remote` 等通用调用；
生命周期回调改用**持久 worker**（`lifecycle_worker.py` 宿主侧 + `lifecycle_worker_server.py` 子进程侧）。

**`sandbox.mode="subprocess"` 插件运行模式（持久 worker）**：

- **契约**：插件源码永不导入宿主进程（仅 AST 预检）；入口仅 `on_load` / `on_enable` / `on_disable` / `on_unload` /
  `handle_hook` 被调用，`register(ctx)` 不调用，不提供宿主 `PluginContext` 注册面（外部函数调用仍可经
  `PluginContext.execute_remote`，需 `sandbox.spawn`）；需注册能力的插件用 `inprocess`。
- **持久 worker 分工与收敛**：每个启用周期一条 JSON lines RPC 通道；worker `load` 入口一次并保留模块对象，
  `on_*` / `handle_hook` 复用同一对象、**跨回调模块级状态保留**（插件 stdout 重定向到 stderr）；`disable` / `unload`
  优雅 `shutdown` 关闭进程（`unload` / `teardown` 丢弃句柄），再次 `enable` 启动新 worker（新 `pid` / `generation`、
  模块状态重置，`restarts = generation - 1`，只执行 `on_enable`）；`reload` / `update` 装配新 worker，失败回滚用旧快照
  目录启动新 worker。**一次性 `sandbox_worker.py`** 仅用于通用 `SubprocessSandbox` / `execute_remote`，二者职责分离。
- **硬超时与崩溃**：每次 RPC 受 `timeoutMs` 硬超时约束；POSIX 下 worker 以 `start_new_session=True` 启动，超时 /
  中止用 `os.killpg(pid, SIGKILL)` 回收整个进程组（非 POSIX 仅 `proc.kill()`，孙进程不保证回收且 `rlimit` 跳过）；
  崩溃 / 非法 JSON / 响应 id 不匹配 / 启动失败转失败结果或 `PluginLoadError`。回调异常在 worker 内转失败响应不终止
  worker；生命周期层按 `load` / `enable` 失败清理置 `failed`、`disable` / `unload` 失败隔离写 `last_error`、
  `handle_hook` 失败只告警。POSIX 资源限制（`memoryMb` / `cpuSeconds`）在 worker `load` 时 best-effort 施加。
- **回调签名与返回**：`on_*` 可声明一个位置参数接收只读 JSON 上下文（`package_id` / `version` / `permissions` /
  `mode="subprocess"` / `path`（当前根，回滚时指向快照根）/ `metadata` / `manifest` 摘要 / `sandbox`），或无参
  （`adapt_arity=True` 自动适配）；`handle_hook(event, payload)` 接收事件名与载荷；返回值须 JSON 可序列化（否则 `str`）。
- **热切换与状态**：切换前物化旧版本全文件快照，旧版本回调 / 回滚 worker 以快照目录为根（`cwd` / `__file__` /
  上下文 `path`），资源与 helper 按快照内容读取；状态 `mode="subprocess"`、`module_name=""`、`module_path` 指向入口
  （回滚后指向快照入口）、`callbacks` 为入口 AST 顶层回调名；`PluginStatus.worker = {mode:"persistent", active, alive,
  pid, generation, restarts, exit_code, callbacks}`（默认 `{}`，`describe()` / `health()` 实时覆盖），`worker["callbacks"]`
  取 worker `load` 响应（不含 `register`）。

**选择建议**：需要向宿主注册扩展点 / 服务 / 能力、持有内存态或高频回调选 `inprocess`；插件代码不受信、
需要硬超时强杀或崩溃隔离（如第三方计算 / IO 回调）选 `subprocess`。

### 3.4 权限策略与拒绝路径

1. **权限名**：小写点分至少两段（如 `service.register`），支持 `*`（全部）与 `prefix.*`（命名空间下全部）。
2. **上下文**（`PluginSecurityContext`，frozen）：`package_id`、生效权限集、`trust_level`、`mode`、元数据。
   存放在 `contextvars.ContextVar`（线程/协程局部，可嵌套），`current_security_context()` 返回 `None`
   表示宿主上下文。
3. **策略**（`PermissionPolicy`）：
   - `kind == "official"` 或 `allow_all=True` → 生效权限为 `*`（兼容内置官方包）；
   - `third-party` → 仅清单 `permissions` 声明 + 宿主 `trusted_permissions`；
   - `dev_mode` 只写入元数据，**不自动提权**；
   - 清单里非法权限名在策略层只告警不授予（fail-safe）。
4. **校验入口**：`require_permission(permission)` —— 宿主上下文直接放行；插件上下文具备则放行，
   不足时先通知全部越权审计回调（`register_permission_audit_hook`），写告警日志，再抛
   `PluginPermissionError`（`code = "XADM-PKG-410"`）。`permission_guard(permission)` 是其 `with` 形态。
   审计回调自身异常只记日志，不影响拒绝主流程。
5. **拒绝路径**：`PluginContext` 的受控注册面（`provide_service` / `register_extension` /
   `define_extension_point` / `on_event` / `provide_capability` / `emit_event` /
   `register_lifecycle_hook` / `execute_remote`）一律进入 `security_scope(self.security_context)` 后校验对应权限。
   非受控调用（`resolve_service` / `scope` / `execute` 内用户函数）不额外提权。

### 3.5 运行时托管与 watcher

- **根目录**：显式 `root` 参数 > 环境变量 `XADMIN_PLUGIN_RUNTIME_DIR` > `<PROJECT_DIR>/plugins_runtime`
  （`PROJECT_DIR` 缺失回退当前工作目录）。
- **状态文件**：`<root>/.runtime-state.json`，只保存启用意图 `{"enabled": ["id", ...]}`；
  临时文件 + `fsync` + `os.replace` 原子写；缺失/损坏/形状非法回退空；未知 id 保留不删。
- **`discover()`**：扫描根目录非隐藏子目录（每目录须含 `xadmin.json`），按依赖拓扑序排列；
  非法清单与依赖问题记入 `problems`，不抛异常。
- **`sync()`**：按拓扑序对账管理器与状态文件——注册新插件；版本或路径变化调用 `update`；
  未启用则停用并卸载；启用则 `load` / `enable`（`failed` 先 `load` 再 `enable`）；磁盘已删除的插件
  从管理器移除。存在阻塞问题（`XADM-PKG-103/201/202/203/206/207`）的插件被停用并报错，
  其余插件继续；单个插件同步失败隔离记录。
- **启用 / 禁用 / 重载**：先写状态文件再 `sync()`；若结果不符合预期则回滚状态文件并重新同步。
  `reload` 对未注册插件先 `sync()`；失败由管理器回滚旧版本。
- **归档安装 / 升级**：`verify_archive`（条目安全 / 校验和 / sbom / 清单 / 可选 Ed25519 签名）→
  临时目录解包（路径穿越防护）→ 清单宿主/SDK 兼容校验 → 原子替换 `<root>/<package_id>/`
  （旧目录先改名备份，成功后清理）。任何前置失败不触碰目标目录。
  `install` 目标已存在且未 `--force` / `overwrite` → `XADM-PKG-409`；
  `upgrade` 默认覆盖并保留启用状态：版本变化由 `sync()` 触发管理器 `update`，同版本重装触发 `reload`。
- **文件轮询**：`start_watcher(interval=1.0, *, jitter_ratio=None)` 启动后台 daemon 线程 `RuntimeWatcher`
  （`Event.wait(interval * (1 + uniform(-ratio, +ratio)))`）；`jitter_ratio` 缺省读
  `XADMIN_PLUGIN_RUNTIME_WATCH_JITTER`（默认 `0.1`，每轮 ±10%；`0` 关闭；非法值回落默认，范围 `0~1`）错开多进程扫描时刻。
  比较根目录快照（忽略 `__pycache__` / `.git` / `node_modules` / `*.pyc` / `*.pyo` / `.DS_Store` / 符号链接），
  有变化时 `reload_changed()`：`sync()` 后对已存在且变更的插件调用 `reload`、移除已删插件；单个失败隔离并计入 `failures`。
  `stop_watcher()` 以 `Event` 及时退出并 `join`；每次启动 / `reset_watch_stats()` 清零统计。
- **watcher 可观测**：`health()`（`watching` + `watcher`）与 `status(id)`（`watcher`）输出统计：`interval` /
  `jitter_ratio` / `started_at` / `stopped_at` / `last_poll_at` / `last_change_at` / `polls` / `changes` /
  `reloads` / `syncs` / `failures` / `last_error` / `watcher_alive` / `watcher_threads`。多进程共享同一 root 与状态文件时
  各自独立 watcher，最终收敛到一致状态（`--workers` 浸泡：3 进程 60 秒 `cycles=1032`、0 失败、全部收敛、无泄漏；
  单进程 1 秒轮询 120 秒 `cycles=85`）。
- **启动期接入**：`DevtoolsConfig.ready()` 调用 `maybe_start_runtime_watch()`；**默认开启**（`XADMIN_PLUGIN_RUNTIME_WATCH=0/false/no/off`
  关闭）、非 pytest、非命令跳过清单（`migrate` / `test` / `xadmin` / `load_init_json` 等）时执行 `sync()` + `start_watcher()`，
  并登记 `atexit` 停止线程；任何启动期异常只记日志，不阻断宿主启动。

## 四、安全边界与已知限制

> 边界、验证结论与遗留待办见 [plugin-limitations-and-roadmap.md](../guide/plugin-limitations-and-roadmap.md)。

| 边界 / 限制 | 说明 |
| --- | --- |
| 进程内超时不能强杀线程 | 超时 `cancel()` 并立即返回，Python 线程无法强制终止；并发名额在任务真正结束时归还 |
| 子进程硬超时与平台限制 | 一次性 `SubprocessSandbox` 超时 `kill` 回收；持久 worker 超时 POSIX 按进程组 `SIGKILL`，非 POSIX 仅 `proc.kill()`；资源限制 best-effort（POSIX `RLIMIT_AS` / `RLIMIT_CPU`，0 不设） |
| 子进程模式下的回调 | 清单 `sandbox.mode` 为 `subprocess` 时，运行时管理器**不在进程内导入** `plugin.py`；`on_load`/`on_enable`/`on_disable`/`on_unload`/`handle_hook` 经**持久 worker**执行（同启用周期复用进程 / 模块状态，`disable` / `unload` 关闭，再次 `enable` 新 `generation` / `pid`），超时强杀、POSIX 资源限制生效；`register(ctx)` 不调用且不支持宿主 `PluginContext` 注册面，需注册能力用 `inprocess` |
| 快照与临时目录 | 快照含插件根全部常规文件（`.py` 文本 + 资源 bytes；单文件 2 MB / 1000 个 / 总 16 MB 上限；跳过隐藏 / 缓存 / 符号链接 / 快照目录）；物化到独立临时目录（不写入插件源码目录），成功切换 / 卸载清理 |
| 官方包隐式权限 | `kind == "official"` 策略层授予 `*`；第三方包仅清单 `permissions` + 宿主 `trusted_permissions` |
| 权限拒绝 | fail-closed：`XADM-PKG-410`；宿主上下文直接放行；`dev_mode` 不自动提权 |
| 清单校验 | 登记 / 加载 / 热更新 / 归档安装前均校验清单（含 `permissions` / `sandbox`）；未知字段拒收（`XADM-PKG-102`） |
| 归档与签名 | `.xadminpkg` 安装前校验条目路径安全、sbom/校验和、清单兼容与可选 Ed25519 签名；解包写入临时目录后原子替换，失败不破坏旧目录 |
| 启动期热加载默认开启 | watcher 为 daemon 线程（1s 轮询 + ±10% 抖动），`atexit` 停止；`XADMIN_PLUGIN_RUNTIME_WATCH=0` 可关闭，pytest 与管理命令自动跳过 |
| 状态文件容错 | 损坏 / 缺失回退空启用列表；写入失败返回 `XADM-PKG-409` 并回滚；未知 id 保留 |
| 前端 runtime 扩展 | 清单严格白名单、安全相对路径、同源 URL、SHA-256 校验和；热重载失败保留旧版本；同 id 串行；外部 `options.signal` / 卸载 / 重置取消返回 `XADM-EXT-009` 且无副作用、取消不堵塞队列 |

## 五、兼容性与版本策略

1. **SDK 稳定面只增不删**：新增能力先进入 `common.plugin_sdk`，`xadmin.sdk` 同步收录；
   废弃保留至少两个小版本的过渡期。`PLUGIN_SDK_VERSION`（当前 `1`）仅在破坏性变更（改名/语义变化/移除）
   时递增；常规新增不递增。
2. **扩展点版本兼容**：扩展点与贡献均带版本（默认 `1`，格式 `^\d+(?:\.\d+)*$`），主版本一致即兼容；
   主版本不一致时，注册方须为旧主版本登记 `register_adapter` 适配器，否则贡献登记被拒；
   `define_alias` 支持旧点 id 迁移；`define(..., replace=True)` 重定义点时会按新版本重新绑定既有贡献。
3. **清单向后兼容**：schemaVersion 2 不变；`permissions`（非空时输出）与 `sandbox`（仅非默认字段时稀疏输出）
   为可选扩展，既有清单的反序列化/序列化往返结果不变；未知字段仍拒收。
4. **生命周期与状态兼容**：`PluginStatus.to_dict()` 输出稳定字段（`package_id/version/state/path/module_name/
   module_path/loaded_at/last_error/restart_count/mode/permissions/sandbox/metadata/callbacks/worker`）；新增字段只增不删。
   `SubprocessSandbox.execute` / `SandboxManager.execute_subprocess` 仅追加可选关键字参数
   （`module_file` / `module_source` / `module_root` / `adapt_arity`），旧调用形态与返回值语义不变。
5. **前端协议**：runtime 扩展错误码 `XADM-EXT-001~009` 与清单 `schemaVersion: 1` 协议保持不变（`009` 为卸载 / 重置 / 外部
   `options.signal` 触发的取消）；动态扩展点贡献主版本兼容规则与后端一致（`apiVersion ?? version`，缺省 `1`）。
6. **独立分发包位置**：后端 `xadmin-cli`（`packages/xadmin-cli`，唯一声明 `xadmin` console script，实现仍在
   `xadmin-devtools`）、`xadmin-common`、官方 app 均为 uv 工作区成员；前端 `@xadmin/sdk` 分发包在
   `xadmin-client/packages/xadmin-sdk/`（`pnpm build:sdk` 生成入口与 `dist/`，`pnpm check:sdk` 门禁）。

## 六、参考

- 决策记录：[ADR-109 生产级插件运行时框架](../adr/ADR-109-plugin-runtime-framework.md)
- 三步接入指南：[plugin-quickstart.md](../guide/plugin-quickstart.md)
- 完整 API 参考：[plugin-api-reference.md](../guide/plugin-api-reference.md)
- 二开插件机制（契约 / 模块 / 种子 / 发行预设）：[plugin-development.md](../guide/plugin-development.md)
- 15 分钟插件全流程：[plugin-15min.md](../guide/plugin-15min.md)
- 内核包布局与宿主接线：[kernel-package.md](kernel-package.md)
- 可运行示例：`examples/plugins/xadmin-runtime-plugin/README.md`、`examples/plugins/xadmin-demo-plugin/README.md`
