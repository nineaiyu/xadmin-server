# 插件生命周期与上下文 API 参考（后端）

> 从 [plugin-api-reference.md](plugin-api-reference.md) 拆出的**插件入口、上下文、持久 worker、
> 生命周期、全文件快照与 runtime JSON 存储 / 种子**参考；以源码为准。
> SDK 总览见 [plugin-api-reference.md](plugin-api-reference.md)，CLI / HTTP 见 [plugin-api-reference-cli.md](plugin-api-reference-cli.md)，
> 前端 SDK 见 [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)，架构见 [plugin-framework.md](../architecture/plugin-framework.md)。

## 一、插件入口与隔离导入

**`plugin.py` 查找顺序**（`common.core.plugin.lifecycle_loader.resolve_module_file`）：① 描述符显式 `module`
（存在但缺失抛 `PluginLoadError(stage="resolve")`）；② `<root>/plugin.py`；③ `<root>/<package-id>/plugin.py`；
④ `<root>/<backend.apps[0]>/plugin.py`；都不存在则为声明式插件（无运行时模块，以空上下文完成 load / enable）。

**可选导出函数**（`inprocess` 模式经权限作用域 + 沙箱 `PluginContext.execute` 执行；失败转 `PluginLoadError` 或告警）：
`register(ctx)`（启用装配，含禁用后重新启用）、`on_load(ctx)`、`on_enable(ctx)`（`register` 之后）、
`on_disable(ctx)`（禁用时、撤销注册之前）、`on_unload(ctx)`（卸载时、清理之前）、
`on_activate(ctx)` / `on_deactivate(ctx)`（托管宿主旁路回调：`activate` / `deactivate` 仅对已启用且声明该回调的插件执行，失败隔离不改状态，见 §四）、
`handle_hook(event, payload)`（每次生命周期转换，异常隔离）。语义建议：`register` / `on_enable` / `on_disable` 为进程本地、幂等、快速的注册 / 撤销动作；全局一次性副作用（写库、外部注册、一次性初始化）放 `on_activate` / `on_deactivate`。

**隔离导入（`common.core.plugin.lifecycle_imports.PluginImportContext`）**：入口模块使用唯一 generation 名
`_xadmin_runtime_plugin_<safe_id>_<generation>`，以独立 package 语义（带 `__path__` 指向入口目录）由
`compile + exec` 直接加载，不经过会写字节码缓存的文件加载器（**不产生 `.pyc`**）；加载时把入口源码挂在
`__xadmin_plugin_source__`，快照加载目录挂在 `__xadmin_snapshot_dir__`。

- 模块的 `__builtins__.__import__` 替换为上下文解析器：**绝对导入**优先在入口目录 / 插件根解析（命中即在私有
  命名空间 `<入口模块>.__xadmin_abs__.<name>` 下加载私有副本），未命中回落宿主标准导入；**相对导入**在同一
  私有命名空间内解析（含子包、辅助模块内部的相对 / 绝对导入）；辅助模块沿用同一解析器。
- **不修改全局 `sys.path` / `sys.meta_path`**，插件目录不暴露给宿主其他线程；插件目录不产生 `__pycache__`。
- 插件绝对导入的顶层模块使用私有命名空间副本，**不与宿主或其他插件共享同名顶层模块的 `sys.modules` 缓存**。
- 卸载 / 重载 / 失败回滚按模块名前缀清理生成模块与全部私有辅助模块（`unload_plugin_module`）。
- **残余边界**：插件内部显式调用 `importlib.import_module("helper")` 等动态导入不走替换后的 `__import__`，
  仍走宿主标准导入并命中宿主同名模块；插件应使用常规 `import` / `from ... import` 语句。宿主同名模块与插件
  同名辅助模块**互不串扰**；并发加载由进程内导入锁串行化。

## 二、插件上下文与生命周期载荷（`common.core.plugin.context`）

构造：`PluginContext(manifest, *, security_context=None, sandbox_policy=None, container=None, host_container=None,
extensions=None, sandbox_manager=None, metadata=None)`；工厂
`create_plugin_context(manifest, *, host_container=None, policy=None, registry=None, sandbox_manager=None, metadata=None)`。
属性：`manifest/package_id/version/security_context/sandbox_policy/container/host_container/extensions/sandbox_manager/metadata`、
`root -> Path`、`registered -> dict`、`storage -> PluginStorage`（`StorageContextMixin`，延迟创建，见 §六）；支持 `with`（退出 `cleanup()`）。

| 方法 | 签名 | 所需权限 | 清理时动作 |
| --- | --- | --- | --- |
| `provide_service` | `(token, factory, *, lifetime="singleton", dependencies=None, dispose=None, metadata=None, replace=False)` | `service.register` | 释放本地容器 |
| `resolve_service` | `(token, default=<未传>)` | —（先本地再宿主） | — |
| `scope` | `()` | — | 本地容器作用域 |
| `register_extension` | `(point_id, contribution_id, provider, *, priority=0, version="1", metadata=None, replace=False)` | `extension.register` | 经 `ensure_point_registration_allowed` 校验：`host_opt_in` 敏感点仅 `builtin`、`dev_mode=True` 或 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS` 放行，否则抛 `PluginPermissionError`（`XADM-PKG-410`）且无副作用；清理时撤销贡献 |
| `define_extension_point` | `(point_id, *, version="1", category="", description="", error_policy="isolate", metadata=None, replace=False)` | `extension.register` | 新建点经 `remove_point(point_id, remove_contributions=True, allow_standard=True)` 移除；覆盖既有定义则恢复原定义 |
| `on_event` | `(event_name, handler, *, priority=0)` | `event.subscribe` | 撤销订阅 |
| `provide_capability` | `(name, provider, *, version="1", replace=False, metadata=None)` | `capability.register` | 撤销能力/恢复被覆盖旧能力 |
| `emit_event` | `(name, payload=None, *, version="1") -> int` | `event.publish` | — |
| `register_lifecycle_hook` | `(handler, *, contribution_id=None, priority=0) -> str` | `extension.register`（挂 `core.lifecycle.hook`） | 撤销钩子 |
| `register_route` | `(pattern, handler, *, methods=None, name="", metadata=None, replace=False) -> RouteRecord` | `route.register` | pattern 必须以 `^/api/xadmin-ext/<package_id>/` 开头（否则 `RuntimeRouteError`），自动附加 `metadata["requires_auth"]=True`；从进程级路由表按对象身份撤销（`discard(record)`）；`registered["routes"]` 计数 |
| `register_menu` | `(menu_or_menus, *, contribution_id=None, priority=0, replace=False) -> str` | `extension.register` | 撤销 `core.menu.provider` 贡献；校验节点含非空字符串 `path` 与 mapping `meta`，未指定 `contribution_id` 时自动分配 `<package_id>.menu[.N]` |
| `register_menu_provider` | `(provider, *, contribution_id=None, priority=0, replace=False) -> str` | `extension.register` | 撤销 `core.menu.provider` 贡献（动态菜单提供方） |
| `translate` | `(key, default=None, language=None) -> str` | —（只读包内词条） | 不清缓存；延迟创建并缓存 `PackageTranslator(self.root)`（`_lock` 保护、翻译在锁外），无 root 返回 `default` 或 `key` |
| `storage`（属性） | `PluginStorage`：`get` / `list` / `set` / `delete` / `clear` / `seed` | `data.read`（读）/ `data.write`（写） | **不清数据**；持久化语义独立于禁用 / 卸载，需显式 `clear(collection)`（见 §六） |
| `execute` | `(fn, *args, fallback=<未传>, key="", **kwargs) -> SandboxResult` | 在权限作用域内按插件沙箱策略执行 | — |
| `execute_remote` | `(target, payload=None, fallback=<未传>, key="", extra_env=None, *, args=None, kwargs=None) -> SandboxResult` | `sandbox.spawn` | — |
| `cleanup` | `() -> list[str]` | — | 逆序撤销回调（异常隔离）→ `container.clear()` → 拥有沙箱时 `shutdown(wait=False)`；幂等 |

**生命周期载荷**（`core.lifecycle.hook` 与 `core.plugin.lifecycle` 事件共用）：
`{"hook": "enable", "package_id": "my_notes", "version": "0.1.0", "state": "enabled", "error": "（仅失败时携带）"}`；
`hook` 取 `load`/`enable`/`disable`/`unload`/`failed`/`reload`/`update`；领域事件由
`emit_event("core.plugin.lifecycle", payload, version="1", source="xadmin")` 广播，可用 `ctx.on_event` 订阅。
`handle_hook` 在 `subprocess` 模式经持久 worker 执行（见 §三），异常只记日志不阻断迁移。

**领域事件与出箱内核（`common.core.events`）**：`DomainEvent` 新增 `event_id` / `occurred_at`（`compare=False` 保持既有相等语义）；`emit_event(..., event_id=None)` 自动生成 `event_id` 与 UTC `occurred_at`，**先调用全部 outbox sink**（`register_event_outbox` / `unregister_event_outbox` / `list_event_outboxes` / `reset_event_outboxes`，异常隔离）再本地分发（无本地订阅也调用 sink），返回本地成功投递数；`dispatch_event(event) -> EventDispatchReport(delivered, failed, errors)` 仅分发本地订阅（不触发 sink），单 handler 失败隔离计入 `failed` / `errors`。出箱服务与 `xadmin_outbox` 见 [plugin-api-reference-cli.md](plugin-api-reference-cli.md)。

**路由与菜单注册**：`register_route` 写入进程级 `RuntimeRouteRegistry`（`get_runtime_route_registry()`）；`register_menu` / `register_menu_provider` 登记 `core.menu.provider` 贡献（走 `register_extension` 并自动撤销，未指定 `contribution_id` 时自动分配 `<package_id>.menu[.N]`）。`inprocess` 走 `PluginContext`；`subprocess` 走声明式代理，并可经 `xadmin_host.register_menu` / `xadmin_host.register_route` 注册静态菜单与宿主代理路由（worker 顶层函数；pattern 同样强制宿主保留前缀）。

**runtime 路由注册表（`common.core.plugin.routes`）**：线程安全进程级单例 `get_runtime_route_registry()` / `reset_runtime_routes()`；`RUNTIME_ROUTE_PREFIX="/api/xadmin-ext"`、`runtime_route_prefix(package_id)`（非法 id 抛 `RuntimeRouteError`）；`RuntimeRouteError(ValueError)`、`RouteRecord(pattern, handler, methods=None, package_id="", name="", metadata={})`（`allows(method)`）、`RouteMatch(route, kwargs, path, method)`。`register(pattern, handler, *, methods=None, package_id="", name="", metadata=None, replace=False, enforce_prefix=False)`：`pattern` 非空可编译正则（`re.match`）；`enforce_prefix=True` 校验保留前缀（`PluginContext` / `xadmin_host` 传入）；同 `(pattern, methods)` 冲突抛 `RuntimeRouteError`（`replace=True` 替换），按注册顺序首个匹配；`match` / `unregister` / `unregister_route` / `discard` / `list_routes` / `describe` / `has_routes` / `clear` 返回快照副本。`PluginContext.register_route` 权限 `route.register`，自动附加 `metadata["requires_auth"]=True`；handler 支持 callable `(request, **kwargs) -> HttpResponse` 或 DRF `APIView` 类 / `as_view()`；`cleanup()` 经 `discard(record)` 撤销，`registered["routes"]` 计数。相关符号经 SDK 导出。
`server/middleware.py::RuntimePluginRouteMiddleware`：sync / async 双模，`has_routes()` 为假零开销旁路；命中路由先走 DRF 认证（cookie 的非安全方法须同源 `Origin` / 可信 `Referer`，缺失或恶意 403；未认证返回 401 JSON `{"code":1001,"detail":"未登录或登录已过期","data":null}`），再执行 `enforce_auth_policy`（fail-closed）与 `permission`；`XADMIN_RUNTIME_ROUTE_AUTH=0` 仅在 `DEBUG` 或 `XADMIN_DEV_MODE` 生效；命中时类视图 `as_view()`、普通 callable 直接调用并传 `**match.kwargs`，响应必须为 `HttpResponse`，未渲染 DRF `Response` 调用 `render()`；注册在 `ApiLoggingMiddleware` 之后、`EndMiddleware` 之前，外层仍有认证 / 拦截 / 会话 / CSP / API 日志；不经 URL 解析与 view 中间件，CSRF `process_view` 不作用于 runtime 路由；边界汇总见 [plugin-framework.md](../architecture/plugin-framework.md) §四。

**包级词条翻译（`common.core.package.i18n`）**：包根 `locales/<lang>.json`（嵌套 dict 展平点分 key；叶子转 str；坏 JSON / 非对象告警跳过）；`available_languages(root)`、`load_package_locales(root)`、`PackageTranslator(root, default_language="en")`（延迟加载、`RLock`、`reload()`、`translate(key, default=None, language=None)`、`has_key`、`catalog`）、`translate_package_message(...)`。语言解析：显式 `language`（归一化 → 主语言前缀）→ Django `get_language()` → `default_language` → `en` → `zh` → 首个可用；缺失回退 `default` / `key`；导入期不读 Django settings。仅 JSON，不支持 YAML / `.po`，与宿主 gettext 独立；入口经 SDK 导出。

## 三、`sandbox.mode="subprocess"` 契约与持久 worker

插件源码**永不导入宿主进程**。`load` 仅对入口做 AST 预检（读取 / 语法错误抛 `PluginLoadError(stage="resolve")`）；
仅支持 `on_load` / `on_enable` / `on_disable` / `on_unload` / `on_activate` / `on_deactivate` / `handle_hook`（缺入口或该回调视为成功、不派生进程）。
**不调用 `register(ctx)`**，不提供宿主 `PluginContext` 对象（服务注册面仍不提供，需要时用 `inprocess`；
外部函数调用可经 `PluginContext.execute_remote`，需 `sandbox.spawn`）。

**声明式 Host 代理（`on_load` / `on_enable` 返回值）**：子进程插件可返回
`{"extensions": [{"point_id","contribution_id","handler","priority","version","metadata","replace"}],
"capabilities": [{"name","provider","version","metadata","replace"}],
"events": [{"event","handler","priority"}]}`；宿主解析后按清单权限校验并经 `PluginContext`
注册**代理**（`extension.register` / `capability.register` / `event.subscribe`，权限不足按生命周期失败处理）。`on_load` 声明覆盖缓存，
`on_enable` 合并；`on_disable` / `unload` 由 `context.cleanup()` 逆序撤销。代理被调用时经持久 worker 的
`invoke` JSON-RPC 执行入口模块导出的同名顶层函数（`handler` / `provider`），受清单 `sandbox.timeoutMs` 约束；
参数 / 返回值须 JSON 可序列化（不可序列化按 `default=str` 处理），宿主透传的 `context` kw 会被代理丢弃（JSON 协议）；
事件 handler 收到 `{name, payload, version, source}` 字典（JSON 可序列化边界）。
声明记录存于 `PluginRecord.declared_extensions` / `declared_capabilities` / `declared_events`（内部字段，不进入 `PluginStatus` 序列化）；
解析辅助在 `lifecycle_declarations.py`，`parse_contribution_declarations` 返回 `(extensions, capabilities, events)`。

**运行期 Host API（`xadmin_host`，worker 内 `import xadmin_host`）**：worker 进程注入轻量代理模块（禁止插件直接 `import common.*`），
插件代码可在任意回调中主动向宿主发起受权限校验的请求（宿主在自身进程执行并回传 JSON 结果，异常转 `RuntimeError` 且保留
`XADM-PKG-410` 等错误信息；未知 method / 非法参数不杀 worker）：

| 方法 | 宿主权限 | 行为 |
| --- | --- | --- |
| `host_call(method, params=None)` | 由 method 决定 | 底层调用：worker 写 `{"type":"host_call","id","method","params"}`，宿主在 `_wait_response` 中回写 `{"id","ok","value"/"error"}`（沿用原超时预算） |
| `emit_event(name, payload=None, version="1") -> int` | `event.publish` | 调 `context.emit_event`（`source=package_id`），返回投递数 |
| `register_extension(point_id, contribution_id, handler, *, priority=0, version="1", metadata=None, replace=False)` | `extension.register` | `handler` 为入口顶层函数名，宿主经 `context.register_extension` 以 worker 代理注册（受敏感点 host opt-in 校验，未获批抛 `XADM-PKG-410`），`cleanup()` 自动撤销 |
| `provide_capability(name, provider, *, version="1", metadata=None, replace=False)` | `capability.register` | `provider` 为入口顶层函数名，宿主以 worker 代理登记，`cleanup()` 自动撤销 |
| `register_menu(menus, contribution_id=None, priority=0, replace=False)` | `extension.register` | 静态菜单节点贡献到 `core.menu.provider`（`menus` 为对象或对象数组），返回 `{"contribution_id": ...}`；`cleanup()` 自动撤销 |
| `register_route(pattern, handler, methods=None, name="", metadata=None, replace=False)` | `route.register` | `handler` 为 worker 顶层函数名；宿主登记代理视图：请求转单参数字典 payload（`method`/`path`/`query`/`headers`/`body`+`body_encoding`/`content_type`/`path_params`），worker 返回 `{status?, body?, headers?, content_type?, body_encoding?}` 构造响应（dict/list 默认 JSON，str 默认 text/plain；二进制走 base64）；worker 失败 / 非法返回 → 502 JSON；`cleanup()` 自动撤销 |
| `get_config(key=None, default=None)` | `settings.read` | 无 key 返回插件上下文摘要（package_id/version/path/metadata/permissions/mode/sandbox/manifest）；key 命中顶层或 metadata 返回该项，否则 `default` |

重入保护：宿主回调执行期间再次调用同一 worker 立即抛 `PersistentWorkerError`（防协议错乱 / 死锁）；事件总线按订阅者隔离异常。
路由 handler 仅支持同步 worker 顶层函数（ASGI 链经中间件 `sync_to_async` 分发）；响应 headers 过滤 hop-by-hop 头并校验换行符。

**持久 worker（`lifecycle_worker.PersistentPluginWorker` + `lifecycle_worker_server.py`）**：
每个插件一条 JSON lines RPC 通道，worker 进程内 `load` 一次入口模块并保留模块对象，后续 `on_load` /
`on_enable` / `on_disable` / `on_unload` / `on_activate` / `on_deactivate` / `handle_hook` 复用同一模块对象，**跨回调模块级状态（计数器 / 缓存 /
连接池等）保留**。插件 `print` 等 stdout 被重定向到 stderr，避免污染协议通道；worker 以脚本路径直接执行，
不导入 `common.core.plugin` 包，避免引入宿主依赖。**环境与导入加固**：`_worker_env(module_root=None, package_id="")`（`lifecycle_worker_env.py`）只透传 `PATH` / `LANG` / `LC_ALL` / `LC_CTYPE` / `TZ` / `TMPDIR` 并固定 `PYTHONIOENCODING=utf-8` / `PYTHONDONTWRITEBYTECODE=1` / `PYTHONUNBUFFERED=1`，不继承宿主 `os.environ` 与 `PYTHONPATH`；提供 `module_root` 时创建隔离数据目录并注入 `HOME` / `TMPDIR`（失败仅告警）；`_worker_command()` 按 `XADMIN_PLUGIN_WORKER_WRAPPER` > `XADMIN_PLUGIN_WORKER_ISOLATION`（默认 `auto`：有 `bwrap` 即最小只读绑定 + `--unshare-all`，缺 bwrap 告警回退；`off` 显式关闭）选择隔离；清单 `memoryMb` / `cpuSeconds` 为 0 时 `load` 请求默认 256 MB / 300 秒；`_HostImportBlocker` 阻止导入宿主顶层模块（不拦 `settings`）。**回退 / 关闭时无 OS 隔离**：同用户可读宿主文件、可联网；`rlimit` 仅 POSIX best-effort；建议容器隔离。

| 事件 | worker 行为 |
| --- | --- |
| `load` | 子进程模式且入口声明了子进程回调时 `ensure_callback_worker` 启动 worker（`generation=1, pid=新进程`）并执行 `on_load`（返回值可携带声明式扩展点 / 能力声明）；无回调不派生进程 |
| `enable` | 同启用周期复用存活 worker（pid / generation 不变、模块状态保留），跳过 `register`，执行 `on_enable`（声明合并注册代理）；`restarts = generation - 1` |
| `invoke`（扩展点 / 能力代理调用） | `PersistentPluginWorker.invoke(function, args=None, kwargs=None)` 发送 `op="invoke"`，worker 调用入口模块顶层可调用函数（JSON args/kwargs，返回值 JSON 可序列化），受 `timeoutMs` 约束；失败 / 超时抛 `PersistentWorkerError` |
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
| `KNOWN_CALLBACKS` | `("register", "on_load", "on_enable", "on_disable", "on_unload", "on_activate", "on_deactivate", "handle_hook")` |
| `SUBPROCESS_CALLBACKS` | `("on_load", "on_enable", "on_disable", "on_unload", "on_activate", "on_deactivate", "handle_hook")`（`register` 不支持；`CALLBACK_NAMES` 同此 7 项，不参与声明式注册回调） |
| `DECLARATION_CALLBACKS` | `("on_load", "on_enable")`（返回值可携带声明式注册） |
| `probe_entry_callbacks(package_id, entry_file)` / `defined_callbacks` / `defined_subprocess_callbacks` | AST 预检（不执行）；读取 / 语法错误抛 `PluginLoadError(stage="resolve")` |
| `build_context_payload(descriptor, *, root=None)` | 构造 §三 的只读上下文 payload |
| `parse_contribution_declarations(package_id, payload)` / `apply_declaration_payload(record, context, payload, *, stage)` | 解析声明并注册宿主代理（`on_load` 覆盖、`on_enable` 合并） |
| `ensure_record_worker` / `ensure_callback_worker` / `stop_record_worker` / `sync_record_worker` | 持久 worker 启动 / 复用 / 关闭 / 状态同步 |
| `run_subprocess_hook(record, payload)` | 在持久 worker 执行 `handle_hook`（无回调 / 无活跃 worker 返回 `None`） |
| `invoke_lifecycle_callback(...)` | 一次性 `SubprocessSandbox` 回调调用（旧 / 无 record 路径）；持久 worker 路径见 `_run_persistent_callback` |
| `PersistentPluginWorker.info()` / `invoke(function, args=None, kwargs=None)` | 返回 §三 的 `worker` 状态字典 / 经持久 worker 调用入口顶层函数 |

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
**并发锁（`PluginLockMixin`，`lifecycle_locks.py`）**：全局 `RLock` 只保护记录表 / 状态字段提交 / 最近转换 / 审计回调等短临界区，
**不在持锁时执行插件回调或生命周期通知**；每插件独立 `RLock` 串行同插件 `load/enable/disable/unload/remove/reload/update`，
不同插件互不阻塞（获取顺序固定「单插件锁 → 全局锁」，`_plugin_scope` 在单插件锁内执行、`lifecycle_hotswap` 复用同一作用域）。
`PluginRecord` 内部字段 `declared_extensions` / `declared_capabilities` / `declared_events` 保存子进程声明式注册记录，不进入 `PluginStatus` 序列化。

| 方法 | 行为 |
| --- | --- |
| `register(source, *, module="", metadata=None)` | 校验清单（宿主 + SDK），初始 `discovered`；重复 id → `PluginRegistrationError(XADM-PKG-201)`；非法 → `PluginValidationError` |
| `load(package_id)` | 先执行 `permission_policy.execution_denial(manifest)`（严格模式拒绝 `unverified` 非 subprocess / 非 dev，抛 `PluginLoadError(stage="validate")`）；`discovered`/`failed` → `loaded` 并导入（或 AST 预检）入口、`on_load`、固化全文件源码快照、刷新 `callbacks`；`subprocess` 且入口有回调时启动持久 worker 并记录 `worker`；`disabled` → 仅恢复状态并广播，不重新导入；失败清理置 `failed` 并抛 `PluginLoadError(stage="load")` |
| `enable(package_id)` | `discovered` 自动 `load`；`inprocess` 依次 `register(ctx)`、`on_enable(ctx)`；`subprocess` 跳 `register`，复用 / 启动 worker 后仅执行 `on_enable` 回调；失败清理置 `failed`，抛 `PluginLoadError(stage="enable")`；`on_activate` 旁路失败不回滚已启用状态 |
| `disable(package_id)` | `enabled` → `disabled`：`on_disable(ctx)`（异常隔离）+ `context.cleanup()` 逆序撤销；`subprocess` 持久 worker 优雅关闭（`worker.alive=false`，句柄保留）；模块 / 上下文保留在记录中便于快速重新启用，回调错误写入 `last_error`（不抛） |
| `activate(package_id)` / `deactivate(package_id)` | 旁路激活 / 停用回调：仅对已启用且声明 `on_activate` / `on_deactivate` 的插件在权限作用域 + 沙箱内执行；返回 `bool`，失败隔离且**不改变状态**（写 `last_error`）；托管宿主 `sync()` 调用，DB 后端经 `claim_activation` 单写 |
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
（按 `KNOWN_CALLBACKS` 固定顺序，仅列实际存在且可调用的）；`subprocess` 模式按入口源码 AST 顶层定义（`FunctionDef` / `AsyncFunctionDef` / `ClassDef` / 赋值与
注解赋值目标）筛选同一已知名列表（预检读取 / 语法错误时返回空元组；源码定义 `register` 也会列出，但子进程
模式不调用它）；持久 worker 的 `status.worker["callbacks"]` 另取 worker `load` 响应的可调用回调名（不含
`register`）。`describe()` 与 `health()` 的 `plugins[]` 中 `callbacks` / `worker` 以 JSON 友好形式输出。

## 五、全文件快照与回滚（`lifecycle_snapshot` / `lifecycle_snapshot_store`，内部模块）

- 装载成功时 `capture_record_sources` 固化 `record.source_snapshot`；热切换前 `capture_module_snapshot` 取当前
  快照（优先复用已固化快照，否则由模块保留源码 / 磁盘重新捕获）；热重载 / 热更新在单插件锁作用域内执行（不持全局锁跑回调）。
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
  `unload`、卸载模块时清理（`cleanup_snapshot_dir`，异常隔离）。
- 回滚失败（快照不可用但原本有模块，或回滚装配再次失败）才把状态降级为 `failed` 并写入 `last_error`；
  `discovered` 状态热更新只刷新描述符与状态，`failed` 状态热更新后重新 `load`。

## 六、runtime 插件 JSON 存储与声明式种子（`common.core.plugin.storage`）

为 runtime 插件（无需 Django 迁移的形态）提供按 `(package_id, collection, key)` 隔离的 JSON 记录存储与幂等种子能力，
与 Django 模型 / 迁移（installed 形态）并行；SDK 导出 `PluginStorage`、`StorageBackend`、`InMemoryStorageBackend`、
`StorageContextMixin`、`get_storage_backend`、`register_storage_backend`、`reset_storage_backend`。

**`PluginStorage`（`context.storage`）**：

| 方法 | 签名 / 行为 | 权限 |
| --- | --- | --- |
| `get` | `get(collection, key, default=None)`；不存在返回 `default` | `data.read` |
| `list` | `list(collection, *, limit=100, offset=0)`；按 key 升序返回 `[{"key", "data"}]`（分页参数非负整数） | `data.read` |
| `set` | `set(collection, key, data)`；`data` 必须 dict 且可 JSON 序列化 | `data.write` |
| `delete` | `delete(collection, key) -> bool`；返回是否确有删除 | `data.write` |
| `clear` | `clear(collection) -> int`；清空集合返回删除数量 | `data.write` |
| `seed` | `seed(collection, items, *, key_field="key", overwrite=False) -> int`；`items` 为 dict 序列，缺 `key_field` 抛 `ValueError`；`overwrite=False` 仅新增（幂等返回 0）、`overwrite=True` 覆盖并计写入数 | `data.write` |

- **校验与隔离**：`collection` 非空且 ≤128、`key` 非空且 ≤255；数据按 `package_id` 隔离且读写均深拷贝；权限不足抛 `XADM-PKG-410`。
- **后端**：`StorageBackend` ABC（`get` / `set` / `delete` / `list` / `clear` / `seed` + 非抽象 `clear_package` / `count_package`，`collection=None` 表示该包全部集合）；默认进程级后端 `InMemoryStorageBackend`（线程安全 + 深拷贝隔离，进程重启丢失），宿主可经 `register_storage_backend(backend)` 注入持久化实现（`get_storage_backend()` / `reset_storage_backend()`）。
- **上下文**：`PluginContext` 继承 `StorageContextMixin`，`context.storage` 延迟创建并绑定 `package_id` 与安全上下文；`context.cleanup()` **不清数据**，卸载默认也不清 `RuntimePluginRecord`，清理需显式 `storage.clear(collection)` 或 CLI `xadmin runtime clear-storage <id> [--collection <c>] [--confirm <id>] [--dry-run] [--json]`（缺确认 `XADM-PKG-407`，目录不存在也可清）。
- **声明式种子（清单 `runtime.seeds`）**：数组条目 `{collection, file, keyField?="key", overwrite?=false}`，`file` 为包内安全相对路径，未知键 / 非法值报 `XADM-PKG-102`；`load_declared_seeds(package_id, manifest, root, *, backend=None) -> int` 读取 JSON 对象数组并调 `backend.seed(...)`（缺文件 / 坏 JSON / 越界路径抛 `ValueError`）；生命周期在 `load` / `enable` / 热更新 / 回滚回调前灌入（宿主受信操作，不要求 `data.write`；失败使加载失败，重复 enable 幂等）。

**Django ORM 后端（`devtools/services/plugin_runtime_storage.py`）**：

- `DjangoPluginStorageBackend` 基于 `devtools/models.py::RuntimePluginRecord`（表 `devtools_runtime_plugin_record`，唯一约束 `uniq_devtools_runtime_plugin_record`，迁移 `0002_runtimepluginrecord.py`）：`set` 用 `update_or_create`，`seed` 在单事务内逐项 `get_or_create` / `update_or_create`（唯一约束并发冲突回退为更新 / 跳过），返回值语义与内存后端一致。
- `register_django_storage_backend()` 幂等把进程级后端切到 ORM 实现；`DevtoolsConfig.ready()` 注册（数据库未就绪 / 导入失败只记日志，不阻断宿主启动）。
- **边界**：Django 模型 / 迁移仍走 installed 形态；runtime 插件通过 JSON 存储获得无迁移持久化，不提供模型关系 / 迁移语义。

## 七、运行时宿主制品拉取与卸载（`plugin_runtime_artifacts.py` / `plugin_artifact_store.py`）

- **`install_archive_files(..., record_installation=True)`**：落位成功后 `store_package_artifact` 写 `PackageArtifact`、`prune_package_artifacts` 按最新 sha 清理旧制品，并 `record_archive_install` 写 `PackageInstallation`；`record_installation=False` 供远端拉取，只落位代码与前端扩展，不重写安装记录 / 制品库。
- **`RuntimePluginHost.sync()`**：DB 后端在 `discover()` 前执行 `_ensure_remote_artifacts_locked()`：对已启用 `runtime_archive` 且本节点缺失有效插件目录的包，取制品字节、校验 sha256、写 `<root>/.artifact-*.xadminpkg` 临时文件并以 `overwrite=False`、`policy="allow-unsigned"`、`record_installation=False` 落位（`finally` 删临时文件），不改 `path`、不调 `claim_activation`；本地已有同 id 有效目录时跳过。问题码 `XADM-PKG-404`（缺制品）/ `402`（摘要不一致）/ `409`（落位失败）记入 `sync()["problems"]`，不阻断其他插件。
- **`RuntimePluginHost.remove_archive(package_id) -> dict`**：持锁 + `control_plane_lock` 删除本地目录 / `.history` / 启用意图 / 安装记录 / 制品并 `sync()`，返回与 install 同形载荷；`_remove_missing_locked` 仅在安装记录 `path` 属本节点前缀时清制品。
- **制品库函数（`plugin_artifact_store.py`）**：`artifact_max_bytes()`（`XADMIN_PLUGIN_ARTIFACT_MAX_BYTES` > 同名 settings > 默认 8 MiB）、`store_package_artifact`、`fetch_package_artifact`、`get_package_artifact_record`、`delete_package_artifacts`、`prune_package_artifacts`、`list_package_artifacts`（容错，失败告警返回空值）。

## 八、参考

- 源码：`packages/xadmin-common/common/core/plugin/lifecycle_loader.py`、`lifecycle_imports.py`、
  `lifecycle_subprocess.py`、`lifecycle_worker.py`、`lifecycle_worker_server.py`、`lifecycle_snapshot.py`、
  `lifecycle_snapshot_store.py`、`lifecycle_hotswap.py`、`lifecycle_runtime.py`、`lifecycle_callbacks.py`、
  `lifecycle_events.py`、`lifecycle_observability.py`
- 存储与制品：`packages/xadmin-common/common/core/plugin/storage.py`、`packages/xadmin-devtools/devtools/services/plugin_runtime_storage.py`、`plugin_runtime_artifacts.py`、`plugin_artifact_store.py`、`packages/xadmin-devtools/devtools/models.py`
- 测试：`tests/unit/common/plugin/test_lifecycle_import_isolation.py`、`test_lifecycle_worker.py`、
  `test_lifecycle_snapshot_files.py`、`test_lifecycle.py`、`test_security_hardening.py`、
  `tests/unit/devtools/test_plugin_artifact_distribution.py`、`tests/unit/devtools/test_event_outbox.py`
