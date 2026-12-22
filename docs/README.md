# xadmin-server 文档中心

> 目标：**新人按本目录完成环境搭建与第一个功能开发**；开发中遇到"不报错但没效果"类问题先查
> [dev-pitfalls.md](dev-pitfalls.md)。外站 https://docs.dvcloud.xin/ 为补充资料，以本目录为准。
>
> 文档有 CI 守护（索引覆盖 / 事实一致性 / 教程镜像 / 手册路径 / 站点导航，见 §五），
> **新增文档必须登记本索引**。

## 一、二次开发：从这里开始（必读 9 篇）

| # | 文档 | 一句话 |
|---|------|--------|
| 1 | [guide/first-module-30min.md](guide/first-module-30min.md) | **30 分钟开发第一个业务模块**：建 app → `generate_crud` → 菜单授权 → `doctor` 自检（生成器主线） |
| 2 | [architecture/component-handbook.md](architecture/component-handbook.md) | **组件手册**：全景图 + 工程化设施 + 扩展点速查；后端 14 组见 [handbook-backend.md](architecture/handbook-backend.md)、前端 10 组见 [handbook-frontend.md](architecture/handbook-frontend.md)（含权威源路径） |
| 3 | [guide/recipes.md](guide/recipes.md) | **扩展流程处方集**：加字段 / 加按钮 / 自定义渲染器 / 定时任务 / AI 动作等 23 条任务步骤 |
| 4 | [architecture/overview.md](architecture/overview.md) | 架构总览：分层、元数据驱动、子体系速览、前后端协作时序 |
| 5 | [architecture/framework-cookbook.md](architecture/framework-cookbook.md) | 框架能力速查：ViewSet 选型 / Action↔BaseApi / 覆写红线 / 前端契约 |
| 6 | [architecture/方案选型与对比.md](architecture/方案选型与对比.md) | 选型决策依据：列表页三范式 / 组件选型速查 / 与同类方案对比 |
| 7 | [框架开发遵循准则.md](框架开发遵循准则.md) | 服务端 + 前端统一约定与检查清单（含数据字典 / i18n / 按钮交互） |
| 8 | [dev-pitfalls.md](dev-pitfalls.md) | 新手陷阱清单 24 条（**静默失败类问题先查这里**） |
| 9 | [guide/secondary-dev-quickref.md](guide/secondary-dev-quickref.md) | **二开速查**：门禁清单 / 模块注册 / 契约同步 / 审批接入 / 生成器使用——场景到权威入口的索引页 |

**三条先记住的心智模型**：① 列表页 = 后端元数据驱动（`search-columns` / `search-fields`）；
② 权限码 = `动作:组件名`（如 `list:SystemUser`，必须入库授权）；③ 契约变更先改 `docs/schema/` 再同步前端。

## 二、按需查阅（开发）

| 主题 | 文档 |
|------|------|
| 元数据协议 | [architecture/metadata-protocol.md](architecture/metadata-protocol.md)：字段语义 / `input_type` 推断链 / 四通道注册表 / 失败可见性 |
| **审批流引擎** | [architecture/审批流引擎边界.md](architecture/审批流引擎边界.md)：支持矩阵 / fail-closed 拒绝路径 / 并行网关区间模型 / 兼容与测试覆盖边界 |
| 字段类型矩阵 | [architecture/field-types.md](architecture/field-types.md)：Django 模型字段 → DRF → `input_type` 全量映射、逐类型四通道归宿、校验归属与候选池 |
| **扩展原语选择矩阵** | [architecture/extension-primitives.md](architecture/extension-primitives.md)：契约 / 扩展点 / 事件 / 模块 / 包 / runtime 能力面怎么选；Django app 通道 vs runtime 通道；宿主保留点 / 敏感点 / 官方 allowlist / 模块声明统一 `xadmin.json.modules` 与迁移兼容 |
| 数据集白名单 | [architecture/dataset-field-whitelist.md](architecture/dataset-field-whitelist.md)：模型/字段白名单来源、保存与执行双侧 fail-closed、新模型登记步骤与守护测试 |
| 框架内核发包 | [architecture/kernel-package.md](architecture/kernel-package.md)：`xadmin-common` 工作区布局 / 构建与宿主接线 / **内核 settings 契约表**（宿主必给与缺省键）/ 升级注记 |
| 权限体系 | [architecture/permission.md](architecture/permission.md)（三层 + 应用级授权；配置与排障以本篇为准，原独立教程已清理） |
| 菜单维护口径 | [guide/menu-maintenance.md](guide/menu-maintenance.md)：种子 path↔组件目录基本口径 / URL≠目录 例外清单（对账门禁白名单）/ 新增页面规范 |
| 模块化与裁剪 | [architecture/模块化与功能裁剪.md](architecture/模块化与功能裁剪.md)：三级分层 / 发行预设 / 六层裁剪 / CLI 与管理页 |
| **二开插件开发** | [guide/plugin-development.md](guide/plugin-development.md)：契约注入（`register_contract` / entry points）/ 应用级扩展点 / 模块声明与发行预设 / 种子决策树 / SDK 与运行时框架（DI / 扩展点与 `remove_point` / 9 个标准点全部 `stable` / 沙箱与 `subprocess` 持久 worker 契约 / 隔离导入 / 权限 / 生命周期与全文件源码快照回滚 / runtime JSON 存储 `context.storage` 与声明式种子 / 运行时托管 + HTTP 管理端点 / watcher 可观测 + 抖动 + 浸泡验证 / 前端 runtime 扩展取消语义 / 配置 Schema / 客观限制）/ 标准模板与 3 步上手 / 验证清单（独立 `xadmin-cli` 与 `@xadmin-io/sdk` 包、可运行样本 `examples/plugins/xadmin-demo-plugin`、`examples/plugins/xadmin-runtime-plugin` 与 `examples/plugin-templates/`） |
| **15 分钟插件（全流程主路径）** | [guide/plugin-15min.md](guide/plugin-15min.md)：`xadmin package create`（`--template` 可选模板）→ `xadmin dev` 本地调试 / `xadmin package install` 落库 / `xadmin runtime` 托管 → `generate_crud --plugin` → 前端页（`@/sdk/plugin`）→ 自检发布，含 CRUD / 审批终态回写 / AI 受限动作三个可复制模板与错误目录表 |
| **插件三步接入指南** | [guide/plugin-quickstart.md](guide/plugin-quickstart.md)：面向第三方开发者的零宿主改码最短闭环——`xadmin package create --template fullstack/backend/adapter/widget` → `xadmin dev` 本地验证与热重载 → `xadmin package install` 或 `xadmin runtime install/enable` 托管启用；模板矩阵、最小权限与沙箱声明、热更新与错误码表 |
| **最小核心与源码插件安装** | [guide/minimal-source-and-source-plugins.md](guide/minimal-source-and-source-plugins.md)：`export_minimal_source.py` 导出最小核心源码、源码插件包布局、`xadmin plugin install/list/remove`（目录 / 压缩包 / git 仓库、配置 / 台账 / 备份 / 回滚 / 重启）、`build_plugin_source.py` 单包与 `build_official_plugin_sources.py` 批量官方源码插件归档与 bundled 源码扩展边界 |
| **插件市场上架与安装** | [guide/plugin-market-publishing.md](guide/plugin-market-publishing.md)：模块 / 插件 / 插件市场分工与入口、第三方开发者打包签名 → `xadmin market index build/verify` 生成托管索引 → 管理员配源 / 上传 / 安装 / 授权 / 启用与问题码速查 |
| **代码生成器工作台（GUI + CLI）** | [guide/codegen-workbench.md](guide/codegen-workbench.md)：管理页「代码生成」入口与权限点、选模型 / 字段配置 / 选项 / 预览下载 / 批量 / 生成方案 / AI 字段草案、插件模型自动插件布局、包内应用默认路径、zip 落地步骤与排错 |
| **插件运行时框架（架构）** | [architecture/plugin-framework.md](architecture/plugin-framework.md)：内核五层（DI 容器 / 扩展点与标准目录（9 个标准点全部 `stable`）/ 沙箱与熔断降级 / 权限管控 / 生命周期与热更新）+ 既有 Package/Manifest/Contract/事件 + runtime JSON 存储；扩展点调用（含 `ExtensionHub.call_contribution`）、权限拒绝路径（含 `core.auth.policy` 与 `core.menu.provider` 敏感点）、官方包 allowlist、安全边界与兼容策略（对应 ADR-109）；选型先看 [extension-primitives.md](architecture/extension-primitives.md)；生命周期 / 沙箱 / 托管流程细节见 [plugin-runtime-lifecycle.md](architecture/plugin-runtime-lifecycle.md) |
| **插件运行时生命周期、沙箱与托管（流程细节）** | [architecture/plugin-runtime-lifecycle.md](architecture/plugin-runtime-lifecycle.md)：生命周期状态机与各阶段动作（发现 → 装载 → 启用 → 禁用 → 热更新/回滚 → 卸载）、并发锁、生命周期广播、`plugin.py` 查找序与隔离导入、沙箱执行与降级语义（熔断 / `subprocess` 持久 worker）、运行时托管与 watcher（`file`/`db`/`auto` 状态后端、DB 控制面与代次、单写者租约锁、归档安装签名策略矩阵、轮询与角色门控、持久化审计） |
| **插件安全、信任与运行时边界** | [architecture/plugin-security-and-trust.md](architecture/plugin-security-and-trust.md)：信任与严格模式（官方 allowlist / 启动摘要 / `doctor`）、授权账本与撤销 fail-closed 收敛、worker 隔离（默认 `auto` + bwrap 最小只读绑定；一次性沙箱子进程同一基线）、本地完整性与有界缓存（`runtime verify`）、runtime 路由权限点 / 公开路由 / 只读路由表、扩展点宿主保留与敏感点（`core.auth.policy` / `core.http.interceptor` / `core.menu.provider`）与贡献级熔断、深度校验与供应链（501/502/503/504、SBOM 锁文件解析、漏洞扫描）、事务 outbox |
| **插件分发、工具链与运维** | [guide/plugin-distribution-and-ops.md](guide/plugin-distribution-and-ops.md)：零宿主命令与 `xadmin dev up` 最小运行时、`.xadminpkg` 打包签名、离线介质（`distro export/inspect`）、安装 / 升级 / 回滚 / 卸载与 HTTP 端点、watcher 与出箱运维、兼容矩阵 / watch 预算 / 指标聚合 / 发布流水线现状与边界；**插件市场**（独立官方包 `xadmin-market` / 模块 `plugin_market`，ADR-112）的源、索引协议、API 与信任边界 |
| **插件 API 与命令参考（后端核心）** | [guide/plugin-api-reference.md](guide/plugin-api-reference.md)：后端稳定面与清单参考——`xadmin.sdk` / `common.plugin_sdk` 基础导出 + 运行时签名（DI 容器摘要 / 扩展点含 `remove_point` / 标准点目录 9 个全 `stable` / `ExtensionHub` 含 `call_contribution`）、清单 `permissions` / `sandbox` 字段表与问题码速查；沙箱 / 权限 / 依赖求解与 DI 明细拆为 [DI / 沙箱 / 权限 / 依赖求解 API](guide/plugin-api-reference-sandbox.md)，入口 / 上下文 / 持久 worker / 生命周期 / 全文件快照 / JSON 存储拆为 [生命周期与上下文 API](guide/plugin-api-reference-lifecycle.md)，CLI / 前端另见下列两篇 |
| **插件 DI / 沙箱 / 权限 / 依赖求解 API** | [guide/plugin-api-reference-sandbox.md](guide/plugin-api-reference-sandbox.md)：`ServiceContainer` / `ServiceScope` 与自动注入 / 并发语义；`SandboxPolicy` / `SandboxResult` / `CircuitBreaker` / `InProcessSandbox` / `SubprocessSandbox` / `SandboxManager` 与降级语义、一次性子进程协议；14 个权限常量、`PermissionPolicy`、`TrustResolver` 与 `core.auth.policy` 运行时接入；`requires` 依赖求解与问题码 |
| **插件生命周期与上下文 API** | [guide/plugin-api-reference-lifecycle.md](guide/plugin-api-reference-lifecycle.md)：`plugin.py` 查找序与导出、`PluginImportContext` 隔离导入（不改全局 `sys.path`/`meta_path`、私有命名空间、同名模块隔离、动态 `importlib` 残余边界）、`PluginContext` 方法表（含 `storage`）与生命周期载荷、`subprocess` 持久 worker（同启用周期复用状态、`disable`/`unload` 关闭、`enable` 新 generation/pid、超时进程组 SIGKILL、POSIX 限制、上下文 payload、`PluginStatus.worker`）、生命周期管理器与全文件快照回滚（资源 bytes / 跳过规则 / 上限 / 损坏恢复）、runtime 插件 JSON 存储与声明式种子（`PluginStorage` / `StorageBackend` / `InMemoryStorageBackend` / `DjangoPluginStorageBackend` / `RuntimePluginRecord`） |
| **插件 CLI 与 HTTP 管理端点参考** | [guide/plugin-api-reference-cli.md](guide/plugin-api-reference-cli.md)：`xadmin dev` / `xadmin runtime`（`list` / `status` / `health` / `enable` / `disable` / `reload` / `install` / `upgrade`）/ `xadmin package create --template` / `xadmin package settings` 参数、载荷字段与退出码；独立 `xadmin-cli` 入口；`/api/xadmin/plugins` 11 个 HTTP 端点、权限码（`SystemPlugin`）、鉴权 / 响应信封 / 错误映射、上传 20 MB 限制（`XADMIN_PLUGIN_UPLOAD_MAX_BYTES`）；环境变量（含 `XADMIN_PLUGIN_RUNTIME_WATCH_JITTER`）、`watcher` 统计字段与浸泡脚本（`--workers` 多进程 / 实测 / 局限） |
| **插件前端 SDK API 参考** | [guide/plugin-api-reference-frontend.md](guide/plugin-api-reference-frontend.md)：`@xadmin-io/sdk` 全量导出清单与独立包构建（`xadmin-client/packages/xadmin-sdk`、`pnpm build:sdk` / `check:sdk` / 自包含 `build:sdk:bundle`）；`build-sdk-types.mjs` 生成自包含 `dist-bundle/index.d.ts`（仅 import `vue` 类型）与 `pnpm verify:sdk:package` 发布包校验；runtime 扩展清单协议、加载 / 热重载 / 卸载 / 只读查询、错误码 `XADM-EXT-001~009`、代次取消与外部 `options.signal` 取消（AbortController / `raceWithCancellation` / 不堵塞队列）；runtime 词条默认 5000ms 超时与 `replaceRuntimeExtensionLocales` / `unregisterRuntimeExtensionLocales`；动态扩展点与扩展贡献；宿主接入与导入边界 |
| **插件框架已知限制与能力边界** | [guide/plugin-limitations-and-roadmap.md](guide/plugin-limitations-and-roadmap.md)：能力边界与客观限制（进程内沙箱不可强杀线程 / `subprocess` 持久 worker 无宿主注册面 / 快照范围与上限 / 隔离导入动态导入残余 / watcher 轮询与多进程状态文件 / 前端取消与词条边界 / 配置 Schema 仅后端 / `xadmin-cli` 与 `@xadmin-io/sdk` 分发边界 / 信任模型与 9 个 `stable` 标准点 / runtime JSON 存储与种子边界） |
| **插件专项验证、待办与复跑命令** | [guide/plugin-verification-and-roadmap.md](guide/plugin-verification-and-roadmap.md)：专项实机验证结论（签名 `.xadminpkg` 与生产默认 `signed-only` 策略矩阵 / `restore_db` / HTTPS / 5.1.0→5.1.1 升级与已发布 web 镜像差距）、未复测项与覆盖空白、待决策项优先级与复跑命令、40 KB 文档预算维护约定 |
| **插件远程实机与跨主机多节点验证** | [guide/plugin-verification-remote.md](guide/plugin-verification-remote.md)：2026-12-19~20 Tailscale 双 Linux 节点跨主机多节点（制品/版本收敛/租约/出箱）、干净 Linux 离线安装/升级与签名包/`purge`、bwrap 与 Ubuntu AppArmor userns 前提、watcher 多进程/24h 天级浸泡/长时与 gunicorn ASGI 多 worker、SDK/CLI 干净消费 |
| 认证扩展 | [architecture/auth-flows.md](architecture/auth-flows.md)（登录 / 注册 / 找回密码全链路、签发与处置两大收口、防枚举口径）、[architecture/mfa.md](architecture/mfa.md)（MFA / 412 协议）、[architecture/oauth-login.md](architecture/oauth-login.md)（第三方登录 / IM 扫码） |
| 目录同步 | [architecture/ldap-readiness.md](architecture/ldap-readiness.md)、[architecture/scim.md](architecture/scim.md)、[architecture/scim-idp-readiness.md](architecture/scim-idp-readiness.md) |
| 通知渠道 | [architecture/notification-channels.md](architecture/notification-channels.md)（新增渠道 = 新增一个文件） |
| **开放平台控制台** | [architecture/open-platform-console.md](architecture/open-platform-console.md)：SCIM / 第三方登录 typed 配置、令牌轮换与自检、用户侧已授权应用撤销、权限点与安全边界 |
| 缓存 / 索引 | [architecture/cache.md](architecture/cache.md)（含键规范与失效矩阵；原审计/评审记录已清理） |
| 错误码 | [exception-handling.md](exception-handling.md)（新增错误码必须先登记） |
| 契约 Schema | [schema/README.md](schema/README.md)（search-columns / search-fields 真源） |
| 开放平台 | [open-platform/README.md](open-platform/README.md)（接入指南）、[open-platform/events.md](open-platform/events.md)（Webhook 事件契约） |
| 前端开发（xadmin-client） | 页面 / E2E / 契约入口见 [xadmin-client/docs/README.md](https://github.com/nineaiyu/xadmin-client/blob/dev/docs/README.md)；页面写法见 [recipes.md](guide/recipes.md) R9–R14 / R22、[handbook-frontend.md](architecture/handbook-frontend.md) |
| **故障排查 FAQ** | [guide/troubleshooting.md](guide/troubleshooting.md)：登录 / 容器 / 权限 / 模块裁剪 / CSP / 时区等高频现象 → 原因与处置（运维故障清册见 [ops/runbook.md](ops/runbook.md)，静默失效坑见 [dev-pitfalls.md](dev-pitfalls.md)） |
| **升级常见问题** | [guide/upgrade-faq.md](guide/upgrade-faq.md)：升级前后最常问 / 易错（判定与流程权威口径见 [ops/upgrade-stock.md](ops/upgrade-stock.md)、[ops/deployment-upgrade.md](ops/deployment-upgrade.md)） |
| **AI 施工手册** | [ai-dev-playbook.md](ai-dev-playbook.md)：AI 编码代理（及人）的通用开工协议——8 类任务（列表页 / 接口权限 / 表单弹层 / 模型迁移 / 新 app / 缺陷修复 / 重构性能 / 依赖升级）各自的必读文档、样例路径、施工步骤、门禁命令与完成判据；与工具无关，任何支持 `.agents/skills/` 的编码代理均可按任务自动加载 |
| **AI 编程技能（通用 skill）** | [../.agents/skills/README.md](../.agents/skills/README.md)：按任务组织的通用技能目录——开发 / 后端 / 前端 / 插件开发 / 启动审查 / 排障 / 部署 / 平台发版 / PyPI / npm / installer 十一类 skill，含触发条件、规则入口、流程、证据与停止条件；规范源随服务端仓库版本化，工作区根 `.agents/skills/` 为 `--sync` 生成的只读镜像 |
| **AI 平台启用与运维** | [guide/ai-platform.md](guide/ai-platform.md)：AI 助手 / 知识库 / MCP 的启用步骤、文档格式与索引重建、MCP 令牌 scope、流式与取消、自检清单与排障表 |

## 三、部署与运维（ops/）

| 文档 | 内容 |
|------|------|
| [ops/deployment.md](ops/deployment.md) | **部署与运维手册（概览）**：本地开发 + 常见问题排查；子页 [deployment-docker.md](ops/deployment-docker.md)（容器 / Celery 队列 / 备份恢复与容量 / 可观测 / 国产化）、[deployment-upgrade.md](ops/deployment-upgrade.md)（升级回滚）、[deployment-csp.md](ops/deployment-csp.md)（安全响应头 CSP）、[config-reference.md](ops/config-reference.md)（配置速查表） |
| [ops/upgrade-stock.md](ops/upgrade-stock.md) | 存量库升级策略：6.0.0 起 4.x / 5.x 存量库统一备份 → 清库重建 + 数据回灌；旧原地升级工具已移除 |
| [ops/upgrade-4x-to-5x.md](ops/upgrade-4x-to-5x.md) | **升级历史说明（历史页）**：5.0 / 4.x 旧版升级口径已归档；6.0.0 不兼容旧表名 / 旧数据，统一见 `ops/upgrade-stock.md` |
| [ops/upgrade-5.0.md](ops/upgrade-5.0.md) | **4.x → 5.0 升级指南（历史页）**：迁移链合并说明 / 账本认领（已退居兼容 no-op）/ 三步升级（安装器 · compose · 源码）/ 验证与回滚 / FAQ；当前口径以 [upgrade-stock.md](ops/upgrade-stock.md) 为准 |
| [ops/runbook.md](ops/runbook.md) | 故障处置（常见故障 → 处置步骤） |
| [ops/captcha-risk-runbook.md](ops/captcha-risk-runbook.md) | **验证码风险分级运行手册**：`off/shadow/enforce` 切换顺序与硬前置、观测指标与告警、误拦/票据失效/音频/PoW/Redis/Celery 故障处置、回退与升级注意 |
| [ops/scale-out.md](ops/scale-out.md) | 横向扩展 runbook（单机多副本：迁移一次性 / beat 单例 / nginx 多后端轮询 + 验证与回退） |
| [ops/blue-green.md](ops/blue-green.md) | 零停机发布 runbook（叠加滚动：迁移兼容性 / 加新摘旧 / 回滚与边界） |
| [ops/pitr.md](ops/pitr.md) | WAL 归档与时间点恢复（PITR） |
| [ops/log-archive.md](ops/log-archive.md) | 审计日志冷归档（归档水位驱动清理 / 离线恢复查询 / 校验与演练） |
| [ops/storage.md](ops/storage.md) | 文件存储后端：声明式可插拔（local / S3）+ 搬迁校验命令 + health 探针 + 排障 |
| [ops/kernel-release.md](ops/kernel-release.md) | 内核分发包（xadmin-common）发布渠道与版本策略：私有源接入 / 发版流程 / 宿主升级与回滚 |
| [ops/official-package-release.md](ops/official-package-release.md) | 官方 app 包独立发布与运维：双版本事实源 / wheel dry-run 与上传 / 专属 tag / 前端 bundle 构建裁剪 / 升级与回滚 / 许可 |
| [ops/release-channels.md](ops/release-channels.md) | **全部对外发布通道的唯一明细矩阵**：平台镜像 / installer / docs / PyPI / npm / 基础镜像的版本源、tag、触发、顺序、凭据入口与新增通道强制清单 |
| [ops/self-hosted-registry.md](ops/self-hosted-registry.md) | **自建 PyPI / npm 仓库方案与建设指南（Phase 0 决策已记录，2026-12-21 批次）**：目标与非目标 / 13 个 PyPI 分发与 2 个 npm 包及 D-3 命名映射 / devpi·Verdaccio·Nexus 选型 / 凭据名称与 CI 发布改造清单（自建索引 + 发布后干净环境核验）/ 安全治理 / 部署运维 / 分阶段实施与验收 / 开放决策与 Phase 0 默认值 |
| [ops/workspace-health.md](ops/workspace-health.md) | 工作区级跨仓一致性健康报告：五个同源面（CSP / 权限种子 / 契约 schema / 词条 / 版本矩阵）+ 门禁聚合的只读校验、退出码与周报 CI |
| [ops/observability.md](ops/observability.md) | 可观测性与 SLO（指标 / 告警分级 / 追踪评估；历史演练记录已清理） |
| [ops/monitoring-stack.md](ops/monitoring-stack.md) | 监控参考栈（Prometheus + Grafana + blackbox + 告警桥接 + systemd 单元） |
| [ops/release-checklist.md](ops/release-checklist.md) | 发布窗口 checklist（基线门禁 + 执行记录） |
| [ops/performance-baseline.md](ops/performance-baseline.md) | 性能基线测定流程（silk + k6） |
| [ops/dev-stack-network.md](ops/dev-stack-network.md) | **开发 / 测试栈网络纪律**：端口与服务的暴露面清单（仅内网可达的依据）、自检命令与单机收紧建议（真实密钥 + DEBUG 栈不设公网防线） |

## 四、维护与决策（长期演进）

| 文档 | 内容 |
|------|------|
| [adr/README.md](adr/README.md) | **架构决策记录索引（107 篇；ADR-050~055 为废弃草案号，不回收）**——"当时为什么这样选"；新增决策按编号顺延并登记（篇数由 `check_doc_facts.py` 按 `docs/adr/ADR-*.md` 计数守护） |
| [plans/README.md](plans/README.md) | 规划与治理：活跃台账（**工作区级**开发任务总清单 / 长期任务方案 / 触发制任务清单 / 保留任务决策 / 5.0.1 发布清单 + 四域与种子映射 / 验证码实施细则 / 候选提案）；**已完成的一次性方案与审查快照已于 2026-10-27 / 2026-10-30 分批清理**（去向见 [plans/README.md](plans/README.md) 末尾） |
| [ci-gates.md](ci-gates.md) | **CI 门禁统一清单**：全部流水线门禁与守护测试的登记处（守护语义 / 所在 workflow / 本地复跑；新增门禁必须登记） |
| [metrics.md](metrics.md) | 基线指标看板（测试 / 体积 / 性能 KPI 基线概览）；历史履历已清理 |
| [asvs-mapping.md](asvs-mapping.md) | **OWASP ASVS L1/L2 对照表**：安全现状映射 + 差距项归属（自动化可下沉 / 接受项 / 触发条件），用于回答客户安全问卷 |
| [audit/2026-11-03-backend.md](audit/2026-11-03-backend.md) | **后端功能与数据链路审查报告（2026-11-03）**：只读逐文件审查 + 全量测试/门禁验证；问题清单（3 中 / 6 低）、肯定项与未覆盖面；工作区级三域合并总审查（前端 / 后端 / 安全统一口径、去重与修复优先级）另见工作区根 `docs/audit/2026-11-03-full-review.md` |
| [audit/2026-11-03-backend-security-fixes.md](audit/2026-11-03-backend-security-fixes.md) | **审查修复报告（2026-11-03）**：后端 BE-M1~M3 / BE-L1~L6 与服务端安全项 SEC-M2 / SEC-L1~L3 的逐项修复方式、守护测试与部署确认清单 |
| [audit/2026-11-06-code-review-verification.md](audit/2026-11-06-code-review-verification.md) | **双仓审查核实与修复报告（2026-11-06）**：对 2026-11-05/06 两篇全栈+前端只读审查（15 P2 + 154 OPT）逐条回码核实——13 P2 已修（AI 审计收口 / 落库脱敏 / 缓存串扰 / dispatch 日志 / 字节上限 / 孤儿块 / 流式泄漏 / 引用保护 fail-closed / 跨部门枚举 / tooltip 注入 / **改密口令 v4 挑战协议**：服务端随机挑战替代 username 弱密钥，存量客户端兼容解密、防降级不回退）、1 P2 不属实（MCP 域口径自洽）、跨域选人按组织管理/功能选人双口径显式登记；6 条高价值 OPT 修复、其余按 i18n 专项 / 防御纵深 / 产品口径归并说明；全量测试与门禁验证证据 |
| [audit/2026-11-03-backend-security-gap-closure.md](audit/2026-11-03-backend-security-gap-closure.md) | **查漏补缺与根因治理报告（2026-11-03）**：全部后端/安全条目（含观察项）逐条回码复核；补做项（操作日志告警出口、doctor 的 Redis AOF 与 beat 存活自检、认证 Cookie 单一读取入口）；三项机制化（`check_task_acks` 门禁 / Cookie 入口守护 / 敏感键注册表全量守护）与自测证据；9241 vs 8013 用例数差异定谳（pytest nodeids 缓存累计口径）；全量验证记录与待人工项 |

## 五、目录结构与维护约定

```
docs/
├── README.md             本索引（二开必读 → 按需 → 运维 → 维护）
├── guide/                快速上手（30 分钟教程 + 扩展处方集）
├── architecture/         架构与组件（现状文档：组件手册 component-handbook + handbook-backend / handbook-frontend / 协议 / 权限 / 模块化…）
├── adr/                  架构决策记录（历史决策，含索引 README）
├── ops/                  部署与运维（deployment 概览 + deployment-docker / deployment-upgrade / deployment-csp / config-reference / observability / runbook / 演练记录（历史记录已清理））
├── plans/                规划与治理（活跃 39 篇：工作区级台账 + 长期任务 / 触发制清单 / 四域与种子映射 / 验证码实施细则 / 交接单 / 发布清单；历史一次性方案已清理，去向见 plans/README.md）
├── open-platform/        开放平台接入（指南 + 事件契约）
├── schema/               前后端契约 JSON Schema
├── imgs/                 文档配图
├── dev-pitfalls.md       新手陷阱清单
├── ai-dev-playbook.md    AI 施工手册（任务类型 → 步骤 / 样例 / 门禁 / 完成判据）
├── 框架开发遵循准则.md     开发统一约定与检查清单
├── exception-handling.md 错误码规范
├── ci-gates.md           CI 门禁统一清单（新增门禁必须登记）
├── metrics.md            基线指标看板（历史履历已清理）
└── （回收站）已完成的一次性方案/台账移入工作区根 `_delete/`（不在本目录）
```

**维护约定**：

1. 新增文档必须登记本索引（CI 守护 `scripts/check_doc_index.py`）；
2. 文档中的"当前事实"（版本 / 端口 / 覆盖率等）由 `scripts/check_doc_facts.py` 守护，
   跨仓事实覆盖 xadmin-docs 与 xadmin-client 文档；
3. 教程中的命令 / 参数 / demo 路径由 `scripts/check_tutorial_mirror.py` 守护；
   组件手册与活跃开发文档的引用路径由 `scripts/check_doc_paths.py` 守护；
   对外站点导航由 `scripts/check_docs_site_nav.py` 守护；
   站点内链接（**含锚点级死链**，构建产物核对）与跨仓路径引用由
   `scripts/check_docs_site_links.py` 守护（`docs:build` 只拦页级死链）；
4. **已完成且不再被引用的一次性方案 / 台账**移入工作区回收站 `_delete/`（[plans/README.md](plans/README.md) 登记去向），
   活跃区只保留"在维护"或"仍被代码/文档引用"的文档；ADR 状态变更同步更新 [adr/README.md](adr/README.md)；
5. API 文档随版本固化：每次 release 附带静态 `openapi.json`，部署环境可访问 `/api-docs/` 交互查阅。
