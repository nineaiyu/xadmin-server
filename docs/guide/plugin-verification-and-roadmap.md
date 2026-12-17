# 插件框架专项验证、待办与复跑命令

> 从 [plugin-limitations-and-roadmap.md](plugin-limitations-and-roadmap.md) 拆出的**专项实机验证结论、
> 待决策项与复跑命令**；能力边界与已知限制见该页 §一。
> 机制与上手入口：[plugin-development.md](plugin-development.md)、[plugin-quickstart.md](plugin-quickstart.md)、
> [plugin-framework.md](../architecture/plugin-framework.md)、[plugin-runtime-lifecycle.md](../architecture/plugin-runtime-lifecycle.md)；
> 全量 API：[plugin-api-reference.md](plugin-api-reference.md)、[plugin-api-reference-sandbox.md](plugin-api-reference-sandbox.md)、
> [plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md)、[plugin-api-reference-cli.md](plugin-api-reference-cli.md)、
> [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)。
>
> 口径：只写**当前真实实现与已登记结论**；已关闭项从待办移除（不保留过期条目）。专项验证的原始一次性证据为临时文件（不入库），
> 结论以本文 §一 为准。本页最近同步：2026-12-17（9 个标准扩展点接线、runtime JSON 存储 / 种子、`@xadmin/sdk` 自包含 `.d.ts` 与
> 发布包校验；后续收口：报表 / 运行期自定义通知渠道与 provider、runtime 路由中间件链与动态菜单缓存失效、前端 runtime 页面动态宿主、
> runtime 插件回滚、runtime 扩展 CLI / 上传门户 / 前端管理抽屉、配置 Schema 设置页、安装器健康重试、subprocess 声明式事件与
> `xadmin_host` Host API（含 `register_menu` / `register_route`）、`xadmin dev up` 一键宿主与 `--isolated-db` / `--container`、
> `xadmin dev clean`、清单 `runtime` 能力声明与 `runtime.seeds`、`xadmin runtime clear-storage`、报表渠道动态标签、
> watcher 规模 / 真实流量实测、SDK 发布预演与离线端到端校验）。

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

- 历史缺陷记录中的「`package remove` 后再 `purge` / `upgrade_check` 出现未知游离记录」项**本轮未复测**
  （相关墓碑登记与 `purge` / `upgrade_check` 衔接代码已在仓库，示例插件种子陈旧字段问题已确认修复）。
- watcher 天级驻留、多 worker / ASGI 生产形态未验证；100 插件 / 1101 文件规模与真实 HTTP 同进程流量已实测通过（§1.7；[plugin-limitations-and-roadmap.md](plugin-limitations-and-roadmap.md) §1.5）。
- 签名策略的 `signed-only` 默认值 / 可信公钥目录 / 审计 / 多进程角色门控与状态锁为新增实现，尚未做多容器实机联调；
  §1.1 的签名矩阵为新增开关之前的实测，新增 `--trusted-keys` / `--signature-policy` 与生产默认 `signed-only` 需在发版门禁中复验。
- `@xadmin/sdk` 实际 npm 发布（registry 凭据与包名归属）仍受外部凭据阻塞（`pnpm publish:sdk` 提供 dry-run 预演、凭据校验与离线端到端校验（本地桩 registry / 桩 npm））；`xadmin dev up` 已支持本地宿主、演示账号、`--isolated-db` 独立开发库与 `--container` 独立容器宿主，`xadmin dev clean` 显式清理独立库（限制页 §1.8）。
- runtime 插件 Django 模型 / 迁移仍走 installed 形态（无迁移持久化由 `context.storage` JSON 存储提供，声明式种子 `runtime.seeds` 与显式清理 `xadmin runtime clear-storage` 已实现；清单 `runtime.capabilities` 显式声明能力且拒绝 `models`/`migrations`，`requiresRestart` 可观测）。
- DB 控制面（含文件→DB 自动导入 / 租约后台续租 / 批量状态查询）、全部 9 个标准扩展点接线、runtime JSON 存储 / 种子、runtime 路由 / 菜单注册与中间件、后端插件 JSON i18n、前端 runtime 扩展构建工具 / `@xadmin/sdk` 自包含 bundle 与自包含类型 / `xadmin dev init` / `dev up`（含 `--isolated-db` / `--container`）/ `dev clean`、深度校验（`validate --deep` / `check` / `why`）、前端 runtime `pages` 动态宿主、报表插件渠道与 `register_backend_msg` / 运行期自定义渠道 code 与 provider / 报表渠道动态标签（`notify_channel_labels` / 动态 `im_notify_channels`）、runtime 路由中间件链与动态菜单缓存修订号、runtime 插件回滚（`.history` + CLI / HTTP）、`xadmin extension list|verify|install|remove|pack|publish` 与 HTTP 上传门户 / 前端扩展管理抽屉、配置 Schema 设置页（`package-schemas` / `package-settings` + 前端抽屉）、安装器 `verify_app_health` 有限重试、subprocess 声明式事件代理（`events`）与 `xadmin_host` 运行期 Host API（含 `register_menu` / `register_route` 代理）、清单 `runtime` 能力声明与 `runtime.seeds` 声明式种子、`xadmin runtime clear-storage`、SDK 发布预演与离线端到端校验均为**新增实现**，已有单测 / 脚本守护覆盖；多容器 DB 控制面 / 租约接管、HTTP 上传门户、`dev up` 独立库实机、容器宿主、watcher 规模 / 真实流量与浏览器回归结论见本文 §1.6 / §1.7。

### 1.6 多进程控制面 / 扩展门户 / `dev up` / 浏览器回归 — PASS

验证批次：2026-12-17（本机 dev 栈 + 独立测试库 `xadmin_mp_verify`，真实 PostgreSQL；结论只覆盖本次验证范围）。

- **多进程 DB 控制面（3 个独立 OS 进程）**：3 进程并发 `RuntimePluginHost(root, state_backend="db").sync()` 收敛到同一 `generation=0`、`state_backend=db`；两进程并发 `enable` 不同插件后 `generation=2`，另一进程 `reload_changed()` 收敛到两插件均 `enabled`（无丢更新）。
- **租约锁与接管**：持有者占用租约时短超时 acquire 被拒（`ControlPlaneBusyError`，等待 0.43s）；持有者异常退出（`os._exit`，不释放）后租约到期由新持有者接管（`lease=3s`，实测等待 1.471s 获取成功）。
- **runtime 扩展 HTTP 上传门户（真实容器）**：`xadmin extension pack` 打包 → `GET /api/xadmin/extensions-admin`（200/`code=1000`，1 项）→ `POST .../remove`（200，移除 acme-demo）→ `POST .../install`（multipart zip，200，version=1.0.0）→ 列表与公开索引 `/api/xadmin/extensions/index.json` 均恢复 `acme-demo`。
- **`xadmin dev up` 实机**：容器内 `xadmin dev up --dir /tmp/xadmin-dev-verify --port 18999` 完成 workspace created → migrate ok → load_init_json ok → runserver 启动，3 秒内 `/api/common/api/health` 返回 `status=true`（随后清理进程）。
- **跨容器 DB 控制面（3 个独立 docker 容器 + 共享 dev PG / 共享卷）**：3 个不同主机名容器并发 `sync()` 收敛到同一 `generation=0`；两容器并发 `enable` 不同插件后 `generation=2`，第三容器 `reload_changed()` 收敛到两插件均 `enabled`；租约持有中短超时 acquire 被拒（等待 0.522s），holder 容器 `os._exit` 强退后新容器到期接管（`lease=8s`，等待 2.565s）。
- **`dev up --isolated-db` 独立开发库**：容器内 `--isolated-db --db-name xadmin_dev_verify --no-serve` 创建独立库并完成 `migrate`（101 条迁移）/ `load_init_json`（784 菜单）；`XADMIN_CONFIG_OVERRIDES={"DB_DATABASE": ...}` 实测使子进程 `SELECT current_database()` 落到目标库（优先级高于 config.yml）；临时库已 `DROP DATABASE` 清理。
- **本轮新增能力单测/离线端到端**：`xadmin_host` 运行期 Host API（`emit_event` / `register_extension` / `provide_capability` / `get_config` / 重入保护 / 禁止 `import common.*`）、运行期通知渠道 provider 投递与异常隔离、前端扩展管理抽屉（21 用例）、SDK 发布离线端到端（真实 npm + 本地桩 registry / 桩 npm，29 用例）。
- **浏览器回归（Chromium）**：登录后打开系统配置页 →「插件配置」抽屉正常渲染 approval / audit / file 的 Schema 条目，控制台无 error。
- **双浏览器 E2E（Playwright 1.63 + isummer 家目录 Chromium/WebKit 缓存）**：`PLAYWRIGHT_BROWSERS_PATH=/Users/isummer/Library/Caches/ms-playwright` + 独立前端端口 `8858` 定向运行 10 个 spec（`runtime-extension` / `codegen` / `system-pages` / `config-persist` / `menu-manage` / `permissions` / `page-state-denied` / `site-wide-config` / `metadata-list-crud` / `smoke`）共 **96 passed**（5.2m，Chromium + WebKit 双浏览器全绿）；全量 461 spec×2 未在本次会话跑完（串行约 50 分钟，CI / 夜间按 `pnpm test:e2e:parallel` 执行）。
- **覆盖边界**：跨容器验证为同机多容器共享真实 PG（非跨主机多节点）；`dev up` 独立库仅支持 PostgreSQL 且不自动清理（用 `dev clean` 显式删除）；`@xadmin/sdk` 公网 npm 发布仍受外部凭据与包名归属限制。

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
  1. `@xadmin/sdk` 公网 npm 发布需外部 registry 凭据与 `@xadmin` 包名归属；离线端到端（本地桩 registry / 桩 npm）已覆盖，实际发布仍属外部凭据阻塞。
  2. 天级 soak、多 worker（ASGI / gunicorn）生产形态、跨主机多节点、干净 Linux 机器安装升级、下一个 web 镜像发布属于发版 / CI / 环境门禁（见 §二 表 1 / 2 / 4 / 6）。
  3. 热更新 teardown→assembly 非原子，重载窗口内存在极短 404（实测 6/102066 均落在窗口内，窗口外 0 错误）；路由 handler 为同步 worker 顶层函数，二进制请求 / 响应走 base64。
  4. runtime 插件 Django 模型 / 迁移仍走 Django-app 形态；无迁移持久化已由 `context.storage` JSON 存储 + `runtime.seeds` 声明式种子 + `xadmin runtime clear-storage` 闭环。

## 二、待决策项与后续任务清单

优先级：**P0** 发版前必须；**P1** 近期应完成；**P2** 按需排期。负责人均为**待定**（由主控 / 产品指派）。
已收口项（签名默认策略、5 个 experimental 标准点接线、runtime JSON 存储 / 种子、`@xadmin/sdk` 自包含 `.d.ts` 与发布包校验、
配置 Schema 设置页、`verify_app_health` 有限重试、runtime 插件回滚、runtime 扩展离线发布 CLI / 上传门户 / 前端管理抽屉、
报表 / 运行期自定义通知渠道与 provider、runtime 路由中间件链与动态菜单缓存失效、前端 runtime 页面动态宿主、subprocess 声明式事件与
`xadmin_host` Host API（含 `register_menu` / `register_route`）、`xadmin dev up --isolated-db` / `--container` 容器化宿主、
`xadmin dev clean` 独立库清理、`runtime.seeds` 声明式种子与 `xadmin runtime clear-storage`、报表渠道动态标签、
watcher 100 插件 / 1101 文件规模与真实 HTTP 同进程流量实测、SDK 发布离线端到端校验）已从本表移除。

| # | 事项 | 类型 | 优先级 | 负责人 | 验收口径 |
| --- | --- | --- | --- | --- | --- |
| 1 | 下一个 web 镜像发布包含仓库 HEAD 的 `default.conf` 修复 | 发布项 | P0 | 待定 | 新镜像 `/web/health/` 返回 `content-type: application/json` 且带完整安全头（无重复 Content-Type）；HTTPS 实测复验 |
| 2 | ≥5 GiB 磁盘的 Linux 干净机复跑无隔离补丁的 `install` / `upgrade` 端到端，并覆盖 `9_package.sh` 签名包安装链路与历史缺陷修复（`package remove` → `purge` / `upgrade_check`） | 发版门禁 | P0 | 待定 | 干净 Linux 机器按文档 `/dev/null` 非交互完成安装与升级，全容器 healthy、health 全 true、数据保留、回滚指引可用；签名包 verify 矩阵与 remove→purge/upgrade_check 闭环通过；生产默认 `signed-only` 下签名包安装与显式 `allow-unsigned` 兼容路径均复验 |
| 3 | `@xadmin/sdk` 实际 npm 发布（registry 凭据与 `@xadmin/sdk` 包名归属确认；独立容器化宿主已由 `xadmin dev up --container` 覆盖） | 分发后续 | P2 | 待定 | 发布包经 `pnpm verify:sdk:package` / `pnpm publish:sdk:dry` 校验后，配置 `NPM_TOKEN` 执行 `pnpm publish:sdk --publish --registry <url>`（离线端到端已由本地桩 registry / 桩 npm 覆盖；评估 4.35 MB bundle + 223 KB 样式分发成本） |
| 4 | watcher 天级驻留 / 多 worker（ASGI / gunicorn）生产形态观察（100 插件 / 1101 文件与真实 HTTP 同进程流量已见 §1.7） | 验证项 | P2 | 待定 | 长时浸泡无模块 / 线程 / 内存泄漏，多进程收敛无失败，多 worker 形态无 watcher 重复托管 / 状态错乱；产出观察记录并回写限制页 §1.5 / 本文 §1.5 |
| 5 | 双轨插件模型统一（Django app 包 / 运行时插件包）：清单 `runtime.capabilities` / `seeds` / `requiresRestart` 已显式化并拒绝 `models`/`migrations`；runtime 路由 / 菜单 / 存储 / 声明式种子 / 事件代理已可用；Django 模型 / 迁移仍走 Django-app 形态 | 架构后续 | P2 | 待定 | 统一清单与生命周期语义的边界、迁移路径与兼容策略成文并落地；明确 runtime 插件 Django 模型 / 迁移的支持边界；不破坏既有两轨能力 |
| 6 | 全量双浏览器 E2E 与跨主机多节点并发：跨容器 DB 控制面 / 租约接管 / HTTP 上传门户 / `dev up --isolated-db` / `dev up --container` / Chromium+WebKit 定向 10 spec（96 passed，§1.6）与 9 spec（74 passed，§1.7）；剩余全量 spec×2 双浏览器跑批（CI / 夜间 `pnpm test:e2e:parallel`）与跨主机多节点复验 | 验证项 | P2 | 待定 | CI/夜间执行 `pnpm test:e2e:parallel` 全量双浏览器跑批；跨主机多节点复验 DB 控制面 / 租约接管；结论回写限制页 §1.5 / §1.6 / §1.7 / §1.10 与本文 §1.6 |
| 7 | 文档维护：4 篇核心文档已减负（拆出 `plugin-runtime-lifecycle.md` / `plugin-api-reference-sandbox.md` / 本文）；后续新增内容需注意单篇 40 KB 文档预算 | 文档维护 | P2 | 待定 | 新增内容优先落对应拆分页或精简冗余表述，保持单篇明显低于 40 KB 且不丢失有效事实；`check_doc_size.py` 通过 |

### 复跑命令（与当前代码一致）

```bash
# watcher 浸泡（默认 1 秒轮询单进程 120 秒）
python scripts/plugin_runtime_watch_soak.py --duration 120 --interval 1 --json

# 多进程共享根收敛（3 个 watcher 子进程）
python scripts/plugin_runtime_watch_soak.py --workers 3 --duration 60 --interval 0.05 --json

# 天级观察示例（长时；--interval 1 接近默认 watcher 间隔，--tracemalloc 可看内存峰值）
python scripts/plugin_runtime_watch_soak.py --duration 86400 --interval 1 --tracemalloc --json

# 签名 .xadminpkg 构建 / 验签（模板参数以 xadmin package --help 为准）
python manage.py xadmin package build <插件目录> --output /tmp/demo.xadminpkg --sign-key <私钥文件>
python manage.py xadmin package verify /tmp/demo.xadminpkg --key <公钥文件> --json
# 可信公钥目录与策略开关（生产语义默认 signed-only；测试 / DEBUG 默认 allow-unsigned）
XADMIN_PACKAGE_SIGNATURE_POLICY=signed-only python manage.py xadmin package verify /tmp/demo.xadminpkg \
  --trusted-keys <可信公钥目录> --json
# 生产安装未签名归档需显式 allow-unsigned
XADMIN_PACKAGE_SIGNATURE_POLICY=allow-unsigned python manage.py xadmin runtime install /tmp/demo.xadminpkg --enable --json
# runtime 插件回滚（回退到 .history 中最近一份历史版本）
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
