# 插件框架专项验证、待办与复跑命令

> 从 [plugin-limitations-and-roadmap.md](plugin-limitations-and-roadmap.md) 拆出的**专项实机验证结论、
> 待决策项与复跑命令**；能力边界与已知限制见该页 §一。
> 机制与上手入口：[plugin-development.md](plugin-development.md)、[plugin-quickstart.md](plugin-quickstart.md)、
> [plugin-framework.md](../architecture/plugin-framework.md)、[plugin-runtime-lifecycle.md](../architecture/plugin-runtime-lifecycle.md)；
> 全量 API：[plugin-api-reference.md](plugin-api-reference.md)、[plugin-api-reference-sandbox.md](plugin-api-reference-sandbox.md)、
> [plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md)、[plugin-api-reference-cli.md](plugin-api-reference-cli.md)、
> [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)。
>
> 口径：只写**当前真实实现与已登记结论**；已关闭项从待办移除。
> 结论以本文 §一 为准；远程 Linux 实机与跨主机多节点见 [plugin-verification-remote.md](plugin-verification-remote.md)。本页最近同步：2026-12-21（标准扩展点全部 `stable`、runtime JSON 存储 / 种子、`@xadmin-io/sdk` 自包含 `.d.ts` 与
> 发布包校验、报表 / 运行期自定义通知渠道 provider、runtime 路由中间件 / 动态菜单、前端 runtime 页面动态宿主、runtime 插件回滚、
> runtime 扩展 CLI / 上传门户 / 前端管理抽屉、配置 Schema 设置页、安装器健康重试、subprocess 声明式事件与 `xadmin_host`、
> `xadmin dev up`/`--isolated-db`/`--container`/`dev clean`、`runtime.seeds` / `clear-storage`、报表渠道动态标签、watcher 规模 /
> 真实流量实测、SDK 发布预演与离线端到端、本轮安全加固；新增：统一 `.xadminpkg` 前后端装配（`--frontend-dir` / `frontend/`）、
> `package adopt` / `migrate-plugin`、独立 `@xadmin-io/cli`（`xadmin-ext`）、`fullstack-runtime` 模板、敏感扩展点 host opt-in、
> `XADMIN_PLUGIN_WORKER_WRAPPER` 与隔离数据目录；本轮新增：多节点制品分发、领域事件 outbox / 重试 / DLQ 与 `xadmin_outbox` 命令；
> 2026-12-18 扩展点执行策略与贡献级熔断、bwrap 绑定、完整性复核、授权代次收敛、路由权限、官方 allowlist 与扩展点治理、一次性沙箱加固、模块声明统一、前端重试、
> 深度校验默认严格与四向、SBOM 审计、发布流水线与 watch 预算）

## 一、专项实机验证结果与覆盖边界

验证批次：2026-12-17，隔离环境（临时容器 / 临时网络 / 临时库与临时目录），未触碰开发栈、既有备份与
远端既有业务容器。结论按项登记如下。

### 1.1 签名 `.xadminpkg` 验签与安装 — PASS（策略已收口）

- **已验证**：真实 Ed25519 密钥矩阵（raw 32B / PEM）生成 / 签名 / 验签；`package build --sign-key` 确定性归档；`package verify --key` 与安装器 `9_package.sh verify --key` 一致；错钥、缺钥、文件 / `signature.ed25519` / `checksums.txt` 篡改均按 `XADM-PKG-403` / `402` 拒绝；`runtime install/upgrade --key` 链路通过，失败保持已装版本。
- **策略收口（2026-12-17 已实现）**：
  - **统一信任库**（`devtools/services/trust_store.py`）：可信公钥目录默认 `<BASE_DIR>/extensions/trusted_keys/*.pub`（`keyId` = 文件名去 `.pub`），带签名归档优先 `--key`，否则逐钥尝试；HTTP `install/upgrade` 传入 `trusted_keys()` 与 `package_signature_policy()`（修复此前无法安装签名包）。
  - **签名策略开关与默认值**：`XADMIN_PACKAGE_SIGNATURE_POLICY` 取 `signed-only` / `allow-unsigned`，`DEFAULT_SIGNATURE_POLICY = "signed-only"`；判定优先级：① 环境变量合法值 → ② Django settings 同名属性合法值 → ③ pytest 环境（`PYTEST_CURRENT_TEST`）`allow-unsigned` → ④ Django `DEBUG` / `DEBUG_DEV` 为真 `allow-unsigned` → ⑤ 生产语义（两者均假）`signed-only` → ⑥ 无 Django 配置（独立脚本）`signed-only`；非法 env / settings 值告警忽略并继续后续优先级；新增 `policy_source()`（`env`/`settings`/`test`/`debug`/`default`），`trust_store_summary()` 增加 `policy_source`（不暴露密钥）。
  - `signed-only` 时未签名归档按 `XADM-PKG-403` 拒绝；生产部署如需安装未签名 `.xadminpkg` 必须显式配置 `XADMIN_PACKAGE_SIGNATURE_POLICY=allow-unsigned`；直接调用 `verify_archive(archive)` 未传 policy 时回退 `signed-only`（生产调用方已显式经 `package_signature_policy()` 解析）。CLI `runtime install/upgrade` 支持 `--trusted-keys` / `--signature-policy`，`package verify` 支持 `--trusted-keys`；带签名归档无 `--key` 且无可信公钥仍 `XADM-PKG-403`。

### 1.2 `restore_db` 恢复演练 — PASS

- **两条真实闭环**：① 测试栈隔离库上 `ops/db_backup.sh`（纯 SQL gzip + `.sha256`）→ 破坏库 →
  `ops/db_restore.sh` 恢复；② 临时容器 + 临时网络上安装器 `scripts/5_db_backup.sh`（custom 格式 `PGDMP`）
  → 破坏库 → `scripts/6_db_restore.sh` 恢复。
- **校验一致**：逐表行数、关键行（含中文 / JSONB / 特殊字符）、`django_migrations`、索引与序列
  （恢复后 `nextval` 连续）均与备份前一致；sha256 自校验通过。
- 覆盖边界：验证为隔离库 / 临时容器演练，未在真实生产数据规模与并发写入下演练（恢复脚本会先停服务）。

### 1.3 HTTPS 与发布 web 镜像配置差距 — PASS（发现已发布镜像滞后）

- **已验证**：自签证书 + 真实 nginx / 发布版 `xadmin-web` 镜像（高端口映射）：HTTPS 200、HTTP→HTTPS 307、TLS 1.2/1.3 可用（1.1 拒绝）、安全头（CSP / `X-Content-Type-Options` / `Referrer-Policy`）在 API 与首页下发、证书缺失 fail-closed。
- **发现（已发布镜像差距）**：已发布 `xadmin-web:5.1.1` 的 `default.conf` 滞后于仓库 HEAD——`/web/health/` 与 `/robots.txt` 使用 location 级 `add_header Content-Type` 截断 `add_header` 继承，导致缺安全头且 `Content-Type` 重复 / octet-stream；仓库 HEAD 已改用 `default_type` 修复，需随**下一个 web 镜像发布**带上。
- 其他口径：重定向依赖 `SERVER_NAME`（`config ssl` 向导要求填写，建议保持必填）；HSTS 默认未下发，仅 Django `SECURITY_HTTPS_ENABLED=true` 时启用。

### 1.4 跨版本升级（5.1.0 → 5.1.1）— 本机隔离 PASS；远端 LIVE BLOCKED

- **本机隔离容器 PASS**：真实 5.1.0 / 5.1.1 server 与 web 镜像 + 真实 PG / Redis 跑通 `install (5.1.0)` → 写探针数据 → `upgrade 5.1.1`：preflight（磁盘 ≥5 GiB / 容器健康 / 备份目录可写）、DB 与配置备份、`upgrade_check`（`inplace-none`）、`upgrade_ledger --apply`、`migrate`、`post_upgrade`、健康检查、探针数据与密码保留、回滚指引有效；旧镜像默认保留，备份可 `pg_restore` 复核。
- **远端 LIVE BLOCKED**：远端测试机根分区仅约 3.53 GiB 可用，不足以容纳两套镜像 + 数据库 / 备份，且需保证宿主既有容器零影响；本轮仅只读盘点。下一步见 §二。
- **观察项（已收口）**：`verify_app_health` 在 5.1.0 启动后容器已 healthy 但 `/api/common/api/health` 的 `celery_status` 需数秒转 `true`（短暂波动，非阻断）；已新增 `wait_app_health_api` 有限重试（默认 12 次 × 5s，核心 `status` / `db_status` / `redis_status` 必须为 true，`CELERY_ENABLED != 0` 时同时要求 `celery_status`；超时失败并走既有回滚指引），`set-u-guard.sh` 守护其重试通过与耗尽失败路径。

### 1.5 本轮未复测项与覆盖空白

- 历史缺陷记录中的「`package remove` 后再 `purge` / `upgrade_check` 出现未知游离记录」项已远程实机复验通过（2026-12-19，见远程页 §三）。
- watcher 3 进程共享根、15 分钟浸泡、24h 天级连续驻留（2026-12-20，86400s PASS：`cycles=1675530`、`failures=0`、`module_growth=0`、`watcher_threads_after_stop=0`）与 gunicorn ASGI 3 worker 已远程实机验证（远程页 §五）；100 插件 / 1101 文件与真实 HTTP 同进程流量见 §1.7。
- 签名策略 `signed-only` 默认值、`--key` 验签与显式 `allow-unsigned` 兼容路径已在远程 Linux 干净安装实例复验（远程页 §三）；多进程角色门控见 §五。
- `@xadmin-io/sdk@1.0.1` 已用 npm 包做干净消费者复验（远程页 §六）；`xadmin dev up` 支持本地宿主、演示账号、`--isolated-db` 独立开发库与 `--container` 独立容器宿主，`xadmin dev clean` 显式清理独立库（限制页 §1.8）。
- runtime 插件 Django 模型 / 迁移仍走 installed 形态（无迁移持久化由 `context.storage` JSON 存储提供，声明式种子 `runtime.seeds` 与显式清理 `xadmin runtime clear-storage` 已实现；清单 `runtime.capabilities` 显式声明能力且拒绝 `models`/`migrations`，`requiresRestart` 可观测）。
- DB 控制面、9 个标准扩展点接线、runtime JSON 存储 / 种子、路由 / 菜单与中间件、前端 runtime 扩展工具与 SDK、`xadmin dev init/up/clean`、深度校验、插件回滚、`xadmin extension *` 与上传门户 / 管理抽屉、安装器健康重试、subprocess 声明式代理与 `xadmin_host`、`runtime` 能力声明 / `runtime.seeds`、SDK 离线发布校验均为**新增实现**，均有守护覆盖；实测见 §1.6 / §1.7。

### 1.6 多进程控制面 / 扩展门户 / `dev up` / 浏览器回归 — PASS

验证批次：2026-12-17（本机 dev 栈 + 独立测试库 `xadmin_mp_verify`，真实 PostgreSQL；结论只覆盖本次验证范围）。

- **多进程 DB 控制面（3 个独立 OS 进程）**：3 进程并发 `RuntimePluginHost(root, state_backend="db").sync()` 收敛到同一 `generation=0`、`state_backend=db`；两进程并发 `enable` 不同插件后 `generation=2`，另一进程 `reload_changed()` 收敛到两插件均 `enabled`（无丢更新）。
- **租约锁与接管**：持有者占用租约时短超时 acquire 被拒（`ControlPlaneBusyError`，等待 0.43s）；持有者异常退出（`os._exit`，不释放）后租约到期由新持有者接管（`lease=3s`，实测等待 1.471s 获取成功）。
- **runtime 扩展 HTTP 上传门户（真实容器）**：`xadmin extension pack` 打包 → `GET /api/xadmin/extensions-admin`（200/`code=1000`，1 项）→ `POST .../remove`（200，移除 acme-demo）→ `POST .../install`（multipart zip，200，version=1.0.0）→ 列表与公开索引 `/api/xadmin/extensions/index.json` 均恢复 `acme-demo`。
- **`xadmin dev up` 实机**：容器内 `xadmin dev up --dir /tmp/xadmin-dev-verify --port 18999` 完成 workspace created → migrate ok → load_init_json ok → runserver 启动，3 秒内 `/api/common/api/health` 返回 `status=true`（随后清理进程）。
- **跨容器 DB 控制面（3 个独立 docker 容器 + 共享 dev PG / 共享卷）**：3 个不同主机名容器并发 `sync()` 收敛到同一 `generation=0`；两容器并发 `enable` 不同插件后 `generation=2`，第三容器 `reload_changed()` 收敛到两插件均 `enabled`；租约持有中短超时 acquire 被拒（等待 0.522s），holder 容器 `os._exit` 强退后新容器到期接管（`lease=8s`，等待 2.565s）。
- **`dev up --isolated-db` 独立开发库**：容器内 `--isolated-db --db-name xadmin_dev_verify --no-serve` 创建独立库并完成 `migrate`（101 条迁移）/ `load_init_json`（784 菜单）；`XADMIN_CONFIG_OVERRIDES={"DB_DATABASE": ...}` 实测使子进程 `SELECT current_database()` 落到目标库（优先级高于 config.yml）；临时库已 `DROP DATABASE` 清理。
- **本轮新增能力单测/离线端到端**：`xadmin_host` 运行期 Host API（`emit_event` / `register_extension` / `get_config` / 重入保护 / 禁止 `import common.*`）、运行期通知渠道 provider 投递与异常隔离、前端扩展管理抽屉（21 用例）、SDK 发布离线端到端（真实 npm + 本地桩 registry / 桩 npm，29 用例）。
- **浏览器回归（Chromium）**：登录后打开系统配置页 →「插件配置」抽屉正常渲染 approval / audit / file 的 Schema 条目，控制台无 error。
- **双浏览器 E2E（Playwright 1.63 + isummer 家目录 Chromium/WebKit 缓存）**：`PLAYWRIGHT_BROWSERS_PATH=/Users/isummer/Library/Caches/ms-playwright` + 独立前端端口 `8858` 定向运行 10 个 spec（`runtime-extension` / `codegen` / `system-pages` / `config-persist` / `menu-manage` / `permissions` / `page-state-denied` / `site-wide-config` / `metadata-list-crud` / `smoke`）共 **96 passed**（5.2m，Chromium + WebKit 双浏览器全绿）；全量 461 spec×2 未在本次会话跑完（串行约 50 分钟，CI / 夜间按 `pnpm test:e2e:parallel` 执行）。
- **覆盖边界**：本节跨容器验证为同机多容器共享真实 PG（跨主机多节点见远程页 §二）；`dev up` 独立库仅支持 PostgreSQL 且不自动清理（用 `dev clean` 显式删除）；`@xadmin-io/sdk` 公网 npm 发布仍受外部凭据与包名归属限制。

### 1.7 大规模 watcher / 真实流量 / 容器宿主 / 渠道标签 — PASS

验证批次：2026-12-17（本机真实 PG / Redis 与 OrbStack Docker）。

- **watcher 大规模**：`scripts/plugin_runtime_scale_bench.py --plugins 100 --files-per-plugin 9 --duration 20 --interval 0.05 --json` → 100 插件 / 1101 文件、`polls=270`、`poll_avg_ms=20.694`、`poll_p95_ms=24.398`、`cpu_percent=28.27`、`memory_peak_mb=167.36`、`module_growth=0`、单插件热更新收敛 83.74ms、退出后线程 / 临时目录清理干净。
- **真实 HTTP 同进程流量**：`scripts/plugin_runtime_traffic_soak.py --duration 25 --threads 6 --json` → 102066 请求（102060 成功；6 个 404 全部落在热更新窗口内，窗口外 0 错误）、0 5xx / 0 连接错误、p50 1.33ms / p95 2.60ms、热更新收敛 1072.95ms、宿主日志无异常、端口与进程清理干净。
- **容器化开发宿主与独立库清理**：`xadmin dev up --dir /tmp/xadmin-dev-container-verify --port 18995 --container --isolated-db --db-name xadmin_dev_container_verify` 拉起容器 `xadmin-dev-f1ea446f`，`/api/common/api/health` 返回 `status/db/redis/storage=true`；SIGINT 触发 `docker stop -t 5` 并移除容器；`xadmin dev clean --db-name xadmin_dev_container_verify --confirm xadmin_dev_container_verify --json` 删库并验证幂等，无残留容器 / 库。
- **runtime 声明式种子与清理**：清单 `runtime.seeds` 解析 / 校验、`load` / `enable` / 热更新 / 回滚前幂等灌入、`xadmin runtime clear-storage`（`--dry-run` / `--confirm` / `--collection`）与内存 / Django 后端守护测试通过。
- **subprocess Host API 扩展**：`xadmin_host.register_menu` / `register_route`（请求字典 → worker 顶层函数 → 响应字典，失败 502 JSON，权限校验与 `cleanup()` 撤销）45 例守护测试通过（含真实持久 worker 路由）。
- **通知渠道动态标签**：`/api/dataset/reports/choices` 下发 `notify_channel_labels` 与动态 `im_notify_channels`，前端报表表单 / 投递计划消费服务端 label；后端 39 例 + 前端 47 例通过。
- **双浏览器 E2E 回归（Chromium + WebKit）**：`PLAYWRIGHT_BROWSERS_PATH=/Users/isummer/Library/Caches/ms-playwright E2E_FRONT_PORT=8858 node scripts/e2e-run.mjs run e2e/report-schedule.e2e.ts e2e/report-designer.e2e.ts e2e/message-template.e2e.ts e2e/runtime-extension.e2e.ts e2e/codegen.e2e.ts e2e/system-pages.e2e.ts e2e/config-persist.e2e.ts e2e/site-wide-config.e2e.ts e2e/smoke.e2e.ts --project=chromium --project=webkit` → **74 passed（3.9m）**，覆盖报表渠道 / 投递计划 / 消息模板 / runtime 扩展 / 代码生成 / 系统页 / 配置持久化 / 站点级配置 / smoke。
- **客观边界登记（本轮收尾）**：
  1. `@xadmin-io/sdk` 公网 npm 发布需外部 registry 凭据与 `@xadmin` 包名归属；离线端到端（本地桩 registry / 桩 npm）已覆盖，实际发布仍属外部凭据阻塞。
  2. 天级 soak、多 worker（ASGI / gunicorn）生产形态、跨主机多节点、干净 Linux 机器安装升级已由远程实机补验（远程页 §二/§三/§五）；下一个 web 镜像发布属发版门禁（当前 HEAD 已本地镜像验过，见 §二 #1）。
  3. 热更新 teardown→assembly 非原子，重载窗口内存在极短 404（实测 6/102066 均落在窗口内，窗口外 0 错误）；路由 handler 为同步 worker 顶层函数，二进制请求 / 响应走 base64。
  4. runtime 插件 Django 模型 / 迁移仍走 Django-app 形态；无迁移持久化已由 `context.storage` JSON 存储 + `runtime.seeds` 声明式种子 + `xadmin runtime clear-storage` 闭环。

### 1.8 本轮安全加固验证（2026-12-17）

本轮加固实现均配套定向单测并已运行通过，覆盖范围：

- `tests/unit/common/plugin/test_security_hardening.py`：权限风险分级、`PermissionPolicy` 授权账本与 `execution_denial`、`on_activate` / `on_deactivate` 旁路与失败隔离、runtime 路由保留前缀与 401 鉴权、`ExtensionHub` 默认沙箱执行器与 `XADMIN_DISABLED_EXTENSION_POINTS` 旁路、worker 环境白名单 / `memoryMb`·`cpuSeconds` 0 不设限（持久 worker 不施加 `RLIMIT_CPU`）/ `HostImportBlocker`（`common`/`server` 按名 + 17 宿主 app 按来源路径，无受信导入逃生口）。
- `tests/unit/devtools/test_plugin_control_plane.py`：`PackageInstallation` / `PackagePermissionGrant` / `PackageLifecycleEvent`、归档安装信任等级与 sha256、`claim_activation` / `reset_activation` 激活单写、`xadmin package grant|revoke|grants` 参数与错误码、`validate --strict`。
- `tests/unit/devtools/test_runtime_extension_trust.py`：`extensions_trust.is_manifest_trusted` 的 `signed-only` / `allow-unsigned` 语义与索引 / 安装透传。
- `tests/unit/devtools/test_xadmin_package_deep_check.py`：`check_import_boundaries(..., strict=True)` 延迟导入与后端 `locales/*.json` 对称校验（`XADM-PKG-501` / `503`）。
- `tests/unit/devtools/test_xadmin_package_build.py`：`sbom.json` 顶层 `dependencies`（Python / npm 依赖汇总、去重排序、解析失败忽略）与确定性归档。
- 既有守护回归：`tests/unit/common/plugin/`（权限 / 路由 / 生命周期 / worker / 沙箱 / hub 等）与 `tests/unit/server/test_middleware.py` 等同步通过。

覆盖边界：以上为定向单测；worker OS 隔离默认 `auto`（bwrap 探测可用即最小只读绑定 + 断网，缺失 / 探测失败告警回退；`off` 显式关闭；`XADMIN_PLUGIN_WORKER_WRAPPER` 优先，见 §1.13），macOS 本地仅单测命令构造、Linux 实机见 §1.13；多节点制品分发与事件 outbox / DLQ 已实现（见 §1.10）；零宿主文件命令已可用；`@xadmin-io/sdk` 已公网发布（npm `NPM_TOKEN` 已配置）。

### 1.9 统一归档前后端装配 / 准入迁移 / 独立前端工具（2026-12-17）

本轮新增实现均配套定向单测，并完成一次真实链路冒烟：

- `tests/unit/devtools/test_unified_archive_frontend.py`：`package build --frontend-dir` 写入 `frontend/` 条目并入 `checksums.txt` / `sbom.json`；旧归档兼容；`verify` 输出 `frontend_files` 并校验哈希 / 未声明文件（篡改 `402`）；`runtime install/upgrade` 联动安装前端扩展（先校验、后端替换后安装、同版本 `force` 覆盖、前端失败回滚）；载荷带 `frontend` 等字段；缺清单 / 非法目录 `XADM-PKG-401`。
- `tests/unit/devtools/test_xadmin_package_adopt.py`：`package adopt`（静态解析、缺文件告警、预览不写盘、`--output`/`--force`、`301`/`409`）与 `package migrate-plugin`（v1 映射、未知字段 `diff: dropped`、原文件只读、问题码 `101/102/103/301/409`）。
- `tests/unit/devtools/test_xadmin_package_fullstack_runtime.py`：`package create --template fullstack-runtime` 生成独立 `frontend/` 与运行时 `plugin.py`（默认 `subprocess`）、清单默认 `backend.apps=()` / `frontend.mode="runtime"`、`--with-demo-model`、`--no-frontend` 报 `XADM-PKG-001`、`validate --deep` 0 问题。
- `tests/unit/common/plugin/test_point_security.py`（及 `test_security_hardening.py`）：三敏感点（`core.auth.policy` / `core.http.interceptor` / `core.menu.provider`）`host_opt_in` 判定；开启 / 免开关；第三方未开启抛 `XADM-PKG-410`；`define_extension_point` 拒绝标准点与 `execution`/`security`/`host_owned` 保留元数据（`host_point_protected` / `reserved_metadata`）、撤销恢复 `stability`。
- 2026-12-18 整改补充回归：`test_package_official.py` / `test_package_trust.py`（官方 allowlist 与 `manual` 三方保留）、`test_sandbox_subprocess_hardening.py` / `test_sandbox.py`（一次性沙箱加固 / 参数上限 / 状态清理）、`test_plugin_runtime_integrity_cache.py` / `test_plugin_runtime_generations.py`（完整性缓存 / 撤销 fail-closed / 激活重试）、`test_module_routes.py` / `test_generate_module.py`（`xadmin.json.modules`）、`runtimeExtensionsRetry.spec.ts` / `runtimeExtensionsInitEdgeCases.spec.ts`（前端重试、重置中止与边界输入）。
- 前端 `xadmin-client/build/__tests__/buildRuntimeExtension.spec.ts`：独立 `@xadmin-io/cli` 规范与宿主转发校验，**7 passed**。
- **真实冒烟通过**：`xadmin package create <name> --template fullstack-runtime --with-demo-model` → `xadmin-ext frontend --out <out>` → `xadmin package build --frontend-dir <out>/<id>/<version>` → `xadmin package verify` / `package validate --deep` 全通过。
- 后端回归：`tests/unit/devtools tests/unit/common/plugin tests/unit/server/test_middleware.py` 全绿。

### 1.10 多节点制品分发与事件出箱验证（2026-12-17）

本轮新增实现均配套定向单测并已运行通过：

- `tests/unit/devtools/test_plugin_artifact_distribution.py`（**8 passed**）：归档安装写 `PackageArtifact` 并按最新 sha 清理旧制品；节点 B 在 DB 状态后端 `sync()` 自动拉取缺失制品并启用；不重复 `claim_activation`（激活单写）；缺制品 `XADM-PKG-404`、摘要不一致 `XADM-PKG-402`、超上限不入库、`remove_archive` 清理本地 / 安装记录 / 制品、`plugin_artifact_store` 单测。
- `tests/unit/common/test_events_outbox.py`（出箱 sink、`dispatch_event`、`EventDispatchReport`、`DomainEvent.event_id` / `occurred_at`）与 `tests/unit/devtools/test_event_outbox.py`（入队幂等、领取 / 退避 / 死信、无 handler 回退 `pending`、租约回收、`replay_dead_letter`、`purge_delivered_outbox`、`maybe_dispatch_outbox` 节流、`xadmin_outbox` 命令 `list|dispatch|dead-letters|replay`）：定向回归 `86 passed`（`tests/unit/common/plugin`、`tests/unit/common/test_events*.py`、`tests/unit/devtools`、`tests/unit/server/test_middleware.py`）。
- 静态与门禁：`ruff format --check` / `ruff check` / `mypy` 通过；`python manage.py makemigrations --check --dry-run` 输出 `No changes detected`；文档门禁 `check_doc_index.py` / `check_doc_paths.py` / `check_doc_size.py` / `check_doc_facts.py` / `check_legacy_mechanisms.py` 通过。
- **已验证 / 边界**：跨主机多节点制品拉取、版本强收敛、租约接管、watcher 驱动出箱与并发出箱竞争已在两台 Linux 节点实测 PASS（远程页 §二）；生产消息量由定向单测与远程实机覆盖；SQLite 不支持 `skip_locked`；超大归档（>20 MiB 默认，`XADMIN_PLUGIN_ARTIFACT_MAX_BYTES` 可调）可经 `XADMIN_PLUGIN_ARTIFACT_DIR` 共享目录回退（见 §1.13），未配置目录则安装失败 `XADM-PKG-427`。

### 1.11 兼容矩阵门禁（静态矩阵，已接入 CI）

- **已实现**：`scripts/check_plugin_compat_matrix.py` 扫描官方包 / 示例 / 模板 `xadmin.json` 与前端 runtime 扩展 `xadmin.extension.json`：清单加载与注册表校验（`validate_package_registry`）、`host` ↔ 当前宿主版本、`sdk.backend` ↔ `PLUGIN_SDK_VERSION`、`sdk.frontend` ↔ `@xadmin-io/sdk` 版本（缺 `../xadmin-client` 时打印 `[skip]`）、`requires` 满足与 `load_order`（`resolve_plugin_order`）、契约 `requires` 主版本有 `provides`、`modules.depends` 闭合与环检测；`--json` 输出 `{ok, checked, packages, skipped}`，任一问题退出码 1；不依赖 Django settings / 数据库。
- **CI**：`.github/workflows/lint.yml` 的 `mypy` job 末尾 `Plugin compat matrix gate` 步骤；本地复跑 `python scripts/check_plugin_compat_matrix.py`（机读加 `--json`）。
- **当前结果**：真实仓库 25 项（24 个 `xadmin.json` + 1 个 `xadmin.extension.json`）全部通过。
- **覆盖边界**：只校验当前宿主 / SDK 版本线（含官方包、示例与模板的静态清单），不覆盖跨宿主版本组合或前端仓内扩展源码构建产物。

### 1.12 watcher 可选事件驱动验证（2026-12-17）

`RuntimeWatcher` 支持事件驱动：`watchdog>=4` 已写入 `pyproject.toml`（`uv.lock` 7.1.1），缺失或初始化失败回退轮询（2026-12-18 校正；旧“可选依赖、不改 pyproject”表述已过时）：

- `tests/unit/devtools/test_plugin_runtime_watch_event.py`（**9 passed**）：无 watchdog 时回退轮询（`driver="polling"`、`watch_events=0`）；注入 fake `watchdog.observers.Observer` / `watchdog.events.FileSystemEventHandler` 时 `driver="watchdog"`，事件在远小于 interval 的时间内唤醒回调并累计 `watch_events`，`stop()` 停止并 join Observer 且无残留线程；`Observer.schedule` 抛 `OSError` 时告警回退轮询；`RuntimeWatchMixin.start_watcher` 传入 root 且 `watch_stats()` 暴露 `driver` / `watch_events`，`reset_watch_stats()` 清零 `watch_events`。
- 既有 watcher 回归：`test_plugin_runtime_watch_metrics.py` / `test_plugin_runtime_watch_multiprocess.py` / `test_plugin_runtime_host.py` / `test_plugin_runtime_soak.py` 与新增用例合并运行 **64 passed**。
- 真实依赖验证（2026-12-18 历史实测，本轮未复跑）：在 `.venv` 安装 `watchdog==7.1.1` 后实测 `RuntimeWatcher(root=...)` → `driver="watchdog"`，写文件触发事件唤醒回调，`stop()` 后线程干净退出；`test_real_watchdog_event_wakeup` 在未安装 watchdog 的环境自动 skip，CI 仍由 fake 模块用例覆盖。

### 1.13 多节点版本强收敛与超大归档目录回退验证（2026-12-18）

- `tests/unit/devtools/test_plugin_artifact_convergence.py` + `test_plugin_artifact_distribution.py` + `test_plugin_runtime_host.py` + `test_plugin_runtime_control.py` + `test_xadmin_runtime_cli.py` + `test_plugin_control_plane.py` → **134 passed**。
- 覆盖：节点 A 安装/升级后节点 B 按 `PackageInstallation.version` 自动覆盖旧版本（`overwrite=True`，旧版本入 `.history`，`path` 不被 B 覆盖）；`XADMIN_PLUGIN_ARTIFACT_SYNC_VERSION=0` 关闭版本收敛仅补缺失；升级保留最近 2 个制品；rollback 更新安装记录 version/匹配 sha 并暂停自动拉取，节点 B 随后收敛到回滚版本；缺制品/损坏制品保持本地旧版本并产出 `XADM-PKG-404/402`；`XADMIN_PLUGIN_ARTIFACT_DIR` 超限/DB 不可用时原子写 `<dir>/<package_id>/<sha>.xadminpkg`，read 优先 DB 再回退目录；`delete/prune` 同步清理目录文件；路径非法/符号链接拒绝。
- 静态：改动 5 个服务文件 `ruff` / `mypy` / 行数门禁通过；`makemigrations --check --dry-run` → `No changes detected`。
- **P1-5 / P1-7（2026-12-18，本轮）**：三个 Dockerfile 已加入 `bubblewrap` 并实际构建 `xadmin-server:verify`（linux/arm64,1.65GB,50s）；默认非特权容器 `uid=1001` 报 `No permissions to create a new namespace`（`seccomp=unconfined` 仍于 `--proc /proc` EPERM），仅 `--privileged` 7/7 PASS。`worker_isolation_status()` 改为真实探测（与 wrapper 同参数 + `/bin/true`，5s 超时，按路径缓存）：失败即 `available=false/effective=none`，`auto/bwrap` 告警回退无隔离、strict fail、第三方 subprocess 被拒；`security_posture_summary()` 给 `isolation{configured,effective,available}`；inprocess 由管理员逐包 `xadmin package inprocess-opt-in <id>`，health 含 `inprocess_opt_in`。
- worker 内置 bwrap 隔离：`XADMIN_PLUGIN_WORKER_ISOLATION` 默认 `auto`（`--tmpfs /` + 系统必要路径 / Python 运行时 / worker 脚本 / `module_root` 只读、数据目录可写 + `--unshare-all`；`off` 显式关闭），`XADMIN_PLUGIN_WORKER_WRAPPER` 优先；Linux 实测（`bubblewrap 0.12.0`）：普通容器报 `No permissions to create a new namespace`，`--privileged` 下新 PID 命名空间、`cwd=<module_root>`、宿主文件不可读、`data_writable=true`、`net_blocked=true`。部署前提：允许非特权 user namespace（或特权 / 容器包装）。

## 二、待决策项与后续任务清单

优先级：**P0** 发版前必须；**P1** 近期应完成；**P2** 按需排期。负责人均为**待定**（由主控 / 产品指派）。
已收口项（签名默认策略、标准点接线、runtime JSON 存储 / 种子、`@xadmin-io/sdk` 自包含 `.d.ts` 与发布包校验、
配置 Schema 设置页、`verify_app_health` 有限重试、runtime 插件回滚、runtime 扩展离线发布 CLI / 上传门户 / 前端管理抽屉、
报表 / 运行期自定义通知渠道与 provider、runtime 路由中间件 / 动态菜单、前端 runtime 页面动态宿主、subprocess 声明式事件与
`xadmin_host` Host API（含 `register_menu` / `register_route`）、`xadmin dev up --isolated-db` / `--container` / `dev clean`、
`runtime.seeds` / `clear-storage`、报表渠道动态标签、watcher 规模与真实 HTTP 同进程流量实测、watcher 事件驱动（`watchdog>=4` 现为默认依赖；fake 模块 + 真实 watchdog 实测）、SDK 发布离线端到端、
安全加固（授权账本 / 安装记录 / 激活单写 / 路由保留前缀与默认鉴权 / 默认沙箱执行器与旁路 / 扩展信任对齐 / `validate --strict` /
后端词条对称 / `sbom.json` 依赖清单）、本轮新增的统一 `.xadminpkg` 前后端装配、`package adopt` / `migrate-plugin`、独立 `@xadmin-io/cli`、
`fullstack-runtime` 模板、敏感扩展点 host opt-in、`XADMIN_PLUGIN_WORKER_WRAPPER` 与隔离数据目录、多节点制品分发、领域事件 outbox / 重试 / DLQ 与 `xadmin_outbox` 命令、
统一包 / 扩展清单兼容矩阵门禁（`scripts/check_plugin_compat_matrix.py`，CI `lint.yml`）、前端构建期裁剪（`xadmin-client/build/modulePrune.ts` 虚拟加载表 + 清单归属过滤 + 构建断言，34 项单测通过）、干净 Linux 安装/升级与签名包矩阵、跨主机多节点与并发出箱、watcher 多进程 / 24h 天级浸泡（86400s PASS，2026-12-20）/ gunicorn ASGI 多 worker、SDK npm 1.0.1 / CLI 1.0.2 干净消费复验（2026-12-19 起，见远程页）、插件市场独立官方包落地（[ADR-112](../adr/ADR-112-self-hosted-plugin-market-and-source-protocol.md)，`xadmin-market` / 模块 `plugin_market`；自建 PyPI/npm 仓保持独立基础设施、不做 xadmin 组件）已从本表移除。

| # | 事项 | 类型 | 优先级 | 负责人 | 验收口径 |
| --- | --- | --- | --- | --- | --- |
| 1 | 下一个 web 镜像发布包含仓库 HEAD 的 `default.conf` 修复 | 发布项 | P0 | 待定 | 新镜像 `/web/health/` 返回 `content-type: application/json` 且带完整安全头（无重复 Content-Type）；HTTPS 实测复验（当前 HEAD 本地构建 web 镜像已复验，待正式发版） |
| 2 | **双轨插件模型统一（已完成 2026-12-21）**：选型矩阵见 [extension-primitives.md](../architecture/extension-primitives.md)；`runtime.capabilities` / `seeds` / `requiresRestart` 显式化并拒绝 `models`/`migrations` 有解析 + 校验 + 测试守护；模块声明唯一来源 `{app}/xadmin.json` 的 `modules`（旧模块兼容层已移除）；通知渠道 / AI 动作 / 审批渲染器以标准扩展点为唯一权威源，宿主内置 / 声明 / 运行期登记统一为宿主托管贡献（旧单提供方能力注册表已移除，SDK 代次 2）；Django 模型 / 迁移走 Django-app 形态 | 架构后续 | P2 | 已完成 | 守护：`test_standard_point_consumers.py` / `test_action_capability.py` / `test_biz_renderer_capability.py` / `test_channel_spec_capability.py` / `test_generate_module.py` / `test_module_routes.py` / `test_package_manifest.py`；`check_legacy_mechanisms.py` 含旧模块声明与旧能力 API 残留扫描 |
| 3 | 全量双浏览器 E2E 跑批：跨容器 DB 控制面 / 租约接管 / 跨主机多节点 / Chromium+WebKit 定向 10 spec（96 passed，§1.6）、9 spec（74 passed，§1.7）与本轮 2 spec（16 passed）；剩余全量 spec×2 双浏览器跑批（CI / 夜间 `pnpm test:e2e:parallel`） | 验证项 | P2 | 待定 | CI/夜间执行 `pnpm test:e2e:parallel` 全量双浏览器跑批并回写结论 |
| 4 | 文档维护：4 篇核心文档已减负（拆出 `plugin-runtime-lifecycle.md` / `plugin-api-reference-sandbox.md` / 本文 / 远程验证页）；后续新增内容需注意单篇 40 KB 文档预算 | 文档维护 | P2 | 待定 | 新增内容优先落对应拆分页或精简冗余表述，保持单篇明显低于 40 KB 且不丢失有效事实；`check_doc_size.py` 通过 |
| 5 | 插件安全与分发剩余边界：真实 npm/私有源发布需凭据；制品级多宿主矩阵待制品环境（Ubuntu 24.04 部署前提与 `PLUGIN_ISOLATION=2` 已登记，见分发页 §七之二） | 安全 / 分发后续 | P2 | 待定 | 配置凭据跑发布 dry-run→正式；制品环境就绪后扩展矩阵 |
| 6 | 降级：`health` / `status` 输出 `degraded`：`permission_ledger {active,message,since,failures,last_success_at}` / `integrity {active,mode,unavailable,mismatch,message}` / `worker_isolation {active,configured,effective,available,message}` §四 | 可观测性 | P2 | 已完成 | 守护 `test_plugin_runtime_degraded.py` / `test_plugin_runtime_query_observed.py` |

### 复跑命令（与当前代码一致）

```bash
# 兼容矩阵门禁（宿主 / SDK / 依赖 / 契约）
python scripts/check_plugin_compat_matrix.py --json

# watcher 浸泡（默认 1s 轮询 120s）
python scripts/plugin_runtime_watch_soak.py --duration 120 --interval 1 --json

# 多进程共享根收敛（3 个 watcher 子进程）
python scripts/plugin_runtime_watch_soak.py --workers 3 --duration 60 --interval 0.05 --json

# 天级观察示例（长时；--interval 1 接近默认 watcher 间隔，--tracemalloc 可看内存峰值）
python scripts/plugin_runtime_watch_soak.py --duration 86400 --interval 1 --tracemalloc --json

# 签名 .xadminpkg 构建 / 验签（模板参数以 xadmin package --help 为准）
python manage.py xadmin package build <插件目录> --output /tmp/demo.xadminpkg --sign-key <私钥文件>
python manage.py xadmin package verify /tmp/demo.xadminpkg --key <公钥文件> --json
# 独立前端构建 + 统一归档前后端装配（xadmin-ext 来自 @xadmin-io/cli；宿主仓内可用 pnpm build:runtime-extension）
xadmin-ext <source-dir> --out /tmp/out --version 1.0.0 --json
python manage.py xadmin package build <插件包目录> --frontend-dir /tmp/out/<id>/1.0.0 \
  --output /tmp/demo.xadminpkg --force --json
# 存量 app / v1 清单准入（默认仅预览；--output 才写盘）
python manage.py xadmin package adopt <app_label|目录> --json
python manage.py xadmin package migrate-plugin <v1清单文件|目录> --output /tmp/xadmin.json --json
python manage.py xadmin package create <name> --template fullstack-runtime --with-demo-model --dry-run --json
# 可信公钥目录与策略开关（生产默认 signed-only；测试/DEBUG 默认 allow-unsigned）
XADMIN_PACKAGE_SIGNATURE_POLICY=signed-only python manage.py xadmin package verify /tmp/demo.xadminpkg \
  --trusted-keys <可信公钥目录> --json
# 未签名归档：allow-unsigned；严格模式 install/grant/enable
XADMIN_PACKAGE_SIGNATURE_POLICY=allow-unsigned python manage.py xadmin runtime install /tmp/demo.xadminpkg --json
python manage.py xadmin package grant demo extension.register --json && python manage.py xadmin runtime enable demo --json
# runtime 插件回滚（回退 .history 最近版本）
python manage.py xadmin runtime rollback acme_demo --json
# runtime 扩展离线发布 / 托管（产物来自 pnpm build:runtime-extension）
python manage.py xadmin extension verify /tmp/out/acme-demo/1.0.0 --json
python manage.py xadmin extension install /tmp/out/acme-demo/1.0.0 --dir <BASE_DIR>/extensions --json
python manage.py xadmin extension list --dir <BASE_DIR>/extensions --json
python manage.py xadmin extension remove acme-demo --version 1.0.0 --dir <BASE_DIR>/extensions --json
# runtime 扩展打包 / 远端上传（需宿主管理权限 Bearer Token）
python manage.py xadmin extension pack /tmp/out/acme-demo/1.0.0 --output /tmp/acme-demo.zip --json
python manage.py xadmin extension publish /tmp/out/acme-demo/1.0.0 --url http://127.0.0.1:8896 --token <token> --json
# 一键开发宿主（本地宿主进程 + 迁移 / 种子 + 可选演示账号 admin/admin123）
python manage.py xadmin dev up --dir /tmp/xadmin-dev-ws --dry-run --json
python manage.py xadmin dev up --dir /tmp/xadmin-dev-ws --with-demo --no-serve --json
# 独立开发库（PostgreSQL；缺省库名 xadmin_dev_<8位sha1>；不自动清理，用 dev clean 显式删除）
python manage.py xadmin dev up --dir /tmp/xadmin-dev-ws --isolated-db --db-name xadmin_dev_verify --no-serve --json
python manage.py xadmin dev clean --dir /tmp/xadmin-dev-ws --db-name xadmin_dev_verify --confirm xadmin_dev_verify --json
# 容器化开发宿主（独立容器承载 runserver；自动探测 xadmin-server_net）
python manage.py xadmin dev up --dir /tmp/xadmin-dev-ws --port 18995 --container --isolated-db --db-name xadmin_dev_verify --dry-run --json
# runtime 声明式种子与存储清理（清单 runtime.seeds；清理需 --confirm <package_id>）
python manage.py xadmin runtime clear-storage acme_demo --dry-run --json
python manage.py xadmin runtime clear-storage acme_demo --collection items --confirm acme_demo --json
# watcher 规模基准与真实 HTTP 同进程浸泡
python scripts/plugin_runtime_scale_bench.py --plugins 100 --files-per-plugin 9 --duration 20 --interval 0.05 --json
python scripts/plugin_runtime_traffic_soak.py --duration 25 --threads 6 --json
# 领域事件出箱运维（list / dispatch / dead-letters / replay）
python manage.py xadmin_outbox list --status pending --limit 50 --json
python manage.py xadmin_outbox dispatch --limit 100 --json
python manage.py xadmin_outbox dead-letters --limit 100 --json
python manage.py xadmin_outbox replay <event_id> --json
```

安装器侧复跑（在 `xadmin-installer` 仓，干净 Linux 机器上执行）：

```bash
bash scripts/9_package.sh verify <归档.xadminpkg> --key <Ed25519 公钥>
bash ./xadmin.sh install
bash ./xadmin.sh upgrade vX.Y.Z
```

## 三、维护约定

- 能力边界与客观限制：[plugin-limitations-and-roadmap.md](plugin-limitations-and-roadmap.md)（§一）。
- 机制与边界原文：[plugin-development.md](plugin-development.md)（§二点七「客观限制」表）、
  [plugin-framework.md](../architecture/plugin-framework.md)（§四「安全边界与已知限制」）、
  [plugin-runtime-lifecycle.md](../architecture/plugin-runtime-lifecycle.md)。
- 参考页：[plugin-api-reference.md](plugin-api-reference.md)、[plugin-api-reference-sandbox.md](plugin-api-reference-sandbox.md)、
  [plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md)（隔离导入 / 持久 worker / 快照 / JSON 存储）、
  [plugin-api-reference-cli.md](plugin-api-reference-cli.md)（watcher 浸泡脚本与参数）、
  [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)（取消语义 / 词条超时 / 自包含类型与发布包校验）。
- 内核包与配置 Schema：[kernel-package.md](../architecture/kernel-package.md) §五。
- 决策记录：[ADR-109](../adr/ADR-109-plugin-runtime-framework.md)（触发条件含跨进程共享状态、强制终止
  线程原生沙箱、公网插件市场 / 远程签名信任升级）。
- 维护约定：专项验证复跑后更新本文 §一 的结论与日期；已关闭的待办从 §二 移除（不保留过期条目）；
  能力边界变化同步更新限制页；**后续新增内容需注意单篇 40 KB 文档预算**（`check_doc_size.py`）。
