# xadmin 开发任务总清单（2026-10 起）

> 生成：2026-10-09。由工作区既有开发文档收敛重写——`NEXT-DEV-PLAN.md`（执行记录一~二十二）、
> `CODE-REVIEW-TASKS/`（13 份任务台账 + 对账总表）、两份代码审查报告、`PHASE-C-HANDOFF.md`。
> **上述文档的结论已全部收敛进本清单与仓库内两份台账**（见下方权威源）；原始归档件已随
> 2026-10-14 工作区文档整理清理，追溯历史细节以仓库内台账 / ADR / git 提交为准。
>
> **命名沿革（2026-12-18）**：台账 2026-12-16 条目中的 `@xadmin/sdk` 是当时旧名，当前实际发布名为 `@xadmin-io/sdk`；历史条目保留原文，不视为当前依赖名。
>
> 本清单是**工作区级唯一待办入口**（2026-10-14 由工作区根迁入本目录，纳入版本保存）；
> 同目录两份长期台账是触发制 / 时间窗的权威源，本文摘其要点，两处不一致时以它们为准再回写本文：
>
> - `触发制任务清单-长期.md` —— 触发条件 / 红线重开 / 供应链 / 时间窗 / 滚动债；
> - `下阶段长期计划-2026.10.md` —— 月度窗口排期 / 贯穿专项 / 候选池。
>
> **纪律**（沿用项目规约）：触发条件未命中不立项、不占窗口、不做预备工作；每项独立立项、
> 独立 commit；结构 / 接口变更先 ADR；新功能 100% 带测试；改动后端后跑 `pnpm test:e2e:fresh`；
> 只有用户明确说提交才 commit；改动完成后保留工作区待人工检查（桌面级检查项 = 门禁全绿 + 编号纪律自查）。

---

## 〇、状态快照（2026-12-05 起；2026-10-30 及更早批次已滚动归档）

> 2026-10-23 及更早的批次执行记录（审查整改 / 依赖补丁 / 字段类型渲染 / 角色授权审计 /
> 登录链路重构 / 种子分层 / 5.0 发布窗口等）已于 2026-10-27 清理，
> 移入工作区 `_delete/2026-10-27-plans-cleanup/`（可恢复，去向见 `plans/README.md`）；
> 2026-10-25 提案候选五批的执行记录已于 2026-12-06 滚动归档（移入工作区
> `_delete/2026-12-06-dev-tasks-archive/`，可恢复）——台账回到 40 KB 预算内，
> `check_doc_size.py` 的单篇豁免随之移除；2026-10-23 ~ 2026-10-30 批次记录已于
> 2026-12-10 滚动归档（移入工作区 `_delete/2026-12-10-dev-tasks-archive/`，可恢复），
> 为 12-08 ~ 12-10 新批次腾出预算；2026-12-07 前端超长函数拆分批次记录已于 2026-12-14
> 滚动归档（移入工作区 `_delete/2026-12-14-dev-tasks-archive/`，可恢复）；2026-12-05 两条快照记录
> 已于 2026-12-16 滚动归档（移入工作区 `_delete/2026-12-16-dev-tasks-archive/`，可恢复）。
> 2026-12-06 ~ 2026-12-10 批次记录已于 2026-12-19 滚动归档（移入工作区
> `_delete/2026-12-19-dev-tasks-archive/`，可恢复），为 12-19 插件/模块审查整改批次腾出预算；
> 2026-12-13 ~ 2026-12-16 批次记录已于 2026-12-20 滚动归档（移入工作区
> `_delete/2026-12-20-dev-tasks-archive/`，可恢复），为官方包级摘除批次记录腾出预算。
> 2026-12-20 续：2026-12-17 与 2026-12-19 两条批次记录移入 `_delete/2026-12-20-dev-tasks-archive/`
> （可恢复），为边界任务收口批次记录腾出预算。
> 2026-12-21 续：2026-12-20 四条批次记录（边界任务收口 / 官方包级摘除 / 审查延后边界项第二轮与第三轮收口）移入
> `_delete/2026-12-21-dev-tasks-archive/`（可恢复），为 12-21 收口批次记录腾出预算。
>
> 2026-12-07 起各批共用验证口径（vitest / typecheck / lint / `check:*` / 行数门禁 / 构建与首屏体积预算，
> E2E 双浏览器 + `smoke`）；各批验证行只记差异。

- **2026-12-21 6.0.0 插件体系收口与官方包独立分发（server/client/installer/docs，已合并推送 dev）**：`8096b40d`（官方包独立版本化分发 ADR-111 / `oauth_server` 25 模块 / `PACKAGE_PROFILE` 包级 profile / `strip_disabled_packages.py` 镜像与 Distro 硬剥离 / 摘包态 E2E 与生产镜像验证脚本）、`4614d7c5`（移除 capability 兼容层、通知渠道 / AI 动作 / 审批渲染器统一标准扩展点、SDK 代次 2 与 24 份清单同步、`HostState` / `RuntimeHostContract` / `LifecycleState` 显式契约、PM-40 命名清理、自建 PyPI/npm 仓库方案稿）及前端 `1c7adc950` / 安装器 `667ebf0` / docs `fe3d053` 等同批提交。验证：后端全量 pytest 12815 passed / 29 skipped、mypy 1407、ruff / 静态与文档门禁；前端 791 文件 5586 用例 + trim E2E 5 passed。
- **2026-12-21 收口批次（server/client/installer，已合并推送 dev）**：① T54 open-platform 阶段 3 余项——`apply_grant_fields` / `apply_grant_row_scope` / `publish_api_quota_warning` 三个内核契约提供方切到 `open_platform.contracts`（实现仍留身份域经 `identity.contracts` 惰性同源，摘包回落 `identity.services`，对象 `is` 恒等），两份 `xadmin.json` provides 与契约/摘包测试、文档同步；② 自建 PyPI/npm 仓库落地——`docs/ops/self-hosted-registry.md` Phase 0 十项决策记录；PyPI `verify-publish` 干净 venv 核验（`scripts/verify_pypi_publish.py`、`release_pypi_package.py` / `release_kernel.py` verify-publish、Basic Auth/check-url 兼容、三个 publish workflow 发布后核验步骤）；npm `XADMIN_NPM_REGISTRY_URL` / `XADMIN_NPM_PUBLISH_TOKEN` 可配置、`--allow-private-registry` 与 provenance 策略（npmjs 必开、自建源显式关闭并记录）+ `verify-published-package.mjs`；`ops/registry/` devpi + Verdaccio + Caddy 参考部署（初始化 / 备份恢复 / 清理 / README），test 机实机上传 `xadmin-common` 0.3.0 与 `@xadmin-io/sdk` 1.0.1 并干净环境安装、匿名写 401 / 非白名单来源 403、备份恢复演练通过并清理；③ 6.0.0 验收：后端全量 pytest 12843 passed / 29 skipped（收集 12872，exit 0）/ mypy 1407 文件 / ruff 2711 文件 / 全部静态门禁，前端 typecheck / lint / 792 文件 5599 用例 + trim 构建通过，双浏览器全量 E2E `test:e2e:parallel` 918 passed / 76 skipped / 1 failed（仅 `captcha-risk` light 用例：登录页隐私提示入场淡入导致 axe 瞬态 color-contrast，测试改用公共扫描件动画终态复扫后双浏览器隔离复跑 6 passed；其余分片 0 failed）+ 1 flaky（同用例 webkit 重试通过）与 trim E2E 5 passed；修复后重跑 `test:e2e:parallel` 919 passed / 76 skipped / 0 failed / 1 flaky（notice-crud 首次负载抖动重试通过，既有并发已知项；4 分片 exit 0）；④ PM-84：仓库 secrets 仅 `KERNEL_PUBLISH_*` 与 `XADMIN_CLI_PUBLISH_*` 就绪，`XADMIN_DEVTOOLS_*` / `XADMIN_IO_*` / `XADMIN_OFFICIAL_PUBLISH_*` 缺失（真实发布仍阻塞）；`publish-kernel.yml` dry-run dispatch 通过（run 50739052245，并修复 dry-run 判定恒真与空 `UV_PUBLISH_*` 冲突 `64de1dc9`）；其余 4 条 publish workflow 因文件未进默认分支 main（不动 main）dispatch 404，本地 check/build/publish dry-run 与单测通过；⑤ 推送 dev 后按 CI 首轮暴露修复：ruff `known-first-party` 补 `demo_seed`/`integrations` 与 2 文件导入顺序、OpenAPI 重导出并同步 client 契约（`38a0f678`/`c158fc16c`）、单仓文档跨仓路径 3 处（`4d85bc75`）、清理失效固定延时 allowlist 条目。
- **2026-12-21 补批（server 工作区，待提交）**：自建仓库选型回写——默认托管优先、`ops/registry/` 自建栈仅内网/离线备选（`docs/ops/self-hosted-registry.md` §十二）；6.0.0 迁移基线重建——46 个历史迁移归档、`makemigrations` 重建 22 个初始基线，schema 归一化差异 0，v5.1.1 样本库 `upgrade_check`→`legacy_align --apply`→`up-to-date`。
- **2026-12-21/22 插件市场批次（server/client，实施中）**：独立官方包 `xadmin-market`（app / 模块 `plugin_market`、`assembly: optional`，见 [ADR-112](../adr/ADR-112-self-hosted-plugin-market-and-source-protocol.md) / [方案](插件市场方案-2026.12.md)）——P0 骨架 / 官方包注册 / `devtools.contracts` 契约缝；P1 3 表迁移与种子（14 权限点 / 新菜单页 `PluginMarket`）、索引协议与 fetcher（SSRF/上限）、源与目录/更新/安装升级/评价审核/授权端点/周期刷新；P2 市场/插件源/评价审核页 + 详情安装确认 + E2E；P3 GitHub Releases 源、官方索引生成与文档同步。
## 一、近期待办（2026-10 ~ 2026-11）

| # | 事项 | 验收 / 触发口径 |
|---|---|---|
| 1 | ~~工作区改动复核入库~~ | **已完成（2026-10-09）**：server `35d8e0dc` / `45c3c8a8` + installer `3348910` 入库并推送；门禁全量复验通过 |
| 2 | ~~F6 容器化测试验收终判~~ | **已完成（2026-10-09）：通过（达标）**——时长 ✅ + 9 个红 run 全部分诊收敛（零真库基建故障）；字面「连续 2 周绿」余窗顺延至 10-21 观察；处置方案（回退 sqlite）不适用 |
| 3 | ~~T5 Renovate 验收~~ | **已完成（2026-10-16）**：修 `renovatebot/github-action@v41` → `v46.3.8`（该 action 无 major tag，此前 workflow 从未成功运行过），两仓 `gh workflow run renovate.yml` 均 success，且已实际开出 PR（`renovate/pypi-pyjwt-vulnerability`） |
| 4 | T6 SLO 校准 | **工具已交付（2026-12-14）**：`scripts/slo_calibrate.py`（成熟度门槛 / `--require-ready` / `--markdown`）+ 单测；**采集已于 2026-12-15 恢复**（LaunchAgent + venv python，快照累计 5 行）；现有数据未达 90 天门槛，正式回填待采集成熟 |
| 5 | ~~5.0 端到端升级演练（4.2.5 实例 → 5.0）~~ | **已完成（2026-10-17）**：虚拟机以 4.2.5 库跑九项验收全通过（导出 → 清库重建 → 回灌 → 计数/关联/附件/旧密码/幂等 → `upgrade_check`=up-to-date + health 四项 true）。**结论 = 切分前旧库原地升级不可行**，当时路径为清库重建 + 回灌（手册 `docs/ops/upgrade-4x-to-5x.md`）；方向已由 #8 改写。**同轮修复升级通道三处缺陷**（installer：镜像 tag 带 `v` → `manifest unknown`、备份开关缺 `${VAR:-}` 缺省、基线门禁误判）+ PG 大版本数据目录迁移。 |
| 6 | ~~文档站死链与口径守护补强~~ | **已完成（2026-10-17）**：新增 `scripts/check_docs_site_links.py`（锚点级 + 跨仓路径引用校验，进 docs CI），抓出并修复 8 处锚点死链；升级门槛串纳入事实门禁（+3 条）。 |
| 7 | ~~回灌链路端到端集成测试~~ | **已取消（2026-10-17，用户决策）**：回灌路径对二开损失面过大（旧迁移引用须人工改写、表文件不搬、审批/表单/数据集/日志/任务/PAT 不在搬运面内），转 #8；回灌保留为逃生舱。 |
| 8 | **真·原地升级立项与分批实施** | **已立项（2026-10-17）**：决策 [ADR-094](../adr/ADR-094-inplace-upgrade-for-legacy-libraries.md) + 方案 [原地升级立项与方案-2026.10.md](原地升级立项与方案-2026.10.md)。**第一~四批已交付**。**2026-12-05 复核**：口径归并至 [ADR-103](../adr/ADR-103-migration-baseline-rebuild-and-upgrade-paths.md)——**4.2.5 原地升级保留**（以 `upgrade_check=legacy-inplace-capable` 为前提；重建基线后的样本库实测通过），`upgrade_ledger` 认领路径退役；**5.0.0 ~ 5.0.2 存量库已支持原地升级**（同批交付：对齐器补做补列 / 补表 / 删旧列 / 删旧唯一约束 / 安全扩宽 / 补字段级索引与外键 / 账本重写，`upgrade_check` 判 `legacy-inplace-capable`，安装器复用既有对齐链路；真实 v5.0.2 结构样本库实测：对齐后列 / 索引 / 约束与全新安装 0 差异、数据与主键保留、`migrate` 无待应用、`post_upgrade` 完成；回归 `TestPostSplitAlignment`）；清库重建 + 回灌降为逃生舱 |
| 9 | ~~应用级种子拆分（五批次）~~ | **已交付（2026-10-17）**：种子按 app 落 `<app>/seeds/`（平台层保留 `loadjson/`），12 个 manifest 自声明依赖与归属；`load_init_json --list/--check/--apps` + `seed_split` + `dump_init_json --split-apps`；角色授权改声明式 grants 并集（破除 loaddata m2m 覆盖清零）；决策 [ADR-095](../adr/ADR-095-per-app-seed-layering.md)，执行记录见 [执行计划](应用级种子拆分执行计划-2026.10.md) |
| 10 | ~~前端框架一致性收敛（表单字段元数据化 + 弹窗全屏按钮体验缺口）~~ | **已完成（2026-10-18）**：调查、迁移与验证证据见 方案（历史文档已清理） §九。① ReDialog 全屏按钮默认渲染；② `check-handwritten-forms.mjs` 门禁 + 豁免登记进 CI；③ post / tag / login-policy / subscription / mcp / api-app / screen / approval-rule 八页迁至元数据表单（混合形态用字段渲染器或扩展字段）；④ 选型判定写入 component-handbook §六；⑤ 顺带修 `headerRenderer` DOM 泄漏、`time` 协议、`tag.color` 类型、MCP `pk` 只读、`formProps.rules` 整块覆盖；⑥ 最大化态强制显示还原按钮（`lay-tag/index.vue`，避免进入最大化后无可见出口）。数据集/报表因联动列维持豁免。验证：vitest 2312、后端 103 passed、E2E 双浏览器 60+（含 `tag-bar` 最大化还原 6 例） |
| 11 | ~~下一版本 5.1.0 发布（升级口径已收敛）~~ | **已完成（2026-12-12 由 5.1.1 补丁收口）**：5.1.0 已发布，5.1.1 补丁随后发布（清单见 `RELEASE-5.1.1.md`）；目标机干净安装 / 升级实测转为该台账 §五 遗留项（需 Linux 目标机）。发布说明口径：4.2.5 与 5.0.0 ~ 5.0.2 均可原地升级（数据保留），仅无法自动对齐的库才清库重建 + 回灌 |
| 12 | **4.2.5 旧镜像回填 + 目标机旧库升级复跑** | **✅ 已完成（2026-12-14，远端 CentOS 7.9）**：安装 4.2.5（PG16.8）后执行 `INPLACE_ALIGN=1 ./xadmin.sh upgrade v5.1.1`——PG16→17 数据目录迁移、`legacy_align` 原地对齐、`migrate` 无待应用；结果 `CURRENT_VERSION=5.1.1`、全容器 healthy、health 全 true、`upgrade_check=up-to-date`（92 已应用 / 0 待应用 / 104 表 / 0 缺列 / 0 漂移）；DB/配置备份已生成。证据见工作区巡检报告 §17.5（临时文档） |
| 13 | ~~R5 首屏 LCP 靶心优化~~ | **✅ 已完成（2026-10-23）**：welcome 生产口径 LCP **792 → 244 ms（-69%）**、CLS 0.0095 → 0.0088–0.0095、FCP/TBT 持平；改动 = 移除欢迎卡片入场动画 + 活跃用户卡预占位；证据见 `xadmin-client/docs/perf-firstscreen.md` §六 |
| 14 | **双篇审查整改批次（2026-10-28，代码修复完成，全量验收已跑）** | P0 5 → B 篇立即/次周 → A 篇 P1 47 编号（含版本化 2 项补测试）→ B 篇 P1 34；月度/结构性 16 项顺延，P2 backlog 按域归组。批次状态已归档；验收口径 = 每项带测试 + 门禁全绿 + 后端改动 E2E fresh |
| 15 | **双篇审查第二轮整改（2026-10-29，已全量收口）** | A 篇 P0×1 / P1×1 / P2×6 + B 篇 P2×15 + FE-SET-01 及候选池已修复；重点为 DS-P0-01 数据掩码、KRN-P1-01 任务字段权限；单测/门禁/E2E `smoke:fresh` 全绿。结构性决策见 [ADR-099](../adr/ADR-099-http-only-refresh-token.md) / [ADR-100](../adr/ADR-100-review-retained-decisions.md) |
| 16 | ~~main 与 dev 同步（夜间 E2E 恢复）~~ | **已完成（2026-12-13）**：两仓 `dev → main` 已对齐（server `f82b0838` / client `8ec0513fe`，含 12-10~12-12 各批次；视觉基线随 dev 更新）；夜间 E2E 观察期自 2026-12-13 重新起算，目标一次通过率 99% |
| 17 | **安全依赖跟进（2026-12-05，工作区已完成）** | Django 6.0.11 / tornado 6.6.2 / dompurify 3.5.1 / vue-i18n 11.4.25；剩余 `i18next` 传递依赖登记接受项（`asvs-mapping.md`）；随 5.1.0 一并出镜像 |
| 18 | **浏览器巡检缺口补检（2026-12-14）** | AI 后端 7 文件 / approval+task 11 文件 / 前端未细读面 / installer 7 处已补检；a11y 26、visual 26、perf 5、csp 2、6 分片 E2E 全绿。残余见巡检报告 §18.4 |
| 19 | **优化/重构第一批（2026-12-14）** | 列表/元数据缓存（P95 −10~15%）、system 服务边界首批、approval 34 例状态机、dataset 帧级 memo（24 卡 −84%）；后端 8799 passed。见报告 §19.6 |
| 20 | **优化/重构第二批（2026-12-15）** | P1 字典 memo + usage 批量 + 字段面缓存；system 账本/漂移迁 services；approval pk 归一 + reason 校验；dataset 推送 Lua 单次往返。后端 8830 passed；见报告 §20.6 |
| 21 | **残余收口（2026-12-15）** | SLO 采集恢复；nginx 安全头修复；docs allowBuilds 验证；ASGI 4/8 worker 对照（不改默认）；dataset 节流保持 1 次缓存。外部阻塞见报告 §21.5 |

> 2026-11 窗口两项主项（存量库升级通道、HNSW 向量定型实测）已于 2026-10-09 提前完成，无需再排。

---

## 二、月度窗口排期（滚动，1 主项 / 窗口）

| 窗口 | 主项 | 说明 / 验收口径 |
|---|---|---|
| 2026-10 | 审查整改收口 + 下一补丁发布 | **审查批次已提交（2026-10-23）**；主项为下一补丁版本发布与 4.2.5 旧镜像回填；R5 首屏 LCP 作为工具类副项提前启动 |
| 2026-11 | 三域总审查整改 + 存量库升级通道 | **✅ 已交付**：前端 / 后端 / 安全三域总审查与 11-06 双仓核实（19 条产品口径决议）整改完成，见 `docs/audit/`；存量库升级通道 10-09 提前交付，10-29 迁移基线重建后口径变更见 ADR-103 |
| 2026-12 | 依赖窗口 | **✅ 2026-12-05 执行**：D3 Node 26 转正落地（`.nvmrc` / `Dockerfile-base` / `engines` + CI 6 处；官方镜像无 corepack → npm 装 pnpm）；D2 TS 7.1 仍为 RC 未到点；D4 Vue 3.6 仍为 RC；O9-6 五包无新发布；同窗口补 Django 6.0.11、tornado 6.6.2、dompurify 3.5.1、vue-i18n 11.4.25 |
| 2027-01 | mypy 严格度提升试点 | **✅ 内核 2026-10-09 完成**（9 flag 子集；**不可写 `strict = true`**——mypy 2.x per-module strict 会全局生效；守护测试 `tests/unit/test_mypy_strict_pilot.py`）；**✅ 业务 app 全量收口（2026-10-09）**：第一批 7 个（captcha/demo/devtools/integrations/mfa/server/settings，722 处）+ 第二批 11 个（audit/file/demo_seed/notifications/task/message/dataset/approval/ai/system/identity，4092 处）存量告警清零入列；全仓 mypy **860 文件 0 错**（无未推广面，`PROMOTED_APPS` 与配置块双向校验） |
| 2027-01 | 基线清偿批次一 | **✅ 2026-10-09 提前完成**：新增 `scripts/check_function_length.py`（AST ≥100 行即失败，基线只减不增；CI + PR 模板 + 6 例自测）；函数净减 7 → 2（余 113/111 登记基线）。**2026-10-23 复核：超阈值函数 0 个、巨型文件 0 个，基线正式清零** |
| 2027-02 | 二开实战验证 | **✅ 2026-10-09 提前完成**：示例分发包 `examples/plugins/xadmin-demo-plugin`（entry point + `ready()` 双路径、路由 / WS / 周期任务 / 自有迁移 / 模块声明）+ 教程 `docs/guide/plugin-development.md`；真机 `pip install` 与 `XADMIN_APPS` 注册双进程实证 + 停用三层拦截实证，11 例守卫测试 |
| 2027-03 | 备份恢复季度演练 + 半年复盘 | 按既有演练脚本口径执行，回填 `docs/ops/backup-drill-*`；对账本计划半年执行度 |

> 排期原则：按需插槽制，连续两个窗口未启动的主项降级回候选池并说明原因。

---

## 三、触发制任务（⏸ 条件未到不立项、不占窗口、不做预备工作）

1. **TG-1 JSONField 慢查询逐一物化索引**（唯一开放中的开发类触发项）
   - 触发条件：生产出现真实慢查询且定位到具体 JSON 字段查询路径；
   - 2026-10-09 复核：全量盘点（模型层 64 字段 / 11 个查询点）+ 20 万 / 200 万行真实 PG 实测 ——
     筛选链路 `filter_data @>` GIN 命中正常；dataset 键提取不可静态索引；webhook / `extra` 属受控小表低频面；
     **零新增索引**，补 `filter_data` GIN 守护 5 例。触发条件不变，维持待命。

2. **红线（🚫 明确不做，命中重开条件才重评）**

| 项 | 重开条件 | 重开后第一动作 |
|---|---|---|
| 多租户 | SaaS 商业化诉求 | 重走 ADR（数据隔离读 / 写 / 巡检三面已有） |
| 独立移动 APP / uni-app | 原生能力 / 商店分发 / 移动占比 >40% | 先实测移动端数据再立项 |
| 工作流 BPMN 化 | 复杂编排诉求 | 评估自研引擎扩展 vs 引擎替换 |
| 在线建表（运行期 DDL） | 无既定条件（明确不投） | 需产品层重新决策 |
| AI 成本计价 | 结算诉求 / 云支出限额 / 分发场景任一 | 预研已固化：定价表 → 记录级成本快照 → 汇总展示三层 |
| SAML / CAS SSO | 企业客户需求 | 走开放平台 OAuth2 既有扩展点评估 |
| AI 多供应商原生适配 | 真实客户需求 | 先核实 OpenAI 兼容层覆盖缺口 |
| common 独立包化（RePlusPage 前端半边） | 多个前端仓复用组件库的真实需求 | 后端半边已交付（uv 工作区 + settings 契约 + 发布渠道）；前端触发复核未命中维持待命，命中后走 pnpm workspace 源码包路径 |
| pgbouncer / `fields` 端点内继续优化 | 无（连接池债已根治、无单点热点） | 不重开；容量问题走 worker 档位 |

3. **供应链与安全登记（周期复核）**
   - **O9-6 停维依赖季度台账**：`unicodecsv` / `django-ranged-response` / `user-agents` / `ldap3` / `pilkit`
     逐包复核（`pyexcel` 已核实仍活跃移出清单）；处置路径与重开条件见 `asvs-mapping.md` 七期 S-2；
   - **O9-7 wangEditor 替换触发三条件**：安全公告无上游修复 / 协同编辑等产品需求 / Vue 主版本致适配层不可用；
   - **O8-7 CSP Django 侧 enforce 重开条件**：swagger enforce 兼容性完成一轮观察，或出现绕过 nginx 直连 Django 的 HTML 面；
   - **其他已接受安全项**：JWT 存 JS 可读 Cookie、HTTP 直连无 Secure、注册账号占用提示、Django 6.0.8 EOL 监控等，
     理由与重开条件见 `asvs-mapping.md` S-6 台账（季度窗口随 S-6 一并复核）。

---

## 四、时间窗（🕐 到点才动，到期未触发先复核窗口判断）

| 编号 | 组件 | 当前 → 目标 | 触发 / 阻断物 |
|---|---|---|---|
| D1 | Django | 6.0.11 → 6.2 LTS | 唯一阻断：`django-celery-beat 2.9.0` 声明 `Django<6.1`；声明放宽或 6.2 全家桶覆盖即动。**2026-12-05 前提更正**：6.0 线仍在发安全补丁（6.0.9/6.0.10/6.0.11），已跟进 6.0.11；停留期改为「补丁版跟进 + 每窗口人工核对官方发布说明」（`pip-audit` 不可见），见 ADR-004 文末复审 |
| D2 | TypeScript | 6.0.3 → 7.1 后重评 | 预计 2026-12（受 vue-tsc 阻断）；准备项已交付（`typecheck:tsc` / `typecheck:vue` 拆分）。**2026-12-05 复核：未到点**——最新稳定 7.0.2，7.1 为 RC |
| D3 | Node | 24 → 26 LTS | **✅ 2026-12-05 已落地**（v26.14.0）：`.nvmrc` / `Dockerfile-base` / `engines` / CI 6 处同步；官方 Node 26 镜像不再自带 corepack（实测），`Dockerfile-base` / `build.sh` 改 `npm i -g pnpm@11.25.0`；安装器 `base-images.yml` 登记 `node:26.14.0-slim`（待 `sync-base-image-mirror`） |
| D4 | Vue | 3.5 → 3.6 stable | stable 发布后；Vapor opt-in，约 0.5 人日。**2026-12-05 复核：未到点**——最新稳定 3.5.47，3.6 为 `3.6.0-rc.18` |
| D5 | 跟踪项 | Celery 6 / Python 3.15 | 2027-12 / 3.15.1+；触发即评估 |

---

## 五、贯穿专项与滚动债

**贯穿专项（随改动面持续，非触发制）**

1. **测试隔离治理**：`transaction=True` 用例的 DDL 不随 TRUNCATE 回滚（schema 跨用例泄漏）——
   为涉及 DDL 的用例建立 schema 重置约定；排查剩余 module 作用域提交型 fixture
   （原待核 `tests/unit/common/test_media_serve.py` 已闭环：fixture 均函数作用域、无跨用例状态，非治理对象）。
   **2026-10-09 收口三例**（同家族：进程级状态 / 共享目录跨用例残留）：①用例内定义模型会注册进 app
   registry（`test_auto_clean_file.py::PlainFileModel`）→ 同 worker 后续 `upgrade_check` 体检按注册表
   列举期望表时误报缺表 → finally 内 `apps.all_models.pop` + `clear_cache()`；②存储缓存清理用例按绝对
   计数断言（`test_storage_backend.py::test_clean_storage_cache`）→ 同 worker MEDIA_ROOT 跨运行复用带出
   历史遗留文件 → 改断言语义（目标文件被清 + 至少 1 个），不再断言精确计数；③`SwitchableStorage` 委托
   缓存指纹纳入 `MEDIA_ROOT` / `MEDIA_URL`（原指纹只含 SysConfig 键，同 worker 内改 MEDIA_ROOT 的用例
   落盘到旧目录 → 新增 `delegate_fingerprint` 作 `_current()` 重建判据，守护 2 例）。
   单例红登记：`test_oauth_flavors::TestCallbackIntegration::test_auto_create_and_unique_binding`
   回调 1006 非确定性（隔离复跑 30 passed），按「真容器 xdist 计时 / 状态敏感抖动」家族登记，
   不做 skip；频次上升再定位缓存键 / TTL 竞争。
   2026-10-09 mypy 推广轮新登记两例（同家族，均非本轮改动引入）——两例均已于当日收口：
   ①`tests/integration/plugins/test_plugin_demo.py::TestModuleDeclaration::test_release_preset_report_and_snippet_include_plugin`
   在 `pytest tests/integration -n auto` 下确定性失败（`MODULE_ENABLE 中存在未知模块：demo_plugin`）——**2026-10-09 已收口**：
   根因 = `plugin_installed_as_app` fixture 注入插件 AppConfig 后未清模块清单 lru 缓存（`discovered_modules` / `all_module_specs` / `module_index`），
   该用例又无 `module_config` 顺带清理 → 命中同 worker 其他测试构建的陈旧清单；修法 = fixture 注入后与还原后各 `reset_module_state()`
   （`plugin_importable` module teardown 同步补一次）；复现 = 最小组合「先构建无插件缓存再跑该用例」（复现文件已移入 `_delete/`），
   修复后 `tests/integration -n auto` 全量绿；
   ②`tests/unit/common/test_auto_clean_file.py::TestOwnFileCleanup::test_soft_delete_keeps_file_hard_delete_removes`
   与 `tests/unit/system/test_upload_preview.py` 同批运行时失败（隔离 / 两两组合全绿）——**2026-10-09 已收口**：
   根因是 `SwitchableStorage` 委托缓存指纹（`config_fingerprint`）不含 `MEDIA_ROOT`，`media_root` fixture 改根目录后
   委托实例不重建、后续用例落盘到旧目录；修复 = 新增 `delegate_fingerprint`（SysConfig 键 + `MEDIA_ROOT` / `MEDIA_URL`）
   作 `_current()` 重建判据（运行期改 MEDIA_ROOT 亦生效），守护 2 例；`tests/unit -n auto` 全量与集成批绿。
2. **会话级锁统一封装**：`pg_advisory_lock` 全仓仅 `ai_vector_ddl` 一处（savepoint 口径已修复）；
   新增锁必须走统一 helper + 守护用例，禁止裸 `finally` 解锁。
3. **滚动债（只减不增，改到哪清到哪）**：

| 项 | 当前基线 | 守护 |
|---|---|---|
| 宽泛异常吞噬（`except Exception`） | **未声明面已清零（2026-12-13）**：扫描面（含 approval）基线 0，全仓未声明 0 处，新增即失败；明细见 D-10 | `scripts/check_broad_exceptions.py`（CI + 基线只减不增） |
| 前端 `as unknown as` | **0 处（2026-10-11 清零）** | `scripts/check-as-unknown.mjs` |
| 前端超长 hook | **基线清零（2026-10-11）**：≥240 行 0 个、≥120 行 0 个（四个超长 hook 已按域拆分） | 行数门禁 |
| 后端超长函数 | **基线清零（2026-10-11）**：`scripts/check_function_length.py`（AST 计行，≥100 行即失败、基线只减不增）；两存量项（113 / 111）已按产物族 / 风险族拆分达标，超阈值函数 0 个 | `scripts/check_function_length.py` |
| 后端巨型文件（>500 行） | 存量基线 0 项 | `scripts/check_file_length.py` |
| 前端超长函数（>100 行） | **基线 54 项 → 0 项（2026-12-07，基线清零）**：已清掉 RePlusPage 全部 7 项（含 236 行的 `useBaseColumns`、229 行的 `OperationButton.setup`）、`RePureTableBar/bar.tsx::setup`、`ReCropper/src/index.tsx::setup`（410 行）、`ReSplitPane` / `ReQrcode` / `ReCountTo` / `ReSegmented` 的 `setup`（185 / 208 / 179 / 172 行）、`RePlusSearch::usePlusSearch` / `createTaskLogFeed` / `ReTableAction::setup`（153 / 128 / 108 行）、下载中心 `recordCenter.ts::useRecordCenter`（209 行）以及首页 `createDashboardFetchers` / 监控 `createMonitorFetchers`（166 / 127 行）、消息推送 `messageHandler` / `onMessage`（147 / 131 行）与公告表单 `buildNoticeFormColumns`（149 行）、标签下拉 `createTagDropActions` / 命令面板导航 `createNavController`（144 / 143 行）、layout 余项四项（101～122 行）、utils 三项（101～132 行）、views 两项（144～158 行）、views 余 18 项（101～134 行）及 App 外壳 `setup`（158 行）与门禁脚本 `main`（133 行），累计新增 848 个特征测试；余项无——只减不增，新超限即失败 | `scripts/check-function-length.mjs`（`pnpm check:function-length`） |

---

## 六、候选池（启动前需产品优先级确认）

> 保留项结论见 [保留任务决策](保留任务决策-2026.10.md)。

| 项 | 说明 / 前置条件 |
|---|---|
| 适老 / 可读性轻方案 | 用户级字号设置或浏览器缩放引导（不动全局样式；全局主题方案已否决） |
| print.ts 前端打印 | 零依赖，待有打印需求时引入 |
| 二开脚手架复评 | 2026-10-09 现状更新：示例分发包 + 教程章节已交付（2027-02 窗口），复评条件收窄为「出现多人协作诉求」 |
| 移动端填报 / 审批 | 触发条件：移动端访问占比超阈值（15%~20% 区间届时取值）或出现外勤 / 巡检 / 车间审批真实诉求；命中后最小切片 = 审批待办 + 一张 dform 表单提交的 H5 渲染 PoC |
| ~~两份 2026.10 新功能提案（P1~P8 / A~E）~~ | **已全部消化（2026-10-25 五批交付，执行记录已归档）**：可立项候选 P1~P8 / A-1 / B-1 / B-3 / D-2 / E-2 及 T4 / T11 前置全部交付，P1 联动二期随第五批补齐；剩余项均属触发制 / 不立项清单（见两提案 §四 / §五），按各自触发条件待命 |

> 2026-10-09 核销两项：**ASGI 异步中间件链迁移**（ADR-078 `33b941e1`，2026-10-02 交付：
> 4 项双模化 + 3 显式同步边界 + 收口复核与链能力守护 2 例）；**缓存与索引季度复核**
> （`check_cache_keys.py --strict` 退出码 0、缓存键/索引季度复核完成（原审计文档已清理））。

---

## 七、历史审查遗留登记（维持评估，防重复立项）

> 来源：两轮代码审查的处置结论，原台账（对账总表 / 处置表）已归档。
> 以下条目**维持现行口径不改**；如需重新评估，先读这里的理由，避免重复立项。

**维持不改 11 条**

| ID | 条目 | 维持理由 |
|---|---|---|
| R12-4 | 模块页 dirty 深比较 | 实为 computed（Vue 已缓存），报告「每次访问 stringify」证据不成立 |
| R13-6 | codegen `payloadSignature` 全量 stringify | watch 源形态带 600ms 防抖，字段表规模下开销可接受 |
| R19-2 | force-logout 的 pk 语义反直觉 | 语义可用，已有注释口径 |
| R22-2 | 登录日志 online 列对 HTTP 登录恒 "/" | 后端口径即如此，渲染已是合理降级 |
| R30-4 | Setting destroy API 面开放（UI 全遮蔽） | post_delete 热更闭环后删除已安全，保留管理 API 面 |
| R1.2-6 | 渠道 / 集成等默认关闭项 | 信息项非缺陷（运维知悉即可） |
| R3.2-2 | file / audit 模型层守护方法未下沉 service | 已随四域拆分归位域内，内聚合理 |
| R3.4-2 | 消息类文件组织散落残余 | 注册机制已统一（register_message），剩余为文件组织美观项 |
| R4.2-3 | 运行环境门槛（Python / Node 版本） | 技术栈门槛非缺陷，报告未列整改项 |
| R62-4 | 权限码命名漂移（`list:UserNotice` vs basename） | 改种子触碰存量角色授权，风险大于收益；门禁对账兜住 |
| R63-1 | 首页缓存键含用户维度 | 正确口径（数据权限过滤后聚合），注释自证 |

**证据过时（无需处置）6 条**：R08-3（field 导入导出不对称前提部分失实）、R19-3（空 pk 守卫早已在位）、
R22-1（时间过滤实为 range）、R54-4（metric 导出 skipped 口径前提从未成立）、R55-6（metric 双渲染条件已互斥）、
R57-5（linkage 剔除早有提示）。

**维持评估 4 条**（重审报告结论）

| 条目 | 维持口径 |
|---|---|
| screen command 无 owner 守卫 | 维持 shared 协作语义（command 已是管理员级权限点），docstring 明确 |
| message 设置页跨 settings / notifications 两域 | 维持聚合页（渠道 + 订阅 + 模板是「消息域」统一入口） |
| 同 app 双审批引擎并存 | 维持（`approval/README.md` 决策树为唯一裁决入口） |
| `system/utils/platform` 工具 vs 服务边界 | 命名分区已登记 + 代表模块已迁 services；**2026-12-14 首批：permission_preview（8 文件）+ module_impact 迁入 services**；全量重构登记滚动 |

**另行立项已销项（2026-12-06）**：前端模块环已清零（`check-module-cycles.mjs` 报 0 环），无需另立项。

**2026-12-19 插件 / 模块审查剩余未立项项（待后期开发 / 按触发条件立项）**

> 原始审查登记簿（93 条逐条证据与阅读记录）已按约定归档于工作区 `_delete/2026-12-19-code-review-cleanup/code-review-plugin-module-2026-12-19.md`（可恢复）；已整改项结论见 §〇 2026-12-19 / 2026-12-20 条目、`plugin-quickstart.md §六` 问题码速查与各 ADR / README。

> 2026-12-20 第二轮已落地并带门禁证据：PM-14（`XADMIN_AUTO_DEMO_SEED` / `XADMIN_AUTO_DAPHNE` 显式开关）、PM-15（Schema `items`/`properties`/min-max/pattern 约束、68 键全补 `dottedKey` 别名、`xadmin.testing.PluginTestCase`）、PM-16（官方清单移除 `frontend.package` 占位，字段改可选）、PM-27 余（`labelKey`、`impactTables` 下沉包清单、前端 `gen-module` uuid5 对齐）、PM-30 余（`contracts_protocols.py` 覆盖全部白名单契约）、PM-67 余（manager 生命周期 actor 透传至事件载荷 / 审计）、PM-44 余的导入锁超时（`XADMIN_PLUGIN_IMPORT_LOCK_TIMEOUT_SECONDS`）。
> 同批（WP-X2）：PM-54 余（`runtime routes|metrics|health --url/--token`，新码 `439`）、PM-56 余（`dev` 独立子命令解析器）、PM-57 余（`distro verify --runtime-dir` 对账 + `distro apply` 消费端）、PM-32（跨路径 SPI 冲突统一 `spi_conflicts.py`，AI/审批贡献消费走 `ExtensionHub` 沙箱；旧能力桥保留只读兼容并文档化）。
> 同批（WP-X3）：PM-70 余（全资产 URL 带 `?v=<sha256 前16位>`，含 styles / locales）、PM-77 余（校验字节同源 blob URL 执行 + 回退，CSP `script-src` 三层同步放行 `blob:`）、PM-80 余（`src/sdk/plugin/hostBridge.ts` 单点宿主耦合桥接 + 守护）。
> 同批（WP-X4）：PM-40 余收口（`set_default_plugin_manager`/`reset_default_plugin_manager`，托管单例管理器登记为进程默认；真进程 2 web + 1 CLI 严格档演练发现并修复 `AppConfig.ready()` 阶段就绪判定改用 `apps.models_ready`（7 处服务门禁），验证 PM-58/59/60/55/57；`VITE_MODULE_PRESET=core` 真实构建裁剪通过：7 core 模块启用、17 禁用、codegen 产物 0）。

> 2026-12-20 收口：PM-26 已销项（客户端 CI 同 job 检出 server 本地实跑 18 包 / 24 模块通过）；PM-62 / 80 / 41 余已完成（§〇 第三轮）；PM-44 余 / D-3 维持设计结论；PM-40 余随 6.0.0 命名清理完成（§七）。

| 项 | 事项 | 待后期开发说明 / 立项触发 |
|---|---|---|
| PM-17 | 16 个官方包 `assembly=core` 常驻（仅 demo / demo_seed 可选装配） | **已交付（2026-12-20，ADR-110）**：机制层 + 两波放行 6 个可摘包（`open_platform`、`integrations`、`message`、`dataset`、`ai`、`approval`；`approval` 须与 `dataset` 同摘），详见 §〇 记录；`captcha` / `mfa` 已裁定保留内核常驻（不放行），`devtools` 为 CLI/插件宿主恒常驻；镜像/Distro 级硬剥离、独立版本化/发布、包级 profile 与 `oauth_server` 模块已于 2026-12-20 批次补齐（见 §〇 边界任务收口） |
| PM-41 余 | **已完成（2026-12-20）**：Ubuntu 24.04 真机复测（`kernel.apparmor_restrict_unprivileged_userns=1` 下默认/最小组合均失败；宿主机放开 userns + 容器 `seccomp=unconfined + systempaths=unconfined + apparmor=unconfined` 实测 7/7，安装器新增 `PLUGIN_ISOLATION=2`） | 已裁定不预置特权 wrapper：`XADMIN_PLUGIN_WORKER_WRAPPER` 仍由外部提供（nsjail/容器等宿主特定隔离）；文档见 `plugin-distribution-and-ops.md` §七之二 |
| PM-44 余 | 一次性子进程沙箱每调用新起解释器 | 维持设计结论（接受项）：隔离 / 无状态取舍已文档化（导入锁超时已于 12-20 落地） |
| PM-40 余 | 命名 camelCase/snake_case 分裂（默认 / 托管管理器已于 12-20 统一） | **已完成（6.0.0）**：标准点 `metadata.execution` snake_case、`InvalidPluginTransitionError` 仅规范字段 |
| PM-84 | PyPI CI 真发布路径未实跑（本地四包 check/build dry-run 2026-12-20 通过） | 2026-12-21 复核：仓库 secrets 仅 `KERNEL_PUBLISH_*` 与 `XADMIN_CLI_PUBLISH_*` 就绪，`XADMIN_DEVTOOLS_*` / `XADMIN_IO_*` / `XADMIN_OFFICIAL_PUBLISH_*` 缺失（真实发布仍阻塞）；`publish-kernel.yml` dry-run dispatch 通过（run 50739052245）；新增 publish-pypi / publish-xadmin-cli / publish-sdk / publish-cli 需随发版窗口合入 main 后才能 dispatch dry-run（当前 main 无该 workflow 文件）；本地 check/build/publish dry-run 与单测通过 |
| D-3 | 分发名 `xadmin-<域>` vs 包 id `<域>` 命名双轨 | 维持设计结论（接受项）：双轨已文档化 |

---

## 八、权威文档地图（长期有效）

| 主题 | 位置 |
|---|---|
| 长期任务 / 现状盘点 / 三阶层任务 / 债务 | 本目录 `长期任务方案-2026.10.md`（长期方向与优先级；原《长期开发计划》已清理） |
| 触发制 / 红线 / 时间窗 / 滚动债 | `docs/plans/触发制任务清单-长期.md` |
| 月度窗口 / 贯穿专项 / 候选池 | `docs/plans/下阶段长期计划-2026.10.md` |
| 决策记录（ADR 全集 + 索引） | `docs/adr/`（最新 ADR-092；`adr/README.md` 为索引） |
| 安全接受项 / 供应链台账 | `docs/asvs-mapping.md` |
| 发布 checklist / 运维 | `docs/ops/`（`release-checklist.md` / `deployment.md` / `upgrade-stock.md` / `log-archive.md` / `kernel-release.md`） |
| 指标与性能基线 | `docs/metrics.md`、`loadtest/baseline.json`、`xadmin-client/e2e/perf-baseline.json` |
| 架构 / 权限 / 契约 / 内核包 | `docs/architecture/`（`kernel-package.md` / `component-handbook.md` / `permission.md` / 框架开发遵循准则.md） |
| 二开入口 | `docs/guide/`（`first-module-30min.md` / `recipes.md` / `secondary-dev-quickref.md` / `menu-maintenance.md`） |
| 前端约定与门禁 | `xadmin-client/CONTRIBUTING.md` / `AGENTS.md` / `e2e/README.md` |

---

## 附：工作区文档整理记录

**2026-10-14（5.0 发版窗口）**：工作区根文档两轮整理——①已交付的一次性工作文档（vben 对标系列
任务书、对标参考截图等）移入工作区回收站 `_delete/workspace-working-docs-20261014/`（可恢复）；
②**工作区级台账入库**：本清单、原《长期开发计划》（已清理）、原 5.0.0 发布台账（已清理）由工作区根迁入；现行发版台账为 `RELEASE-5.0.1.md`
本目录 `docs/plans/`（纳入版本保存），`README.md`（工作区总览）与 `AGENTS.md`（AI 协作规范）
作为工具常驻约定文件留在工作区根；工具目录中的散落内容（`.codeartsdoer/temp/accept` 备份、
`.workbuddy/memory` 旧记忆、空 `.trae` / `.arts`）同批移入 `_delete/`（可恢复）。

**2026-10-09**：`NEXT-DEV-PLAN.md`（执行记录一~二十二）、`CODE-REVIEW-TASKS/`（13 份台账）、
两份代码审查报告、`PHASE-C-HANDOFF.md` 等历史台账的结论已收敛进本清单与仓库内两份台账；
原文归档件其后已清理，追溯文献编号（`T01-xx`~`T10-xx` / `O1-xx`~`O12-x` / `R60-x` / `TG-x`）
对应的上下文，以仓库内 plans 台账、ADR 与 git 提交记录为准。
