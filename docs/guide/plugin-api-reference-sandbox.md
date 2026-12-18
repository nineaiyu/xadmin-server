# 插件运行时支撑组件 API 参考（DI / 沙箱 / 权限 / 依赖）

> 从 [plugin-api-reference.md](plugin-api-reference.md) 拆出的**依赖注入、沙箱、权限管控与依赖求解**参考；
> 签名 / 字段 / 行为以源码为准。SDK 导入面、扩展点与标准点、清单字段与问题码见
> [plugin-api-reference.md](plugin-api-reference.md)；生命周期与上下文见
> [plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md)；
> 架构与流程见 [plugin-framework.md](../architecture/plugin-framework.md) 与
> [plugin-runtime-lifecycle.md](../architecture/plugin-runtime-lifecycle.md)。

## 一、沙箱（`common.core.plugin.sandbox`）

| 名称 | 字段 / 方法 |
| --- | --- |
| `SandboxPolicy` | frozen：`mode="inprocess"`、`timeout_ms=5000`、`max_concurrency=4`、`circuit_breaker_threshold=5`、`reset_ms=30000`、`memory_mb=0`、`cpu_seconds=0`；`from_mapping(data)` 兼容 camelCase/snake_case 且拒未知键；正整数字段 > 0，资源限制 ≥ 0（0 不设） |
| `SandboxResult` | frozen：`ok`、`value=None`、`error=""`、`error_type=""`、`timed_out=False`、`degraded=False`、`circuit_open=False`、`elapsed_ms=0.0`、`runner="inprocess"` |
| `CircuitBreaker` | `(threshold=5, reset_ms=30000, clock=None)`；`allow` / `record_success` / `record_failure` / `state` / `snapshot` / `reset(key=None)`（`state` 取 `closed\|open\|half_open`） |
| `STAT_KEYS` | `("executed","succeeded","failed","timed_out","circuit_open","busy","degraded")` |
| `SandboxError(RuntimeError)` | 参数 / 协议错误（非法目标、payload 不可 JSON 序列化等） |
| `InProcessSandbox` | `(policy=None, *, breaker=None, clock=None)`；属性 `policy` / `breaker`；`execute(fn, *args, policy=None, key="", fallback=<未传>, **kwargs)`、`stats(key=None)`、`reset(key=None)`、`shutdown(wait=True)`；有界 daemon 工作线程池（按 `max_concurrency` 懒扩容；超时仍不能强杀线程，不阻塞解释器退出） |
| `SubprocessSandbox` | `(policy=None, *, breaker=None, clock=None)`；`execute(target, payload=None, *, args=None, kwargs=None, policy=None, key="", fallback=<未传>, extra_env=None, module_file=None, module_source=None, module_root=None, adapt_arity=False)`；`record_result(key, result, *, busy=False)`；`stats(key=None)` / `reset(key=None)` |
| `SandboxManager` | `(policy=None, *, clock=None)`；属性 `policy` / `breaker`；`execute(plugin_id, fn, *args, policy=None, fallback=<未传>, **kwargs)`；`execute_subprocess(plugin_id, target, payload=None, *, policy=None, fallback=<未传>, extra_env=None, args=None, kwargs=None, module_file=None, module_source=None, module_root=None, adapt_arity=False)`；`record_subprocess_result(plugin_id, result, *, busy=False)`；`health_snapshot()`；`reset(plugin_id=None)`；`shutdown(wait=True)` |
| 单例 | `get_sandbox_manager(policy=None)`（`policy` 仅首次生效）、`reset_sandbox_manager()` |

**降级语义**：正常 `ok=True, degraded=False`；异常 `ok=False`；超时 `ok=False, timed_out=True`；熔断拒绝 `ok=False, degraded=True, circuit_open=True`；并发满 `ok=False, degraded=True`；任一失败给 `fallback` → `ok=True, value=fallback, degraded=True` 并保留原因字段。统计：`executed` / `succeeded` / `failed` 次数，`timed_out` / `circuit_open` / `busy` 原因次数与 `degraded` 降级次数；`health_snapshot()` 返回 `{policy, circuits{key:{state, failures, probing, opened_at}}, inprocess{STAT_KEYS}, subprocess{STAT_KEYS}}`。

**子进程协议（`sandbox_worker.py`）**：

```text
stdin  JSON: {"target": "module:function", "payload": <JSON>, "memoryMb": 0, "cpuSeconds": 0}
         或 {"target": "module:function", "args": [...], "kwargs": {...}, "memoryMb": 0, "cpuSeconds": 0}
源码加载：    {"target": "on_load", "moduleFile": "/abs/plugin.py", "moduleSource": "<源码可选>",
               "moduleRoot": "/abs/plugin_root", "args": [...], "adaptArity": true, "memoryMb": 0, "cpuSeconds": 0}
stdout JSON: {"ok": true, "value": <JSON>} 或 {"ok": false, "error": "...", "errorType": "..."}
```

- `target` 非源码模式为 `module.path:function`（支持 `module:Class.method`，遇类先无参构造再取绑定方法）；源码加载时为属性路径（`on_load` / `Class.method`，匹配 `^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$`）。
- 参数两种互斥形态：单参数 `payload`（`None` 表示无参）或多参数 `args` / `kwargs`（`args` 不能是 str/bytes/映射，`kwargs` 字符串键映射）；`payload is not None` 与 `args` / `kwargs` 同时传入或参数不可 JSON 序列化抛 `SandboxError`；请求带 `args` / `kwargs` 任一字段按 `fn(*args, **kwargs)` 调用，否则回落 `payload`。
- `adapt_arity=True`（`adaptArity`）：用 `inspect.signature` 绑定实参，无法绑定且目标可无参调用时回退无参调用，否则保持原实参让 `TypeError` 暴露。
- `extra_env` 覆盖 / 追加子进程环境变量（默认继承当前环境，并把宿主 `sys.path` 并入 `PYTHONPATH`，`PYTHONIOENCODING=utf-8`）。
- 源码加载（`module_file` 路径或 `module_source` 源码；`module_root` 插件根）：一次性 `sandbox_worker.py` 在自身进程内把入口目录 / 插件根加入导入搜索路径，把入口以带 `__path__` 的独立 package 执行（支持 `from .helper import` 与 `import helper`，禁用 `.pyc`）；`module_file` / `module_root` 接受 `str` / `PathLike`，`module_source` 须为字符串。
- 生命周期子进程模式另用**持久 worker**（`lifecycle_worker.py` / `lifecycle_worker_server.py`，按启用周期复用同进程 / 模块状态、超时按进程组 SIGKILL），与一次性 `sandbox_worker.py` 的分工及 `PluginStatus.worker` 字段见 [生命周期与上下文 API](plugin-api-reference-lifecycle.md) §三；`SandboxManager.record_subprocess_result` 将其回调结果计入 `subprocess` 统计与熔断。持久 worker 与一次性脚本在环境上不同：`_worker_env(module_root=None, package_id="")`（`lifecycle_worker_env.py`）只透传 `PATH/LANG/LC_ALL/LC_CTYPE/TZ/TMPDIR` 并固定 `PYTHONIOENCODING=utf-8` / `PYTHONDONTWRITEBYTECODE=1` / `PYTHONUNBUFFERED=1`（不继承宿主 `os.environ` 与 `PYTHONPATH`；提供 `module_root` 时创建 / 使用 `XADMIN_PLUGIN_DATA_DIR_ROOT` 或 `<module_root.parent>/.plugin-data/<package_id>` 作为隔离数据目录，注入 `XADMIN_PLUGIN_DATA_DIR` / `HOME` / `TMPDIR`，创建失败仅告警，快照临时目录内数据目录落在快照目录内）；清单 `memoryMb`/`cpuSeconds` 为 0 时默认 256 MB / 300 秒，`_HostImportBlocker` 阻止导入宿主顶层模块（`common` 及 `system` / `identity` / `file` / `audit` / `task` / `dataset` / `approval` / `ai` / `message` / `notifications` / `mfa` / `captcha` / `integrations` / `devtools` / `server`，不拦 `settings`）。
- **隔离选择**：`_worker_command()` 优先 `XADMIN_PLUGIN_WORKER_WRAPPER`（`shlex.split`，空值 / 非法回退基础命令）；其次 `XADMIN_PLUGIN_WORKER_ISOLATION`（默认 `auto`：`bwrap` 探测可用才启用最小只读绑定隔离，缺失或探测失败告警回退无隔离；`bwrap` 要求内置 bwrap；`off`/`0`/`false`/`no` 显式关闭；非法值告警回落 `off`）。内置 bwrap：`--die-with-parent --new-session --unshare-all`（断网 / 独立 PID）+ `--tmpfs /` + `--proc /proc` + `--dev /dev` + `--tmpfs /tmp`，仅只读绑定存在的系统必要路径（`/usr` `/bin` `/sbin` `/lib` `/lib64` `/etc/ld.so.cache` `/etc/alternatives` `/etc/localtime` `/etc/passwd` `/etc/group` `/etc/nsswitch.conf` `/etc/ssl` `/etc/ca-certificates`）、Python 运行时、worker 脚本与 `module_root`，数据目录 `--bind` 可写；不绑定宿主根 / 项目目录 / 配置目录。**bwrap 不可用 / 关闭时无 OS 隔离**：同用户可读宿主文件、可联网；无 seccomp；bwrap 依赖 user namespace / 特权。
- **扩展点执行策略**：`ExtensionHub` 按扩展点 `metadata["execution"]` 构造 `SandboxPolicy`（`executor` / `timeoutMs` / `maxConcurrency` / `circuitBreaker` / `breakerScope="contribution"`；`executor: "inline"` 直连），执行键 `extension.<point_id>.<contribution_id>`（贡献级熔断），单次执行 `elapsed_ms >= 1000` 告警慢调用；`ExtensionPointRegistry` 调用执行器时按签名透传 `contribution_id` 关键字。
- 返回值须 JSON 可序列化（否则 `str(value)`）；目标普通异常 → `ok=false` 退出码 0；崩溃 / 非合法 JSON → `error_type="SubprocessProtocolError"`（退出码非 0 且 stderr 尾 500 字符进入 `error`）；超时 → `proc.kill()` + `communicate(timeout=2)` 回收，`error_type="TimeoutError", timed_out=True`；并发满 → `ConcurrencyLimit`；熔断 → `CircuitOpen, circuit_open=True`。资源限制由 worker 尽力施加（POSIX `RLIMIT_AS` / `RLIMIT_CPU`，与 hard limit 取小；不可用或设置失败静默跳过）。

## 二、权限管控（`common.core.plugin.permissions`）

**权限常量**（均为小写点分两段）：`LIFECYCLE_MANAGE="lifecycle.manage"`、`EXTENSION_REGISTER="extension.register"`、
`EVENT_SUBSCRIBE="event.subscribe"`、`EVENT_PUBLISH="event.publish"`、`CAPABILITY_REGISTER="capability.register"`、
`SERVICE_REGISTER="service.register"`、`ROUTE_REGISTER="route.register"`、`SETTINGS_READ="settings.read"`、
`SETTINGS_WRITE="settings.write"`、`DATA_READ="data.read"`、`DATA_WRITE="data.write"`、`NETWORK_OUTBOUND="network.outbound"`、
`FILESYSTEM_READ="filesystem.read"`、`FILESYSTEM_WRITE="filesystem.write"`、`SANDBOX_SPAWN="sandbox.spawn"`。
另有 `WILDCARD="*"`、`KNOWN_PERMISSIONS`（以上 15 项集合）、`TRUST_LEVELS={"builtin","verified","unverified"}`（宿主判定，不含清单 `kind`）。
**风险分级**：`PERMISSION_RISKS`（`dict[str, str]`，未登记权限默认 `medium`）、`HIGH_RISK_PERMISSIONS`（frozenset）、`is_high_risk_permission(name) -> bool`；
high = `lifecycle.manage` / `extension.register` / `capability.register` / `route.register` / `settings.write` / `network.outbound` / `filesystem.write` / `sandbox.spawn`；
medium = `event.subscribe` / `event.publish` / `data.write` / `filesystem.read`；low = `settings.read` / `data.read` / `service.register`。

| 名称 | 签名 / 行为 |
| --- | --- |
| `PluginPermissionError(PermissionError)` | 类属性 `code="XADM-PKG-410"`；`(permission, package_id="", message="")`；属性 `permission`、`package_id` |
| `InvalidPermissionError(ValueError)` | 非法权限名 |
| `validate_permission_name(name) -> str` | 小写点分至少两段，或 `*` / `prefix.*`；非法抛 `InvalidPermissionError` |
| `permission_matches(granted, required) -> bool` | 通配匹配（`*`、`prefix.*`） |
| `PluginSecurityContext` | frozen：`package_id`、`permissions=frozenset()`、`trust_level="unverified"`、`mode="inprocess"`、`metadata={}`；`has(permission)->bool`、`require(permission)`（不足抛 `PluginPermissionError`） |
| `PermissionPolicy` | `(*, dev_mode=False, trusted_permissions=(), allow_all=False, trust_resolver=None, official_ids=(), official_paths=(), grant_resolver=None, enforce_grants=None, enforce_trust=False)`（`trusted_permissions` 构造期校验）；属性 `dev_mode` / `allow_all` / `trusted_permissions` / `trust_resolver`；`effective_permissions(manifest, *, trust_level=None)`、`resolve(manifest)`、`execution_denial(manifest) -> str \| None`、`audit_context(ctx)` |
| `GrantResolver` / 默认解析器 | `GrantResolver = Callable[[str], frozenset[str] \| None]`（入参 package_id；返回 `None` 表示该包未被控制面托管）；`set_default_grant_resolver(resolver)` / `get_default_grant_resolver()` / `clear_default_grant_resolver()`（线程安全；非 callable 抛 `TypeError`）；`PermissionPolicy` 未显式传 `grant_resolver` 时取默认解析器 |
| `current_security_context()` | 当前上下文；宿主返回 `None` |
| `security_scope(context)` | 上下文管理器（可嵌套；传 `None` 切回宿主） |
| `require_permission(permission)` / `permission_guard(permission)` | 宿主直接放行；插件不足 → 通知审计回调 + 告警日志 + 抛 `PluginPermissionError`；`permission_guard` 为 `with` 形态 |
| `register_permission_audit_hook(hook)` / `unregister_permission_audit_hook(hook)` / `reset_permission_audit_hooks()` | 审计回调 `hook(context, permission)`；重复登记抛 `ValueError`；撤销幂等 |

**信任等级（`common.core.package.trust`）**：清单自声明的 `kind: "official"` **不参与授权**（仅作为 `claimed_kind` 留痕）。

| 名称 | 说明 |
| --- | --- |
| `TrustLevel` | `StrEnum`：`builtin`（内置 / 官方）、`verified`（宿主显式信任的第三方）、`unverified`（默认） |
| `TrustResolver(*, official_ids=(), official_paths=(), verified_ids=())` | `resolve(manifest) -> TrustLevel`：官方 id / 目录 → `builtin`；`verified_ids` → `verified`；否则 `unverified`；属性同构造参数 |
| `default_trust_resolver(project_dir=None)` | 扫描 `PROJECT_DIR` 下官方清单（`*/xadmin.json`、`packages/*/*/xadmin.json`）收集 id / 目录，并以 `XADMIN_OFFICIAL_PACKAGES`（逗号分隔）追加；无 Django 配置容错为空解析器 |
| `resolve_trust_level(manifest, resolver=None)` | 解析清单信任等级（未传解析器用默认解析器） |

策略：仅宿主判定 `builtin` 或 `allow_all=True` → 生效 `{"*"}`；`verified` / `unverified` → 清单 `permissions` ∪ `trusted_permissions`；`dev_mode` 仅写入元数据不提权；非法权限名告警忽略。**授权账本**：解析器返回集合时与上述集合求交集（`enforce_grants=None`）；返回 `None`（未托管包）保持 legacy；`enforce_grants=True` 时未托管按空授权 fail-closed；`enforce_grants=False` 保持 legacy；解析器异常按未授权 fail-closed。**严格信任**：`enforce_trust=True` 时按严格矩阵：第三方 `subprocess` 须实测生效隔离 `bwrap`/`wrapper`，`inprocess` 须管理员逐包 opt-in（`inprocess_opt_in_resolver`），`builtin` 放行；否则返回拒绝原因（`load` 抛 `PluginLoadError(stage="validate")`）。`resolve(manifest)` 元数据保留 `kind` / `claimed_kind` / `trust_level` / `declared_permissions` / `granted_permissions` / `enforced_grants` / `dev_mode` / `allow_all` / `trusted_permissions`。

**`core.auth.policy` 运行时接入**：`IsAuthenticated.has_permission` 在 PAT scope 校验后、超管 / 白名单出口前调用 `_check_auth_policy`：无贡献零额外开销；`provider(subject, action, resource, context=None) -> bool | None`，任一贡献返回 `False` 或字符串 `"deny"`（大小写不敏感）即 `PermissionDenied`（**超管同样生效**）；`True` / `"allow"` / `None` / `"abstain"` 放行；贡献异常 / 超时 / 熔断 / 并发满（`report.failures` / `report.degraded`）、`hub.call` 抛错与显式拒绝均 fail-closed（`PermissionDenied`）；`context={"request": request, "view": view}`。

**敏感扩展点宿主 opt-in（`common.core.plugin.point_security`）**：`SENSITIVE_EXTENSION_POINTS_ENV = "XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS"`；`enabled_sensitive_points()` 懒读环境变量与同名 Django settings（逗号 / 空白分隔，或 list / tuple / set）；`is_host_opt_in_point(spec_or_point)` 按扩展点声明 `metadata.security.host_opt_in=True`（兜底 `HOST_OPT_IN_POINTS`）判定；`ensure_point_registration_allowed(security_context, point_id, registry=None)` 校验插件上下文是否允许注册该点贡献。`core.auth.policy` 与 `core.http.interceptor` 的 `metadata.security` 为 `{"host_opt_in": True, "risk": "critical", "opt_in_env": "XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS"}`；`PluginContext.register_extension` 在登记前校验：仅 `builtin` 信任、`dev_mode=True`（`security_context.metadata`）或点 id 在 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS` 中允许，否则抛 `PluginPermissionError`（`XADM-PKG-410`）且无副作用；宿主直接 `ExtensionHub.register` 不受限，普通扩展点注册不受影响，subprocess Host API `register_extension` 经 `context.register_extension` 同样受控。

## 三、依赖求解（`common.core.plugin.dependencies`）

| 名称 | 签名 / 字段 |
| --- | --- |
| `DependencyProblem` | frozen：`code`、`message`、`package=""`、`module=""` |
| `DependencyResolution` | frozen：`order: tuple`、`problems: tuple`、`missing: tuple`、`cycles: tuple[tuple]`；属性 `ok -> bool` |
| `resolve_plugin_order(manifests, *, host_version="", sdk_version="") -> DependencyResolution` | 条目可为 `PackageManifest` / 映射 / 路径 / 目录；`requires` 形如 `<package-id>[<PEP 440 约束>]`；Kahn + 最小堆拓扑排序（无冲突时按 package id 升序），环上节点从 `order` 剥离并记 `cycles` |
| `load_order(manifests, *, host_version="", sdk_version="") -> tuple[str, ...]` | 只返回顺序 |
| `PluginDependencyResolver(manifests=(), *, host_version="", sdk_version="")` | 属性 `sources`；`resolve()`；`order()` |

问题码：`201` package id 重复、`208` `backend.apps` 跨包重复、`203` `requires` 格式非法/缺失/约束不满足、
`103` 版本约束非法、`206` host / sdk 兼容区间不满足或当前版本不可解析、`207` package 依赖成环、`101` 清单加载失败。

## 四、依赖注入（`common.core.plugin.container`）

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

**并发与作用域语义**：全局 `RLock` 只保护注册表 / 缓存，**不再包裹工厂调用**；按 token 的构造锁串行同一 token 构造，
不同 token 可并发。无作用域 `resolve()` 的 `SCOPED` 退化为 transient（不缓存），需 `create_scope()` 才缓存 scoped 实例。

### `ServiceScope`

共享父容器单例、独立 `scoped` 缓存；`with container.create_scope() as scope:` 退出自动 `dispose()`。
成员：`closed`、`resolve(token, *, default=<未传>)`、`try_resolve(token, default=None)`、`has(token)`、
`resolve_all(tag)`、`create_scope()`、`dispose()`（幂等，逆序释放本作用域实例）。

**进程级默认容器**：`get_container() -> ServiceContainer`（懒创建）、`reset_container() -> None`（释放并丢弃，幂等）。

## 五、参考

- 总览与扩展点：[plugin-api-reference.md](plugin-api-reference.md)
- 生命周期与上下文：[plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md)
- 架构与流程：[plugin-framework.md](../architecture/plugin-framework.md)、[plugin-runtime-lifecycle.md](../architecture/plugin-runtime-lifecycle.md)
- 源码：`packages/xadmin-common/common/core/plugin/sandbox.py`、`permissions.py`、`point_security.py`、`lifecycle_worker_env.py`、`dependencies.py`、`packages/xadmin-common/common/core/package/trust.py`、`packages/xadmin-devtools/devtools/services/plugin_trust_policy.py`
