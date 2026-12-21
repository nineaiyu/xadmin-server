# 插件生命周期与上下文 API 参考（后端）

> 从 [plugin-api-reference.md](plugin-api-reference.md) 拆出：插件入口、上下文、持久 worker、生命周期、快照、存储 / 种子与宿主制品；以源码为准。SDK 总览 [plugin-api-reference.md](plugin-api-reference.md)；CLI / HTTP [plugin-api-reference-cli.md](plugin-api-reference-cli.md)；前端 [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)；架构 [plugin-framework.md](../architecture/plugin-framework.md)。

### 命名口径

声明式 `xadmin.json` / `xadmin.extension.json` / JSON Schema 用 camelCase；Python API / HTTP / CLI JSON / 声明 payload 用 snake_case；TS SDK 内存 API 用 camelCase；`metadata.execution` 策略子树统一 snake_case（`timeout_ms` / `max_concurrency` / `circuit_breaker_threshold` / `breaker_scope`；`ExtensionHub` 仍兼容 camel 输入）；REST / CLI 既有字段（`package_id` / `requires_restart` / `point_id` 等）保持不动。

**SDK 导出面（WS）**：`common.plugin_sdk.AsyncJsonWebsocket` / `xadmin.sdk.AsyncJsonWebsocket`（实现内核 `common.core.ws.base.AsyncJsonWebsocket`；`is_authenticated()` 判登录态，`reject(code, reason="")` 先 `accept()` 再 `close(code)`，业务包 `message.ws.base.AsyncJsonWebsocket` 继承内核基类）。

## 一、插件入口与隔离导入

**`plugin.py` 查找顺序**（`common.core.plugin.lifecycle_loader.resolve_module_file`）：① 描述符显式 `module`（缺失抛 `PluginLoadError(stage="resolve")`）→ ② `<root>/plugin.py` → ③ `<root>/<package-id>/plugin.py` → ④ `<root>/<backend.apps[0]>/plugin.py`；均无则声明式插件。

**可选导出函数**（`inprocess` 经权限作用域 + 沙箱 `PluginContext.execute` 执行；失败转 `PluginLoadError` 或告警）：`register(ctx)`（启用装配，含禁用后重新启用）、`on_load(ctx)`、`on_enable(ctx)`（`register` 之后）、`on_disable(ctx)`（禁用时、撤销注册之前）、`on_unload(ctx)`（卸载时、清理之前；`enabled → unload` 先 `on_disable`）、`on_activate(ctx)` / `on_deactivate(ctx)`（托管宿主旁路回调：仅已启用且声明回调的插件执行，失败隔离不改状态，见 §四）、`handle_hook(event, payload)`（每次转换，异常隔离）。`register` / `on_enable` / `on_disable` 进程本地、幂等、快速；全局一次性副作用放 `on_activate` / `on_deactivate`。

**隔离导入（`common.core.plugin.lifecycle_imports.PluginImportContext`）**：入口以唯一 generation 名 `_xadmin_runtime_plugin_<safe_id>_<generation>` 作为独立 package（带 `__path__` 指向入口目录）由 `compile + exec` 直接加载（**不产生 `.pyc`**）；源码挂 `__xadmin_plugin_source__`，快照目录挂 `__xadmin_snapshot_dir__`。

- `__builtins__.__import__` 替换为上下文解析器：**绝对导入**优先在入口目录 / 插件根解析（命中即在私有命名空间 `<入口模块>.__xadmin_abs__.<name>` 下加载私有副本），未命中回落宿主标准导入；**相对导入**在同一私有命名空间解析。
- **不改全局 `sys.path` / `sys.meta_path`**，不产生 `__pycache__`；顶层模块用私有命名空间副本，**不与宿主或其他插件共享 `sys.modules`**。
- 卸载 / 重载 / 失败回滚按前缀清理生成模块与全部私有辅助模块（`unload_plugin_module`）。
- **残余边界**：显式 `importlib.import_module(...)` 走宿主标准导入，应改用常规 `import`。并发加载由进程内导入锁串行化（默认 120s 超时，`XADMIN_PLUGIN_IMPORT_LOCK_TIMEOUT_SECONDS` 可调，0=不限）。

## 二、插件上下文与生命周期载荷（`common.core.plugin.context`）

构造：`PluginContext(manifest, *, security_context=None, sandbox_policy=None, container=None, host_container=None, extensions=None, sandbox_manager=None, metadata=None)`；工厂 `create_plugin_context(manifest, *, host_container=None, policy=None, registry=None, sandbox_manager=None, metadata=None)`。属性：`manifest/package_id/version/security_context/sandbox_policy/container/host_container/extensions/sandbox_manager/metadata`、`root -> Path`、`registered -> dict`、`storage -> PluginStorage`（`StorageContextMixin`，§六）；支持 `with`（退出 `cleanup()`）。

| 方法 | 说明（签名 / 权限 / 清理） |
| --- | --- |
| `provide_service(token, factory, *, lifetime="singleton", dependencies=None, dispose=None, metadata=None, replace=False)` | 权限 `service.register`；清理释放本地容器 |
| `resolve_service(token, default=<未传>)` | 先本地容器，再宿主容器仅 `metadata.plugin_accessible=True`；宿主回退按 `required_permission` 校验；不可解析抛 `ServiceNotRegisteredError`（含可用 token 或「当前宿主未提供服务 token」）；PEP 563 类 token 失败带注解提示；首批 `HOST_EVENT_PUBLISHER_TOKEN` / `HOST_SETTINGS_READER_TOKEN` / `HOST_REQUEST_SERVICE_TOKEN` |
| `provide_contract(name, provider, *, version=None) -> provider` | 须本包清单 `contracts.provides` 声明；未声明 `XADM-PKG-214`、核心契约 `XADM-PKG-211`、重复提供 `XADM-PKG-215`；写内核级 `ContractRuntimeRegistry`，清理 / 禁用自动撤销 |
| `require_contract(name, major=None) -> provider` | 宿主核心契约（`common.contracts.__all__`）取层 1，否则解析已启用插件提供方（缺失 / 主版本不匹配 `ContractRuntimeError` `XADM-PKG-205`）；`major` 缺省取清单 `contracts.requires`；提供方禁用失效、重新启用恢复 |
| `scope()` | 本地容器作用域 |
| `register_extension(point_id, contribution_id, provider, *, priority=0, version="1", metadata=None, replace=False)` | 权限 `extension.register`；经 `ensure_point_registration_allowed`：`core.auth.policy` / `core.http.interceptor` / `core.menu.provider` 仅 `builtin`、`dev_mode=True` 或 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS` 放行，否则 `PluginPermissionError`（`XADM-PKG-410`）无副作用；清理撤销贡献 |
| `define_extension_point(point_id, *, version="1", category="", description="", error_policy="isolate", metadata=None, replace=False)` | 权限 `extension.register`；标准点 / 宿主保留元数据（`execution` / `security` / `host_owned`）拒绝（`XADM-PKG-411` `host_point_protected` / `XADM-PKG-412` `reserved_metadata`；未知点 `XADM-PKG-413`、别名环 `XADM-PKG-414`）；新建点经 `remove_point(..., allow_standard=True)` 移除；覆盖既有恢复 `stability` / `metadata` |
| `on_event(event_name, handler, *, priority=0)` | 权限 `event.subscribe`；撤销订阅；经 `execute` 在插件沙箱与权限作用域同步执行（超时 / 并发 / 熔断 / 异常计订阅方失败），身份 `<包 id>:<qualname>[@<代码首行号>]`；subprocess 代理原样登记补身份 |
| `emit_event(name, payload=None, *, version="1") -> int` | 权限 `event.publish` |
| `register_lifecycle_hook(handler, *, contribution_id=None, priority=0) -> str` | 权限 `extension.register`（挂 `core.lifecycle.hook`）；撤销钩子 |
| `register_route(pattern, handler, *, methods=None, name="", metadata=None, replace=False) -> RouteRecord` | 权限 `route.register`；pattern 须 `^/api/xadmin-ext/<package_id>/` 开头否则 `RuntimeRouteError`（`XADM-PKG-415`）；自动 `metadata["requires_auth"]=True`；入参错 `RuntimeRouteTypeError`（`XADM-PKG-416`）；按对象身份 `discard(record)`；`registered["routes"]` 计数 |
| `register_menu(menu_or_menus, *, contribution_id=None, priority=0, replace=False) -> str` | 权限 `extension.register`；校验字段白名单 / path / component / meta（≤16 KB）/ 深度（≤8），非法抛 `RuntimeRouteError`；缺省分配 `<package_id>.menu[.N]`；撤销 `core.menu.provider` 贡献 |
| `register_menu_provider(provider, *, contribution_id=None, priority=0, replace=False) -> str` | 权限 `extension.register`；撤销 `core.menu.provider` 贡献 |
| `translate(key, default=None, language=None) -> str` | 无权限；延迟缓存 `PackageTranslator(self.root)`（无 root 返回 `default` / `key`，`cleanup()` 不清） |
| `storage`（属性） | `PluginStorage`：`get` / `list` / `set` / `delete` / `clear` / `seed`，读 `data.read` / 写 `data.write`；**清理 / 卸载不清数据**（§六） |
| `execute(fn, *args, fallback=<未传>, key="", **kwargs) -> SandboxResult` | 权限作用域 + 插件沙箱策略执行 |
| `execute_remote(target, payload=None, fallback=<未传>, key="", extra_env=None, *, args=None, kwargs=None) -> SandboxResult` | 权限 `sandbox.spawn` |
| `cleanup() -> list[str]` | 逆序撤销回调（异常隔离）→ `container.clear()` → `shutdown(wait=False)`；幂等 |

**运行期契约与启用期复核**：`provide_contract` 写入内核级 `ContractRuntimeRegistry`（`common.core.plugin.contracts_runtime`，随上下文撤销）；`require_contract` 动态解析（提供方禁用失效、重新启用恢复）。`enable()` 在 `register(ctx)` 前调 `ensure_manifest_requires_available` 复核 `contracts.requires` 主版本（核心契约层 1 满足，否则须已启用提供方且主版本匹配），否则拒绝启用、置 `failed` 并抛 `PluginLoadError`（`code="XADM-PKG-205"`）。`ExtensionPointError` 稳定码 `XADM-PKG-411/412/413/414`；`ServiceError` 家族 `417`/`418`/`419`/`420`；`RuntimeRouteError` `415`、`RuntimeRouteTypeError` `416`；消息中文主口径。

**生命周期载荷**（`core.lifecycle.hook` 与 `core.plugin.lifecycle` 共用）：`{"hook": "enable", "package_id": "my_notes", "version": "0.1.0", "state": "enabled", "error": "（仅失败时携带）"}`；`hook` 取 `load`/`enable`/`disable`/`unload`/`failed`/`reload`/`update`；领域事件 `emit_event("core.plugin.lifecycle", payload, version="1", source="xadmin")`，可 `ctx.on_event` 订阅；`handle_hook` 在 subprocess 经持久 worker 执行，异常只记日志不阻断。

**领域事件与出箱内核（`common.core.events`）**：`DomainEvent` 含 `event_id` / `occurred_at`（`compare=False`）；`emit_event(..., event_id=None)` 自动生成 `event_id` 与 UTC `occurred_at`，**先同步分发本地订阅方，再把事件与分发报告交给全部 outbox sink**（`register_event_outbox` / `unregister_event_outbox` / `list_event_outboxes` / `reset_event_outboxes`，异常隔离；sink 签名 `sink(event)` 或 `sink(event, report)`）；`dispatch_event(event, *, skip=()) -> EventDispatchReport(delivered, failed, errors, delivered_handlers)` 仅分发本地订阅，`delivered_handlers` 为成功身份，`skip` 跳过已处理，单 handler 异常（含 `SystemExit`）隔离计入 `failed`。`ctx.on_event` 处理器经 `ctx.execute` 在沙箱与插件权限作用域同步执行（超时 / 并发 / 熔断计订阅方失败；不随发布方事务回滚），身份 `<包 id>:<qualname>[@<代码首行号>]`。出箱见 [plugin-api-reference-cli.md](plugin-api-reference-cli.md)。

**路由与菜单注册**：`register_route` 写进程级 `RuntimeRouteRegistry`；`register_menu` / `register_menu_provider` 登记 `core.menu.provider` 贡献（静态节点白名单校验，动态非法过滤并告警；敏感点需宿主 opt-in）。`inprocess` 走 `PluginContext`；`subprocess` 走声明式代理，并经 `xadmin_host.register_menu` / `register_route` 注册（worker 顶层函数；pattern 强制保留前缀）。

`server/middleware.py::RuntimePluginRouteMiddleware`：sync / async 双模，`has_routes()` 为假零开销旁路；命中先 DRF 认证（Cookie 非安全方法须同源 `Origin` / 可信 `Referer`；未认证 401 JSON），再 `enforce_auth_policy`（fail-closed）与 `permission`；`XADMIN_RUNTIME_ROUTE_AUTH=0` 仅 `DEBUG` / `XADMIN_DEV_MODE`；类视图 `as_view()` / callable 直传 `**match.kwargs`；响应须 `HttpResponse`（未渲染 DRF `Response` 调 `render()`）；位于 `ApiLoggingMiddleware` 后、`EndMiddleware` 前；不经 URL 解析 / view 中间件，CSRF `process_view` 不生效；边界见 [plugin-framework.md](../architecture/plugin-framework.md) §四。

**包级词条翻译（`common.core.package.i18n`）**：包根 `locales/<lang>.json`（嵌套 dict 展平点分 key；叶子转 str；坏 JSON / 非对象告警跳过）；`available_languages(root)`、`load_package_locales(root)`、`PackageTranslator(root, default_language="en")`（延迟加载、`RLock`、`reload()`、`translate`、`has_key`、`catalog`）、`translate_package_message(...)`；语言解析 `language` → Django `get_language()` → `default_language` → `en` → `zh` → 首个可用；缺失回退 `default` / `key`；导入期不读 Django settings；仅 JSON，与宿主 gettext 独立。

## 三、`sandbox.mode="subprocess"` 契约与持久 worker

插件源码**永不导入宿主进程**；`load` 仅 AST 预检（读取 / 语法错误抛 `PluginLoadError(stage="resolve")`）；仅支持 `on_load` / `on_enable` / `on_disable` / `on_unload` / `on_activate` / `on_deactivate` / `handle_hook`（缺入口或回调视为成功、不派生进程）；**不调用 `register(ctx)`**、不提供 `PluginContext`（需服务注册面用 `inprocess`；外部函数 `PluginContext.execute_remote`，需 `sandbox.spawn`）。

**声明式 Host 代理（`on_load` / `on_enable` 返回值）**：`{"extensions":[{"point_id","contribution_id","handler","priority","version","metadata","replace"}],"events":[{"event","handler","priority"}]}`；宿主按清单权限校验并经 `PluginContext` 注册代理（`extension.register` / `event.subscribe`；权限不足按生命周期失败处理）。`on_load` 声明覆盖，`on_enable` 合并；`on_disable` / `unload` 由 `context.cleanup()` 逆序撤销。代理经持久 worker `invoke` 执行入口顶层函数，受 `sandbox.timeoutMs`；参数 / 返回值须 JSON 可序列化（否则 `default=str`），`context` kw 丢弃；**可从 subprocess 贡献的标准点**仅 JSON 入参点（`core.lifecycle.hook` / `core.search.provider` / `core.ai.action`）；宿主对象入参点（`core.http.interceptor` / `core.auth.policy` / `core.menu.provider` / `core.approval.biz_renderer` / `core.notification.channel` / `core.data.export_formatter`）不可用，需 inprocess / Django app；事件 handler 收 `{name, payload, version, source}`。声明存 `PluginRecord.declared_extensions` / `declared_events`（不进 `PluginStatus`），解析在 `lifecycle_declarations.py::parse_contribution_declarations`。

**运行期 Host API（`xadmin_host`，worker 内 `import xadmin_host`；禁止 `import common.*`）**：

| 方法 | 权限 | 行为 |
| --- | --- | --- |
| `host_call(method, params=None)` | 由 method 决定 | worker 写 `{"type":"host_call","id","method","params"}`，宿主回 `{"id","ok","value"/"error"}`（沿用超时预算）；异常转 `RuntimeError` 保留 `XADM-PKG-410`；未知 method / 非法参数不杀 worker |
| `emit_event(name, payload=None, version="1") -> int` | `event.publish` | 调 `context.emit_event`（`source=package_id`），返回投递数 |
| `register_extension(point_id, contribution_id, handler, *, priority=0, version="1", metadata=None, replace=False)` | `extension.register` | `handler` 为入口顶层函数名；宿主以 worker 代理注册（敏感点 opt-in 校验，未获批 `XADM-PKG-410`）；`cleanup()` 撤销 |
| `register_menu(menus, contribution_id=None, priority=0, replace=False)` | `extension.register` | 静态菜单贡献 `core.menu.provider`（对象或数组），返回 `{"contribution_id": ...}`；`cleanup()` 撤销 |
| `register_route(pattern, handler, methods=None, name="", metadata=None, replace=False)` | `handler` 为 worker 顶层函数名；代理视图：请求转 payload（`method`/`path`/`query`/`headers`/`body`+`body_encoding`/`content_type`/`path_params`/`user`/`granted_permission`），worker 返回 `{status?, body?, headers?, content_type?, body_encoding?}`（dict/list JSON，str text/plain；二进制 base64）；失败 502 JSON，不存活时单飞重拉；`cleanup()` 撤销 |
| `get_config(key=None, default=None)` | `settings.read` | 无 key 返回上下文摘要（package_id/version/path/metadata/permissions/mode/sandbox/manifest）；key 命中顶层 / metadata 否则 `default`；**不返回配置值**（用 `get_setting`） |
| `get_setting(key)` | `settings.read` | 按本包 `settingsSchema` 读生效值（库值优先，其次 `env`、Schema 默认；复用 `get_package_setting`）；键 / Schema 未声明报明确错误 |
| `storage_get(collection, key, default=None)` / `storage_set(collection, key, value)` / `storage_delete(collection, key)` / `storage_list(collection, limit=100, offset=0)` | `data.read` / `data.write` | 经本包 `PluginStorage` 读写 JSON 对象（ORM 下跨重启持久化）；`storage_list` 返回 `[{"key","data"}]` |
| `translate(key, default=None, language=None)` | 无（只读包内词条） | 翻译本包 `locales/<lang>.json`，缺失回退 `default` / `key` |

重入保护：宿主回调执行期间再次调用同一 worker 立即抛 `PersistentWorkerError`；事件总线按订阅者隔离异常。路由 handler 仅同步 worker 顶层函数（ASGI 链经中间件 `sync_to_async` 分发）；响应 headers 过滤 hop-by-hop 头并校验换行符。

**路由 payload 的 `user` 与 `granted_permission`**：`user` 为 `{id, username, is_superuser, is_staff, is_authenticated}`（匿名 / 公开路由 `None`）；`granted_permission` 为本次经 `RuntimePluginRouteMiddleware` 校验通过的权限码（无则 `None`）。**请求头白名单**：`Accept` / `Accept-Language` / `Accept-Encoding` / `Content-Type` / `Content-Length` / `X-Requested-With` / `X-Request-Id`；`Cookie` / `Authorization` / `Proxy-Authorization` / `X-CSRFToken` / hop-by-hop 与 `X-Forwarded-*` 永不转发。

**持久 worker（`lifecycle_worker.PersistentPluginWorker` + `lifecycle_worker_server.py`）**：每插件一条 JSON lines RPC 通道，`load` 一次入口模块并保留（跨回调状态保留）；stdout 重定向 stderr；worker 以脚本路径直接执行。**环境与导入加固**：`_worker_env` 仅白名单 `PATH/LANG/LC_ALL/LC_CTYPE/TZ/TMPDIR` + 固定 `PYTHON*`（不继承 `os.environ` / `PYTHONPATH`）；`SubprocessSandbox` 共用白名单与动态边界（`XADMIN_SANDBOX_BLOCKED_MODULES/ROOTS`，宿主 app 顶层名 / 目录，跳过 venv / tests；覆盖 `extra_env`，worker 读后移除）；`common` / `server` 按名拦截，业务 app 通用名按 `PathFinder` 来源路径（site-packages 同名库与插件模块放行）；共用 `HostImportBlocker`；无 Django 仅内核名 + `common` 根；仅 Python 导入拦截（可改 `sys.meta_path` 绕过，不阻止读文件）；插件根插标准库之后。`worker_command()` 按 `XADMIN_PLUGIN_WORKER_WRAPPER` > `XADMIN_PLUGIN_WORKER_ISOLATION`（默认 `auto`：`bwrap` 实测可用才启用，否则告警回退；`off` 关闭）；wrapper 实测 `/bin/true`（失败回退记 `probed=false`，严格模式不视为有效隔离）；`memoryMb` / `cpuSeconds` 为 `0` 不设限（worker 仅 `memoryMb > 0` 施加 `RLIMIT_AS`，**不施加累计 `RLIMIT_CPU`**，单次 `timeoutMs` 墙钟）；回退 / 关闭时无 OS 隔离（同用户可读宿主文件、可联网；`rlimit` POSIX best-effort；建议容器隔离）。**按需重拉**：worker 不存活时代理单飞重拉（加载当前版本，复用单插件锁），见于 `PluginStatus.worker` / `restart_count`；失败明确错误 / 事件隔离。

| 事件 | worker 行为 |
| --- | --- |
| `load` | 入口声明子进程回调时 `ensure_callback_worker` 启动 worker（`generation=1`）并 `on_load`；无回调不派生进程 |
| `enable` | 同周期复用存活 worker（pid / generation 不变、状态保留），跳过 `register`，执行 `on_enable`（声明合并注册代理）；`restarts = generation - 1` |
| `invoke` | `PersistentPluginWorker.invoke(function, args=None, kwargs=None)` 发 `op="invoke"`，调用入口顶层函数（JSON args/kwargs、返回可序列化），受 `timeoutMs`；失败 / 超时抛 `PersistentWorkerError` |
| `disable` | `on_disable` 经 worker 执行 → 上下文清理 → `stop_record_worker(record)` 优雅 shutdown（`status.worker.alive=false`），句柄保留 |
| 再次 `enable` | 旧 worker 已关，新 worker（`generation+1`、新 pid、状态从空，仅 `on_enable`）；不复用旧进程 |
| `unload` / `teardown` | `on_unload` 经 worker（必要时确保存活）→ `stop_record_worker(record, drop=True)` 关闭丢弃，无僵尸 |
| `reload` / `update` | 切换前固化旧快照并物化；旧 worker 随旧版本关闭，新版本装配新 worker；失败回滚用旧快照起新 worker（pid 变），快照清理见 §五 |
| 单次 RPC 超时 | 受 `SandboxPolicy.timeout_ms` 硬超时；超时 `_abort` 杀 worker 并标失效（后续可重启），返回 `error_type="TimeoutError", timed_out=true` |
| 崩溃 / 非法输出 / 协议不匹配 / 启动失败 | 转失败结果或 `WorkerTransportError` / `PersistentWorkerError`（`error_type="WorkerProtocolError"` 等），生命周期清理并置 `failed` 或回滚；附 stderr 尾（≤20 行，截 500 字符）；信号终止（`returncode=-24`）附配额提示 |
| 失效后代理调用 | 单飞重拉（复用 `load` 路径锁），成功继续；失败路由 502 / 事件隔离 |

- **进程组强杀与平台限制**：POSIX worker `start_new_session=True`，超时 / 中止 `os.killpg(pid, SIGKILL)` 回收进程组；非 POSIX 仅 `proc.kill()`，孙进程不保证回收且 `resource` 不可用故跳过 `memoryMb`（POSIX 仅 `memoryMb > 0` 尽力设 `RLIMIT_AS`，与 hard limit 取小；不设累计 `RLIMIT_CPU`）。
- **禁用与上下文**：`disable` 执行 `on_disable` / 清理 / 派发观测后关 worker 并置空 `record.context`；下次 `enable` 新建上下文，`registered` 不跨周期累计。
- **回调签名与上下文 payload**：`on_*` 可收单只读 JSON 上下文或无参（`adapt_arity=True`）；`handle_hook(event, payload)`；payload：`package_id`、`version`、`permissions`、`mode="subprocess"`、`path`（回滚 / 快照时为物化快照目录）、`metadata`（JSON 安全化）、`manifest`（`id`/`name`/`version`/`kind`/`description`/`requires`/`backend.apps` 摘要）、`sandbox`（`mode`/`timeout_ms`）；宿主侧不提供可调用能力，修改不回写。
- **返回值与失败**：返回值须 JSON 可序列化（否则 `str`）；回调异常在 worker 内转失败响应，不终止 worker；生命周期层将非 `ok` 转 `PluginLoadError(stage=<回调名>)`：`load` / `enable` 失败清理并置 `failed`，`disable` / `unload` 失败隔离写 `last_error` 不阻断清理；`handle_hook` 失败只告警。
- **状态与统计**：`PluginStatus.worker` 为 `{mode: "persistent", active, alive, pid, generation, restarts, exit_code, callbacks}`（默认 `{}`；`callbacks` 不含 `register`；`describe()` / `health()` 实时覆盖；`disable` / `unload` 后 `alive=false`，`unload` 保留关闭态快照）；每次回调结果经 `SandboxManager.record_subprocess_result` 计入统计与熔断；状态另含 `mode="subprocess"`、`module_name=""`、`module_path` 指向入口（回滚后指向快照入口）。

| 名称 | 说明 |
| --- | --- |
| `KNOWN_CALLBACKS` | `("register", "on_load", "on_enable", "on_disable", "on_unload", "on_activate", "on_deactivate", "handle_hook")` |
| `SUBPROCESS_CALLBACKS` | 除 `register` 外 7 项（`CALLBACK_NAMES` 同） |
| `DECLARATION_CALLBACKS` | `("on_load", "on_enable")` |
| `probe_entry_callbacks(package_id, entry_file)` / `defined_callbacks` / `defined_subprocess_callbacks` | AST 预检（不执行）；读取 / 语法错误抛 `PluginLoadError(stage="resolve")` |
| `build_context_payload(descriptor, *, root=None)` | 构造只读上下文 payload |
| `parse_contribution_declarations(package_id, payload)` / `apply_declaration_payload(record, context, payload, *, stage)` | 解析声明并注册代理（`on_load` 覆盖、`on_enable` 合并）；同一声明内重复 `(point_id, contribution_id)` / `name` / `event` 报声明冲突 |
| `ensure_record_worker` / `ensure_callback_worker` / `stop_record_worker` / `sync_record_worker` | 持久 worker 启动 / 复用 / 关闭 / 状态同步 |
| `run_subprocess_hook(record, payload)` | 在持久 worker 执行 `handle_hook`（无回调 / 无活跃 worker 返回 `None`） |
| `invoke_lifecycle_callback(...)` | 一次性 `SubprocessSandbox` 回调调用（旧 / 无 record 路径；最小环境 + import 拦截 + 进程组回收） |
| `PersistentPluginWorker.info()` / `invoke(function, args=None, kwargs=None)` | 返回 `worker` 状态 / 调用入口顶层函数 |

## 四、生命周期管理器（`common.core.plugin.lifecycle`）

| 名称 | 说明 |
| --- | --- |
| `PluginState` | `StrEnum`：`discovered` / `loaded` / `enabled` / `disabled` / `failed` |
| `PLUGIN_STATE_TRANSITIONS` / `can_transition` / `ensure_transition` | 迁移表只读视图；非法迁移抛 `InvalidPluginTransitionError(package_id, current, target)`（属性 `current_state` / `target_state`） |
| `PluginDescriptor` | frozen：`package_id`、`version`、`path: Path`、`manifest`、`module=""`、`metadata={}` |
| `PluginStatus` | `package_id`、`version`、`state=DISCOVERED`、`path`、`module_name`、`module_path`、`loaded_at`、`last_error`、`restart_count=0`、`mode="inprocess"`、`permissions: tuple`、`sandbox: dict`、`metadata: dict`、`callbacks: tuple`、`worker: dict={}`；`to_dict()` 状态转字符串、权限 / 回调转列表、拷 sandbox / metadata / worker |
| `PluginLifecycleError(RuntimeError)` / `InvalidPluginTransitionError` | 基类；属性 `package_id`、`current_state`、`target_state`（6.0.0 起无 `current` / `target` 别名） |
| `PluginLoadError` / `PluginRegistrationError` / `PluginNotFoundError` / `PluginValidationError` | `PluginLoadError(package_id, message, *, stage="")`；`PluginRegistrationError(package_id, message, *, code="")`；`PluginNotFoundError(package_id)`；`PluginValidationError(package_id, problems)`（`problems` / `codes` / `code`） |
| `PLUGIN_MODULE_FILENAME="plugin.py"`、`LIFECYCLE_EVENT_NAME="core.plugin.lifecycle"` | 常量 |

**`PluginRuntimeManager(*, container=None, extension_registry=None, sandbox_manager=None, permission_policy=None)`**；只读属性 `container`/`extension_registry`/`sandbox_manager`/`permission_policy`/`last_transition`。**并发锁（`PluginLockMixin`，`lifecycle_locks.py`）**：全局 `RLock` 只保护记录表 / 状态提交 / 最近转换 / 审计回调短临界区，**不持锁执行插件回调或生命周期通知**；每插件独立 `RLock` 串行同插件 `load/enable/disable/unload/remove/reload/update`，不同插件互不阻塞（固定「单插件锁 → 全局锁」，条目引用计数归零回收，`_plugin_scope` 在单插件锁内执行、`lifecycle_hotswap` 复用 `LifecycleHostPort` 作用域）。`PluginRecord` 内部字段 `declared_extensions` / `declared_capabilities` / `declared_events` 保存声明记录，不进 `PluginStatus`。

| 方法 | 行为 |
| --- | --- |
| `register(source, *, module="", metadata=None)` | 校验清单（宿主 + SDK），初始 `discovered`；重复 id → `PluginRegistrationError(XADM-PKG-201)`；非法 → `PluginValidationError` |
| `load(package_id)` | 先 `permission_policy.execution_denial(manifest)`（严格模式拒绝 `unverified` 非 subprocess / 非 dev，`PluginLoadError(stage="validate")`）；`discovered`/`failed` → `loaded`：导入（或 AST 预检）入口、`on_load`、固化快照、刷新 `callbacks`；`subprocess` 有回调启持久 worker 记 `worker`；`disabled` 仅恢复状态并广播；失败（含 `SystemExit` 等 `BaseException`）清理置 `failed` 抛 `PluginLoadError(stage="load")` |
| `enable(package_id)` | `discovered` 自动 `load`；`inprocess` 依次 `register(ctx)`、`on_enable(ctx)`；`subprocess` 跳 `register`，复用 / 启动 worker 后仅 `on_enable`；失败（含 `BaseException`）清理置 `failed`，抛 `PluginLoadError(stage="enable")`；`on_activate` 旁路失败不回滚已启用状态 |
| `disable(package_id)` | `enabled` → `disabled`：`on_disable(ctx)`（异常隔离）+ `context.cleanup()` 逆序撤销 → 观测（`handle_hook`）→ `subprocess` worker 优雅关闭（`worker.alive=false`，句柄保留）→ **置空 `record.context`**（下次 `enable` 新建上下文，`registered` 不跨周期累计）；回调错误写 `last_error` 不抛 |
| `activate(package_id)` / `deactivate(package_id)` | 旁路回调：仅已启用且声明回调的插件在权限作用域 + 沙箱内执行；返回 `bool`，失败隔离（含 `BaseException`）**不改状态**（写 `last_error`）；DB 经 `claim_activation_state(owner=...)` 租约申领（TTL 默认 120s，`XADMIN_PLUGIN_ACTIVATION_CLAIM_TTL_SECONDS`；过期可接管），成功 / 无回调均须 `commit_activation` 成功才记激活并写 ok 事件；失败回滚 claim（前两次立即、第 3 次失败后 2s 起至 30s）；成功但 commit 失败为 at-least-once |
| `unload(package_id)` | 非 `discovered` → `discovered`：从 `enabled` 进入先 `on_disable(ctx)` 再 `on_unload(ctx)`（清理回调走 `cleanup:<key>` 桶、绕过熔断且不写业务统计）→ `context.cleanup()` → 关丢 worker → 卸生成模块及私有辅助模块 → 清快照临时目录；清空 `module_name` / `module_path` / `loaded_at` / `callbacks`（保留关闭态快照） |
| `remove` / `unregister(package_id)` | 必要时先 `unload` 再移除记录并清执行状态（`discard`）；不存在返回 `False` |
| `reload(package_id)` / `update(package_id, new_source, *, module="", metadata=None)` | 重读 / 新清单（id 必须一致）热切换；失败保留 / 回滚旧版本（含子进程旧快照 worker），抛 `PluginLoadError(stage="reload")` / `stage="update"` |
| `get` / `list_plugins` / `status_map` | 返回状态拷贝（`list_plugins` 按 id 升序） |
| `describe(package_id)` | 状态快照字典（含实时 `worker`）；无上下文与 `to_dict()` 同形，有上下文附 `registered` 计数 |
| `health()` | `plugins`（含 `worker`）/ `counts{total, by_state}` / `errors{id: last_error}` / `sandbox`（`SandboxManager.health_snapshot()`）/ `lifecycle_hooks`（`core.lifecycle.hook` 贡献数）/ `last_transition` |
| `resolve_order(manifests=None, *, host_version="", sdk_version="")` / `register_lifecycle_audit_hook` / `unregister_lifecycle_audit_hook` | 缺省取已登记清单；审计回调收载荷拷贝，重复抛 `ValueError`，撤销返回 `bool` |

进程级单例：`get_plugin_manager()` / `reset_plugin_manager()`。

**`PluginStatus.callbacks`**：入口声明的回调名元组，在 `load`、热切换 / 回滚成功后由 `exported_callback_names` 刷新，`unload` / 装载失败清空。`inprocess` 取模块可调用导出（按 `KNOWN_CALLBACKS` 顺序）；`subprocess` 按入口源码 AST 顶层定义筛选（预检失败返回空元组；`register` 也列出但不调用）；worker `status.worker["callbacks"]` 取 worker `load` 响应可调用回调名（不含 `register`）。

## 五、全文件快照与回滚（`lifecycle_snapshot` / `lifecycle_snapshot_store`，内部模块）

- 装载成功时 `capture_record_sources` 固化 `record.source_snapshot`；热切换前 `capture_module_snapshot` 取当前快照（优先复用已固化快照，否则模块保留源码 / 磁盘重捕）；热重载 / 更新在单插件锁作用域执行（不持全局锁跑回调）。
- `ModuleSnapshot`（frozen）：`package_id`、`source`（入口源码）、`module_file: Path`、`files: Mapping[str, str | bytes]`（相对 posix 路径 → 只读内容）、`entry`（入口相对路径）、`root: Path | None`、`skipped: Mapping[str, str]`（跳过路径 → 原因）。
- **采集口径（`collect_plugin_files`）**：仅插件根常规文件；**不跟随符号链接**；跳过 `__pycache__` / `node_modules` / 隐藏目录与文件 / `xadmin_plugin_snapshot_` 前缀 / `.pyc` / `.pyo`；单文件 > `_MAX_SNAPSHOT_FILE_BYTES`（2 MB）、总数 > `_MAX_SNAPSHOT_FILES`（1000）或累计 > `_MAX_SNAPSHOT_TOTAL_BYTES`（16 MB）跳过——逐条 warning 并记 `ModuleSnapshot.skipped`（入口源码由内存保留值写入）。`.py` 保留 `str`（非法 UTF-8 退回 `bytes`），其他资源 `bytes`；`collect_plugin_sources` 仅返回 `.py` 字符串映射。
- 入口源码优先 `__xadmin_plugin_source__`，其次 `inspect.getsource`，最后读磁盘；其他文件取捕获时磁盘态。
- 回滚：`load_snapshot_module(snapshot, generation)` 物化到 `tempfile.mkdtemp(prefix="xadmin_plugin_snapshot_")`（保持相对布局，`str` 写 UTF-8 / `bytes` 写字节，拒绝绝对路径 / `..` / 空段；失败清半成品上抛），按入口相对路径 `compile + exec` 加载**全新 generation** 模块（`plugin_root` 指向快照目录，导入解析到快照内容），记 `__xadmin_snapshot_dir__` 供卸载清理；失败清临时目录并包装 `PluginLoadError`。
- 子进程模式：热切换前 `ensure_subprocess_snapshot(record, snapshot)` 物化旧快照并让 `record.module_file` / `status.module_path` 指向快照入口（清上一个快照目录）；回滚物化旧快照到独立临时目录，以快照入口与根目录启动旧版 worker（`cwd` / `__file__` / 上下文 `path` 指向快照根，资源按快照读取）。磁盘 helper / 资源被改坏 / 删时，只要旧快照存在且新版本失败，回滚仍恢复旧 helper / 资源。
- 临时目录生命周期：重复失败只保留当前一份快照目录；成功热切换、`teardown`、`unload`、卸载时清理（`cleanup_snapshot_dir`，异常隔离）；存活目录登记 `lifecycle_snapshot_store` 并由 `atexit` 兜底。回滚失败（快照不可用但原本有模块，或回滚装配再失败）才降级 `failed` 并写 `last_error`；`discovered` 热更新只刷新描述符与状态，`failed` 热更新后重新 `load`。

## 六、runtime 插件 JSON 存储与声明式种子（`common.core.plugin.storage`）

为 runtime 插件提供按 `(package_id, collection, key)` 隔离的 JSON 记录存储与幂等种子，与 Django 模型 / 迁移并行；SDK 导出 `PluginStorage`、`StorageBackend`、`InMemoryStorageBackend`、`StorageContextMixin`、`get_storage_backend`、`register_storage_backend`、`reset_storage_backend`。

**`PluginStorage`（`context.storage`）**：

| 方法 | 签名 / 行为 | 权限 |
| --- | --- | --- |
| `get` | `get(collection, key, default=None)`；不存在返回 `default` | `data.read` |
| `list` | `list(collection, *, limit=100, offset=0)`；按 key 升序返回 `[{"key", "data"}]`（分页非负整数） | `data.read` |
| `set` | `set(collection, key, data)`；`data` 须 dict 且可 JSON 序列化 | `data.write` |
| `delete` | `delete(collection, key) -> bool`（确有删除） | `data.write` |
| `clear` | `clear(collection) -> int`（删除数量） | `data.write` |
| `seed` | `seed(collection, items, *, key_field="key", overwrite=False) -> int`；`items` 为 dict 序列，缺 `key_field` 抛 `ValueError`；`overwrite=False` 仅新增（幂等返回 0），`True` 覆盖并计写入数 | `data.write` |

- 校验与隔离：`collection` 非空且 ≤128、`key` 非空且 ≤255；按 `package_id` 隔离且深拷贝；权限不足抛 `XADM-PKG-410`。
- 后端：`StorageBackend` ABC（`get` / `set` / `delete` / `list` / `clear` / `seed` + `clear_package` / `count_package`，`collection=None` 表示全部）；默认 `InMemoryStorageBackend`（线程安全 + 深拷贝，重启丢失），宿主可 `register_storage_backend(backend)`（`get_storage_backend()` / `reset_storage_backend()`）；未显式注入 `backend=` 的 `PluginStorage` 每次操作解析进程级默认后端，显式注入固定不变。
- 上下文：`PluginContext` 继承 `StorageContextMixin`，`context.storage` 延迟创建并绑定 `package_id` 与安全上下文；`context.cleanup()` **不清数据**，卸载默认不清 `RuntimePluginRecord`，清理需 `storage.clear(collection)` 或 CLI `xadmin runtime clear-storage <id> [--collection <c>] [--confirm <id>] [--dry-run] [--json]`（缺确认 `XADM-PKG-407`，目录不存在也可清）。
- 声明式种子（清单 `runtime.seeds`）：条目 `{collection, file, keyField?="key", overwrite?=false}`，`file` 为包内安全相对路径，未知键 / 非法值报 `XADM-PKG-102`；`load_declared_seeds(package_id, manifest, root, *, backend=None) -> int` 读 JSON 对象数组调 `backend.seed(...)`（缺文件 / 坏 JSON / 越界路径抛 `ValueError`）；生命周期在 `load` / `enable` / 热更新 / 回滚回调前灌入（宿主受信操作，不要求 `data.write`；失败使加载失败，重复 enable 幂等）。

**Django ORM 后端（`devtools/services/plugin_runtime_storage.py`）**：`DjangoPluginStorageBackend` 基于 `devtools/models.py::RuntimePluginRecord`（表 `devtools_runtime_plugin_record`，唯一约束 `uniq_devtools_runtime_plugin_record`，迁移 `0002_runtimepluginrecord.py`）：`set` 用 `update_or_create`，`seed` 单事务逐项 `get_or_create` / `update_or_create`（唯一约束冲突回退更新 / 跳过），语义同内存后端。`register_django_storage_backend()` 幂等切换后端；`DevtoolsConfig.ready()` 注册（DB 未就绪 / 导入失败只记日志）。**边界**：Django 模型 / 迁移仍走 installed 形态；runtime 插件经 JSON 存储获得无迁移持久化，不提供模型关系 / 迁移语义。

## 七、运行时宿主制品拉取与卸载（`plugin_runtime_artifacts.py` / `plugin_artifact_store.py`）

- `install_archive_files(..., record_installation=True)`：落位后 `store_package_artifact` 写 `PackageArtifact`、`prune_package_artifacts` 按最新 sha 清理旧制品，并 `record_archive_install` 写 `PackageInstallation`（含 `signer_key_id`：带 keyId 签名封装命中值，旧裸签名 / 未签名为空）；`record_installation=False` 供远端拉取（只落位代码与前端扩展，不重写安装记录 / 制品库）；文件状态后端下另取 `<root>/.control-plane/install-<id>.lock` 的 `flock` 跨进程互斥。
- `RuntimePluginHost.sync()`：DB 后端在 `discover()` 前执行 `_ensure_remote_artifacts_locked()`：对已启用 `runtime_archive` 且本节点缺失有效目录的包，取制品字节、校验 sha256、写 `<root>/.artifact-*.xadminpkg` 临时文件并以 `overwrite=False`、`policy=\"allow-unsigned\"`、`record_installation=False` 落位（`finally` 删临时文件），不改 `path`、不调 `claim_activation`；本节点已有同 id 有效目录跳过。问题码 `XADM-PKG-404` / `402` / `409` 记入 `sync()[\"problems\"]`，不阻断其他插件。
- `RuntimePluginHost.remove_archive(package_id) -> dict`：持锁 + `control_plane_lock` 删本地目录 / `.history` / 启用意图 / 安装记录 / 制品并 `sync()`；`_remove_missing_locked` 仅在安装记录 `path` 属本节点前缀时清制品。
- 制品库（`plugin_artifact_store.py`）：`artifact_max_bytes()`（`XADMIN_PLUGIN_ARTIFACT_MAX_BYTES` > 同名 settings > 默认 20 MiB，与上传一致；超限 `XADM-PKG-427`）、`store_package_artifact`、`fetch_package_artifact`、`get_package_artifact_record`、`delete_package_artifacts`、`prune_package_artifacts`、`list_package_artifacts`。


## 八、参考

- 源码：`packages/xadmin-common/common/core/plugin/lifecycle_loader.py`、`lifecycle_imports.py`、`lifecycle_subprocess.py`、`lifecycle_worker.py`、`lifecycle_worker_server.py`、`lifecycle_snapshot.py`、`lifecycle_snapshot_store.py`、`lifecycle_hotswap.py`、`lifecycle_runtime.py`、`lifecycle_callbacks.py`、`lifecycle_events.py`、`lifecycle_observability.py`
- 存储与制品：`packages/xadmin-common/common/core/plugin/storage.py`、`packages/xadmin-devtools/devtools/services/plugin_runtime_storage.py`、`plugin_runtime_artifacts.py`、`plugin_artifact_store.py`、`packages/xadmin-devtools/devtools/models.py`
- 测试：`tests/unit/common/plugin/test_lifecycle_import_isolation.py`、`test_lifecycle_worker.py`、`test_lifecycle_snapshot_files.py`、`test_lifecycle.py`、`test_security_hardening.py`、`tests/unit/devtools/test_plugin_artifact_distribution.py`、`tests/unit/devtools/test_event_outbox.py`
