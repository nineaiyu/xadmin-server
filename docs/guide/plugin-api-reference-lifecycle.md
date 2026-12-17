# 插件生命周期与上下文 API 参考（后端）

> 从 [plugin-api-reference.md](plugin-api-reference.md) 拆出的**插件入口、上下文、子进程持久 worker、
> 生命周期管理器与全文件快照**参考；签名 / 字段 / 行为以源码为准。
> SDK 总览见 [plugin-api-reference.md](plugin-api-reference.md)，CLI / HTTP 见 [plugin-api-reference-cli.md](plugin-api-reference-cli.md)，
> 前端 SDK 见 [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)，架构见 [plugin-framework.md](../architecture/plugin-framework.md)。

## 一、插件入口与隔离导入

**`plugin.py` 查找顺序**（`common.core.plugin.lifecycle_loader.resolve_module_file`）：① 描述符显式 `module`
（存在但缺失抛 `PluginLoadError(stage="resolve")`）；② `<root>/plugin.py`；③ `<root>/<package-id>/plugin.py`；
④ `<root>/<backend.apps[0]>/plugin.py`；都不存在则为声明式插件（无运行时模块，以空上下文完成 load / enable）。

**可选导出函数**（`inprocess` 模式经权限作用域 + 沙箱 `PluginContext.execute` 执行；失败转 `PluginLoadError` 或告警）：
`register(ctx)`（启用装配，含禁用后重新启用）、`on_load(ctx)`、`on_enable(ctx)`（`register` 之后）、
`on_disable(ctx)`（禁用时、撤销注册之前）、`on_unload(ctx)`（卸载时、清理之前）、
`handle_hook(event, payload)`（每次生命周期转换，异常隔离）。

**隔离导入（`common.core.plugin.lifecycle_imports.PluginImportContext`）**：入口模块使用唯一 generation 名
`_xadmin_runtime_plugin_<safe_id>_<generation>`，以独立 package 语义（带 `__path__` 指向入口目录）由
`compile + exec` 直接加载，不经过会写字节码缓存的文件加载器（**不产生 `.pyc`**）；加载时把入口源码挂在
`__xadmin_plugin_source__`，快照加载目录挂在 `__xadmin_snapshot_dir__`。

- 模块的 `__builtins__.__import__` 替换为上下文解析器：**绝对导入**优先在入口目录 / 插件根解析（命中即在私有
  命名空间 `<入口模块>.__xadmin_abs__.<name>` 下加载私有副本），未命中回落宿主标准导入；**相对导入**在同一
  私有命名空间内解析（含子包、辅助模块内部的相对 / 绝对导入）；辅助模块沿用同一解析器。
- **不修改全局 `sys.path` / `sys.meta_path`**，插件目录不暴露给宿主其他线程；插件目录不产生 `__pycache__`。
- 插件绝对导入的顶层模块使用私有命名空间副本，**不与宿主或其他插件的同名顶层模块共享 `sys.modules` 缓存**
  （宿主 `import helper` / `importlib.import_module("helper")` 仍解析到宿主模块）。
- 卸载 / 重载 / 失败回滚按模块名前缀清理生成模块与全部私有辅助模块（`unload_plugin_module`）。
- **残余边界**：插件内部显式调用 `importlib.import_module("helper")` 等动态导入不走替换后的 `__import__`，
  仍走宿主标准导入并命中宿主同名模块；插件应使用常规 `import` / `from ... import` 语句。宿主同名模块与插件
  同名辅助模块**互不串扰**；并发加载由进程内导入锁串行化。

## 二、插件上下文与生命周期载荷（`common.core.plugin.context`）

构造：`PluginContext(manifest, *, security_context=None, sandbox_policy=None, container=None, host_container=None,
extensions=None, sandbox_manager=None, metadata=None)`；工厂
`create_plugin_context(manifest, *, host_container=None, policy=None, registry=None, sandbox_manager=None, metadata=None)`。
属性：`manifest/package_id/version/security_context/sandbox_policy/container/host_container/extensions/sandbox_manager/metadata`、
`root -> Path`、`registered -> dict`；支持 `with`（退出 `cleanup()`）。

| 方法 | 签名 | 所需权限 | 清理时动作 |
| --- | --- | --- | --- |
| `provide_service` | `(token, factory, *, lifetime="singleton", dependencies=None, dispose=None, metadata=None, replace=False)` | `service.register` | 释放本地容器 |
| `resolve_service` | `(token, default=<未传>)` | —（先本地再宿主） | — |
| `scope` | `()` | — | 本地容器作用域 |
| `register_extension` | `(point_id, contribution_id, provider, *, priority=0, version="1", metadata=None, replace=False)` | `extension.register` | 撤销贡献 |
| `define_extension_point` | `(point_id, *, version="1", category="", description="", error_policy="isolate", metadata=None, replace=False)` | `extension.register` | 新建点经 `remove_point(point_id, remove_contributions=True, allow_standard=True)` 移除；覆盖既有定义则恢复原定义 |
| `on_event` | `(event_name, handler, *, priority=0)` | `event.subscribe` | 撤销订阅 |
| `provide_capability` | `(name, provider, *, version="1", replace=False, metadata=None)` | `capability.register` | 撤销能力/恢复被覆盖旧能力 |
| `emit_event` | `(name, payload=None, *, version="1") -> int` | `event.publish` | — |
| `register_lifecycle_hook` | `(handler, *, contribution_id=None, priority=0) -> str` | `extension.register`（挂 `core.lifecycle.hook`） | 撤销钩子 |
| `execute` | `(fn, *args, fallback=<未传>, key="", **kwargs) -> SandboxResult` | 在权限作用域内按插件沙箱策略执行 | — |
| `execute_remote` | `(target, payload=None, fallback=<未传>, key="", extra_env=None, *, args=None, kwargs=None) -> SandboxResult` | `sandbox.spawn` | — |
| `cleanup` | `() -> list[str]` | — | 逆序撤销回调（异常隔离）→ `container.clear()` → 拥有沙箱时 `shutdown(wait=False)`；幂等 |

**生命周期载荷**（`core.lifecycle.hook` 与 `core.plugin.lifecycle` 事件共用）：
`{"hook": "enable", "package_id": "my_notes", "version": "0.1.0", "state": "enabled", "error": "（仅失败时携带）"}`；
`hook` 取 `load`/`enable`/`disable`/`unload`/`failed`/`reload`/`update`；领域事件由
`emit_event("core.plugin.lifecycle", payload, version="1", source="xadmin")` 广播，可用 `ctx.on_event` 订阅。
`handle_hook` 在 `subprocess` 模式经持久 worker 执行（见 §三），异常只记日志不阻断迁移。

## 三、`sandbox.mode="subprocess"` 契约与持久 worker

插件源码**永不导入宿主进程**。`load` 仅对入口做 AST 预检（读取 / 语法错误抛 `PluginLoadError(stage="resolve")`）；
仅支持 `on_load` / `on_enable` / `on_disable` / `on_unload` / `handle_hook`（缺入口或该回调视为成功、不派生进程）。
**不调用 `register(ctx)`**，不提供宿主 `PluginContext` 注册面（需要注册扩展点 / 服务 / 事件 / 能力的插件用
`inprocess`；外部函数调用仍可经 `PluginContext.execute_remote`，需 `sandbox.spawn`）。

**持久 worker（`lifecycle_worker.PersistentPluginWorker` + `lifecycle_worker_server.py`）**：
每个插件一条 JSON lines RPC 通道，worker 进程内 `load` 一次入口模块并保留模块对象，后续 `on_load` /
`on_enable` / `on_disable` / `on_unload` / `handle_hook` 复用同一模块对象，**跨回调模块级状态（计数器 / 缓存 /
连接池等）保留**。插件 `print` 等 stdout 被重定向到 stderr，避免污染协议通道；worker 以脚本路径直接执行，
不导入 `common.core.plugin` 包，避免引入宿主依赖。

| 事件 | worker 行为 |
| --- | --- |
| `load` | 子进程模式且入口声明了子进程回调时 `ensure_callback_worker` 启动 worker（`generation=1, pid=新进程`）并执行 `on_load`；无回调不派生进程 |
| `enable` | 同启用周期复用存活 worker（pid / generation 不变、模块状态保留），跳过 `register`，执行 `on_enable`；`restarts = generation - 1` |
| `disable` | `on_disable` 经当前 worker 执行 → 上下文清理 → `stop_record_worker(record)` 优雅 `shutdown` 并关闭进程（`status.worker.alive=false`），句柄保留待下次启用 |
| 再次 `enable` | 旧 worker 已关闭，启动新 worker（`generation+1`、新 pid、模块状态从空开始，只执行 `on_enable`）；不复用旧进程状态 |
| `unload` / `teardown` | `on_unload` 经 worker（必要时确保存活）执行 → `stop_record_worker(record, drop=True)` 关闭并丢弃句柄，无僵尸进程 |
| `reload` / `update` | 切换前固化旧版本全文件快照并物化旧快照；旧 worker 随旧版本清理关闭，新版本装配启动新 worker；失败回滚时用旧快照目录启动新 worker（pid 变化），快照目录清理见 §五 |
| 单次 RPC 超时 | 每次请求受 `SandboxPolicy.timeout_ms` 硬超时约束；超时立即 `_abort` 杀 worker 并标记失效（后续 load / enable 可重启新 worker），返回 `error_type="TimeoutError", timed_out=true` |
| 崩溃 / 非法输出 / 协议不匹配 / 启动失败 | 转为失败结果或异常（`WorkerTransportError` / `PersistentWorkerError`，`error_type="WorkerProtocolError"` 等），由生命周期层清理并置 `failed` 或回滚旧版本；崩溃消息附 stderr 尾（最多 20 行，截 500 字符） |

- **进程组强杀与平台限制**：POSIX 下 worker 以 `start_new_session=True` 启动，超时 / 中止用
  `os.killpg(pid, SIGKILL)` 回收整个进程组（含其子进程）；非 POSIX 仅 `proc.kill()` 杀主进程，孙进程不保证回收，
  且 `resource` 不可用故 `memoryMb` / `cpuSeconds` 资源限制静默跳过（POSIX 下在 worker `load` 时尽力设置
  `RLIMIT_AS` / `RLIMIT_CPU`，与 hard limit 取小）。
- **回调签名与上下文 payload**：`on_*` 可声明一个位置参数接收只读 JSON 上下文，或声明无参（`adapt_arity=True`
  自动适配）；`handle_hook(event, payload)` 接收事件名与生命周期载荷。上下文 payload 字段：`package_id`、
  `version`、`permissions`（列表）、`mode="subprocess"`、`path`（当前插件根，回滚 / 快照时为物化快照目录）、
  `metadata`（JSON 安全化）、`manifest`（`id`/`name`/`version`/`kind`/`description`/`requires`/`backend.apps` 摘要）、
  `sandbox`（`mode`/`timeout_ms`）；宿主侧不提供可调用能力，修改不回写。
- **返回值与失败**：回调返回值须 JSON 可序列化（否则按 `str` 处理）；回调异常在 worker 内转失败响应，
  不终止 worker（协议可继续服务）；生命周期层将非 `ok` 结果转 `PluginLoadError(stage=<回调名>)`：`load` / `enable`
  失败清理并置 `failed`，`disable` / `unload` 失败隔离写入 `last_error` 不阻断清理；`handle_hook` 失败只告警。
- **状态与统计**：`PluginStatus.worker` 为 JSON 友好字典
  `{mode: "persistent", active: bool, alive: bool, pid: int, generation: int, restarts: int, exit_code: int | null,
  callbacks: [回调名]}`（默认 `{}`；`callbacks` 取 worker `load` 响应中的可调用回调名，不含 `register`；
  `describe()` / `health()` 实时覆盖 worker 状态；`disable` / `unload` 后 `alive=false`，`unload` 后保留关闭态快照）；
  每次持久 worker 回调结果经 `SandboxManager.record_subprocess_result` 记入子进程沙箱统计与熔断器。
  状态另含 `mode="subprocess"`、`module_name=""`、`module_path` 指向入口（回滚后指向快照入口）。

| 名称 | 说明 |
| --- | --- |
| `KNOWN_CALLBACKS` | `("register", "on_load", "on_enable", "on_disable", "on_unload", "handle_hook")` |
| `SUBPROCESS_CALLBACKS` | `("on_load", "on_enable", "on_disable", "on_unload", "handle_hook")`（`register` 不支持） |
| `probe_entry_callbacks(package_id, entry_file)` / `defined_callbacks` / `defined_subprocess_callbacks` | AST 预检（不执行）；读取 / 语法错误抛 `PluginLoadError(stage="resolve")` |
| `build_context_payload(descriptor, *, root=None)` | 构造 §三 的只读上下文 payload |
| `ensure_record_worker` / `ensure_callback_worker` / `stop_record_worker` / `sync_record_worker` | 持久 worker 启动 / 复用 / 关闭 / 状态同步 |
| `run_subprocess_hook(record, payload)` | 在持久 worker 执行 `handle_hook`（无回调 / 无活跃 worker 返回 `None`） |
| `invoke_lifecycle_callback(...)` | 一次性 `SubprocessSandbox` 回调调用（旧 / 无 record 路径）；持久 worker 路径见 `_run_persistent_callback` |
| `PersistentPluginWorker.info()` | 返回 §三 的 `worker` 状态字典 |

## 四、生命周期管理器（`common.core.plugin.lifecycle`）

| 名称 | 说明 |
| --- | --- |
| `PluginState` | `StrEnum`：`discovered` / `loaded` / `enabled` / `disabled` / `failed` |
| `PLUGIN_STATE_TRANSITIONS` / `can_transition` / `ensure_transition` | 迁移表只读视图；非法迁移抛 `InvalidPluginTransitionError(package_id, current, target)` |
| `PluginDescriptor` | frozen：`package_id`、`version`、`path: Path`、`manifest`、`module=""`、`metadata={}` |
| `PluginStatus` | `package_id`、`version`、`state=DISCOVERED`、`path`、`module_name`、`module_path`、`loaded_at`、`last_error`、`restart_count=0`、`mode="inprocess"`、`permissions: tuple`、`sandbox: dict`、`metadata: dict`、`callbacks: tuple`、`worker: dict={}`；`to_dict()`（状态转字符串、权限 / 回调转列表、sandbox / metadata / worker 拷贝） |
| `PluginLifecycleError(RuntimeError)` | 基类 |
| `InvalidPluginTransitionError` | 属性 `package_id`、`current`、`target`（兼容 `current_state` / `target_state`） |
| `PluginLoadError` | `(package_id, message, *, stage="")`；属性 `package_id`、`stage` |
| `PluginRegistrationError` | `(package_id, message, *, code="")` |
| `PluginNotFoundError` | `(package_id)` |
| `PluginValidationError(ValueError)` | `(package_id, problems)`；属性 `problems`、`codes`、`code` |
| `PLUGIN_MODULE_FILENAME="plugin.py"`、`LIFECYCLE_EVENT_NAME="core.plugin.lifecycle"` | 常量 |

**`PluginRuntimeManager(*, container=None, extension_registry=None, sandbox_manager=None, permission_policy=None)`**
（默认取进程级单例）。只读属性：`container`/`extension_registry`/`sandbox_manager`/`permission_policy`/`last_transition`。

| 方法 | 行为 |
| --- | --- |
| `register(source, *, module="", metadata=None)` | 校验清单（宿主 + SDK），初始 `discovered`；重复 id → `PluginRegistrationError(XADM-PKG-201)`；非法 → `PluginValidationError` |
| `load(package_id)` | `discovered`/`failed` → `loaded` 并导入（或 AST 预检）入口、`on_load`、固化全文件源码快照、刷新 `callbacks`；`subprocess` 且入口有回调时启动持久 worker 并记录 `worker`；`disabled` → 仅恢复状态并广播，不重新导入；失败清理置 `failed` 并抛 `PluginLoadError(stage="load")` |
| `enable(package_id)` | `discovered` 自动 `load`；`inprocess` 依次 `register(ctx)`、`on_enable(ctx)`；`subprocess` 跳 `register`，复用 / 启动 worker 后仅执行 `on_enable` 回调；失败清理置 `failed`，抛 `PluginLoadError(stage="enable")` |
| `disable(package_id)` | `enabled` → `disabled`：`on_disable(ctx)`（异常隔离）+ `context.cleanup()` 逆序撤销；`subprocess` 持久 worker 优雅关闭（`worker.alive=false`，句柄保留）；模块 / 上下文保留在记录中便于快速重新启用，回调错误写入 `last_error`（不抛） |
| `unload(package_id)` | 非 `discovered` → `discovered`：`on_unload(ctx)` 隔离执行 → `context.cleanup()` → 关闭并丢弃持久 worker → 卸载生成模块及私有辅助模块 → 清理快照临时目录；清空 `module_name` / `module_path` / `loaded_at` / `callbacks`（`worker` 保留关闭态快照） |
| `remove` / `unregister(package_id)` | 必要时先 `unload` 再移除记录；不存在返回 `False` |
| `reload(package_id)` | 重读磁盘清单（id 必须一致）并热切换；失败保留 / 回滚旧版本（含子进程旧快照 worker），抛 `PluginLoadError(stage="reload")` |
| `update(package_id, new_source, *, module="", metadata=None)` | 新清单 id 必须一致；失败回滚，抛 `PluginLoadError(stage="update")` |
| `get` / `list_plugins` / `status_map` | 返回状态拷贝（`list_plugins` 按 id 升序） |
| `describe(package_id)` | 状态快照字典（含实时覆盖的 `worker`）；无上下文时与 `to_dict()` 同形，有上下文时附 `registered` 登记计数 |
| `health()` | `plugins`（状态字典列表，含 `worker`）/ `counts{total, by_state}` / `errors{id: last_error}` / `sandbox`（`SandboxManager.health_snapshot()`）/ `lifecycle_hooks`（`core.lifecycle.hook` 贡献数）/ `last_transition` |
| `resolve_order(manifests=None, *, host_version="", sdk_version="")` | 缺省取已登记插件清单 |
| `register_lifecycle_audit_hook` / `unregister_lifecycle_audit_hook` | 审计回调收载荷拷贝；重复抛 `ValueError`；撤销返回 `bool` |

进程级单例：`get_plugin_manager()` / `reset_plugin_manager()`。

**`PluginStatus.callbacks`**：入口声明的回调名元组，在 `load`、热切换成功后与回滚成功后由
`exported_callback_names` 刷新，`unload` / 装载失败清理时清空。`inprocess` 模式取模块上可调用的已知导出名
（按 `register` / `on_load` / `on_enable` / `on_disable` / `on_unload` / `handle_hook` 固定顺序，仅列实际存在且
可调用的）；`subprocess` 模式按入口源码 AST 顶层定义（`FunctionDef` / `AsyncFunctionDef` / `ClassDef` / 赋值与
注解赋值目标）筛选同一已知名列表（预检读取 / 语法错误时返回空元组；源码定义 `register` 也会列出，但子进程
模式不调用它）；持久 worker 的 `status.worker["callbacks"]` 另取 worker `load` 响应的可调用回调名（不含
`register`）。`describe()` 与 `health()` 的 `plugins[]` 中 `callbacks` / `worker` 以 JSON 友好形式输出。

## 五、全文件快照与回滚（`lifecycle_snapshot` / `lifecycle_snapshot_store`，内部模块）

- 装载成功时 `capture_record_sources` 固化 `record.source_snapshot`；热切换前 `capture_module_snapshot` 取当前
  快照（优先复用已固化快照，否则由模块保留源码 / 磁盘重新捕获）。
- `ModuleSnapshot`（frozen）：`package_id`、`source`（入口源码）、`module_file: Path`、`files: Mapping[str, str | bytes]`
  （相对 posix 路径 → 内容只读映射）、`entry`（入口相对路径）、`root: Path | None`。
- **采集口径（`collect_plugin_files`）**：仅收集插件根下常规文件（相对 posix 路径）；**符号链接不跟随、不采集**；
  跳过 `__pycache__` / `node_modules` / 隐藏目录与隐藏文件 / 快照临时目录前缀 `xadmin_plugin_snapshot_` /
  `.pyc` / `.pyo`；单文件 > `_MAX_SNAPSHOT_FILE_BYTES`（2 MB）、总数 > `_MAX_SNAPSHOT_FILES`（1000）或累计 >
  `_MAX_SNAPSHOT_TOTAL_BYTES`（16 MB）的文件跳过。`.py` 源码保留 `str`（非法 UTF-8 时退回 `bytes`），
  其他资源（清单 / 配置 / 模板 / 词条 JSON / 二进制等）以原始 `bytes` 保存；`collect_plugin_sources` 仍返回
  仅 `.py` 的字符串映射（兼容既有调用）。
- 入口源码优先取模块属性 `__xadmin_plugin_source__`（加载时保留文本），其次 `inspect.getsource`，最后读磁盘；
  其他文件取捕获时磁盘当前态。
- 回滚：`load_snapshot_module(snapshot, generation)` 把快照物化到 `tempfile.mkdtemp(prefix="xadmin_plugin_snapshot_")`
  （`materialize_snapshot`：保持相对布局，`str` 写 UTF-8 文本 / `bytes` 写字节，拒绝绝对路径 / `..` / 空段；
  写盘失败清理半成品后上抛），再按入口相对路径以 `compile + exec` 加载**全新 generation** 模块（`plugin_root`
  指向快照目录，入口对同目录 / 包内辅助模块的相对与绝对导入均解析到快照内容），并把快照目录记在模块属性
  `__xadmin_snapshot_dir__` 供卸载清理；加载失败清理临时目录并包装为 `PluginLoadError`。
- 子进程模式：热切换前 `ensure_subprocess_snapshot(record, snapshot)` 物化旧快照并把 `record.module_file` /
  `status.module_path` 指向快照入口（清理上一个快照目录）；回滚时将旧快照物化到独立临时目录，以快照入口与
  根目录启动旧版本 worker——worker 的 `cwd`、入口 `__file__`、上下文 `path` 均指向物化快照根，资源文件
  （`data.json` / `templates/*` 等）按快照内容读取。
- **资源与 helper 损坏 / 删除恢复**：磁盘 `.py` helper 或资源文件被改坏 / 删除时，只要旧快照存在且新版本装配
  失败，回滚重建的旧模块 / 旧 worker 仍按快照里的旧 helper 与旧资源恢复运行。
- 临时目录生命周期：重复失败只保留当前一份快照目录（新物化前 / 清理旧目录）；后续成功热切换、`teardown`、
  `unload`、卸载模块时清理（`cleanup_snapshot_dir`：`shutil.rmtree(..., ignore_errors=True)` + 异常隔离，
  不阻塞状态迁移）。
- 回滚失败（快照不可用但原本有模块，或回滚装配再次失败）才把状态降级为 `failed` 并写入 `last_error`；
  `discovered` 状态热更新只刷新描述符与状态，`failed` 状态热更新后重新 `load`。

## 六、参考

- 源码：`packages/xadmin-common/common/core/plugin/lifecycle_loader.py`、`lifecycle_imports.py`、
  `lifecycle_subprocess.py`、`lifecycle_worker.py`、`lifecycle_worker_server.py`、`lifecycle_snapshot.py`、
  `lifecycle_snapshot_store.py`、`lifecycle_hotswap.py`、`lifecycle_runtime.py`、`lifecycle_callbacks.py`、
  `lifecycle_events.py`、`lifecycle_observability.py`
- 测试：`tests/unit/common/plugin/test_lifecycle_import_isolation.py`、`test_lifecycle_worker.py`、
  `test_lifecycle_snapshot_files.py`、`test_lifecycle.py`
