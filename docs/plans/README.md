# 项目规划与治理（plans/）

本目录承载跨窗口的规划与治理文档。**活跃区只保留「在维护」或「仍被代码 / 活跃文档引用」的文档**；
已完成且不再被引用的一次性方案、审查快照与执行记录统一移入工作区回收站 `_delete/`，去向登记于本页末尾。

> 2026-10-27 清理：43 份已完成方案/审查快照 + 工作区根 4 份一次性报告移入
> `_delete/2026-10-27-plans-cleanup/`（可恢复）；仍被代码 / ADR / 活跃文档引用的设计文档已恢复到本目录。
> 新增文档必须登记本页（CI 守护 `scripts/check_doc_index.py`）。

## 现存文档（活跃）

| 文档 | 说明 |
|------|------|
| [DEV-TASKS.md](DEV-TASKS.md) | **工作区开发任务总清单（工作区级唯一待办入口）**：近期待办 / 月度窗口排期 / 触发制任务 / 时间窗 / 贯穿专项与滚动债 / 候选池 / 历史审查遗留 / 权威文档地图 |
| [代码审查整改交接-2026.10.md](代码审查整改交接-2026.10.md) | **2026-10-30 全栈审查整改交接单**：事实基线 / 已完成面 / 验证证据 / 剩余任务（E2E、F8/F13、台账复核）/ 续跑步骤与关键文件 |
| [下阶段长期计划-2026.10.md](下阶段长期计划-2026.10.md) | **2026.10 起的窗口排期与贯穿专项**：月度窗口主项（TG-1 索引物化 / 存量库升级通道 / HNSW 定型 / mypy 严格度 / 二开实战验证 / 季度演练）、稳健性专项、优化与依赖方向；与触发制清单分工：本计划排窗口，触发项命中即插队 |
| [触发制任务清单-长期.md](触发制任务清单-长期.md) | **触发制 / 重开条件 / 时间窗的唯一索引（跨窗口维护）**：开发任务类触发项、红线重开条件、供应链与安全登记、时间窗、滚动债对照；ADR 触发制状态校验的登记处 |
| [长期任务方案-2026.10.md](长期任务方案-2026.10.md) | **长期任务方案**：已完成功能模块盘点 + 待解决问题与技术债务 + 三阶层任务（近期 / 中期 / 长期）+ 依赖链 + 优先级总表；执行仍以 `DEV-TASKS.md` 为入口，触发条件以触发制清单为权威源 |
| [保留任务决策-2026.10.md](保留任务决策-2026.10.md) | **保留项逐项决策**：system 物理拆 app / 前端运行时远程组件 / 动态表单角色白名单 / defineListPage 剩余页面 / R3 逐页授权 / 四个示例 / 目标 Linux 安装升级——结论、根源判断、触发条件与验证清单 |
| [架构插件化评估与演进路线-2026.12.md](架构插件化评估与演进路线-2026.12.md) | **插件化/模块化目标架构定稿与迁移路线**：统一 Package/Module/Manifest/Contract/Capability/SDK 目标蓝图（内核 + 官方包 + 第三方扩展、前端 Shell + bundled/runtime 模块、Distro 分发、统一 CLI/门禁/安全模型）、第三方开发者体验与插件适配完整方案（CLI 旅程 / 双端 SDK / SPI 适配矩阵 / 存量 app 与 v1 插件迁移 / 兼容性契约 / 发布信任 / 量化 DX 验收），现状耦合盘点与 Phase 0~4 兼容迁移路线 |
| [插件化Phase1-技术设计-2026.12.md](插件化Phase1-技术设计-2026.12.md) | **Phase 1 首批技术设计**：统一清单 `xadmin.json` + legacy 适配 + 只读包/模块注册表 + `xadmin` CLI 基础 + 前端扩展贡献运行时与边界门禁；范围/非范围、分层、测试、风险与 T0~T4 子任务拆解 |
| [插件化Phase1-接口协议-2026.12.md](插件化Phase1-接口协议-2026.12.md) | **Phase 1 首批接口协议**：`xadmin package list/show/validate/adopt` CLI 契约/退出码/问题码、Python SDK 签名、legacy 映射规则、前端 `defineExtension` 与扩展边界协议 |
| [插件化Phase1-数据结构-2026.12.md](插件化Phase1-数据结构-2026.12.md) | **Phase 1 首批数据结构**：`xadmin.json` schemaVersion 2 字段表与示例、Python dataclass 模型、注册表/Problem/DTO、前端扩展贡献类型与演进规则 |
| [插件化Phase2-技术设计-2026.12.md](插件化Phase2-技术设计-2026.12.md) | **Phase 2 技术设计**：官方包清单与 manifest 驱动装配、模块注册表清单化、integrations SPI 契约收口、前端模块清单/构建期裁剪/i18n 命名空间与 T25~T29 子任务 |
| [插件化Phase2-接口协议-2026.12.md](插件化Phase2-接口协议-2026.12.md) | **Phase 2 接口协议**：`xadmin.json` v2 扩展字段、官方 17 包装配表、SPI 契约符号、前端模块清单 schema、构建裁剪环境变量与 `check:module-manifest` 门禁 |
| [插件化Phase2-数据结构-2026.12.md](插件化Phase2-数据结构-2026.12.md) | **Phase 2 数据结构**：清单模型扩展字段、官方清单示例与模块归属表、前端 `src/modules/manifest.json` DTO、模块 i18n 命名空间与契约提供方模块 |
| [插件化Phase3-技术设计-2026.12.md](插件化Phase3-技术设计-2026.12.md) | **Phase 3 首批技术设计**：跨 app 契约面清零、`.xadminpkg` 归档、`xadmin.lock` 与 `xadmin distro`、前端 runtime 扩展加载器、模块裁剪 dev 热失效与 T30~T34 拆解 |
| [插件化Phase3-接口协议-2026.12.md](插件化Phase3-接口协议-2026.12.md) | **Phase 3 首批接口协议**：契约面规则、`xadmin package build/verify`、`xadmin distro plan/build/verify` 与问题码、`xadmin.extension.json` 与 `@/sdk/plugin` runtime API、ADR-104~108 清单 |
| [插件化Phase3-数据结构-2026.12.md](插件化Phase3-数据结构-2026.12.md) | **Phase 3 首批数据结构**：`.xadminpkg` 归档布局、`xadmin.lock` 字段表与指纹算法、前端 runtime 扩展 DTO、契约再导出约定 |
| [插件化Phase3-第二批-技术设计-2026.12.md](插件化Phase3-第二批-技术设计-2026.12.md) | **Phase 3 第二批技术设计**：runtime 扩展同源资产托管、宿主词条接入与示例扩展、包生命周期 `upgrade`/`remove` 安全路径与契约 |
| [插件化Phase3-第二批-接口协议-2026.12.md](插件化Phase3-第二批-接口协议-2026.12.md) | **Phase 3 第二批接口协议**：索引双布局、资产路由方法/头/允许路径/404-405 语义、runtime 词条注册 API、`package upgrade/remove` CLI 与问题码 407/409 |
| [插件化Phase3-第二批-数据结构-2026.12.md](插件化Phase3-第二批-数据结构-2026.12.md) | **Phase 3 第二批数据结构**：runtime 扩展目录、upgrade/remove DTO 与词条注册状态 |
| [插件化Phase3-第三批-技术设计-2026.12.md](插件化Phase3-第三批-技术设计-2026.12.md) | **Phase 3 第三批（收尾）技术设计**：`package purge/restore` 备份/审计与回滚、runtime 扩展 Ed25519 签名信任策略、签名示例与条件 E2E |
| [插件化Phase3-第三批-接口协议-2026.12.md](插件化Phase3-第三批-接口协议-2026.12.md) | **Phase 3 第三批接口协议**：`purge/restore` CLI/JSON/问题码 407~409、`signature` 字段与签名输入、可信公钥目录与 signed-only 策略 |
| [官方app独立workspace包迁出方案-2026.12.md](官方app独立workspace包迁出方案-2026.12.md) | **官方 app 独立 workspace 包迁出方案**：devtools/demo 试点布局、uv workspace/editable/依赖导出、Docker/entrypoint PYTHONPATH、清单与门禁路径适配、验收与后续波次 |
| [官方app迁出波次与Phase4清理-2026.12.md](官方app迁出波次与Phase4清理-2026.12.md) | **官方域迁出波次、镜像/安装器联动与 Phase 4 清理计划**：message→`xadmin-chat`、dataset、ai、approval、mfa+captcha→`xadmin-auth-extras` 迁出，open-platform 评估结论，开发镜像重建与安装器 profile/离线包联动，Phase 4 旧机制移除与残留门禁、T46~T50 拆解 |
| [open-platform官方包抽取设计-2026.12.md](open-platform官方包抽取设计-2026.12.md) | **`xadmin-open-platform` 抽取技术设计（T54）**：开放平台（API 应用/OAuth 授权码/PAT 签发）与 Webhook 现状文件/符号清单与测试 patch 面，无模型 app `open_platform` 目标包布局与 `xadmin.json`、契约/SPI 导出与依赖方向、种子（Menu/meta/fieldpermission/grants）与模块归属迁出方案（含归属前缀匹配前置缺口）、模型/迁移冻结边界与 `oauth_server` 拆分评估、分阶段步骤/验收/回滚与风险应对；**阶段 0~3 已交付**（执行状态见文末 §10） |
| [原地升级立项与方案-2026.10.md](原地升级立项与方案-2026.10.md) | **存量 4.x 库「真·原地升级」方案（决策见 [ADR-094](../adr/ADR-094-inplace-upgrade-for-legacy-libraries.md)）**：结构对齐器路线、历史链兼容包、回灌降级逃生舱的对比与选型 + 执行计划与 fail-closed 口径；安装器与升级文档的权威引用 |
| [验证码企业级增强实施细则-2026.10.md](验证码企业级增强实施细则-2026.10.md) | **验证码企业级增强完整实施细则（最新）**：票据层（签名 / 动作绑定 / 一次性 nonce / 分档 TTL / 双密钥轮换 / verify 加签）、信号层、决策层、挑战层、处置层、观测层与两横切；目标与差距判定见 [auth-flows](../architecture/auth-flows.md) 与 [运行手册](../ops/captcha-risk-runbook.md) |
| [system四域切分映射-2026.10.md](system四域切分映射-2026.10.md) | **system app 四域切分最终映射（Phase C）**：identity / file / audit / task 四域独立成 app 的模型/视图/序列化器/路由/任务/通知/信号逐文件映射与契约面重组（原 utils / services 阶段映射已清理） |
| [应用级种子拆分执行计划-2026.10.md](应用级种子拆分执行计划-2026.10.md) | **种子拆分执行计划（已交付）**：`system/services/seeding/` 框架、11 个 app 的迁移顺序、导入导出对称、门禁与止损点 |
| [ASGI同步段容量立项-2026.10.md](ASGI同步段容量立项-2026.10.md) | **ASGI 同步段容量立项**：容量基线、worker 数杠杆与验收口径（批 A1/A2 已执行，基线入 `e2e/perf-baseline.json`）；`docs/ops/deployment-docker.md` 容量核算的引用源 |
| [全真容器化测试迁移方案-2026.10.md](全真容器化测试迁移方案-2026.10.md) | **测试体系真环境化**：真实 PG + Redis 全面替换 sqlite、四阶段迁移与守护；`compose.test.yml` 的体系引用源 |
| [容器化PG-nightly测试档立项-2026.10.md](容器化PG-nightly测试档立项-2026.10.md) | **nightly PG 方言兜底档**：首轮 8 类差异处置与全真容器化升级；连接池 / 测试库实现的背景引用 |
| [菜单权限与字段同步补全方案-2026.09.md](菜单权限与字段同步补全方案-2026.09.md) | **权限点覆盖缺口调研与整改方案**：菜单 / 字段权限同步的缺口口径与补全方法；`sync_menu_permissions` 实现与 ADR-043 的引用源 |
| [数据权限与字段权限重构方案-2026.09.md](数据权限与字段权限重构方案-2026.09.md) | **数据权限重构设计**：旧权限行为对照与升级口径；现状以 [permission.md](../architecture/permission.md) 为准，检索评测语料仍引用本篇 |
| [前端新功能对标与候选提案-2026.10.md](前端新功能对标与候选提案-2026.10.md) | **前端候选池前置输入**：对标三框架的差距判定与 A~E 五维度候选 + 优先级与转入路径 + 明确不立项清单 |
| [新功能方向提案-2026.10.md](新功能方向提案-2026.10.md) | **新功能候选池前置输入**：P1~P8 八个候选方向（仪表盘下钻 / AI 摘要 / 全局搜索 / 生成器合流 / MCP 治理等），各项启动前仍需产品优先级确认、独立立项 |
| [RELEASE-5.0.1.md](RELEASE-5.0.1.md) | **5.0.1 发版台账**：上线实测暴露问题的修复清单 / 验证证据 / 正确的 tag 顺序 / 发布后验证 |
| [RELEASE-5.0.2.md](RELEASE-5.0.2.md) | **5.0.2 发布清单（功能批次 + HTTP 登录热修台账）**：公告 Markdown / 字段权限种子命令 / 存量 4.x 回灌 / 种子分层改动清单；**发布后 24h 内发现的「HTTP 内网部署登录失败」根因（认证 Cookie 恒带 `secure:true` 被浏览器静默丢弃）与热修**（改按 `isSecureContext` 自动判定）+ 本地容器 A/B 验证证据 / tag 重打与镜像补跑口径 |
| [RELEASE-5.1.0.md](RELEASE-5.1.0.md) | **5.1.0 发布清单（依赖升级 + E2E/认证链路修复）**：Secure Cookie 改「仅 https 下发」、E2E matrix 分片与会话复用、验证码/进度条/分栏交互加固；**两处发布链路热修**（server 扫描配置补验证码票据密钥、docs 镜像 POSIX 版本归一化）与 tag 重打记录；目标机 5.1.0 干净安装与 5.0.2 → 5.1.0 升级实测证据 |
| [RELEASE-5.1.1.md](RELEASE-5.1.1.md) | **5.1.1 发布清单（补丁版本，2026-12-12 已发布）**：菜单按域三级分组与角色授权种子修复、大屏快照封面 / 页面截图导出、同源 iframe 嵌页兼容、Vue 3.5.47 与 E2E 稳定性；无迁移，升级依赖 `post_upgrade` 复灌种子；含两处 CI 检出分支热修与发布后验证证据 |
| [RELEASE-6.0.0.md](RELEASE-6.0.0.md) | **6.0.0 发布清单（准备态，未动 main/tag）**：6.0.0 大版本改动清单（插件体系 / 官方包级摘除与独立版本化 / 权限内核 / 自建仓库发布链路）、破坏性变更与升级注意、验证状态回填、发布步骤（待授权）与已知边界 |
| [插件市场方案-2026.12.md](插件市场方案-2026.12.md) | **插件市场技术方案（2026-12，实施中）**：交付形态定为独立官方包 `xadmin-market`（app `plugin_market`、`assembly: optional`、包内模块 `plugin_market`），官方内置包只读展示 + 多源目录（官方静态索引 / 自定义索引 / GitHub Releases / 本机上传）+ 在线安装升级 + 更新检测 + 评价审核；索引协议 schema、数据模型、`/api/xadmin/plugin-market/*` 接口与权限点、devtools 契约缝、官方包注册清单、信任链与 SSRF/供应链防护、前端独立菜单页、分期验收与待确认项；自建 PyPI/npm 不做 xadmin 管理面；与 ADR-045/107 的关系与 ADR-112 前置 |

## 已清理文档与去向（滚动登记）

| 已删除 / 归档 | 去向与理由 |
|---------------|-----------|
| **2026-12-21 DEV-TASKS 快照滚动归档** | `DEV-TASKS.md` §〇 中 2026-12-20 四条批次记录移入工作区 `_delete/2026-12-21-dev-tasks-archive/`（可恢复；全文另在 git 历史前一版本）：为 12-21 收口批次记录腾出 40 KB 预算 |
| **2026-12-20 DEV-TASKS 快照滚动归档** | `DEV-TASKS.md` §〇 中 2026-12-13 ~ 2026-12-16 批次记录移入工作区 `_delete/2026-12-20-dev-tasks-archive/`（可恢复；全文另在 git 历史前一版本）：为 12-20 官方包级摘除批次记录腾出 40 KB 预算 |
| **2026-12-19 插件 / 模块审查整改收口** | `code-review-plugin-module-2026-12-19.md` 移入工作区 `_delete/2026-12-19-code-review-cleanup/`（可恢复）：93 条发现（P1×5 / P2×27 / P3×58 / OPT×3）与 8 条文档漂移已整改 / 收敛，结论入 `DEV-TASKS.md` §〇 / §七 与 `plugin-quickstart.md` §六 问题码速查；2026-12-06 ~ 12-10 快照滚动归档至 `_delete/2026-12-19-dev-tasks-archive/` |
| **2026-12-19 DEV-TASKS 快照滚动归档** | `DEV-TASKS.md` §〇 中 2026-12-06 ~ 2026-12-10 批次记录移入工作区 `_delete/2026-12-19-dev-tasks-archive/`（可恢复；全文另在 git 历史前一版本）：为 12-19 插件/模块审查整改批次与延后项登记腾出 40 KB 预算 |
| **2026-12-16 DEV-TASKS 快照滚动归档** | `DEV-TASKS.md` 状态快照中 2026-12-05 两条记录移入工作区 `_delete/2026-12-16-dev-tasks-archive/`（可恢复；全文另在 git 历史前一版本 `DEV-TASKS.md`）：为 2026-12-16 插件化收尾批次记录腾出 40 KB 预算 |
| **2026-12-10 审批流引擎增强交接单清理** | `审批流引擎增强交接-2026.12.md` 移入工作区 `_delete/2026-12-10-approval-handover-cleanup/`（可恢复）：P1~P4 已交付入库，执行结论由 DEV-TASKS 批次行与 git 历史承载；其中「审批入口合并」已按产品意见回退，操作审批与流程审批保持两个独立入口 |
| **2026-12-10 DEV-TASKS 快照滚动归档** | `DEV-TASKS.md` 状态快照中 2026-10-23 ~ 2026-10-30 批次执行记录（含同批移除的「〇-历史」说明段）移入工作区 `_delete/2026-12-10-dev-tasks-archive/`（可恢复；全文另在 git 历史 2026-12-10 之前的 `DEV-TASKS.md` 版本）：为 12-08 ~ 12-10 新批次腾出 40 KB 预算 |
| **2026-12-06 DEV-TASKS 快照滚动归档** | `DEV-TASKS.md` 状态快照中 2026-10-25 提案候选五批的执行记录（约 17 KB）移入工作区 `_delete/2026-12-06-dev-tasks-archive/`（可恢复；全文另在 git 历史 `41c23755` 版本的 `DEV-TASKS.md`）：台账回到 40 KB 预算内，`scripts/check_doc_size.py` 的单篇豁免随之移除；交付结论仍由 DEV-TASKS 候选池指针行与两份 2026.10 提案文档承载 |
| 2026-10-30 全栈审查（A 篇）文档清理（5 份） | 移入工作区 `_delete/2026-10-30-code-review-closure/`（可恢复）：主篇 + part2–part5；P0 1 + P1 15 + P2 25 + 候选池 OPT-01~15 已全部整改收口，结论已收敛至 DEV-TASKS 2026-10-30 批次 |
| 2026-10-30 已完成审查文档清理（5 份） | 移入工作区 `_delete/2026-10-30-docs-cleanup/`（可恢复）：根目录 3 份审查提示词 + 2026-10-28 交接单 / 整改批次台账；批次结论已收敛至 DEV-TASKS #14/#15 与 ADR-100 |
| 2026-10-29 第二轮审查快照（A/B 篇） | 审查完成后从工作区清理；结构性决策见 [ADR-099](../adr/ADR-099-http-only-refresh-token.md) / [ADR-100](../adr/ADR-100-review-retained-decisions.md)，整改批次状态见 [DEV-TASKS.md](DEV-TASKS.md) 近期待办 #15 |
| **2026-10-29 双篇审查报告清理（26 份）** | 移入工作区 `_delete/2026-10-29-code-review-2026-10-28/`（可恢复）：A 篇全栈 16 份（主篇 + part2–16）+ B 篇前端 10 份（主篇 + part1–9）；整改结论已收敛至 DEV-TASKS #15 与 ADR-100，历史快照已归档 |
| **2026-10-28 双篇审查快照清理（18 份）** | 移入工作区 `_delete/2026-10-28-code-review-snapshots/`（可恢复）：A 篇 11 篇（`code-review-fullstack-2026-10-27*`）+ B 篇 7 篇（`code-review-frontend-2026-10-27*`）；整改结论已收敛至 DEV-TASKS #14/#15，历史快照已归档 |
| **2026-10-27 一次性方案 / 审查快照清理（43 份）** | 移入工作区 `_delete/2026-10-27-plans-cleanup/docs-plans-archive/`（可恢复）：`code-review-*` 审查快照 22 份、2026.09/2026.10 已交付方案与执行记录、年度计划/回顾、验证码多形态/统一题型/安全硬化方案、全量 pytest 移交等；仍被代码 / ADR / 活跃文档引用的 20 份设计/映射/台账已恢复至本目录 |
| **2026-10-27 履历 / 审计 / 演练 / 旧教程清理（10 份）** | 移入工作区 `_delete/2026-10-27-docs-fourth-pass/`（可恢复）：`metrics-history` / `metrics-perf-history` / `security-review` / `cache-keys-audit` / `architecture/indexes` / `xadmin-client/docs/accessibility-audit` / `observability-drills` / `backup-drill-2027-03` / `data-permission` / `field-permission`；现行口径分别收敛到 `metrics.md` / `asvs-mapping.md` / `architecture/cache.md` / `permission.md` / `e2e/README.md` / `deployment-docker.md` |
| **2026-10-27 同主题旧版本清理（9 份）** | 移入工作区 `_delete/2026-10-27-docs-third-pass/`（可恢复）：旧《长期开发计划》、旧主篇《应用级种子拆分方案》《验证码企业级增强方案》、旧 Phase 映射《system-utils》《system-services》、《RELEASE-5.0.0》与 3 份早期备份演练；各主题只保留最新一份（执行计划 / 实施细则 / 四域映射 / 5.0.1 / 2027-03 演练） |
| **2026-10-27 工作区根一次性报告（4 份）** | 移入 `_delete/2026-10-27-plans-cleanup/workspace-root/`：两份 code review 提示词、一份 2026-10-25 审查报告、一份 4.2.5→5.0.1 升级报告 |
| 聊天室重构计划、半年回顾与下期规划初稿（2026-09-14） | 职能由年度计划/回顾承接；决策以 [ADR-034](../adr/ADR-034-chat-room-rebuild.md) 为准 |
| 半年技术规划、剩余任务排期、参考项目借鉴实施计划（2026-09-12） | 全部销项；KPI 履历经 [metrics.md](../metrics.md) 留存；借鉴边界见 [ADR-015](../adr/ADR-015-reference-project-adoption.md) |
| 代码优化计划清单、二开友好专项（2026-09-12） | 批次完成；候选池并入本页；成果见 [architecture/framework-cookbook.md](../architecture/framework-cookbook.md) |
| xadmin-docs 权限三篇 + imgs（2026-09-20，跨仓） | 与 server 权威文档重复/陈旧；合并重写为站点《权限体系（速览）》；删除件移入工作区 `_delete/` |
| 预生成未来年度文档 18 份（2026-10-03） | 内容为虚构排期，违反按需插槽制，直接删除；仍有效的触发条件已收敛进 [触发制任务清单-长期.md](触发制任务清单-长期.md) |
| 已完结战役台账 7 份（2026-10-03） | 已交付，移入工作区 `_delete/` 留存 |
| 设计体系对标任务书（2026-10-14） | 六维度系统梳理与迁移方案已全部交付；移入工作区 `_delete/workspace-working-docs-20261014/`（可恢复） |
| 工作区台账入库与历史节拆分（2026-10-14） | 工作区根的 `DEV-TASKS.md` / `长期开发计划-2026Q4起.md` / `RELEASE-5.0.0.md` 迁入本目录；历史节拆出后随 2026-10-27 清理移入 `_delete/` |

## 仍开放的候选池（滚动登记，启动前需产品优先级确认）

| 项 | 说明 / 前置条件 |
|----|-----------------|
| 适老/可读性轻方案 | 用户级字号设置或浏览器缩放引导（不动全局样式）；全局主题方案已于 2026-09-08 否决 |
| print.ts 前端打印 | 零依赖，待有打印需求时引入 |
| 二开脚手架 | 已评估不立项；复评条件：教程章节再增 / 出现多人协作诉求。注意 G7 代码生成器属「一次性代码生成」而非运行期脚手架，不改变本项结论 |

**挂起项**：Q3 Renovate main 补跑验收——`renovate.yml` 原先仅在 dev，非默认分支 dispatch 返回 404、cron 不生效；**2026-10-23 复核：main 已合并 dev，恢复条件已满足**，随下一补丁发布窗口执行 `gh workflow run renovate.yml -R nineaiyu/xadmin-server` 与 client 同名 workflow 补跑验收。**2026-12-14 复核：dev → main 已对齐（server `f82b0838` / client `8ec0513fe`），但本机 `gh` 未登录，补跑仍待 gh 登录后执行。**

## 工作纪律红线（长期有效）

1. 新功能 100% 携带测试（单测或 E2E），CI 阻断；
2. 改动后端后跑 `pnpm test:e2e:fresh`（防旧进程假失败）；webkit 偶发 flaky 隔离重跑确认；
3. 业务功能先评审记录后动手（ADR 机制）；
4. 升级走独立分支 + 全量门禁；Django 6.2 严格按触发条件重开；
5. 任务原子拆分、conventional commits（中文 subject）；**只有用户明确说提交才 commit**；
6. 候选池启动前需产品优先级确认，窗口内不并行多项业务功能（单人维护）；
7. 先复核再动手：新任务先与既有计划/候选池对账，再全仓 grep 复核；
8. 契约改动先行：涉及元数据先改 server schema 再生成前端类型；
9. 教程 ↔ 代码镜像：xadmin-docs example 教程与 demo app 是镜像关系，改 demo 能力时同步教程或标记文档影响面；
10. 跨仓依赖的测试必须带单仓检出守卫：断言依赖兄弟仓（`../xadmin-client` / `../xadmin-web`）文件树的用例，
    必须先判目录存在、缺失即 `pytest.skip`——CI 只检出单仓（CSP 三处同源守护、`module remove` 前端扫描各踩过一次）；
    生产代码一侧同口径降级（缺目录返回空清单、不抛错）。

技术观察项：TS 7.1（vue-tsc 兼容后试点）、vite/rolldown 生态、Django 6.2（严格按触发条件复核）——随依赖窗口滚动检查。

## 提交注意

本目录文档历史上有「个人规划不进 GitHub」的约定，迁入仓库后如需继续保持私有，
可将 `docs/plans/` 加入 `.gitignore` 再提交。
