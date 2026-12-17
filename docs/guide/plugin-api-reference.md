# 插件运行时 API 参考（后端 SDK / 清单）

> 插件运行时框架的**后端稳定面、清单字段、问题码**参考，签名、字段、错误码与默认值以代码为准。
> 架构见 [plugin-framework.md](../architecture/plugin-framework.md)；上手见 [plugin-quickstart.md](plugin-quickstart.md)；
> 开发机制见 [plugin-development.md](plugin-development.md)；决策见 [ADR-109](../adr/ADR-109-plugin-runtime-framework.md)。
>
> 本文已拆分为三篇（单篇均 ≤ 40 KB）：
> **本文** = 后端 SDK 核心 + 清单字段 + 问题码；[CLI 与 HTTP 管理端点参考](plugin-api-reference-cli.md) = `xadmin dev` / `xadmin runtime` / `xadmin package create`、`/api/xadmin/plugins`、环境变量与浸泡脚本；
> [前端 SDK API 参考](plugin-api-reference-frontend.md) = `@xadmin/sdk` runtime 扩展 / 动态扩展点 / runtime 词条。

## 一、导入面

| 导入面 | 位置 | 说明 |
| --- | --- | --- |
| `xadmin.sdk` | `packages/xadmin-common/xadmin/sdk/__init__.py` | 推荐门面；按需解析，首次访问才导入提供方；与 `common.plugin_sdk` 同名对象为同一引用（`is` 成立） |
| `common.plugin_sdk` | `packages/xadmin-common/common/plugin_sdk.py` | 稳定导出落点；只增不删，`PLUGIN_SDK_VERSION = "1"` 仅破坏性变更递增 |
| `@xadmin/sdk`（前端） | `xadmin-client/src/sdk/plugin/index.ts` | 前端门面；兼容别名 `@/sdk/plugin`（同一模块实例）；见 [前端 SDK API 参考](plugin-api-reference-frontend.md) |

惰性导出（首次访问时解析业务域符号）：`require_human`、`publish_task`、`get_biz_syncer`。未收录名字访问抛 `AttributeError`。

**基础二开导出（非运行时框架，`common.plugin_sdk` / `xadmin.sdk` 稳定面同源）**：

| 分组 | 导出名 |
| --- | --- |
| 模型 / 视图基座 | `BaseModelSet`、`SearchColumnsAction`、`SearchFieldsAction`、`BaseModelSerializer`、`BaseFilterSet`、`DbAuditModel`、`DynamicPageNumber` |
| 能力与领域事件 | `capability`、`register_capability`、`unregister_capability`、`get_capability`、`get_capability_record`、`list_capabilities`、`reset_capabilities`、`CapabilityRecord`、`DomainEvent`、`EventHandlerRegistration`、`emit_event`、`register_event_handler`、`unregister_event_handler`、`list_event_handlers`、`reset_event_handlers` |
| 契约 / 清单 / 模块 | `register_contract`、`unregister_contract`、`resolve_contracts`、`ContractEntry`、`ContractProvider`、`ContractRequirement`、`ContractResolution`、`PackageManifest`、`SandboxDeclaration`、`MANIFEST_SCHEMA_VERSION`、`load_package_manifest`、`validate_package_manifest`、`is_valid_permission_name`、`ModuleSpec`、`CORE`、`STANDARD`、`OPTIONAL`、`ApprovalRequired` |
| 任务 / 权限 / 日志 | `register_as_period_task`、`shared_permissions`、`get_logger` |
| 惰性业务域符号 | `require_human`（匿名写端点人机校验）、`publish_task`（通知扇出任务）、`get_biz_syncer`（审批终态回写解析） |

二开测试辅助 `xadmin.testing`（零数据库依赖）：`assert_package_manifest`、`build_test_registry`、`assert_package_registry`，用法见
[plugin-development.md](plugin-development.md) 二点七。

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
| `clear_all` / `reset_to_builtins` / `reset` / `reset_point` | `clear_all()` 全清；`reset()` 清空自定义内容并重新登记标准点；`reset_point(point_id)` 移除该点贡献 / 别名 / 适配器并恢复标准点（自定义点保留点声明、仅清贡献与别名 / 适配器） |
| `remove_point` | `remove_point(point_id, *, remove_contributions=False, allow_standard=False) -> bool`；移除点声明并清理指向它的别名与适配器；点不存在幂等返回 `False`，非法 `point_id` 抛 `ExtensionPointError`；标准点默认拒绝（`standard_point`），仍有贡献且未传 `remove_contributions=True` 时拒绝（`point_has_contributions`）；在途 `call` 使用快照不受影响 |

`remove_point` 的典型调用方是 `PluginContext.define_extension_point` 的自动清理：本插件**新建**的点在撤销时调用
`remove_point(point_id, remove_contributions=True, allow_standard=True)`；对**既有**点的覆盖则恢复原定义（`define(..., replace=True)`）。
标准点由 `reset_point` / `reset_to_builtins` 恢复契约声明。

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
| `SandboxPolicy` | frozen：`mode="inprocess"`、`timeout_ms=5000`、`max_concurrency=4`、`circuit_breaker_threshold=5`、`reset_ms=30000`、`memory_mb=0`、`cpu_seconds=0`；`from_mapping(data)` 兼容 camelCase/snake_case 且拒未知键；正整数字段 > 0，资源限制 ≥ 0（0 不设） |
| `SandboxResult` | frozen：`ok`、`value=None`、`error=""`、`error_type=""`、`timed_out=False`、`degraded=False`、`circuit_open=False`、`elapsed_ms=0.0`、`runner="inprocess"` |
| `CircuitBreaker` | `(threshold=5, reset_ms=30000, clock=None)`；`allow(key)` / `record_success(key)` / `record_failure(key)` / `state(key)` / `snapshot()` / `reset(key=None)`（`state` 取 `closed\|open\|half_open`） |
| `STAT_KEYS` | `("executed","succeeded","failed","timed_out","circuit_open","busy","degraded")` |
| `SandboxError(RuntimeError)` | 参数 / 协议错误（非法目标、payload 不可 JSON 序列化等） |
| `InProcessSandbox` | `(policy=None, *, breaker=None, clock=None)`；属性 `policy` / `breaker`；`execute(fn, *args, policy=None, key="", fallback=<未传>, **kwargs)`；`stats(key=None)` / `reset(key=None)` / `shutdown(wait=True)` |
| `SubprocessSandbox` | `(policy=None, *, breaker=None, clock=None)`；属性 `policy` / `breaker`；`execute(target, payload=None, *, args=None, kwargs=None, policy=None, key="", fallback=<未传>, extra_env=None, module_file=None, module_source=None, module_root=None, adapt_arity=False)`；`stats(key=None)` / `reset(key=None)` |
| `SandboxManager` | `(policy=None, *, clock=None)`；属性 `policy` / `breaker`；`execute(plugin_id, fn, *args, policy=None, fallback=<未传>, **kwargs)`；`execute_subprocess(plugin_id, target, payload=None, *, policy=None, fallback=<未传>, extra_env=None, args=None, kwargs=None, module_file=None, module_source=None, module_root=None, adapt_arity=False)`；`health_snapshot()`；`reset(plugin_id=None)`；`shutdown(wait=True)` |
| 单例 | `get_sandbox_manager(policy=None)`（`policy` 仅首次生效）、`reset_sandbox_manager()` |

**降级语义**：正常 `ok=True, degraded=False`；异常 `ok=False, degraded=False`；超时 `ok=False, timed_out=True`；熔断拒绝 `ok=False, degraded=True, circuit_open=True`；并发满 `ok=False, degraded=True`；任一失败给 `fallback` → `ok=True, value=fallback, degraded=True` 并保留原因字段（`error` / `error_type` / `timed_out` / `circuit_open`）。
统计：`executed` / `succeeded` / `failed` 次数，`timed_out` / `circuit_open` / `busy` 原因次数与 `degraded` 降级次数。
`SandboxManager.health_snapshot()` 返回 `{policy{...}, circuits{key: {state, failures, probing, opened_at}}, inprocess{STAT_KEYS...}, subprocess{STAT_KEYS...}}`。

**子进程协议（`sandbox_worker.py`）**：

```text
stdin  JSON: {"target": "module:function", "payload": <JSON>, "memoryMb": 0, "cpuSeconds": 0}
         或 {"target": "module:function", "args": [...], "kwargs": {...}, "memoryMb": 0, "cpuSeconds": 0}
源码加载：    {"target": "on_load", "moduleFile": "/abs/plugin.py", "moduleSource": "<源码可选>",
               "moduleRoot": "/abs/plugin_root", "args": [...], "adaptArity": true, "memoryMb": 0, "cpuSeconds": 0}
stdout JSON: {"ok": true, "value": <JSON>} 或 {"ok": false, "error": "...", "errorType": "..."}
```

- `target` 非源码模式下形如 `module.path:function`（支持 `module:Class.method`，中途遇类先无参构造实例再取绑定方法）；
  按源码加载时改为属性路径（`on_load` / `Class.method`，匹配 `^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$`）。
- 参数两种互斥形态：旧单参数 `payload`（作为唯一位置参数；`payload=None` 表示无参）或多参数 `args`（位置参数序列，不能是 str/bytes/映射）
  与 `kwargs`（字符串键映射）；`payload is not None` 与 `args` / `kwargs` 同时传入抛 `SandboxError`；参数不可 JSON 序列化抛 `SandboxError`。
  请求带 `args` / `kwargs` 任一字段时按 `fn(*args, **kwargs)` 调用，否则回落 `payload` 单参数协议。
- `adapt_arity=True`（请求字段 `adaptArity`）：worker 用 `inspect.signature` 绑定实参，无法绑定且目标可无参调用时回退无参调用，否则保持原实参让 `TypeError` 暴露。
- `extra_env` 覆盖 / 追加子进程环境变量（默认继承当前环境，并把宿主 `sys.path` 并入 `PYTHONPATH`，`PYTHONIOENCODING=utf-8`）。
- 源码加载协议（`module_file` 路径或 `module_source` 源码；`module_root` 插件根）：`target` 为属性路径，worker 临时把入口目录 / 插件根加入
  `sys.path` 并把入口以带 `__path__` 的独立 package 名称执行（支持 `from .helper import` 与 `import helper`，禁用 `.pyc` 写入）；
  `module_file` 接受 `str` / `PathLike`，`module_source` 须为字符串，`module_root` 接受 `str` / `PathLike`。
- 返回值须 JSON 可序列化，否则 worker 以 `str(value)` 返回；目标普通异常 → `ok=false` 退出码 0；崩溃 / 非合法 JSON → 父进程结果
  `error_type="SubprocessProtocolError"`（退出码非 0 且 stderr 尾 500 字符进入 `error`）。
- 超时 → `proc.kill()` + `communicate(timeout=2)` 回收，`error_type="TimeoutError", timed_out=True`；并发满 → `error_type="ConcurrencyLimit"`；
  熔断 → `error_type="CircuitOpen", circuit_open=True`。资源限制由 worker 尽力施加（POSIX `RLIMIT_AS` 按 `memory_mb * 1024 * 1024`、
  `RLIMIT_CPU` 按 `cpu_seconds`，与 hard limit 取小；`resource` 不可用或设置失败静默跳过）。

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
| `PermissionPolicy` | `(*, dev_mode=False, trusted_permissions=(), allow_all=False)`（`trusted_permissions` 构造期校验，非法抛 `InvalidPermissionError`）；属性 `dev_mode` / `allow_all` / `trusted_permissions`；`effective_permissions(manifest)->frozenset[str]`；`resolve(manifest)->PluginSecurityContext`；`audit_context(ctx)->dict` |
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
`103` 版本约束非法、`206` host / sdk 兼容区间不满足或当前版本不可解析、`207` package 依赖成环、`101` 清单加载失败。

## 七、插件上下文与插件作者契约（`common.core.plugin.context` / `lifecycle_subprocess`）

**`plugin.py` 查找顺序**：① 描述符显式 `module`（存在但缺失抛 `PluginLoadError(stage="resolve")`）；② `<root>/plugin.py`；
③ `<root>/<package-id>/plugin.py`；④ `<root>/<backend.apps[0]>/plugin.py`；都不存在则为声明式插件
（无运行时模块，以空上下文完成 load / enable）。

**可选导出函数**（`inprocess` 模式经权限作用域 + 沙箱执行）：`register(ctx)`（启用装配，含禁用后重新启用）、
`on_load(ctx)`、`on_enable(ctx)`（`register` 之后）、`on_disable(ctx)`（禁用时、撤销注册之前）、
`on_unload(ctx)`（卸载时、清理之前）、`handle_hook(event, payload)`（每次生命周期转换，异常隔离）；失败转 `PluginLoadError` 或告警。
入口模块以唯一 generation 名 `_xadmin_runtime_plugin_<safe_id>_<generation>` 动态导入为独立 package
（加载期间入口目录 / 插件根临时入 `sys.path`，禁用 `.pyc` 写入；卸载 / 重载按对象身份清理顶层辅助模块）。

**`sandbox.mode="subprocess"` 契约**：插件源码**不在宿主导入**（仅 AST 预检）；每次回调（`on_load` / `on_enable` / `on_disable` /
`on_unload` / `handle_hook`，缺入口或缺该回调即成功、不派生子进程）在独立子进程加载入口源码执行，超时硬 kill；**不调用 `register(ctx)`**，
不支持宿主 `PluginContext` 注册面，也无跨回调进程内状态（需注册能力用 `inprocess`）。
- `on_*` 可声明一个位置参数接收只读 JSON 上下文，或声明无参（`adapt_arity=True` 自动适配）；`handle_hook(event, payload)` 接收事件名与生命周期载荷。
- 上下文 payload 字段：`package_id`、`version`、`permissions`（列表）、`mode="subprocess"`、`path`（插件根）、`metadata`（JSON 安全化）、
  `manifest`（`id`/`name`/`version`/`kind`/`description`/`requires`/`backend.apps` 摘要）、`sandbox`（`mode`/`timeout_ms`）；宿主侧不提供可调用能力，修改不回写。
- 失败 / 超时：回调异常、协议崩溃、超时统一转 `PluginLoadError(stage=<回调名>)`（消息含失败原因）；`load` / `enable` 失败按状态机清理并置 `failed`，
  `disable` / `unload` 失败隔离写入 `last_error` 不阻断清理；超时由 `SubprocessSandbox` 立即 `kill` 并回收。
- 热切换 / 回滚：切换前物化旧版本全量源码快照（`ensure_subprocess_snapshot`）供旧回调继续按旧源码执行；切换失败回滚到旧快照目录执行；
  后续成功切换 / 卸载清理临时目录。
- 状态观测：`PluginStatus.mode == "subprocess"`、`module_name == ""`、`module_path` 指向入口（回滚后指向快照入口）、
  `callbacks` 为入口 AST 顶层的已知回调名（见 §八）；`describe()` / `health()` 同步展示。

**构造**：`PluginContext(manifest, *, security_context=None, sandbox_policy=None, container=None, host_container=None, extensions=None, sandbox_manager=None, metadata=None)`；工厂 `create_plugin_context(manifest, *, host_container=None, policy=None, registry=None, sandbox_manager=None, metadata=None)`。
属性：`manifest/package_id/version/security_context/sandbox_policy/container/host_container/extensions/sandbox_manager/metadata`、`root -> Path`、`registered -> dict`；支持 `with`（退出 `cleanup()`）。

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
`hook` 取 `load`/`enable`/`disable`/`unload`/`failed`/`reload`/`update`；领域事件由 `emit_event("core.plugin.lifecycle", payload, version="1", source="xadmin")` 广播，可用 `ctx.on_event` 订阅。

## 八、生命周期管理器（`common.core.plugin.lifecycle`）

| 名称 | 说明 |
| --- | --- |
| `PluginState` | `StrEnum`：`discovered` / `loaded` / `enabled` / `disabled` / `failed` |
| `PLUGIN_STATE_TRANSITIONS` / `can_transition` / `ensure_transition` | 迁移表只读视图；非法迁移抛 `InvalidPluginTransitionError(package_id, current, target)` |
| `PluginDescriptor` | frozen：`package_id`、`version`、`path: Path`、`manifest`、`module=""`、`metadata={}` |
| `PluginStatus` | `package_id`、`version`、`state=DISCOVERED`、`path`、`module_name`、`module_path`、`loaded_at`、`last_error`、`restart_count=0`、`mode="inprocess"`、`permissions: tuple`、`sandbox: dict`、`metadata: dict`、`callbacks: tuple`；`to_dict() -> dict`（状态转字符串、权限 / 回调转列表、sandbox / metadata 拷贝） |
| `PluginLifecycleError(RuntimeError)` | 基类 |
| `InvalidPluginTransitionError` | 属性 `package_id`、`current`、`target`（兼容 `current_state` / `target_state`） |
| `PluginLoadError` | `(package_id, message, *, stage="")`；属性 `package_id`、`stage` |
| `PluginRegistrationError` | `(package_id, message, *, code="")` |
| `PluginNotFoundError` | `(package_id)` |
| `PluginValidationError(ValueError)` | `(package_id, problems)`；属性 `problems`、`codes`、`code` |
| `PLUGIN_MODULE_FILENAME="plugin.py"`、`LIFECYCLE_EVENT_NAME="core.plugin.lifecycle"` | 常量 |

**`PluginRuntimeManager(*, container=None, extension_registry=None, sandbox_manager=None, permission_policy=None)`**（默认取进程级单例）。
只读属性：`container`/`extension_registry`/`sandbox_manager`/`permission_policy`/`last_transition`。

| 方法 | 行为 |
| --- | --- |
| `register(source, *, module="", metadata=None)` | 校验清单（宿主 + SDK），初始 `discovered`；重复 id → `PluginRegistrationError(XADM-PKG-201)`；非法 → `PluginValidationError` |
| `load(package_id)` | `discovered`/`failed` → `loaded` 并导入（或 AST 预检）入口、`on_load`、固化源码快照、刷新 `callbacks`；`disabled` → 仅恢复状态并广播，不重新导入；失败清理置 `failed` 并抛 `PluginLoadError(stage="load")` |
| `enable(package_id)` | `discovered` 自动 `load`；`inprocess` 依次 `register(ctx)`、`on_enable(ctx)`（`subprocess` 跳过 `register`，仅执行 `on_enable` 子进程回调）；失败清理置 `failed`，抛 `PluginLoadError(stage="enable")` |
| `disable(package_id)` | `enabled` → `disabled`：`on_disable(ctx)`（异常隔离）+ `context.cleanup()` 逆序撤销；模块 / 上下文保留在记录中便于快速重新启用，回调错误写入 `last_error`（不抛） |
| `unload(package_id)` | 非 `discovered` → `discovered`：`on_unload(ctx)` 隔离执行 → `context.cleanup()` → 卸载生成模块及辅助模块 → 清理快照临时目录；清空 `module_name` / `module_path` / `loaded_at` / `callbacks` |
| `remove` / `unregister(package_id)` | 必要时先 `unload` 再移除记录；不存在返回 `False` |
| `reload(package_id)` | 重读磁盘清单（id 必须一致）并热切换；失败保留 / 回滚旧版本，抛 `PluginLoadError(stage="reload")` |
| `update(package_id, new_source, *, module="", metadata=None)` | 新清单 id 必须一致；失败回滚，抛 `PluginLoadError(stage="update")` |
| `get` / `list_plugins` / `status_map` | 返回状态拷贝（`list_plugins` 按 id 升序） |
| `describe(package_id)` | 状态快照字典；无上下文时与 `to_dict()` 同形，有上下文时附 `registered` 登记计数 |
| `health()` | `plugins`（状态字典列表）/ `counts{total, by_state}` / `errors{id: last_error}` / `sandbox`（`SandboxManager.health_snapshot()`）/ `lifecycle_hooks`（`core.lifecycle.hook` 贡献数）/ `last_transition` |
| `resolve_order(manifests=None, *, host_version="", sdk_version="")` | 缺省取已登记插件清单 |
| `register_lifecycle_audit_hook` / `unregister_lifecycle_audit_hook` | 审计回调收载荷拷贝；重复抛 `ValueError`；撤销返回 `bool` |

进程级单例：`get_plugin_manager()` / `reset_plugin_manager()`。

**全量源码快照与回滚**（`common.core.plugin.lifecycle_snapshot` / `lifecycle_snapshot_store`，内部模块，行为属公开稳定性面）：

- 装载成功时 `capture_record_sources` 固化 `record.source_snapshot`；热切换前 `capture_module_snapshot` 取当前快照（优先复用已固化快照，
  否则由模块保留源码 / 磁盘源码重新捕获）。
- `ModuleSnapshot`（frozen）：`package_id`、`source`（入口源码）、`module_file: Path`、`files`（相对 posix 路径 → 源码的只读映射，
  含入口与插件根 / 包目录下全部 `.py`，跳过 `__pycache__`、隐藏目录与隐藏文件）、`entry`（入口相对路径）、`root: Path | None`。
- 入口源码优先取模块属性 `__xadmin_plugin_source__`（加载时保留文本），其次 `inspect.getsource`，最后读磁盘；辅助模块取磁盘当前态。
- 回滚：`load_snapshot_module(snapshot, generation)` 把快照物化到 `tempfile.mkdtemp(prefix="xadmin_plugin_snapshot_")`
  （`files` 按相对布局写盘，拒绝绝对路径 / `..` / 空段；写盘失败清理半成品后上抛），再按入口相对路径以 `compile + exec` 加载**全新 generation** 模块
  （`plugin_root` 指向快照目录，入口对同目录 / 包内辅助模块的相对与绝对导入均解析到快照内容），并把快照目录记在模块属性
  `__xadmin_snapshot_dir__` 供卸载清理；加载失败清理临时目录并包装为 `PluginLoadError`。
- 子进程模式：热切换前 `ensure_subprocess_snapshot(record, snapshot)` 物化旧快照并把 `record.module_file` / `status.module_path` 指向快照入口
  （清理上一个快照目录）；回滚时将旧快照物化到独立临时目录，以快照入口与根目录执行旧版本回调。
- 磁盘 helper 被修改 / 改坏 / 删除时，只要旧快照存在且新版本装配失败，回滚重建的旧模块仍使用快照里的旧 helper 行为。
- 临时目录生命周期：重复失败只保留当前一份快照目录（新物化前 / 清理旧目录）；后续成功热切换、`teardown`、`unload`、卸载模块时清理
  （`cleanup_snapshot_dir`：`shutil.rmtree(..., ignore_errors=True)` + 异常隔离，不阻塞状态迁移）。
- 回滚失败（快照不可用但原本有模块，或回滚装配再次失败）才把状态降级为 `failed` 并写入 `last_error`；`discovered` 状态热更新只刷新描述符与状态，
  `failed` 状态热更新后重新 `load`。

**`PluginStatus.callbacks`**：入口声明的回调名元组，在 `load`、热切换成功后与回滚成功后由 `exported_callback_names` 刷新，`unload` / 装载失败清理时清空。
`inprocess` 模式取模块上可调用的已知导出名（按 `register` / `on_load` / `on_enable` / `on_disable` / `on_unload` / `handle_hook` 的固定顺序，
仅列实际存在且可调用的）；`subprocess` 模式按入口源码 AST 顶层定义（`FunctionDef` / `AsyncFunctionDef` / `ClassDef` / 赋值与注解赋值目标）
筛选同一已知名列表（预检读取 / 语法错误时返回空元组；若源码定义 `register` 也会列出，但子进程模式不调用它）。
`describe()` 与 `health()` 的 `plugins[]` 中 `callbacks` 以列表形式输出。

## 九、清单 `permissions` 与 `sandbox` 字段

清单（`xadmin.json`，schemaVersion 2）的两个顶层可选字段；解析见 `packages/xadmin-common/common/core/package/security.py`；
SDK 暴露 `SandboxDeclaration` 与 `is_valid_permission_name`。

**`permissions`**：字符串数组（缺失/`null` = 空数组）；权限名须匹配
`^(?:\*|[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+|[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*\.\*)$`；
重复按错误处理（不去重）。非数组 / 元素非字符串 → `XADM-PKG-102`；权限名非法 / 重复 → `XADM-PKG-103`。
序列化时非空才输出。

**`sandbox`**（非对象 / 未知字段 / 整数字段为 bool 或非 int → `XADM-PKG-102`；缺省字段回落默认值）：

| 字段 | 类型 | 默认值 | 规则（解析/校验期码均 `XADM-PKG-102`） |
| --- | --- | --- | --- |
| `mode` | str | `"inprocess"` | 仅 `inprocess` / `subprocess` |
| `timeoutMs` | int | `5000` | 正整数 `>= 1` |
| `maxConcurrency` | int | `4` | 正整数 `>= 1` |
| `circuitBreakerThreshold` | int | `5` | 正整数 `>= 1` |
| `resetMs` | int | `30000` | 正整数 `>= 1` |
| `memoryMb` | int | `0` | 非负整数（`0` 不设） |
| `cpuSeconds` | int | `0` | 非负整数（`0` 不设） |

序列化稀疏：全默认省略 `sandbox`，否则只输出非默认字段（camelCase）；运行期对应 `SandboxPolicy`；脚手架写出 `{"mode":"inprocess","timeoutMs":5000,"maxConcurrency":4}`。

**问题码速查**：`001` 通用失败/未知子命令/上传校验失败；`101` 清单缺失/坏 JSON/归档缺清单；`102` 类型/必填/未知字段；
`103` 身份/版本区间/权限名/模块声明非法；`104` 模块声明非法；`105` 相对路径非法；`106` contracts 非法；
`201`/`202`/`208` package id / 模块 id / `backend.apps` 重复；`203`/`204`/`205` package/模块/契约依赖问题；
`206`/`207` 版本区间不满足/依赖成环；`301` CLI 或运行时目标不存在；`401`/`402`/`403` 归档损坏/校验和或 sbom 不一致/签名或密钥失败；
`404`/`405`/`406` 输出已存在/distro 依赖缺失/锁文件非法；`407`/`408` 缺少 `--confirm`/备份或读取失败；
`409` 操作失败/目标冲突/状态文件或替换失败；`410` 插件越权。

## 十、CLI、HTTP 管理端点与环境变量（见独立文档）

已拆分为 [plugin-api-reference-cli.md](plugin-api-reference-cli.md)：`xadmin dev` / `xadmin runtime ...` / `xadmin package create --template`
参数与退出码、`/api/xadmin/plugins` 8 个 HTTP 端点（权限码挂 `SystemCodeGen`、上传 20 MB / `XADMIN_PLUGIN_UPLOAD_MAX_BYTES`、
错误码映射 `XADM-PKG-301`→404 / `409`→409 / 其余→400）、环境变量（`XADMIN_PLUGIN_RUNTIME_DIR`、`XADMIN_PLUGIN_RUNTIME_WATCH`
默认开启且 `0/false/no/off` 关闭、pytest 与管理命令跳过）与 watcher 浸泡脚本（含 60 秒实测与局限）。

## 十一、前端 `@xadmin/sdk` API（见独立文档）

已拆分为 [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)：门面全量导出、runtime 扩展清单 / 加载 / `reloadRuntimeExtension` /
`unloadRuntimeExtension` / `resetRuntimeExtensions` / 只读查询、错误码 `XADM-EXT-001~009`（`009` 代次取消 `cancelled: true`）、
runtime 词条内部 API（`replaceRuntimeExtensionLocales` / `unregisterRuntimeExtensionLocales` 等，位于 `xadmin-client/src/plugins/i18n.ts`）、
动态扩展点（`defineExtensionPoint` / `registerExtensionPoint` / `unregisterExtensionPoint` / `getExtensionPointContributions` / `invokeExtensionPoint`）
与宿主接入（`VITE_RUNTIME_EXTENSIONS=1`）。

## 十二、参考

- 架构与流程：[plugin-framework.md](../architecture/plugin-framework.md)、[ADR-109](../adr/ADR-109-plugin-runtime-framework.md)
- 开发机制：[plugin-development.md](plugin-development.md)；三步上手：[plugin-quickstart.md](plugin-quickstart.md)；示例：[`examples/plugin-templates/`](../../examples/plugin-templates/README.md)
- 源码：`packages/xadmin-common/common/plugin_sdk.py`、`packages/xadmin-common/common/core/plugin/`、`packages/xadmin-common/xadmin/sdk/__init__.py`、
  `packages/xadmin-devtools/devtools/services/plugin_runtime_host.py`、`packages/xadmin-devtools/devtools/views/plugin_runtime.py`、
  `xadmin-client/src/sdk/plugin/`、`scripts/plugin_runtime_watch_soak.py`
