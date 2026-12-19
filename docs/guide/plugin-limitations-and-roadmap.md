# 插件框架已知限制与能力边界

> 插件框架**能力边界与客观限制**的权威收口页，不重复机制细节。实机验证、待决策项与复跑命令见
> [plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md)；机制 / 上手见
> [plugin-development.md](plugin-development.md)（§二点七）、[plugin-quickstart.md](plugin-quickstart.md)、
> [plugin-framework.md](../architecture/plugin-framework.md)（§四）、[plugin-runtime-lifecycle.md](../architecture/plugin-runtime-lifecycle.md)
> 与 [ADR-109](../adr/ADR-109-plugin-runtime-framework.md)；全量签名 / 字段 / 问题码见
> [plugin-api-reference.md](plugin-api-reference.md)、[plugin-api-reference-sandbox.md](plugin-api-reference-sandbox.md)、
> [plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md)、[plugin-api-reference-cli.md](plugin-api-reference-cli.md)、
> [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)。
>
> 口径：只写**当前真实实现与已登记结论**，已修复项不再列为遗留。最近同步：2026-12-19（标准扩展点 `execution` /
> 熔断、路由权限、`@xadmin-io/sdk` 自包含类型、签名 `signed-only`、`xadmin dev up`、`fullstack-runtime`、worker `auto`/bwrap、
> 本地完整性、授权代次、制品强收敛、outbox/DLQ、深度校验与 SBOM；远程实机见远程验证页）。

## 一、能力边界与已知限制

### 1.1 进程内沙箱：超时不能强杀线程

- `inprocess` 模式由**有界 daemon 工作线程池**执行回调（按 `maxConcurrency` 懒扩容，硬上限 64；不用非 daemon `ThreadPoolExecutor` 以免拖住退出），`timeoutMs` 到期立即返回超时结果并**当场归还并发名额**，但 **Python 线程无法强杀**：后台任务继续运行至自然结束。需硬超时 / 资源隔离用 `subprocess`；任意 `BaseException`（含 `SystemExit`）归一化为失败结果。
- **DI 容器并发**：全局锁不再包裹工厂调用，改为按 token 的构造锁串行同 token 构造、不同 token 可并发；
  无作用域 `resolve()` 的 `SCOPED` 退化为 transient（需 `create_scope()` 才缓存）。
- 资源限制（`memoryMb` → `RLIMIT_AS`、`cpuSeconds` → `RLIMIT_CPU`）为 **best-effort 且仅 POSIX**：
  设置失败或非 POSIX 平台安静跳过，0 表示不设。
- `inprocess` 模块在 load 阶段由宿主导入，模块顶层副作用在宿主进程执行；沙箱只包回调与受控注册面，
  不受信代码应使用 `subprocess`。设计取舍见 [ADR-109](../adr/ADR-109-plugin-runtime-framework.md) §三。
- **统一执行器与应急旁路**：`ExtensionHub` 默认懒获取 `get_sandbox_manager()` 作执行器（按 `metadata["execution"]` 构造策略、9 个标准点均已声明、缺省 5000ms、`inline` 直连、贡献级熔断、≥1000ms 慢调用告警；贡献卸载 / 替换清理执行状态）；`XADMIN_DISABLED_EXTENSION_POINTS` 应急旁路禁用点（`call` 空报告、`call_first` 返回 `default`、`chain` 返回 `(initial, 空报告)`、`call_contribution` 返回 `None`）。

### 1.2 subprocess 插件：持久 worker 契约与边界

- **进程边界**：插件源码永不导入宿主进程（仅 AST 预检）；入口只调用 `on_load` / `on_enable` /
  `on_disable` / `on_unload` / `on_activate` / `on_deactivate` / `handle_hook`，**不调用 `register(ctx)`、不提供宿主 `PluginContext` 对象**。
- **声明式 Host 代理（已实现）**：`on_load` / `on_enable` 可返回 `{"extensions","capabilities","events"}` 声明，宿主按清单权限校验后注册**代理**（`extension.register` / `capability.register` / `event.subscribe`），调用经持久 worker `invoke` 执行入口顶层函数；`on_disable` / `unload` 逆序撤销。
  **运行期 Host API（`xadmin_host`）**：worker 内可 `import xadmin_host` 调用 `emit_event`、`register_extension`、`provide_capability`、`register_menu`（`core.menu.provider` 敏感点，受 opt-in 校验）、`register_route`（强制宿主保留前缀，失败 502 JSON）、`get_config` 与 `host_call`；权限校验后执行，注册随 `cleanup()` 撤销；重入调用立即失败；禁止直接 `import common.*`。
  **仍保留的边界**：`register(ctx)` 不调用；参数 / 返回值须 JSON 可序列化；`context` kw 被丢弃；事件 handler 收 `{name, payload, version, source}`；路由 handler 为同步 worker 顶层函数、二进制走 base64；无本地 DI 服务注册面（需要时用 `inprocess`；外部函数可经 `execute_remote`，需 `sandbox.spawn`）。
- **状态生命周期**：同一启用周期复用持久 worker 进程与模块对象，跨回调模块级状态保留；`disable` / `unload`
  关闭 worker，再次 `enable` 启动新 worker（新 `pid` / `generation`，模块状态重置，`restarts = generation - 1`）；
  `reload` / `update` 装配新 worker，失败回滚到旧快照 worker。
- **资源与超时**：每次 RPC 受 `timeoutMs` 硬超时约束，POSIX 下按进程组 `SIGKILL`（非 POSIX 仅
  `proc.kill()`，孙进程不保证回收且 `rlimit` 跳过）；`RLIMIT_CPU` 在 worker `load` 时施加、按 **worker 进程累计**
  （不随单次回调重置）；清单 `memoryMb` / `cpuSeconds` 为 0 时 worker `load` 请求默认 256 MB / 300 秒。
- **环境白名单与导入拦截**：`_worker_env` 只透传 `PATH/LANG/LC_ALL/LC_CTYPE/TZ/TMPDIR` 并固定三个 `PYTHON*` 变量，不继承宿主 `os.environ` 与 `PYTHONPATH`；一次性 `SubprocessSandbox` 复用同一白名单（`PYTHONPATH` 来自宿主 `sys.path`，`extra_env` 可追加），并动态收集宿主导入边界（Django 已装宿主 app 顶层名 / 目录，跳过 venv / site-packages 与 tests，补 `common` 根与当前配置目录；仅传名 / 目录不传配置值），经 `XADMIN_SANDBOX_BLOCKED_MODULES` / `XADMIN_SANDBOX_BLOCKED_ROOTS` 写入（覆盖 `extra_env`，worker 读后移除）；`_HostImportBlocker` 拦静态 + 动态顶层名并 `PathFinder` 来源路径落在宿主根即拒（排除插件根 / stdlib / venv；`tests.*` / 第三方 / 插件模块放行）；`trusted_host_imports=False` 默认关且插件上下文不暴露；无 Django 脚本仅静态名单 + `common` 根；可篡改 `sys.meta_path` 绕过、不阻止读文件系统（OS 边界靠 bwrap / 容器）。
- **隔离默认 `auto` 与 bwrap 最小绑定**：`worker_command()` 优先 `XADMIN_PLUGIN_WORKER_WRAPPER`，否则 `XADMIN_PLUGIN_WORKER_ISOLATION` 默认 `auto`（`bwrap` 探测可用才启用最小只读绑定，缺失 / 失败告警回退）；`off` 关闭；一次性沙箱复用。bwrap：`--die-with-parent --new-session --unshare-all` + 空根 + `/proc` `/dev` `/tmp` + 只读绑定系统必要路径、Python 运行时、worker 脚本与 `module_root`，数据目录 `--bind` 可写；不绑定宿主根 / 项目 / 配置。回退 / 关闭时同用户可读宿主文件、可联网；无 seccomp；`rlimit` 仅 POSIX best-effort。严格模式按实测 `effective` 判定：`none` 时 doctor fail 且第三方 subprocess 被拒；镜像默认容器 userns 被拒、`--privileged` 7/7；POSIX 超时进程组 `SIGKILL`。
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

- **事件 / 轮询驱动**：watcher 后台 daemon 线程，默认 **1 秒**轮询 + **±10% jitter**
  （`XADMIN_PLUGIN_RUNTIME_WATCH_JITTER`，`0` 关闭），`snapshot_files` 用 `os.scandir`；
  `watchdog>=4` 默认依赖（缺失回退）；事件唤醒（合并 + 兜底 `fallback_interval`）；版本变化仅一次热切换，空闲 tick 不做全树扫描。
- **进程角色门控（已实现）**：`process_role()` 按 `XADMIN_PROCESS_ROLE`（`web` / `worker` / `beat` / `cli` / `test`，
  环境变量优先）或 argv（`celery` / `beat` / `pytest` / `xadmin` 与管理命令）识别角色；仅 `web` 角色执行
  `sync()` + 启动 watcher，`worker` / `beat` / `cli` / `test` 跳过，避免多容器重复托管。
- **跨进程状态锁（已实现）**：`.runtime-state.json` 仍以临时文件 + `fsync` + `os.replace` 原子写，读-改-写经
  `<root>/.runtime-state.lock` 的 `state_lock()`（POSIX `fcntl.flock`）与 `update_state()` 串行化，enable / disable
  在锁内读改写并合并、失败回滚只撤销本次操作的意图，避免并发启停丢更新；无 `fcntl` 平台或锁文件不可创建时安静降级为无锁。
  未知 id 保留、损坏回退空启用列表。
- **DB 控制面 / 代次 / 单写者（已实现）**：`XADMIN_PLUGIN_RUNTIME_STATE_BACKEND` 取 `file`/`db`/`auto`（非法回落 `auto`；显式 `db` 不可用抛错）；宿主默认 `file`，CLI 用 `auto`。控制面模型（迁移 `0001`~`0008`），`db_update_state` 事务锁行按差异更新并递增代次；`sync()` 载荷含 `generation` / `state_backend` / `activated` / `reloaded` / `permission_reload_failed`。**导入 / 租约锁**：`ensure_file_state_imported` 首次导入 `.runtime-state.json`（非 `force` 不覆盖已有行）；`control_plane_lock` 短事务行锁、同 owner 可重入，忙 `XADM-PKG-409`（安装 / 升级 / 回滚 / remove / purge）。**激活申领租约与崩溃恢复**：`activated_generation` 仅表示成功完成（迁移 `0008`）；`claim_activation_state(owner=...)` 行锁申领返回 `(claimed, activated_generation)`，TTL 默认 120s（`XADMIN_PLUGIN_ACTIVATION_CLAIM_TTL_SECONDS`），过期 claim 可接管；同代次仅 leader 执行 `on_activate`，回调成功 / 无回调均须 `commit_activation` 成功才记已激活并写 ok 事件；失败（含 `BaseException`）回滚 claim（只清 claim，释放失败入 `_pending_activation_rollbacks` 下轮先重试）并退避（前两次立即、第 3 次失败后 2s 起至 30s）；`reset_activation` 清激活标记与 claim；崩溃后等 TTL 接管；回调成功但 commit 失败为 at-least-once（插件须幂等）。**权限撤销 fail-closed**：权限代次变化后 reload 失败立即停用卸载旧上下文（`disable` 失败仍 `unload`；停用失败兜底清空上下文权限并标 `revoked`）、不推进已应用代次并保留 dirty 供后续重试；权限代次读取失败本轮跳过对账。
- **边界**：租约到期失效，其他写者可接管；续租线程异常只告警；DB 已有状态行时文件意图不覆盖（`force=True` 才重导）；非 POSIX 无文件跨进程锁。
- **持久化审计（已实现）**：生命周期转换与 enable / disable / reload、install / upgrade 写入 `OperationLog`
  （`module="plugin:lifecycle"`，经 `devtools/services/plugin_audit.py`）；审计是旁路，无库 / 未迁移 / 写入失败只告警不阻断。
- **已验证范围**：单进程 1 秒轮询 120 秒、3 进程共享根 60 秒（`cycles=1032`、0 失败、全部收敛、无泄漏）；
  100 插件 / 1101 文件 20 秒（`polls=270`、轮询均值 20.7ms、CPU 28.27%、内存峰值 167MB、模块增长 0、单插件热更新收敛
  83.7ms）与真实 HTTP 同进程流量 25 秒 / 6 线程 / 102066 请求（0 5xx、0 连接错误、p95 2.6ms、热更新收敛约 1.07s、
  日志无异常）；DB 控制面 / 单写者锁多容器与跨主机实机联调。**已验证补充（2026-12-19）**：3 进程 60 秒、
  15 分钟长时浸泡与 gunicorn ASGI 3 worker 热更新收敛（见 [plugin-verification-remote.md](plugin-verification-remote.md)）；
  天级 24h 连续驻留仍待夜间观察；热更新 teardown→assembly 非原子（窗口内极短 404），轮询成本随文件数线性增长。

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
- **宿主版本与开关语义**：`hostVersion` 默认取 `__XADMIN_HOST_VERSION__`（环境变量优先，其次 `package.json`，再回退 `VITE_APP_VERSION` / `"0.0.0"`）；
  `VITE_RUNTIME_EXTENSIONS` 默认开启，仅显式 `"0"` / `"false"` 关闭，`main.ts` 与共享运行时注入共用同一判定。
  **初始化重试**：索引级失败按 `retryDelaysMs`（默认 `[1000, 2000, 4000]`，`[]` 关闭；无效值忽略、超大值钳制）有界重试，失败不永久缓存 Promise；
  `getRuntimeExtensionsInitState()` 暴露 `idle/loading/ready/failed + attempts + error`，`retryRuntimeExtensionsInit()` 手动重试，`resetRuntimeExtensionsHost()` 中止在途初始化并清理计时器；单扩展失败只告警。
- **后端扩展索引信任**：`extensions_trust.is_manifest_trusted(manifest, trusted_keys, *, policy=None)`——已签名仅 `trusted` 可信；未签名仅 `policy=="allow-unsigned"` 可信；`policy=None` 读 `package_signature_policy()`（异常回退 `signed-only`）；`extensions_store` / `extensions_install` 透传当前策略，生产 `signed-only` 且无可信公钥时未签名扩展不进索引。
- **页面贡献与动态宿主（已实现 `pages` 热更新 / 卸载回退）**：`ExtensionDefinition.pages` 键匹配 `^[a-z0-9][a-z0-9_./:-]*$` 且不含 `..`
  （拒绝非法字符与路径穿越），值为组件对象或异步 loader；`getRegisteredPage` 精确匹配优先、
  再归一化匹配（去 `@/`、前导 `/`、`src/` 前缀、`.vue/.tsx/.ts/.jsx/.js` 后缀、尾部 `/index`）；动态路由叶子菜单静态
  `src/views` / `src/extensions` 未命中时挂载稳定动态宿主组件（按 `component` 响应式读取扩展注册表）：
  路由构建后才注册的页面自动渲染、runtime 扩展重载后自动切到新组件、卸载后回退兜底提示；
  异步 loader 以代次守卫丢弃迟到结果，加载失败告警并回退；构建时未命中仍 `console.error` 一次诊断。
  **已知边界**：函数值按异步 loader 处理，函数组件建议 `defineComponent` 包裹；loader 加载期间渲染空占位。

### 1.7 配置 Schema：覆盖范围与命名约束

- **前后端覆盖**：8 个声明 `config_keys` 的官方包已提供 `settings.schema.json`（合计 68 键），配套
  `xadmin package validate` / `show` / `settings [<id>] [--json]` 校验与只读诊断，以及
  `system.contracts.read_package_setting` / `save_package_setting` 读写服务；前端「系统配置 → 插件配置」抽屉按
  Schema 自动渲染表单（类型 / 默认值 / 枚举 / 密钥掩码 / 需重启标记），经
  `GET /api/system/config/system/package-schemas` 与 `POST /api/system/config/system/package-settings` 读写
  （复用缓存 / 加密链；写接口需显式授权或父级 create 权限）。
  其余 10 个未声明 `config_keys` 的官方包配置走既有 `Setting` / `SysConfig` 机制（见 [kernel-package.md](../architecture/kernel-package.md) §五）。
- **存量键不重命名 / 不迁移**：存量扁平配置键（如 `FILE_UPLOAD_SIZE`）不重命名、不迁移数据库行，Schema
  直接映射原键；新增配置键按 `<package>.<module>.<key>` 点分命名，落到存量存储键时用 `configKey` 别名映射。
- **敏感键登记**：新点分敏感键需登记进 `SENSITIVE_SETTING_KEYS`（与 `secret` / 存储加密链路一致）才走
  敏感键加密 / 掩码链路；敏感键注册表有全量守护测试。
- **`requiresRestart` 当前全部为 `false`**：所有键均经 `SysConfig` 缓存与存储委托指纹动态生效。

### 1.8 独立分发：`xadmin-cli` 与 `@xadmin-io/sdk`

- **`xadmin-cli`**：独立 wheel 可构建安装（`uv build --package xadmin-cli`），提供 `xadmin` console script（`xadmin_cli.entrypoint:main`）与 `python -m xadmin_cli` 入口；实现仍在 `xadmin-devtools`。文件类命令（`package ...` / `dev init` / `dev <dir> --once` 等）已零宿主可用：未显式设置 `DJANGO_SETTINGS_MODULE` 且无法发现 `server.settings` 时回退 `xadmin_cli.minimal_settings`；`dev up` 在无宿主 `manage.py` 时走最小运行时（Docker 镜像 `nineaiyu/xadmin-server:<VERSION>` / `XADMIN_RUNTIME_IMAGE` / `--runtime-image`，DB 步骤经 `docker exec`，`--host-repo` 显式宿主仓；Docker 不可用给结构化问题与指引）。容器镜像 `PYTHONPATH` 已含 `packages/xadmin-cli`（已发布镜像需重建后生效）。
- **`@xadmin-io/sdk`**：独立包可构建（`pnpm build:sdk` / `pnpm build:sdk:bundle` 输出 `dist-bundle/` 的 `index.js` + `style.css` + `THIRD_PARTY_NOTICES.md` + `index.d.ts`；`pnpm verify:sdk:package` 校验发布包；`pnpm publish:sdk` 默认 dry-run、`--publish` 需 `NPM_TOKEN`/`NODE_AUTH_TOKEN` 与 registry / 包名归属）。**边界**：已发 npmjs 1.0.1（2026-12-18 确认；发布后干净机消费复验待补）；bundle 只外置 6 个共享运行时包，其余 66 个第三方包内联；复杂组件类型为简化声明。
- **runtime 扩展构建工具（独立 `@xadmin-io/cli`）**：`xadmin-ext <source-dir> --out <out-dir> [--version x.y.z] [--minify] [--sign-key <pem>] [--key-id <id>] [--json]`（包位于 `xadmin-client/packages/xadmin-cli/`）输出 `<out-dir>/<id>/<version>/` 的 `xadmin.extension.json` / `entry.js` / `style.css` / `locales/*.json`；宿主 `scripts/build-runtime-extension.mjs` 与 `scripts/lib/runtime-extension-manifest.mjs` 兼容转发；`entry` 重写为 `entry.js`、`files` 重算 SHA-256；共享运行时 7 项按 `packages/xadmin-cli/src/runtime-shared.json` 外置，其它裸模块（含 `@/`、`@build/`）构建期报错；`--sign-key` Ed25519 签名与宿主 `extensions_trust` 规范化输入一致。
- **runtime 扩展发布 / 托管（已实现）**：CLI `xadmin extension list|verify|install|remove|pack|publish`（`--dir` 默认 `<BASE_DIR>/extensions`；`verify` 校验清单 / 安全路径 / `files` SHA-256 / 未声明文件 / 符号链接 / 签名策略；`install` 原子落位、同版本冲突需 `--force`；`pack` 打 zip；`publish` 上传）；HTTP 端点 `GET /api/xadmin/extensions-admin`、`POST .../install`（multipart zip，复用上传上限与安全校验）、`POST .../remove`，权限点 `list|install|remove:ExtensionAdmin` 挂在 `SystemCodeGen` 页面下；前端「代码生成 → 扩展管理」抽屉（`ExtensionAdminPanel`）提供列表 / 上传安装（可选 `force`）/ 移除。**边界**：公开索引仍由 `<BASE_DIR>/extensions` 目录扫描维护。
- **`xadmin dev init` / `dev up` / `dev clean`（已实现）**：`dev init [--dir] [--force] [--preset] [--json]` 生成最小工作区；`dev up` 自动补齐工作区 →（`--isolated-db` 独立库 `xadmin_dev_<8位sha1>`，仅 PostgreSQL）→ `migrate` → `load_init_json` → 可选 `seed_demo_all` → 本地子进程或 `--container`（默认 `xadmin-server:latest`）启动宿主；无宿主 `manage.py` 时自动走最小运行时（`--runtime-image` / `XADMIN_RUNTIME_IMAGE` / `nineaiyu/xadmin-server:<VERSION>`，`docker exec` 执行 DB 步骤与 runserver；`--host-repo` 显式宿主仓）；`dev clean` 删除独立开发库（缺确认 `XADM-PKG-407`，不存在幂等）。**边界**：独立库不自动清理；容器 / 最小运行时需 Docker CLI 且容器可访问宿主 DB/Redis。
- **runtime 扩展贡献面**：runtime bundle 可注册扩展定义 / 贡献（`inputRenderers` / `shellSlots` / `extensionPoints`）、
  样式 / 词条与 **`pages` 页面贡献**（动态路由静态页未命中时按 `component` 动态宿主渲染，支持热更新 / 卸载回退，边界见 §1.6）。

### 1.9 进程级状态与卸载清理边界

- 多进程共享根的状态文件经 `.runtime-state.lock` 串行化读改写（无 `fcntl` 降级无锁）；可选 DB 控制面提供期望状态、全局代次、租约单写者锁与激活单写（文件后端仅单进程语义；边界见 §1.5）；持久 worker 的模块状态是**单 worker 进程级**的，不跨进程共享（§1.2）。
- 导入私有模块在卸载 / 重载 / 失败时按前缀清理（§1.4）；私有命名空间之外（`importlib` 动态导入、宿主缓存）
  不自动回收。快照临时目录在成功切换 / 卸载时清理，重复失败不泄漏。
- 生命周期并发锁（`lifecycle_locks.py`）：全局短锁只保护记录表 / 状态提交 / 审计回调，**不在持锁时执行插件回调或
  生命周期通知**；每插件独立 `RLock` 串行同插件操作，不同插件互不阻塞（见架构文档 §3.1）。
- **runtime JSON 存储卸载清理**：`context.cleanup()` 与插件卸载**默认不清 `RuntimePluginRecord`**；需要清空时显式调用
  `storage.clear(collection)` 或由宿主按策略清理（§1.12）。

### 1.10 信任模型、扩展点成熟度与统一门面

- **宿主信任模型（已实现）**：清单自声明的 `kind: "official"` 不授予 `*`；信任等级由宿主 `TrustResolver` 判定
  （`builtin` / `verified` / `unverified`），仅 `builtin` 或 `allow_all=True` 授予 `*`，其余仅清单 `permissions` + 宿主 `trusted_permissions`。
  官方身份仅由 `OFFICIAL_PACKAGE_IDS` 白名单（内置 18 个）与 `XADMIN_OFFICIAL_PACKAGES` 判定：`official_manifest_files` 只认白名单目录 + id；
  `default_trust_resolver` 扫描到的 id 绑定官方目录（`path_bound_ids`，非官方目录的同名第三方清单不提权），显式 `XADMIN_OFFICIAL_PACKAGES` 命中即 `builtin`；项目根 / `packages/*/*` 的第三方清单不算官方；元数据留 `kind` / `claimed_kind` / `trust_level`。
- **授权账本、风险分级与严格模式**：`PermissionPolicy` 支持 `grant_resolver` / `enforce_grants`（`None` 未托管 legacy；`True` 空授权 fail-closed）/ `enforce_trust`（第三方须 `subprocess` + 实测隔离 `bwrap`/`wrapper`；`inprocess` 仅逐包 `package inprocess-opt-in`；`builtin` 放行）；风险分级 `PERMISSION_RISKS` / `HIGH_RISK_PERMISSIONS` / `is_high_risk_permission`。托管包 = `PackageInstallation` 有记录，授权经 `PackagePermissionGrant` 与 `xadmin package grant|revoke`（拒 `*`；未托管 `XADM-PKG-301`）；`grant`/`revoke` 后 `bump_permission_generation()` 推进权限代次，`sync()` 对受影响包 `reload()`（`on_activate` 不重复；失败立即 fail-closed 并保留 dirty 重试）。严格模式 `runtime_strict_security_enabled()`：`XADMIN_PLUGIN_STRICT_SECURITY` 优先；pytest / `DEBUG` / `DEBUG_DEV` 关闭；其余开启；详见 [plugin-security-and-trust.md](../architecture/plugin-security-and-trust.md) §一/§二。严格模式下未托管运行时插件按空授权 fail-closed。
- **扩展点成熟度（9 个标准点全部 `stable`）**：`ExtensionPointSpec.stability` 取 `stable` / `experimental` / `internal`（自定义点默认 `experimental`）；宿主真实消费点均已接线并带守护测试（契约细节见 [plugin-api-reference.md](plugin-api-reference.md) §三）：
  `core.lifecycle.hook`、`core.search.provider`、`core.menu.provider`、`core.approval.biz_renderer`、`core.http.interceptor`、`core.auth.policy`（任一 `False` / `"deny"` 即 `PermissionDenied` 含超管）、`core.data.export_formatter`、`core.ai.action`、`core.notification.channel`。
- **统一门面（已实现）**：`ExtensionHub` / `get_extension_hub()` 统一调用 / 注册 / 能力查询 / `describe`，默认以 `get_sandbox_manager()` 作执行器（按点 `metadata["execution"]`、贡献级键 `extension.<point_id>.<contribution_id>`、`inline` 直连），`XADMIN_DISABLED_EXTENSION_POINTS` 应急旁路；`STABLE_EXTENSION_POINTS` 与 `ExtensionHub` 已从 SDK 导出。
- **敏感扩展点与宿主保留（已实现）**：`core.auth.policy` / `core.http.interceptor` / `core.menu.provider` 声明 `host_opt_in`（自定义注册表未注册标准点时按 `HOST_OPT_IN_POINTS` 兜底拦截）；第三方注册须开启 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS`（env 或同名 settings），否则抛 `XADM-PKG-410` 无副作用；`builtin` / `dev_mode=True` 免开关，宿主 `ExtensionHub.register` 不受限；禁止插件定义 / 覆盖标准点或带 `execution` / `security` / `host_owned` 元数据的宿主保留点（`host_point_protected` / `reserved_metadata`），撤销按快照恢复 `stability`。
- **runtime 路由 / 菜单注册**：进程级单例 `RuntimeRouteRegistry`；`register_route` 强制 `^/api/xadmin-ext/<package_id>/`（否则 `RuntimeRouteError`）；metadata `permission` 与 `public`（须清单 `runtime.publicRoutes` 声明，`requires_auth=false`），其余 `requires_auth=true`；`re.match`、首个匹配、冲突抛错、`replace=True` 替换；`register_menu` / `register_menu_provider` 登记 `core.menu.provider`（敏感点；节点白名单 / path / meta ≤16KB / 深度 ≤8；动态非法过滤、静态拒绝）。`RuntimePluginRouteMiddleware`：public 放行（Cookie 非安全方法先过同源 CSRF）；否则 DRF 认证（401）→ `enforce_auth_policy`（失败 / 超时 / 熔断 / 并发满 / 拒绝 403，含超管）→ `permission`（403，超管放行，通配）；`XADMIN_RUNTIME_ROUTE_AUTH=0` 仅 `DEBUG` / `XADMIN_DEV_MODE`；响应须 `HttpResponse`，普通 handler 不经 DRF 视图派发。只读路由表见 [plugin-security-and-trust.md](../architecture/plugin-security-and-trust.md) §五。**边界**：仅 `inprocess` 可注册；`subprocess` 走声明式 / `xadmin_host`；不支持 Django 模型 / 迁移；`runtime` 段声明 `capabilities` / `seeds` / `requiresRestart` / `publicRoutes`（`models`/`migrations` 报 `XADM-PKG-102`）。
- **后端插件 i18n（已实现轻量 JSON 命名空间）**：`common/core/package/i18n.py` 读取包根 `locales/<lang>.json`（嵌套 dict 展平点分 key，叶子转 str，坏 JSON / 非对象告警跳过）；`PackageTranslator` 延迟加载 + `RLock` + `reload/translate/has_key/catalog`；语言解析：显式 `language` → Django `get_language()` → `default_language` → `en` → `zh` → 首个可用；缺失回退 `default` / `key`；导入期不读 Django settings。`PluginContext.translate` 延迟缓存 `PackageTranslator(self.root)`（无 root 返回 `default` / `key`；`cleanup()` 不清缓存）。**边界**：仅 JSON，不支持 YAML / `.po`，与宿主 gettext 独立。

### 1.11 第三方深度校验与归属查询（已实现）

- **`xadmin package validate <path> --deep [--strict]`**：仅单包路径执行深度校验（问题合并进 `problems`，payload 加 `deep: true`）；`--deep` 默认严格，`--strict` 也隐含 `--deep`；注册表模式跳过；问题码 `501`（导入边界，含延迟导入）/ `502`（种子权限点）/ `503`（前端贡献、词条对称与前端导入边界）/ `504`（菜单↔pages↔权限点↔清单四向对账），规则见 [plugin-security-and-trust.md](../architecture/plugin-security-and-trust.md) §七。
- **SBOM 与漏洞扫描**：`sbom.json` 优先解析 `uv.lock` / `pnpm-lock.yaml` / `package-lock.json` 产出 resolved 依赖（无锁回退声明依赖）；`XADMIN_PACKAGE_AUDIT=1` 调用 `pip-audit` / `npm audit`，`XADMIN_PACKAGE_AUDIT_STRICT=1` 以 `XADM-PKG-405` 阻断构建；`xadmin package build --audit`（或 `options["audit"]`）可显式开启 / 关闭扫描。
- **统一归档前后端装配 / 准入与迁移（已实现）**：`package build --frontend-dir <built_ext_dir>` 将 `xadmin-ext` 产物按 `frontend/<相对路径>` 入归档（同入 `checksums.txt` / `sbom.json`）；`verify` 输出 `frontend_files` 并校验 `frontend/` 哈希与未声明文件；`runtime install/upgrade` 与 `install_archive_files` 先校验前端（带签名清单须验签通过），后端替换后安装到 `<extensions_dir>/<ext_id>/<version>/`（默认 `settings.BASE_DIR/extensions`），失败回滚后端目录；`package adopt`（app label / 目录 → v2 清单草案，默认仅预览）与 `migrate-plugin`（v1 → v2，未知字段 `diff: dropped`，原文件只读）已实现；`fullstack-runtime` 模板生成包根独立 `frontend/` 源码。
- **`xadmin package check [--host <ver>] [--json]`**：对 `discover_package_records()` 调
  `validate_package_registry(records, host_version=target)`，载荷 `{ok, host, checked, registered, problems}`，有问题退出码 `1`。
- **`xadmin package why <name> [--json]`**：按 package id / app label / module id / permission / 路由 / ws / tasks / menus
  子串 / contracts 匹配，载荷 `{ok, query, count, matches:[{package,version,kind,id,detail}]}`；未命中沿用 `show` / `settings`
  风格 `ok=false, count=0, problems=[XADM-PKG-301]`、退出码 `1`。
- **已知边界**：深度校验为静态扫描（不解析动态导入语义）；跨仓前端文件不做定位（只校验包内 `locales` 与扩展目录）；注册表模式不深度校验。
- **第三方构建与脚手架工具（已实现，详见 §1.8）**：`xadmin-ext`（独立 `@xadmin-io/cli`；宿主 `pnpm build:runtime-extension` 兼容转发）、`pnpm build:sdk:bundle` / `verify:sdk:package` / `publish:sdk`（默认 dry-run，`--publish` 需 `NPM_TOKEN` 与包名归属，token 不落日志）、`xadmin dev init` / `dev up` / `dev clean`；实际 `npm publish` 仍受外部 registry 凭据与包名归属约束。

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

### 1.14 收尾客观边界

- **子进程 OS 隔离默认 `auto`**：`bwrap` 探测可用才启用最小只读绑定，缺失 / 失败告警回退（严格模式 doctor fail、第三方 subprocess 被拒）；`off` 关闭；`XADMIN_PLUGIN_WORKER_WRAPPER` 优先；privileged 容器 root 7/7 PASS（`scripts/verify_worker_bwrap_linux.sh`）；Ubuntu 24.04 AppArmor 限制非特权 userns 时默认容器 1001 探测失败并降级 `effective=none`（远程页 §四）；无 seccomp。
- **多节点制品分发与事件出箱边界**：制品分发 / 版本强收敛 / 超大归档目录回退、事务 outbox / DLQ 已实现（§1.15）；剩余：事件竞争消费不广播（无本地订阅者不领取）、自动分派依赖 web watcher 或 `xadmin_outbox dispatch --loop`。
- **独立分发与前端剩余边界**：`xadmin-cli` 文件命令零宿主可用，`dev up` 无宿主 `manage.py` 走最小运行时（5.1.1 镜像实跑健康 200；`--runtime-image` / `--host-repo`）；公网已发布（PyPI `xadmin-io`/`xadmin-cli` 等、npm `@xadmin-io/sdk` / `@xadmin-io/cli`）；已发布 5.1.0/5.1.1 镜像不含插件框架（矩阵脚本报 `host_unsupported`，待新镜像）；多宿主静态矩阵与 watch 预算门禁已接入 CI；`plugin_metrics.py` 提供 Prometheus 聚合；前端构建期裁剪已实现。
- 严格模式下存储后端注册失败 fail-fast（非严格告警放行）；`watchdog>=4` 已声明为默认依赖（`uv.lock` / `requirements.txt`，基础镜像重建后生效），缺失时回退 1 秒轮询（±10% 抖动）。
- 天级 24h 浸泡与下一个 web 镜像发布属发版 / CI / 门禁（干净 Linux 安装升级、跨主机多节点、多 worker 见 [plugin-verification-remote.md](guide/plugin-verification-remote.md)）；热更新 teardown→assembly 非原子，重载窗口存在极短 404；subprocess 路由 handler 仅同步 worker 顶层函数、二进制走 base64；runtime 模型 / 迁移仍走 Django-app 形态（无迁移持久化由 JSON 存储 + `runtime.seeds` + `clear-storage` 闭环）。

### 1.15 多节点制品分发与领域事件出箱（已实现）

- **多节点制品分发**：归档安装 / 升级写 `PackageArtifact`（唯一，保留最近 2 个）。DB 后端 `sync()` 发现前对已启用 `runtime_archive` 记录：本地缺失 `overwrite=False` 拉取，版本不同 `overwrite=True` 强收敛（旧版入 `.history`；`XADMIN_PLUGIN_ARTIFACT_SYNC_VERSION=0` 关闭）；`record_installation=False` 不覆盖 `path`、不调 `claim_activation`。制品上限默认 8 MiB（`XADMIN_PLUGIN_ARTIFACT_MAX_BYTES`），超限 / DB 失败且配置 `XADMIN_PLUGIN_ARTIFACT_DIR` 时目录回退并校验 sha256。**本地完整性复核**：`sync()` 加载前在私有快照复核（`XADMIN_PLUGIN_LOCAL_VERIFY` 默认 strict，`XADM-PKG-402`）；锚定 `PackageInstallation.artifact_sha256` + `PackageArtifact`，覆盖落位 / 前端目录，缺锚点或读取失败 `unavailable` strict 阻断，`.xadminpkg-checksums` 仅参考；缓存 512（键含目录指纹），promote / verify 重算；归档流式有界（4096 / 32 MiB / 128 MiB）；`verify` 只读；`list/status/health` 带 `integrity` / `error_details`，`health` / `status` 另带 `degraded` 三项（见 [plugin-security-and-trust.md](../architecture/plugin-security-and-trust.md) §四）。问题码 `404` / `402` / `409`。
- **领域事件 outbox / DLQ**：`emit_event` 生成 `event_id` / `occurred_at`，先调全部 outbox sink 再本地分发；事务块内经 `transaction.on_commit` 延迟入箱，非事务立即入箱；入箱失败计数见 `outbox_enqueue_failure_stats()`。`DomainEventOutbox` 状态 `pending/processing/delivered/dead`；`dispatch_outbox()` 回收过期租约后仅领取本地有订阅方的事件名（`skip_locked`），成功 `delivered`，失败按 `retry_base * 2^(attempts-1)` 退避，达 `max_attempts` 进 `dead`（DLQ），`replay_dead_letter` 复位 `pending`。**边界**：单事件仅由一个有订阅 handler 的进程领取（不广播）；无本地订阅不领取；SQLite 无 `skip_locked`；replay 清历史错误。开关 `XADMIN_EVENT_OUTBOX_ENABLED` / `MAX_ATTEMPTS` / `RETRY_BASE_SECONDS` / `LEASE_SECONDS` / `DISPATCH_INTERVAL_SECONDS`；watcher 经 `maybe_dispatch_outbox()` 自动分派，无 watcher 用 `xadmin_outbox dispatch --loop [--interval] [--limit]`；命令 `xadmin_outbox list|dispatch|dead-letters|replay`。

## 二、相关文档与维护约定

- 专项验证结论、待决策项与复跑命令：[plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md)。
- 机制与边界原文：[plugin-development.md](plugin-development.md)（§二点七「客观限制」表）、
  [plugin-framework.md](../architecture/plugin-framework.md)（§四「安全边界与已知限制」）、
  [plugin-runtime-lifecycle.md](../architecture/plugin-runtime-lifecycle.md)、
  [plugin-security-and-trust.md](../architecture/plugin-security-and-trust.md)、
  [plugin-distribution-and-ops.md](plugin-distribution-and-ops.md)。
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
