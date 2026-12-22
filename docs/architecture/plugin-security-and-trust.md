# 插件安全、信任与运行时边界

> 本文是插件体系**安全与信任面**的收口页：信任判定与严格模式、授权账本与撤销收敛、worker 隔离、
> 本地完整性复核、runtime 路由鉴权、扩展点执行策略、深度校验与供应链、事务出箱。
> 机制总览见 [plugin-framework.md](plugin-framework.md)，原语选型见 [extension-primitives.md](extension-primitives.md)，流程细节见
> [plugin-runtime-lifecycle.md](plugin-runtime-lifecycle.md)，客观限制见
> [plugin-limitations-and-roadmap.md](../guide/plugin-limitations-and-roadmap.md)。

## 一、信任判定与严格模式

- **信任等级由宿主判定**：`TrustResolver` 只认宿主声明的官方 id / 路径（`builtin`）、验签通过的安装记录
  （`verified`）与其余（`unverified`）；清单自声明的 `kind` 不参与授权。**官方身份只来自显式 allowlist**：
  `packages/xadmin-common/common/core/package/assembly.py` 的 `OFFICIAL_PACKAGE_IDS`（内置 18 个官方包）是唯一
  官方名单；`official_manifest_files` / `load_official_packages` 只接受目录名与清单 id 均命中白名单的清单；
  `package/registry.py::_discover_official_packages` 同样按 `OFFICIAL_PACKAGE_IDS` 过滤官方包。
  **显式 ID 与路径绑定 ID 分离**：`official_ids` 构造参数与 `XADMIN_OFFICIAL_PACKAGES`（逗号分隔 id）是宿主显式配置，
  id 命中即 `builtin`；`default_trust_resolver` 扫描白名单官方清单得到的 id 记为 `path_bound_ids`，**必须清单位于
  `official_paths` 官方目录内才判 `builtin`**（同名 id 的第三方清单位于其他目录不提权）；`with_extra(official_ids=..., official_paths=...)`
  追加显式 id 时保留路径绑定语义，`official_ids` 属性仍返回并集。
  项目根或 `packages/*/*` 下放置的第三方 `xadmin.json` 不再被判 `builtin`（不获得 `*`、不绕过隔离约束）；
  `assemble_installed_apps` 对 `manual` 三方 `XADMIN_APPS` 原样保留、不替换为空；`modules/registry.py` 仅把
  白名单内且 `kind=official` 的包归为官方模块，伪 official 第三方按第三方发现。
- **严格模式**：`runtime_strict_security_enabled()` 按「显式 `XADMIN_PLUGIN_STRICT_SECURITY` > pytest >
  `DEBUG` / `DEBUG_DEV` > 默认开启」决策；开启时 `PermissionPolicy` 同时启用 `enforce_trust` 与
  `enforce_grants`。**签名信任 ≠ 执行信任**：`builtin` / `official` 包两种模式均放行；第三方 `verified` /
  `unverified` 默认必须 `subprocess` 且宿主实测到生效隔离（`bwrap` 或运维 `wrapper`），`inprocess` 仅管理员
  逐包 opt-in 后放行并告警（`execution_denial` 在 `load` 阶段拒绝）；`dev_mode` 与非严格模式保持旧行为；
  未托管包按空授权 fail-closed。
- **inprocess 管理员逐包授权**：`xadmin package inprocess-opt-in <id> [--actor] [--reason]` /
  `inprocess-opt-out <id>` / `inprocess-opt-ins [id]`（复用 `PackageLifecycleEvent`，action 为
  `inprocess_opt_in` / `inprocess_opt_in_revoked`，最新事件决定状态；无新表 / 字段 / 迁移）。
  `--trusted-inprocess` / `XADMIN_PACKAGE_TRUSTED_INPROCESS=1` 只是生成期声明（把模板清单写成
  `sandbox.mode="inprocess"`），不授予执行信任，运行时仍须上述管理员授权。
- **启动安全摘要**：`security_posture_summary()` 返回 `strict` / `strict_reason` / `signature_policy` /
  `worker_isolation`（实测 `effective`）/ `isolation {configured,effective,available}` / `inprocess_opt_in`
  （管理员已授权包 id 列表）（`plugin_trust_policy.py`）；`worker_isolation_status()` 实测 bwrap 与 wrapper：
  `shutil.which("bwrap")` 命中后以与 worker 相同挂载参数 + `/bin/true` 探测（5s 超时，按 bwrap 路径缓存）；
  配置的 `XADMIN_PLUGIN_WORKER_WRAPPER` 同样拼 argv 跑 `/bin/true` 实测，失败回退并记 `probed=false` / `probe_error`；
  `configured` 取 `wrapper|auto|bwrap|off`，`effective` 取 `wrapper|bwrap|none`，二进制存在但 userns / 挂载 `/proc`
  被拒时 `available=false`、`effective=none`。
  启动日志在严格模式关闭且非 pytest 时输出告警，提示生产环境设置 `XADMIN_PLUGIN_STRICT_SECURITY=1` 并关闭 `DEBUG`。
- **启动期清单严格开关（勿与严格安全模式混淆）**：`XADMIN_PLUGIN_STRICT=1`（`true` / `yes` / `on`）
  只作用于启动期清单自检 `validate_installed_packages()`：存在坏清单或校验问题时抛
  `ImproperlyConfigured` fail-fast，默认宽松只告警。它与运行时严格安全模式
  `XADMIN_PLUGIN_STRICT_SECURITY` 作用域不同、互不影响，不是同一开关。
- **`doctor` 自检**：`runtime_security_findings()` 生成 `level=pass|warn|fail` 条目（名称「插件运行时安全」）：
  严格模式 + `effective ∈ {bwrap,wrapper}` 通过；`unknown` → warn；`effective=none` → **fail**（`doctor`
  显示 ❌ 并以 exit 1 结束，detail 含 `available=no` 与「第三方插件 subprocess 将被拒绝加载」，fix 提示确认
  bubblewrap 可真实创建隔离命名空间（容器默认 seccomp 常拒绝 userns / 挂载 proc；已实测 `--privileged` 可用）
  或配置 `XADMIN_PLUGIN_WORKER_WRAPPER`）；非严格且原因 pytest → pass，否则 warn。
  严格模式下缺少生效隔离时，第三方 `subprocess` 在加载期被 `execution_denial` 拒绝（不再只是告警）。
- **模板安全默认**：`fullstack-runtime` 等运行时模板默认 `sandbox.mode="subprocess"`（子进程契约：
  `import xadmin_host` + `on_load/on_enable/on_disable/on_unload`）；`XADMIN_PACKAGE_TRUSTED_INPROCESS=1`
  或 `--trusted-inprocess` 只生成 `mode="inprocess"` 版本，运行时仍需管理员 opt-in。

## 二、授权账本与撤销收敛

- **声明 ≠ 授权**：清单 `permissions` 只是申请；托管包（有 `PackageInstallation` 记录）的生效权限是
  `授权账本 ∩ 清单声明`，由 `PackagePermissionGrant` 承载；CLI `xadmin package grant|revoke|grants` 写账本
  （拒绝通配 `*`，允许 `prefix.*`；未托管包 `XADM-PKG-301`；非法权限名 `XADM-PKG-103`）。
- **变更即收敛**：`grant_permissions` / `revoke_permissions` 在同一个 `transaction.atomic()` 内写授权账本、
  推进受影响包的 `permission_generation`（`bump_permission_generation`）并写审计事件，任一步失败整体回滚。
  DB 控制面下 `RuntimePluginHost.sync()` 只按该包的 `permission_generation` 判定 dirty 并执行
  `manager.reload()`（载荷 `reloaded` 列表），不会因授权变更全量重载其他包。
  `_permission_generations_locked()` 读取失败返回 `None`：本轮跳过授权对账、保持已应用权限代次不变，
  载荷 `permission_generations` 展示上次已应用代次；阻断问题 / 完整性拒绝 / 同步异常分支在权限脏且插件运行中时
  同样 fail-closed（停用卸载，不推进已应用代次）。
- **撤销重载失败立即 fail-closed**：权限代次变化后 `reload` / 同步失败时，宿主立即停用并卸载旧上下文
  （执行门禁拒绝的情形另把管理器状态置 `failed`），不推进该包已应用权限代次、保留 dirty，使后续 `sync()`
  继续重试；`sync` 载荷 `permission_reload_failed` 列出失败包。`_deactivate_locked` 在 `disable` 失败时仍尝试
  `unload` 清理旧上下文；停用失败时 `_fail_close_permission_locked` / `_apply_integrity_locked` 兜底把运行中
  `context.security_context` 替换为空权限并在 `metadata` 标记 `revoked=true`。
- **激活与授权代次分离**：`RuntimePluginControl.generation` 是激活 revision，只由安装 / 启停 / 升级推进；
  `grant` / `revoke` 只推进包级 `permission_generation`，不改变激活 revision。`RuntimePluginState` 新增
  `activation_claim_generation`（默认 `-1`）/ `activation_claim_owner`（默认空）/ `activation_claim_at`（可空，
  迁移 `0008_runtime_plugin_activation_claim.py`）；`activated_generation` **只表示成功完成**的代次，不再代表申领中。
  `claim_activation_state(package_id, generation, *, owner="", ttl_seconds=None) -> (claimed, activated_generation)`：
  已成功（`activated >= generation`）或存在未过期活跃 claim（`claim_generation >= generation` 且 `claim_at` 在 TTL 内）
  返回 `False`；过期或无时间戳旧 claim 可被接管。TTL 默认 `120s`，环境变量
  `XADMIN_PLUGIN_ACTIVATION_CLAIM_TTL_SECONDS` 可覆盖（非法值回落默认；测试可 `ttl_seconds=0` 立即接管）。
  `commit_activation(package_id, generation, *, owner="")` 条件匹配 claim 且 `activated < generation` 时推进
  `activated_generation=generation` 并清空 claim；`rollback_activation_claim` 仅清空匹配 claim、**不修改**
  `activated_generation`（`previous` 参数仅为签名兼容）；`reset_activation` 同时清空 `activated_generation` 与 claim 三字段；
  `claim_activation` 为“申领 + 立即提交”兼容包装。
- **激活流程与崩溃恢复**：进程级 owner 为 `hostname:pid:随机串`；仅申领成功者执行 `on_activate`，同一 revision
  只有 leader，授权 / 撤销不会重跑。回调成功与无 `on_activate` 回调分支都必须 `commit_activation` 成功才更新
  `_activated_ids` / `_activation_checked` 并写 ok 事件；回调失败（含 `BaseException`）回滚 claim 并清空进程内跟踪，
  释放失败记录到进程内 `_pending_activation_rollbacks` 下轮先重试；commit 失败按失败处理并退避重试。
  同一 `(package_id, generation)` 连续失败前两次立即重试、第 3 次失败后 2s 起指数退避（上限 `30s`）；无回调分支
  按 `status.callbacks` 缓存且不写激活事件。非 leader 不记 `_activated_ids`、不执行 `on_deactivate`；进程在
  `on_activate` 中崩溃后，其他进程等 TTL 过期可接管重试（`test_plugin_runtime_generations.py` 有崩溃模拟）。
  **语义边界**：`on_activate` 成功但 commit 失败时副作用可能已执行 → at-least-once，只保证 `activated_generation` /
  成功事件各一次，插件应自行幂等；`_pending_activation_rollbacks` 仅进程内内存；激活流程不再直触
  `manager._records`，经 `LifecycleHostPort.get_record` 读取状态。
- **账本读取异常**：`package_granted_permissions` 读取异常改为 warning 级日志并记录进程内降级状态
  （`record_grant_ledger_failure`；成功读取按读前 token 调 `record_grant_ledger_success` 恢复，避免旧成功覆盖更晚失败），
  仍按未托管语义交由严格模式 `enforce_grants` fail-closed 兜底；降级状态经 `health` / `status` 暴露（见 §四）。
- **审计**：`grant` / `revoke` 与生命周期转换写 `OperationLog(module="plugin:lifecycle")` 与
  `PackageLifecycleEvent`；授权事件与账本变更同事务，写事件失败会回滚授权。

## 三、Worker 隔离（`sandbox.mode="subprocess"`）

实现位于 `lifecycle_worker_env.py`；持久 worker 与一次性 `SubprocessSandbox` 共用同一最小环境、`host_import_boundary.py`
与 wrapper / bwrap 选择，`inprocess` 不是安全沙箱。**宿主导入边界单一来源**：`ALWAYS_BLOCKED_MODULES`（`common` / `server`
2 项按名拦截）+ `HOST_APP_MODULES`（17 个宿主 app 顶层名按 `PathFinder` 来源路径判定，site-packages 同名第三方库放行）；
Django app registry 动态发现的额外宿主 app 顶层名与目录叠加（跳过 venv / site-packages 与 tests 配置，仅传名 / 目录，
不读不传配置值或密钥）。

- **环境白名单**：只透传 `PATH` / `LANG` / `LC_ALL` / `LC_CTYPE` / `TZ` / `TMPDIR`，固定
  `PYTHONIOENCODING` / `PYTHONDONTWRITEBYTECODE` / `PYTHONUNBUFFERED`，不继承宿主 `os.environ` 与 `PYTHONPATH`。
  一次性 `SubprocessSandbox._worker_env` 复用该白名单，`PYTHONPATH` 仅由宿主 `sys.path` 组成，插件可经
  `extra_env` 显式追加；`sandbox.spawn` / `execute_remote` 的外部目标不能再读取宿主敏感环境或直接导入宿主模块。
- **隔离数据目录**：`XADMIN_PLUGIN_DATA_DIR_ROOT` 或 `<module_root.parent>/.plugin-data/<package_id>`，
  注入 `XADMIN_PLUGIN_DATA_DIR` / `HOME` / `TMPDIR`（创建失败仅告警）。
- **隔离模式 `XADMIN_PLUGIN_WORKER_ISOLATION`**：
  - `auto`（**默认**）：`bwrap` 找到且探测可创建隔离命名空间才启用内置最小只读绑定隔离；缺失或探测失败
    （userns / 挂载 `/proc` 被拒）则告警并回退无 OS 隔离启动。
  - `bwrap`：要求使用内置 bwrap，缺失或探测失败时同样回退并告警。
  - `off`（及 `0` / `false` / `no`）：显式关闭，仅环境白名单 + rlimit。
  - 非法值：告警后回落 `off`。
- **内置 bwrap 挂载面**：`--die-with-parent --new-session --unshare-all`（独立 PID / 网络等命名空间）+
  `--tmpfs /`（空根）+ `--proc /proc` + `--dev /dev` + `--tmpfs /tmp`；随后只读绑定存在的系统必要路径
  （`/usr` `/bin` `/sbin` `/lib` `/lib64` `/etc/ld.so.cache` `/etc/alternatives` `/etc/localtime`
  `/etc/passwd` `/etc/group` `/etc/nsswitch.conf` `/etc/ssl` `/etc/ca-certificates`）、Python 运行时
  （venv 根或解释器目录、解释器、真实解释器与基础前缀）、目标 worker 脚本（持久 `lifecycle_worker_server.py` 或一次性 `sandbox_worker.py`）、插件 `module_root`；
  隔离数据目录以 `--bind` 可写挂载并 `--chdir` 到插件根。**不绑定宿主根、项目目录、`config.yml`、`.env` 与备份目录**，
  `--unshare-all` 同时断开网络。
- **优先级**：`XADMIN_PLUGIN_WORKER_WRAPPER`（运维注入的隔离命令前缀，`shlex.split`）最高优先，
  高于内置 bwrap；空值或解析失败告警回退基础命令。
- **镜像依赖**：`xadmin-server/Dockerfile` / `Dockerfile-base` / `Dockerfile-dev` 的 APT 依赖已加入
  `bubblewrap`。2026-12-18 实际构建 `xadmin-server:verify`（linux/arm64，1.65 GB，约 50s，构建期
  `--build-arg APT_MIRROR=http://mirrors.huaweicloud.com` 加速）并以 `uid=1001` 实测：镜像内 `bubblewrap 0.12.0`；
  默认非特权容器（镜像默认 seccomp）报 `No permissions to create a new namespace`，`--security-opt
  seccomp=unconfined` 仍在 `--proc /proc` 处 `Operation not permitted`，仅 `--privileged` 下 7/7 PASS。
  不要把 `--privileged` 作为默认部署建议。
- **严格模式按实测结果判定**：`auto` / `bwrap` 找不到 bwrap 或探测失败时仍告警回退，但
  `worker_isolation_status()` 的 `effective` 为 `none`，严格模式下第三方 `subprocess` 会在 `load` 被
  `execution_denial` 拒绝，`doctor` 报 fail。
- **一次性子进程沙箱同一基线**：`SubprocessSandbox` 与持久 worker 共用最小环境白名单、`_HostImportBlocker`
  （阻止导入 `common` 与宿主业务顶层模块）、`worker_command` 的 wrapper / bwrap 选择；POSIX 下以
  `start_new_session=True` 启动，超时 / 回收按进程组 `SIGKILL` 并清理管道，孙进程不再泄漏。
  动态边界经内部环境变量 `XADMIN_SANDBOX_BLOCKED_MODULES` / `XADMIN_SANDBOX_BLOCKED_ROOTS`（`os.pathsep` 分隔）
  传给一次性 worker，写入在 `extra_env` 之后防覆盖，worker 执行目标前从 `os.environ` 移除。
  `_HostImportBlocker` 同时拦截静态 + 动态顶层名，并用 `importlib.machinery.PathFinder.find_spec` 探测来源路径：
  origin / 包目录落在被禁宿主根（排除插件 `module_root`、Python 运行时 / venv / site-packages）即抛 `ImportError`；
  `tests.*` 测试目标、stdlib、venv 第三方库、插件自带模块保持可用。无受信导入逃生口（`trusted_host_imports` /
  `trustedHostImports` 已删除，`PluginContext.execute_remote` 不暴露）；无 Django / 未就绪的独立脚本仅用 `ALWAYS_BLOCKED_MODULES`
  + `common` 根；本质仍是 Python 导入拦截（恶意目标可篡改
  `sys.meta_path` 绕过，OS 边界仍依赖 bwrap / 容器），且仅拦截 import、不阻止进程读文件系统（文件系统限制靠 bwrap）。
  清单 `sandbox` 六项数值有上限（`timeoutMs ≤ 300000`、`maxConcurrency ≤ 64`、`circuitBreakerThreshold ≤ 100`、
  `resetMs ≤ 3600000`、`memoryMb ≤ 4096`、`cpuSeconds ≤ 3600`，超界 `XADM-PKG-102`），`InProcessSandbox`
  工作线程池硬上限 64，执行状态有界（`MAX_TRACKED_KEYS=1024`）。
- **清理执行与状态清理**：生命周期清理回调（`on_disable` / `on_unload`）走独立并发桶 `cleanup:<key>`
  （业务桶占满不拒绝清理），持续绕过熔断且不写业务统计（`inprocess` / `subprocess` / 一次性 `cleanup` 模式一致），
  仍受超时与异常归一化约束；`_ConcurrencyGate` 只淘汰 `active == 0` 的空闲桶（在途不误驱逐）；
  `SubprocessSandbox.discard(key_or_prefix, prefix=None)` 与 `SandboxManager.discard` 统一判定一次精确 / 前缀语义
  （避免共享熔断器二次清理误删前缀兄弟键）。
- **其余边界**：`rlimit` 为 POSIX best-effort——持久 worker 仅 `memoryMb > 0` 施加 `RLIMIT_AS`，**不施加累计 `RLIMIT_CPU`**；
  一次性 `SubprocessSandbox` 按 `memoryMb` / `cpuSeconds` 施加 `RLIMIT_AS` / `RLIMIT_CPU`；`0` 不设限。无 seccomp；bwrap 需要系统安装 `bwrap` 且允许 user namespace / 特权；
  不信任代码生产环境仍建议容器隔离。完整挂载细节与实测边界见
  [plugin-limitations-and-roadmap.md](../guide/plugin-limitations-and-roadmap.md) §1.2 / §1.14。

## 四、本地落位目录完整性复核

实现位于 `plugin_runtime_integrity.py`。

- **可信锚点**：不以插件目录自带的 `.xadminpkg-checksums` 为信任根。复核以安装记录
  `PackageInstallation.artifact_sha256` 为锚，读取同摘要 `PackageArtifact`（DB 不可用时回退制品目录）；
  先校验归档字节 SHA-256 与锚一致，再从已验签归档解析 `checksums.txt`、`xadmin.json` 和条目清单，构造预期文件树。
  目录内的 `.xadminpkg-checksums` 仅作参考副本，改写它无法让篡改通过。缺 `artifact_sha256` 或制品库锚点时
  显式 `skipped` 并告警，同时作为阻断问题（`strict` 下不加载）。仅对 `source="runtime_archive"` 的托管包复核；
  目录复制 / 开发模式与未托管包跳过。
- **复核内容**：递归覆盖整个落位目录与前端扩展目录（`<extensions_dir>/<frontend_id>/<frontend_version>/`）：
  缺失、摘要不一致、未列入清单的多余文件 / 目录、清单格式错误 / 清单缺失、`xadmin.json` 的 `id` / 版本与安装记录不一致
  均报 `XADM-PKG-402`。拒绝符号链接与非常规文件；全路径 resolve 后必须位于所属根内。`frontend/` 文件同样按归档清单校验。
  扫描忽略 `__pycache__/`、`*.pyc`、`*.pyo`（与打包默认忽略同源）；受统一包锚定的前端版本目录拒绝独立覆盖 / 移除
  （`XADM-PKG-428`，需重装或移除整个 `.xadminpkg`）；制品入库失败（超限无目录回退等）安装 fail-closed `XADM-PKG-427`。
  公开扩展索引 / 资产端点：清单结构非法（缺 `entry` / `files`）跳过；清单解析、信任判定按清单 mtime/size + 策略 +
  可信公钥目录指纹进程内缓存；资产返回前校验 `files` SHA-256，不一致拒绝 404 并告警；扩展目录只接受版本化布局 `<id>/<version>/`。
- **先校验快照再加载**：托管包首次加载、`reload`、watcher 触发的重载以及同版本 `upgrade` 替换后，先把落位目录复制到
  私有 `0700` 临时快照（复制时不跟随符号链接），在快照上完成上述复核；通过后原子替换生效目录，随后才允许 manager
  加载 / 重载。拒绝时不切换生效目录，升级流程恢复原版本，`strict` 下停用违规包；不能绕过快照复核直接加载新代码。
- **策略 `XADMIN_PLUGIN_LOCAL_VERIFY`**：`strict`（**默认**，阻断加载：`sync()` 停用并跳过该包）/
  `warn`（记录问题与告警但仍加载）/ `off`（跳过复核）；非法值告警后回落 `strict`。
- **控制面不可用与缓存**：读取 `PackageInstallation` 异常时显式返回 `unavailable`（blocking，`XADM-PKG-402`），
  `strict` 下拒绝加载并停用违规包、`warn` 告警放行、`off` 跳过，绝不把读取异常当作「未托管跳过」；
  复核结果按包 / 制品摘要 / 版本 / 模式 / 安装根 / 目录指纹在进程内有界缓存（512 条，指纹只做 `scandir` + `lstat`），
  列表 / 健康 / 同步未变化包直接命中缓存；`promote` 与显式 `verify` 强制重算。归档读取复用有界流式
  `read_zip_bounded`（4096 条目 / 单条 32 MiB / 总量 128 MiB）。
- **只读校验命令**：`xadmin runtime verify <id> [--dir] [--json]` 输出 `integrity`（`ok` / `mismatch` / `skipped` / `unavailable`）、
  `mode`、`problems` 与 `ok`；不一致退出码非 0，未知插件 `XADM-PKG-301`。
- **查询面**：`runtime list` / `status` / `health` 的每个插件条目带 `integrity` 字段（`ok` / `mismatch` / `skipped` / `unavailable`），
  保留 `error` 并新增结构化 `error_details: [{source: manager|integrity|host, code, message}]`（`health` 顶层汇总项另带 `package` 字段）。
- **降级标记 `degraded`（已实现三项）**：`health()` 与 `status()`（含未知包 `XADM-PKG-301` 分支）顶层输出
  `degraded`；`list` 条目不含该字段。结构：
  - `permission_ledger: {active: bool, message: str, since: str, failures: int, last_success_at: str}`：
    `active=true` 表示 `package_granted_permissions` 最近读取控制面授权账本失败（`message` 保留最近错误摘要，
    `since` 首次失败时间，`failures` 累计次数，`last_success_at` 最近成功时间）；后续成功读取（token 不早于最近失败）
    自动恢复 `active=false` 并清空 `message` / `since` / `failures`。
  - `integrity: {active: bool, mode: "strict|warn|off|unknown", unavailable: int, mismatch: int, message: str}`：
    `active = mode ∈ {warn, off, unknown} 或 unavailable > 0 或 mismatch > 0`；`strict` 且全部 `ok` / `skipped` 时为 `false`；
    `health` 汇总已计算插件条目的 integrity（不重复重算），`status` 复用单包结果、未知包计数为 0。
  - `worker_isolation: {active: bool, configured: str, effective: str, available: bool, message: str}`：
    `effective == "unknown"` 或（`configured != "off"` 且 `effective == "none"`）时 `active=true`；
    显式 `configured == "off"` 且 `effective == "none"` 为 `false` 并说明；`bwrap` / `wrapper` 生效为 `false`。
  `health()["ok"]` 仍只由 `problems` / `errors` 决定，不因 `degraded` 改变。

## 五、runtime 路由：权限点、公开路由与只读视图

实现位于 `routes.py` 与 `server/middleware.py`。

- **保留前缀**：`PluginContext.register_route` 与 `xadmin_host.register_route` 强制
  `^/api/xadmin-ext/<package_id>/`，越界抛 `RuntimeRouteError`；不遮蔽宿主 URL。
- **路由元数据**（`_prepare_route_metadata`）：
  - `permission`：非空字符串，经规整后写入 `metadata["permission"]`；中间件在已登录前提下校验用户权限码
    （`get_user_permission_codes(user, method)`），支持 `*` 与 `prefix.*` / `prefix:*` 通配，超管直接放行；
    权限表 / 缓存异常 fail-closed（按无权限处理）。
  - `public`：必须为布尔值；为 `true` 时该 pattern 必须在清单 `runtime.publicRoutes`（camelCase，严格校验
    每项以宿主保留前缀开头，否则 `XADM-PKG-102`）中声明，登记为 `public=true, requires_auth=false`。
  - 其余情况强制 `requires_auth=true`。
- **中间件行为**（`RuntimePluginRouteMiddleware`，认证辅助在 `server/runtime_route_auth.py`）：认证复用宿主 DRF
  `DEFAULT_AUTHENTICATION_CLASSES`（Cookie JWT / PAT 等），不读取 Django session 预置的 `request.user`、不把
  session 当认证结果；未登录返回 401 JSON（带 `WWW-Authenticate`）。Cookie 通道的非安全方法在 public 旁路与认证之前
  校验同源 `Origin` 或可信 `Referer`：两者都缺失 / 不匹配即 403（无 Cookie 凭证则 401）；Bearer / PAT 头凭证不受此限。
  认证通过后依次执行 `enforce_auth_policy`（失败 / 超时 / 熔断 / 并发满 / 显式拒绝均 403，超管同样生效）与
  `permission` 权限码校验（无权限 403，`detail="无权访问该插件路由"`）；响应须为 `HttpResponse`。
- **边界**：普通 runtime handler 不经 Django URL 解析与 DRF 视图派发，因此**不执行**视图级 `permission_classes` 与
  DRF throttling（`APIView` 作为 handler 时仍由其自身 `dispatch` 执行）；由上述认证、`metadata.permission`、
  `core.auth.policy` 与权限点守护。
- **鉴权开关**：`XADMIN_RUNTIME_ROUTE_AUTH=0/false/no/off` 仅在 `DEBUG` 或 `XADMIN_DEV_MODE` 为真时生效；
  其余环境忽略该开关并输出一次告警（不再静默关闭全站插件路由鉴权）。
- **只读路由表**：
  - HTTP `GET /api/xadmin/plugins/routes`（权限点 `routes:SystemPlugin`，挂在 `SystemPlugin` 页面下），
    返回 `describe_runtime_routes()` 快照；
  - CLI `xadmin runtime routes [--json]`（服务实现 `xadmin_cli/runtime_routes.py`）；
  - 每条含 `pattern` / `methods` / `package_id` / `name` / `requires_auth` / `public` / `permission` / `metadata`。

## 六、扩展点执行策略与贡献级熔断

- **宿主保留与敏感点**：标准扩展点（9 个）与 `metadata` 中的 `execution` / `security` / `host_owned` 键属宿主
  保留面：`PluginContext.define_extension_point` 尝试定义 / 覆盖标准点或带保留元数据的宿主点抛
  `ExtensionPointError`（`XADM-PKG-411` / `XADM-PKG-412`，`reason` `host_point_protected` / `reserved_metadata`）；清理撤销时按快照完整恢复 `stability`
  与 `metadata`。敏感点 `core.auth.policy` / `core.http.interceptor` / `core.menu.provider` 声明
  `metadata.security.host_opt_in=True`，即使自定义注册表尚未注册标准点也按 `HOST_OPT_IN_POINTS` 兜底拦截
  （拒绝注册不污染注册表），第三方注册贡献须宿主开启 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS`
  （`builtin` 与 `PermissionPolicy(dev_mode=True)` 免开关）。`core.menu.provider` 节点还须过字段白名单
  （`name` / `pk` / `path` / `component` / `meta` / `parent` / `children` / `count` / `rank` / `redirect`）、
  path / component / meta（≤16 KB）/ 深度（≤8）校验；动态提供方非法节点被过滤并告警，静态注册非法抛
  `RuntimeRouteError`。
- **异常不穿透**：扩展点 `call` / `call_first` / `chain` 对 `BaseException`（含 `SystemExit`）按原有
  `error_policy` 隔离并记录 `ExtensionFailure`；生命周期回调中的 `BaseException` 由沙箱归一化。
- **按点声明**：9 个标准点全部在 `standard_points.py` 的 `metadata.execution` 声明 snake_case 策略
  `executor` / `timeout_ms` / `max_concurrency` / `circuit_breaker_threshold` / `breaker_scope="contribution"`（Hub 兼容 camel 输入）：
  - `core.lifecycle.hook` 5000ms / 4 并发；`core.auth.policy` 1000ms / 8；`core.search.provider` 800ms / 4；
    `core.data.export_formatter` 60000ms / 2；`core.notification.channel` 10000ms / 4；
    `core.ai.action` 30000ms / 4；`core.approval.biz_renderer` 3000ms / 4；`core.menu.provider` 3000ms / 4；
    `core.http.interceptor` 2000ms / 4；熔断阈值均为 5。
- **Hub 解析**：`ExtensionHub._policy_for_point` 读取 `metadata["execution"]` 构造 `SandboxPolicy`
  （缺失回落 `SandboxPolicy(timeout_ms=5000)`）；`executor: "inline"` 表示直连不经过沙箱（当前标准点均为 `hub`）。
- **贡献级熔断键**：执行键 `extension.<point_id>.<contribution_id>`，单个贡献失败只打开自身熔断器，
  不影响同点其他贡献；`ExtensionPointRegistry` 在调用执行器时按签名透传 `contribution_id` 关键字；
  贡献卸载 / 替换或插件 `remove` 时清理对应执行状态（`discard`），统计 / 熔断 / 并发桶有界（`MAX_TRACKED_KEYS=1024`），
  扩展签名判断缓存改弱引用避免持有已卸载 provider。
- **慢调用告警**：单次执行 `elapsed_ms >= 1000` 时输出警告日志（`point` / `contribution` / `elapsed_ms`）。
- **点级熔断与并发**：`CircuitBreaker.configure(key, threshold, reset_ms)` 在每次 `execute` 按生效
  `SandboxPolicy` 注入点级阈值 / 冷却；未声明 `execution` 的点沿用 manager 默认策略，不被默认 policy
  覆盖阈值。`inprocess` 按调用 key 分桶计并发（不再按 `maxConcurrency` 数值跨点共享信号量），超时与后台
  结束竞争时并发名额只归还一次（超时当场归还）；有界 daemon 线程池硬上限 `min(2 × max_concurrency, 64)`，
  超时错误文案明确「Python 线程不可强杀，后台任务仍会继续运行到自然结束」。
- **应急旁路**：`XADMIN_DISABLED_EXTENSION_POINTS`（环境变量或同名 Django settings，逗号 / 空白分隔）禁用扩展点，
  语义不变（`call` 空报告 / `call_first` 返回 `default` / `chain` 返回 `(initial, 空报告)` / `call_contribution` 返回 `None`）。

## 七、深度校验与供应链

- **`xadmin package validate <path> --deep [--strict]`**：单包路径才做深度校验；`--deep` 默认即严格
  （`strict = strict or deep`），`--strict` 单独使用也隐含 `--deep`；注册表模式跳过深度校验。
  - `XADM-PKG-501`：AST 导入边界（模块级 + 函数 / 类内延迟导入、源码语法错误）；允许 `xadmin.sdk` /
    `common.plugin_sdk` / `common.core.modules`。
  - `XADM-PKG-502`：种子 / 权限点对账（种子目录、`manifest.json` / `menu.json` / `menumeta.json`、
    模块菜单声明）。
  - `XADM-PKG-503`：前端贡献与词条（`frontend.extensions` 须含源码、`locales/zh-CN.yaml ↔ en.yaml` 对称、
    后端 `locales/*.json` 对称）与**前端导入边界扫描**（扩展源码与 `frontend/` 构建产物禁止 `@/`（`@/sdk/` 除外）、
    `@build/`、宿主模块与相对越界路径）。
  - `XADM-PKG-504`：四向对账（菜单种子 `component` / `name` ↔ 前端 `pages` ↔ 权限点 ↔ 清单 / 种子）。
- **SBOM（`sbom.json`）**：`package build` 优先解析 `uv.lock` / `pnpm-lock.yaml` / `package-lock.json` 产出
  resolved 依赖（`{ecosystem,name,requirement,source,resolved?}`），无锁文件时回退 `pyproject.toml` /
  `package.json` 的声明依赖。
- **漏洞扫描**：`XADMIN_PACKAGE_AUDIT=1`（真值）时调用可用的 `pip-audit` 与 `npm audit`，结果写入构建载荷的
  `audit` 字段（工具缺失 / 解析失败按 `skipped` 记录，不崩溃）；`XADMIN_PACKAGE_AUDIT_STRICT=1` 时发现漏洞
  以 `XADM-PKG-405` 阻断构建。`xadmin package build --audit`（或 `options["audit"]` / 环境变量）可显式开启 / 关闭扫描。
- **归档与签名**：`package verify` 校验条目路径、`checksums.txt`、`sbom.json`、清单与 Ed25519 签名；
  生产默认 `signed-only`，验签通过写 `trust_level="verified"`。**统一归档（D-5）**：外层 `signature.ed25519` 覆盖
  `checksums.txt`（含 `frontend/`）保证归档完整性；内层 `xadmin.extension.json` 的签名 + 可信公钥目录是前端索引 /
  资产信任根。打包（`package build --frontend-dir`）、安装（`runtime install/upgrade`）与托管侧同按全局
  `XADMIN_PACKAGE_SIGNATURE_POLICY`：`signed-only` 下外层与内层缺一不可，内层未签 / 未受信直接 `XADM-PKG-403`
  且不落位一半；`allow-unsigned` 下未签放行但告警且生产不进索引。
  多节点自动拉取（`record_installation=False`）固定 `allow-unsigned`：次级节点只比对控制面记录的 `artifact_sha256`
  与制品字节 SHA-256，不复验外层 Ed25519 签名（验签发生在首个安装 / 升级节点，控制面库是信任根）。

## 八、领域事件事务出箱与失败可观测

- **事务绑定**：`enqueue_domain_event` 在 Django 事务块内注册 `transaction.on_commit` 延迟入箱（业务事务回滚
  不产生 outbox 行），非事务场景立即写入；按 `event_id` 幂等。
- **失败计数**：入箱失败不阻断业务，`outbox_enqueue_failure_stats()` 返回失败计数与最近错误（结构化日志
  只含 `event_id` / `name` / `source`，不含 payload）。
- **分派与循环**：`xadmin_outbox dispatch --loop [--interval 5] [--limit 100] [--json]` 按间隔持续投递，
  SIGINT / Ctrl-C 干净退出；SIGTERM 会跑完当前轮再退出并释放本 owner 的 `processing` 行（`attempts` 保留、epoch 递增）。
  出箱处理按 epoch / owner fencing，晚到的 worker 不能覆盖已 `delivered` / `dead` 的行；单次分派、DLQ 回放与列表命令见
  [plugin-runtime-lifecycle.md](plugin-runtime-lifecycle.md) §四。

## 九、真实剩余边界

- `inprocess` 是进程内线程池，不是安全沙箱（超时不能强杀线程）；不受信代码应使用 `subprocess`。
- bwrap 依赖系统 `bwrap` 与 user namespace / 特权；镜像 Dockerfile 已加入 `bubblewrap` 并已构建实测：默认
  非特权容器不能创建 userns / 挂载 `/proc`（`--privileged` 实测 7/7 PASS）；bwrap 不可用或探测失败时
  `auto` 仍回退无 OS 隔离并告警，严格模式下 `doctor` 报 fail 且第三方 `subprocess` 被拒绝加载；无 seccomp；
  `inprocess` 与无隔离 worker 下同用户可读宿主文件、可联网。
- 完整性复核只覆盖 `runtime_archive` 托管包；目录复制 / 开发模式与未托管包不参与；缺少制品锚点或控制面安装记录
  读取失败（`unavailable`）在 `strict` 下阻断，`warn` / `off` 策略会放行；缓存命中依赖目录指纹（`scandir` + `lstat`），
  不读文件内容。
- 本地完整性锚定已验签归档与 `PackageArtifact.artifact_sha256`，不依赖可被本地改写的 `.xadminpkg-checksums`；
  `verified` 仍绑定验签 + 安装记录。复核与快照切换之间不承诺抵御拥有落位目录写权限的宿主用户并发改写。
- 一次性 `SubprocessSandbox` 与持久 worker 共用隔离基线，但 `inprocess` 下调用 `execute_remote` 仍取决于
  `sandbox.spawn` 授权与清单/宿主策略；默认 bwrap 仅绑定目标 worker 脚本与 `module_root`，不绑定项目 / 配置目录。
- 公开路由只校验「清单声明 + 前缀」，不额外要求管理员逐条授权（复用清单信任与安装流程）。
- 深度校验为静态扫描（不解析动态导入语义）；跨仓前端文件只校验包内扩展目录与 `locales`。
- SBOM 依赖解析以锁文件优先，锁文件与声明不一致时以锁为准；漏洞扫描依赖外部工具与网络，缺失时记 `skipped`。
- 发布流水线（`publish-sdk.yml` / `publish-cli.yml` / `publish-xadmin-cli.yml`）已就绪且默认 `dry_run=true`，
  真实发布需 registry / 私有源凭据与包名归属；多宿主静态矩阵（`plugin-compat-matrix.yml`）与 watch 预算门禁已接入 CI，
  已发布 5.1.0 / 5.1.1 镜像不含插件运行时框架（安装级矩阵脚本 `run_plugin_host_matrix.py` 报 `host_unsupported`），
  待包含插件框架的新版本镜像发布后复跑
  （见 [plugin-distribution-and-ops.md](../guide/plugin-distribution-and-ops.md) §七/§七之二）。
- **Linux bwrap 实机验证**：`scripts/verify_worker_bwrap_linux.sh` 在 OrbStack `--privileged` 容器内对最新代码实测
  7/7 PASS（只读 `module_root` / 可写数据目录 / 拒绝写 `module_root` / 拒绝读取宿主与工作区秘密文件 / 断网 /
  默认 `auto` 与 `off`/wrapper 选择 / 真实 `PersistentPluginWorker` 启停与 `invoke`）；实测修复 venv 解释器符号链接
  被重复嵌套绑定导致 `bwrap` 挂载失败的缺陷。2026-12-18 用当前工作区构建的真实镜像复跑：默认容器仅 1/7 通过
  （worker 报 `No permissions to create a new namespace`），`--privileged` 7/7 PASS；默认容器 `status` 经真实探测
  报 `effective=none`、strict findings fail（有二进制但不可用不再误报 `bwrap/pass`）。非特权 user namespace 与
  seccomp 仍不在内置覆盖范围。
