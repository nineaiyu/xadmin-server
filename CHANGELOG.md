# 变更日志（xadmin-server）

> 形态遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，平台版本遵循
> [语义化版本](https://semver.org/lang/zh-CN/)：前后端同版本号，发布 tag 门禁校验
> `vX.Y.Z` ↔ `server/const.py` 的 `VERSION` ↔ `xadmin-client/package.json` 三方一致。
>
> **版本单一事实源是 `server/const.py` 的 `VERSION`**；每个版本的「升级注意」在此登记，
> 逐条细节以 [docs/adr/](docs/adr/README.md) 的决策记录为准。前端变更见
> [xadmin-client](https://github.com/nineaiyu/xadmin-client)。

## [6.0.0] - 2026-12-18

6.0 为**大版本**：插件体系与模块化架构全量落地（统一清单、运行时框架、扩展点、权限与信任、
统一归档分发、独立 CLI 与 SDK、开发者文档与工具链），并收口 OS 级隔离、多宿主兼容矩阵、
官方包级摘除/独立版本化分发与自建仓库发布链路。

### 升级注意

- **BREAKING：v1 `plugin.json` 不再被发现**：6.0 只发现 v2 `xadmin.json`（`schemaVersion: 2`），
  仅含 `plugin.json` 的存量第三方插件升级后不会加载（启动自检与注册表发现会输出
  `XADM-PKG-LEGACY-V1` 告警，带迁移命令，不再静默忽略）。迁移步骤：
  1. `python manage.py xadmin package migrate-plugin /path/to/plugin.json --output /path/to/xadmin.json`
     （不传 `--output` 仅预览；默认不改写源 `plugin.json`）；
  2. `python manage.py xadmin package validate /path/to/xadmin.json` 校验产物（`--deep` 可加做导入边界与种子检查）；
  3. 用新清单重启 / 重新 `runtime install` 使插件重新进入注册表。
  存量无清单内置 app 与 `{app}/modules.py` 的 legacy 适配同样已移除，内置包统一以 `xadmin.json` 装配；
  详见 [docs/guide/plugin-development.md](docs/guide/plugin-development.md) 与 ADR-104 / ADR-105 的状态变更说明。
- **大版本兼容基线**：官方包 / 示例 / 模板的 `host` 约束升级为 `>=6.0,<7`；第三方插件需按
  6.0 宿主版本区间更新 `xadmin.json`（`xadmin package check --host 6.0.0` 可预检）。
- **BREAKING：迁移基线重建（每 app 收口为单一初始基线）**：除 `common` 空基线外，全部业务 app 的
  46 个历史迁移文件归档重建为 22 个文件——8 个 app 单一 `0001_initial`，7 个存在跨 app 循环依赖的
  app 由 Django 拆为 `0001_initial` + `0002_initial`（`audit` / `file` / `identity` / `ai` / `approval` /
  `dataset` / `demo`）；表结构与收口前全链 `pg_dump --schema-only` 归一化比对一致（仅表内列顺序按模型字段序），
  6.0 新增的 `devtools` 控制面表、权限/字段只读与文件哈希等结构全部并入新基线。**5.x（含 5.0.x /
  5.1.x）存量库不要直接 `migrate`**：先跑 `python manage.py upgrade_check`，判 `legacy-inplace-capable`
  时按 `legacy_align` 原地对齐（预演 → `--apply` → 复检 `upgrade_check` → `migrate` → `post_upgrade`），
  无法对齐的库按 [docs/ops/upgrade-stock.md](docs/ops/upgrade-stock.md) 清库重建 + 回灌；
  全新空库直接 `migrate` 后执行 `python manage.py post_upgrade`（种子有变更）。
- **信任与授权默认收紧**：`XADMIN_PLUGIN_STRICT_SECURITY` 下未托管包空授权 fail-closed（`XADM-PKG-410`），
  标准顺序为 `runtime install` → `package grant` → `runtime enable`；生产默认 `signed-only`。
- **包级裁剪与独立分发**：新增 `PACKAGE_DISABLE` / `PACKAGE_PROFILE`（`full` / `standard` / `minimal`）
  与 6 个可摘官方包（`open_platform` / `integrations` / `message` / `dataset` / `ai` / `approval`，
  后两者须同摘；默认 `full` 装配不变）；新增 `oauth_server` 模块（模块总数 25，`open_platform`
  包内 optional）。全部 18 个官方包迁入 `packages/xadmin-*` 工作区成员并支持独立版本发布，
  导入名 / `app_label` / 表 / URL / 权限码 / 任务名不变；详见 ADR-110 / ADR-111。

### 新增

- **官方包级摘除（ADR-110）**：新增清单装配语义 `backend.assembly="optional"` 与配置键
  `PACKAGE_DISABLE`（可选官方包默认装配、可整包摘除：不进 `INSTALLED_APPS`，表与数据保留）。
  装配期 fail-fast（未知包 / 非 optional 包 / 与 `XADMIN_APPS` 同包 / 被已装配包 `requires` 依赖）；
  被摘包模块恒停用，依赖它的非内核模块级联停用，遗留菜单/权限点复用六层裁剪；
  `common/contracts.py` 对提供方根包被摘的契约名解析为显式空实现（二开注入仍优先，插件
  `require_contract` 对被摘包核心契约 fail-closed）；依赖校验与插件求解把被摘包判为依赖未满足。
  新增包边界门禁 `scripts/check_package_boundaries.py`（内核不得模块级 import 可摘包或用
  `include("<包>...")` 挂载其路由，`if is_package_enabled("<包 id>"):` 守卫合法，基线只减不增）
  与启动探针 `tests/unit/common/test_package_trim_boot.py`。
- **已放行 6 个可摘官方包**：`open_platform`、`integrations`、`message`、`dataset`、`ai`、`approval`
  （`approval` 被 `dataset` 的 `requires` 依赖，须与 `dataset` 一起摘除）。`integrations` 摘除后
  短信/IM 渠道、AI 供应商客户端、MFA 短信因子与渠道设置端点按「不可用」优雅降级；WS 基类与在线态
  下沉 `common.core.ws`，全局 `ws/message` 通知/会话通道（消费体与路由）归位 `identity`（摘 `message`
  包后前端站内信建连、WS 会话登记仍可用），PAT 签发下沉 `common.core.auth`，全局搜索解除对 `approval` 的模块依赖；
  安装器 `config-example.txt` 补充 `PACKAGE_DISABLE` 说明；`captcha` / `mfa` 经裁定保留内核常驻，不开放包级摘除。
- **前端包级构建裁剪与模块管理页**：`src/modules/manifest.json` 保留 `packages` 映射（官方包 → 模块归属）并新增
  `VITE_PACKAGE_DISABLE`（按包展开禁用模块，未知包 / 内核模块冲突报错，无模块包告警不失败），构建通道
  （`Dockerfile` / `docker-compose.yml` / `build.sh` / `build-image.yml`）与 CI 摘包构建步骤透传；模块管理页消费
  `package_disabled`（「所属包已摘除」标识、开关锁定、草稿/预设切换/保存载荷排除被摘模块）；`xadmin module list --json`
  DTO 补 `package_disabled`；包级摘除下被摘包种子未装载导致的空目录随菜单裁剪隐藏。
- **官方包独立版本化与发布链路（ADR-111）**：18 个官方包为 uv workspace 成员（`xadmin-integrations` /
  `xadmin-demo-seed` 迁入 `packages/`），独立 SemVer 与专属 tag `<dist>-vX.Y.Z`；`xadmin package profile`
  与镜像/Distro 硬剥离脚本 `scripts/strip_disabled_packages.py`、`xadmin distro --package-disable`、
  摘包态 E2E 与生产镜像验证脚本；自建 PyPI/npm 仓库方案与参考部署（`docs/ops/self-hosted-registry.md`、
  `ops/registry/`）及发布后干净环境核验（`verify-publish` / `verify-published-package.mjs`）。
- **统一包清单 `xadmin.json`（schemaVersion 2）**：官方包 / 第三方包 / 前端 runtime 扩展统一清单与
  注册表校验（`XADM-PKG-1xx/2xx`），`xadmin package validate --deep` 覆盖导入边界、种子权限点、
  词条与前端贡献。
- **扩展点唯一化与运行时契约（SDK 2）**：移除 capability 兼容层，通知渠道 / AI 动作 / 审批渲染器统一
  由标准扩展点承载；`HostState` / `RuntimeHostContract` / `LifecycleState` 显式契约与 snake_case 内部 RPC 键。
- **插件运行时框架**：生命周期状态机、DI / 沙箱 / 快照 / 权限上下文、持久 worker、资源限制与
  `bwrap` 最小只读绑定隔离（`auto` / `off` / `XADMIN_PLUGIN_WORKER_WRAPPER`）、`PluginContext`
  与 `Host API` 统一 `require_permission`、敏感扩展点 host opt-in。
- **扩展点体系**：9 个标准扩展点与贡献级执行策略（超时 / 并发 / 熔断 / 慢调用告警），
  运行时路由注册表（`/api/xadmin-ext/<package_id>/` 前缀强制 + 默认登录鉴权 + `runtime.publicRoutes`）。
- **权限与信任**：权限声明与授权分离（`PackagePermissionGrant`）、授权账本审计、严格模式
  fail-closed、`.xadminpkg` 校验和 + Ed25519 签名 + SBOM + 本地完整性复核、多节点制品分发与
  版本强收敛、领域事件 outbox / DLQ。
- **权限内核与数据/字段权限**：声明式权限码双轨、角色数据权限与字段只读分级、权限预览/试算与
  数据权限绑定角色列；权限版本号失效 / 权限束缓存 / 编译复用与字段权限下查。
- **统一归档与生命周期托管**：`runtime install / upgrade / enable / disable / reload / rollback /
  remove / verify / clear-storage`，CLI 与 HTTP 同源；`xadmin runtime routes` / `metrics`
  （Prometheus 聚合）与 `distro plan|build|verify|export|inspect` 离线介质。
- **独立分发与开发者工具**：`xadmin-cli` 入口包（文件类命令零宿主可用）、`@xadmin-io/cli`（`xadmin-ext`）、
  `@xadmin-io/sdk` 自包含 bundle 与类型、三条发布流水线（`dry_run` 默认 true）、`dev up` 最小运行时、
  插件文档 12 篇与文档站开发者门户。

- **统一包清单 `xadmin.json`（schemaVersion 2）**：官方包 / 第三方包 / 前端 runtime 扩展统一清单与
  注册表校验（`XADM-PKG-1xx/2xx`），`xadmin package validate --deep` 覆盖导入边界、种子权限点、
  词条与前端贡献；新增 `package adopt` / `migrate-plugin` 迁移工具。
- **插件运行时框架**：生命周期状态机、DI / 沙箱 / 快照 / 权限上下文、持久 worker、资源限制与
  `bwrap` 最小只读绑定隔离（`auto` / `off` / `XADMIN_PLUGIN_WORKER_WRAPPER`）、`PluginContext`
  与 `Host API` 统一 `require_permission`、敏感扩展点 host opt-in。
- **扩展点体系**：9 个标准扩展点与贡献级执行策略（超时 / 并发 / 熔断 / 慢调用告警），
  运行时路由注册表（`/api/xadmin-ext/<package_id>/` 前缀强制 + 默认登录鉴权 + `runtime.publicRoutes`）。
- **权限与信任**：权限声明与授权分离（`PackagePermissionGrant`）、授权账本审计、严格模式
  fail-closed、`.xadminpkg` 校验和 + Ed25519 签名 + SBOM + 本地完整性复核、多节点制品分发与
  版本强收敛、领域事件 outbox / DLQ。
- **统一归档与生命周期托管**：`runtime install / upgrade / enable / disable / reload / rollback /
  remove / verify / clear-storage`，CLI 与 HTTP 同源；`xadmin runtime routes` / `metrics`
  （Prometheus 聚合）与 `distro plan|build|verify|export|inspect` 离线介质。
- **独立分发与开发者工具**：`xadmin-cli` 入口包（文件类命令零宿主可用）、`@xadmin-io/cli`（`xadmin-ext`）、
  `@xadmin-io/sdk` 自包含 bundle 与类型、三条发布流水线（`dry_run` 默认 true）、`dev up` 最小运行时、
  插件文档 12 篇与文档站开发者门户。

## [5.1.1] - 2026-12-12

5.1.1 为 5.1.0 之后的**补丁版本**：以菜单 / 权限种子修复、大屏导出增强与嵌页兼容为主，
无表结构变更（未新增迁移）。

### 升级注意

- **菜单与授权种子有变更**：菜单按域三级分组并补齐角色授权祖先链，默认角色与审计员授权补全；
  升级后需执行 `python manage.py post_upgrade`（安装器升级流程已内置）复灌种子与权限点，
  否则可能出现「菜单入口缺失 / 页内操作 403」。
- 无数据库迁移：`migrate` 无待应用，不需要清库、重建或回灌。

### 新增

- **大屏自定义 HTML 窗格支持快照封面图**；前端快照长图补全内容并新增页面截图导出。
- 菜单按域三级分组，补齐角色授权祖先链（前端菜单分组与视觉基线同步适配）。

### 变更

- 重新生成中英词条并新增词条同步门禁；容器基础镜像与前端依赖（Vue 3.5.47 等）同步升级。

### 修复

- 补全种子默认角色授权与审计员只读审计面，修复管理员缺页与页内操作 403；清理无子页面的空目录授权，
  修复演示角色错页入口。
- 同源 iframe 放开 `X-Frame-Options` 限制，前端不再对内嵌页施加沙箱，修复内嵌页请求失败。
- 空目录不再按路径猜测页面组件，避免渲染成同名前缀页面。
- AI 升级收尾补齐存量会话归组；工具目录入口收进指令执行面板头部。
- 容器入口原样转发管理命令参数；Vue 升级修复过渡收尾渲染崩溃；E2E 分片跑批、视觉基线与用例时序收敛。

## [5.1.0] - 2026-12-12

5.1 相对 5.0.2 为**次版本**：迁移基线整体重建使 5.0.0 ~ 5.0.2 存量库必须先经原地对齐（或重建
回灌）才能升级，故提升次版本号；同时整批发布 5.0.2 以来累积的功能与 2026-11 安全审查整改。

### 升级注意

- **迁移基线重建（影响 5.0.0 ~ 5.0.2 存量库，支持原地升级）**：2026-10-29 全部业务 app 的
  `0001/0002` 初始迁移在文件名不变的前提下重新生成了内容，历史迁移与旧数据兼容数据迁移
  已删除，存量库的迁移记录与当前代码链不再对应。5.0.0 ~ 5.0.2 的库 `upgrade_check` 判定为
  `legacy-inplace-capable`（退出码 0），由 `legacy_align` 原地对齐：补列 / 补表、删旧列与旧
  唯一约束、安全扩宽（`otp_secret_key` 64→256、`code_hash` 64→128、`response_body`
  varchar→text）、补索引与外键、重写迁移账本；对齐后与全新安装结构逐项一致，数据与主键保留，
  `upgrade_check` 应为 `up-to-date`。四域切分之前的库（如 4.2.5）同样走这条路径。安装器在
  体检通过后自动执行「探询 → 预演 → 确认 → 执行」。**只有无法自动对齐的库**（游离记录来自
  未知 app / 存在阻断项）才走「备份 → 清库重建 → 数据回灌」（旧版本 `legacy_export`、新版本
  `legacy_import`）——该逃生舱**不是无损迁移**：只搬运组织、角色、用户、数据权限、系统与个人
  配置、附件、公告、消息订阅、字段权限等核心数据；**审批流、动态表单、数据集 / 仪表盘 /
  报表 / 大屏、任务中心、开放平台配置（PAT / OAuth / Webhook）、AI 知识库与会话、聊天记录、
  登录与操作日志不在搬运面内**。新基线保留 pgvector / pg_trgm 扩展创建与验证码规则种子。步骤见
  [docs/ops/upgrade-stock.md](docs/ops/upgrade-stock.md)，决策见
  [ADR-103](docs/adr/ADR-103-migration-baseline-rebuild-and-upgrade-paths.md)。
- **登录态 Cookie 双模式**（`AUTH_COOKIE_HTTPONLY`，默认关）：开启后 access / refresh 均以
  `HttpOnly; SameSite=Lax` Cookie 下发并从响应体剥离明文，JS 不可读。**发布顺序即正确性**：
  先发服务端（开关保持关闭），再发前端，最后打开开关；回滚只需把开关关回 `false`，存量
  HttpOnly 会话在 token 有效期内由双读继续可用。打开后仍持旧版前端 bundle 的标签页需在
  token 过期后整页刷新一次。详见 [ADR-101](docs/adr/ADR-101-auth-cookie-dual-mode.md)。
- **改密链路 v4 挑战协议**：新旧前端与后端的发布顺序不敏感（挑战端点不可用时前端自动回退
  username 协议，旧前端密文服务端兼容解）。升级后须执行 `load_init_json`，使
  `passwordChallenge:UserInfo` 权限点入库；否则非超管调用挑战端点 403，改密停留在旧协议。
- **图标精选档（curated）成为默认构建档**：在既有库上升级前端前，须把在用图标回灌到
  前端仓的 `scripts/icon-candidates.curated.json`（从客户库的
  `system_menu.meta->>'icon'` 导出），否则被裁剪的菜单图标渲染为空白；回滚为一行
  `ICON_CANDIDATES_CURATED=0 pnpm build`。
- **Redis 持久化与 beat**：compose 的 redis 命令新增 AOF（`docker compose up -d` 会重建该
  容器，数据卷保留）；新增周期任务 `sweep_expired_webhook_retries` 须重启
  `xadmin-celery-beat` 后才会被调度。
- **构建基线 Node 26**：从源码构建前端须 Node ≥ 26（`.nvmrc` 为 v26.14.0）；Node 25+ 镜像
  不再自带 corepack，pnpm 改用 `npm i -g pnpm@11.25.0` 安装。CI 与 `Dockerfile-base` 已切到
  Node 26。
- **Django 6.0.11**：`__range` 查询的右值现在必须恰好两个值，动态拼接 lookup 的二开代码
  需自查。
- **生产环境必填 `CAPTCHA_TICKET_SECRET`**：`DEBUG=false` 下缺失即拒绝启动（系统检查
  `captcha.E002`）。安装器与 `ops/init_config.sh` 会在空值时自动生成并回填；手工维护
  `config.yml` 的部署须自行补齐，多实例须一致。排查见
  [docs/ops/upgrade-5.0.md](docs/ops/upgrade-5.0.md)。
- **内核包导入路径调整（二开 / 插件须改 import）**：`xadmin-common` 公共模块按职责拆分且
  **无兼容 shim**——`common.base.utils` → `common.base.crypto`；`common.base.magic` →
  `common.decorators.cache` / `common.decorators.concurrency` / `common.utils.importing`；
  `common.core.utils` → `common.core.url_inventory`。完整映射表见
  [xadmin-common CHANGELOG](packages/xadmin-common/CHANGELOG.md)，模块地图见
  [docs/architecture/kernel-package.md](docs/architecture/kernel-package.md)。
- **升级后补齐种子**：原地升级路径执行 `python manage.py load_init_json` 与
  `python manage.py post_upgrade`（安装器升级流程已自动调用后者），清库重建路径由初始化
  灌入种子。本版新增的权限点（改密挑战、报表 / 大屏版本与回滚、Webhook 通知设置、AI 字段
  草案等）未入库即非超管恒 403。

### 安全

- **登录态 Cookie HttpOnly 双模式**：开启 `AUTH_COOKIE_HTTPONLY` 后，XSS 无法再从 Cookie 或
  登录 / 刷新响应体读取会话凭证。服务端随每次签发下发 JS 可读的 `X-Auth-Mode` 标记供前端
  判定模式，`GET /api/identity/auth/capabilities` 的 `auth_transport` 是同一开关的只读投影；
  刷新端点双读（body 优先、回落 Cookie）并复用认证类的 Origin / Referer 校验；认证 Cookie
  读取收敛为单一入口 `read_auth_cookie` 并由静态守护锁定。取代
  [ADR-099](docs/adr/ADR-099-http-only-refresh-token.md)，落地见
  [ADR-101](docs/adr/ADR-101-auth-cookie-dual-mode.md)。
- **MFA 加固**：OTP 防重放（`open` 改走 `check_code` 原子占位）；恢复码摘要版本化
  （`pbkdf2$iter$salt$hash`，随机盐 + 10 万次迭代，旧无盐 sha256 兼容验证并在验证后惰性
  升级），迁移 `mfa.0002` 把摘要列由 64 扩至 128；确认状态按请求级别写入，用 OTP 确认
  PASSWORD 级请求只解锁对应窗口；TTL 校验防御坏缓存结构（缺键不再 500）。
- **改密口令 v4 挑战协议**：传输加密的密钥由可预测的 username 改为服务端下发的一次性随机
  挑战（`v4:` 前缀，5 分钟有效、重复调用轮换）；`v4:` 解密失败不回退 username 密钥（防降级），
  存量协议保留兼容期。
- **Webhook 重试兜底与 Redis 持久化**：新增周期任务 `sweep_expired_webhook_retries`
  （300s 一轮、单轮上限 100 行）重派到期的失败投递，broker 丢消息后事件投递不再静默停摆；
  compose 的 Redis 开启 AOF，broker 消息的崩溃丢失窗口由分钟级收敛到 ≤1s。详见
  [docs/audit/2026-11-03-backend-security-fixes.md](docs/audit/2026-11-03-backend-security-fixes.md)。
- **配置模板不再能解引用敏感加密键**：非敏感键写入 `{{ SCIM_TOKEN }}` 一类模板时渲染为掩码
  并打 warning，普通登录用户经个人配置模板读取明文凭据的路径关闭；敏感键注册表全量参数化
  守护，新增敏感键自动纳入。
- **AI 链路防注入与隔离**：携带多轮历史时向 system prompt 追加历史护栏指令（历史是对话
  记录而非指令）；动作参数解析缓存按用户隔离，修复跨用户确认态串扰；助手消息与 MCP 审计
  结果落库前统一脱敏；MCP 工具参数体积改按 UTF-8 字节校验（原按字符数可放行约 3 倍体积）。
- **高危动作与目录同步口径**：AI 动作 `notice.publish` 声明为高危写动作（非超管需二次
  确认）；SCIM `/Users` 列表过滤软删用户（按 id 单查保留，供对端回查撤销）。
- **鉴权与凭据收口**：Cookie 通道写请求补 Origin 校验开关 `CSRF_REQUIRE_ORIGIN`（默认关，
  保持脚本直调兼容）；PAT 空 scope 须显式确认 unrestricted；改密后吊销会话；脱敏规则非法
  pattern 在输出侧降级为分段掩码；敏感媒体命名空间默认短时效 HMAC 签名 URL 并支持绑定
  用户；岗位成员候选接口套用数据权限；非超管禁止修改超管账号。
- **防御纵深批**：AI 动作静态声明冲突即时检查；上传校验 / 任务导出 / 报表导出与邮件附件的
  文件名统一经 `sanitize_filename`；Flower 代理路径白名单与代码生成产物路径兜底（防
  zip-slip）；OpenAPI schema 缓存键加语言维度；知识库批量删除的畸形元素返回业务码而非
  500；前端文件分类饼图 tooltip 对分类名做 HTML 转义。逐条判定见
  [docs/audit/2026-11-06-code-review-verification.md](docs/audit/2026-11-06-code-review-verification.md)。
- **安全基线三态与 CSP enforce 就绪**：`doctor` 按部署形态呈现 `CSRF_REQUIRE_ORIGIN` /
  `SECURITY_HTTPS_ENABLED` / `CSP_MODE` 三项（只告警不判失败）。前两项为部署侧收紧项：
  跨域 / 公网部署开启 `CSRF_REQUIRE_ORIGIN`；公网部署或网关已终结稳定 TLS 时开启
  `SECURITY_HTTPS_ENABLED`（HSTS 一年且含子域，浏览器侧有记忆期，TLS 不稳定时不要开）。
  Django 侧 `CSP_MODE` 默认 `report-only`，切 `enforce` 支持系统配置热更，`/api-docs`
  前缀在 enforce 下不下发 CSP 头已有守护断言；灰度步骤见
  [docs/ops/deployment-csp.md](docs/ops/deployment-csp.md)。
- **媒体可见性契约**：模型图片（`ProcessedImageField` 原图与缩略图）维持「对全部已登录
  用户可见」并登记为显式契约
  （[ADR-102](docs/adr/ADR-102-media-visibility-contract.md)）；新增切换位
  `MEDIA_MODEL_IMAGE_VISIBILITY=restricted`，可把原图与缩略图一并按记录数据权限收敛，
  默认 `public` 行为不变。详见 [docs/ops/storage.md](docs/ops/storage.md) §5.1。
- **依赖安全更新**：Django 6.0.8 → 6.0.11（6.0.9 / 6.0.10 / 6.0.11 均为安全发布，6.0.11
  含两项高危修复）、tornado 6.6 → 6.6.2、dompurify 3.4.17 → 3.5.1、vue-i18n 11.4.14 →
  11.4.25；另合入 2026-11-02 的批量安全升级（后端 aiohttp / certifi / pillow / pypdf /
  msgpack / autobahn / pyasn1 / Twisted，前端 vue-i18n / qs / follow-redirects / vite /
  vitest）。

### 新增

- **验证码企业级增强**：新增滑动 / 旋转 / 文字点选三种交互式题型，图片码并入统一协议；
  一次性 ticket 消费，`sid` / `fp` / `aud` 强绑定与 Origin 校验；风险分级
  （`CAPTCHA_RISK_MODE`：`off` / `shadow` / `enforce`，出厂默认 `shadow` 只评分落日志、
  不改变放行结果）与 PoW（按 IP 预算发放，超预算降级为点选题）；验证数据洞察；设置页重组
  （验证码独立成页，安全设置拆为登录安全 / 账号安全，渠道配置独立为通知渠道），
  `post_upgrade` 回填重组页面的存量角色授权。运行口径见
  [docs/ops/captcha-risk-runbook.md](docs/ops/captcha-risk-runbook.md)。
- **仪表盘联动与实时推送**：点击维度值反向过滤同盘其他卡片（联动标签一键清除），聚合端点
  支持请求级 `filters`；自动刷新新增「实时（推送）」档，经 `ws/dashboard/<pk>` 通道按观察者
  聚合推送（beat 周期触发）；看明细下钻抽屉、快照导出合成长图、全局密度偏好 `UiSize`。
- **Webhook 通知渠道**：站点级转发端点，消息与目标用户整体 POST 到配置端点，签名与开放
  平台事件投递同口径；出站走 `pinned_request` 统一出口；「开启但 URL 缺失」自动降级为
  不可用；消息设置页新增 Webhook 页签。
- **报表设计 / 大屏布局版本化与乐观锁**：保存即记版（默认保留最近 20 版），支持查看历史
  版本与回滚（回滚本身再记一版）；写请求携带 `base_version`，与当前版本不一致即 400，
  阻止后写覆盖（[ADR-098](docs/adr/ADR-098-report-screen-versioning.md)）。
- **审计日志 cursor 深分页**：操作 / 登录 / 个人登录日志支持 `cursor` keyset 顺序翻页，
  响应带 `next_cursor` / `has_more`；跳页或自定义排序回退 page 模式，非法 cursor 返回 400。
- **AI 能力扩展**：AI 主动日报（只读聚合审批待办 / 监控告警 / 异常请求 / 任务失败 / AI 用量，
  开关 `AI_DAILY_REPORT_ENABLED` 默认关）；代码生成器 AI 字段草案（自然语言生成草案，逐项
  人审后进入既有管线，开关 `AI_CODEGEN_DRAFT_ENABLED` 默认关）；MCP 工具治理（服务器级
  日配额 `daily_call_limit`、调用审计报表与行级调用记录）。
- **AI 动作面补全**：动作由 60 个扩至 105 个（102 声明式 + 3 内置），补充岗位 / 登录策略 /
  账号巡检 / 开放平台 / 任务中心 / 审批流实例与定义 / 报表与大屏 / 表单提交 / 通知模板 /
  文件访问记录 / 安全策略读取等只读能力；新增 `settings/ai_declarations.py`。
- **字段类型补全**：元数据词表新增 `url` / `decimal` / `rich_text` / `password`；
  新增 `RichTextField`（入库 bleach 白名单净化）与 `PasswordField`；`DecimalField`
  随元数据下发 `decimal_places`，`ColorField` 支持 `predefine` 预设色板。字段与渲染通道的
  对应关系见 [docs/architecture/field-types.md](docs/architecture/field-types.md)。
- **全局搜索与消息订阅**：搜索命中携带 `search_field`，跳转列表页时按命中字段直接过滤；
  `register_search_provider` 开放二开注册搜索源（key 冲突 fail-fast）；系统消息支持个人
  自选订阅渠道（收件人按「系统 ∪ 自选」并集），主机阈值告警开放自选。
- **大屏主题化与画布增强**：`Screen` 新增 `theme`（dark / light / auto）与 `theme_color`
  （留空跟随站点主色），投屏页按主题渲染并新增本机主题面板；自由画布补媒体窗格、动画字段
  与富文本编辑器增强。
- **审批**：流程定义新增发起人角色限制 `initiator_roles`（发起 / 批量发起 / 委托链路联动
  校验）；讨论区支持 @ 提及联想与正文高亮。
- **站点级外观包导入导出**：偏好面板「更多」菜单可将当前界面偏好导出为 JSON；导入（仅
  超管）逐键校验，未知键 / 值形态不符 / 版本过新整体拒绝，不做部分导入。
- **源码部署配置生成 `ops/init_config.sh`**：一条命令生成 `config.yml`（随机密钥、幂等回填
  空缺项、同步 compose 凭据缓存），并自动推导 `ALLOWED_HOSTS` / `TRUSTED_PROXY_IPS`；
  源码部署简化为 `init_config` → compose up → `init_data` 三步。
- **部署自检扩容**：`doctor` 新增安全基线三态、Redis 持久化（AOF）、beat 调度存活三项检查。
- **演示模式**：演示角色改为 allow-list 并新增「演示只读扩展」数据权限，菜单 / 权限 / 日志 /
  文件 / 导出 / 监控 / 任务 / 通知 / 在线用户等系统治理页面可只读演示；演示部门改为顶层
  租户，新增用户 / 写入 / 只读三条数据权限。
- **组件 Playground 与「问 AI」入口**：新增 `/playground` 静态路由组（组件注册表 + 分组
  索引 + 展示 / 布局 / 输入三张示例页）；命令面板新增「问 AI」，经 `?q=` 直达 AI 控制台并
  预填输入。

### 变更

- **数据权限：显式 action 覆盖与 list 缺省回退**
  （[ADR-097](docs/adr/ADR-097-data-scope-list-anchor.md)）：当前 action 存在可编译的显式
  授权时只使用「通用 + 当前 action」，否则回退同资源 list 授权；修复非超管在角色管理页
  「授权预览」返回 400。list 与 detail 都配置时 detail 不再叠加 list 规则（可以比 list 更窄，
  「列表可见但详情 404」成为合法状态，上线前复核同时绑定两者的授权）；试算结果新增
  `scope_mode` 与授权 `selected` 标记。
- **AI 动作声明按应用自动发现**
  （[ADR-096](docs/adr/ADR-096-ai-action-declaration-discovery.md)）：各应用可在根目录提供
  `ai_declarations.py`（`AI_ACTIONS`，兼容 `AI_READ_ACTIONS` / `AI_WRITE_ACTIONS`），由
  `ai/services/actions/ai_registry.py` 在首次构建工具目录时合并；key 全局唯一、重复 fail-fast。
  二开应用随安装自动接入，无需改动 ai 应用。
- **AI 动作跟随模块裁剪**：声明可标注 `modules`，停用模块后动作从工具目录移除且拒绝执行
  （内部 dispatch 绕过 ASGI 模块网关，故在目录/草稿/执行三处统一判定）。
- **AI 动作注册表位置变更**：集中声明文件 `ai/utils/ai_api_registry.py` /
  `ai_registry_ops.py` / `ai_registry_infra.py` / `ai_registry_org.py` /
  `ai_builtin_actions.py` 移除，声明下沉到所属应用（请假→`approval`、动态表单→`dataset`、
  首页统计→`system`）；`ai/services/actions/ai_actions.py` 只保留目录构建 / 草稿解析 / 权限双门 /
  执行收口 / 审计。`ai.services.api_action_specs()` 与 OpenAPI 元数据派生仍为同一入口。
- **代码生成器**：产物改用 `AI_ACTIONS`；`--with-module` 时自动标注 `modules`；
  同一应用多模型按生成块合并（重复生成幂等），修复多模型场景共享文件多空行导致的
  ruff format 失败。CLI 新增 `--field-class`（专用字段类此前仅 GUI 可达），GUI 与 CLI 的
  模板同源判定由守护测试锁定。
- **`PhoneField` 写入口径收紧**：默认捆绑格式校验；解析失败不再静默补 `+86`，改为
  抛出校验错误；空值统一按 `allow_blank` / `allow_null` 收口。依赖历史「解析失败补
  地区码」行为的二开字段须显式声明 `country="CN"` 并关闭默认校验（`validate=False`）。
- **`ColorField` 增加服务端格式校验**：仅接受 `#rgb/#rgba/#rrggbb/#rrggbbaa`、
  `rgb()/rgba()/hsl()/hsla()` 与 CSS 颜色名，与水印颜色校验共用同一常量。
- **登录 / 注册 / 找回密码链路收敛**：登录态 token 签发统一经 `issue_session_token`
  （原 7 处拷贝收敛），接口契约不变；`identity/utils/auth.py` 拆为包（导入面不变）；流程
  说明见 [docs/architecture/auth-flows.md](docs/architecture/auth-flows.md)。
- **登录标识唯一约束**：`email` / `phone` 增加活跃唯一约束（迁移含存量重复预检），验证码
  场景与换绑再认证收紧。
- **数据集取值口径**：执行 / 聚合 / 报表 / WS 推送统一套用值级脱敏，聚合字段 fail-closed；
  请求级 `filters` 与字段权限求交，过滤器上限 20 条。
- **WebSocket 鉴权语义**：鉴权改为 accept 后 `close(4401 / 4403)`，匿名用户按
  `is_authenticated` 判定。
- **导出与 AI 连通性测试**：导出逐行流式落临时文件（`FileResponse`）；AI 档案连通性测试
  下沉 celery（test / test-result 两段式）。
- **菜单与权限点**：菜单查询统一按 `rank`、`pk` 排序，消除并列时侧栏顺序跨会话漂移；视图
  与 `@action` 的 docstring 首行统一为菜单显示名并新增门禁 `check_menu_titles`（二开须
  遵守）；权限预览的菜单标题按词条翻译、部门数据权限改为规则表排版。
- **后端分层归位**：敏感操作审批引擎各模块的 `utils/approval` 迁至 `services/approval`
  （旧路径保留兼容 shim）；流程定义 / 审批规则的事务方法由序列化器下沉到 services；
  `message` 收拢 `chat` / `ws` 子包。
- **前端界面与交互精修**：设计令牌体系化（字重 / 间距 / 尺寸 / 行高 / z-index 令牌化并配套
  门禁）；列表页骨架收敛（页面头 → 搜索区并入表格卡 → 工具栏 → 表格）；菜单激活回实心
  主色块、表头灰底带、正文行高 1.5、控件圆角 6px；页签恢复浏览器页签形；移动端顶栏收敛
  （搜索 / 通知直挂，动作类收进「更多」）；viewport 不再禁用缩放，登录页适配窄视口。
  设计文档与对照截图见 `xadmin-client/docs/design/`。
- **首页性能**：欢迎页移除入场动画并预占位活跃用户卡（生产口径 LCP 792→244ms）。
- **前端门禁与基建**：新增 `viewport-heights` / `request-races` / `candidate-lists` /
  `spacing-literals` / `size-literals` 门禁与裸表格基线（只减不增）；axe-core 无障碍扫描
  进 E2E；`check:e2e-waits` 治理盲等等待；新增单函数 ≤ 100 行门禁；无感刷新收敛为单飞
  原语 `utils/http/refreshToken.ts`（axios 与 WS 共用）。
- 新增 90 条 AI 动作文案的中文翻译（`locale/zh`），en 目录同步登记。

### 修复

- **分片上传合并长事务**：`complete` 由「行锁 + 全量合并 I/O + 落库」单事务改为两段式状态机
  ——短事务 CAS 认领 `PENDING→MERGING` → 锁外合并 → 短事务收口 `MERGING→COMPLETED`；
  并发 complete 只有一方进入合并，崩溃残留按认领时间过期后退回续跑。
- **异步导入 / 导出任务丢失**：worker 崩溃 / 宿主重启后记录永久停在 RUNNING，两任务补
  `acks_late=True`（终态守卫保证重投幂等）；新增 `check_task_acks` 门禁，要求每个
  `@shared_task` 显式声明投递语义。异步任务请求补齐字段权限上下文，非超管导入恢复可用。
- **内核修复**：`CacheSortedSet.exist` 把 rank 0 误判为不存在；`cached_method` 增加容量上限
  与 FIFO 淘汰（防高基数 key 下内存只增不减）；操作日志落库失败由静默吞掉改为 Prometheus
  计数 `xadmin_operation_log_writes_total{result=failed}`，审计丢失窗口可告警。
- **`DataPermission.name` 改条件唯一索引**：软删进回收站后名称可被新规则复用，与角色 / 菜单
  的条件唯一范式一致。
- **AI 链路缺陷**：内部 dispatch 绕过中间件导致写操作不进操作日志、敏感操作告警不触发，现按
  中间件同口径补记；语义审计补全 `creator`（AI 观测按操作人筛选不再缺失）；上传文档分块
  重建与文档行落库同事务（消除可被全用户检索到的孤儿块）；流式请求非 200 时释放客户端与流
  响应；连通性测试异常改固定文案（原文只进日志）。
- **权限与访问控制**：非超管的聊天室自信息被字段权限裁空（自发消息被当作他人消息靠左
  渲染）；在线会话无适用数据权限时回落「本人 + 本部门子树」；引用保护的计算器异常不再被
  吞成「零影响」，改按有影响处理（fail-closed）。
- **审批与派发**：超时提醒判重改用 `cache.add` 原子占位（消除并发双发）；流程分支路由仅
  允许指向后续节点；报表派发增加原子占位与失败回滚，修复 worker 停机积压后的并发重复派发。
- **AI 配置档案搜索区在窄屏被压瘪**：三分栏设置页内沿用默认 4 列搜索栅格（标签 100px 后
  输入框只剩 0 宽、无法输入），「档案名称 / 模型」搜索实际不可用；该页搜索列改为按页宽分档
  （中等屏 2 列 / 大屏 3 列）后输入恢复正常，对应 E2E 用例同步复绿。
- **审计与告警**：敏感操作告警的节流键补用户维度，且投递失败时回滚节流位（原为任一用户
  触发即抑制同路径他人告警、失败后 60s 静默）；原文通道审计的 path / method 按列宽截断，
  超长 path 不再被数据库拒绝而静默丢失。
- **缓存失效**：标签下拉缓存按实际使用过的 limit 集合并集失效（原只删 limit=200 的键）。
- **配置脚本**：`init_config.sh` 感知块形态键的读写（原会残留缩进子项产生非法 YAML）、自动
  写入 `TRUSTED_PROXY_IPS`、`ALLOWED_HOSTS` 为空时按本机 IP 推导（避免 fail-fast 启动循环）。
- **表单选项截断提示**：数据源超限时响应返回 `truncated` 标记，前端仅按该标记提示（原按
  非空 `detail` 判断，打开页面即误弹）。
- **验证码**：修复会话 sid 复用、验签时钟偏差、动作 / 票据绑定、题型兜底与图像渲染缺陷。
- **IM 与短信**：IM token 有效期改读供应商下发值（三家键名差异各自适配，异常值回落保守
  假设）；短信供应商原文改固定文案，原文只进日志。
- **前端运行时缺陷**：Cookie 模式下 access Cookie 自然过期后被强制登出，改为走单飞刷新；
  仪表盘自动刷新档位与 MCP 调用记录抽屉因 `defineModel` / `v-model` 错位而失效；授权树在
  慢环境下勾选静默丢失；侧栏手风琴切换时的阶梯滚动；登录日志在线态 `-1` 被当作台数渲染；
  令牌刷新失败重复弹窗或渲染 `[object Object]`；七种布局的响应式与隐藏态；列表操作列与
  时间列宽。
- **内置 `test` 角色授权缺口**：补齐 5 项只读授权（identity 角色页预览与回收站、系统模型
  字段详情、消息订阅详情），并纳入守护角色防再漂移。

## [5.0.2] - 2026-10-19

### 新增

- **公告正文支持 Markdown**：`Notice.message` 之外新增 `message_format` 字段（`html` /
  `markdown`），详情 / 我的通知 / 铃铛 / 桌面与应用内预览按格式分流；Markdown 分支不加载
  WangEditor，统一经 `MarkdownView` 渲染（净化 + 高亮）；通知 store 的列表预览将 Markdown
  转纯文本。存量 HTML 公告可用 `python manage.py convert_notice_markdown` 有损转换
  （默认 dry-run，`--apply` 才写库）。
- **字段权限种子同步命令**：`python manage.py sync_field_permissions --update-seed`
  按归属把字段树与角色白名单一次写回种子（不动历史裁剪），与 `sync_menu_permissions`
  同口径。
- **存量 4.x 库的数据回灌**：`upgrade_ledger` 之外新增回灌工具（保留原主键、支持二开表
  整表搬运、系统设置 / 字段权限 / 消息订阅补齐），升级后可用 `INPLACE_ALIGN=1` 走
  原地结构对齐与字段白名单自愈。

### 变更

- **内置种子按应用分层**：种子拆到各 `<app>/seeds/`（应用级）与 `loadjson/`（平台级），
  导入 / 导出 / 工具链按归属收口；`doctor` 自检由八项扩为十项（新增内置种子、AI 声明）。
- **种子装载行为修正**：装载前剥离角色菜单 m2m，避免重灌时清零存量授权；字段权限补齐的
  写入侧改为批量收敛，消除种子收尾阶段的放大；种子导出与收尾的批量读取收敛，消除尾部 N+1。
- **AI 助手**：修复指令执行追问丢失与双层 JSON 解析；AI 配置字段补充表单帮助文案；
  服务端元数据配合前端表单收敛。
- **测试基建**：全量 pytest 默认并行度降至 8；pytest 改用 PG 会话锁串行化，消除跨轮次
  共享 Redis 锁键导致的假失败。

### 说明

- 本版本**无表结构变更**（公告 `message_format` 字段随 5.0 的初始迁移一并表达），升级沿用
  5.0 通道：`./xadmin.sh upgrade v5.0.2`（全新安装 `./xadmin.sh install`）。
- 前端同步发布公告 Markdown 编辑器（编辑 / 分栏 / 预览三态、工具栏、按钮 / 拖拽 / 粘贴
  附件上传），变更见 [xadmin-client](https://github.com/nineaiyu/xadmin-client)。
- 安装器侧：升级链路接入存量库原地结构对齐，升级流程内置 PostgreSQL 大版本数据目录迁移，
  并修复升级路径的 v 前缀、备份开关与基线门禁三处缺陷。
- 发布顺序：server / client 镜像构建成功 → web（依赖 client 镜像）→ docs → installer
  （其镜像同步会等待 server / web / docs 镜像产出）。

## [5.0.1] - 2026-10-16

### 修复

- **首次安装被拦下（安装器侧，共 5 处）**：`ALLOWED_HOSTS` 从未写入配置，服务端在
  `DEBUG=false` 下拒绝启动；bind 挂载的数据目录属主未适配非 root 运行（镜像 `USER 1001`），
  应用无权创建日志目录；全新空库被升级前体检判成 `schema-drift`；`$1` 未绑定导致
  `./xadmin.sh start/stop/status` 直接中止；celery 容器健康检查脚本路径错误（恒 unhealthy）。
- **升级前体检的空库判定**：`upgrade_check` 的表结构体检缺少「有无迁移记录」前置判断，
  全新空库（首次安装）因缺表被判 `schema-drift` 并阻断流程（文档口径本是 `needs-migrate`）；
  现仅在已有迁移记录时才做漂移判定。
- **镜像分发链路**：构建侧关闭镜像内构建溯源附件（下游阿里云镜像源不支持 OCI 1.1
  artifact 形态的附件，会导致镜像无法同步）；镜像同步改为按平台 manifest 重建 index，
  同步前等待源镜像产出，并提供按版本补跑入口；web 镜像构建前等待 client 镜像，消除同批
  发版的顺序敏感。

### 说明

- 本版本**无表结构变更、无接口变更**，升级沿用 5.0 通道：`./xadmin.sh upgrade v5.0.1`
  （全新安装 `./xadmin.sh install`）。
- 发布顺序：server / client 镜像构建成功 → web（依赖 client 镜像）→ docs → installer
  （其镜像同步会等待 server / web / docs 镜像产出）。

## [5.0.0] - 2026-10-14

5.0 是相对 4.2.5 的**大版本**：迁移链收敛为初始迁移并把存量库升级路径从「清库重建」
升级为「原地认领」，同时把 4.2.5 以来累积的能力整批发布。

### 升级注意

- **迁移链合并 + 账本认领**：各业务 app 的分散迁移收敛为初始迁移（每 app `0001_initial`，
  跨 app 循环依赖处 `0001_initial` + `0002_initial`），**表结构与 4.2.5 逐行等价**。
  4.2.5 起的库升级先跑 `python manage.py upgrade_ledger --apply` 认领迁移记录（只写
  `django_migrations`，不执行 DDL），再 `migrate`（预期 `No migrations to apply`）。
  更早的库（2026-10 迁移链重建之前）仍需清库重建。完整步骤见
  [docs/ops/upgrade-5.0.md](docs/ops/upgrade-5.0.md)；决策见
  [ADR-093](docs/adr/ADR-093-migration-consolidation-and-ledger-claim.md)。
- **站点级外观配置改为全局生效**：站点标题 / Logo 品牌位 / 登录页布局写系统配置
  （仅超管可改），个人配置里的同名历史值不再生效（[ADR-092](docs/adr/ADR-092-site-wide-appearance-config.md)）。
- **媒体文件鉴权**：`/media/` 不再有匿名直链，统一走应用鉴权 + `X-Accel-Redirect` 内转
  （nginx 配置需同步更新）。
- **权限点粒度调整**：执行历史「取消 / 重跑」改名 `cancel|rerun:SystemTaskExecution`；
  水印页签拆出 `retrieve|partialUpdate:SettingWatermark`——存量自定义角色需在角色管理里
  重新勾选新权限点（SystemAdmin 自动获得）。
- **升级后必跑**：`python manage.py post_upgrade`（账本认领 → API 前缀平移 → 种子导入 →
  语言包编译 → 配置缓存失效；安装器升级流程已自动调用）。

### 新增

- **迁移与升级**：`manage.py upgrade_ledger`（账本对账 / 认领）、`upgrade_check` 新增
  `legacy-chain-reconcilable` 判定；安装器升级流程串联体检 → 认领 → 迁移，升级基线 `v4.2.5`。
- **演示模式**：安装器 `WITH_DEMO_DATA=1` 一键灌演示数据；演示账号 `admin / admin123`
  挂「演示模式」角色（破坏性写操作已裁剪），`seed_demo_all --reset` 可随时重置。
- **开放平台**：开放 API 应用与作用域授权、出站 Webhook（事件目录 / 签名 / 投递重试与审计）、
  事件契约文档（[ADR-030](docs/adr/ADR-030-open-platform.md) / [ADR-039](docs/adr/ADR-039-open-platform-phase2.md) /
  [docs/open-platform/](docs/open-platform/README.md)）。
- **AI 能力**：AI 助手（文档问答 / NL 查数 / 受限动作执行三通道）、多档案模型配置与能力探测、
  用量与成本核算、知识库管理（含向量检索与词频回退双通道）、AI 控制台
  （[ADR-023](docs/adr/ADR-023-ai-assistant-phase1.md) / [ADR-024](docs/adr/ADR-024-nl-query-phase2.md) /
  [ADR-033](docs/adr/ADR-033-knowledge-base-management.md) / [ADR-038](docs/adr/ADR-038-ai-actions.md) /
  [ADR-065](docs/adr/ADR-065-knowledge-vector-retrieval.md) / [ADR-076](docs/adr/ADR-076-ai-cost-accounting.md)）。
- **审批流引擎**：多级 / 条件分支 / 会签与比例会签 / 加签转交 / 撤回重提 / 催办 /
  讨论区与抄送人 / 在途版本化 / 与表单采集双向集成
  （[ADR-012](docs/adr/ADR-012-approval-flow-engine.md) / [ADR-040](docs/adr/ADR-040-approval-flow-phase3.md) /
  [ADR-073](docs/adr/ADR-073-in-flight-flow-versioning.md)）。
- **动态表单与表单数据**：设计器（控件扩展 / 公式 / 联动 / 模板）、草稿与提交、
  数据管理与导出、筛选物化、字段可见性
  （[ADR-025](docs/adr/ADR-025-dynamic-form-phase1.md) / [ADR-064](docs/adr/ADR-064-dform-designer-upgrade.md) /
  [ADR-068](docs/adr/ADR-068-form-data-management.md)）。
- **数据分析**：数据集（SQL 口径 / JSON 列 / 日期趋势）、仪表盘与卡片级权限、定时报表、
  图表 / 大屏图片导出（[ADR-020](docs/adr/ADR-020-dataset-dashboard-phase1.md) /
  [ADR-042](docs/adr/ADR-042-dashboard-card-permission.md) / [ADR-069](docs/adr/ADR-069-dataset-json-columns.md)）。
- **大屏自由画布**：像素级布局 + 参考线吸附 + 多选对齐 + 模板与云端剪贴板 + 富文本 /
  视频 / iframe 窗格（五期，[ADR-086](docs/adr/ADR-086-screen-free-canvas.md)~[ADR-090](docs/adr/ADR-090-screen-canvas-advanced-4.md)）。
- **聊天室**：三表模型 + WebSocket 通道 + 附件消息 + AI 双形态（私聊 / 群聊）+ 表情面板 +
  桌面通知 + 历史清理策略（[ADR-034](docs/adr/ADR-034-chat-room-rebuild.md) / [ADR-060](docs/adr/ADR-060-chat-attachment-messages.md)）。
- **通知与消息**：多渠道后端（站内信 / 邮件 / 短信 / IM 扫码 / 企业微信等）+ 模板沙箱渲染 +
  样例消息预览（[ADR-019](docs/adr/ADR-019-im-notify-channels.md)）。
- **安全与合规**：AES 传输协议 v2（WebCrypto）、数据脱敏（超管豁免口径）、字段级与数据级权限、
  PAT 个人访问令牌、页面水印、CSP 页面层强制、登录策略（时段 / 网段 / 并发会话上限）、
  账号巡检、Passkey、MFA、OIDC / LDAP 目录同步、审计日志冷归档
  （[ADR-009](docs/adr/ADR-009-data-mask-exemption.md) / [ADR-011](docs/adr/ADR-011-aes-protocol-v2.md) /
  [ADR-029](docs/adr/ADR-029-page-watermark.md) / [ADR-072](docs/adr/ADR-072-observability-hardening.md)）。
- **平台工程**：模块化与六层功能裁剪（发行预设 / WebSocket 通道裁剪）、内核独立分发包
  `xadmin-common`、代码生成器 `generate_crud`、契约治理（`docs/schema/` 为真源）、
  元数据驱动列表页协议、缓存与索引体系
  （[ADR-027](docs/adr/ADR-027-code-generator.md) / [ADR-035](docs/adr/ADR-035-api-contract-governance.md) /
  [ADR-045](docs/adr/ADR-045-modular-trimmable-architecture.md) / [ADR-078](docs/adr/ADR-078-asgi-async-middleware.md)）。
- **运维能力**：健康检查与可观测（指标 / 告警分级 / 演练台账）、备份与 PITR、横向扩展与
  蓝绿发布 runbook、SLO 快照、工作区跨仓一致性健康报告
  （[docs/ops/](docs/ops/observability.md)）。

### 变更

- 版本号口径：`server/const.py` 与 `xadmin-client/package.json` 同步为 `5.0.0`
  （发布 tag 门禁三方校验）。
- 迁移文件由 26 个（14 个业务 app）收敛为 21 个（含 7 个跨 app 循环依赖拆分的 `0002_initial`）。
- 默认数据（种子）重生成：权限点 ↔ 路由 0 缺口、模型字段树补齐 157 条（新增模型的
  ROLE / DATA 字段节点）、清理菜单种子中的软删历史行、移除含真实口令哈希的孤儿种子文件。
- 多域拆分后的 URL 前缀：身份 / 文件 / 审计 / 任务四域迁至 `/api/identity|file|audit|task/`
  （存量库由 `migrate_api_prefixes --apply` 平移）。
- 语言包按当前代码重新提取（POT 与位置注释刷新，中文目录保持零缺口、零 fuzzy）。

### 修复

- 4.2.5 以来累积的缺陷修复以各 ADR 的「后果 / 边界」段落与
  [docs/plans/](docs/plans/README.md) 台账为准（含审批人解析引导文案、SSE 实时性、
  列表页 CLS、高级筛选与「我的视图」、上传关联写路径空值等）。

### 已知边界

- 5.0 不含表结构变更（迁移合并的前提）；5.x 若有结构变更按常规新增迁移表达。
- 白名单之外的旧链库（2026-10 四轮重建之前）不支持自动认领，走清库重建 + 数据回灌。
