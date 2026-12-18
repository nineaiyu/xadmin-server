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

**激活回调与单写（`on_activate` / `on_deactivate`）**：`on_activate` / `on_deactivate` 不在状态机迁移内，而是由 `RuntimePluginManager.activate(package_id)` / `deactivate(package_id)` 作为旁路回调执行：仅对**已启用**且声明该回调的插件，在权限作用域与沙箱内运行；失败隔离（返回 `False`、写 `last_error`）且**不改变插件状态**。`RuntimePluginHost.sync()` 对已启用插件调用激活：**DB 后端**经 `claim_activation(package_id, generation)`（行锁事务比较 / 推进 `RuntimePluginState.activated_generation`）保证同一代次只有 leader（首个申领进程）执行 `on_activate`；非 leader 不记为本进程已激活；停用 / 移除时仅实际激活过的进程执行 `on_deactivate`，随后 `reset_activation`（`activated_generation=-1`）。**文件后端**仅单进程 / 开发语义：本进程内只激活一次，不跨进程单写。`sync()` 载荷增加 `activated` 列表。语义分工：`register` / `on_enable` / `on_disable` 保持进程本地、幂等、快速的注册 / 撤销动作；全局一次性副作用（写库、外部注册、一次性初始化）放 `on_activate` / `on_deactivate`。`enable()` 失败回滚仅在插件未真正启用时执行；`on_activate` 旁路失败不回滚已启用状态。

**各阶段动作**：

1. **发现**：扫描运行时根子目录 `xadmin.json`（`load_package_manifest` + `validate_package_manifest`）→ `resolve_plugin_order` 拓扑序；非法清单记问题不阻断其它插件。
2. **登记**：校验清单（宿主 + SDK 版本）构造 `PluginDescriptor`，初始 `discovered`；重复 id 抛 `PluginRegistrationError`（`XADM-PKG-201`）。
3. **装载**：`disabled → loaded` 仅恢复状态，`failed → loaded` 先清理；解析入口（3.1.1）；先执行权限策略 `execution_denial(manifest)`（严格模式下第三方须 `subprocess` + 实测隔离 `bwrap`/`wrapper`，或管理员逐包 `inprocess-opt-in`；`builtin` 放行；不满足抛 `PluginLoadError(stage="validate")`，不导入任何代码）；`subprocess` 仅 AST 预检；创建 `PluginContext`、执行 `on_load`（subprocess 经持久 worker，可声明代理）；成功后固化快照并刷新 `callbacks`、启动 worker 写 `status.worker`；失败置 `failed`。
4. **启用**：`discovered` 先 `load`；`inprocess` 依次 `register(ctx)`、`on_enable(ctx)`；`subprocess` 跳 `register`，复用 / 启动 worker 后 `on_enable`（声明合并注册代理）；失败置 `failed`。`on_activate` 不在 enable 内执行，由托管宿主经 `activate()` 旁路执行（见上）。
5. **禁用**：`on_disable(ctx)`（异常隔离）+ `context.cleanup()` 逆序撤销（含子进程代理）；`subprocess` worker 优雅关闭保留句柄；状态 `disabled`。`on_deactivate` 由托管宿主在停用 / 移除前经 `deactivate()` 执行。
6. **卸载**：`on_unload(ctx)` → `context.cleanup()` → 关闭并丢弃 worker → 移除生成模块及私有辅助模块 → 清理快照临时目录；回 `discovered`、`callbacks` 清空。**卸载默认不清插件 JSON 存储**（`RuntimePluginRecord`），清理需显式 `context.storage.clear(collection)` 或宿主策略。
7. **热重载 / 热更新**：校验新清单（id 不变）→ **先暂存再切换**：固化旧版本插件根常规文件（上限 2 MB / 1000 个 / 总 16 MB），`subprocess` 先物化旧快照；新版本完成导入 / AST 预检后清理旧上下文 / 模块 / worker 并装配（原 `enabled` 再 `register` + `on_enable`）；失败清理新产物并物化快照回滚，回滚再失败才置 `failed`；成功保留原状态、`restart_count += 1` 并刷新描述符 / 状态 / 回调 / 快照。

**受控注册面（`PluginContext`）**：`inprocess` 插件可 `register_extension(point_id, ...)`（权限 `extension.register`；登记前经 `point_security.ensure_point_registration_allowed` 校验——`metadata.security.host_opt_in` 敏感点 `core.auth.policy` / `core.http.interceptor` 仅 `builtin`、`dev_mode=True` 或 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS` 放行，否则抛 `PluginPermissionError`（`XADM-PKG-410`）且无副作用；宿主直接 `ExtensionHub.register` 不受限）、`register_route(pattern, handler, ...)`（权限 `route.register`，pattern **必须**以宿主保留前缀 `^/api/xadmin-ext/<package_id>/` 开头否则 `RuntimeRouteError`，自动附加 `metadata["requires_auth"]=True`，写进程级 `RuntimeRouteRegistry`，`cleanup()` 按对象身份 `discard`）、`register_menu` / `register_menu_provider`（权限 `extension.register`，登记 `core.menu.provider`，自动分配 `<package_id>.menu[.N]`）、`translate(key, ...)`（读 `locales/<lang>.json`，无需权限，延迟缓存 `PackageTranslator`，`cleanup()` 不清）与 `storage`（`PluginStorage`，读 `data.read` / 写 `data.write`，`cleanup()` 不清数据；详见 [plugin-api-reference-lifecycle.md](../guide/plugin-api-reference-lifecycle.md) §六）；`subprocess` 插件走声明式代理与 `xadmin_host`（含 `register_menu` / `register_route` 代理，`register_extension` 经 `context.register_extension` 同受敏感点校验，`register_route` 同样强制保留前缀），不提供 `PluginContext` 对象与本地 DI 服务注册面。`RuntimePluginRouteMiddleware` 命中路由：`metadata.public=true`（须清单 `runtime.publicRoutes` 声明，且 `requires_auth=false`）直接放行；否则先校验 `request.user.is_authenticated`（未登录 401 JSON `{"code":1001,"detail":"未登录或登录已过期","data":null}`），再校验 `metadata.permission` 权限点（无权限 403 JSON `detail="无权访问该插件路由"`；超管放行，支持 `*` / `prefix.*` 通配，权限查询异常 fail-closed）；`XADMIN_RUNTIME_ROUTE_AUTH=0` 仅在 `DEBUG` 或 `XADMIN_DEV_MODE` 为真时生效，其余环境忽略并告警。只读路由表见 `GET /api/xadmin/plugins/routes` 与 `xadmin runtime routes [--json]`（见 [plugin-security-and-trust.md](plugin-security-and-trust.md) §五）。清单 `runtime.seeds` 在 `load` / `enable` / 热更新 / 回滚回调前由宿主幂等灌入存储。

**生命周期广播（每次转换，全部故障隔离）**：

| 观测面 | 载荷 / 调用 | 失败处理 |
| --- | --- | --- |
| 扩展点 `core.lifecycle.hook` | `provider(payload)`，`error_policy="isolate"` | 日志，不阻断迁移 |
| 插件自身 `handle_hook(event, payload)` | 权限作用域 + 沙箱执行 | 日志，不阻断迁移 |
| 管理器审计回调 | `manager.register_lifecycle_audit_hook(cb)` | 逐项隔离 |
| 领域事件 `core.plugin.lifecycle` | `version="1"`、`source="xadmin"` | 日志，不阻断迁移 |

载荷：`{"hook": "<动作>", "package_id": "...", "version": "...", "state": "<状态>"}`（失败附 `"error"`；`hook` 取 `load` / `enable` / `disable` / `unload` / `failed` / `reload` / `update`；`on_activate` / `on_deactivate` 旁路不产生状态迁移，激活事件写入 `PackageLifecycleEvent`）。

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

- **契约**：源码永不导入宿主（仅 AST 预检）；入口仅 `on_load` / `on_enable` / `on_disable` / `on_unload` / `on_activate` / `on_deactivate` / `handle_hook`，`register(ctx)` 不调用、无 `PluginContext` 对象（外部调用可经 `execute_remote`，需 `sandbox.spawn`）。**声明式 Host 代理**：`on_load` / `on_enable` 返回 `extensions` / `capabilities` / `events`（`[{"event","handler","priority"}]`）声明，宿主按清单权限校验后注册代理（`extension.register` / `capability.register` / `event.subscribe`），调用经 worker `invoke` 执行入口顶层函数（受 `timeoutMs` 约束；参数 / 返回值须 JSON 可序列化，`context` 被丢弃；事件 handler 收 `{name,payload,version,source}` 字典）；`on_disable` / `unload` 逆序撤销；服务注册面仍需 `inprocess`。
- **持久 worker**：每启用周期一条 JSON lines RPC 通道（`load`/`call`/`invoke`/`shutdown`）；`load` 保留模块对象跨回调复用（stdout 重定向 stderr）；`disable` / `unload` 优雅关闭，再次 `enable` 新 worker（`restarts = generation - 1`）；`reload` / `update` 装配新 worker、失败回滚旧快照 worker。**反向 Host API 帧**：worker 内 `import xadmin_host` 可发 `{"type":"host_call","id","method","params"}`，宿主 `_wait_response` 拦截并回写 `{"id","ok","value"/"error"}`（沿用原超时预算），支持 `emit_event` / `register_extension` / `provide_capability` / `register_menu` / `register_route` / `get_config` / `host_call`；`register_route` 以宿主代理视图把请求序列化为字典 payload 调 worker 顶层函数并解析 `{status, body, headers, content_type, body_encoding?}` 响应，pattern 强制宿主保留前缀，失败返回 502 JSON；同 worker 重入调用立即失败（防协议错乱），worker 侧禁止直接 `import common.*`。
- **环境与导入加固**：`_worker_env(module_root=None, package_id="")`（`lifecycle_worker_env.py`）只透传 `PATH` / `LANG` / `LC_ALL` / `LC_CTYPE` / `TZ` / `TMPDIR` 并固定 `PYTHONIOENCODING=utf-8` / `PYTHONDONTWRITEBYTECODE=1` / `PYTHONUNBUFFERED=1`，不继承宿主 `os.environ` 与宿主 `PYTHONPATH`（可用解释器站点包，入口目录由 `load` 请求插入）；提供 `module_root` 时创建 / 使用 `XADMIN_PLUGIN_DATA_DIR_ROOT` 或 `<module_root.parent>/.plugin-data/<package_id>`（快照临时目录内落在快照目录内）并注入 `XADMIN_PLUGIN_DATA_DIR` / `HOME` / `TMPDIR`（创建失败仅告警）；`_worker_command()` 的隔离选择：`XADMIN_PLUGIN_WORKER_WRAPPER`（`shlex.split` 后置于 `[sys.executable, lifecycle_worker_server.py]` 之前，空值 / 非法回退基础命令）优先；其次按 `XADMIN_PLUGIN_WORKER_ISOLATION`（默认 `auto`：`bwrap` 探测可用才启用内置最小只读绑定隔离，缺失或探测失败告警回退无隔离；`bwrap` 要求内置 bwrap；`off`/`0`/`false`/`no` 显式关闭；非法值告警回落 `off`）。内置 bwrap 以 `--die-with-parent --new-session --unshare-all`（断网 / 独立 PID）+ `--tmpfs /`（空根）+ `--proc /proc` + `--dev /dev` + `--tmpfs /tmp` 起步，仅只读绑定存在的系统必要路径（`/usr` `/bin` `/sbin` `/lib` `/lib64` `/etc/ld.so.cache` `/etc/alternatives` `/etc/localtime` `/etc/passwd` `/etc/group` `/etc/nsswitch.conf` `/etc/ssl` `/etc/ca-certificates`）、Python 运行时（venv / 解释器 / 基础前缀）、worker 脚本与插件 `module_root`，隔离数据目录 `--bind` 可写并 `--chdir` 到插件根；不绑定宿主根 / 项目目录 / 配置目录。清单 `memoryMb` / `cpuSeconds` 为 0 时 `load` 请求使用默认 256 MB / 300 秒（`SandboxDeclaration` 序列化默认值不变）；`_HostImportBlocker` 阻止导入宿主顶层模块 `common` 及 `system` / `identity` / `file` / `audit` / `task` / `dataset` / `approval` / `ai` / `message` / `notifications` / `mfa` / `captcha` / `integrations` / `devtools` / `server`（不拦 `settings` 避免误伤插件同名模块）。**bwrap 不可用 / 关闭时无 OS 隔离**：子进程与宿主同用户，可读宿主文件、可联网；无 seccomp；`rlimit` 仅 POSIX best-effort；bwrap 依赖系统安装与 user namespace / 特权；不信任代码生产建议容器隔离。
- **超时与崩溃**：每次 RPC 受 `timeoutMs` 硬超时；POSIX `start_new_session=True` + 超时 `os.killpg(pid, SIGKILL)`（非 POSIX 仅 `proc.kill()`，孙进程不保证回收且 `rlimit` 跳过）；崩溃 / 非法 JSON / 响应 id 失配 / 启动失败转失败结果或 `PluginLoadError`；生命周期层按 `load` / `enable` 失败置 `failed`、`disable` / `unload` 失败写 `last_error`、`handle_hook` 失败只告警；POSIX 资源限制在 `load` 时 best-effort 施加。
- **回调签名与状态**：`on_*` 收只读 JSON 上下文或无参（`adapt_arity=True`）；`handle_hook(event, payload)`；返回值须 JSON 可序列化（否则 `str`）。热切换前物化旧快照，旧回调 / 回滚 worker 以快照目录为根；状态 `mode="subprocess"`、`module_name=""`、`module_path` 指向入口（回滚指向快照入口）、`callbacks` 为 AST 顶层回调名；`PluginStatus.worker = {mode:"persistent", active, alive, pid, generation, restarts, exit_code, callbacks}`（默认 `{}`）。

**选择建议**：需注册扩展点 / 服务 / 能力、持有内存态或高频回调选 `inprocess`；不受信代码、需硬超时强杀或崩溃隔离选 `subprocess`。

## 三、运行时托管与 watcher

- **根目录**：显式 `root` > `XADMIN_PLUGIN_RUNTIME_DIR` > `<PROJECT_DIR>/plugins_runtime`。
- **状态后端**：直接构造 `RuntimePluginHost` 默认 `file`；`get_runtime_host()` / `xadmin runtime` 用 `auto`（`XADMIN_PLUGIN_RUNTIME_STATE_BACKEND` 取 `file`/`db`/`auto`，非法回落 `auto`；`auto` 探测连接与状态表，可用选 `db` 否则文件；显式 `db` 不可用抛 `RuntimeError`）。宿主默认权限策略由 `plugin_trust_policy.build_runtime_permission_policy()` 构造（动态信任解析 + DB 授权解析 + 严格开关），显式传 `manager` / `policy` 时可覆盖。
- **文件状态**：`<root>/.runtime-state.json` 保存启用意图；临时文件 + `fsync` + `os.replace` 原子写，损坏 / 缺失回退空，未知 id 保留；读改写经 `state_lock(root)`（`.runtime-state.lock`，POSIX `flock`）串行合并，无 `fcntl` 降级无锁。
- **DB 控制面与代次**：`RuntimePluginState`（每插件意图 + 行代次 + `activated_generation` + `permission_generation`，停用不删行）与 `RuntimePluginControl`（`pk=1`、激活 `generation`、`permission_generation`、`leader_id`、`lease_token`、`lease_epoch`、`lease_expires_at`、`state_imported`）；`db_update_state` 锁控制行按差异写并递增激活代次；`sync()` 载荷含 `generation` / `permission_generation` / `state_backend` / `state_imported` / `migrated_from_file` / `activated` / `reloaded`，DB 后端 `list` / `status` 用 DB 期望状态（`db_enabled_map()` 批量查询），`reload_changed()` 按包级代次与文件变化收敛。首次启用 DB 控制面时 `import_file_state` / `ensure_file_state_imported` 一次性导入存量 `.runtime-state.json`（`state_imported`；DB 已有行且非 `force` 不覆盖；缺失 / 损坏只置标记）。**激活单写**：`claim_activation(package_id, generation)` 仅按激活 `generation` 在行锁事务内比较 / 推进 `activated_generation`，同代次仅 leader 执行 `on_activate`；`reset_activation` 在停用 / 移除后清除标记；授权 `permission_generation` 变化不参与激活判定。
- **单写者租约锁**：`control_plane_lock(owner, lease_seconds=300, timeout=10.0, required=False, renew_interval=None)` 用控制行 `leader_id` + 随机 `lease_token` + 单调 `lease_epoch` + `lease_expires_at` 做租约栅栏（获取返回 `ControlPlaneLease`；释放 / 续租必须匹配 owner 与 token，旧 token 不能释放或续租新租约；同名 owner 在租约未过期时获取同样失败；过期竞争仅一个成功；短事务持行锁，同线程同 owner 可重入；`lease_seconds` 支持小数秒，下限 `0.05`），忙时 `ControlPlaneBusyError`（`XADM-PKG-409`）；DB 不可用默认 no-op（`required=True` 抛 `RuntimeError`）。获取后启动 daemon 续租线程 `xadmin-plugin-runtime-lease-renewer`（间隔缺省 `max(lease_seconds/3, 0.05)`），退出 stop + join 并按 token 校验仅释放自己的租约；进程退出 / 强杀后到期自动失效，续租异常只告警。`install_archive` / `upgrade_archive`、`package install|upgrade|remove|purge`（非 dry-run）接入，dry-run 不取锁。
- **`discover()`**：扫描根目录非隐藏子目录（须含 `xadmin.json`），按依赖拓扑序排列；非法清单与依赖问题记 `problems` 不抛异常。
- **`sync()`**：持锁后**先** `_ensure_remote_artifacts_locked()`（DB 状态后端拉取本节点缺失制品，见 §四），再 `discover()` 并按拓扑序对账管理器与状态后端——注册新插件；版本或路径变化 `update`；未启用停用并卸载（实际激活过的进程执行 `on_deactivate` 并 `reset_activation`）；启用则 `load` / `enable`（`failed` 先 `load`），随后对已启用插件经 `activate` 执行 `on_activate`（DB 下 `claim_activation` 单写，结果记入载荷 `activated`）；已删插件移除（`_remove_missing_locked`，安装记录 `path` 属本节点前缀时连带清理制品）。阻塞问题停用并报错，其余继续；单个失败隔离。`on_activate` / `on_deactivate` 失败只写 `last_error` 与事件，不回滚已启用状态。
- **启用 / 禁用 / 重载 / 回滚**：`enable` / `disable` / `reload` / `rollback` 外层均在进程内 `_lock` 之后获取 `control_plane_lock`，锁内重新 `discover()` / 读取当前启用意图与代次后再写；file 后端在状态锁内读改写，DB 后端走 `db_update_state`，再 `sync()`；结果不符预期按后端只撤销本次意图并重同步；`reload` 未注册先 `sync()`，先强制走私有快照完整性复核再 `manager.reload()`，失败由管理器回滚；`rollback(plugin_id)` 把 `<root>/.history/<package_id>/` 最新历史版本换回 `<root>/<package_id>` 并 `sync()`（保留启用状态；同步失败尝试换回原版本并返回 `XADM-PKG-409`；无历史 `XADM-PKG-409`、未知插件 `XADM-PKG-301`），经 `control_plane_lock` 与安装串行并写审计（`action="rollback"`）。
- **归档安装 / 升级**：`verify_archive_with_trust`（条目安全 / 校验和 / sbom / 清单 / Ed25519 签名；优先 `--key`，否则可信公钥目录；策略缺省由 `package_signature_policy()` 解析——生产语义默认 `signed-only`，显式 `XADMIN_PACKAGE_SIGNATURE_POLICY=allow-unsigned` 或 Django `DEBUG`/`DEBUG_DEV`/pytest 放行未签名，详见 [plugin-api-reference-cli.md](../guide/plugin-api-reference-cli.md)）→ 临时目录解包 → 清单兼容校验 →（归档含 `frontend/` 时先解包并校验前端扩展：结构 / 哈希 / 符号链接，带签名清单必须验签通过，归档已通过签名策略校验时允许前端未单独签名、按 `allow-unsigned` 校验结构）→ 原子替换 `<root>/<package_id>/`（旧版本移入 `<root>/.history/<package_id>/<时间戳-版本>/`，每个插件保留最近 2 份；隐藏目录不参与扫描 / 快照）→ 安装前端扩展到 `<extensions_dir>/<ext_id>/<version>/`（`extensions_dir` 可选，默认 `settings.BASE_DIR/extensions`；同版本 `force=True` 覆盖；前端安装失败回滚后端目录到安装前状态并返回结构化问题）；前置失败不触碰目标目录。`ArchiveInstallResult` 末尾新增 `frontend` / `frontend_id` / `frontend_version` / `extensions_dir`，宿主 install / upgrade 载荷同步带出。**安装记录与事件**：成功写 `PackageInstallation`（`trust_level="verified"` + `signature_algorithm="ed25519"` 仅在 ed25519 验签通过且可信公钥校验通过时成立，否则 `unverified`；记录归档 sha256），失败更新已有记录 `last_error`；生命周期 / 安装 / 授权事件写 `OperationLog` 并同步结构化 `PackageLifecycleEvent`。`install` 已存在且未 `--force` → `XADM-PKG-409`；`upgrade` 覆盖并保留启用状态（版本变化 `update`、同版本重装 `reload`）；CLI 支持 `--trusted-keys` / `--signature-policy`；HTTP 自动传入可信公钥与策略（不接受本地路径）。托管包授权经 `PackagePermissionGrant` 账本与 `xadmin package grant|revoke|grants` 管理（拒绝通配 `*`；未托管 `XADM-PKG-301`）；`package validate --strict` 隐含 `--deep` 并检查延迟导入。**制品库旁路**：成功落位后 `store_package_artifact` 把归档写入 `PackageArtifact`（超 `XADMIN_PLUGIN_ARTIFACT_MAX_BYTES`、摘要不符或 DB 不可用只告警不阻断），随后 `prune_package_artifacts` 按最新 sha 清理旧制品；`install_archive_files(..., record_installation=False)` 供远端拉取，只落位代码与前端扩展、不重写 `PackageInstallation` 与制品库；归档安装把归档内 `checksums.txt` 落为插件目录下 `.xadminpkg-checksums` 作参考副本，本地完整性锚定 `PackageInstallation.artifact_sha256` 与 `PackageArtifact`；`RuntimePluginHost.remove_archive(package_id)` 卸载归档插件（删本地目录 / `.history` / 启用意图 / 安装记录 / 制品并 `sync()`，受 `control_plane_lock` 保护）。**完整性复核与授权收敛**：`sync()` 加载前对 `runtime_archive` 托管包以 `PackageInstallation.artifact_sha256` + `PackageArtifact`（已验签归档）为锚复核，覆盖落位目录与前端扩展目录的全部文件、多余文件、符号链接、清单身份（`XADMIN_PLUGIN_LOCAL_VERIFY=strict|warn|off`，默认 `strict`；缺锚点显式 skipped + 告警，strict 阻断；不一致 `XADM-PKG-402`，strict 下停用并跳过加载）。首次加载、`reload`、watcher 重载与同版本 `upgrade` / 回滚替换后先在私有快照校验、通过后原子切换生效目录再加载，拒绝时恢复原版本 / 严格模式停用。`grant_permissions` / `revoke_permissions` 在单事务内写授权账本、包级 `permission_generation`（`bump_permission_generation`）与生命周期事件，失败整体回滚；`sync()` 仅对 `permission_generation` 变化的包执行 `manager.reload()`（载荷 `reloaded`），不推进激活 `generation`、不重跑 `on_activate`；激活代次仍只由安装 / 启停 / 升级推进并通过 `claim_activation(package_id, generation)` 单写。
- **文件轮询 / 可选事件驱动**：`start_watcher(interval=1.0, *, jitter_ratio=None)` 启动 daemon 线程 `RuntimeWatcher`（轮询模式 `Event.wait(interval * (1 + uniform(-ratio, +ratio)))`）；`jitter_ratio` 缺省读 `XADMIN_PLUGIN_RUNTIME_WATCH_JITTER`（默认 `0.1`，`0` 关闭，范围 `0~1`）。`root` 非空且 `watchdog_available()`（仅探测导入，可选依赖不改 `pyproject.toml`）时自动启用事件驱动：`Observer.schedule(handler, root, recursive=True)`，`on_any_event` 只置位合并 Event，由 watcher 线程被事件唤醒后立即回调一次并计入 `watch_events`，`interval` 作为兜底轮询上限；无 watchdog / 无 root / 初始化或调度异常只告警并回退轮询（`driver="polling"`，轮询语义不变）；`stop()` 先置停止位、停止并 join Observer（短超时），再 join watcher 线程。比较根目录快照（忽略缓存 / `.git` / `node_modules` / `.DS_Store` / 符号链接），变化时 `reload_changed()`：`sync()` 后重载变更插件、移除已删插件，单个失败隔离计入 `failures`；`_poll_once()` 在 `reload_changed()` 之后调用 `_dispatch_outbox_once()`（`maybe_dispatch_outbox(limit=20)` 按节流间隔自动分派出箱事件，失败只告警，不改变轮询统计语义）；`stop_watcher()` 退出并 `join`。
- **watcher 可观测**：`health()` / `status(id)` 输出 `watcher` 统计（含 `driver` 取 `watchdog` / `polling`、`watch_events` 事件触发计数，轮询模式为 0；见 CLI 参考）。多进程共享 root 各自 watcher 收敛（3 进程 60 秒 `cycles=1032`、0 失败、无泄漏；单进程 120 秒 `cycles=85`）；DB 控制面按激活代次 / 包级权限代次收敛，写操作经租约锁互斥。
- **进程角色门控与审计**：`process_role(argv=None)` 按 `XADMIN_PROCESS_ROLE`（`web`/`worker`/`beat`/`cli`/`test`）或 argv 识别角色；`maybe_start_runtime_watch()` 仅 `web` 角色执行 `sync()` + `start_watcher()`。`DevtoolsConfig.ready()` 在非 `test`/`cli` 角色注册审计钩子（幂等）把生命周期转换写入 `OperationLog`（`module="plugin:lifecycle"`，异常只告警）与结构化 `PackageLifecycleEvent`；ops / archive 返回前记录审计摘要。
- **启动期接入**：`DevtoolsConfig.ready()` 调用 `maybe_start_runtime_watch()`；**默认开启**（`XADMIN_PLUGIN_RUNTIME_WATCH=0/false/no/off` 关闭），仅 `web` 角色且不在 pytest / 跳过清单时执行并登记 `atexit` 停止线程；异常不阻断启动。

## 四、领域事件出箱与多节点制品分发

### 4.1 多节点制品分发（`plugin_runtime_artifacts.py` / `plugin_artifact_store.py`）

- **写入与清理**：`install_archive_files(..., record_installation=True)` 在归档落位成功后调用 `_persist_archive_artifact` → `store_package_artifact(package_id, version, sha256, archive)` 写入 `PackageArtifact`，再 `prune_package_artifacts(package_id, sha256)` 只保留最新 sha。上限由 `artifact_max_bytes()` 解析：`XADMIN_PLUGIN_ARTIFACT_MAX_BYTES` 环境变量优先，其次同名 Django settings，默认 8 MiB；超限 / 归档缺失 / 摘要不一致 / DB 未就绪均告警返回 `None`，不阻断安装。`record_installation=False` 的远端拉取不重写 `PackageInstallation` 与制品库。
- **自动拉取（`RuntimeArtifactsMixin._ensure_remote_artifacts_locked`）**：仅 `state_backend="db"` 执行，位于 `sync()` 发现清单之前；读取 `PackageInstallation(enabled=True, mode="runtime", source="runtime_archive", artifact_sha256!="")`，仅当本节点 `root` 下不存在该 `package_id` 的有效插件目录（可解析 `xadmin.json`）时，`fetch_package_artifact` 取字节、校验 sha256、写入 `<root>/.artifact-*.xadminpkg` 临时文件并 `install_archive_files(..., overwrite=False, policy="allow-unsigned", record_installation=False)` 落位，`finally` 删除临时文件。不覆盖安装记录 `path`、不调用 `claim_activation`（激活仍由后续正常 `sync()` 的 DB 单写语义处理）。
- **版本策略与问题码**：本地缺失时 `overwrite=False` 拉取；本地已有有效目录且控制面 `PackageInstallation.version` 非空并与本地清单版本不一致时**版本强收敛**（`overwrite=True` 覆盖，旧版本移入 `.history`，前端扩展一并替换）；版本一致或 `row.version` 为空时跳过；`XADMIN_PLUGIN_ARTIFACT_SYNC_VERSION=0` 关闭强收敛仅补缺失。缺制品 `XADM-PKG-404`、摘要不一致 `XADM-PKG-402`、落位失败 `XADM-PKG-409` 均记入 `sync()["problems"]` 与告警日志，不阻断其他插件。
- **卸载与多节点收敛**：`RuntimePluginHost.remove_archive(package_id)` 删除本地目录、`.history`、启用意图、安装记录与全部制品并 `sync()`；`_remove_missing_locked` 经 `_cleanup_removed_plugin_artifacts_locked` 仅在安装记录 `path` 以本节点根前缀开头时清理制品，避免多节点误删。`sync_installations(..., root="", known_ids=None)` 按本节点已加载包 id 同步 `enabled / generation / last_error`，绝不修改 `path`。`remove_archive` 的 CLI 入口为 `xadmin runtime remove <id> --confirm <id>`；HTTP 入口为 `POST /api/xadmin/plugins/<id>/remove`（权限点 `remove:SystemCodeGen`），请求体或查询参数 `confirm` 必须与 package id 精确一致，否则 409 / `XADM-PKG-407`；成功写审计（`action="remove"`，`detail.source` 为 `cli` / `http`）。
- **只读校验与路由表**：`xadmin runtime verify <id> [--dir] [--json]` 以制品摘要锚点复核本地目录与前端扩展目录（`integrity: ok|mismatch|skipped`、`mode`、`problems`，策略 `XADMIN_PLUGIN_LOCAL_VERIFY=strict|warn|off`，默认 `strict`；不一致 `XADM-PKG-402`，未知插件 `XADM-PKG-301`）；`runtime list/status/health` 条目带 `integrity` 字段；`GET /api/xadmin/plugins/routes`（权限点 `routes:SystemCodeGen`）与 `xadmin runtime routes [--json]` 输出进程内路由表快照。

### 4.2 领域事件出箱（`common/core/events.py` / `devtools/services/event_outbox.py`）

- **内核**：`DomainEvent` 末尾新增 `event_id`、`occurred_at`（`compare=False` 保持既有相等语义）；`emit_event(..., event_id=None)` 自动生成 `event_id` 并记录 UTC `occurred_at`，**先调用全部出箱 sink**（`register_event_outbox` 注册，异常隔离）再本地分发，无本地订阅也调用 sink，返回值仍为本地成功投递数；`dispatch_event(event)` 仅分发本地订阅并返回 `EventDispatchReport(delivered, failed, errors)`，单 handler 失败隔离计入 `failed` / `errors`。内核还提供 `unregister_event_outbox` / `list_event_outboxes` / `reset_event_outboxes`。
- **入队**：`DevtoolsConfig.ready()` 幂等登记 `enqueue_domain_event` 为 outbox sink（异常告警不阻断，保留严格模式存储 fail-fast 与授权解析器接线）。`enqueue_domain_event(event)` 写 `DomainEventOutbox`（payload JSON 归一化 `default=str`，循环引用降级 `{"__repr__": ...}`；按 `event_id` 幂等；开关关闭 / DB 或表不可用返回 `False` 不抛，首次失败 warning、后续 debug）。**事务绑定**：Django 事务块内经 `transaction.on_commit` 延迟到提交后入箱（业务事务回滚不产生 outbox 行），非事务立即写入；入箱失败计数与最近错误由 `outbox_enqueue_failure_stats()` 暴露（结构化日志只含 `event_id` / `name` / `source`，不含 payload）。
- **分派**：`dispatch_outbox(limit=100)` 返回统计 `ok/disabled/claimed/delivered/failed/dead/pending_released/skipped_no_handlers/lease_reclaimed/errors`——回收过期 `processing` 租约（`updated_at < now - lease`）→ 仅对本地 `list_event_handlers()` 已有事件名领取到期 `pending` 行（事务内 `select_for_update(skip_locked=True)`，`attempts += 1`，多进程竞争消费不重复）→ 提交后 `dispatch_event`；成功 `delivered`（清错误与 `next_retry_at`）；无 handler 回退 `pending`；失败按 `retry_base * 2^(attempts-1)` 退避（默认基数 5s、上限 3600s）并写 `last_error`（截断 4000 字）；`attempts >= max_attempts`（默认 5）转 `dead`（即 DLQ）。
- **运维与自动分派**：`list_outbox` / `list_dead_letters` / `replay_dead_letter(event_id, *, reset_attempts=True)`（仅 `dead` 行改回 `pending`、清 `last_error` 并立即到期）/ `purge_delivered_outbox(older_than_days=7)`；`RuntimeWatchMixin._poll_once()` 经 `maybe_dispatch_outbox(limit=20)` 按 `XADMIN_EVENT_OUTBOX_DISPATCH_INTERVAL_SECONDS`（默认 1s）节流自动分派；无 watcher 的进程（如 celery）定时调用 `xadmin_outbox dispatch` 或 `dispatch_outbox()` 补充分派。CLI `xadmin_outbox list|dispatch|dead-letters|replay`；`dispatch --loop [--interval 5] [--limit 100] [--json]` 按间隔持续投递（每轮一行 JSON，SIGINT / Ctrl-C 干净退出；SIGTERM 跑完当前轮再退出并释放本 owner 的 processing 行，attempts 保留、epoch 递增；出箱以 epoch / owner fencing，晚到 worker 不能覆盖已 delivered / dead 行），供无 watcher 部署独立调度。
- **开关与约束**：`XADMIN_EVENT_OUTBOX_ENABLED` 默认生产开启、pytest 默认关闭（合法环境变量值优先于 pytest 与 settings）；`XADMIN_EVENT_OUTBOX_MAX_ATTEMPTS` / `XADMIN_EVENT_OUTBOX_RETRY_BASE_SECONDS` / `XADMIN_EVENT_OUTBOX_LEASE_SECONDS` / `XADMIN_EVENT_OUTBOX_DISPATCH_INTERVAL_SECONDS` 可调。**竞争消费语义**：一个事件由集群中一个具备订阅 handler 的进程领取并投递（不是广播到所有进程）；事件名无本地订阅者的进程不会领取；SQLite 不支持 `skip_locked`（测试栈真 PostgreSQL 已覆盖）；`replay_dead_letter` 清空历史错误文本。

## 五、参考

- 架构与边界：[plugin-framework.md](plugin-framework.md)、[plugin-limitations-and-roadmap.md](../guide/plugin-limitations-and-roadmap.md)
- 签名与字段：[plugin-api-reference.md](../guide/plugin-api-reference.md)、[plugin-api-reference-lifecycle.md](../guide/plugin-api-reference-lifecycle.md)、[plugin-api-reference-cli.md](../guide/plugin-api-reference-cli.md)
- 辅助模块：`lifecycle_worker_env.py`（worker 隔离包装 / 隔离数据目录）、`point_security.py`（敏感扩展点 host opt-in）、`plugin_runtime_archive_io.py` / `plugin_runtime_frontend_install.py`（统一归档落盘与前端联动安装）、`plugin_runtime_artifacts.py`（多节点制品拉取 / `remove_archive`）、`plugin_artifact_store.py`（`PackageArtifact` 制品库）、`event_outbox.py`（出箱 / DLQ）、`services/xadmin_cli/package_frontend.py` / `package_sbom.py`（归档前端收集 / 依赖清单）
- 决策记录：[ADR-109](../adr/ADR-109-plugin-runtime-framework.md)
