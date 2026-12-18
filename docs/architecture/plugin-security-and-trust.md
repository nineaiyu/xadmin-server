# 插件安全、信任与运行时边界

> 本文是插件体系**安全与信任面**的收口页：信任判定与严格模式、授权账本与撤销收敛、worker 隔离、
> 本地完整性复核、runtime 路由鉴权、扩展点执行策略、深度校验与供应链、事务出箱。
> 机制总览见 [plugin-framework.md](plugin-framework.md)，流程细节见
> [plugin-runtime-lifecycle.md](plugin-runtime-lifecycle.md)，客观限制见
> [plugin-limitations-and-roadmap.md](../guide/plugin-limitations-and-roadmap.md)。

## 一、信任判定与严格模式

- **信任等级由宿主判定**：`TrustResolver` 只认宿主声明的官方 id / 路径（`builtin`）、验签通过的安装记录
  （`verified`）与其余（`unverified`）；清单自声明的 `kind` 不参与授权。
- **严格模式**：`runtime_strict_security_enabled()` 按「显式 `XADMIN_PLUGIN_STRICT_SECURITY` > pytest >
  `DEBUG` / `DEBUG_DEV` > 默认开启」决策；开启时 `PermissionPolicy` 同时启用 `enforce_trust` 与
  `enforce_grants`：`unverified` 且非 `subprocess` / 非 `dev_mode` 在 `load` 阶段被 `execution_denial` 拒绝；
  未托管包按空授权 fail-closed。
- **启动安全摘要**：`security_posture_summary()` 返回 `strict` / `strict_reason` / `signature_policy` /
  `worker_isolation` 四项（`plugin_trust_policy.py`）。启动日志在严格模式关闭且非 pytest 时输出告警，
  提示生产环境设置 `XADMIN_PLUGIN_STRICT_SECURITY=1` 并关闭 `DEBUG`。
- **`doctor` 自检**：`runtime_security_findings()` 生成 `level=pass|warn` 条目（名称「插件运行时安全」），
  非严格且原因不是 pytest 时给出修复建议「生产环境设置 `XADMIN_PLUGIN_STRICT_SECURITY=1` 并确保 `DEBUG=false`」。
- **模板安全默认**：`fullstack-runtime` 等运行时模板默认 `sandbox.mode="subprocess"`（子进程契约：
  `import xadmin_host` + `on_load/on_enable/on_disable/on_unload`）；需要进程内 `ctx` 的受信插件用
  `XADMIN_PACKAGE_TRUSTED_INPROCESS=1` 或脚手架选项 `--trusted-inprocess` 生成
  `mode="inprocess"` 契约版本。

## 二、授权账本与撤销收敛

- **声明 ≠ 授权**：清单 `permissions` 只是申请；托管包（有 `PackageInstallation` 记录）的生效权限是
  `授权账本 ∩ 清单声明`，由 `PackagePermissionGrant` 承载；CLI `xadmin package grant|revoke|grants` 写账本
  （拒绝通配 `*`，允许 `prefix.*`；未托管包 `XADM-PKG-301`；非法权限名 `XADM-PKG-103`）。
- **变更即收敛**：`grant_permissions` / `revoke_permissions` 写账本后经 `bump_control_generation()` 推进
  `RuntimePluginControl.generation`（并同步 `PackageInstallation.generation` / `RuntimePluginState.generation`），
  生命周期事件 `payload` 带 `generation`。DB 控制面下 `RuntimePluginHost.sync()` 检测到代次变化后，
  对已启用且已加载的包执行 `manager.reload()`（载荷 `reloaded` 列表），使新的权限上下文立即生效。
- **不重复激活**：代次变化只触发热重载；`on_activate` 仍由 `claim_activation(package_id, generation)` 单写，
  同一代次只有 leader 执行，撤销 / 授权变更不会重复触发一次性副作用。
- **审计**：`grant` / `revoke` 与生命周期转换写 `OperationLog(module="plugin:lifecycle")` 与
  `PackageLifecycleEvent`（含代次），失败只告警不阻断。

## 三、Worker 隔离（`sandbox.mode="subprocess"`）

实现位于 `lifecycle_worker_env.py`；仅约束持久 worker 子进程，`inprocess` 不是安全沙箱。

- **环境白名单**：只透传 `PATH` / `LANG` / `LC_ALL` / `LC_CTYPE` / `TZ` / `TMPDIR`，固定
  `PYTHONIOENCODING` / `PYTHONDONTWRITEBYTECODE` / `PYTHONUNBUFFERED`，不继承宿主 `os.environ` 与 `PYTHONPATH`。
- **隔离数据目录**：`XADMIN_PLUGIN_DATA_DIR_ROOT` 或 `<module_root.parent>/.plugin-data/<package_id>`，
  注入 `XADMIN_PLUGIN_DATA_DIR` / `HOME` / `TMPDIR`（创建失败仅告警）。
- **隔离模式 `XADMIN_PLUGIN_WORKER_ISOLATION`**：
  - `auto`（**默认**）：找到 `bwrap` 即启用内置最小只读绑定隔离；找不到则告警并回退无 OS 隔离启动。
  - `bwrap`：要求使用内置 bwrap，缺失时同样回退并告警。
  - `off`（及 `0` / `false` / `no`）：显式关闭，仅环境白名单 + rlimit。
  - 非法值：告警后回落 `off`。
- **内置 bwrap 挂载面**：`--die-with-parent --new-session --unshare-all`（独立 PID / 网络等命名空间）+
  `--tmpfs /`（空根）+ `--proc /proc` + `--dev /dev` + `--tmpfs /tmp`；随后只读绑定存在的系统必要路径
  （`/usr` `/bin` `/sbin` `/lib` `/lib64` `/etc/ld.so.cache` `/etc/alternatives` `/etc/localtime`
  `/etc/passwd` `/etc/group` `/etc/nsswitch.conf` `/etc/ssl` `/etc/ca-certificates`）、Python 运行时
  （venv 根或解释器目录、解释器、真实解释器与基础前缀）、worker 脚本、插件 `module_root`；
  隔离数据目录以 `--bind` 可写挂载并 `--chdir` 到插件根。**不绑定宿主根、项目目录、`config.yml`、`.env` 与备份目录**，
  `--unshare-all` 同时断开网络。
- **优先级**：`XADMIN_PLUGIN_WORKER_WRAPPER`（运维注入的隔离命令前缀，`shlex.split`）最高优先，
  高于内置 bwrap；空值或解析失败告警回退基础命令。
- **其余边界**：`rlimit`（`memoryMb` → `RLIMIT_AS`、`cpuSeconds` → `RLIMIT_CPU`）为 POSIX best-effort，
  默认 256 MB / 300 秒；无 seccomp；bwrap 需要系统安装 `bwrap` 且允许 user namespace / 特权；
  不信任代码生产环境仍建议容器隔离。完整挂载细节与实测边界见
  [plugin-limitations-and-roadmap.md](../guide/plugin-limitations-and-roadmap.md) §1.2 / §1.14。

## 四、本地落位目录完整性复核

实现位于 `plugin_runtime_integrity.py`。

- **校验材料**：归档安装 / 升级时把归档内 `checksums.txt` 原样落为插件目录下的 `.xadminpkg-checksums`；
  仅对 `source="runtime_archive"` 且 `artifact_sha256` 非空的托管包复核（目录复制 / 开发模式与未托管包跳过）。
- **复核内容**：按校验和清单重算落盘文件 SHA-256（文件缺失 / 多出文件 / 摘要不一致 / 清单格式错误 /
  清单缺失），并校验 `xadmin.json` 的 `id` / 版本与安装记录一致；不一致统一报 `XADM-PKG-402`。
- **策略 `XADMIN_PLUGIN_LOCAL_VERIFY`**：`strict`（**默认**，阻断加载：`sync()` 停用并跳过该包）/
  `warn`（记录问题与告警但仍加载）/ `off`（跳过复核）；非法值告警后回落 `strict`。
  仅版本与控制面记录不一致（回滚 / 版本收敛过渡期）时状态仍为 `mismatch` 但不阻断加载。
- **只读校验命令**：`xadmin runtime verify <id> [--dir] [--json]` 输出 `integrity`（`ok` / `mismatch` / `skipped`）、
  `mode`、`problems` 与 `ok`；不一致退出码非 0，未知插件 `XADM-PKG-301`。
- **查询面**：`runtime list` / `status` / `health` 的每个插件条目带 `integrity` 字段（`ok` / `mismatch` / `skipped`）。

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
- **中间件行为**（`RuntimePluginRouteMiddleware`）：public 路由直接放行；否则未登录返回 401 JSON；
  配置了 `permission` 且无权限返回 403 JSON（`detail="无权访问该插件路由"`）；响应须为 `HttpResponse`。
- **鉴权开关**：`XADMIN_RUNTIME_ROUTE_AUTH=0/false/no/off` 仅在 `DEBUG` 或 `XADMIN_DEV_MODE` 为真时生效；
  其余环境忽略该开关并输出一次告警（不再静默关闭全站插件路由鉴权）。
- **只读路由表**：
  - HTTP `GET /api/xadmin/plugins/routes`（权限点 `routes:SystemCodeGen`，挂在 `SystemCodeGen` 页面下），
    返回 `describe_runtime_routes()` 快照；
  - CLI `xadmin runtime routes [--json]`（服务实现 `xadmin_cli/runtime_routes.py`）；
  - 每条含 `pattern` / `methods` / `package_id` / `name` / `requires_auth` / `public` / `permission` / `metadata`。

## 六、扩展点执行策略与贡献级熔断

- **按点声明**：9 个标准点全部在 `standard_points.py` 的 `metadata.execution` 声明
  `executor` / `timeoutMs` / `maxConcurrency` / `circuitBreaker` / `breakerScope="contribution"`：
  - `core.lifecycle.hook` 5000ms / 4 并发；`core.auth.policy` 1000ms / 8；`core.search.provider` 800ms / 4；
    `core.data.export_formatter` 60000ms / 2；`core.notification.channel` 10000ms / 4；
    `core.ai.action` 30000ms / 4；`core.approval.biz_renderer` 3000ms / 4；`core.menu.provider` 3000ms / 4；
    `core.http.interceptor` 2000ms / 4；熔断阈值均为 5。
- **Hub 解析**：`ExtensionHub._policy_for_point` 读取 `metadata["execution"]` 构造 `SandboxPolicy`
  （缺失回落 `SandboxPolicy(timeout_ms=5000)`）；`executor: "inline"` 表示直连不经过沙箱（当前标准点均为 `hub`）。
- **贡献级熔断键**：执行键 `extension.<point_id>.<contribution_id>`，单个贡献失败只打开自身熔断器，
  不影响同点其他贡献；`ExtensionPointRegistry` 在调用执行器时按签名透传 `contribution_id` 关键字。
- **慢调用告警**：单次执行 `elapsed_ms >= 1000` 时输出警告日志（`point` / `contribution` / `elapsed_ms`）。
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
  生产默认 `signed-only`，验签通过写 `trust_level="verified"`。

## 八、领域事件事务出箱与失败可观测

- **事务绑定**：`enqueue_domain_event` 在 Django 事务块内注册 `transaction.on_commit` 延迟入箱（业务事务回滚
  不产生 outbox 行），非事务场景立即写入；按 `event_id` 幂等。
- **失败计数**：入箱失败不阻断业务，`outbox_enqueue_failure_stats()` 返回失败计数与最近错误（结构化日志
  只含 `event_id` / `name` / `source`，不含 payload）。
- **分派与循环**：`xadmin_outbox dispatch --loop [--interval 5] [--limit 100] [--json]` 按间隔持续投递，
  收到 SIGINT / Ctrl-C 干净退出；单次分派、DLQ 回放与列表命令见
  [plugin-runtime-lifecycle.md](plugin-runtime-lifecycle.md) §四。

## 九、真实剩余边界

- `inprocess` 是进程内线程池，不是安全沙箱（超时不能强杀线程）；不受信代码应使用 `subprocess`。
- bwrap 为**可选**内置隔离（依赖系统 `bwrap` 与 user namespace / 特权），无 bwrap 时 `auto` 回退无 OS 隔离并告警；
  无 seccomp；`inprocess` 与无隔离 worker 下同用户可读宿主文件、可联网。
- 完整性复核只覆盖 `runtime_archive` 托管包；目录复制 / 开发模式与未托管包不参与；`warn` / `off` 策略会放行。
- 本地完整性校验基于归档时的 `checksums.txt`，不替代验签；`verified` 仍绑定验签 + 安装记录。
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
  被重复嵌套绑定导致 `bwrap` 挂载失败的缺陷。非特权 user namespace 与 seccomp 仍不在内置覆盖范围。
