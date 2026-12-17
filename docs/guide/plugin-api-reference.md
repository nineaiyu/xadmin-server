# 插件运行时 API 参考（后端 SDK / 清单 / CLI / 前端 SDK）

> 插件运行时框架的**全量 API 与命令参考**，签名、字段、问题码与退出码以代码为准。
> 架构见 [plugin-framework.md](../architecture/plugin-framework.md)；上手见 [plugin-quickstart.md](plugin-quickstart.md)；
> 决策见 [ADR-109](../adr/ADR-109-plugin-runtime-framework.md)。

## 一、导入面

| 导入面 | 位置 | 说明 |
| --- | --- | --- |
| `xadmin.sdk` | `packages/xadmin-common/xadmin/sdk/__init__.py` | 推荐门面；按需解析，首次访问才导入提供方；与 `common.plugin_sdk` 同名对象为同一引用（`is` 成立） |
| `common.plugin_sdk` | `packages/xadmin-common/common/plugin_sdk.py` | 稳定导出落点；只增不删，`PLUGIN_SDK_VERSION = "1"` 仅破坏性变更递增 |
| `@xadmin/sdk`（前端） | `xadmin-client/src/sdk/plugin/index.ts` | 前端门面；兼容别名 `@/sdk/plugin`（同一模块实例） |

惰性导出（首次访问时解析业务域符号）：`require_human`、`publish_task`、`get_biz_syncer`。未收录名字访问抛 `AttributeError`。

## 二、依赖注入（`common.core.plugin.container`）

| 名称 | 说明 |
| --- | --- |
| `ServiceLifetime` | `StrEnum`：`SINGLETON="singleton"`、`TRANSIENT="transient"`、`SCOPED="scoped"` |
| `ServiceDescriptor` | frozen：`token`、`factory`、`lifetime=SINGLETON`、`dependencies=None`（自动注入）、`dispose`、`metadata`（只读映射） |
| `ServiceError(ValueError)` | 错误基类（非法 token / lifetime / 重复注册 / 作用域关闭） |
| `ServiceNotRegisteredError(ServiceError, LookupError)` | 未注册；属性 `token` |
| `CircularDependencyError(ServiceError)` | 循环依赖；属性 `token`、`chain` |
| `ServiceResolutionError(ServiceError)` | 解析/创建失败（携带依赖链与原始原因）；属性 `token`、`chain` |

Token 仅接受非空 `str` 或 `type`；工厂异常包装为 `ServiceResolutionError`（保留 `__cause__`）。

### `ServiceContainer`（线程安全，`RLock`）

| 方法 | 签名 / 行为 |
| --- | --- |
| `register` | `register(token, factory, *, lifetime=SINGLETON, dependencies=None, dispose=None, replace=False, metadata=None)`；重复 token 未 `replace=True` 抛 `ServiceError`；替换先释放旧单例 |
| `register_instance` | `register_instance(token, instance, *, dispose=None, replace=False, metadata=None)`（单例） |
| `register_singleton` / `register_transient` / `register_scoped` | `register` 的 lifetime 快捷形态（`**kwargs` 透传） |
| `has` / `resolve` / `try_resolve` | `has(token)->bool`；`resolve(token, *, default=<未传>)`（未注册且无 `default` 抛 `ServiceNotRegisteredError`）；`try_resolve(token, default=None)` |
| `resolve_all` | `resolve_all(tag: str) -> list`；按 `metadata.tag` / `tags` 匹配，保持登记序 |
| `create_scope` | `create_scope() -> ServiceScope` |
| `override` | 上下文管理器 `override(token, factory, *, lifetime=SINGLETON, dependencies=None)`；退出恢复原描述符与缓存 |
| `clear` / `reset` | 释放全部单例（逆序 dispose，单个失败不阻断）+ 清空注册表与根作用域缓存 |

**自动注入**：`dependencies=None` 时按 `inspect.signature(factory)` 解析必需参数（跳过 `*args` / `**kwargs` /
有默认值参数），优先类型注解、其次参数名匹配已注册 token；失败抛 `ServiceResolutionError`（含 `dependency chain`）。
显式 `dependencies` 按序注入。

### `ServiceScope`

共享父容器单例、独立 `scoped` 缓存；`with container.create_scope() as scope:` 退出自动 `dispose()`。
成员：`closed`、`resolve(token, *, default=<未传>)`、`try_resolve(token, default=None)`、`has(token)`、
`resolve_all(tag)`、`create_scope()`、`dispose()`（幂等，逆序释放本作用域实例）。

**进程级默认容器**：`get_container() -> ServiceContainer`（懒创建）、`reset_container() -> None`（释放并丢弃，幂等）。

## 三、扩展点（`common.core.plugin.extension_points` / `standard_points`）

| 名称 | 字段 / 说明 |
| --- | --- |
| `ExtensionPointError(ValueError)` | `ExtensionPointError(message, code=None)`；属性 `code` |
| `ExtensionPointSpec` | frozen：`point_id`、`version="1"`、`category=""`、`description=""`、`error_policy="isolate"`、`metadata={}` |
| `ExtensionContribution` | frozen：`point_id`、`contribution_id`、`provider`、`version="1"`、`priority=0`、`package=""`、`metadata={}` |
| `ExtensionFailure` | frozen：`contribution_id`、`error_type`、`message` |
| `ExtensionCallReport` | frozen：`point_id`、`results`、`failures`、`degraded: bool`、`skipped: int` |

格式：`point_id` 匹配 `^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$`；`contribution_id` 匹配
`^[a-z0-9][a-z0-9_.:-]*$`；`version` 匹配 `^\d+(?:\.\d+)*$`；`error_policy` 取 `isolate` / `collect` / `fail`。
`ExtensionPointError.code`：`invalid_point_id`、`invalid_contribution_id`、`invalid_version`、`unknown_point`、
`point_exists`、`alias_cycle`、`alias_conflict`、`alias_exists`、`invalid_error_policy`、`adapter_exists`、
`version_incompatible`、`duplicate_contribution`、`invalid_package`、`provider_failed`、
`standard_point`、`point_has_contributions`。

### `ExtensionPointRegistry`

| 方法 | 签名 / 行为 |
| --- | --- |
| `define` | `define(point_id, *, version="1", category="", description="", error_policy="isolate", metadata=None, replace=False) -> ExtensionPointSpec`；重复未 `replace` 抛 `point_exists`；重定义按新版本重新绑定既有贡献 |
| `define_alias` | `define_alias(alias_id, point_id) -> str`（返回规范点 id）；别名不可为已定义点、不可重复 |
| `resolve_point_id` | `resolve_point_id(point_id) -> str` |
| `register_adapter` | `register_adapter(point_id, from_major: int, adapter)`；`adapter(provider, *args, **kwargs)`；重复抛 `adapter_exists` |
| `register` | `register(point_id, contribution_id, provider, *, version="1", priority=0, package="", metadata=None, replace=False) -> ExtensionContribution`；主版本不一致须有适配器否则 `version_incompatible`；重复未 `replace` 抛 `duplicate_contribution` |
| `register_many` | `register_many(point_id, contributions)`；条目可为 `ExtensionContribution`、含 `contribution_id` + `provider`（可选 `version/priority/package/metadata/replace`）的映射、或 `(id, provider)` 二元组 |
| `unregister` / `unregister_package` | `unregister(point_id, contribution_id) -> bool`；`unregister_package(package_id) -> int`（按贡献 `package` 批量移除） |
| `get` | `get(point_id, contribution_id=None) -> ExtensionPointSpec \| ExtensionContribution \| None` |
| `list_points` / `list_aliases` / `list_contributions` | 点按 id 升序；贡献按 `priority` 降序、同级登记序 |
| `describe` | `describe(point_id=None) -> dict`；全量含 `points` / `aliases`，单点含 `point_id/version/category/description/error_policy/metadata/aliases/adapters/contributions` |
| `call` | `call(point_id, *args, context=None, fail_fast=False, executor=None, **kwargs) -> ExtensionCallReport`；默认异常隔离并继续；`fail_fast=True` 或 `error_policy="fail"` 时首个异常即停，剩余贡献计入 `skipped`；`executor(provider, *args, **kwargs)` 可注入沙箱执行器；`context` 仅在提供方声明 `context` 或 `**kwargs` 时透传 |
| `call_or_raise` | `call_or_raise(point_id, *args, context=None, **kwargs) -> ExtensionCallReport`；首个失败抛 `ExtensionPointError(code="provider_failed")` |
| `call_first` | `call_first(point_id, *args, default=None, **kwargs) -> Any`；首个非 `None` 结果，异常跳过 |
| `chain` | `chain(point_id, initial, *args, **kwargs) -> tuple[value, ExtensionCallReport]`；值依次经各贡献转换，出错保留上一值并继续 |
| `clear_all` / `reset_to_builtins` / `reset` / `reset_point` | `reset()` 清空自定义内容并重新登记标准点；`reset_point(point_id)` 移除该点贡献/别名/适配器并恢复标准点 |
| `remove_point` | `remove_point(point_id, *, remove_contributions=False, allow_standard=False) -> bool`；移除点声明并清理其别名/适配器，点不存在幂等返回 `False`；标准点默认拒绝（`standard_point`），仍有贡献未传 `remove_contributions=True` 时拒绝（`point_has_contributions`）；在途 `call` 使用快照不受影响 |

**进程级默认注册表**：`get_extension_registry()`、`reset_extension_points()`。

```python
from xadmin.sdk import get_extension_registry

registry = get_extension_registry()
registry.register_adapter("core.search.provider", 0, lambda provider, *a, **kw: provider(*a, **kw))
report = registry.call("core.search.provider", "订单", context={"user": user})
print(report.results, report.failures, report.degraded, report.skipped)
```

### 标准扩展点目录（9 个）

| 常量 | 点 ID | 类别 / `error_policy` | 契约（`metadata.contract`） | capability 对应 |
| --- | --- | --- | --- | --- |
| `LIFECYCLE_HOOK_POINT` | `core.lifecycle.hook` | lifecycle / isolate | `provider(hook, context=None)`；`metadata.hooks=["install","enable","disable","uninstall","upgrade"]` | 生命周期钩子（运行时以载荷字典作为首参广播） |
| `AUTH_POLICY_POINT` | `core.auth.policy` | security / collect | `provider(subject, action, resource, context=None) -> bool \| None` | 任一显式拒绝即拒绝，`None` 弃权（`decision_values=["allow","deny","abstain"]`） |
| `SEARCH_PROVIDER_POINT` | `core.search.provider` | search / isolate | `provider(query, context=None) -> iterable` | 多提供方结果合并 |
| `EXPORT_FORMATTER_POINT` | `core.data.export_formatter` | data / isolate | `provider(dataset, options=None, context=None) -> bytes \| stream` | — |
| `NOTIFICATION_CHANNEL_POINT` | `core.notification.channel` | notification / isolate | `provider(notice, context=None)` | 能力前缀 `notification.channel.`（`notifications.backends.specs`） |
| `AI_ACTION_POINT` | `core.ai.action` | ai / isolate | `provider(params, context=None)` | 能力前缀 `ai.action.`（`ai_registry`） |
| `APPROVAL_BIZ_RENDERER_POINT` | `core.approval.biz_renderer` | approval / isolate | `provider(instance, context=None)` | 能力前缀 `approval.biz_renderer.` |
| `MENU_PROVIDER_POINT` | `core.menu.provider` | menu / isolate | `provider(user, context=None) -> iterable` | 动态菜单提供方 |
| `HTTP_INTERCEPTOR_POINT` | `core.http.interceptor` | http / isolate | `provider(request, context=None)` | HTTP 拦截器 |

`STANDARD_EXTENSION_POINTS`（点 id → `ExtensionPointSpec`）；`register_standard_points(registry=None)`；
`restore_standard_point(registry, point_id) -> bool`；`describe_standard_points() -> dict`（JSON 友好摘要）。

## 四、沙箱（`common.core.plugin.sandbox`）

| 名称 | 字段 / 方法 |
| --- | --- |
| `SandboxPolicy` | frozen：`mode="inprocess"`、`timeout_ms=5000`、`max_concurrency=4`、`circuit_breaker_threshold=5`、`reset_ms=30000`、`memory_mb=0`、`cpu_seconds=0`；`from_mapping(data)` 接受 camelCase / snake_case，未知键报错；正整数字段须 > 0，`memory_mb` / `cpu_seconds` 须 ≥ 0（0 = 不设） |
| `SandboxResult` | frozen：`ok`、`value=None`、`error=""`、`error_type=""`、`timed_out=False`、`degraded=False`、`circuit_open=False`、`elapsed_ms=0.0`、`runner="inprocess"` |
| `CircuitBreaker` | `CircuitBreaker(threshold=5, reset_ms=30000, clock=None)`；`allow(key)->bool`、`record_success(key)`、`record_failure(key)`、`state(key)->closed\|open\|half_open`、`snapshot()->dict`、`reset(key=None)` |
| `STAT_KEYS` | `("executed","succeeded","failed","timed_out","circuit_open","busy","degraded")` |
| `SandboxError(RuntimeError)` | 参数 / 协议错误（非法目标、payload 不可 JSON 序列化等） |
| `InProcessSandbox` | `(policy=None, *, breaker=None, clock=None)`；属性 `policy` / `breaker`；`execute(fn, *args, policy=None, key="", fallback=<未传>, **kwargs)`；`stats(key=None)`；`reset(key=None)`；`shutdown(wait=True)` |
| `SubprocessSandbox` | `(policy=None, *, breaker=None, clock=None)`；属性 `policy` / `breaker`；`execute(target, payload=None, *, args=None, kwargs=None, policy=None, key="", fallback=<未传>, extra_env=None)`（`payload` 非 `None` 与 `args` / `kwargs` 互斥，冲突抛 `SandboxError`）；`stats(key=None)`；`reset(key=None)` |
| `SandboxManager` | `(policy=None, *, clock=None)`；属性 `policy` / `breaker`；`execute(plugin_id, fn, *args, policy=None, fallback=<未传>, **kwargs)`；`execute_subprocess(plugin_id, target, payload=None, *, policy=None, fallback=<未传>, extra_env=None)`；`health_snapshot()`；`reset(plugin_id=None)`；`shutdown(wait=True)` |
| 单例 | `get_sandbox_manager(policy=None)`（`policy` 仅首次生效）、`reset_sandbox_manager()` |

**降级语义**：正常 `ok=True, degraded=False`；异常（无 fallback）`ok=False, degraded=False`；超时 `ok=False, timed_out=True`；
熔断拒绝 `ok=False, degraded=True, circuit_open=True`；并发满 `ok=False, degraded=True`（`error_type="ConcurrencyLimit"`）；
任一失败且给 `fallback` → `ok=True, value=fallback, degraded=True` 并保留原因字段。
统计口径：`executed` 调用次数、`succeeded` 正常成功、`failed` 未获正常结果、`timed_out` / `circuit_open` / `busy` 原因、`degraded` 降级次数。

子进程协议（`sandbox_worker.py`）：

```text
stdin  JSON: {"target": "module.path:function", "payload": <JSON>, "memoryMb": 0, "cpuSeconds": 0}
         或: {"target": "module.path:function", "args": [<JSON>, ...], "kwargs": {"name": <JSON>},
              "memoryMb": 0, "cpuSeconds": 0}
stdout JSON: {"ok": true, "value": <JSON>} 或 {"ok": false, "error": "...", "errorType": "..."}
```

`target` 支持 `module:Attr` / `module:Class.method`；请求含 `args` / `kwargs` 任一字段时按 `fn(*args, **kwargs)` 调用（旧 `payload` 形态保持兼容，`payload=null` 不传参）；返回值不可序列化时按 `str(value)`；
目标普通异常退出码 0（`ok=false`）→ 失败结果；进程崩溃 / 非法 JSON → `error_type="SubprocessProtocolError"`。
`extra_env` 追加/覆盖环境变量；宿主 `sys.path` 并入 `PYTHONPATH`；资源限制为 POSIX `RLIMIT_AS` / `RLIMIT_CPU` best-effort。

## 五、权限管控（`common.core.plugin.permissions`）

**权限常量**（均为小写点分两段）：`LIFECYCLE_MANAGE="lifecycle.manage"`、`EXTENSION_REGISTER="extension.register"`、
`EVENT_SUBSCRIBE="event.subscribe"`、`EVENT_PUBLISH="event.publish"`、`CAPABILITY_REGISTER="capability.register"`、
`SERVICE_REGISTER="service.register"`、`SETTINGS_READ="settings.read"`、`SETTINGS_WRITE="settings.write"`、
`DATA_READ="data.read"`、`DATA_WRITE="data.write"`、`NETWORK_OUTBOUND="network.outbound"`、
`FILESYSTEM_READ="filesystem.read"`、`FILESYSTEM_WRITE="filesystem.write"`、`SANDBOX_SPAWN="sandbox.spawn"`。
另有 `WILDCARD="*"`、`KNOWN_PERMISSIONS`（以上 14 项集合）、`TRUST_LEVELS={"official","third-party"}`。

| 名称 | 签名 / 行为 |
| --- | --- |
| `PluginPermissionError(PermissionError)` | 类属性 `code="XADM-PKG-410"`；`(permission, package_id="", message="")`；属性 `permission`、`package_id` |
| `InvalidPermissionError(ValueError)` | 非法权限名 |
| `validate_permission_name(name) -> str` | 小写点分至少两段，或 `*` / `prefix.*`；非法抛 `InvalidPermissionError` |
| `permission_matches(granted, required) -> bool` | 通配匹配（`*`、`prefix.*`） |
| `PluginSecurityContext` | frozen：`package_id`、`permissions=frozenset()`、`trust_level="third-party"`、`mode="inprocess"`、`metadata={}`；`has(permission)->bool`、`require(permission)`（不足抛 `PluginPermissionError`） |
| `PermissionPolicy` | `(*, dev_mode=False, trusted_permissions=(), allow_all=False)`；属性 `dev_mode` / `allow_all` / `trusted_permissions`；`effective_permissions(manifest)->frozenset[str]`；`resolve(manifest)->PluginSecurityContext`；`audit_context(ctx)->dict` |
| `current_security_context()` | 当前上下文；宿主返回 `None` |
| `security_scope(context)` | 上下文管理器（可嵌套；传 `None` 切回宿主） |
| `require_permission(permission)` | 宿主直接放行；插件不足 → 通知审计回调 + 告警日志 + 抛 `PluginPermissionError` |
| `permission_guard(permission)` | `with` 形态（进入时校验） |
| `register_permission_audit_hook(hook)` / `unregister_permission_audit_hook(hook)` / `reset_permission_audit_hooks()` | 审计回调 `hook(context, permission)`；重复登记抛 `ValueError`；撤销幂等 |

策略：`kind="official"` 或 `allow_all=True` → 生效 `{"*"}`；`third-party` → 清单 `permissions` ∪ `trusted_permissions`；
`dev_mode` 仅写入元数据，不提权；清单非法权限名在策略层告警并忽略。

## 六、依赖求解（`common.core.plugin.dependencies`）

| 名称 | 签名 / 字段 |
| --- | --- |
| `DependencyProblem` | frozen：`code`、`message`、`package=""`、`module=""` |
| `DependencyResolution` | frozen：`order: tuple`、`problems: tuple`、`missing: tuple`、`cycles: tuple[tuple]`；属性 `ok -> bool` |
| `resolve_plugin_order(manifests, *, host_version="", sdk_version="") -> DependencyResolution` | 条目可为 `PackageManifest` / 映射 / 路径 / 目录；`requires` 形如 `<package-id>[<PEP 440 约束>]`；Kahn + 最小堆拓扑排序（无冲突时按 package id 升序），环上节点从 `order` 剥离并记 `cycles` |
| `load_order(manifests, *, host_version="", sdk_version="") -> tuple[str, ...]` | 只返回顺序 |
| `PluginDependencyResolver(manifests=(), *, host_version="", sdk_version="")` | 属性 `sources`；`resolve()`；`order()` |

问题码：`201` package id 重复、`208` `backend.apps` 跨包重复、`203` `requires` 格式非法/缺失/约束不满足、
`103` 版本约束非法、`206` host / sdk 兼容区间不满足、`207` package 依赖成环、`101` 清单加载失败。

## 七、插件上下文与插件作者契约（`common.core.plugin.context`）

**`plugin.py` 查找顺序**：① 描述符显式 `module`（存在但缺失即失败）；② `<root>/plugin.py`；
③ `<root>/<package-id>/plugin.py`；④ `<root>/<backend.apps[0]>/plugin.py`；都不存在则为声明式插件
（无运行时模块，以空上下文完成 load / enable）。

**可选导出函数**（均经权限作用域 + 沙箱执行）：`register(ctx)`（启用时装配，含禁用后重新启用）、
`on_load(ctx)`、`on_enable(ctx)`（`register` 之后）、`on_disable(ctx)`（禁用时、撤销注册之前）、
`on_unload(ctx)`（卸载时、清理之前）、`handle_hook(event, payload)`（本插件每次生命周期转换时，异常隔离）。
回调失败转 `PluginLoadError` 或记录告警。

**构造**：`PluginContext(manifest, *, security_context=None, sandbox_policy=None, container=None, host_container=None,
extensions=None, sandbox_manager=None, metadata=None)`；
工厂 `create_plugin_context(manifest, *, host_container=None, policy=None, registry=None, sandbox_manager=None, metadata=None)`。
属性：`manifest`、`package_id`、`version`、`security_context`、`sandbox_policy`、`container`、`host_container`、
`extensions`、`sandbox_manager`、`metadata`；`root -> Path`；`registered -> dict[str, int]`
（`services/extension_points/extensions/events/capabilities/lifecycle_hooks`）；支持 `with`（退出 `cleanup()`）。

| 方法 | 签名 | 所需权限 | 清理时动作 |
| --- | --- | --- | --- |
| `provide_service` | `(token, factory, *, lifetime="singleton", dependencies=None, dispose=None, metadata=None, replace=False)` | `service.register` | 释放本地容器 |
| `resolve_service` | `(token, default=<未传>)` | —（先本地再宿主容器） | — |
| `scope` | `()` | — | 本地容器作用域 |
| `register_extension` | `(point_id, contribution_id, provider, *, priority=0, version="1", metadata=None, replace=False)` | `extension.register` | 撤销贡献 |
| `define_extension_point` | `(point_id, *, version="1", category="", description="", error_policy="isolate", metadata=None, replace=False)` | `extension.register` | 移除新建点 / 恢复原定义 |
| `on_event` | `(event_name, handler, *, priority=0)` | `event.subscribe` | 撤销订阅 |
| `provide_capability` | `(name, provider, *, version="1", replace=False, metadata=None)` | `capability.register` | 撤销能力 / 恢复被覆盖旧能力 |
| `emit_event` | `(name, payload=None, *, version="1") -> int` | `event.publish` | — |
| `register_lifecycle_hook` | `(handler, *, contribution_id=None, priority=0) -> str` | `extension.register`（挂 `core.lifecycle.hook`） | 撤销钩子 |
| `execute` | `(fn, *args, fallback=<未传>, key="", **kwargs) -> SandboxResult` | 在权限作用域内按插件沙箱策略执行 | — |
| `execute_remote` | `(target, payload=None, fallback=<未传>, key="", extra_env=None) -> SandboxResult` | `sandbox.spawn` | — |
| `cleanup` | `() -> list[str]` | — | 逆序撤销回调（异常隔离）→ `container.clear()` → 拥有沙箱时 `shutdown(wait=False)`；幂等 |

**生命周期载荷**（`core.lifecycle.hook` 广播与 `core.plugin.lifecycle` 领域事件共用）：

```json
{"hook": "enable", "package_id": "my_notes", "version": "0.1.0", "state": "enabled", "error": "（仅失败时携带）"}
```

`hook` 取值：`load` / `enable` / `disable` / `unload` / `failed` / `reload` / `update`。领域事件由
`emit_event("core.plugin.lifecycle", payload, version="1", source="xadmin")` 广播，可用 `ctx.on_event` 订阅。

## 八、生命周期管理器（`common.core.plugin.lifecycle`）

| 名称 | 说明 |
| --- | --- |
| `PluginState` | `StrEnum`：`discovered` / `loaded` / `enabled` / `disabled` / `failed` |
| `PLUGIN_STATE_TRANSITIONS` / `can_transition` / `ensure_transition` | 迁移表只读视图；非法迁移抛 `InvalidPluginTransitionError(package_id, current, target)` |
| `PluginDescriptor` | frozen：`package_id`、`version`、`path: Path`、`manifest`、`module=""`、`metadata={}` |
| `PluginStatus` | `package_id`、`version`、`state=DISCOVERED`、`path`、`module_name`、`module_path`、`loaded_at`、`last_error`、`restart_count=0`、`mode="inprocess"`、`permissions: tuple`、`sandbox: dict`、`metadata: dict`；`to_dict() -> dict` |
| `PluginLifecycleError(RuntimeError)` | 基类 |
| `InvalidPluginTransitionError` | 属性 `package_id`、`current`、`target`（兼容 `current_state` / `target_state`） |
| `PluginLoadError` | `(package_id, message, *, stage="")`；属性 `package_id`、`stage` |
| `PluginRegistrationError` | `(package_id, message, *, code="")` |
| `PluginNotFoundError` | `(package_id)` |
| `PluginValidationError(ValueError)` | `(package_id, problems)`；属性 `problems`、`codes`、`code` |
| `PLUGIN_MODULE_FILENAME="plugin.py"`、`LIFECYCLE_EVENT_NAME="core.plugin.lifecycle"` | 常量 |

**`PluginRuntimeManager(*, container=None, extension_registry=None, sandbox_manager=None, permission_policy=None)`**
（默认取进程级单例）。只读属性：`container`、`extension_registry`、`sandbox_manager`、`permission_policy`、`last_transition`。

| 方法 | 行为 |
| --- | --- |
| `register(source, *, module="", metadata=None) -> PluginStatus` | 校验清单（宿主版本 + `PLUGIN_SDK_VERSION`），初始 `discovered`；重复 id 抛 `PluginRegistrationError(code="XADM-PKG-201")`；校验失败抛 `PluginValidationError` |
| `load(package_id)` | `discovered`/`disabled`/`failed` → `loaded`；失败清理置 `failed` 并抛 `PluginLoadError(stage="load")` |
| `enable(package_id)` | `discovered` 自动 `load`；失败回滚置 `failed` 并抛 `PluginLoadError(stage="enable")` |
| `disable(package_id)` | `enabled` → `disabled`；回调异常与清理错误写入 `last_error`（不抛） |
| `unload(package_id)` | 任意非 `discovered` → `discovered`；清理并移除模块缓存 |
| `remove(package_id) -> bool` / `unregister(package_id)` | 必要时先 `unload` 再移除记录；不存在返回 `False` |
| `reload(package_id)` | 重读磁盘清单并热切换；失败保留/回滚旧版本，抛 `PluginLoadError(stage="reload")` |
| `update(package_id, new_source, *, module="", metadata=None)` | 新清单 id 必须一致；失败回滚，抛 `PluginLoadError(stage="update")` |
| `get(package_id)` / `list_plugins()` / `status_map()` | 返回状态拷贝（`list_plugins` 按 id 升序） |
| `describe(package_id) -> dict` | 状态快照 + 上下文登记计数 `registered` |
| `health() -> dict` | `plugins`、`counts{total, by_state}`、`errors{id: last_error}`、`sandbox`（`health_snapshot()`）、`lifecycle_hooks`、`last_transition` |
| `resolve_order(manifests=None, *, host_version="", sdk_version="")` | 缺省取已登记插件清单 |
| `register_lifecycle_audit_hook(callback)` / `unregister_lifecycle_audit_hook(callback)` | 审计回调入参为载荷拷贝；重复登记抛 `ValueError`；撤销返回 `bool` |

进程级单例：`get_plugin_manager()`、`reset_plugin_manager()`。

## 九、清单 `permissions` 与 `sandbox` 字段

清单（`xadmin.json`，schemaVersion 2）的两个顶层可选字段；解析见 `packages/xadmin-common/common/core/package/security.py`。

**`permissions`**：字符串数组（缺失/`null` = 空数组）；权限名须匹配
`^(?:\*|[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+|[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*\.\*)$`；
重复按错误处理（不去重）。非数组 / 元素非字符串 → `XADM-PKG-102`；权限名非法 / 重复 → `XADM-PKG-103`。
序列化时非空才输出。

**`sandbox`**（非对象 / 未知字段 / 整数字段为 bool 或非 int → `XADM-PKG-102`；缺省字段回落默认值）：

| 字段 | 类型 | 默认值 | 规则 | 解析期码 | 校验期码 |
| --- | --- | --- | --- | --- | --- |
| `mode` | str | `"inprocess"` | 仅 `inprocess` / `subprocess` | `XADM-PKG-102` | `XADM-PKG-102` |
| `timeoutMs` | int | `5000` | 正整数 `>= 1` | `XADM-PKG-102` | `XADM-PKG-102` |
| `maxConcurrency` | int | `4` | 正整数 `>= 1` | `XADM-PKG-102` | `XADM-PKG-102` |
| `circuitBreakerThreshold` | int | `5` | 正整数 `>= 1` | `XADM-PKG-102` | `XADM-PKG-102` |
| `resetMs` | int | `30000` | 正整数 `>= 1` | `XADM-PKG-102` | `XADM-PKG-102` |
| `memoryMb` | int | `0` | 非负整数（`0` 不设） | `XADM-PKG-102` | `XADM-PKG-102` |
| `cpuSeconds` | int | `0` | 非负整数（`0` 不设） | `XADM-PKG-102` | `XADM-PKG-102` |

序列化为稀疏形式：全默认值时省略 `sandbox`，否则只输出与默认值不同的字段（camelCase）。运行期对应
`SandboxPolicy`（snake_case）；脚手架 `--template` 显式写出 `{"mode":"inprocess","timeoutMs":5000,"maxConcurrency":4}`。

**问题码速查**：`001` 通用执行失败 / 未知子命令；`101` 清单缺失/坏 JSON/归档缺清单；`102` 类型/必填/未知字段；
`103` 身份/版本区间/权限名/模块声明非法；`104` 模块声明非法；`105` 相对路径非法；`106` contracts 非法；
`201`/`202`/`208` package id / 模块 id / `backend.apps` 重复；`203`/`204`/`205` package 依赖 / 模块依赖 / 契约依赖问题；
`206`/`207` 版本区间不满足 / 依赖成环；`301` CLI 或运行时目标不存在；`401`/`402`/`403` 归档损坏 /
校验和或 sbom 不一致 / 签名或密钥失败；`404`/`405`/`406` 输出已存在 / distro 依赖缺失 / 锁文件非法；
`407`/`408` 缺少 `--confirm` / 备份或读取失败；`409` 操作失败 / 目标冲突 / 状态文件或替换失败；
`410` 插件越权（`PluginPermissionError.code`）。

## 十、CLI 参考

入口：`python manage.py xadmin ...` 或 console script `xadmin ...`（同一实现；`--json` 时 stdout 仅一个合法 JSON，
诊断与错误写 stderr；退出码：成功 `0` / 问题码失败 `1` / 参数用法或未知子命令 `2`）。

### `xadmin dev <plugin_dir> [--once] [--json] [--interval <秒>]`

- 行为：校验清单 → 独立 `PluginRuntimeManager` 注册 / 加载 / 启用 → 输出状态、扩展点贡献、服务计数、能力与健康快照；
  退出时移除插件，不残留模块缓存与线程。
- `--once`：只跑一次并退出（成功 `0` / 失败 `1`；清单非法时 `state="invalid"`，加载/启用失败 `state="failed"`）。
- 非 `--once`：轮询插件目录变化（`--interval` 默认 `0.5`，最小 `0.01`），变化时 `reload()` 并输出事件；
  `KeyboardInterrupt` 优雅退出（退出码 `0`）。
- `--json`：单次输出单个 JSON；监听模式按行输出 JSONL（每事件一行合法 JSON），问题写 stderr。
- JSON 字段：`ok`、`plugin_dir`、`package_id`、`name`、`version`、`state`、`enabled`、`status`（`PluginStatus.to_dict()`
  或 `null`）、`registered`、`services: {"count": n}`、`extensions`（`point_id/contribution_id/version/priority/metadata`）、
  `capabilities`、`health`、`problems`；监听事件额外含 `"event": "initial" | "reload"`。

### `xadmin runtime ...`

通用参数 `--dir <root>`（省略取 `XADMIN_PLUGIN_RUNTIME_DIR`，再回落 `<PROJECT_DIR>/plugins_runtime`）、`--json`。
载荷中 `plugins` 条目为 `{id, version, state, enabled, desired_enabled, available, path, error}`。

| 子命令 | 参数 | 行为 / 载荷要点 | 退出码 |
| --- | --- | --- | --- |
| `list` | `[--dir] [--json]` | **只读**（不改状态文件、不加载插件）：`{ok, dir, order, plugins, problems}` | 0/1 |
| `status <id>` | `[--dir] [--json]` | `{ok, id, name, version, kind, description, path, state, enabled, desired_enabled, available, error, manifest, plugin, manager_status, registered, service_count, extensions, capabilities, health, problems}`；未找到 `XADM-PKG-301` | 0/1 |
| `health` | `[--dir] [--json]` | `{ok, root, watching, order, counts{total, available, enabled, errors}, plugins, problems, manager}` | 0/1 |
| `enable <id>` | `[--dir] [--json]` | 校验存在与阻塞问题 → 持久化启用意图 → `sync()`；失败回滚状态文件。载荷含 `action="enable"`、`plugin`、`plugins`、`problems` | 0/1 |
| `disable <id>` | `[--dir] [--json]` | 持久化移除启用意图并停用 / 卸载；未找到 `XADM-PKG-301` | 0/1 |
| `reload <id>` | `[--dir] [--json]` | 热重载（未注册先 `sync()`；保留启用状态）；失败由管理器回滚旧版本 | 0/1 |
| `install <archive.xadminpkg>` | `[--dir] [--enable] [--force] [--key <pubkey>] [--json]` | 校验归档（401/402/403）→ 安全解包 → 清单兼容校验 → 原子替换 `<root>/<package_id>/`；已存在且未 `--force` → `409`；`--enable` 失败回滚状态文件；载荷含 `action="install"`、`package_id`、`version`、`path`、`enabled` | 0/1 |
| `upgrade <archive.xadminpkg>` | `[--dir] [--key <pubkey>] [--json]` | 覆盖安装并保留启用状态；版本变化由 `sync()` 触发管理器热更新，同版本重装触发热重载；`action="upgrade"` | 0/1 |

### `xadmin package create <name> --template ...`

`--template` 取 `fullstack` / `backend` / `adapter` / `widget`（省略保持既有默认行为）。通用参数：
`--with-demo-model`、`--no-frontend`、`--path`、`--frontend-root`、`--host`、`--force`、`--dry-run`、`--json`。
命名归一：`my-notes` / `my_notes` → 包 id `my_notes`、组件 `MyNotes`、前端目录 `my-notes`；
`--json` 载荷 `{ok, package_id, files, manifest, problems}`。

| 模板 | 后端产物 | 前端产物 | 清单要点 |
| --- | --- | --- | --- |
| `fullstack` | v2 骨架（`pyproject.toml` / `README.md` / `xadmin.json` / `apps.py` / `config.py` / `modules.py` / 迁移 / 种子 / 冒烟测试）+ `plugin.py`；`--with-demo-model` 追加示例模型 / CRUD / 迁移 / 权限点 | 找到前端仓根时生成 `src/extensions/<dir>/`（`index.vue`、`utils/{api.ts,hook.tsx}`、`locales`） | `backend.apps=(id,)`、`modules` 1 个、`seeds=("seeds",)`、`permissions=["service.register","extension.register","event.subscribe"]`、`sandbox` 默认声明 |
| `backend` | 同 `fullstack` 后端 + `plugin.py` | 强制不生成 | 同 `fullstack`（`frontend.extensions=""`） |
| `adapter` | `pyproject.toml` / `README.md` / `__init__.py` / `xadmin.json` / `apps.py` / `adapter.py`（`register_adapter()` + `register_capability`）/ 冒烟测试 | 无 | `backend.apps=(id,)`、无 `modules` / `seeds`、`permissions=["capability.register","extension.register"]`、`sandbox` 默认声明 |
| `widget` | `pyproject.toml` / `README.md` / `__init__.py` / `xadmin.json`（无 `apps`）/ 冒烟测试 | 必须找到前端仓根：`src/extensions/<dir>/`（`index.ts` 用 `defineExtension` + `registerExtension` 贡献 `shellSlots: navbar-actions`、`Widget.vue`、`style.css`、`README.md`、`locales`） | `frontend.extensions=<dir>`、`sdk.frontend="^1"`、`permissions=["extension.register"]`、`sandbox` 默认声明；`--no-frontend` 或缺前端根 → `XADM-PKG-001` |
| 省略 | 既有 v2 骨架（无 `plugin.py`） | 找到前端仓根时生成扩展页 | 无 `permissions`；`sandbox` 省略（默认） |

**环境变量**：`XADMIN_PLUGIN_RUNTIME_DIR`（运行时根目录，缺省 `<PROJECT_DIR>/plugins_runtime`）；
`XADMIN_PLUGIN_RUNTIME_WATCH`（Django 启动期 `sync()` + 文件轮询，**默认开启**；显式设 `0/false/no/off` 关闭；
pytest 与 `migrate` / `test` / `xadmin` / `load_init_json` 等命令自动跳过）。

## 十一、前端 `@xadmin/sdk` 新增 API

### runtime 扩展热加载 / 热重载 / 只读查询

| 导出 | 签名 / 行为 |
| --- | --- |
| `parseRuntimeExtensionManifest` | `(raw) -> RuntimeExtensionManifest`；严格字段白名单、安全相对路径、semver；不合法抛 `RuntimeExtensionError` |
| `loadRuntimeExtension` | `(manifest, options?) -> Promise<RuntimeExtensionLoadResult>`；清单校验 → host/sdk 兼容 → 同源 URL → `files` SHA-256 → 动态加载默认导出 → 定义校验 → 注册与样式注入；同 id 旧版本仅在新版本完整成功后切换；失败返回 `{ok:false, code, error}` 不抛错 |
| `reloadRuntimeExtension` | `(id, options?: RuntimeExtensionReloadOptions) -> Promise<RuntimeExtensionLoadResult>`；缺省从 `${baseUrl}/index.json` 取该 id 最高版本（可用 `options.manifest` 指定），走完整校验加载；失败时旧版本保持 loaded；同 id 加载/重载按到达顺序串行 |
| `unloadRuntimeExtension` | `(id) -> void`；幂等：移除注册、带标记样式与已加载表条目（已注册扩展词条不撤销） |
| `getLoadedRuntimeExtension` | `(id) -> LoadedRuntimeExtension \| undefined`（副本：`id/version/manifest/definition/styleUrls`） |
| `isRuntimeExtensionLoaded` | `(id) -> boolean` |
| `listLoadedRuntimeExtensions` | `() -> LoadedRuntimeExtension[]`（按 id 升序，仅当前生效版本） |
| `listRuntimeExtensions` | `() -> Array<{id, version, manifest}>` |

选项 `RuntimeExtensionLoadOptions`：`baseUrl`（默认 `/api/xadmin/extensions`）、`fetchImpl`、`loadModule`、
`verifyChecksums`（默认 `true`）、`injectStyle`、`removeStyle`、`hostVersion`、`sdkVersion`、`timeoutMs`（默认 `15000`）；
`RuntimeExtensionReloadOptions` 额外含 `manifest`。结果 `{ok, id, version, definition?, code?, error?}`。
错误码 `XADM-EXT-001` 清单非法、`002` 非法路径、`003` 版本不兼容、`004` 校验和不一致、`005` 模块加载失败、
`006` 定义非法、`007` 注册冲突、`008` 超时。

### 动态扩展点

| 导出 | 签名 / 语义 |
| --- | --- |
| `defineExtensionPoint` | `(def) -> ExtensionPointDefinition`；校验并冻结副本（不写注册表）；`id` 匹配 `^[a-z][a-z0-9_.:-]*$`，可选 `version`（非空串，缺省 `1`）、`description`、`adapter` |
| `registerExtensionPoint` | `(def) -> void`；同 id 重复注册 fail-fast（抛错）；写入响应式注册表 |
| `unregisterExtensionPoint` | `(id) -> void`；仅移除扩展点定义（含适配器/版本元数据），不存在 no-op |
| `getExtensionPointContributions` | `(pointId) -> ResolvedExtensionPointContribution[]`；按 `priority` 降序（缺省 0）、同级保持注册序；返回副本并附 `extensionId` |
| `invokeExtensionPoint` | `(pointId, ...args) -> Promise<ExtensionPointInvokeResult<R>>`；按优先级 `await` 带 `handler` 的贡献；单个抛错记入 `errors` 并 `console.warn`（前缀 `[extensions]`），不影响其它贡献；`ok = errors.length === 0` |

**贡献项结构**（`defineExtension({ id, contributions: { extensionPoints: { [pointId]: [...] } } })`）：

| 字段 | 约束 |
| --- | --- |
| `id` | 必填非空；同一扩展点下单扩展内唯一且跨扩展唯一（`registerExtension` 冲突 fail-fast） |
| `handler` | `(...args) => unknown`；与 `component` 至少一个 |
| `component` | Vue 组件；与 `handler` 至少一个；仅提供 `component` 的贡献不参与 `invokeExtensionPoint` |
| `priority` | 可选有限数字，缺省 `0` |
| `version` / `apiVersion` | 可选非空串；贡献版本取 `apiVersion ?? version` |

返回项附加 `extensionId`。调用结果：`{pointId, ok, results: [{contributionId, extensionId, value}],
errors: [{pointId, contributionId, extensionId, error}]}`。

**版本适配与异常隔离**：扩展点版本缺省 `1`；贡献主版本一致直接生效；不一致或无法解析时——
声明了 `adapter` 则调用 `adapter(contribution, ctx)`（`ctx = {pointId, pointVersion, contributionVersion, extensionId}`，
返回部分字段与贡献合并或 `null` 跳过，抛错也跳过并告警）；无适配器则告警跳过，不抛错不阻断其它贡献。
扩展注销（`unregisterExtension` / `resetExtensions`）时其 `extensionPoints` / `shellSlots` 贡献一并消失；
`resetExtensions` 同时清空扩展点定义（不清 RePlusPage 渲染器表）。

## 十二、HTTP 管理端点（`/api/xadmin/plugins`）

与 `xadmin runtime` CLI 对齐；路径无尾斜杠，走默认 DRF 权限链（`IsAuthenticated` + 菜单权限点），
权限点手工维护在 `system/seeds/menu.json` 的 `SystemCodeGen` 页面下（`<动作>:SystemCodeGen`；`admin` 默认授予，超管可访问）。
运行时根取 `XADMIN_PLUGIN_RUNTIME_DIR`（缺省 `<PROJECT_DIR>/plugins_runtime`），上传经独立临时目录落盘并随请求清理。
响应信封 `{code, detail, requestId, timestamp, data}`：成功 `code=1000`/HTTP 200；失败 `code=1001`、
`data.problems[]` 含问题码，HTTP 状态：`XADM-PKG-301` → 404、`XADM-PKG-409` → 409，其余失败 → 400。

| 方法与路径 | 权限码 | 参数 / 行为 | 成功 `data` 要点 |
| --- | --- | --- | --- |
| `GET /api/xadmin/plugins` | `list:SystemCodeGen` | 只读扫描 | `{ok, dir, order, plugins[], problems[]}`；条目含 `id/version/state/enabled/available/path/error` |
| `GET /api/xadmin/plugins/health` | `health:SystemCodeGen` | 健康快照；有插件问题时仍 200 | `{ok, root, watching, order, counts, plugins, problems, manager}` |
| `GET /api/xadmin/plugins/<id>` | `retrieve:SystemCodeGen` | 单插件详情；未知插件 404 | `status` 载荷（清单 / 状态 / 扩展贡献 / 能力 / 健康） |
| `POST /api/xadmin/plugins/<id>/enable` | `enable:SystemCodeGen` | 校验存在/依赖 → 持久化并加载；失败回滚状态文件 | `{ok, action:"enable", id, plugin, error, problems, order, plugins}`；阻塞依赖问题 400 |
| `POST /api/xadmin/plugins/<id>/disable` | `disable:SystemCodeGen` | 移除启用意图并停用/卸载；未知插件 404 | 同上，`action:"disable"` |
| `POST /api/xadmin/plugins/<id>/reload` | `reload:SystemCodeGen` | 热重载（保留启用状态；未注册先同步注册）；失败回滚旧版本 | 同上，`action:"reload"`，另含 `state`、`version` |
| `POST /api/xadmin/plugins/install` | `install:SystemCodeGen` | `multipart`：`file`（必填 `.xadminpkg`）、`enable`、`force`（真值 `1/true/yes/on`）；已存在且未 `force` → 409 | `{ok, action:"install", package_id, version, path, enabled, plugin, error, problems, order, plugins}` |
| `POST /api/xadmin/plugins/upgrade` | `upgrade:SystemCodeGen` | `multipart`：`file`（必填）；覆盖落盘并保留启用状态（热更新 / 同版本重载） | 同上，`action:"upgrade"` |

**上传与错误码**：归档默认上限 20 MB（`XADMIN_PLUGIN_UPLOAD_MAX_BYTES` 字节数可覆盖）；缺 `file`/空文件
→ 400、超限 → 413（`XADM-PKG-001`）；归档损坏/校验和或签名失败 → 400（`XADM-PKG-401/402/403`）；
冲突或写盘失败 → 409（`XADM-PKG-409`）；未知插件 → 404（`XADM-PKG-301`）。未登录 401，无权限点 403。
签名归档的 `--key` 校验仅 CLI 支持（HTTP 不接受本地公钥路径）。
