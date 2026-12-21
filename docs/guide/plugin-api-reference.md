# 插件运行时 API 参考（后端 SDK / 清单）

> 插件运行时框架的**后端稳定面、清单字段、问题码**参考，以代码为准。
> 架构见 [plugin-framework.md](../architecture/plugin-framework.md)；上手见 [plugin-quickstart.md](plugin-quickstart.md)；
> 开发机制见 [plugin-development.md](plugin-development.md)；决策见 [ADR-109](../adr/ADR-109-plugin-runtime-framework.md)。
>
> 本文已拆分为五篇（单篇均明显低于 40 KB 门禁上限）：
> **本文** = 后端 SDK 核心 + 扩展点与标准点 + 清单字段 + 问题码（选型先看 [extension-primitives.md](../architecture/extension-primitives.md)）；
> [DI / 沙箱 / 权限 / 依赖求解 API](plugin-api-reference-sandbox.md) = `ServiceContainer` / `ServiceScope`、`SandboxPolicy` / 熔断降级 / 子进程协议、14 个权限常量与信任模型、`requires` 依赖求解；
> [生命周期与上下文 API](plugin-api-reference-lifecycle.md) = 入口隔离导入、`PluginContext`、`subprocess` 持久 worker、生命周期管理器、全文件快照与 runtime 插件 JSON 存储 / 声明式种子；
> [CLI 与 HTTP 管理端点参考](plugin-api-reference-cli.md) = `xadmin dev` / `xadmin runtime` / `xadmin package create` / `settings`、`/api/xadmin/plugins`、环境变量与浸泡脚本；
> [前端 SDK API 参考](plugin-api-reference-frontend.md) = `@xadmin-io/sdk` runtime 扩展 / 取消语义 / 动态扩展点 / runtime 词条 / 自包含类型声明与发布包校验。

## 一、导入面

| 导入面 | 位置 | 说明 |
| --- | --- | --- |
| `xadmin.sdk` | `packages/xadmin-common/xadmin/sdk/__init__.py` | 推荐门面；按需解析，首次访问才导入提供方；与 `common.plugin_sdk` 同名对象为同一引用（`is` 成立） |
| `common.plugin_sdk` | `packages/xadmin-common/common/plugin_sdk.py` | 稳定导出落点；稳定面版本化，`PLUGIN_SDK_VERSION = "2"`（6.0.0 移除旧单提供方能力注册 API，统一改用扩展点） |
| `@xadmin-io/sdk`（前端） | `xadmin-client/src/sdk/plugin/index.ts` | 前端门面；兼容别名 `@/sdk/plugin`（同一模块实例）；见 [前端 SDK API 参考](plugin-api-reference-frontend.md) |

惰性导出（首次访问时解析业务域符号）：`require_human`、`publish_task`、`get_biz_syncer`。未收录名字访问抛 `AttributeError`。

**基础二开导出（非运行时框架，`common.plugin_sdk` / `xadmin.sdk` 稳定面同源）**：

| 分组 | 导出名 |
| --- | --- |
| 模型 / 视图基座 | `BaseModelSet`、`SearchColumnsAction`、`SearchFieldsAction`、`BaseModelSerializer`、`BaseFilterSet`、`DbAuditModel`、`DynamicPageNumber` |
| 领域事件 | `DomainEvent`、`EventHandlerRegistration`、`emit_event`、`register_event_handler`、`unregister_event_handler`、`list_event_handlers`（`DomainEvent` 含 `event_id` / `occurred_at`；出箱内核 `register_event_outbox` / `dispatch_event` / `EventDispatchReport` 在 `common.core.events`，未入 SDK，详见 [生命周期与上下文 API §二](plugin-api-reference-lifecycle.md)） |
| 契约 / 清单 / 模块 | `register_contract`、`unregister_contract`、`resolve_contracts`、`ContractEntry`、`ContractProvider`、`ContractProviderRecord`、`ContractRuntimeError`、`ContractRuntimeRegistry`、`ContractRequirement`、`ContractResolution`、`PackageManifest`、`SandboxDeclaration`、`MANIFEST_SCHEMA_VERSION`、`load_package_manifest`、`validate_package_manifest`、`is_valid_permission_name`、`ModuleSpec`、`CORE`、`STANDARD`、`OPTIONAL`、`ApprovalRequired` |
| 宿主服务 DI | `HOST_EVENT_PUBLISHER_TOKEN`、`HOST_SETTINGS_READER_TOKEN`、`HOST_REQUEST_SERVICE_TOKEN`、`HOST_SERVICE_TOKENS`、`HostEventPublisher`、`HostSettingsReader`、`HostRequestService` |
| 任务 / 权限 / 日志 | `register_as_period_task`、`shared_permissions`、`get_logger` |
| runtime 插件 JSON 存储 | `PluginStorage`、`StorageBackend`、`InMemoryStorageBackend`、`StorageContextMixin`、`get_storage_backend`、`register_storage_backend` |
| 惰性业务域符号 | `require_human`（人机校验）、`publish_task`（通知扇出任务）、`get_biz_syncer`（审批终态回写解析） |

二开测试辅助 `xadmin.testing`（零数据库依赖）：`assert_package_manifest`、`build_test_registry`、`assert_package_registry`，以及进程级 `reset_*` 测试夹具（正式位置；`xadmin.sdk` 保留同名弃用兼容导出，调用发 `DeprecationWarning`）；用法见
[plugin-development.md](plugin-development.md) 二点七。

## 二、依赖注入（`common.core.plugin.container`，摘要）

> 完整类表、`ServiceContainer` / `ServiceScope` 方法签名与自动注入 / 并发语义见
> [DI / 沙箱 / 权限 / 依赖求解 API](plugin-api-reference-sandbox.md) §四。

`ServiceLifetime`（`singleton` / `transient` / `scoped`）、`ServiceDescriptor`、`ServiceError` 家族、`ServiceContainer`（`register` / `register_instance` / `register_singleton` / `register_transient` / `register_scoped` / `has` / `resolve` / `try_resolve` / `resolve_all` / `create_scope` / `override` / `clear` / `reset`）、`ServiceScope`；默认容器 `get_container()` / `reset_container()`。全局 `RLock` 只保护注册表 / 缓存、不包裹工厂调用（按 token 构造锁串行）；无作用域 `resolve()` 的 `SCOPED` 退化为 transient。`PluginRuntimeManager` 默认登记首批宿主服务（`HOST_EVENT_PUBLISHER_TOKEN` / `HOST_SETTINGS_READER_TOKEN` / `HOST_REQUEST_SERVICE_TOKEN`，`plugin_accessible=True` + `required_permission` 校验）；`PluginContext.resolve_service` 宿主回退失败报错列出可用 token；PEP 563 模块限制与写法见 [DI / 沙箱 / 权限 / 依赖求解 API](plugin-api-reference-sandbox.md) §四。服务异常稳定码 `417`/`418`/`419`/`420`。

## 三、扩展点（`common.core.plugin.extension_points` / `standard_points`）

| 名称 | 字段 / 说明 |
| --- | --- |
| `ExtensionPointError(ValueError)` | `ExtensionPointError(message, code=None, *, reason=None)`；属性 `code`（稳定问题码）、`reason` |
| `ExtensionPointSpec` | frozen：`point_id`、`version="1"`、`category=""`、`description=""`、`error_policy="isolate"`、`metadata={}`、`stability="experimental"`（取 `stable` / `experimental` / `internal`，非法 `invalid_stability`） |
| `ExtensionContribution` | frozen：`point_id`、`contribution_id`、`provider`、`version="1"`、`priority=0`、`package=""`、`metadata={}` |
| `ExtensionFailure` | frozen：`contribution_id`、`error_type`、`message` |
| `ExtensionCallReport` | frozen：`point_id`、`results`、`failures`、`degraded: bool`、`skipped: int` |

格式：`point_id` 匹配 `^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$`；`contribution_id` 匹配 `^[a-z0-9][a-z0-9_.:-]*$`；`version` 匹配 `^\d+(?:\.\d+)*$`；`error_policy` 取 `isolate` / `collect` / `fail`。
`ExtensionPointError.code`：治理错误稳定码 `XADM-PKG-411`（`reason="host_point_protected"`）、`XADM-PKG-412`（`reason="reserved_metadata"`）、`XADM-PKG-413`（`reason="unknown_point"`）、`XADM-PKG-414`（`reason="alias_cycle"`）；其余 `reason` 字符串保留（如 `invalid_point_id`、`invalid_version`、`point_exists`、`alias_conflict`、`adapter_exists`、`version_incompatible`、`duplicate_contribution`、`provider_failed`、`standard_point`、`point_has_contributions`）；消息统一中文主口径。

### `ExtensionPointRegistry`

| 方法 | 签名 / 行为 |
| --- | --- |
| `define` | `define(point_id, *, version="1", category="", description="", error_policy="isolate", metadata=None, replace=False, stability="experimental") -> ExtensionPointSpec`；重复未 `replace` 抛 `point_exists`；重定义按新版本重新绑定既有贡献 |
| `define_alias` | `define_alias(alias_id, point_id) -> str`（返回规范点 id）；别名不可为已定义点、不可重复 |
| `resolve_point_id` | `resolve_point_id(point_id) -> str` |
| `register_adapter` | `register_adapter(point_id, from_major: int, adapter)`；`adapter(provider, *args, **kwargs)`；重复抛 `adapter_exists` |
| `register` | `register(point_id, contribution_id, provider, *, version="1", priority=0, package="", metadata=None, replace=False) -> ExtensionContribution`；主版本不一致须有适配器否则 `version_incompatible`；重复未 `replace` 抛 `duplicate_contribution` |
| `register_many` | `register_many(point_id, contributions)`；条目可为 `ExtensionContribution`、含 `contribution_id` + `provider`（可选 `version/priority/package/metadata/replace`）的映射、或 `(id, provider)` 二元组 |
| `unregister` / `unregister_package` | `unregister(point_id, contribution_id) -> bool`；`unregister_package(package_id) -> int`（按贡献 `package` 批量移除） |
| `get` | `get(point_id, contribution_id=None) -> ExtensionPointSpec \| ExtensionContribution \| None` |
| `list_points` / `list_aliases` / `list_contributions` | 点按 id 升序；贡献按 `priority` 降序、同级登记序 |
| `describe` | `describe(point_id=None) -> dict`；全量含 `points` / `aliases`，单点含 `point_id/version/category/description/error_policy/stability/metadata/aliases/adapters/contributions` |
| `call` | `call(point_id, *args, context=None, fail_fast=False, executor=None, **kwargs) -> ExtensionCallReport`；默认异常隔离并继续；`fail_fast=True` 或 `error_policy="fail"` 时首个异常即停，剩余贡献计入 `skipped`；`executor(provider, *args, **kwargs)` 可注入沙箱执行器；`context` 仅在提供方声明 `context` 或 `**kwargs` 时透传 |
| `call_or_raise` | `call_or_raise(point_id, *args, context=None, **kwargs) -> ExtensionCallReport`；首个失败抛 `ExtensionPointError(code="provider_failed")` |
| `call_first` | `call_first(point_id, *args, default=None, context=None, executor=None, **kwargs) -> Any`；首个非 `None` 结果，异常跳过；`context` / `executor` 与 `call` 同口径（复用 `_invoke`） |
| `chain` | `chain(point_id, initial, *args, context=None, executor=None, **kwargs) -> tuple[value, ExtensionCallReport]`；值依次经各贡献转换，出错保留上一值并继续；`context` / `executor` 同 `call` |
| `clear_all` / `reset_to_builtins` / `reset` / `reset_point` | `clear_all()` 全清；`reset()` 清空自定义内容并重新登记标准点；`reset_point(point_id)` 移除该点贡献 / 别名 / 适配器并恢复标准点（自定义点保留点声明、仅清贡献与别名 / 适配器） |
| `remove_point` | `remove_point(point_id, *, remove_contributions=False, allow_standard=False) -> bool`；移除点声明并清理指向它的别名与适配器；点不存在幂等返回 `False`，非法 `point_id` 抛 `ExtensionPointError`；标准点默认拒绝（`standard_point`），仍有贡献且未传 `remove_contributions=True` 时拒绝（`point_has_contributions`）；在途 `call` 使用快照不受影响 |

`remove_point` 的典型调用方是 `PluginContext.define_extension_point` 的自动清理：本插件**新建**的点撤销时调 `remove_point(point_id, remove_contributions=True, allow_standard=True)`；**既有**点覆盖则恢复原定义（`define(..., replace=True)`）；标准点由 `reset_point` / `reset_to_builtins` 恢复契约声明。

**进程级默认注册表**：`get_extension_registry()`、`reset_extension_points()`。

```python
from xadmin.sdk import get_extension_registry

registry = get_extension_registry()
registry.register_adapter("core.search.provider", 0, lambda provider, *a, **kw: provider(*a, **kw))
report = registry.call("core.search.provider", "订单", context={"user": user})
print(report.results, report.failures, report.degraded, report.skipped)
```

### 标准扩展点目录（9 个）

| 常量 | 点 ID | 成熟度 | 类别 / `error_policy` | 契约（`metadata.contract`） | 宿主托管贡献 / 插件贡献说明 |
| --- | --- | --- | --- | --- | --- |
| `LIFECYCLE_HOOK_POINT` | `core.lifecycle.hook` | `stable` | lifecycle / isolate | `provider(hook, context=None)`；`metadata.hooks=["install","enable","disable","uninstall","upgrade"]`；`metadata.consumers=["common.core.plugin.lifecycle_events"]` | 生命周期钩子（运行时以载荷字典作为首参广播） |
| `AUTH_POLICY_POINT` | `core.auth.policy` | `stable` | security / collect | `provider(subject, action, resource, context=None) -> bool \| None`；context `{"request", "view"}`；consumers `common.core.permission.IsAuthenticated`；无贡献零额外行为；异常 / 超时 / 熔断 / 并发满与显式拒绝均 fail-closed | 任一贡献返回 `False` / `"deny"`（大小写不敏感）即 `PermissionDenied`（超管同样生效）；`True` / `"allow"` / `None` / `"abstain"` 放行（`decision_values=["allow","deny","abstain"]`） |
| `SEARCH_PROVIDER_POINT` | `core.search.provider` | `stable` | search / isolate | `provider(query, context=None) -> iterable[group]`；group `{key,label,route,items,search_field?,total?}`，item `{pk,text,meta}`；context `user/scope/permission_data/request`；consumers `system.search.run_global_search`；权限门 / 脱敏由 provider 负责 | 全局搜索分组（合并到内置分组之后） |
| `EXPORT_FORMATTER_POINT` | `core.data.export_formatter` | `stable` | data / isolate | `provider(dataset, options=None, context=None) -> bytes \| file \| iterable[bytes]`；`dataset` 含 `queryset/rows/fields/titles/model/request`；context `format/request/user`；consumers `streaming.render_custom_export_response`、`task.services._export` | 仅 `type` 非 `xlsx/csv` 时匹配（`metadata.format` 优先、缺省 `contribution_id`，格式名 `^[a-z0-9][a-z0-9_-]{0,31}$`，priority 降序取首个）；返回 bytes / 文件（`read`→`FileResponse`）/ 字节迭代器（`StreamingHttpResponse`）；`metadata.mime` 缺省 `application/octet-stream`、`suffix` 缺省格式名；provider 异常返回 HTTP 400 JSON（`code=1001`）；xlsx/csv 链路不变 |
| `NOTIFICATION_CHANNEL_POINT` | `core.notification.channel` | `stable` | notification / isolate | `provider(notice, context=None)`；`notice={users, message_type, msg:{subject,message}, code}`；context `{code, message_type, contribution_id}`；consumers `notifications.backends.specs` / `resolve_backend` / `Message.get_backend_msg_mapper` / `send_msg` | 宿主托管：内置 `xadmin.host.notifications.channel.builtin.<code>` + 运行期 `xadmin.host.notifications.channel.runtime.<code>`（metadata `origin`/`code`/`module`/`renderer`/`html`/`account_field`/`enable_setting`/`user_selectable`/`label`）；插件贡献 metadata `code`（必填 `^[a-z][a-z0-9_]*$`）、`label`、`renderer`、`html`、`account_field`、`enable_setting`、`user_selectable`；`all_channel_specs()` 实时合并（宿主托管优先，插件冲突告警跳过）；`PluginBackend(str)` 动态解析；运行期 `register_channel` / `register_channel_provider` 写入宿主运行期贡献（解析：插件贡献 → 运行期宿主 provider → 告警跳过）；报表渠道经 `report_notify_channel_codes()` 动态叠加；`register_backend_msg` 接受内置枚举与合法渠道 code |
| `AI_ACTION_POINT` | `core.ai.action` | `stable` | ai / isolate | `provider(params, context=None) -> dict(ok, detail?, data?)`；context `{user, key, contribution_id}`；consumers `ai.services.actions.ai_registry.action_specs` | 宿主托管：声明 `xadmin.host.ai.action.declaration.<key>`（metadata `origin`/`key`/`app`）+ 运行期 `xadmin.host.ai.action.runtime.<key>`，provider 为可调用 ActionSpec / ApiActionSpec；插件贡献 metadata `key`、`label`、`description`、`params`（默认校验 `required`/`const`）、`modules`、`required_visits`、`requires_approval`、`available`、`catalog`、`validate`；`action_specs()` 实时叠加贡献；与声明 / 运行期 key 冲突 fail-fast；provider 异常隔离；非映射 / 无 `ok` 不静默成功；`reset_action_specs_cache` 清运行期贡献与缓存 |
| `APPROVAL_BIZ_RENDERER_POINT` | `core.approval.biz_renderer` | `stable` | approval / isolate | `provider(instance, context=None) -> dict`；按 `metadata["biz_type"]` 过滤（priority 降序）；context `{"biz_type": biz_type}`；consumers `approval.services.approval_flow.biz.biz_summary`；标准扩展点为唯一权威源（内置 / `register_biz_renderer` 运行期登记均以宿主托管贡献落点） | 宿主托管：`xadmin.host.approval.biz_renderer.builtin.<biz_type>` + `...runtime.<biz_type>`（metadata `biz_type`/`origin`）；普通插件贡献仅在宿主未登记同名渲染器时作为回退（priority 降序、异常隔离、非 dict 跳过） |
| `MENU_PROVIDER_POINT` | `core.menu.provider` | `stable` | menu / isolate | `provider(user, context=None) -> iterable[node]`；node 白名单字段 `name/pk/path/component/meta/parent/children/count/rank/redirect`，`meta` 为 mapping（≤16 KB），深度 ≤8；context `user`；consumers `UserRoutesAPIView`；可见性由 provider 负责 | 动态菜单节点（合并为根节点并计入路由指纹）；非法节点过滤并告警，敏感点需宿主 opt-in |
| `HTTP_INTERCEPTOR_POINT` | `core.http.interceptor` | `stable` | http / isolate | `provider(request, context=None)`；context `{"phase": "request"\|"response", "response": None\|HttpResponse}`；consumers `server.middleware.RuntimePluginHttpInterceptorMiddleware` | request 阶段首个 `HttpResponse` 短路；response 阶段原地修改或返回新 `HttpResponse`；贡献异常隔离；sync / async 双模；无贡献零开销旁路 |

成熟度：9 个标准点**全部 `stable`**（宿主消费点均已接线并带守护测试）；自定义扩展点默认 `experimental`（`ExtensionPointSpec.stability` 取 `stable` / `experimental` / `internal`，非法 `invalid_stability`）。`STANDARD_EXTENSION_POINTS`（点 id → `ExtensionPointSpec`）；`STABLE_EXTENSION_POINTS`（已接线的 `stable` 点 id 集合，现为全部 9 个）；`register_standard_points(registry=None)`；`restore_standard_point(registry, point_id) -> bool`；`describe_standard_points() -> dict`（JSON 友好摘要，含 `stability`）。
**敏感点 host opt-in 与宿主保留**：`core.auth.policy` / `core.http.interceptor` / `core.menu.provider` 声明 `metadata.security.host_opt_in=True`；第三方经 `PluginContext.register_extension` / `xadmin_host.register_extension` 注册须宿主开启 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS`（环境变量或 settings，逗号 / 空白或 list / tuple / set），否则 `PluginPermissionError`（`XADM-PKG-410`）且无副作用；`builtin` 与 `dev_mode=True` 免开关，宿主直接 `ExtensionHub.register` 不受限。插件 `define_extension_point` 不可定义 / 覆盖标准点或含 `execution` / `security` / `host_owned` 元数据的宿主保留点（`XADM-PKG-411` `reason="host_point_protected"` / `XADM-PKG-412` `reason="reserved_metadata"`），撤销按快照恢复 `stability` 与 `metadata`。

### `ExtensionHub`（统一扩展门面，`common.core.plugin.hub`）

`ExtensionHub(registry=None, sandbox_manager=<未传>)`：绑定默认注册表，统一调用 / 注册与 `describe`；默认懒取 `get_sandbox_manager()` 作统一执行器（显式 `sandbox_manager=None` 关闭），按 `metadata["execution"]`（snake_case：`timeout_ms` 等）构造 `SandboxPolicy`（缺省 `timeout_ms=5000`），执行键 `extension.<point_id>.<contribution_id>`（贡献级熔断），provider 失败转 `RuntimeError`；`register(replace=True)` / `unregister` / 插件 `remove` 清理执行状态。`XADMIN_DISABLED_EXTENSION_POINTS`（环境变量或 settings，逗号 / 空白分隔）应急旁路：禁用时 `call` 返回空报告、`call_first` 返回 `default`、`chain` 返回 `(initial, 空报告)`、`call_contribution` 返回 `None`；`disabled_extension_points()` 查询当前集合。

| 方法 | 行为 |
| --- | --- |
| `call` / `call_first` / `chain` | 与注册表同名方法同签名，统一透传 `context` / `executor`（默认执行器取 `sandbox_manager`） |
| `call_contribution` | `call_contribution(point_id, contribution_id, *args, context=None, executor=None, **kwargs)`；按贡献定向调用，未登记返回 `None`，异常不吞由调用方隔离（`context` / `executor` 与 `call` 同口径） |
| `register` / `unregister` | 转调注册表登记 / 移除贡献 |
| `describe` | 转调注册表描述（不传 `point_id` 返回全部点摘要） |
| `get_extension_hub()` | 线程安全进程级单例（懒创建，导入期不加载业务模型）；`ExtensionHub` 与 `STABLE_EXTENSION_POINTS` 经 SDK 导出 |

## 四、沙箱（`common.core.plugin.sandbox`，摘要）

> 完整类表、降级语义、一次性子进程协议与源码加载细节见 [DI / 沙箱 / 权限 / 依赖求解 API](plugin-api-reference-sandbox.md) §一。

- **策略与结果**：`SandboxPolicy`（`mode` / `timeout_ms=5000` / `max_concurrency=4` / `circuit_breaker_threshold=5` / `reset_ms=30000` / `memory_mb=0` / `cpu_seconds=0`；`from_mapping` 兼容 camelCase/snake_case 且拒未知键）；`SandboxResult`（`ok` / `value` / `error` / `error_type` / `timed_out` / `degraded` / `circuit_open` / `elapsed_ms` / `runner`）。
- **执行器**：`InProcessSandbox`（有界 daemon 线程池，硬上限 64，超时归还名额、线程不可强杀）、`SubprocessSandbox`（一次性子进程 JSON 协议，POSIX 进程组 `SIGKILL`，可选 `RLIMIT_AS` / `RLIMIT_CPU`）、`SandboxManager`（按 `plugin_id` 隔离熔断 / 统计；`discard` 清理；单例 `get_sandbox_manager()` / `reset_sandbox_manager()`）；`CircuitBreaker` 按 key 分键（`closed` / `open` / `half_open`），状态有界（`MAX_TRACKED_KEYS=1024`）。
- **降级语义**：异常 `ok=False`；超时 `timed_out=True`；熔断 `degraded=True, circuit_open=True`；并发满 `degraded=True`；给 `fallback` 则 `ok=True, value=fallback, degraded=True`；任意 `BaseException` 归一化为失败结果。
- **子进程协议**：`sandbox_worker.py` 支持 `target="module:function"`（含 `Class.method`）、`payload` 或 `args`/`kwargs`、源码加载（`module_file` / `module_source` / `module_root` / `adapt_arity`）与 `extra_env`；与持久 worker 共用最小环境白名单（不继承宿主机密 / `PYTHONPATH`，`PYTHONPATH` 仅来自宿主 `sys.path`）、`_HostImportBlocker` 与 wrapper/bwrap；生命周期 `subprocess` 用持久 worker（见 [生命周期与上下文 API](plugin-api-reference-lifecycle.md) §三）。

## 五、权限管控（`common.core.plugin.permissions`，摘要）

> 完整常量、`PermissionPolicy` / 信任模型表与 `core.auth.policy` 接入细节见 [DI / 沙箱 / 权限 / 依赖求解 API](plugin-api-reference-sandbox.md) §二。

- **权限常量**（14 项，小写点分两段）：`lifecycle.manage`、`extension.register`、`event.subscribe`、`event.publish`、`service.register`、`route.register`、`settings.read`、`settings.write`、`data.read`、`data.write`、`network.outbound`、`filesystem.read`、`filesystem.write`、`sandbox.spawn`；另有 `WILDCARD="*"`、`KNOWN_PERMISSIONS`、`TRUST_LEVELS={"builtin","verified","unverified"}`。
- **风险分级**：`PERMISSION_RISKS`（未知默认 `medium`）、`HIGH_RISK_PERMISSIONS`、`is_high_risk_permission(name)`；high = `lifecycle.manage` / `extension.register` / `route.register` / `settings.write` / `network.outbound` / `filesystem.write` / `sandbox.spawn`；medium = `event.subscribe` / `event.publish` / `data.write` / `filesystem.read`；low = `settings.read` / `data.read` / `service.register`。
- **校验**：`PluginSecurityContext`（frozen：`package_id` / `permissions` / `trust_level` / `mode` / `metadata`）、`security_scope`、`require_permission` / `permission_guard`（不足抛 `PluginPermissionError`，`code="XADM-PKG-410"`，并通知审计回调）；`current_security_context()` 宿主返回 `None`。
- **授权账本与严格模式**：`PermissionPolicy(..., grant_resolver=None, enforce_grants=None, enforce_trust=False)`；`grant_resolver(package_id) -> frozenset[str] | None` 缺省取 `set_default_grant_resolver`；`enforce_grants=None` 时集合与清单声明求交集、`None`（未托管）保持 legacy，`True` 未托管按空授权 fail-closed，`False` 保持 legacy；`resolve()` 元数据含 `granted_permissions` / `enforced_grants`。`execution_denial(manifest)` 在 `enforce_trust=True`：第三方 `subprocess` 须实测隔离 `bwrap`/`wrapper`，`inprocess` 须逐包 `package inprocess-opt-in`，`builtin` 放行；不满足返回拒绝原因（`load` 抛 `PluginLoadError(stage="validate")`）。严格开关由 `runtime_strict_security_enabled()` 决定（`XADMIN_PLUGIN_STRICT_SECURITY` 优先；pytest / `DEBUG` / `DEBUG_DEV` 关闭）；托管包 = `PackageInstallation` 有记录。
- **信任模型**：清单自声明 `kind="official"` 不参与授权（仅 `claimed_kind` 留痕）；`TrustResolver` / `default_trust_resolver` 判 `builtin` 才授予 `*`：显式 `official_ids` / `XADMIN_OFFICIAL_PACKAGES` 命中即 `builtin`，默认扫描 id 须位于官方目录（`path_bound_ids`），第三方清单不算官方；`verified` / `unverified` 仅清单 `permissions` + 宿主 `trusted_permissions`；`dev_mode` 不自动提权。

## 六、依赖求解（`common.core.plugin.dependencies`，摘要）

> 完整表与问题码见 [DI / 沙箱 / 权限 / 依赖求解 API](plugin-api-reference-sandbox.md) §三。

`DependencyProblem`、`DependencyResolution`（`order` / `problems` / `missing` / `cycles` / `ok`）、`resolve_plugin_order` / `load_order` / `PluginDependencyResolver`；`requires` 形如 `<package-id>[<PEP 440 约束>]`，Kahn + 最小堆拓扑排序（无冲突按 package id 升序），环上节点剥离记 `cycles`。问题码：`201` package id 重复、`208` `backend.apps` 跨包重复、`203` `requires` 非法 / 缺失 / 约束不满足、`103` 版本约束非法、`206` host / sdk 兼容区间不满足、`213` package 依赖成环（注册表与运行时求解同码；`207` 仅模块依赖环）、`101` 清单加载失败。

## 七、插件入口、上下文与子进程持久 worker（摘要）

> 完整入口、隔离导入、`PluginContext`、持久 worker、生命周期管理器与全文件快照细节见 [生命周期与上下文 API 参考](plugin-api-reference-lifecycle.md)。

- **入口与导出**：查找序 `显式 module` → `<root>/plugin.py` → `<root>/<package-id>/plugin.py` → `<root>/<backend.apps[0]>/plugin.py`（均无则声明式插件）；`inprocess` 可选导出 `register(ctx)` / `on_load(ctx)` / `on_enable(ctx)` / `on_disable(ctx)` / `on_unload(ctx)` / `on_activate(ctx)` / `on_deactivate(ctx)` / `handle_hook(event, payload)`，均经权限作用域 + 沙箱执行；`activate` / `deactivate` 为托管宿主旁路回调（仅已启用且声明回调的插件，失败隔离不改状态）。
- **隔离导入**：入口以 `_xadmin_runtime_plugin_<safe_id>_<generation>` 作为独立 package 由 `PluginImportContext` 私有命名空间 `compile + exec` 加载；**不改全局 `sys.path` / `sys.meta_path`**、不写 `.pyc`、不共享同名顶层模块缓存；`importlib.import_module(...)` 仍走宿主标准导入；卸载 / 重载按前缀清理私有模块。
- **`sandbox.mode="subprocess"` 持久 worker**：源码永不导入宿主（仅 AST 预检）；只支持 `on_load` / `on_enable` / `on_disable` / `on_unload` / `on_activate` / `on_deactivate` / `handle_hook`，**不调用 `register(ctx)`**、无 `PluginContext`；`on_load` / `on_enable` 可返回 `extensions` / `events` 声明式 Host 代理（宿主校验权限后注册，调用经 `invoke` 受 `timeoutMs` 约束；`on_disable` / `unload` 逆序撤销）。worker 内 `import xadmin_host` 经 `host_call` 调 `emit_event` / `register_extension` / `register_menu` / `register_route` / `get_config` / `get_setting` / `storage_get` / `storage_set` / `storage_delete` / `storage_list` / `translate`（权限校验、`cleanup()` 撤销；`register_route` 强制保留前缀；路由 payload 含 `user` / `granted_permission` 与白名单请求头）。worker 跨回调保留模块状态、RPC 超时 POSIX 进程组 `SIGKILL`、失败转错误并清理 / 回滚、失效单飞重拉；上下文只读 JSON，返回值须 JSON 可序列化。`PluginStatus.worker` = `{mode:"persistent", active, alive, pid, generation, restarts, exit_code, callbacks}`；环境白名单 `PATH/LANG/LC_ALL/LC_CTYPE/TZ/TMPDIR` + 三个 `PYTHON*`（不继承宿主机密 / `PYTHONPATH`）；`memoryMb` / `cpuSeconds` **0 不设限**（仅 `memoryMb > 0` 施加 `RLIMIT_AS`，**不施加累计 `RLIMIT_CPU`**）；`auto` 有 bwrap 启用最小只读隔离 + 断网，否则告警回退；严格模式无生效隔离 doctor fail 且拒绝第三方 subprocess；`XADMIN_PLUGIN_WORKER_WRAPPER` 优先。详见 [生命周期与上下文 API](plugin-api-reference-lifecycle.md) §三/§四。

**`PluginContext`**：方法（`provide_service`、`resolve_service`、`provide_contract`、`require_contract`、`register_extension`、`define_extension_point`、`on_event`、`emit_event`、`register_lifecycle_hook`、`register_route`、`register_menu`、`register_menu_provider`、`translate`、`execute`、`execute_remote`、`cleanup`）与载荷见 [生命周期与上下文 API §二](plugin-api-reference-lifecycle.md)。`provide_contract` / `require_contract` 打通包间清单声明与运行期绑定（启用前 `ensure_manifest_requires_available` 复核 `contracts.requires`，fail-closed `XADM-PKG-205`；提供方禁用即失效、重新启用恢复）。**`context.storage`（`StorageContextMixin`）**：`get` / `list` / `set` / `delete` / `clear` / `seed`、`clear_package` / `count_package`（读 `data.read` / 写 `data.write`，`cleanup()` 与卸载不清数据；清单 `runtime.seeds` 在加载 / 启用 / 热更新前幂等灌入；CLI `xadmin runtime clear-storage`）；详见 [生命周期与上下文 API §六](plugin-api-reference-lifecycle.md)。

**HTTP 拦截器（`server/middleware.py::RuntimePluginHttpInterceptorMiddleware`）**：挂 `AuthenticationMiddleware` 后、`RuntimePluginRouteMiddleware` 前；无贡献零开销；request 阶段 `call(HTTP_INTERCEPTOR_POINT, request, context={"phase":"request","response":None})`，首个 `HttpResponse` 短路；response 阶段 `context={"phase":"response","response":response}`，可原地改或返回新 `HttpResponse` 替换；异常隔离；sync / async 双模。

**runtime 路由注册表（`common.core.plugin.routes`）**：进程级单例 `get_runtime_route_registry()` / `reset_runtime_routes()`；`RuntimeRouteRegistry.register(pattern, handler, *, methods=None, package_id="", name="", metadata=None, replace=False, enforce_prefix=False)`；`PluginContext.register_route` / `xadmin_host.register_route` 强制 `^/api/xadmin-ext/<package_id>/`（否则 `RuntimeRouteError`）并附 `metadata["requires_auth"]=True`；`match` / `unregister` / `unregister_route` / `discard` / `list_routes` / `describe` / `has_routes` / `clear`，`ROUTE_REGISTER` 经 SDK 导出。`RuntimePluginRouteMiddleware` 在 `ApiLoggingMiddleware` 后、`EndMiddleware` 前；命中先 DRF 认证（未认证 401 JSON），再 `enforce_auth_policy`（fail-closed）与 `permission`；`XADMIN_RUNTIME_ROUTE_AUTH=0` 仅 `DEBUG` / `XADMIN_DEV_MODE` 生效；响应须 `HttpResponse`。完整签名与边界见 [生命周期与上下文 API §二](plugin-api-reference-lifecycle.md)。

**后端包级 i18n（`common.core.package.i18n`）**：包根 `locales/<lang>.json`；`available_languages(root)`、`load_package_locales(root)`、`PackageTranslator(root, default_language="en")`、`translate_package_message(root, key, default=None, language=None)`；缺失回退 `default` / `key`；导入期不读 Django settings；仅 JSON，与宿主 gettext 独立；详 [生命周期与上下文 API §二](plugin-api-reference-lifecycle.md)。

## 八、生命周期管理器与快照（摘要）

> 完整类表、方法行为、`PluginStatus.callbacks` 口径与快照规则见
> [生命周期与上下文 API §四 / §五](plugin-api-reference-lifecycle.md)。

- **状态模型**：`PluginState` 取 `discovered` / `loaded` / `enabled` / `disabled` / `failed`；`PLUGIN_STATE_TRANSITIONS` 与 `ensure_transition`（非法迁移抛 `InvalidPluginTransitionError`）。
- **`PluginStatus`**：`package_id`、`version`、`state`、`path`、`module_name`、`module_path`、`loaded_at`、`last_error`、`restart_count`、`mode`、`permissions`、`sandbox`、`metadata`、`callbacks`、`worker: dict`（默认 `{}`）；`to_dict()` 输出 JSON 友好字典；`subprocess` 模式 `worker` 为 `{mode:"persistent", active, alive, pid, generation, restarts, exit_code, callbacks}`，`disable` / `unload` 后保留关闭态快照（`alive=false`）。
- **`PluginRuntimeManager`**：`register` / `load` / `enable` / `disable` / `unload` / `remove`（`unregister` 别名）/ `reload` / `update` / `activate` / `deactivate` / 查询 / `health` / `resolve_order` / `register_lifecycle_audit_hook` / `unregister_lifecycle_audit_hook`；单例 `get_plugin_manager()` / `reset_plugin_manager()`。`load` 执行 `permission_policy.execution_denial`；`activate` / `deactivate` 为托管宿主旁路回调（仅已启用且声明回调的插件，失败隔离不改状态）；`BaseException` 在 `load` / `enable` 归一为 `PluginLoadError` 并置 `failed`；`enable` 失败仅在未真正启用时回滚，`disable` 清上下文并置空 `record.context`；worker 失效时代理单飞重拉。**并发**：全局短锁只保护记录表 / 状态提交 / 审计回调，**不持锁执行插件回调或生命周期通知**；每插件独立 `RLock`，不同插件互不阻塞。
- **全文件快照**：`ModuleSnapshot.files` 为 `Mapping[str, str | bytes]`（`.py` 为 `str`，非法 UTF-8 退回 `bytes`，其他资源 `bytes`），`ModuleSnapshot.skipped` 记录跳过文件（相对路径 → 原因）并逐条 warning；跳过符号链接 / `__pycache__` / `node_modules` / 隐藏项 / `xadmin_plugin_snapshot_*` / `.pyc` / `.pyo`；上限单文件 2 MB、总数 1000、总字节 16 MB；回滚物化到 `tempfile.mkdtemp(prefix="xadmin_plugin_snapshot_")` 并重建全新 generation 模块 / worker，切换 / 卸载后清理；同一声明内重复键报错。
- **回调清单**：`PluginStatus.callbacks` 在 `load` / 热切换 / 回滚后刷新，`unload` / 失败清空；`KNOWN_CALLBACKS` 含 `register` / `on_load` / `on_enable` / `on_disable` / `on_unload` / `on_activate` / `on_deactivate` / `handle_hook`；`SUBPROCESS_CALLBACKS` 为除 `register` 外 7 项；`inprocess` 取模块可调用导出，`subprocess` 取入口 AST 顶层定义；`enabled → unload` 先 `on_disable` 后 `on_unload`，清理回调走独立 `cleanup:<key>` 桶、绕过熔断且不写业务统计。

## 九、清单 `permissions` 与 `sandbox` 字段

清单（`xadmin.json`，schemaVersion 2）的两个顶层可选字段；解析见 `packages/xadmin-common/common/core/package/security.py`；
SDK 暴露 `SandboxDeclaration` 与 `is_valid_permission_name`。

**`permissions`**：字符串数组（缺失/`null` = 空数组）；权限名匹配
`^(?:\*|[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+|[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*\.\*)$`；
重复按错误处理（不去重）。非数组 / 元素非字符串 → `XADM-PKG-102`；权限名非法 / 重复 → `XADM-PKG-103`；非空才输出。

**`sandbox`**（非对象 / 未知字段 / 整数字段为 bool 或非 int → `XADM-PKG-102`；缺省字段回落默认值）：

| 字段 | 类型 | 默认值 | 规则（解析/校验期码均 `XADM-PKG-102`） |
| --- | --- | --- | --- |
| `mode` | str | `"inprocess"` | 仅 `inprocess` / `subprocess` |
| `timeoutMs` | int | `5000` | 正整数 `1 ≤ v ≤ 300000` |
| `maxConcurrency` | int | `4` | 正整数 `1 ≤ v ≤ 64` |
| `circuitBreakerThreshold` | int | `5` | 正整数 `1 ≤ v ≤ 100` |
| `resetMs` | int | `30000` | 正整数 `1 ≤ v ≤ 3600000` |
| `memoryMb` | int | `0` | 非负整数 `0 ≤ v ≤ 4096`（`0` 不设） |
| `cpuSeconds` | int | `0` | 非负整数 `0 ≤ v ≤ 3600`（`0` 不设） |

序列化稀疏：全默认省略 `sandbox`，否则只输出非默认字段（camelCase）；运行期对应 `SandboxPolicy`；`fullstack-runtime` 默认写 `mode="subprocess"`（`XADMIN_PACKAGE_TRUSTED_INPROCESS=1` 写 `inprocess`）。

**`runtime`**（可选对象；非对象 / 未知字段 / 非法值 → `XADM-PKG-102`）：

| 字段 | 类型 | 默认值 | 规则 |
| --- | --- | --- | --- |
| `capabilities` | list[str] | `[]` | 合法值：`routes` / `menus` / `storage` / `extensions` / `capabilities` / `events` / `i18n` / `hooks` / `frontend`；保持声明顺序、不可重复；`models` / `migrations` 报 `XADM-PKG-102` 并提示改用 Django-app 形态（`backend.apps` + 迁移） |
| `requiresRestart` | bool | `false` | 是否需重启生效（宿主有效值 = 显式声明或 `backend.apps` 非空） |

序列化稀疏：默认省略 `runtime`；运行期载荷输出 `runtime_capabilities` 与 `requires_restart`。

**问题码速查**：`001` 通用失败/未知子命令/上传校验失败；`101` 清单缺失/坏 JSON/归档缺清单；`102` 类型/必填/未知字段；
`103` 身份/版本区间/权限名/模块声明非法；`104` 模块声明；`105` 相对路径；`106` contracts；
`201`/`202`/`208` package id / 模块 id / `backend.apps` 重复；`203`/`204`/`205` package/模块/契约依赖；`211` 第三方核心契约冲突、`214` 契约提供未声明、`215` 重复提供；
`206`/`207`/`213` 版本区间不满足 / 模块依赖环 / package 依赖环；`301` 目标不存在；`401`/`402`/`403` 归档损坏/校验和或本地完整性/sbom/签名或密钥失败；
`404`/`405`/`406` 缺制品/漏洞审计或 distro 依赖阻断/锁文件非法；`407`/`408` 缺少 `--confirm`/备份或读取失败；
`409` 操作失败/目标冲突/状态文件或替换失败/控制面写锁忙；`410` 插件越权；`411`/`412`/`413`/`414` 扩展点治理；`415`/`416` 路由 pattern / 入参类型；
`417`/`418`/`419`/`420` 依赖注入服务；`501` 导入边界违规/源码语法错误（默认含延迟导入）；
`502` 种子/权限点对账；`503` 前端贡献/词条/导入边界；`504` 菜单↔pages↔权限点↔清单四向对账。

## 十、CLI、HTTP 管理端点与环境变量（见独立文档）

已拆分为 [plugin-api-reference-cli.md](plugin-api-reference-cli.md)：`xadmin dev` / `init` / `up` / `clean`、`runtime`、`xadmin_outbox`、`extension`、`package *`、状态后端（`file`/`db`/`auto`、DB 代次、文件→DB 导入、租约锁）、`/api/xadmin/plugins` 9 个端点与 `/api/xadmin/extensions-admin` 3 个端点、签名策略、环境变量（`XADMIN_` 前缀，完整表见 CLI 页）、持久化审计（`OperationLog` 与 `PackageLifecycleEvent`）、`watcher` 统计与浸泡脚本。

## 十一、前端 `@xadmin-io/sdk` API（见独立文档）

已拆分为 [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)：门面全量导出、独立包构建与发布校验、`@xadmin-io/cli`（`xadmin-ext`）扩展构建、runtime 扩展加载 / 热重载 / 卸载 / 重置、错误码 `XADM-EXT-001~009` 与取消语义、runtime 词条、动态扩展点与 `pages`、宿主接入（`VITE_RUNTIME_EXTENSIONS` 默认开启；`hostVersion` 取 `__XADMIN_HOST_VERSION__`）。

### 命名口径

声明式 JSON（`xadmin.json` / `xadmin.extension.json` / Schema）camelCase；Python API / HTTP / CLI JSON / 声明 payload snake_case；TS SDK 内存 API camelCase；`metadata.execution` snake_case（`ExtensionHub` 兼容 camel 输入）；既有 REST / CLI 字段与清单 schema 不动。

## 十二、参考

- 架构与流程：[plugin-framework.md](../architecture/plugin-framework.md)、[ADR-109](../adr/ADR-109-plugin-runtime-framework.md)
- 开发机制：[plugin-development.md](plugin-development.md)；三步上手：[plugin-quickstart.md](plugin-quickstart.md)；示例：[`examples/plugin-templates/`](../../examples/plugin-templates/README.md)
- 源码：`packages/xadmin-common/common/plugin_sdk.py`、`packages/xadmin-common/common/core/plugin/`、`packages/xadmin-common/xadmin/sdk/__init__.py`、
  `packages/xadmin-devtools/devtools/services/plugin_runtime_host.py`、`packages/xadmin-devtools/devtools/views/plugin_runtime.py`、
  `packages/xadmin-cli/xadmin_cli/entrypoint.py`、`xadmin-client/src/sdk/plugin/`、`xadmin-client/packages/xadmin-cli/`、`scripts/plugin_runtime_watch_soak.py`
- 生命周期 / 沙箱 / 托管细节：[plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md)、[plugin-api-reference-sandbox.md](plugin-api-reference-sandbox.md)、[plugin-runtime-lifecycle.md](../architecture/plugin-runtime-lifecycle.md)
