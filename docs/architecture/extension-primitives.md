# 扩展原语选择矩阵（契约 / 扩展点 / 事件 / 模块 / 包 / runtime 能力面）

> 同一需求在 xadmin 里常有多条可走的路。本文是**选型决策矩阵**：先选原语，再看所有权与安全边界，
> 最后核对迁移与兼容口径。机制细节见 [plugin-framework.md](plugin-framework.md)、
> [plugin-runtime-lifecycle.md](plugin-runtime-lifecycle.md)、[plugin-security-and-trust.md](plugin-security-and-trust.md)
> 与 [模块化与功能裁剪.md](模块化与功能裁剪.md)；二开步骤见 [plugin-development.md](../guide/plugin-development.md)。

## 一、一张表选型

| 你的需求 | 选哪个原语 | 载体 / 入口 | 装配时机 | 所有权与边界 |
| --- | --- | --- | --- | --- |
| 替换全局某个「单实现」行为（查询集、权限过滤、存储、通知渲染等） | **契约** | `register_contract` + entry point `xadmin.contracts` 或 `AppConfig.ready()` | 启动期（早于消费方 import） | 仅 `_CONTRACT_PROVIDERS` 白名单内可注入；单提供方；重复注入 fail-fast |
| 多贡献、可排序、可隔离、可版本适配的挂点 | **扩展点** | `ExtensionPointRegistry` / `ExtensionHub` / `PluginContext.register_extension` / `define_extension_point` | 运行期注册即生效 | 标准点与 `execution`/`security`/`host_owned` 元数据宿主保留；敏感点需宿主 opt-in |
| 进程内「发生了什么」通知，发送方不关心订阅方 | **领域事件** | `common.core.events`：`register_event_handler` / `emit_event`；插件 `on_event` / `emit_event` | 运行期订阅；跨节点经出箱 | 进程内同步分发；出箱按订阅方去重（每个订阅方恰好一次、失败至少一次），只补投给尚未处理的订阅方；处理器经插件沙箱与权限作用域执行；生命周期事件 `core.plugin.lifecycle` |
| 让一块业务功能可被发行预设裁剪 | **模块** | `{app}/xadmin.json` 的 `modules` 字段（`ModuleSpec`） | 启动期解析，改配置需重启 | `core` 级不可关；停用只隐藏 / 拦截六层，不删数据；与 runtime 启停正交 |
| 把功能打成可安装、可验签、可授权的分发单元 | **包** | `xadmin.json`（schemaVersion 2）+ `.xadminpkg` + `PackageInstallation` | 安装 / 启用 / 同步 | 清单只声明不授权；信任由宿主判定（官方 allowlist / 验签 / 授权账本） |
| runtime 插件需要 HTTP 接口、动态菜单、持久化或词条 | **runtime 能力面** | `context.register_route` / `register_menu(_provider)` / `context.storage` / `locales/<lang>.json` | 插件 `register(ctx)` / 回调期注册 | 路由强制宿主保留前缀与鉴权栈；菜单点敏感且节点白名单校验；存储按 `package_id` 隔离 |
| 需要模型、迁移、种子、WS、周期任务、Django 视图 | **Django app 通道** | `XADMIN_APPS` + `config.py` / `routing.py` / `tasks.py` / `migrations/` / `seeds/` | 启动装配，重启生效 | 走宿主 DRF 权限点与种子体系；不提供热更新 / 卸载 |
| runtime 插件需要模型 / 迁移 | **两条都别硬绕** | 改走 Django app 通道（`backend.apps`）并按 installed 形态重启装配 | 重启 | runtime 通道不支持模型 / 迁移；`requires_restart` 为 true |

## 二、各原语要点

### 2.1 契约（Contract）

- **定位**：全局「换实现不换接口」的唯一缝；入口 `packages/xadmin-common/common/contracts.py`，白名单 `_CONTRACT_PROVIDERS` 是唯一可注入面，新能力先登记白名单（同步 `scripts/check_cross_app_imports.py` 的 `CONTRACT_SEAMS`）。
- **装配**：entry point `[project.entry-points."xadmin.contracts"]`（`common.ready()` 加载）或 `AppConfig.ready()`；两条路径按契约二选一，重复注入启动期报错。
- **编写边界**：属性访问在调用期解析、`from common.contracts import xxx` 在 import 期绑定，注入必须早于消费方 import；覆盖 `SystemConfig` / `Menu` / 数据权限类契约会改全局语义，能走应用级扩展点或配置项时不要用契约。
- **第三方包间运行期绑定（已实现）**：清单 `contracts.provides` / `contracts.requires` 为静态声明；inprocess 插件在 `register(ctx)` 用 `ctx.provide_contract(name, provider, *, version=None)` 把实现登记进内核级 `ContractRuntimeRegistry`（须已在本包清单 `provides` 声明，未声明 `XADM-PKG-214`，单提供方重复提供 `XADM-PKG-215`，核心契约名由宿主层 1 独占、运行期提供拒绝 `XADM-PKG-211`），随上下文 `cleanup()` / 禁用自动撤销；消费方用 `ctx.require_contract(name, major=None)` 动态解析（核心契约名取 `common.contracts` 层 1 提供方，其余取已启用插件运行期提供方；缺失 / 主版本不匹配 fail-closed 抛 `ContractRuntimeError` 且 `code="XADM-PKG-205"`）。插件启用时由 `ensure_manifest_requires_available` 复核 `contracts.requires` 每项主版本在当前生效提供方（其他已启用插件 / 宿主核心契约，`kind=official` 提供核心契约视为宿主覆盖）可满足，不满足拒绝启用并带 `XADM-PKG-205`；提供方禁用后解析立即失效、重新启用后恢复。清单与运行期解耦：静态 `resolve_contracts` 仍负责注册表校验 / `package contracts` 诊断，运行期绑定负责实际调用。

### 2.2 宿主托管贡献（标准扩展点三域）

- **统一存储**：标准扩展点注册表（`packages/xadmin-common/common/core/plugin/extension_points.py`）是唯一注册面。通知渠道（`core.notification.channel`）、AI 动作（`core.ai.action`）、审批业务渲染器（`core.approval.biz_renderer`）的内置清单、应用声明（如 `ai_declarations.py`）与运行期登记（`register_channel_spec` / `register_channel_provider` / `register_action` / `register_biz_renderer`）均作为**宿主托管贡献**写入标准点：`contribution_id` 以 `xadmin.host.<domain>.<origin>.<key>` 命名，`metadata["origin"]` 为 `builtin` / `declaration` / `runtime`。
- **来源区分与优先级**：普通插件贡献不带宿主前缀与 `origin` 标记，不会被误判为内置；宿主内置 / 运行期登记优先于普通插件贡献（审批渲染器插件仅在宿主未登记同名渲染器时作为回退），运行期覆盖内置；冲突判定经内核单一函数 `common.core.plugin.spi_conflicts.resolve_spi_conflict`，插件贡献消费统一走 `ExtensionHub.call_contribution`（超时 / 熔断 / 异常隔离），沙箱与熔断路径不变。
- **内置重装**：`reset_extension_points()` 清空贡献后经标准点内置安装器重装三域内置条目与应用声明，运行期登记与普通插件贡献随重置清理；各域 `reset_*` 只清运行期宿主贡献。消费侧仍经各域既有入口（`all_channel_specs` / `action_specs` / `biz_summary`）实时读取，卸载即生效。
- **新代码口径**：只使用扩展点 / 契约 / 事件 / 模块 / 包 / runtime 能力面；需要新挂点时定义自定义扩展点（独立命名空间如 `acme.*`）或贡献既有标准点，不再新增单提供方 SPI 注册表。

### 2.3 扩展点（Extension Point）

- **定位**：多贡献 + 优先级（`priority` 降序、同级登记序）+ 主版本适配器（`register_adapter`）+ 别名（`define_alias`）+ 异常策略（`isolate` / `collect` / `fail`）+ 调用报告（`call` / `call_first` / `chain` / `call_contribution`）。
- **异常隔离**：`call` / `call_first` / `chain` 对 `BaseException`（含 `SystemExit`）同样按既有 `error_policy` 隔离并记录 `ExtensionFailure`，不穿透调用方；`ExtensionHub` 默认按贡献级熔断键 `extension.<point_id>.<contribution_id>` 经沙箱执行（`metadata["execution"]` 声明超时 / 并发 / 熔断阈值）；清理与状态释放走独立 `cleanup:<key>` 桶且不写业务统计。
- **宿主保留**：9 个标准点由宿主声明（`STANDARD_EXTENSION_POINTS`，全部 `stable`）；插件 `define_extension_point` 不得定义或覆盖标准点及带 `execution` / `security` / `host_owned` 元数据的宿主保留点（稳定错误码 `XADM-PKG-411`（`reason="host_point_protected"`）/ `XADM-PKG-412`（`reason="reserved_metadata"`），未知点 `XADM-PKG-413`、别名环 `XADM-PKG-414`）；回滚按快照完整恢复 `stability` 与 `metadata`。贡献卸载 / 替换后清理对应沙箱执行状态（`discard`），避免旧熔断影响新版本。
- **敏感点 host opt-in**：`core.auth.policy`（拒绝可作用于超管）、`core.http.interceptor`（可短路任意响应）、`core.menu.provider`（可注入路由菜单树）默认拒绝第三方注册；宿主通过 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS`（环境变量或同名 settings）显式开启；`builtin` 信任与 `PermissionPolicy(dev_mode=True)` 调试上下文免开关（`xadmin dev` 与浸泡脚本已显式配置）。
- **自定义点**：插件新建扩展点应使用独立命名空间（如 `acme.*`），不得携带宿主保留元数据键。

### 2.4 事件（Domain Events）

- **定位**：进程内领域事件广播（`packages/xadmin-common/common/core/events.py`）+ 出箱 sink（`DomainEventOutbox`，事务内 `on_commit` 入箱，多节点竞争消费、退避与 DLQ）。
- **插件入口**：`context.on_event(name, handler)`（`event.subscribe`，清理自动撤销）与 `context.emit_event(name, payload, version=...)`（`event.publish`）；生命周期转换广播 `core.plugin.lifecycle`，钩子走 `core.lifecycle.hook` 扩展点。
- **边界**：不替代扩展点（事件是单向通知、无返回值、无贡献排序）；需要同步结果 / 拦截 / 变更值用扩展点或契约。

### 2.5 模块（Module）

- **定位**：`ModuleSpec`（`id` / `label` / `level` / `depends` / `menus` / `permissions` / `routes` / `ws_routes` / `note` / `owner`）声明在 **`{app}/xadmin.json` 的 `modules` 字段**（v2 合法清单；官方 app 同口径）。
- **统一声明**：`generate_module` 与 `generate_crud --with-module` 默认写入 / 合并 `{app}/xadmin.json` 的 `modules`（已有清单保留其他字段，只合并 `modules`；同名冲突需 `--force`；损坏清单拒绝）；这是模块声明的唯一来源；旧 `{app}/modules` Python 声明兼容层已移除（不再读取、不再生成）。
- **路由前缀推导**：官方与第三方 `modules` 声明未写 `routes` 时统一按 `config.py::URLPATTERNS` 推导（显式声明优先，与真实路由漂移时告警）。
- **裁剪语义**：停用触发六层裁剪（请求路由 / WS / 菜单与权限点 / 周期任务 / 种子 / 缓存失效）；模块开关在启动期解析，改 `MODULE_*` 需重启；与 runtime 插件的动态 `enable/disable` 正交。

### 2.6 包（Package）

- **清单**：`xadmin.json`（schemaVersion 2）承载身份、`kind`、`backend`（`apps` / `assembly` / `appConfigs` / `order` / `settingsSchema`）、`modules`、`seeds`、`permissions`、`sandbox`、`runtime`（`capabilities` / `requiresRestart` / `publicRoutes` / `seeds`）、`frontend` 等；未知字段拒收（`XADM-PKG-102`）。
- **官方 allowlist**：`packages/xadmin-common/common/core/package/assembly.py` 的 `OFFICIAL_PACKAGE_IDS` 是内置 18 个官方包的显式白名单；`official_manifest_files` / `load_official_packages` 只接受目录名与清单 id 均命中白名单的清单（`package/registry._discover_official_packages` 同样按白名单过滤）；`default_trust_resolver` 只按白名单扫描官方清单，扫描得到的 id 记录为 `path_bound_ids`（清单位于 `official_paths` 内才 `builtin`，同名 id 第三方清单位于其他目录不提权），显式 `XADMIN_OFFICIAL_PACKAGES` / `official_ids` 命中即 `builtin`，`with_extra()` 追加显式 id 并保留路径绑定语义；不再把项目根或 `packages/*/*` 下任意 `xadmin.json` 当官方；`assemble_installed_apps` 不对 `manual` 三方 `XADMIN_APPS` 做空替换。
- **信任等级**：`builtin`（官方白名单）/ `verified`（宿主显式信任或验签通过）/ `unverified`（默认）；清单 `kind: "official"` 只作 `claimed_kind` 留痕，不参与授权。
- **分发与授权**：`.xadminpkg`（checksums / SBOM / Ed25519 签名 / 安全解包）→ `PackageInstallation` 安装记录与制品库 `PackageArtifact` → `PackagePermissionGrant` 授权账本（`xadmin package grant|revoke`）→ 严格模式 `enforce_trust`（第三方须 `subprocess` + 实测隔离，`inprocess` 逐包 opt-in）与 `enforce_grants`（未托管按空授权 fail-closed）。

### 2.7 runtime 能力面（路由 / 菜单 / 存储 / i18n）

| 能力面 | 入口与权限 | 关键约束 |
| --- | --- | --- |
| HTTP 路由 | `context.register_route(pattern, handler, methods=None, metadata=None)`（`route.register`） | pattern 必须以宿主保留前缀 `^/api/xadmin-ext/<package_id>/` 开头；默认 DRF 认证 + Cookie 同源校验 + `core.auth.policy` + `metadata.permission` 权限点；匿名路由须在清单 `runtime.publicRoutes` 声明并标 `public=true`；仅 `inprocess` 可注册，`subprocess` 经 `xadmin_host.register_route` 代理 |
| 动态 / 静态菜单 | `context.register_menu(...)` / `register_menu_provider(provider)`（`extension.register`，登记 `core.menu.provider`） | `core.menu.provider` 是敏感点，第三方须宿主开启 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS=core.menu.provider`（`builtin` / `dev_mode` 免开关）；节点仅允许白名单字段（`name` / `pk` / `path` / `component` / `meta` / `parent` / `children` / `count` / `rank` / `redirect`），`path` 须单个 `/` 开头且禁控制字符 / `\` / `?` / `#` / scheme / `..` 段，`component` 白名单字符，`meta` 可 JSON 且 ≤ 16 KB，嵌套深度 ≤ 8；静态注册非法直接 `RuntimeRouteError`，动态提供方非法节点被过滤并告警；`/api/system/routes` 缓存键含扩展点注册表修订号 |
| 持久化 | `context.storage`（`get` / `list` / `set` / `delete` / `clear` / `seed`；读需 `data.read`、写需 `data.write`） | 按 `package_id` 隔离、深拷贝；默认内存后端，宿主可切 Django ORM（`RuntimePluginRecord`）；`cleanup()` / 卸载不清数据；清单 `runtime.seeds` 幂等灌入；无迁移、适合无 schema 的配置 / 状态 |
| 后端词条 | 包根 `locales/<lang>.json` + `context.translate(key, default=None, language=None)` | 仅 JSON（不支持 YAML / `.po`），与宿主 gettext 独立；坏文件告警跳过；无 root 时返回 `default` / `key` |
| 宿主服务 DI | `context.resolve_service(token, default=<未传>)`；token 常量 `HOST_EVENT_PUBLISHER_TOKEN` / `HOST_SETTINGS_READER_TOKEN` / `HOST_REQUEST_SERVICE_TOKEN`（SDK 导出） | 本地容器优先，再宿主容器；仅 `plugin_accessible=True` 且具备 `required_permission` 的服务可解析；`settings_reader.get(key, default)` 按本包配置 Schema 读取；PEP 563 限制见 §四.4 |
| 前端 runtime 扩展 | `@xadmin-io/sdk` / `xadmin.extensions` 清单 + `src/plugins/runtimeExtensions.ts` | 索引失败有界自动重试（`retryDelaysMs` 默认 `[1000, 2000, 4000]`，`[]` 关闭，负数 / 非有限值忽略、超大值钳制到定时器安全上限；`getRuntimeExtensionsInitState()` 暴露 `idle/loading/ready/failed + attempts + error`；`retryRuntimeExtensionsInit()` 手动重试；`resetRuntimeExtensionsHost()` 中止在途初始化、清理重试计时器与状态）；单扩展失败仍告警跳过；生产托管走 `xadmin extension verify/install` 与 `.xadminpkg` |

## 三、两条接入通道：Django app 通道 vs runtime 通道

| 维度 | Django app 通道（installed 形态） | runtime 通道（动态托管形态） |
| --- | --- | --- |
| 载体 | `XADMIN_APPS` 注册的 app（官方包由 `xadmin.json` 的 `backend.assembly` / `appConfigs` 装配） | 运行时根下子目录或 `.xadminpkg` 安装的包，含 `xadmin.json` + 可选 `plugin.py` |
| 装配 | 启动期 `INSTALLED_APPS` / URLConf / ASGI / celery 自动发现，改后**必须重启** | `RuntimePluginHost.sync()` 发现 → 加载 → 启用，支持 `reload` / `update` / `rollback` / 卸载 |
| 能提供 | 模型 / 迁移 / 种子 / Django 视图与 ViewSet / WS / 周期任务 / 菜单种子 / 权限点种子 | `PluginContext` 注册面（服务、扩展点贡献、事件、runtime 路由、菜单）、JSON 存储、包词条、前端 runtime 扩展 |
| 隔离 | 与宿主同进程、走宿主权限与中间件栈 | `inprocess`（进程内有界线程池）/ `subprocess`（持久 worker + 最小环境 + 导入拦截 + bwrap/wrapper） |
| 权限 | 权限点是数据：`seeds/menu.json` + `menumeta.json`，未入库 = 非超管恒 403 | 清单 `permissions` 声明 + 宿主授权账本交集；严格模式未托管 fail-closed |
| 裁剪 | `ModuleSpec` 六层裁剪 | `xadmin runtime disable` / DB 状态后端 + 租约控制面；与模块裁剪正交 |
| 冲突面 | 契约注入可能改变全局语义 | runtime 路由强制保留前缀；菜单敏感点 + 节点白名单；模型 / 迁移不支持（`requires_restart`） |

> **runtime / Django-app 边界**：需要模型、迁移、种子、WS、周期任务或 Django 视图 → Django app 通道（`backend.apps` + 迁移，重启生效）；runtime 通道只走 `PluginContext` 能力面 + `context.storage` JSON 存储 / `runtime.seeds`（无迁移持久化）。清单 `runtime.capabilities` 声明 `models` / `migrations` 在解析与校验期直接拒绝（`XADM-PKG-102`），`requiresRestart` 表示变更需重启宿主才生效；Django app 与 runtime 插件组合时各走各的通道，通过扩展点或事件衔接。
>
> 二开常见组合：**运行时插件负责轻量行为 / 管理面 / 前端扩展**（`runtime`），**需要表结构的业务放 Django app + 模块声明**（`xadmin.json` 的 `modules`）；两者通过扩展点或事件衔接，而不是相互直接 import。

## 四、所有权与安全边界

**宿主保留（插件不可改写）**：

1. 标准扩展点声明与 `execution` / `security` / `host_owned` 元数据；插件只能贡献实现、不能替换标准点或覆盖宿主治理策略（`ensure_point_definition_allowed`）。
2. 敏感扩展点开关：`core.auth.policy` / `core.http.interceptor` / `core.menu.provider` 须宿主显式 opt-in，`builtin` 与 `dev_mode` 免开关。
3. 官方身份：`builtin` 仅由 `OFFICIAL_PACKAGE_IDS` 白名单与 `XADMIN_OFFICIAL_PACKAGES` 判定；任何目录布局或清单 `kind` 都不能提升信任。
4. 宿主容器服务：`PluginContext.resolve_service` 回退宿主容器时仅允许 `metadata.plugin_accessible=True` 且解析时通过 `metadata.required_permission` 权限校验的服务；管理器默认接线首批宿主服务：`xadmin.host.event_publisher`（`HOST_EVENT_PUBLISHER_TOKEN`，`event.publish`）、`xadmin.host.settings_reader`（`HOST_SETTINGS_READER_TOKEN`，`settings.read`，按本包 `settingsSchema` 走 `get_package_setting`）、`xadmin.host.request`（`HOST_REQUEST_SERVICE_TOKEN`，`data.read`）；未开放服务不可解析，报错列出可用宿主 token 或「当前宿主未提供服务 token」。注意带 `from __future__ import annotations`（PEP 563）的模块中类型注解为字符串，类 token 往往无法匹配；请用字符串 token 常量或与已注册 token 同名的参数名（错误信息带指路提示）。
5. 菜单节点字段 / 路径 / 组件 / 大小 / 深度白名单（动态节点非法即过滤，静态注册非法即拒绝）。
6. 沙箱资源与执行：manifest `sandbox` 六项上限——`timeoutMs ≤ 300000`、`maxConcurrency ≤ 64`、`circuitBreakerThreshold ≤ 100`、`resetMs ≤ 3600000`、`memoryMb ≤ 4096`、`cpuSeconds ≤ 3600`（超界 `XADM-PKG-102`）；`InProcessSandbox` 工作线程池硬上限 64；执行状态（统计 / 熔断 / 并发桶）支持 `discard` 清理且有界（`MAX_TRACKED_KEYS=1024`）；清理回调走独立 `cleanup:<key>` 并发桶、绕过熔断且不写业务统计，`_ConcurrencyGate` 只淘汰 `active==0` 空闲桶；`SandboxManager.discard` 一次判定精确 / 前缀语义。
7. 子进程安全基线：一次性 `SubprocessSandbox` 与持久 worker 共用最小环境白名单（不继承宿主敏感 env / `PYTHONPATH`；`PYTHONPATH` 仅来自宿主 `sys.path`，`extra_env` 可显式注入）、`HostImportBlocker` 与 `worker_command` 的 wrapper / bwrap 选择；POSIX 超时按进程组 `SIGKILL` 回收孙进程。宿主导入边界单一来源 `host_import_boundary.py`：`ALWAYS_BLOCKED_MODULES`（`common` / `server` 2 项按名拦截）+ `HOST_APP_MODULES`（17 个宿主 app 顶层名按 `PathFinder` 来源路径判定，site-packages 同名第三方库放行）；动态发现的额外宿主 app 名同样按名拦截。边界经 `XADMIN_SANDBOX_BLOCKED_MODULES` / `XADMIN_SANDBOX_BLOCKED_ROOTS` 传给一次性 worker（覆盖 `extra_env` 写入、worker 读后移除）；无 `trusted_host_imports` / `trustedHostImports` 逃生口，插件上下文不暴露。
8. 完整性复核：`XADMIN_PLUGIN_LOCAL_VERIFY=strict` 下控制面安装记录读取失败返回 `unavailable`（blocking，`XADM-PKG-402`）并停用，不冒充「未托管」；warn 放行并告警、off 跳过；复核结果进程内有界缓存（512 条，键含包 / 制品摘要 / 版本 / 模式 / 安装根 / 目录指纹）；promote 强制重算；归档读取流式分块且有界（4096 条目 / 单条 32 MiB / 总量 128 MiB）。
9. 权限撤销收敛：权限代次读取失败返回 `None`（跳过本轮授权对账、保持已应用代次，载荷展示上次已应用值）；权限代次变化后重载失败立即 fail-closed（停用卸载旧上下文，停用失败兜底清空运行上下文权限并标 `revoked=true`），不推进已应用权限代次，后续 `sync()` 重试；`sync` 载荷含 `permission_reload_failed`。激活申领租约：`activated_generation` 仅表示成功完成（迁移 0008 新增 `activation_claim_generation/owner/at`）；`claim_activation_state -> (claimed, activated_generation)` 行锁申领，TTL 默认 120s（`XADMIN_PLUGIN_ACTIVATION_CLAIM_TTL_SECONDS`），过期 claim 可接管；回调成功或无回调分支必须 `commit_activation` 成功才更新已激活 / 写 ok 事件；失败（含 `BaseException`）`rollback_activation_claim` 只清 claim 不改 `activated_generation`，释放失败记入进程内 `_pending_activation_rollbacks` 下轮先重试；同 `(package_id, generation)` 前两次立即重试、第 3 次失败后 2s 起指数退避至 30s；无回调按 callbacks 缓存且不写激活事件；进程崩溃后等 TTL 接管，语义为 at-least-once（插件需幂等）。
10. 生命周期异常语义：`SystemExit` 等 `BaseException` 在生命周期 / 沙箱 / 扩展点调用中不穿透，`load` / `enable` 失败清理并置 `failed`；`enabled → unload` 依次执行 `on_disable` + `on_unload`；清理回调走独立 `cleanup:<key>` 并发桶、绕过熔断且不写业务统计（仍受超时 / 并发约束）；插件锁引用计数归零即回收。

**插件自有（受限命名空间）**：自有本地 DI 容器与服务、贡献与贡献 id、独立命名空间扩展点（不带保留元数据）、事件订阅、`context.storage` 数据、包词条文件、`/api/xadmin-ext/<package_id>/` 路由、前端扩展产物。

### 命名口径

- 声明式文件 `xadmin.json` / `xadmin.extension.json` / JSON Schema 用 camelCase；
- Python API / HTTP / CLI JSON / 声明 payload 用 snake_case；TS SDK 内存 API 用 camelCase；
- `metadata.execution` 策略子树统一 snake_case（`timeout_ms` / `max_concurrency` / `circuit_breaker_threshold` / `breaker_scope`，与同一 metadata 其他键一致；`ExtensionHub` 兼容 camel 输入）；
- REST / CLI 既有字段（`package_id` / `requires_restart` / `point_id` 等）与清单 schema 保持不动。

## 五、迁移与兼容说明

1. **模块声明统一到 `xadmin.json.modules`（6.0.0 完成）**：两个生成命令默认产物、示例与模板均已统一到 `xadmin.json.modules`；旧 `{app}/modules` Python 声明兼容读取层已移除，仅有旧文件的 app 不再产生模块声明。存量二开 app 迁移：把 `MODULES` 元组按清单白名单键（`id` / `name` / `level` / `routes` / `menus` / `permissions` / `depends`）写入 `{app}/xadmin.json` 的 `modules` 字段并删除旧声明文件；损坏清单拒绝写盘，先修复再生成。
2. **官方扫描 → 官方 allowlist + 路径绑定**：此前放在项目根或 `packages/*/*` 的第三方 `xadmin.json` 不再被认作官方（不再是 `builtin`、不再获得 `*`、`XADMIN_APPS` 中的 `manual` 三方项原样保留）；默认解析器扫描到的官方 id 为 `path_bound_ids`，仍需清单位于官方目录才 `builtin`，同名 id 的第三方清单不因路径冒充提权；显式 `XADMIN_OFFICIAL_PACKAGES`（逗号分隔 id）追加的 id 命中即 `builtin`，`TrustResolver.with_extra()` 保留路径绑定语义。尚未登记的官方扩展包可通过 `XADMIN_OFFICIAL_PACKAGES` 追加或纳入白名单发布；第三方包应通过安装 / 验签 / 授权账本走 `verified` 或 `unverified`。
3. **`core.menu.provider` 纳入敏感点**：第三方插件注册菜单 / 菜单提供方需宿主在部署层开启 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS=core.menu.provider`（可逗号追加其他敏感点）；本地 `xadmin dev` 使用 `PermissionPolicy(dev_mode=True)`，浸泡脚本 `scripts/plugin_runtime_traffic_common.py` 的 `build_env` 也已显式设置。
4. **一次性子进程沙箱加固**：`SubprocessSandbox` / `SandboxManager.execute_subprocess` 不再继承宿主完整环境与任意宿主模块导入（统一走 `host_import_boundary.py`：`common` / `server` 按名 + 17 个宿主 app 按来源路径，动态发现的宿主 app 名叠加；内部环境变量传入并在 worker 启动前移除）；依赖宿主模块的目标需改为 `module_file` / `module_source` + 显式 `extra_env`，或持久 worker / `inprocess` 并声明 `sandbox.spawn`；无受信导入逃生口；超时回收改为 POSIX 进程组 `SIGKILL`。仅拦截 import，不阻止进程读文件系统。
5. **扩展点收口（6.0.0 完成）**：通知渠道 / AI 动作 / 审批业务渲染器以标准扩展点为唯一权威源，旧单提供方能力兼容层已移除；内置 / 声明 / 运行期登记统一为宿主托管贡献，新代码直接定义或贡献扩展点（自定义点用 `acme.*` 命名空间）。
6. **前端 runtime 扩展初始化**：索引失败不再永久缓存 Promise；默认最多 3 次退避重试（1s / 2s / 4s），失败后状态 `failed` 并保留 `attempts` / `error`，可调用 `retryRuntimeExtensionsInit()`；需要严格不重试时传 `retryDelaysMs: []`（负数 / 非有限值忽略，超大值钳制到定时器安全上限）；`resetRuntimeExtensionsHost()` 中止在途初始化并清理重试计时器；单扩展失败仍不影响其他扩展。
7. **观测字段**：`sync` 新增 `permission_reload_failed`；`list` / `status` / `health` 保留 `error` 并新增 `error_details: [{source: manager|integrity|host, code, message}]`（`health` 顶层汇总项另带 `package` 字段）；`integrity` 新增 `unavailable`；`sync()` 仍含 `activated` / `reloaded` / `generation` / `permission_generations`。
8. **健康降级标记 `degraded`（三项已实现）**：`health` / `status`（含未知包分支）顶层输出，`list` 条目不含：
   `permission_ledger {active, message, since, failures, last_success_at}`（授权账本读取失败由 `record_grant_ledger_failure`
   标记、成功读取按读前 token 恢复）、`integrity {active, mode: strict|warn|off|unknown, unavailable, mismatch, message}`
   （`active = mode∈{warn,off,unknown} 或 unavailable>0 或 mismatch>0`；`health` 用已计算条目汇总、`status` 复用单包）、
   `worker_isolation {active, configured, effective, available, message}`（`effective=unknown` 或 configured≠off 且
   `effective=none` 时 active；显式 `off` 且 `none` 为 false；`bwrap`/`wrapper` 生效为 false）。`health.ok` 仍只由 problems/errors 决定。

## 六、判据与自检

- 选型自问：要「换全局实现」→ 契约；要「按名消费一个提供方 / 多贡献且互不影响」→ 扩展点；要「单向通知」→ 事件；要「可裁剪」→ 模块；要「可安装、可授权、可验证」→ 包；要「热插拔的轻量运行期能力」→ runtime 能力面；要「表结构与迁移」→ Django app 通道。
- 自检：`python manage.py xadmin module list`（模块声明是否进入清单）、`python manage.py xadmin package validate <dir> --deep`（清单 / 种子 / 前端 / 四向对账）、`python manage.py xadmin runtime health --json`（插件状态 / 完整性 / 隔离 / `error_details`）、`python manage.py doctor`（权限缺口与运行时安全）、`python scripts/check_doc_paths.py`（文档路径可达）。
- 守护测试：`tests/unit/common/test_package_official.py`、`tests/unit/common/test_package_trust.py`、`tests/unit/common/test_module_routes.py`、`tests/unit/common/plugin/test_point_security.py`、`tests/unit/common/plugin/test_extension_points.py`、`tests/unit/common/plugin/test_sandbox_subprocess_hardening.py`、`tests/unit/devtools/test_plugin_runtime_integrity_cache.py`、`tests/unit/system/test_generate_module.py`。
