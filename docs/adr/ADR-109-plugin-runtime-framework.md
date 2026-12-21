# ADR-109：生产级插件运行时框架（DI / 扩展点 / 沙箱 / 权限 / 生命周期）

- 状态：**已接受**
- 日期：2026-12-17
- 关联：[架构插件化评估与演进路线-2026.12.md](../plans/架构插件化评估与演进路线-2026.12.md)、
  [ADR-104](ADR-104-package-module-architecture.md)（统一包/模块架构）、
  [ADR-105](ADR-105-unified-manifest-and-compatibility.md)（统一清单与兼容策略）、
  [ADR-108](ADR-108-seed-declaration-and-package-data-retention.md)（数据保留语义）

## 一、背景

插件化 Phase 0~4 已交付统一清单、Package Runtime、契约/能力注册表、事件、离线包与安装器链路，
但面向第三方开发者的「运行时框架」仍有五处缺口：缺少依赖注入容器、缺少多贡献扩展点模型、
缺少进程内/子进程沙箱与熔断降级、缺少声明式权限上下文、以及缺少不重启主进程的插件生命周期
（热加载/热卸载/热更新）。同时既有 `xadmin package` 命令覆盖安装/升级/卸载，但没有统一的
运行时管理器与调试工具链，插件异常缺少统一的隔离与降级边界。

## 二、决策

### D1 内核五层核心模块（`common/core/plugin/`）

| 模块 | 职责 | 关键能力 |
| --- | --- | --- |
| `container` | 依赖注入体系 | singleton/transient/scoped 生命周期、自动注入、循环依赖检测、`override` 热替换、scope 逆序释放 |
| `extension_points` / `standard_points` | 扩展点定义与标准目录 | 动态 `define/register/unregister`、优先级排序、主版本兼容适配、异常隔离、`call/call_first/chain`、`core.lifecycle.hook` 等标准扩展点 |
| `sandbox*` | 隔离与稳定性 | 进程内超时/并发闸门/熔断/fallback 降级；子进程 JSON 协议硬超时 kill 与 POSIX 资源限制；统计与健康快照 |
| `permissions` | 权限管控体系 | `PluginSecurityContext`、`PermissionPolicy`（official 隐式全量 / third-party 按清单声明）、通配符匹配、contextvars 作用域、审计回调、`XADM-PKG-410` |
| `dependencies` / `context` / `lifecycle` | 生命周期与运行时 | 依赖拓扑求解与循环/缺失/版本问题报告；`PluginContext` 注册作用域与自动撤销；状态机与热加载/热卸载/热更新、失败回滚 |

所有能力经 `common.core.plugin`、`common.plugin_sdk`、`xadmin.sdk` 稳定面暴露；插件作者不需要
了解内核实现路径。模块拆分遵守单文件 ≤500 行、单函数有效代码 ≤100 行的行数门禁。

### D2 扩展点与依赖注入

1. 依赖注入容器用于宿主与插件服务装配：支持按类型注解/参数名自动注入、显式依赖、作用域与
   释放；插件上下文持有**插件本地** `ServiceContainer`，卸载时统一释放，避免污染全局容器。
2. 扩展点与能力（Capability）分工：Capability 表达「单提供方 SPI」（通知渠道/AI 动作/审批渲染器），
   扩展点表达「多贡献、可排序、可版本兼容」的挂点（生命周期钩子、搜索提供方、导出格式器、
   认证策略、菜单提供方、HTTP 拦截器、标准 SPI 目录）。
3. 扩展点注册要求点已定义、贡献 id 唯一、provider 可调用；主版本不匹配时仅当注册了兼容适配器
   才允许登记，保证旧版本插件在框架升级后仍可运行。
4. 扩展点调用默认异常隔离并返回 `ExtensionCallReport`（结果/失败/降级/跳过），支持接入沙箱执行器。

### D3 沙箱、权限与稳定性

1. `SandboxPolicy` 可由清单 `sandbox` 字段声明（mode/timeoutMs/maxConcurrency/circuitBreakerThreshold/
   resetMs/memoryMb/cpuSeconds），默认 `inprocess`；需要强隔离/硬超时的插件使用 `subprocess`。
2. 熔断器按插件键记录连续失败，达到阈值打开并返回降级结果；提供 fallback 时返回 fallback 并保留
   降级原因；单个插件异常/超时不会向外传播到宿主主流程。
3. 插件权限上下文采用 fail-closed：无上下文（宿主调用）放行；插件上下文按清单 `permissions` 声明
   与信任等级判定，支持 `*`/`prefix.*` 通配；拒绝时记录日志、触发审计回调并抛出 `XADM-PKG-410`。
4. 子进程沙箱以 JSON stdin/stdout 协议执行 `module:function`，透传 `PYTHONPATH`，超时直接 kill 并
   回收，不遗留子进程；非 POSIX 或受限环境安静跳过资源限制。

### D4 清单 schemaVersion 2 向后兼容扩展

新增顶层可选字段 `permissions`（字符串数组，权限名合法且不得重复）与 `sandbox`（对象，字段严格
白名单、正整数/非负整数校验）。默认空 `permissions` 与默认 `SandboxDeclaration` 在序列化时省略，
保证既有 18 个官方包清单与 `manifest_to_dict` 往返结果不变；未知字段仍拒收，问题码沿用
`XADM-PKG-102/103`。

### D5 生命周期管理与热更新

1. 状态机：`discovered → loaded → enabled ⇄ disabled → failed`（可重试/卸载回 `discovered`），
   非法迁移 fail-fast 并给出当前/目标状态。
2. 插件运行时入口约定：`plugin.py`（或清单 `backend.apps` 对应目录）可选导出 `register(ctx)`、
   `on_load/on_enable/on_disable/on_unload` 与钩子处理函数；`PluginContext` 负责在权限作用域内
   注册服务/扩展点/事件/能力并跟踪撤销回调，卸载/禁用时逆序清理并释放本地容器。
3. `reload`/`update` 从磁盘重新加载新版本代码（唯一模块名避免缓存），成功保留原状态；失败时回滚
   到旧版本可用状态或标记 failed，且不影响管理器中的其他插件。
4. 生命周期转换向 `core.lifecycle.hook` 扩展点与 `core.plugin.lifecycle` 领域事件广播，钩子异常
   隔离；运行时管理器提供 `health()` 与 JSON 友好状态描述，供 CLI/管理端读取。

### D6 开发者体验

1. 统一 CLI 增加运行时管理与本地调试命令（`xadmin dev`、运行时 status/load/enable/disable/reload
   等），提供 `--json` 与退出码一致语义；脚手架支持模板选择（fullstack/backend/frontend/adapter/widget）
   并生成带权限与沙箱默认声明、类型注解的插件骨架。
2. 示例插件覆盖「运行时插件」形态（生命周期回调/扩展点/服务注册/热更新演示），与既有 CRUD 示例并存。
3. 文档新增框架架构、API 参考与三步接入指南，纳入 `docs/README.md` 索引；前端 runtime 扩展同步提供
   `reloadRuntimeExtension` 热更新与动态扩展点贡献（主版本兼容适配、异常隔离）。
4. 兼容承诺：SDK 稳定面只增不删；扩展点主版本通过适配器兼容旧贡献；旧清单无需改动即可加载。

## 三、后果

- 内核 `common/core/plugin/` 成为插件运行时唯一实现，不新增平行注册表；后续 SPI 可逐步迁入标准扩展点
  目录，既有 capability 注册保持兼容。
- 宿主接入（CLI/调试/管理 API）只消费运行时管理器与稳定 SDK，不直接访问内部辅助模块。
- 沙箱进程模式带来序列化与启动开销，默认关闭并仅用于不可信任/需硬超时的插件；进程内超时不能强杀线程，
  已在文档与测试中明确边界。

## 四、触发条件（命中后复审本 ADR）

- 需要跨进程共享扩展点状态、分布式热更新或多节点插件编排时，重新评估运行时模型；
- Python 运行时支持可强制终止的线程/隔离机制，或引入原生 WASM 沙箱时，复审沙箱实现；
- 需要公网插件市场、插件计费或远程签名信任升级时，复审分发与信任策略。

> 修订（2026-12-21）：上述触发条件中的「公网插件市场 / 插件计费」仍指**公共交易市场 / 在线支付 /
> 平台级账号体系**；管理员**自托管**插件市场见
> [ADR-112](ADR-112-self-hosted-plugin-market-and-source-protocol.md)（独立官方包 `xadmin-market`，
> 走 Django app 通道而非 runtime 插件），且不绕过本 ADR 的沙箱、权限上下文与授权账本。

## 五、后续修订（2026-12-17）

原决策正文与状态保持不变；下列实现调整按能力演进补充登记（细节以代码与各机制文档为准）：

- **信任模型**：清单自声明 `kind: "official"` 不再授予 `*`；改由宿主 `TrustResolver` 判定 `builtin` / `verified` / `unverified`，仅 `builtin`（`PROJECT_DIR` 官方清单扫描 + `XADMIN_OFFICIAL_PACKAGES`）或 `allow_all=True` 授予 `*`。
- **并发与多进程**：生命周期管理器改为全局短锁 + per-plugin 锁（不持全局锁执行回调 / 通知）；`DevtoolsConfig` 仅 `web` 角色启动 watcher（`XADMIN_PROCESS_ROLE`），状态文件读改写加 `.runtime-state.lock` 跨进程锁，生命周期与启停 / 归档操作写 `OperationLog`（`module="plugin:lifecycle"`）。
- **归档验签**：统一信任库 `trust_store`（可信公钥目录 `extensions/trusted_keys/*.pub` + 策略 `XADMIN_PACKAGE_SIGNATURE_POLICY`，未显式配置时按环境判定：pytest / `DEBUG` 为 `allow-unsigned`，生产与独立脚本默认 `signed-only`，`signed-only` 拒绝未签名）；CLI 与 HTTP 均走可信公钥与策略（`--key` 保持兼容）。
- **扩展点与子进程**：`ExtensionPointSpec.stability` 分级（仅 `core.lifecycle.hook` 为 `stable`，其余 8 个 `experimental`）；新增 `ExtensionHub` 统一门面；subprocess 插件可经 `on_load` / `on_enable` 返回 `extensions` / `capabilities` / `events` 声明宿主代理（`invoke` 调用；事件订阅需 `event.subscribe` 权限），仍不调用 `register(ctx)`。
- **前端**：`hostVersion` 改构建注入 `__XADMIN_HOST_VERSION__`；`VITE_RUNTIME_EXTENSIONS` 默认开启（仅显式 `"0"` / `"false"` 关闭）。

## 六、触发约定（2026-12-19 修订）

控制面能力（代次、授权账本、按包重载标记）与执行者是分开的：**CLI / 管理动作只写控制面，
运行中的服务由 watcher 轮询比较控制面代次后收敛**。缺的从来不是部件，而是「谁在什么时候触发它」。

| 变化 | 写侧（推进什么） | 读侧（谁收敛、怎么收敛） |
|---|---|---|
| 启用 / 禁用、归档升级回滚 | 全局代次 `RuntimePluginControl.generation`（`db_update_state` / `bump_control_generation`） | `web` 角色 watcher 每轮 `reload_changed()` 比较全局代次 → `sync()` |
| 授权 / 撤权 / inprocess 授权与撤销 | 权限代次 `RuntimePluginControl.permission_generation` + 该包状态行 / 安装记录的权限代次（`bump_permission_generation`） | 同一轮比较权限代次 → `sync()`：**只热重载受影响的已启用包**，不重复 `on_activate`；重载失败 / 被执行门禁拒绝即 fail-closed（停用卸载） |
| `xadmin runtime reload <id>` | 同上的权限代次（`request_package_reload`，按包重载标记） | 同上；不推进全局代次，不迫使所有进程做全量 `sync()` |
| 领域事件跨进程投递 | 出箱行上的订阅方进度（`delivered_handlers` / `failed_handlers`） | watcher 线程 + devtools 周期任务 `dispatch_event_outbox_job` 调 `maybe_dispatch_outbox()`；语义见 [plugin-limitations-and-roadmap.md](../guide/plugin-limitations-and-roadmap.md) §1.15 |

约定与边界：

1. **CLI 输出口径**：`runtime enable/disable/reload/rollback`、`package grant/revoke/inprocess-opt-in/out` 在
   CLI 进程内执行完即退出，输出里的状态是该进程视角；成功输出带 `server_apply="next-poll"`（JSON）
   与「运行中的服务将在下一个轮询周期生效」说明。常驻服务在**下一个轮询周期**（约 1 秒，±10% 抖动）
   生效；`XADMIN_PLUGIN_RUNTIME_WATCH=0` 或非 `web` 角色不轮询，需重启进程。
2. **两种状态后端都收敛**：启用意图可以在 `.runtime-state.json`（文件后端），但授权 / 重载标记始终走
   DB 控制面；文件后端在数据库可达时同样比较权限代次并按包对账。数据库不可达的纯文件部署没有控制面
   可比较——`reload` / 授权无法通知常驻服务，只能重启或等待运行时根下的文件变化。
3. **「已应用代次」由 `sync()` 维护**：`RuntimePluginHost.applied_generation` /
   `applied_permission_generation` 在一次 `sync()` 结束时推进；`sync()` 中途抛异常不推进，下一轮重试。
   单个包的重载失败不阻塞代次推进（该包已 fail-closed），重新授权会再次推进代次并恢复。
4. **启动接线顺序**：`DevtoolsConfig.ready()` 先完成存储后端、授权解析器、出箱 sink、审计钩子的接线，
   **最后**才 `maybe_start_runtime_watch()`（其内部 `sync()` 会加载启动时已启用的插件并执行回调）。
5. **进程内事件处理器经沙箱执行**：`ctx.on_event` 登记的是 `PluginContext.execute` 的代理（插件权限
   作用域 + 超时 / 并发 / 熔断），不在发布方线程与事务内执行；subprocess 插件的事件处理器是持久 worker
   代理，保持同线程直接调用（worker 的重入保护依赖它）。
