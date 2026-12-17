# 插件运行时生命周期、沙箱与托管（流程细节）

> 从 [plugin-framework.md](plugin-framework.md) 拆出的**关键流程细节页**：生命周期状态机与各阶段动作、
> 沙箱执行与降级语义、`subprocess` 持久 worker、运行时托管与 watcher。
> 分层架构、扩展点调用、权限策略与兼容策略仍见 [plugin-framework.md](plugin-framework.md)；
> 边界与遗留待办见 [plugin-limitations-and-roadmap.md](../guide/plugin-limitations-and-roadmap.md) 与
> [plugin-verification-and-roadmap.md](../guide/plugin-verification-and-roadmap.md)；
> 全量签名见 [plugin-api-reference.md](../guide/plugin-api-reference.md) 与
> [plugin-api-reference-lifecycle.md](../guide/plugin-api-reference-lifecycle.md)。

## 一、生命周期：发现 → 装载 → 启用 → 禁用 → 热更新/回滚 → 卸载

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

**并发与锁（`lifecycle_locks.py`）**：全局短锁只保护记录表 / 状态提交 / 审计回调等短临界区，**不在持锁时执行插件回调或生命周期通知**；每插件独立 `RLock` 串行同插件操作，不同插件互不阻塞（固定「单插件锁 → 全局锁」顺序）。

**各阶段动作**：

1. **发现**：扫描运行时根子目录 `xadmin.json`（`load_package_manifest` + `validate_package_manifest`）→ `resolve_plugin_order` 拓扑序；非法清单记问题不阻断其它插件。
2. **登记**：校验清单（宿主 + SDK 版本）构造 `PluginDescriptor`，初始 `discovered`；重复 id 抛 `PluginRegistrationError`（`XADM-PKG-201`）。
3. **装载**：`disabled → loaded` 仅恢复状态，`failed → loaded` 先清理；解析入口（3.1.1）；`subprocess` 仅 AST 预检；创建 `PluginContext`、执行 `on_load`（subprocess 经持久 worker，可声明代理）；成功后固化快照并刷新 `callbacks`、启动 worker 写 `status.worker`；失败置 `failed`。
4. **启用**：`discovered` 先 `load`；`inprocess` 依次 `register(ctx)`、`on_enable(ctx)`；`subprocess` 跳 `register`，复用 / 启动 worker 后 `on_enable`（声明合并注册代理）；失败置 `failed`。
5. **禁用**：`on_disable(ctx)`（异常隔离）+ `context.cleanup()` 逆序撤销（含子进程代理）；`subprocess` worker 优雅关闭保留句柄；状态 `disabled`。
6. **卸载**：`on_unload(ctx)` → `context.cleanup()` → 关闭并丢弃 worker → 移除生成模块及私有辅助模块 → 清理快照临时目录；回 `discovered`、`callbacks` 清空。**卸载默认不清插件 JSON 存储**（`RuntimePluginRecord`），清理需显式 `context.storage.clear(collection)` 或宿主策略。
7. **热重载 / 热更新**：校验新清单（id 不变）→ **先暂存再切换**：固化旧版本插件根常规文件（上限 2 MB / 1000 个 / 总 16 MB），`subprocess` 先物化旧快照；新版本完成导入 / AST 预检后清理旧上下文 / 模块 / worker 并装配（原 `enabled` 再 `register` + `on_enable`）；失败清理新产物并物化快照回滚，回滚再失败才置 `failed`；成功保留原状态、`restart_count += 1` 并刷新描述符 / 状态 / 回调 / 快照。

**受控注册面（`PluginContext`）**：`inprocess` 插件可 `register_route(pattern, handler, ...)`（权限 `route.register`，写进程级 `RuntimeRouteRegistry`，`cleanup()` 按对象身份 `discard`）、`register_menu` / `register_menu_provider`（权限 `extension.register`，登记 `core.menu.provider`，自动分配 `<package_id>.menu[.N]`）、`translate(key, ...)`（读 `locales/<lang>.json`，无需权限，延迟缓存 `PackageTranslator`，`cleanup()` 不清）与 `storage`（`PluginStorage`，读 `data.read` / 写 `data.write`，`cleanup()` 不清数据；详见 [plugin-api-reference-lifecycle.md](../guide/plugin-api-reference-lifecycle.md) §六）；`subprocess` 插件走声明式代理与 `xadmin_host`（含 `register_menu` / `register_route` 代理），不提供 `PluginContext` 对象与本地 DI 服务注册面。清单 `runtime.seeds` 在 `load` / `enable` / 热更新 / 回滚回调前由宿主幂等灌入存储。

**生命周期广播（每次转换，全部故障隔离）**：

| 观测面 | 载荷 / 调用 | 失败处理 |
| --- | --- | --- |
| 扩展点 `core.lifecycle.hook` | `provider(payload)`，`error_policy="isolate"` | 日志，不阻断迁移 |
| 插件自身 `handle_hook(event, payload)` | 权限作用域 + 沙箱执行 | 日志，不阻断迁移 |
| 管理器审计回调 | `manager.register_lifecycle_audit_hook(cb)` | 逐项隔离 |
| 领域事件 `core.plugin.lifecycle` | `version="1"`、`source="xadmin"` | 日志，不阻断迁移 |

载荷：`{"hook": "<动作>", "package_id": "...", "version": "...", "state": "<状态>"}`（失败附 `"error"`；`hook` 取 `load` / `enable` / `disable` / `unload` / `failed` / `reload` / `update`）。

**3.1.1 插件入口 `plugin.py` 查找顺序**：

查找序：① 描述符显式 `module`（缺失抛 `PluginLoadError(stage="resolve")`）→ ② `<root>/plugin.py` → ③ `<root>/<package-id>/plugin.py` → ④ `<root>/<backend.apps[0]>/plugin.py`；均无返回 `None`（声明式插件以空上下文 load / enable）。
导入使用唯一 generation 名 `_xadmin_runtime_plugin_<safe_id>_<generation>`，由 `PluginImportContext` 在**私有命名空间** `compile + exec` 为独立 package（不写 `.pyc`）：自定义 `__import__` 优先解析入口目录 / 插件根绝对导入；**不改全局 `sys.path` / `sys.meta_path`**，同名顶层模块不共享 `sys.modules`；卸载 / 重载 / 失败按前缀清理；残余边界：`importlib.import_module(...)` 仍走宿主导入。

## 二、沙箱执行与降级语义

| 维度 | `InProcessSandbox` | `SubprocessSandbox`（一次性） |
| --- | --- | --- |
| 隔离方式 | 有界 daemon 线程池（按 `maxConcurrency` 懒扩容），共享进程内存 | `sys.executable` 启动 `sandbox_worker.py`，stdin/stdout JSON |
| 超时 | `Future.result(timeout)`；超时 `cancel()` 并立即返回，**无法强杀线程** | `proc.communicate(timeout)`；超时 `kill()` 并回收 |
| 并发上限 | 非阻塞并发闸门，满则拒绝（`busy`） | 同左 |
| 资源限制 | 无 | 可选 `memoryMb`（`RLIMIT_AS`）/ `cpuSeconds`（`RLIMIT_CPU`），POSIX 且设置成功才生效 |
| 调用约定 | `fn(*args, **kwargs)` | `target="module:function"`（支持 `Class.method`），`payload` 或 `args`/`kwargs`；返回值须 JSON 可序列化，否则 `str` |
| 统计 | `stats()` 含 `executed/succeeded/failed/timed_out/circuit_open/busy/degraded` | 同左；持久 worker 回调经 `record_subprocess_result` 计入统计 / 熔断 |

**熔断器**（`CircuitBreaker`，按 `key`；管理器按 `plugin_id` 分键）：`closed` →（连续失败达 `threshold`）→ `open` →（经 `reset_ms`）→ `half_open`（放行一次试探）→ 成功回 `closed`，试探失败回 `open` 并重新计时。

**降级语义**（两层一致）：正常 `ok=True, degraded=False`；异常 `ok=False`；超时 `ok=False, timed_out=True`；熔断打开 `ok=False, degraded=True, circuit_open=True`；并发已满 `ok=False, degraded=True`；任一失败提供 `fallback` 则 `ok=True, value=fallback, degraded=True` 并保留原因字段。

**子进程协议扩展（源码加载）**：请求可选 `moduleFile` / `moduleSource` / `moduleRoot`；一次性 `sandbox_worker.py` 把入口以独立 package 载入（禁用 `.pyc`），`adaptArity=true` 适配无参回调；生命周期回调使用**持久 worker**。

**`sandbox.mode="subprocess"` 插件运行模式（持久 worker）**：

- **契约**：源码永不导入宿主（仅 AST 预检）；入口仅 `on_load` / `on_enable` / `on_disable` / `on_unload` / `handle_hook`，`register(ctx)` 不调用、无 `PluginContext` 对象（外部调用可经 `execute_remote`，需 `sandbox.spawn`）。**声明式 Host 代理**：`on_load` / `on_enable` 返回 `extensions` / `capabilities` / `events`（`[{"event","handler","priority"}]`）声明，宿主按清单权限校验后注册代理（`extension.register` / `capability.register` / `event.subscribe`），调用经 worker `invoke` 执行入口顶层函数（受 `timeoutMs` 约束；参数 / 返回值须 JSON 可序列化，`context` 被丢弃；事件 handler 收 `{name,payload,version,source}` 字典）；`on_disable` / `unload` 逆序撤销；服务注册面仍需 `inprocess`。
- **持久 worker**：每启用周期一条 JSON lines RPC 通道（`load`/`call`/`invoke`/`shutdown`）；`load` 保留模块对象跨回调复用（stdout 重定向 stderr）；`disable` / `unload` 优雅关闭，再次 `enable` 新 worker（`restarts = generation - 1`）；`reload` / `update` 装配新 worker、失败回滚旧快照 worker。**反向 Host API 帧**：worker 内 `import xadmin_host` 可发 `{"type":"host_call","id","method","params"}`，宿主 `_wait_response` 拦截并回写 `{"id","ok","value"/"error"}`（沿用原超时预算），支持 `emit_event` / `register_extension` / `provide_capability` / `register_menu` / `register_route` / `get_config` / `host_call`；`register_route` 以宿主代理视图把请求序列化为字典 payload 调 worker 顶层函数并解析 `{status, body, headers, content_type, body_encoding?}` 响应，失败返回 502 JSON；同 worker 重入调用立即失败（防协议错乱），worker 侧禁止直接 `import common.*`。
- **超时与崩溃**：每次 RPC 受 `timeoutMs` 硬超时；POSIX `start_new_session=True` + 超时 `os.killpg(pid, SIGKILL)`（非 POSIX 仅 `proc.kill()`，孙进程不保证回收且 `rlimit` 跳过）；崩溃 / 非法 JSON / 响应 id 失配 / 启动失败转失败结果或 `PluginLoadError`；生命周期层按 `load` / `enable` 失败置 `failed`、`disable` / `unload` 失败写 `last_error`、`handle_hook` 失败只告警；POSIX 资源限制在 `load` 时 best-effort 施加。
- **回调签名与状态**：`on_*` 收只读 JSON 上下文或无参（`adapt_arity=True`）；`handle_hook(event, payload)`；返回值须 JSON 可序列化（否则 `str`）。热切换前物化旧快照，旧回调 / 回滚 worker 以快照目录为根；状态 `mode="subprocess"`、`module_name=""`、`module_path` 指向入口（回滚指向快照入口）、`callbacks` 为 AST 顶层回调名；`PluginStatus.worker = {mode:"persistent", active, alive, pid, generation, restarts, exit_code, callbacks}`（默认 `{}`）。

**选择建议**：需注册扩展点 / 服务 / 能力、持有内存态或高频回调选 `inprocess`；不受信代码、需硬超时强杀或崩溃隔离选 `subprocess`。

## 三、运行时托管与 watcher

- **根目录**：显式 `root` > `XADMIN_PLUGIN_RUNTIME_DIR` > `<PROJECT_DIR>/plugins_runtime`。
- **状态后端**：直接构造 `RuntimePluginHost` 默认 `file`；`get_runtime_host()` / `xadmin runtime` 用 `auto`（`XADMIN_PLUGIN_RUNTIME_STATE_BACKEND` 取 `file`/`db`/`auto`，非法回落 `auto`；`auto` 探测连接与状态表，可用选 `db` 否则文件；显式 `db` 不可用抛 `RuntimeError`）。
- **文件状态**：`<root>/.runtime-state.json` 保存启用意图；临时文件 + `fsync` + `os.replace` 原子写，损坏 / 缺失回退空，未知 id 保留；读改写经 `state_lock(root)`（`.runtime-state.lock`，POSIX `flock`）串行合并，无 `fcntl` 降级无锁。
- **DB 控制面与代次**：`RuntimePluginState`（每插件意图 + 行代次，停用不删行）与 `RuntimePluginControl`（`pk=1`、全局代次、`leader_id`、`lease_expires_at`、`state_imported`）；`db_update_state` 锁控制行按差异写并递增代次；`sync()` 载荷含 `generation` / `state_backend` / `state_imported` / `migrated_from_file`，DB 后端 `list` / `status` 用 DB 期望状态（`db_enabled_map()` 批量查询），`reload_changed()` 按代次收敛。首次启用 DB 控制面时 `import_file_state` / `ensure_file_state_imported` 一次性导入存量 `.runtime-state.json`（`state_imported`；DB 已有行且非 `force` 不覆盖；缺失 / 损坏只置标记）。
- **单写者租约锁**：`control_plane_lock(owner, lease_seconds=300, timeout=10.0, required=False, renew_interval=None)` 用控制行 `leader_id` + `lease_expires_at`（短事务持行锁，同线程同 owner 可重入；`lease_seconds` 支持小数秒，下限 `0.05`），忙时 `ControlPlaneBusyError`（`XADM-PKG-409`）；DB 不可用默认 no-op（`required=True` 抛 `RuntimeError`）。获取后启动 daemon 续租线程 `xadmin-plugin-runtime-lease-renewer`（间隔缺省 `max(lease_seconds/3, 0.05)`），退出 stop + join 并仅释放自己的租约；进程退出 / 强杀后到期自动失效，续租异常只告警。`install_archive` / `upgrade_archive`、`package install|upgrade|remove|purge`（非 dry-run）接入，dry-run 不取锁。
- **`discover()`**：扫描根目录非隐藏子目录（须含 `xadmin.json`），按依赖拓扑序排列；非法清单与依赖问题记 `problems` 不抛异常。
- **`sync()`**：按拓扑序对账管理器与状态后端——注册新插件；版本或路径变化 `update`；未启用停用并卸载；启用则 `load` / `enable`（`failed` 先 `load`）；已删插件移除。阻塞问题停用并报错，其余继续；单个失败隔离。
- **启用 / 禁用 / 重载 / 回滚**：file 后端在状态锁内读改写，DB 后端走 `db_update_state`，再 `sync()`；结果不符预期按后端只撤销本次意图并重同步；`reload` 未注册先 `sync()`，失败由管理器回滚；`rollback(plugin_id)` 把 `<root>/.history/<package_id>/` 最新历史版本换回 `<root>/<package_id>` 并 `sync()`（保留启用状态；同步失败尝试换回原版本并返回 `XADM-PKG-409`；无历史 `XADM-PKG-409`、未知插件 `XADM-PKG-301`），经 `control_plane_lock` 与安装串行并写审计（`action="rollback"`）。
- **归档安装 / 升级**：`verify_archive_with_trust`（条目安全 / 校验和 / sbom / 清单 / Ed25519 签名；优先 `--key`，否则可信公钥目录；策略缺省由 `package_signature_policy()` 解析——生产语义默认 `signed-only`，显式 `XADMIN_PACKAGE_SIGNATURE_POLICY=allow-unsigned` 或 Django `DEBUG`/`DEBUG_DEV`/pytest 放行未签名，详见 [plugin-api-reference-cli.md](../guide/plugin-api-reference-cli.md)）→ 临时目录解包 → 清单兼容校验 → 原子替换 `<root>/<package_id>/`（旧版本移入 `<root>/.history/<package_id>/<时间戳-版本>/`，每个插件保留最近 2 份；隐藏目录不参与扫描 / 快照）；前置失败不触碰目标目录。`install` 已存在且未 `--force` → `XADM-PKG-409`；`upgrade` 覆盖并保留启用状态（版本变化 `update`、同版本重装 `reload`）；记录审计。CLI 支持 `--trusted-keys` / `--signature-policy`；HTTP 自动传入可信公钥与策略（不接受本地路径）。
- **文件轮询**：`start_watcher(interval=1.0, *, jitter_ratio=None)` 启动 daemon 线程 `RuntimeWatcher`（`Event.wait(interval * (1 + uniform(-ratio, +ratio)))`）；`jitter_ratio` 缺省读 `XADMIN_PLUGIN_RUNTIME_WATCH_JITTER`（默认 `0.1`，`0` 关闭，范围 `0~1`）。比较根目录快照（忽略缓存 / `.git` / `node_modules` / `.DS_Store` / 符号链接），变化时 `reload_changed()`：`sync()` 后重载变更插件、移除已删插件，单个失败隔离计入 `failures`；`stop_watcher()` 退出并 `join`。
- **watcher 可观测**：`health()` / `status(id)` 输出 `watcher` 统计（见 CLI 参考）。多进程共享 root 各自 watcher 收敛（3 进程 60 秒 `cycles=1032`、0 失败、无泄漏；单进程 120 秒 `cycles=85`）；DB 控制面按全局代次收敛，写操作经租约锁互斥。
- **进程角色门控与审计**：`process_role(argv=None)` 按 `XADMIN_PROCESS_ROLE`（`web`/`worker`/`beat`/`cli`/`test`）或 argv 识别角色；`maybe_start_runtime_watch()` 仅 `web` 角色执行 `sync()` + `start_watcher()`。`DevtoolsConfig.ready()` 在非 `test`/`cli` 角色注册审计钩子（幂等）把生命周期转换写入 `OperationLog`（`module="plugin:lifecycle"`，异常只告警）；ops / archive 返回前记录审计摘要。
- **启动期接入**：`DevtoolsConfig.ready()` 调用 `maybe_start_runtime_watch()`；**默认开启**（`XADMIN_PLUGIN_RUNTIME_WATCH=0/false/no/off` 关闭），仅 `web` 角色且不在 pytest / 跳过清单时执行并登记 `atexit` 停止线程；异常不阻断启动。

## 四、参考

- 架构与边界：[plugin-framework.md](plugin-framework.md)、[plugin-limitations-and-roadmap.md](../guide/plugin-limitations-and-roadmap.md)
- 签名与字段：[plugin-api-reference.md](../guide/plugin-api-reference.md)、[plugin-api-reference-lifecycle.md](../guide/plugin-api-reference-lifecycle.md)、[plugin-api-reference-cli.md](../guide/plugin-api-reference-cli.md)
- 决策记录：[ADR-109](../adr/ADR-109-plugin-runtime-framework.md)
