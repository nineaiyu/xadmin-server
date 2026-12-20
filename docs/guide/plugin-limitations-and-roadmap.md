# 插件框架已知限制与能力边界

> 边界与限制收口页。验证 / 待办见 [plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md)；机制见 [plugin-development.md](plugin-development.md)、[plugin-quickstart.md](plugin-quickstart.md)、[plugin-framework.md](../architecture/plugin-framework.md)、[plugin-runtime-lifecycle.md](../architecture/plugin-runtime-lifecycle.md) 与 [ADR-109](../adr/ADR-109-plugin-runtime-framework.md)；全量签名 / 字段 / 问题码见 [plugin-api-reference.md](plugin-api-reference.md)、[plugin-api-reference-sandbox.md](plugin-api-reference-sandbox.md)、[plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md)、[plugin-api-reference-cli.md](plugin-api-reference-cli.md)、[plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)。
>
> 口径：只写当前真实实现与已登记结论，已修复项不再列为遗留。最近同步：2026-12-19（标准扩展点 `execution` / 熔断、路由权限、`@xadmin-io/sdk` 自包含类型、签名 `signed-only`、`xadmin dev up`、`fullstack-runtime`、worker `auto`/bwrap、本地完整性、授权代次、制品强收敛、outbox/DLQ、深度校验）。

## 一、能力边界与已知限制

### 1.1 进程内沙箱：超时不能强杀线程

- `inprocess` 由**有界 daemon 工作线程池**执行回调（按 `maxConcurrency` 懒扩容，硬上限 64），`timeoutMs` 到期立即返回并**当场归还并发名额**，但 **Python 线程无法强杀**（后台任务运行至自然结束）；需硬超时 / 资源隔离用 `subprocess`；任意 `BaseException`（含 `SystemExit`）归一为失败结果。**池满**：线程全忙且达上限时新任务以 `ConcurrencyLimit` 立即拒绝；调用方超时后未开始的排队任务被取消。
- **DI 容器并发**：全局锁不包裹工厂调用，按 token 构造锁串行；无作用域 `resolve()` 的 `SCOPED` 退化为 transient（需 `create_scope()` 才缓存）。
- 资源限制（`memoryMb` → `RLIMIT_AS`、`cpuSeconds` → `RLIMIT_CPU`）为 **best-effort 仅 POSIX**，失败跳过，0 不设；**持久 worker 不施加累计 `RLIMIT_CPU`**（§1.2），一次性子进程沙箱仍按 `cpuSeconds` 施加。
- `inprocess` 模块在 load 由宿主导入，顶层副作用在宿主进程执行；沙箱只包回调与受控注册面，不受信代码用 `subprocess`。取舍见 [ADR-109](../adr/ADR-109-plugin-runtime-framework.md) §三。
- **统一执行器与应急旁路**：`ExtensionHub` 默认懒取 `get_sandbox_manager()`（按 `metadata["execution"]`，9 个标准点均已声明、缺省 5000ms、`inline` 直连、贡献级熔断、≥1000ms 慢调用告警；贡献卸载 / 替换清理执行状态）；`XADMIN_DISABLED_EXTENSION_POINTS` 禁用点（`call` 空报告、`call_first` 返回 `default`、`chain` 返回 `(initial, 空报告)`、`call_contribution` 返回 `None`）。

### 1.2 subprocess 插件：持久 worker 契约与边界

- **进程边界**：插件源码永不导入宿主（仅 AST 预检）；入口只调 `on_load` / `on_enable` / `on_disable` / `on_unload` / `on_activate` / `on_deactivate` / `handle_hook`，**不调 `register(ctx)`、无宿主 `PluginContext`**。
- **声明式 Host 代理与运行期 API**：`on_load` / `on_enable` 可返回 `{"extensions","capabilities","events"}` 声明（宿主按清单权限校验后注册代理，调用经持久 worker `invoke` 执行入口顶层函数；`on_disable` / `unload` 逆序撤销）。worker 内 `import xadmin_host` 可调 `emit_event`、`register_extension`、`provide_capability`、`register_menu`（`core.menu.provider` 敏感点 opt-in）、`register_route`（强制保留前缀，失败 502 JSON）、`get_config`（上下文摘要，不返回配置值）、`get_setting`（按 `settingsSchema` 读生效值，`settings.read`）、`storage_get` / `storage_set` / `storage_delete` / `storage_list`（JSON 对象存储，`data.read` / `data.write`，ORM 后端持久化）、`translate`（包内词条）与 `host_call`；权限校验后执行，`cleanup()` 撤销；重入调用立即失败；禁止 `import common.*`。
- **能力边界**：配置 / 存储 / 词条已补齐；无本地 DI 服务注册面、`define_extension_point`、`register_menu_provider`、`register_lifecycle_hook`（需 `inprocess`；外部函数可经 `execute_remote`，需 `sandbox.spawn`）。**标准扩展点**：可从 subprocess 贡献的仅 JSON 入参点（`core.lifecycle.hook`、`core.search.provider`、`core.ai.action` 的 params）；宿主对象入参点（`core.http.interceptor`、`core.auth.policy`、`core.menu.provider`、`core.approval.biz_renderer`、`core.notification.channel`、`core.data.export_formatter`）只能拿 `str()` 且 `context` 被丢弃——走 inprocess / Django app。参数 / 返回值须 JSON 可序列化；事件 handler 收 `{name, payload, version, source}`；路由 handler 为同步 worker 顶层函数、二进制 base64；路由 payload 含 `user` / `granted_permission` 与白名单请求头（不转发 Cookie / Authorization / CSRF）。
- **状态生命周期**：同一启用周期复用 worker 与模块对象（状态保留）；`disable` / `unload` 关闭 worker，再次 `enable` 新 worker（新 `pid` / `generation`，`restarts = generation - 1`）；`reload` / `update` 装配新 worker，失败回滚旧快照 worker；worker 异常死亡后路由 / 扩展点 / 能力 / 事件代理**按需单飞重拉**（复用 load 路径单插件锁，结果见 `PluginStatus.worker` / `restart_count`）。
- **资源与超时**：每次 RPC 受 `timeoutMs` 硬超时，POSIX 进程组 `SIGKILL`（非 POSIX 仅 `proc.kill()`，孙进程不保证回收且 `rlimit` 跳过）；持久 worker **不施加 `RLIMIT_CPU`**，`memoryMb > 0` 施加 `RLIMIT_AS`；`memoryMb` / `cpuSeconds` 为 **0 不设限**；被信号终止附配额提示；一次性沙箱每次新起解释器；导入锁 120s 超时（`XADMIN_PLUGIN_IMPORT_LOCK_TIMEOUT_SECONDS`，0=不限）。
- **环境白名单与导入拦截**：`_worker_env` 只透传 `PATH/LANG/LC_ALL/LC_CTYPE/TZ/TMPDIR` + 固定三个 `PYTHON*`，不继承宿主 `os.environ` / `PYTHONPATH`；一次性 `SubprocessSandbox` 复用白名单（`PYTHONPATH` 来自宿主 `sys.path`，`extra_env` 可追加），动态收集宿主导入边界（Django 宿主 app 顶层名 / 目录，跳过 venv / site-packages 与 tests，补 `common` 根与当前配置目录；仅传名 / 目录），经 `XADMIN_SANDBOX_BLOCKED_MODULES` / `XADMIN_SANDBOX_BLOCKED_ROOTS` 写入（覆盖 `extra_env`，worker 读后移除）；共用 `host_import_boundary.py`：`common` / `server` 按名拦截，宿主业务 app 通用名按 `PathFinder` 来源路径判定（site-packages 同名第三方库与插件模块放行）；插件根插在标准库之后；`trusted_host_imports` 已删除；可篡改 `sys.meta_path` 绕过、不阻止读文件系统。
- **隔离默认 `auto` 与 bwrap**：`worker_command()` 优先 `XADMIN_PLUGIN_WORKER_WRAPPER`（实测可执行，失败回退记 `probed=false`），否则 `XADMIN_PLUGIN_WORKER_ISOLATION` 默认 `auto`（`bwrap` 可用才启用最小只读绑定，缺失 / 失败告警回退）；`off` 关闭；一次性沙箱复用。bwrap：`--die-with-parent --new-session --unshare-all` + 空根 + `/proc` `/dev` `/tmp` + 只读绑定系统必要路径、Python 运行时、worker 脚本所在目录（含同目录支撑模块）与 `module_root`，数据目录 `--bind` 可写；不绑定宿主根 / 项目 / 配置。回退 / 关闭时同用户可读宿主文件、可联网；无 seccomp；`rlimit` 仅 POSIX best-effort。严格模式按实测 `effective` 判定：`none` 时 doctor fail（第三方 subprocess 阻断）且拒绝；**官方镜像默认非特权容器内 bwrap 探测失败属已记录事实**，前提见 [plugin-distribution-and-ops.md](plugin-distribution-and-ops.md)（非特权 userns / 安装器 `plugin-isolation` 可选档 / 实测 wrapper / inprocess opt-in；勿以 `--privileged` 或关闭严格模式为默认）。
- **标准输出协议**：worker 把 `sys.stdout` 重定向 stderr，插件**直接写 fd 1**（如 `os.write(1, ...)`）会污染 JSON lines 协议；宿主中止并清理 worker，回调转失败。
- **无回调入口不派生进程**：未声明子进程回调时不派 worker，`PluginStatus.worker` 保持空。

### 1.3 全文件快照：采集范围与上限

- 热重载 / 更新前固化旧版插件根**全部常规文件**（`.py` 为 `str`，资源为 `bytes`）；跳过 `__pycache__` / `node_modules` / 隐藏项 / 符号链接 / `.pyc` / `.pyo` 与 `xadmin_plugin_snapshot_*`。
- 上限单文件 **2 MiB**、总大小 **16 MiB**、最多 **1000 个文件**；超限跳过但不静默——逐条 warning 并记 `ModuleSnapshot.skipped`（相对路径 → 原因）。
- 辅助模块与资源取自**上次成功装载副本**；快照外的大型二进制 / 外部依赖 / 运行时生成物不在回滚保障内。

### 1.4 隔离导入：动态导入残余边界

- 自定义 `__import__` 拦截 **Python 层 `import` / `from ... import`**：绝对导入优先在插件根 / 入口目录解析为私有副本，相对导入在同一私有命名空间；不改全局 `sys.path` / `sys.meta_path`，不写 `.pyc`，同名顶层模块不与宿主或其他插件共享 `sys.modules`。
- **残余边界**：显式 `importlib.import_module(...)` 等动态导入仍走宿主标准导入，可能无法解析插件辅助模块或命中宿主同名模块；插件类 / 辅助模块内导入同样需遵循私有命名空间规则。
- 卸载 / 重载 / 失败按前缀清理私有模块；动态导入命中的宿主模块或宿主缓存不在清理面内。

### 1.5 watcher 与多进程状态文件

- **watcher 与角色**：文件轮询默认 1s + ±10% 抖动（`XADMIN_PLUGIN_RUNTIME_WATCH=0/false/no/off` 关闭；仅 `web` 角色，`XADMIN_PROCESS_ROLE` 可显式）；启动 `sync()` + 轮询；pytest / `migrate` / `xadmin` 等跳过；不加载 runtime 插件，因此 runtime 插件不能贡献异步任务 / 周期调度（需 Django app 形态）。
- **状态文件**：`.runtime-state.json` 临时文件 + `fsync` + `os.replace` 原子写；读改写经 `<root>/.runtime-state.lock` 的 `state_lock()`（POSIX `fcntl.flock`）与 `update_state()` 串行合并，失败只撤销本次意图；无 `fcntl` 降级无锁；未知 id 保留、损坏回退空。
- **DB 控制面 / 单写者**：`XADMIN_PLUGIN_RUNTIME_STATE_BACKEND` 取 `file`/`db`/`auto`（非法回落 `auto`；显式 `db` 不可用抛错）；宿主默认 `file`，CLI 用 `auto`。控制面模型迁移 `0001`~`0008`；`db_update_state` 锁行按差异更新并递增代次；`sync()` 载荷含 `generation` / `state_backend` / `activated` / `reloaded` / `permission_reload_failed`。`ensure_file_state_imported` 首次导入 `.runtime-state.json`（非 `force` 不覆盖）；`control_plane_lock` 短事务行锁、同 owner 可重入，忙 `XADM-PKG-409`。**激活申领**：`activated_generation` 仅成功完成（迁移 `0008`）；`claim_activation_state(owner=...)` 返回 `(claimed, activated_generation)`，TTL 默认 120s（`XADMIN_PLUGIN_ACTIVATION_CLAIM_TTL_SECONDS`）；同代次仅 leader 执行 `on_activate`，回调成功 / 无回调均须 `commit_activation` 成功才记已激活；失败回滚 claim 并退避（前两次立即、第 3 次失败后 2s 起至 30s）；`reset_activation` 清激活标记与 claim；崩溃等 TTL 接管；回调成功但 commit 失败为 at-least-once（插件须幂等）。**权限撤销 fail-closed**：reload 失败立即停用卸载旧上下文（`disable` 失败仍 `unload`；停用失败兜底清权限并标 `revoked`）、不推进已应用代次、保留 dirty；权限代次读取失败跳过对账。
- **边界**：租约到期失效，其他写者可接管；续租线程异常只告警；DB 已有状态行时文件意图不覆盖（`force=True` 才重导）；非 POSIX 无文件跨进程锁。
- **审计与验证**：生命周期转换与 enable / disable / reload、install / upgrade 写 `OperationLog`（`module="plugin:lifecycle"`，旁路失败只告警）；已验证 1 秒轮询 120 秒、3 进程 60 秒（`cycles=1032`、0 失败、无泄漏）、100 插件 / 1101 文件 20 秒、HTTP 同进程 25 秒 / 102066 请求、多容器 / 跨主机联调（详见 [plugin-verification-remote.md](plugin-verification-remote.md)）；天级 24h 驻留仍待观察；热更新 teardown→assembly 非原子（极短 404 窗口），轮询成本随文件数线性增长。

### 1.6 前端 runtime 扩展：取消与词条边界

- 动态 `import()`、样式 `<link>` 无法中止：取消采用**竞速丢弃**（未 resolve 的 `loadModule` 取消即结束；`<link rel="stylesheet">` 按代次丢弃并移除标记样式）；仅校验和 / 清单 / 词条等 `fetch` 经 `AbortController` + `AbortSignal` 中止；无 `AbortController` 时降级按代次丢弃。
- 词条默认**单阶段 5000ms 超时**（`DEFAULT_RUNTIME_EXTENSION_LOCALE_TIMEOUT_MS`，`options.timeoutMs` 覆盖）；任一语言失败 / 超时 / 冲突只告警保留旧词条；本体提交后词条阶段失败则新版本保持加载、旧词条保留，重载返回取消结果。
- `hostVersion` 默认 `__XADMIN_HOST_VERSION__`（env > `package.json` > `VITE_APP_VERSION` > `"0.0.0"`）；`VITE_RUNTIME_EXTENSIONS` 默认开，仅 `"0"` / `"false"` 关。索引失败按 `retryDelaysMs`（默认 `[1000, 2000, 4000]`，`[]` 关；非法忽略、超大钳制）有界重试、不永久缓存 Promise；`getRuntimeExtensionsInitState()` 暴露 `idle/loading/ready/failed + attempts + error`，`retryRuntimeExtensionsInit()` 手动重试，`resetRuntimeExtensionsHost()` 中止并清理；单扩展失败只告警。
- **后端扩展索引信任**：`extensions_trust.is_manifest_trusted(manifest, trusted_keys, *, policy=None)`——已签名仅 `trusted` 可信；未签名仅 `policy=="allow-unsigned"` 可信；`policy=None` 读 `package_signature_policy()`（异常回退 `signed-only`）；`extensions_store` / `extensions_install` 透传策略，生产 `signed-only` 且无可信公钥时未签名扩展不进索引；统一归档内层 `xadmin.extension.json` 也须 `xadmin-ext --sign-key` 签名且公钥在可信目录。
- **`pages` 动态页面**：键匹配 `^[a-z0-9][a-z0-9_./:-]*$` 且不含 `..`，值为组件或异步 loader；`getRegisteredPage` 精确匹配优先、再归一化（去 `@/`、前导 `/`、`src/`、`.vue/.tsx/.ts/.jsx/.js`、尾部 `/index`）；静态 `src/views` / `src/extensions` 未命中时挂载动态宿主组件，重载切新组件、卸载回退；异步 loader 代次守卫丢弃迟到结果，失败告警回退；构建时未命中 `console.error` 一次。**边界**：函数值按异步 loader；loader 期间渲染空占位。

### 1.7 配置 Schema：覆盖范围与命名约束

- 8 个声明 `config_keys` 的官方包提供 `settings.schema.json`（68 键），配 `xadmin package validate` / `show` / `settings [<id>] [--json]` 与 `system.contracts.read_package_setting` / `save_package_setting`；前端「插件配置」抽屉按 Schema 渲染，经 `GET /api/system/config/system/package-schemas` 与 `POST /api/system/config/system/package-settings` 读写（写需显式授权或父级 create 权限）。其余 10 个官方包走既有 `Setting` / `SysConfig`（见 [kernel-package.md](../architecture/kernel-package.md) §五）。
- 存量扁平配置键（如 `FILE_UPLOAD_SIZE`）不重命名 / 不迁移；新增键按 `<package>.<module>.<key>` 点分命名，落存量键用 `configKey` 别名。
- 新点分敏感键须登记 `SENSITIVE_SETTING_KEYS` 才走加密 / 掩码；`requiresRestart` 当前全为 `false`（经 `SysConfig` 缓存与存储委托指纹动态生效）。

### 1.8 独立分发：`xadmin-cli` 与 `@xadmin-io/sdk`

- **`xadmin-cli`**：独立 wheel 可构建（`uv build --package xadmin-cli`），提供 `xadmin` console script（`xadmin_cli.entrypoint:main`）与 `python -m xadmin_cli`；文件类命令零宿主可用（回退 `xadmin_cli.minimal_settings`），`dev up` 无宿主 `manage.py` 走最小运行时（镜像 `nineaiyu/xadmin-server:<VERSION>` / `XADMIN_RUNTIME_IMAGE` / `--runtime-image`，DB 步骤经 `docker exec`，`--host-repo` 显式；Docker 不可用给结构问题）。容器镜像 `PYTHONPATH` 已含 `packages/xadmin-cli`（已发布镜像需重建生效）。
- **`@xadmin-io/sdk`**：`pnpm build:sdk` / `pnpm build:sdk:bundle` 输出 `dist-bundle/`（默认入口 `.` 与 `./bundle` 兼容别名：`index.js` + `style.css` + `THIRD_PARTY_NOTICES.md` + 自包含 `index.d.ts`；`dist/` 为宿主内旧产物）；`pnpm verify:sdk:package` 校验；`pnpm publish:sdk` 默认 dry-run，`--publish` 需 `NPM_TOKEN`/`NODE_AUTH_TOKEN` 与 registry / 包名归属。边界：已发 npmjs 1.0.1；bundle 只外置 6 个共享运行时包、其余 66 内联；复杂组件类型为简化声明。
- **`@xadmin-io/cli`（`xadmin-ext`）**：`xadmin-ext <source-dir> --out <out-dir> [--version x.y.z] [--minify] [--sign-key <pem>] [--key-id <id>] [--json]` 输出 `<out-dir>/<id>/<version>/` 的 `xadmin.extension.json` / `entry.js` / `style.css` / `locales/*.json`（`entry` 重写、`files` 重算 SHA-256）；宿主 `scripts/build-runtime-extension.mjs` / `runtime-extension-manifest.mjs` 兼容转发；共享运行时 7 项外置（`runtime-shared.json`），其它裸模块含 `@/`、`@build/` 报错；`--sign-key` Ed25519 签名与 `extensions_trust` 输入一致。
- **扩展发布 / 托管**：CLI `xadmin extension list|verify|install|remove|pack|publish`（`--dir` 默认 `<BASE_DIR>/extensions`；`verify` 校验清单 / 安全路径 / `files` SHA-256 / 未声明文件 / 符号链接 / 签名；`install` 原子落位、同版本冲突需 `--force`；`pack` 打 zip；`publish` 上传）；HTTP `GET /api/xadmin/extensions-admin`、`POST .../install`、`POST .../remove`（权限点 `list|install|remove:ExtensionAdmin`，挂 `SystemPlugin`）；前端「扩展管理」抽屉（`ExtensionAdminPanel`）。公开索引由 `<BASE_DIR>/extensions` 目录扫描维护。
- **`dev init` / `dev up` / `dev clean`**：`dev init [--dir] [--force] [--preset] [--json]` 生成最小工作区（README 说明 `dev up` 与 `ops/dev_up.sh --hot` 独立二选一）；`dev up` 补齐工作区（`--isolated-db` 库 `xadmin_dev_<8位sha1>`，仅 PostgreSQL）→ `migrate` → `load_init_json` → 可选 `seed_demo_all` → 子进程或 `--container`（默认镜像 `nineaiyu/xadmin-server:<宿主版本>`，本地镜像 `--container-image xadmin-server:latest`）起宿主；无宿主 `manage.py` 走最小运行时；`--isolated-db` 未用会告警改写当前库；`--policy dev|strict`（默认 `dev`，交付前 `strict` 自检）；`dev clean` 删独立库（缺确认 `XADM-PKG-407`、库名非法 `430`、不存在幂等）。边界：独立库不自动清理；需 Docker CLI 且容器可访问 DB/Redis；`xadmin distro` 消费端 `apply <lock|bundle> --dir <root>` 经 `verify` 锁/漂移校验后复用 `RuntimePluginHost` 归档安装/升级（同版本跳过；`--enable` 走严格权限/隔离门禁）；`verify --runtime-dir` 只读对账运行时启用清单、`resolve_modules()` 生效模块（含后台覆盖口径）与锁内模块/包集合，漂移报 `438`；`export --artifacts` 只打包锁内包 id 的 `.xadminpkg`（锁外跳过并告警）。
- **runtime 扩展贡献面**：可注册扩展定义 / 贡献（`inputRenderers` / `shellSlots` / `extensionPoints`）、样式 / 词条与 `pages`（动态路由未命中静态页按 `component` 动态宿主渲染，边界见 §1.6）。

### 1.9 进程级状态与卸载清理边界

- 管理器记录 / 进程内锁 / 激活跟踪与全局快照存储使 `PluginRuntimeManager` 默认进程级；托管宿主单例登记其管理器为进程默认（SDK `get_plugin_manager()` 同严格策略实例），直接构造的临时宿主仍独立；多进程各持本进程管理器与锁，按各自运行时根目录运行；共享同一根文件时经 `state_lock` 与 DB 代次收敛（§1.5）。
- `remove` / `unload` 清理记录、上下文与私有模块（卸载默认不清插件 JSON 存储）；`cleanup()` 撤销受控注册面与回调；进程退出前未卸载的插件由宿主 `atexit` 清理 watcher（不强制卸载全部插件）；测试用 `reset_plugin_manager()` / `reset_sandbox_manager()` / `reset_runtime_routes()` 等复位单例。
- runtime 状态文件与 DB 控制面互不自动迁移：文件状态手工 / 首次启用时导入 DB（§1.5）；`storage.clear(collection)` 或宿主策略清理数据（§1.12）。

### 1.10 信任模型、扩展点成熟度与统一门面

- **宿主信任模型**：清单自声明 `kind: "official"` 不授予 `*`；`TrustResolver` 判 `builtin` / `verified` / `unverified`，仅 `builtin` 或 `allow_all=True` 授予 `*`，其余仅清单 `permissions` + 宿主 `trusted_permissions`。官方身份由 `OFFICIAL_PACKAGE_IDS` 白名单（内置 18 个）与 `XADMIN_OFFICIAL_PACKAGES` 判定：`official_manifest_files` 只认白名单目录 + id；`default_trust_resolver` 扫描 id 绑定官方目录（`path_bound_ids`，第三方同名清单不提权）；元数据留 `kind` / `claimed_kind` / `trust_level`。
- **授权账本与严格模式**：`PermissionPolicy` 支持 `grant_resolver` / `enforce_grants`（`None` 未托管 legacy；`True` 空授权 fail-closed）/ `enforce_trust`（第三方须 `subprocess` + 实测隔离 `bwrap`/`wrapper`；`inprocess` 仅逐包 `package inprocess-opt-in`；`builtin` 放行）；风险分级 `PERMISSION_RISKS` / `HIGH_RISK_PERMISSIONS` / `is_high_risk_permission`。托管包 = `PackageInstallation` 有记录，授权经 `PackagePermissionGrant` 与 `xadmin package grant|revoke`（拒 `*`；未托管 `XADM-PKG-301`）；`grant`/`revoke` 后 `bump_permission_generation()` 推进代次，`sync()` 对受影响包 `reload()`（不重复 `on_activate`；失败 fail-closed 并保留 dirty）；严格模式 `runtime_strict_security_enabled()`（`XADMIN_PLUGIN_STRICT_SECURITY` 优先；pytest / `DEBUG` / `DEBUG_DEV` 关闭，其余开启；未托管运行时插件按空授权 fail-closed），详见 [plugin-security-and-trust.md](../architecture/plugin-security-and-trust.md) §一/§二。
- **扩展点成熟度**：9 个标准点全部 `stable`（自定义点默认 `experimental`；`stability` 取 `stable` / `experimental` / `internal`；契约见 [plugin-api-reference.md](plugin-api-reference.md) §三）：`core.lifecycle.hook`、`core.search.provider`、`core.menu.provider`、`core.approval.biz_renderer`、`core.http.interceptor`、`core.auth.policy`（任一 `False` / `"deny"` 即 `PermissionDenied` 含超管）、`core.data.export_formatter`、`core.ai.action`、`core.notification.channel`。
- **统一门面**：`ExtensionHub` / `get_extension_hub()` 统一调用 / 注册 / 能力查询 / `describe`，默认以 `get_sandbox_manager()` 作执行器（`metadata["execution"]`、贡献级键 `extension.<point_id>.<contribution_id>`、`inline` 直连），`XADMIN_DISABLED_EXTENSION_POINTS` 应急旁路；`STABLE_EXTENSION_POINTS` 与 `ExtensionHub` 经 SDK 导出。
- **敏感扩展点与宿主保留**：`core.auth.policy` / `core.http.interceptor` / `core.menu.provider` 声明 `host_opt_in`；第三方注册须开启 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS`（env 或同名 settings），否则 `XADM-PKG-410` 无副作用；`builtin` / `dev_mode=True` 免开关，宿主 `ExtensionHub.register` 不受限；禁止插件定义 / 覆盖标准点或带 `execution` / `security` / `host_owned` 元数据的宿主保留点（`XADM-PKG-411` / `XADM-PKG-412`，`reason` `host_point_protected` / `reserved_metadata`），撤销按快照恢复 `stability`；开关每次调用懒读配置（即时生效为有意特性）。
- **契约运行期绑定**：inprocess 插件经 `PluginContext.provide_contract` / `require_contract` 绑定，启用前复核 `contracts.requires` 主版本（`XADM-PKG-205`），提供方禁用失效、重启用恢复。`common.contracts` 60 项均有 Protocol / 类型别名面。
- **宿主服务 DI**：管理器默认接线 `HOST_EVENT_PUBLISHER_TOKEN`（`event.publish`）/ `HOST_SETTINGS_READER_TOKEN`（`settings.read`）/ `HOST_REQUEST_SERVICE_TOKEN`（`data.read`），`plugin_accessible=True` 且按 `required_permission` 校验；`resolve_service` 不可解析错误列出可用 token。**边界**：`from __future__ import annotations`（PEP 563）模块注解为字符串，类 token 不匹配，需字符串 token 常量或同名参数名；请求 / 作用域服务只读当前请求，不创建新 DI 作用域。
- **runtime 路由 / 菜单**：进程级单例 `RuntimeRouteRegistry`；`register_route` 强制 `^/api/xadmin-ext/<package_id>/`（否则 `RuntimeRouteError`）；metadata `permission` 与 `public`（须清单 `runtime.publicRoutes` 声明，`requires_auth=false`），其余 `requires_auth=true`；`re.match` 首个匹配、冲突抛错、`replace=True` 替换；`register_menu` / `register_menu_provider` 登记 `core.menu.provider`（节点白名单 / path / meta ≤16KB / 深度 ≤8；动态非法过滤、静态拒绝）。`RuntimePluginRouteMiddleware`：public 放行（Cookie 非安全方法先过同源 CSRF）；否则 DRF 认证（401）→ `enforce_auth_policy`（403，含超管）→ `permission`（403，超管放行，通配）；`XADMIN_RUNTIME_ROUTE_AUTH=0` 仅 `DEBUG` / `XADMIN_DEV_MODE`；响应须 `HttpResponse`。只读路由表见 [plugin-security-and-trust.md](../architecture/plugin-security-and-trust.md) §五。**边界**：仅 `inprocess` 可注册；`subprocess` 走声明式 / `xadmin_host`；不支持 Django 模型 / 迁移；`runtime` 段 `capabilities` / `seeds` / `requiresRestart` / `publicRoutes`（`models`/`migrations` 报 `XADM-PKG-102`）。
- **后端插件 i18n**：`common/core/package/i18n.py` 读包根 `locales/<lang>.json`（展平点分 key，叶子转 str，坏 JSON / 非对象告警跳过）；`PackageTranslator` 延迟加载 + `RLock` + `reload/translate/has_key/catalog`；语言解析 `language` → Django `get_language()` → `default_language` → `en` → `zh` → 首个可用；缺失回退 `default` / `key`；导入期不读 Django settings；`PluginContext.translate` 延迟缓存（无 root 返回 `default` / `key`，`cleanup()` 不清）。**边界**：仅 JSON，不支持 YAML / `.po`，与宿主 gettext 独立。

### 1.11 第三方深度校验与归属查询（已实现）

- `xadmin package validate <path> --deep [--strict]`：仅单包路径执行深度校验（payload `deep: true`；`--deep` 默认严格，`--strict` 隐含 `--deep`；注册表模式显式 `deep: false` + `notice`）；问题码 `501`（导入边界，含延迟导入；宿主模块名单与 worker 沙箱同源 `common` / `server` + 宿主 app）/ `502`（种子权限点）/ `503`（前端贡献、词条对称与导入边界；同时探测宿主前端仓 `src/extensions/<dir>`，均未找到给 warning）/ `504`（菜单↔pages↔权限点↔清单四向对账，`pages` 支持嵌套对象），规则见 [plugin-security-and-trust.md](../architecture/plugin-security-and-trust.md) §七。
- **SBOM 与漏洞扫描**：`sbom.json` 优先解析 `uv.lock` / `pnpm-lock.yaml` / `package-lock.json`（无锁回退声明依赖）；`XADMIN_PACKAGE_AUDIT=1` 只审插件自身声明依赖（Python 经临时 requirements `pip-audit -r`，不审宿主环境；无声明 `skipped` + `reason`）并调 `npm audit`，`XADMIN_PACKAGE_AUDIT_STRICT=1` 以 `XADM-PKG-405` 阻断构建；`xadmin package build --audit` 可显式开关。
- **统一归档前后端装配 / 迁移**：`package build --frontend-dir <built_ext_dir>` 按 `frontend/<相对路径>` 入归档（同入 `checksums.txt` / `sbom.json`）；`verify` 输出 `frontend_files` 并校验 `frontend/` 哈希与未声明文件；`runtime install/upgrade` 与 `install_archive_files` 先校验前端（带签名清单须验签通过），后端替换后装到 `<extensions_dir>/<ext_id>/<version>/`（默认 `settings.BASE_DIR/extensions`），失败回滚后端目录；`package adopt` / `migrate-plugin` 已实现（未知字段 `diff: dropped`，原文件只读）；`fullstack-runtime` 生成包根独立 `frontend/` 源码。
- `xadmin package check [--host <ver>] [--json]`：对 `discover_package_records()` 调 `validate_package_registry(records, host_version=target)`，载荷 `{ok, host, checked, registered, problems}`，有问题退出码 `1`。
- `xadmin package why <name> [--json]`：按 package id / app label / module id / permission / 路由 / ws / tasks / menus 子串 / contracts 匹配，载荷 `{ok, query, count, matches:[{package,version,kind,id,detail}]}`；未命中 `ok=false, count=0, problems=[XADM-PKG-301]`、退出码 `1`。
- **已知边界**：深度校验为静态扫描（不解析动态导入）；跨仓前端仅探测 `${XADMIN_CLIENT_DIR:-<workspace>/xadmin-client}/src/extensions/<dir>`；注册表模式不深度校验；`package upgrade` 默认拒绝降级（`--allow-downgrade` 放行）且不自动安装新版新增依赖（在新版本包根手工安装）；v1→v2 缺 `sandbox` 默认 `inprocess` 并告警。

### 1.12 runtime 插件 JSON 存储与声明式种子

- `common/core/plugin/storage.py` 提供按 `(package_id, collection, key)` 隔离的 JSON 记录存储与幂等种子。`context.storage` 暴露 `PluginStorage`（`get` / `list` / `set` / `delete` / `clear` / `seed`，读 `data.read` / 写 `data.write`，缺权限 `XADM-PKG-410`；`collection` ≤128、`key` ≤255、`data` dict 且可 JSON 序列化）。
- 清单 `runtime.seeds`：`{collection, file, keyField?="key", overwrite?=false}`（`file` 为包内安全相对路径；未知键 / 非法值报 `XADM-PKG-102`）；`load_declared_seeds()` 在 `load` / `enable` / 热更新 / 回滚回调前按声明顺序灌入（宿主受信操作，不要求 `data.write`；缺文件 / 坏 JSON 使加载失败；重复 enable 幂等）。
- 后端：`StorageBackend` ABC + 默认 `InMemoryStorageBackend`；`get_storage_backend()` / `register_storage_backend()` / `reset_storage_backend()`；`clear_package` / `count_package`。Django ORM 后端 `DjangoPluginStorageBackend` 基于 `RuntimePluginRecord`（表 `devtools_runtime_plugin_record`，迁移 `devtools/migrations/0002_runtimepluginrecord.py`），`DevtoolsConfig.ready()` 幂等注册且先于 `maybe_start_runtime_watch()` 的首次 `sync()`；未显式注入 `backend=` 的 `PluginStorage` 每次解析进程级默认后端。
- 清理：`context.cleanup()` 与卸载默认不清数据；显式 `storage.clear(collection)` 或 `xadmin runtime clear-storage <id> [--collection <c>] [--confirm <id>] [--dry-run] [--json]`（缺确认 `XADM-PKG-407`，目录不存在也可清；审计 `clear-storage`）。**边界**：Django 模型 / 迁移仍走 installed 形态。

### 1.13 runtime 插件回滚与历史版本

- 归档安装 / 升级成功时旧版本保留到 `<root>/.history/<package_id>/<时间戳-版本>/`（隐藏目录，不参与扫描 / 快照，每插件保留最近 2 份）。
- CLI 生命周期命令（`runtime enable/disable/reload/rollback`）在 CLI 进程内执行完即退出：输出状态是该进程视角，成功输出带 `server_apply="next-poll"`（JSON）与「运行中服务将在下个轮询周期生效」说明；`reload` 写按包重载标记（权限代次，不推进全局代次），常驻服务由 watcher 轮询发现后只热重载该包；授权 / 撤权 / inprocess 授权同理（见 [ADR-109](../adr/ADR-109-plugin-runtime-framework.md) §六）。
- `RuntimePluginHost.rollback(package_id)`（CLI `xadmin runtime rollback <id> [--dir] [--json]`；HTTP `POST /api/xadmin/plugins/<id>/rollback`，权限点 `rollback:SystemPlugin`）把最新历史版本换回 `<root>/<package_id>` 并 `sync()` 重载（保留启用状态；同步失败尝试换回原版本并返回 `XADM-PKG-409`）；未知插件 `XADM-PKG-301`，无历史 `XADM-PKG-409`；写审计（`action="rollback"`）。

### 1.14 收尾客观边界

- **子进程 OS 隔离默认 `auto`**：`bwrap` 可用才启用最小只读绑定，缺失 / 失败告警回退（严格模式 doctor fail、第三方 subprocess 被拒）；`off` 关闭；`XADMIN_PLUGIN_WORKER_WRAPPER` 优先；`verify_worker_bwrap_linux.py` 在 privileged root 与非特权 `uid=1001`（`seccomp=unconfined + systempaths=unconfined` 可选档）均 7/7 PASS；Ubuntu 24.04 AppArmor 限制非特权 userns 时仍需宿主机放开或 wrapper（远程页 §四）；无 seccomp。
- **多节点制品 / 出箱边界**：制品分发 / 版本强收敛 / 超大归档目录回退、事务 outbox / DLQ 已实现（§1.15）；自动分派入口为 watcher、devtools 周期任务 `dispatch_event_outbox_job`、手工 `xadmin_outbox dispatch --loop`；已投递行按保留期清理；`PackageLifecycleEvent` 按保留期清理（默认 30 天，`XADMIN_PLUGIN_LIFECYCLE_EVENT_RETENTION_DAYS`，含 `activate` / `on_activate` 同口径），inprocess 授权状态物化在 `RuntimeInprocessOptIn`（不随事件清理丢失，迁移回填历史最新事件）；`on_activate` 保底退避封顶 30s 且最大尝试 5 次（达上限暂停自动重试，reload / 重新启用重置）。剩余：无订阅方事件永远 `pending`（不清理、不进 DLQ）；跨进程补投只回看 `XADMIN_EVENT_OUTBOX_DELIVERED_RESCAN_SECONDS`（默认 300 秒）内创建的已投递行，停机超窗会漏补投；次级节点自动拉取固定 `allow-unsigned`，只比对 `artifact_sha256`（控制面库为信任根，验签在首个安装 / 升级节点），前端内层清单仍按全局策略校验。
- **独立分发与前端剩余边界**：`xadmin-cli` 文件命令零宿主可用，`dev up` 走最小运行时（5.1.1 镜像实跑健康 200；`--runtime-image` / `--host-repo`）；公网已发布（PyPI `xadmin-io`/`xadmin-cli` 等、npm `@xadmin-io/sdk` / `@xadmin-io/cli`）；已发布 5.1.0/5.1.1 镜像不含插件框架（矩阵脚本报 `host_unsupported`，待新镜像）；多宿主静态矩阵与 watch 预算门禁已接入 CI；`plugin_metrics.py` 提供 Prometheus 聚合；前端构建期裁剪已实现。
- 严格模式存储后端注册失败 fail-fast（非严格告警放行）；`watchdog>=4` 已声明为默认依赖（基础镜像重建后生效），缺失回退 1 秒轮询（±10% 抖动）。
- 天级 24h 浸泡与下一个 web 镜像发布属发版 / CI / 门禁（干净 Linux 安装升级、跨主机多节点、多 worker 见 [plugin-verification-remote.md](guide/plugin-verification-remote.md)）；热更新 teardown→assembly 非原子（极短 404 窗口）；subprocess 路由 handler 仅同步 worker 顶层函数、二进制 base64；runtime 模型 / 迁移仍走 Django-app 形态（无迁移持久化由 JSON 存储 + `runtime.seeds` + `clear-storage` 闭环）。

### 1.15 多节点制品分发与领域事件出箱（已实现）

- **多节点制品分发**：归档安装 / 升级写 `PackageArtifact`（唯一，保留最近 2 个）。DB 后端 `sync()` 发现前对已启用 `runtime_archive` 记录：本地缺失 `overwrite=False` 拉取，版本不同 `overwrite=True` 强收敛（旧版入 `.history`；`XADMIN_PLUGIN_ARTIFACT_SYNC_VERSION=0` 关闭）；`record_installation=False` 不覆盖 `path`、不调 `claim_activation`。制品上限默认 20 MiB（`XADMIN_PLUGIN_ARTIFACT_MAX_BYTES`，与上传上限一致），超限 / DB 失败且配 `XADMIN_PLUGIN_ARTIFACT_DIR` 时目录回退并校验 sha256，仍失败则安装失败 `XADM-PKG-427`。状态后端默认保留：进程单例 `auto`（有控制面走 DB）与 `RuntimePluginHost(root)` 默认 `file`；`DynamicTrustResolver` 已验签集合按 2s TTL（`XADMIN_PLUGIN_TRUST_CACHE_TTL_SECONDS`）缓存、安装记录 / 代次变更失效。**本地完整性复核**：`sync()` 加载前在私有快照复核（`XADMIN_PLUGIN_LOCAL_VERIFY` 默认 strict，`XADM-PKG-402`）；锚定 `PackageInstallation.artifact_sha256` + `PackageArtifact`，覆盖落位 / 前端目录，缺锚点或读取失败 `unavailable` strict 阻断，`.xadminpkg-checksums` 仅参考；缓存 512（键含目录指纹），promote / verify 重算；归档流式有界（4096 / 32 MiB / 128 MiB）；扫描忽略 `__pycache__` / `*.pyc` / `*.pyo`；受统一包锚定的前端版本目录拒绝独立覆盖 / 移除（`XADM-PKG-428`）；资产端点按清单 + 密钥目录指纹缓存并在返回前校验 `files` SHA-256（不一致 404），索引跳过缺 `files` / `entry` 的清单，一级 `<id>/` 布局仅读取兼容并弃用告警；`list/status/health` 带 `integrity` / `error_details`，`health` / `status` 另带 `degraded` 三项（见 [plugin-security-and-trust.md](../architecture/plugin-security-and-trust.md) §四）。问题码 `404` / `402` / `409`。
- **领域事件 outbox / DLQ**：`emit_event` 生成 `event_id` / `occurred_at`，**先同步分发本地订阅方，再把事件与本地分发报告交给出箱 sink**；事务内经 `transaction.on_commit` 延迟入箱，非事务立即入箱；入箱失败计数见 `outbox_enqueue_failure_stats()`。**投递语义（按订阅方去重；最坏至少一次）**：订阅方身份（`ctx.on_event` 处理器 `<包 id>:<qualname>[@<代码首行号>]`，其余 `module.qualname`）；本地成功身份写 `delivered_handlers`、失败写 `failed_handlers`；本地全成功入箱即 `delivered`，有失败或零订阅方则 `pending`。`dispatch_outbox()` 回收过期租约后只领取「本进程有订阅方且至少一个不在已处理集合」的行，跳过已处理订阅方分发并合并进度（无待重试即 `delivered`，仍有其它进程订阅方欠重试只合并不终结）；失败按 `retry_base * 2^(attempts-1)` 退避，达 `max_attempts` 进 `dead`（DLQ），`replay_dead_letter` 复位 `pending` 并保留已处理集合。**最坏至少一次**（失败重投 / 租约过期跨进程补投；正常按订阅方去重至多一次，本地分发与入箱间崩溃会丢跨进程副本）——**事件订阅 handler 与 `on_activate` 回调均须幂等**。已投递行在最近 `XADMIN_EVENT_OUTBOX_DELIVERED_RESCAN_SECONDS` 内仍被其它角色检视，使只在别的进程注册的订阅方拿到事件。**边界**：无任何订阅方的事件永远 `pending`；崩溃中断的领取由租约回收放回原状态；SQLite 无 `skip_locked`；replay 清历史错误。开关 `XADMIN_EVENT_OUTBOX_ENABLED` / `MAX_ATTEMPTS` / `RETRY_BASE_SECONDS` / `LEASE_SECONDS` / `DISPATCH_INTERVAL_SECONDS` / `DELIVERED_RESCAN_SECONDS`（0 关闭补投）/ `RETENTION_DAYS`（默认 7）；自动分派经 watcher 与周期任务 `maybe_dispatch_outbox()`（顺带按 `PURGE_INTERVAL_SECONDS` 节流清理过期已投递行），无 celery 用 `xadmin_outbox dispatch --loop [--interval] [--limit]`；命令 `xadmin_outbox list|dispatch|dead-letters|replay|purge [--older-than-days N]`。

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
