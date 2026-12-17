# 插件框架已知限制与能力边界

> 本文是插件框架**能力边界与客观限制**的权威收口页：把散落在机制文档里的限制集中登记，便于检索；
> 不重复实现细节。**专项实机验证结论、待决策项与复跑命令**已拆至
> [plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md)（原 §二 / §三 / §四）。
> 机制与上手入口：[plugin-development.md](plugin-development.md)（§二点七 运行时框架与客观限制）、
> [plugin-quickstart.md](plugin-quickstart.md)、[plugin-framework.md](../architecture/plugin-framework.md)（§四 安全边界与已知限制）、
> [plugin-runtime-lifecycle.md](../architecture/plugin-runtime-lifecycle.md)（生命周期 / 沙箱 / 托管流程）；
> 全量签名 / 字段 / 问题码：[plugin-api-reference.md](plugin-api-reference.md)、
> [plugin-api-reference-sandbox.md](plugin-api-reference-sandbox.md)、
> [plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md)、
> [plugin-api-reference-cli.md](plugin-api-reference-cli.md)、
> [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)；
> 决策依据：[ADR-109 插件运行时框架](../adr/ADR-109-plugin-runtime-framework.md)。
>
> 口径：只写**当前真实实现与已登记结论**；已修复项不再列为遗留。本页最近同步：2026-12-17
> （9 个标准扩展点 `stable`、runtime JSON 存储 / 种子、`@xadmin/sdk` 自包含 `.d.ts` 与发布包校验、签名默认策略 `signed-only`；
> 后续补齐：报表 / 运行期自定义通知渠道与 provider / 动态标签、runtime 路由中间件链与动态菜单缓存失效、前端 runtime 页面动态宿主、
> runtime 插件回滚、runtime 扩展 CLI / 上传门户 / 前端管理抽屉、配置 Schema 设置页、subprocess 声明式事件与 `xadmin_host`
> 运行期 Host API（含 `register_menu` / `register_route`）、`xadmin dev up` 一键宿主与 `--isolated-db` / `--container`、
> `xadmin dev clean`、清单 `runtime` 能力声明与 `runtime.seeds`、`xadmin runtime clear-storage`、watcher 规模 / 真实流量实测）。

## 一、能力边界与已知限制

### 1.1 进程内沙箱：超时不能强杀线程

- `inprocess` 模式由**有界 daemon 工作线程池**执行回调（按 `maxConcurrency` 懒扩容，超时任务不会无限增线程；不用非 daemon `ThreadPoolExecutor` 以免拖住退出），`timeoutMs` 到期立即返回超时结果（`SandboxResult`），但 **Python 线程无法强杀**：超时任务后台继续运行至结束才释放并发名额。需硬超时 / 资源隔离用 `subprocess`。
- **DI 容器并发**：全局锁不再包裹工厂调用，改为按 token 的构造锁串行同 token 构造、不同 token 可并发；
  无作用域 `resolve()` 的 `SCOPED` 退化为 transient（需 `create_scope()` 才缓存）。
- 资源限制（`memoryMb` → `RLIMIT_AS`、`cpuSeconds` → `RLIMIT_CPU`）为 **best-effort 且仅 POSIX**：
  设置失败或非 POSIX 平台安静跳过，0 表示不设。
- `inprocess` 模块在 load 阶段由宿主导入，模块顶层副作用在宿主进程执行；沙箱只包回调与受控注册面，
  不受信代码应使用 `subprocess`。设计取舍见 [ADR-109](../adr/ADR-109-plugin-runtime-framework.md) §三。

### 1.2 subprocess 插件：持久 worker 契约与边界

- **进程边界**：插件源码永不导入宿主进程（仅 AST 预检）；入口只调用 `on_load` / `on_enable` /
  `on_disable` / `on_unload` / `handle_hook`，**不调用 `register(ctx)`、不提供宿主 `PluginContext` 对象**。
- **声明式 Host 代理（已实现）**：`on_load` / `on_enable` 可返回
  `{"extensions": [...], "capabilities": [...], "events": [{"event","handler","priority"}]}`（前两项条目字段见 API 参考），
  宿主按清单权限校验后注册**代理**（`extension.register` / `capability.register` / `event.subscribe`）；代理调用经持久
  worker 的 `invoke` 执行入口顶层导出函数，受 `timeoutMs` 约束；`on_disable` / `unload` 逆序撤销（`context.cleanup()`）。
  **运行期 Host API（`xadmin_host`）**：worker 内插件可 `import xadmin_host` 主动调用 `emit_event`（`event.publish`）、
  `register_extension`（`extension.register`）、`provide_capability`（`capability.register`）、`register_menu`
  （`extension.register`，静态菜单贡献）、`register_route`（`route.register`，宿主代理视图：请求转字典 payload 调 worker
  顶层函数，返回 `{status, body, headers, content_type, body_encoding?}`，失败 502 JSON）、`get_config`（`settings.read`）
  与底层 `host_call`；宿主按清单权限校验后执行并回传结果（错误保留 `XADM-PKG-410`），注册随 `context.cleanup()` 撤销；
  同 worker 宿主回调期间重入调用立即失败（防协议错乱 / 死锁）；禁止插件直接 `import common.*`。
  **仍保留的边界**：`register(ctx)` 不调用；参数 / 返回值须 JSON 可序列化；宿主透传的 `context` kw 被丢弃（JSON 协议）；
  事件 handler 收 `{name, payload, version, source}` 字典；路由 handler 为同步 worker 顶层函数、二进制走 base64；
  本地 DI 服务注册面（`provide_service`）不提供（需要时用 `inprocess`；外部函数可经 `PluginContext.execute_remote`，需 `sandbox.spawn`）。
- **状态生命周期**：同一启用周期复用持久 worker 进程与模块对象，跨回调模块级状态保留；`disable` / `unload`
  关闭 worker，再次 `enable` 启动新 worker（新 `pid` / `generation`，模块状态重置，`restarts = generation - 1`）；
  `reload` / `update` 装配新 worker，失败回滚到旧快照 worker。
- **资源与超时**：每次 RPC 受 `timeoutMs` 硬超时约束，POSIX 下按进程组 `SIGKILL`（非 POSIX 仅
  `proc.kill()`，孙进程不保证回收且 `rlimit` 跳过）；`RLIMIT_CPU` 在 worker `load` 时施加、按 **worker 进程累计**
  （不随单次回调重置）。
- **标准输出协议**：worker 把 Python 层 `sys.stdout` 重定向到 stderr，但插件代码**直接写 fd 1**
  （如 `os.write(1, ...)` 或自行重开 stdout）会污染 JSON lines 协议，导致输出非法 JSON / 响应 id 失配；
  宿主会中止并清理该 worker，回调转为失败结果。
- **无回调入口不派生进程**：入口未声明任何子进程回调时沿用不派生 worker 的语义（不启动子进程，
  `PluginStatus.worker` 保持空）。

### 1.3 全文件快照：采集范围与上限

- 热重载 / 热更新前固化旧版本插件根的**全部常规文件**：`.py` 以 `str` 保存，资源（清单 / 配置 / 模板 /
  词条 JSON 等）以 `bytes` 保存；**仅采集常规文件**，跳过 `__pycache__` / `node_modules` / 隐藏项 /
  符号链接 / `.pyc` / `.pyo` 与 `xadmin_plugin_snapshot_*`。
- 上限：单文件 **2 MiB**、总大小 **16 MiB**、最多 **1000 个文件**；超限文件被跳过（不报错）。
- 辅助模块与资源取自**上次成功装载的副本**；快照范围之外的大型二进制、外部依赖或运行时生成物不在回滚
  保障内（应放在插件根之外或保持可重建）。

### 1.4 隔离导入：动态导入残余边界

- 隔离导入通过自定义 `__import__` 拦截 **Python 层 `import` / `from ... import`**：绝对导入优先在
  插件根 / 入口目录解析为私有副本，相对导入在同一私有命名空间解析；不修改全局 `sys.path` / `sys.meta_path`，
  不写 `.pyc`，同名顶层模块不与宿主或其他插件共享 `sys.modules`。
- **残余边界**：插件内显式 `importlib.import_module(...)` 等动态导入仍走宿主标准导入，可能无法解析
  插件辅助模块，或命中宿主同名模块。插件类 / 辅助模块内的导入也需遵循同一私有命名空间规则
  （不要依赖动态导入绕过隔离）。
- 卸载 / 重载 / 失败按前缀清理私有模块；经动态导入命中的宿主模块或宿主侧缓存不在该清理面内。

### 1.5 watcher 与多进程状态文件

- **轮询驱动**：watcher 为后台 daemon 线程，默认 **1 秒**轮询并带 **±10% jitter**
  （`XADMIN_PLUGIN_RUNTIME_WATCH_JITTER`，`0` 关闭；非 inotify），变更生效存在秒级延迟。
- **进程角色门控（已实现）**：`process_role()` 按 `XADMIN_PROCESS_ROLE`（`web` / `worker` / `beat` / `cli` / `test`，
  环境变量优先）或 argv（`celery` / `beat` / `pytest` / `xadmin` 与管理命令）识别角色；仅 `web` 角色执行
  `sync()` + 启动 watcher，`worker` / `beat` / `cli` / `test` 跳过，避免多容器重复托管。
- **跨进程状态锁（已实现）**：`.runtime-state.json` 仍以临时文件 + `fsync` + `os.replace` 原子写，读-改-写经
  `<root>/.runtime-state.lock` 的 `state_lock()`（POSIX `fcntl.flock`）与 `update_state()` 串行化，enable / disable
  在锁内读改写并合并、失败回滚只撤销本次操作的意图，避免并发启停丢更新；无 `fcntl` 平台或锁文件不可创建时安静降级为无锁。
  未知 id 保留、损坏回退空启用列表。
- **DB 控制面 / 代次 / 单写者（已实现）**：`XADMIN_PLUGIN_RUNTIME_STATE_BACKEND` 取 `file` / `db` / `auto`
  （非法回落 `auto`）；`auto` 探测 Django 连接与状态表，可用选 `db` 否则回落 `file`；显式 `db` 不可用抛 `RuntimeError`。
  直接构造 `RuntimePluginHost` 默认 `file`（兼容测试），`get_runtime_host()` / `maybe_start_runtime_watch()` /
  `xadmin runtime` 使用 `auto`。DB 控制面（`devtools/models.py` + `migrations/0001_initial.py`）含
  `RuntimePluginState`（`package_id` 唯一、`enabled`、`generation`，表 `devtools_runtime_plugin_state`）与单例
  `RuntimePluginControl`（`pk=1`、全局 `generation`、`leader_id`、`lease_expires_at`、`state_imported`（BooleanField 默认 `False`），
  表 `devtools_runtime_plugin_control`）；`db_update_state` 在事务内 `select_for_update()` 锁控制面行、按差异更新
  （停用只置 `enabled=False` 不删行）并递增代次，并发写不丢更新；`sync()` 载荷含 `generation` / `state_backend` /
  `state_imported` / `migrated_from_file`（后两项可选）并维护 `applied_generation`，DB 后端 `reload_changed()`
  在无文件变化时检测 `db_generation() != applied_generation` 并 `sync()` 收敛，`list` / `status` 使用 DB 期望状态。
  **文件→DB 自动导入**：`import_file_state(root, *, force=False)` / `ensure_file_state_imported(root)` 在 DB 控制面首次使用时
  一次性把 `.runtime-state.json` 启用意图导入状态行（`select_for_update` + `state_imported` 标记；DB 已有状态行且非 `force`
  不覆盖；文件缺失 / 损坏只置标记不递增代次；仅导入到非空启用列表或 `force` 覆盖时递增全局代次）；`sync()` 在 DB 后端先确保导入。
  **单写者租约锁**：`control_plane_lock(owner, lease_seconds=300, timeout=10.0, required=False, renew_interval=None)`
  基于控制行租约（仅获取 / 释放 / 续租短事务持行锁，同线程同 owner 可重入；忙时 `ControlPlaneBusyError`，问题码沿用
  `XADM-PKG-409`；DB 不可用默认降级 no-op，`required=True` 抛错）；`lease_seconds` 支持小数秒（下限 `0.05`）；
  获取成功后启动 daemon 线程 `xadmin-plugin-runtime-lease-renewer` 周期性续租（间隔缺省 `max(lease_seconds/3, 0.05)`），
  短事务内仅当 `leader_id == owner` 且未过期时刷新 `lease_expires_at`；退出 stop + join 并仅释放自己的租约；线程关闭自己创建的 DB 连接。
  接入 `install_archive` / `upgrade_archive`、`package install|upgrade|remove|purge`（非 dry-run；dry-run 不取锁），忙时返回结构化 409。
- **批量状态查询（已实现）**：`db_enabled_map()` 单次 `values_list("package_id", "enabled")` 返回全部启用映射；
  `RuntimePluginHost._enabled_ids_locked()`（file 读文件、db 走 `db_enabled_map` 过滤启用项）供 `_list_plugins_locked` /
  `status` 使用，移除逐插件查询。
- **已知边界**：进程退出 / 强杀后租约到期自动失效，其他写者可接管；续租线程异常只告警并继续下一轮，不保证无限续租；
  DB 已有状态行时文件意图不覆盖（`force=True` 才重导）；非 POSIX 无文件跨进程锁。
- **持久化审计（已实现）**：生命周期转换与 enable / disable / reload、install / upgrade 写入 `OperationLog`
  （`module="plugin:lifecycle"`，经 `devtools/services/plugin_audit.py`）；审计是旁路，无库 / 未迁移 / 写入失败只告警不阻断。
- **已验证范围**：单进程 1 秒轮询 120 秒、3 进程共享根 60 秒（`cycles=1032`、0 失败、全部收敛、无泄漏）；
  100 插件 / 1101 文件 20 秒（`polls=270`、轮询均值 20.7ms、CPU 28.27%、内存峰值 167MB、模块增长 0、单插件热更新收敛
  83.7ms）与真实 HTTP 同进程流量 25 秒 / 6 线程 / 102066 请求（0 5xx、0 连接错误、p95 2.6ms、热更新收敛约 1.07s、
  日志无异常）；DB 控制面 / 单写者锁多容器实机联调。**未验证 / 边界**：天级连续驻留、多 worker / ASGI 生产形态；
  热更新 teardown→assembly 非原子，重载窗口内存在极短 404（实测 6/102066 均在窗口内）；轮询成本随文件数线性增长。
  复跑命令见 [plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md)。

### 1.6 前端 runtime 扩展：取消与词条边界

- **动态 `import()` 不可中断**：浏览器对动态 `import()` 的 Promise 无中止能力；取消采用**竞速丢弃结果**
  （永不 resolve 的 `loadModule` 取消后立即结束且不堵塞后续队列，被放弃任务的 rejection 被吸收）。
- **样式 `<link>` 不可 abort**：只有校验和 / 清单 / 词条等 `fetch` 请求经 `AbortController` +
  `AbortSignal` 中止；注入的 `<link rel="stylesheet">` 本身无法中断加载，取消 / 卸载时按代次丢弃并移除标记样式。
- **无 `AbortController` 环境**：取消作用域降级为空操作，退回**按代次丢弃结果**（不中止在途请求）。
- **词条同步**：默认**单阶段 5000ms 超时**（`DEFAULT_RUNTIME_EXTENSION_LOCALE_TIMEOUT_MS`，可用
  `options.timeoutMs` 覆盖）；任一语言失败 / 超时 / 冲突只告警并保留旧词条。
- **提交后的词条阶段失败**：重载时扩展本体（注册 / 样式 / 已加载表）提交成功后才同步词条；若词条阶段
  取消或超时，**新版本保持加载、旧词条保留**（不因词条阶段失败回滚扩展本体），重载调用返回取消结果。
- **宿主版本与开关语义**：`hostVersion` 默认改为构建注入 `__XADMIN_HOST_VERSION__`（`XADMIN_HOST_VERSION` 环境变量优先，
  其次 `package.json` 的 `version`；单测 / 非 Vite 环境回退 `VITE_APP_VERSION` 再 `"0.0.0"`），不再硬编码版本号；
  `VITE_RUNTIME_EXTENSIONS` 语义为**默认开启**，仅显式 `"0"` / `"false"` 关闭，`main.ts` 与共享运行时注入共用同一判定。
- **页面贡献与动态宿主（已实现 `pages` 热更新 / 卸载回退）**：`ExtensionDefinition.pages` 键匹配 `^[a-z0-9][a-z0-9_./:-]*$` 且不含 `..`
  （拒绝空串、前导 `/`、`?`、`#`、大写、空白、路径穿越），值为组件对象或异步 loader；`getRegisteredPage` 精确匹配优先、
  再归一化匹配（去 `@/`、前导 `/`、`src/` 前缀、`.vue/.tsx/.ts/.jsx/.js` 后缀、尾部 `/index`）；动态路由叶子菜单静态
  `src/views` / `src/extensions` 未命中时挂载稳定动态宿主组件（按 `component` 响应式读取扩展注册表）：
  路由构建后才注册的页面自动渲染、runtime 扩展重载后自动切到新组件、卸载后回退兜底提示（与 `MissingRoutePage` 同文案）；
  异步 loader 以代次守卫丢弃迟到结果，加载失败告警并回退；构建时未命中仍 `console.error` 一次诊断。
  **已知边界**：函数值按异步 loader 处理，函数组件建议 `defineComponent` 包裹；loader 加载期间渲染空占位。

### 1.7 配置 Schema：覆盖范围与命名约束

- **前后端覆盖**：8 个声明 `config_keys` 的官方包已提供 `settings.schema.json`（合计 68 键），配套
  `xadmin package validate` / `show` / `settings [<id>] [--json]` 校验与只读诊断，以及
  `system.contracts.read_package_setting` / `save_package_setting` 读写服务；前端「系统配置 → 插件配置」抽屉按
  Schema 自动渲染表单（类型 / 默认值 / 枚举 / 密钥掩码 / 需重启标记），经
  `GET /api/system/config/system/package-schemas` 与 `POST /api/system/config/system/package-settings` 读写
  （复用缓存 / 加密链；写接口按 `parent_fallback_action` 口径，需显式授权或父级 create 权限，未新增独立菜单）。
  其余 10 个未声明 `config_keys` 的官方包不提供 Schema，配置继续走既有 `Setting` / `SysConfig` 机制
  （详见 [kernel-package.md](../architecture/kernel-package.md) §五）。
- **存量键不重命名 / 不迁移**：存量扁平配置键（如 `FILE_UPLOAD_SIZE`）不重命名、不迁移数据库行，Schema
  直接映射原键；新增配置键按 `<package>.<module>.<key>` 点分命名，落到存量存储键时用 `configKey` 别名映射。
- **敏感键登记**：新点分敏感键需登记进 `SENSITIVE_SETTING_KEYS`（与 `secret` / 存储加密链路一致）才走
  敏感键加密 / 掩码链路；敏感键注册表有全量守护测试。
- **`requiresRestart` 当前全部为 `false`**：所有键均经 `SysConfig` 缓存与存储委托指纹动态生效。

### 1.8 独立分发：`xadmin-cli` 与 `@xadmin/sdk`

- **`xadmin-cli`**：独立 wheel 已可构建安装（`uv build --package xadmin-cli`），提供 `xadmin` console script
  （`xadmin_cli.entrypoint:main`）与 `python -m xadmin_cli` 等价入口；实现仍在 `xadmin-devtools`。
  容器镜像的 `PYTHONPATH` 已包含 `packages/xadmin-cli`（`Dockerfile` ENV 与 `entrypoint.sh` 同口径）：
  **已发布容器镜像需重建后，裸 `docker exec` 才带新的 ENV**；开发容器经源码挂载 + entrypoint 启动时
  重启容器即可生效（不必重建镜像）。
- **`@xadmin/sdk`**：独立包可构建（`pnpm build:sdk` / `pnpm build:sdk:bundle` 输出 `dist-bundle/` 的 `index.js` + `style.css` +
  自包含 `index.d.ts`，仅外置共享运行时裸模块说明符；`scripts/verify-sdk-package.mjs` + `pnpm verify:sdk:package` 校验发布包；
  `pnpm publish:sdk` 默认 dry-run、`--publish` 需 `NPM_TOKEN`/`NODE_AUTH_TOKEN` 与 registry / 包名归属）。**边界**：实际
  `npm publish` 仍需外部凭据与 `@xadmin/sdk` 包名归属确认；bundle 约 4.35 MB + 223 KB 样式需评估分发成本；宿主复杂组件类型为简化声明。
- **runtime 扩展构建工具**：`pnpm build:runtime-extension <source-dir> --out <out-dir> [--version x.y.z] [--minify]
  [--sign-key <pem>] [--key-id <id>] [--json]` 输出 `<out-dir>/<id>/<version>/` 的 `xadmin.extension.json` / `entry.js` /
  `style.css` / `locales/*.json`；`entry` 重写为 `entry.js`、`files` 重算 SHA-256（剔除旧 `files` / `signature`）；共享运行时与
  `@/` / `@build/` 外置，相对导入打包；支持 `.ts/.tsx/.js/.jsx/.vue`（`.vue` 依赖已安装 `@vitejs/plugin-vue`）；`--sign-key`
  Ed25519 PKCS8 PEM 签名与宿主 `extensions_trust.canonical_signature_payload` 逐字节一致（已与 Python `cryptography` 交叉验证）。
- **runtime 扩展发布 / 托管（已实现）**：CLI `xadmin extension list|verify|install|remove|pack|publish`（`--dir` 默认
  `<BASE_DIR>/extensions`；`verify` 校验清单 / 安全路径 / `files` SHA-256 / 未声明文件 / 符号链接 / Ed25519 签名策略；
  `install` 原子落位，同版本冲突需 `--force`；`pack` 打 zip；`publish <built-dir> --url <host> --token <t>` 上传）；
  HTTP 管理端点 `GET /api/xadmin/extensions-admin`、`POST .../install`（multipart zip，复用上传上限 / 解包安全校验 /
  验签与原子安装）、`POST .../remove`，权限点 `list|install|remove:ExtensionAdmin` 挂在 `SystemCodeGen` 页面下；
  前端「代码生成 → 扩展管理」抽屉（`ExtensionAdminPanel`）提供列表 / zip 上传安装（可选 `force`）/ 移除。
  **边界**：公开索引仍由 `<BASE_DIR>/extensions` 目录扫描维护。
- **`xadmin dev init` / `dev up` / `dev clean`（已实现）**：`dev init [--dir] [--force] [--preset] [--json]` 生成最小工作区；
  `dev up [--dir] [--port 8896] [--host] [--with-demo] [--no-serve] [--dry-run] [--isolated-db] [--db-name]
  [--container] [--container-image] [--container-network] [--container-name] [--json]` 自动补齐工作区 →
  （`--isolated-db` 独立库 `xadmin_dev_<8位sha1>`，仅 PostgreSQL）→ `migrate` → `load_init_json` → 可选 `seed_demo_all`
  （演示账号 `admin/admin123`）→ 本地子进程或 `--container`（默认镜像 `xadmin-server:latest`、自动探测 `xadmin-server_net`、
  挂载源码与工作区、注入运行时目录 / 角色 / 独立库覆盖，`docker stop -t 5` 优雅停止）启动宿主；
  `dev clean [--dir] [--db-name] [--confirm <db_name>] [--dry-run] [--json]` 删除独立开发库（缺确认 `XADM-PKG-407`，
  不存在幂等）。**边界**：独立库不自动清理（需显式 `dev clean`）；容器模式需 Docker CLI 且容器可访问宿主 DB/Redis
  （同网络或 `host.docker.internal`）。
- **runtime 扩展贡献面**：runtime bundle 可注册扩展定义 / 贡献（`inputRenderers` / `shellSlots` / `extensionPoints`）、
  样式 / 词条与 **`pages` 页面贡献**（动态路由静态页未命中时按 `component` 动态宿主渲染，支持热更新 / 卸载回退，边界见 §1.6）。

### 1.9 进程级状态与卸载清理边界

- 多进程共享根的状态文件经 `.runtime-state.lock` 串行化读改写（无 `fcntl` 降级无锁，§1.5）；可选 DB 控制面
  （`XADMIN_PLUGIN_RUNTIME_STATE_BACKEND=file/db/auto`）提供期望状态、全局代次与租约单写者锁（含文件→DB 自动导入、
  租约后台续租与批量状态查询；边界见 §1.5）；持久 worker 的模块状态是**单 worker 进程级**的，不跨进程共享（§1.2）。
- 导入私有模块在卸载 / 重载 / 失败时按前缀清理（§1.4）；私有命名空间之外（`importlib` 动态导入、宿主缓存）
  不自动回收。快照临时目录在成功切换 / 卸载时清理，重复失败不泄漏。
- 生命周期并发锁（`lifecycle_locks.py`）：全局短锁只保护记录表 / 状态提交 / 审计回调，**不在持锁时执行插件回调或
  生命周期通知**；每插件独立 `RLock` 串行同插件操作，不同插件互不阻塞（见架构文档 §3.1）。
- **runtime JSON 存储卸载清理**：`context.cleanup()` 与插件卸载**默认不清 `RuntimePluginRecord`**；需要清空时显式调用
  `storage.clear(collection)` 或由宿主按策略清理（§1.12）。

### 1.10 信任模型、扩展点成熟度与统一门面

- **宿主信任模型（已实现）**：清单自声明的 `kind: "official"` 不再授予 `*`；信任等级由宿主 `TrustResolver` 判定
  （`builtin` / `verified` / `unverified`），仅 `builtin` 或 `allow_all=True` 授予 `*`，其余仅清单 `permissions` +
  宿主 `trusted_permissions`。默认解析器扫描 `settings.PROJECT_DIR` 下官方清单（`*/xadmin.json`、
  `packages/*/*/xadmin.json`），支持环境变量 `XADMIN_OFFICIAL_PACKAGES`（逗号分隔）追加官方 id；`verified_ids` /
  `official_ids` / `official_paths` 可注入。元数据保留 `kind` / `claimed_kind` / `trust_level` 留痕。
- **扩展点成熟度（9 个标准点全部 `stable`）**：`ExtensionPointSpec.stability` 取 `stable` / `experimental` / `internal`
  （自定义点默认 `experimental`，非法值 `invalid_stability`）；`STABLE_EXTENSION_POINTS` 现为全部 9 个标准点，宿主真实消费点
  均已接线并带守护测试：
  - `core.lifecycle.hook`（`common.core.plugin.lifecycle_events`）；
  - `core.search.provider`（`system.search.run_global_search`）；
  - `core.menu.provider`（`UserRoutesAPIView`，并入路由指纹；缓存键拼接扩展点注册表修订号，贡献注册 / 卸载即换键）；
  - `core.approval.biz_renderer`（`approval.services.approval_flow.biz.biz_summary`；能力注册表 `RENDERERS.get(biz_type)`
    为空时按 `metadata["biz_type"]` 精确过滤回退，`provider(instance, context={"biz_type": biz_type})`；异常隔离、非 dict 跳过、无有效贡献 `_missing`）；
  - `core.http.interceptor`（`server/middleware.py::RuntimePluginHttpInterceptorMiddleware`，位于 `AuthenticationMiddleware` 之后、
    `RuntimePluginRouteMiddleware` 之前；无贡献零开销旁路；request 阶段 `call(HTTP_INTERCEPTOR_POINT, request, context={"phase":"request","response":None})`
    首个 `HttpResponse` 短路；response 阶段 `context={"phase":"response","response":response}` 可原地改或返回新 `HttpResponse` 替换；
    异常隔离；sync / async 双模）；
  - `core.auth.policy`（`common/core/permission.py::IsAuthenticated.has_permission` 在 PAT scope 后、超管 / 白名单出口前调用
    `_check_auth_policy`；`provider(subject, action, resource, context=None) -> bool | None`；任一贡献返回 `False` / 字符串 `"deny"`
    （大小写不敏感）即 `PermissionDenied`（**超管同样生效**）；`True` / `"allow"` / `None` / `"abstain"` 放行；无贡献零额外行为；异常隔离）；
  - `core.data.export_formatter`（`streaming.py` 的 `find_export_formatter` / `resolve_export_formatter` / `render_custom_export_response`；
    `export_data` 在 `type` 非 `xlsx/csv` 时匹配贡献——`metadata.format` 优先、缺省 `contribution_id`，格式名 `^[a-z0-9][a-z0-9_-]{0,31}$`，
    priority 降序取首个；`provider(dataset, options=None, context=None)`，`dataset` 含 `queryset` / `rows` / `fields` / `titles` / `model` / `request`；
    返回 `bytes` / `bytearray`、文件对象（`read` → `FileResponse`）或字节迭代器（`StreamingHttpResponse`）；`metadata.mime` 缺省
    `application/octet-stream`、`metadata.suffix` 缺省格式名并净化；provider 异常返回 HTTP 400 JSON（`code=1001`，不暴露异常原文）；
    `task/services/_export.py` 的 `mime_type_for` / `export_file_suffix` 从扩展点 metadata 推导，`run_async_export` 兼容非流式 `HttpResponse`；
    xlsx / csv 链路与 OpenAPI `enum:["xlsx","csv"]` 保持不变）；
  - `core.ai.action`（`ai_registry.action_specs()` 每次实时叠加贡献，基础发现迁到 `@lru_cache` 的 `_base_action_specs()`，卸载即生效；
    metadata `key`（缺省 contribution_id）/ `label` / `description` / `params`（默认校验 `required` / `const`）/ `modules` / `required_visits` /
    `requires_approval` / `available` / `catalog` / `validate`；`provider(params, context=None) -> dict(ok, detail?, data?)`，context 含
    `user` / `key` / `contribution_id`；与声明 / 运行期登记 key 冲突 fail-fast（`ImproperlyConfigured`）；provider 异常隔离为可读失败；
    非映射 / 无 `ok` 不静默成功；`reset_action_specs_cache` 清 `_base_action_specs`）；
  - `core.notification.channel`（`ChannelSpec` 扩展 `label` / `plugin`；`all_channel_specs()` 合并内置 + 运行期登记 + 扩展点贡献；
    贡献 metadata 含 `code` / `label` / `renderer` / `html` / `account_field` / `enable_setting` / `user_selectable`；`PluginBackend(str)` +
    `resolve_backend` / `all_backend_codes` / `html_message_backends` 统一消费，`send_msg` / `send_test_msg` / 报表 `_deliver_im` 动态解析；
    报表渠道 `report_notify_channel_codes()` 内置四渠道 + 非内置且 `user_selectable=True` 渠道，`report_im_channel_codes()` 同口径
    追加 IM 子集，`report_notify_channel_labels()` 下发展示名（`/reports/choices` 的 `choices_dict` 含 `notify_channel_labels`）；
    `register_backend_msg` 接受内置枚举与合法 code。**运行期自定义渠道**：`register_channel(spec, provider=...)` /
    `register_channel_provider` 支持符合 `^[a-z][a-z0-9_]*$` 的非枚举 code（不扩 `BACKEND` 枚举，冲突 fail-fast），
    provider 契约同扩展点（`provider(notice, context=None)`，`context.contribution_id="runtime"`）；解析顺序扩展点贡献优先 →
    运行期 provider → 均无告警跳过（不抛 500）；注册表为进程级内存态，多进程 / 重启需各自重新注册。
    **限制**：订阅渠道选项来自 `/backends` 接口；前端报表表单 / 投递计划已消费 `notify_channel_labels`（内置渠道仍走 i18n 文案），
    通知渠道出站配置页（`SettingChannel`）仍只覆盖内置渠道。
- **统一门面（已实现）**：`ExtensionHub` / `get_extension_hub()` 统一 `call` / `call_first` / `chain` / `call_contribution` / `register` /
  `unregister` / `provide_capability` / `get_capability` / `describe`，可选 `sandbox_manager` 作默认执行器；
  `call_contribution(point_id, contribution_id, *args, context=None, executor=None, **kwargs)` 按贡献定向调用（未登记返回 `None`，
  异常不吞由调用方隔离）；`STABLE_EXTENSION_POINTS`（现为全部 9 个标准点）与 `ExtensionHub` 已从 `xadmin.sdk` / `common.plugin_sdk` 导出。
- **runtime 路由 / 菜单注册（双轨统一部分进展）**：`common/core/plugin/routes.py` 提供线程安全、进程级单例 `RuntimeRouteRegistry`
  （`get_runtime_route_registry()` / `reset_runtime_routes()`）；`PluginContext.register_route`（权限 `route.register`，
  `ROUTE_REGISTER` 加入 `KNOWN_PERMISSIONS`）登记进程内路由（非空正则、`re.match` 语义、按注册顺序首个匹配、同
  `(pattern, methods)` 冲突抛 `RuntimeRouteError`、`replace=True` 替换；handler 支持 callable 或 DRF `APIView` 类 / `as_view()`），
  `register_menu` / `register_menu_provider` 登记 `core.menu.provider` 贡献（权限 `extension.register`，校验非空 `path` + mapping `meta`，
  自动分配 `<package_id>.menu[.N]` id）。`RuntimePluginRouteMiddleware` 挂在 `ApiLoggingMiddleware` 之后、`EndMiddleware`
  之前（外层仍有 `AuthenticationMiddleware` / `RuntimePluginHttpInterceptorMiddleware` / 会话 / 消息 / CSP / API 日志；
  sync / async 双模、无路由零开销旁路；命中时类视图 `as_view()`、callable 传 `**kwargs`，响应须 `HttpResponse`，
  未渲染 DRF `Response` 调 `render()`，不吞异常，响应会经过外层 CSP / X-Frame-Options / API 日志等响应阶段）。
  **边界**：`inprocess` 可 `register_route` / `register_menu`；`subprocess` 经声明式或 `xadmin_host.register_menu` /
  `register_route`（worker 顶层函数代理）注册；不经 Django URL 解析与 view 中间件，CSRF `process_view` 不作用于 runtime 路由；
  注册表为进程内单例，多 worker 各自加载插件注册；runtime 插件仍不支持 Django 模型 / 迁移（仍走 Django-app 安装形态；
  无迁移持久化用 `context.storage`，种子用清单 `runtime.seeds`）。清单可选 `runtime` 段声明 `capabilities`（`routes` / `menus` /
  `storage` / `extensions` / `capabilities` / `events` / `i18n` / `hooks` / `frontend`）、`seeds` 与 `requiresRestart`；
  声明 `models` / `migrations` 报 `XADM-PKG-102` 并提示改用 Django-app 形态；宿主列表 / 状态载荷输出 `runtime_capabilities` 与
  `requires_restart`（显式声明或 `backend.apps` 非空）。
- **后端插件 i18n（已实现轻量 JSON 命名空间）**：`common/core/package/i18n.py` 读取包根 `locales/<lang>.json`（嵌套 dict 展平点分 key，
  叶子 `str/int/float/bool` 转 str，其余跳过告警；非法 JSON / 非对象 / 读取失败告警跳过）；`PackageTranslator` 延迟加载 + `RLock` +
  `reload()` / `translate` / `has_key` / `catalog`；语言解析 显式 `language`（精确归一化 → 主语言前缀）→ Django `get_language()` →
  `default_language` → `en` → `zh` → 首个可用；缺失回退 `default` / `key`；导入期不读 Django settings。`PluginContext.translate`
  延迟创建并缓存 `PackageTranslator(self.root)`（`_lock` 保护、翻译在锁外；无 root 返回 `default` / `key`；无需额外权限，`cleanup()`
  不清缓存）。**边界**：仅 JSON，不支持 YAML / `.po`，与宿主 gettext 独立。

### 1.11 第三方深度校验与归属查询（已实现）

- **`xadmin package validate <path> --deep`**：仅单包路径执行深度校验，问题合并进 `problems`，payload 增加
  `deep: true`；非 `--deep` 行为不变；**注册表模式（省略路径）跳过深度校验**（官方包会 import 宿主内部模块）。
  示例 / 模板（`examples/plugins/xadmin-demo-plugin`、`xadmin-runtime-plugin`、`examples/plugin-templates/{fullstack,backend,widget,adapter}`）
  `validate --deep` 均 0 问题。
  - `XADM-PKG-501`（导入边界 / 源码语法错误）：AST 扫描包根 `.py`，跳过 `tests` / `migrations` / `__pycache__` /
    `node_modules` / `dist` / `build` / 隐藏目录；模块级 import 禁止宿主 app 顶层 `system`、`identity`、`file`、`audit`、
    `task`、`dataset`、`approval`、`ai`、`message`、`notifications`、`mfa`、`captcha`、`settings`、`integrations`、`devtools`
    与 `common.core.*` 内部路径（允许 `xadmin.sdk`、`common.plugin_sdk`、`common.core.modules`）；相对导入放行；
    **函数 / 类内延迟导入豁免**。
  - `XADM-PKG-502`（种子 / 权限点对账）：种子目录存在、`manifest.json` / `menu.json` / `menumeta.json` 合法 JSON、
    `menu.json` 数组字段完整 / `name` 唯一 / 权限点 `path` 非空；模块声明的 `menus` 须在种子或平台 `loadjson/menu.json` 中存在。
  - `XADM-PKG-503`（前端贡献 / 词条）：`frontend.extensions` 目录存在须含源码文件；`locales` 下
    `zh-CN.yaml ↔ en.yaml` 成对、YAML 可解析、嵌套键集合对称；纯后端包不报错。
- **`xadmin package check [--host <ver>] [--json]`**：对 `discover_package_records()` 调
  `validate_package_registry(records, host_version=target)`，载荷 `{ok, host, checked, registered, problems}`，有问题退出码 `1`。
- **`xadmin package why <name> [--json]`**：按 package id / app label / module id / permission / 路由 / ws / tasks / menus
  子串 / contracts 匹配，载荷 `{ok, query, count, matches:[{package,version,kind,id,detail}]}`；未命中沿用 `show` / `settings`
  风格 `ok=false, count=0, problems=[XADM-PKG-301]`、退出码 `1`。
- **已知边界**：深度校验只读包内文件，不解析动态导入 / 延迟导入语义（按豁免放行）；跨仓前端文件不做定位（只校验包内
  `locales` 与扩展目录）；注册表模式不深度校验。
- **第三方构建与脚手架工具（已实现，详见 §1.8）**：`pnpm build:runtime-extension`（runtime 扩展产物 + 可选 Ed25519 签名）、
  `pnpm build:sdk:bundle`（`@xadmin/sdk` 自包含 bundle + 自包含 `index.d.ts`）、`pnpm verify:sdk:package`、
  `pnpm publish:sdk`（`scripts/publish-sdk.mjs`：默认 dry-run 预演、`--publish` 需 `NPM_TOKEN`/`NODE_AUTH_TOKEN` 与
  registry / 包名归属，token 不落日志）、`xadmin dev init` 与 `xadmin dev up`（一键本地宿主）；
  实际 `npm publish` 仍受外部 registry 凭据与包名归属约束；独立容器化 / 独立开发库宿主未提供。

### 1.12 runtime 插件 JSON 存储与声明式种子

- **定位**：`common/core/plugin/storage.py` 为 runtime 插件提供按 `(package_id, collection, key)` 隔离的 JSON 记录存储与
  幂等种子。`context.storage` 暴露 `PluginStorage`（`get` / `list` / `set` / `delete` / `clear` / `seed`，读 `data.read` /
  写 `data.write`，缺权限 `XADM-PKG-410`；`collection` ≤128、`key` ≤255、`data` dict 且可 JSON 序列化）；`seed` 幂等灌入。
- **声明式种子（清单 `runtime.seeds`）**：数组条目 `{collection, file, keyField?="key", overwrite?=false}`（`file` 为包内安全
  相对路径；未知键 / 非法值报 `XADM-PKG-102`）；`load_declared_seeds()` 在 `load` / `enable` / 热更新 / 回滚回调前按声明顺序灌入
  （宿主受信操作，不要求 `data.write`；缺文件 / 坏 JSON 使加载失败；重复 enable 幂等）。
- **后端**：`StorageBackend` ABC + 默认 `InMemoryStorageBackend`；`get_storage_backend()` / `register_storage_backend()` /
  `reset_storage_backend()`；`clear_package` / `count_package`（`collection=None` 表示全部集合）。Django ORM 后端
  `DjangoPluginStorageBackend` 基于 `RuntimePluginRecord`（表 `devtools_runtime_plugin_record`，迁移
  `devtools/migrations/0002_runtimepluginrecord.py`），`DevtoolsConfig.ready()` 幂等注册。
- **清理**：`context.cleanup()` 与卸载默认不清数据；显式清理用 `storage.clear(collection)` 或 CLI
  `xadmin runtime clear-storage <id> [--collection <c>] [--confirm <id>] [--dry-run] [--json]`（缺确认 `XADM-PKG-407`，
  目录不存在也可清；审计 `clear-storage`）。**边界**：Django 模型 / 迁移仍走 installed 形态（无模型关系 / 迁移语义）。

### 1.13 runtime 插件回滚与历史版本

- 归档安装 / 升级成功时旧版本保留到 `<root>/.history/<package_id>/<时间戳-版本>/`（隐藏目录，不参与插件扫描 / 快照，
  每个插件保留最近 2 份）。
- `RuntimePluginHost.rollback(package_id)`（CLI：`xadmin runtime rollback <id> [--dir] [--json]`；HTTP：
  `POST /api/xadmin/plugins/<id>/rollback`，权限点 `rollback:SystemCodeGen`）把最新历史版本换回 `<root>/<package_id>` 并
  `sync()` 重载（保留启用状态；同步失败尝试换回原版本并返回 `XADM-PKG-409`）；未知插件 `XADM-PKG-301`，无历史版本
  `XADM-PKG-409`；动作经 `plugin_audit` 写审计（`action="rollback"`）。最近两份历史之间可来回切换。

### 1.14 收尾客观边界（统一登记）

- `@xadmin/sdk` 公网 npm 发布需外部 registry 凭据与包名归属（离线端到端已覆盖）。
- 天级 soak、多 worker（ASGI / gunicorn）、跨主机多节点、干净 Linux 安装升级、下一个 web 镜像发布属发版 / CI / 环境门禁。
- 热更新 teardown→assembly 非原子，重载窗口内存在极短 404（实测 6/102066 均在窗口内）；subprocess 路由 handler 仅同步
  worker 顶层函数、二进制走 base64。
- runtime 插件 Django 模型 / 迁移仍走 Django-app 形态（无迁移持久化由 JSON 存储 + `runtime.seeds` + `clear-storage` 闭环）。

## 二、相关文档与维护约定

- 专项验证结论、待决策项与复跑命令：[plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md)。
- 机制与边界原文：[plugin-development.md](plugin-development.md)（§二点七「客观限制」表）、
  [plugin-framework.md](../architecture/plugin-framework.md)（§四「安全边界与已知限制」）、
  [plugin-runtime-lifecycle.md](../architecture/plugin-runtime-lifecycle.md)。
- 参考页：[plugin-api-reference.md](plugin-api-reference.md)、
  [plugin-api-reference-sandbox.md](plugin-api-reference-sandbox.md)、
  [plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md)（隔离导入 / 持久 worker / 快照 / JSON 存储）、
  [plugin-api-reference-cli.md](plugin-api-reference-cli.md)（watcher 浸泡脚本与参数）、
  [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)（取消语义 / 词条超时 / 自包含类型与发布包校验）。
- 内核包与配置 Schema：[kernel-package.md](../architecture/kernel-package.md) §五。
- 决策记录：[ADR-109](../adr/ADR-109-plugin-runtime-framework.md)（触发条件含跨进程共享状态、强制终止
  线程原生沙箱、公网插件市场 / 远程签名信任升级）。
- 维护约定：边界行为或实现变化时同步更新本页与上列文档；专项验证复跑后更新验证页的结论与日期，
  已关闭的待办从验证页移除（不保留过期条目）；**后续新增内容需注意单篇 40 KB 文档预算**（`check_doc_size.py`），
  接近上限时优先拆分或精简冗余表述。
