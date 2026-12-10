# xadmin 开发任务总清单（2026-10 起）

> 生成：2026-10-09。由工作区既有开发文档收敛重写——`NEXT-DEV-PLAN.md`（执行记录一~二十二）、
> `CODE-REVIEW-TASKS/`（13 份任务台账 + 对账总表）、两份代码审查报告、`PHASE-C-HANDOFF.md`。
> **上述文档的结论已全部收敛进本清单与仓库内两份台账**（见下方权威源）；原始归档件已随
> 2026-10-14 工作区文档整理清理，追溯历史细节以仓库内台账 / ADR / git 提交为准。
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
> 为 12-08 ~ 12-10 新批次腾出预算。
>
> 2026-12-07 起各批共用验证口径（vitest / typecheck / lint / `check:*` / 行数门禁 / 构建与首屏体积预算，
> E2E 双浏览器 + `smoke`）；各批验证行只记差异。

- **2026-12-10 审批流引擎增强 P1~P4（两仓同批）**：server `bd02a6ab`——流程表单控件 5 → 12 种
  （选项内联/字典互斥、逐控件校验与附件归属）、依次会签 SEQ（转交保留序号）、发起人自选审批人
  （候选池 + 快照 + dform 透传）、并行网关 fork/join（分支区间模型、结构校验、分支进度）；
  迁移 `0004` 与字段种子回写，交接与能力边界文档登记三处索引。client `9b258af53`——审批中心
  双引擎统一入口与合并统计卡、流程配置（节点类型/并行路由/字段属性/画布）、发起表单 12 类控件
  与选人弹窗、实例分支进度、dform 填报自选透传；新增并行主链路 E2E。验证证据见
  `docs/plans/审批流引擎增强交接-2026.12.md` §六（pytest 全绿、前端 typecheck/lint/vitest 与门禁
  全过、fresh E2E 5+11+1+1、开发栈冒烟通过）。
- **2026-12-10 AI 助手多会话 / 反馈 / 知识库增强（两仓同批）**：server `d84ab057`——多会话与消息级
  删除 / 截断（编辑重发、替换式重新生成）、回答反馈与出处回查；知识库分类、检索测试台、向量状态条，
  停用词与无命中通用对话降级；聊天室「新对话」；AI 配额配置键；演示数据出处归一；行数门禁拆分
  （assistant_chat / ai_feedback）。client `7780a64dc`——多会话管理、消息操作与反馈 / 出处抽屉、
  知识库分类与批量上传、检索测试台、聊天室 `/kb` `/do` 快捷命令；按钮统一 loading、用户管理抽屉
  拆分；分隔条与未读徽标 dark-3 兜底。配套单测随改动同步（server 43 / client 105 文件）。
- **2026-12-09 视觉治理收口与页签默认灵动**：搜索区宽度阶梯（740 / 660 / 470，右标签 100px 不动）；
  暗色 `--primary-text` 语义槽 + EP 暗色覆写（暗色专属对比度违规清零）；登录品牌插画、第三方入口
  等分；标签品类中性化、宽表列宽治理、全局搜索昵称、设置页半宽布局、菜单树按页脚让位、
  ResizeObserver 类型逃逸收口；页签风格默认 `smart`（client `d0cc57a1b` + server `a4e69407`
  种子同步）；darwin 基线重录。
- **2026-12-09 模块裁剪：devtools / demo 转可选**：devtools（代码生成）为内置 optional 模块
  （菜单与 `/api/system/codegen*` 随停用隐藏，CLI 不受影响）；demo 走 app 侧 `modules.py` 声明；
  standard / core 不再暴露代码生成与示例入口，full 零变化；测试与文档矩阵同步（`aebc70ec` /
  `797c3943`）；另 `cfb51a1c` 去重菜单图标（Webhook 订阅 / MCP 服务 / API 应用）。
- **2026-12-08 施工手册与登录 / E2E 加固**：新增任务级 AI 施工手册 `docs/ai-dev-playbook.md` 并接入
  索引与 PR 模板（server `9ee3f826` / client `c5cb0af10`）；`dev_up` 按实际 DEBUG 提示热加载
  （`39319b4d`）；登录回跳目标拒绝登录页自身，消除 redirect 自嵌套（`e078cdb9a`）；标签宽度
  字体就绪复测（`2f7e21a20`）；标签宽度 / 验证码 / 画布 / 回顶用例时序加固（`58253d4d8`）。
- **2026-12-07 前端超长函数拆分八批（测试先行）**：八批共清掉 36 项（36 → 0）——页面取数器
  `createDashboardFetchers` / `createMonitorFetchers`（166 / 127 行）、通知链路 `messageHandler` / `onMessage` /
  `buildNoticeFormColumns`（147 / 131 / 149 行）、标签下拉与命令面板 `createTagDropActions` / `createNavController`
  （144 / 143 行）、layout 余项 `applyPreferenceAttributes` / `useTagScroll` / `useHeaderAutoHide` /
  `buildConfigureDefaults`（101～122 行）、utils 三项 `injectResponsiveStorage` / `uploadFileChunked` /
  `useHistoryPagination`（101～132 行）、views 两项 `useDatasetPreview` / `openApprovalProgressDialog`
  （158 / 144 行）、views 余 18 项（101～134 行：chat / account / form-my / 日志 / 在线 / 文件 / 菜单 / 用户 /
  权限 / 审批规则与实例 / 仪表盘 / 图表卡 / 代码生成，拆出纯函数与渲染/动作工厂，公开导出面不变）、
  App 外壳 `setup`（158 行）与门禁脚本 `main`（133 行：拆出 App 外壳组合式四模块与门禁输出编排，
  脚本三模式输出逐字节不变）——`src/components/`、`src/layout/`、`src/utils/`（含共享 hook）清零，
  **前端超长函数基线清零**；累计新增 848 个特征测试。
  **验证**（按批）：vitest 597 → 629 文件 / 3947 → 4377 例，typecheck / lint / `check:*` 全量与行数门禁、
  构建与首屏体积预算（entry-closure 登记 App 外壳四模块、移除 8 条旧导入）、覆盖率门禁三域过线；E2E 双浏览器
  44 / 190 / 188 / 184 / 173 过 1 挂（webkit 聊天室附件用例，既有竞态、拆分前同现）/ 100 过 1 挂（两轮各 101 例：
  既有聊天室竞态 + 首轮 data-permission 间歇失败，后者隔离/单批/复跑均绿）/ 186，`smoke` 各批全过；
  变异 48 + 31 + 36 + 10 条全被抓住。
- **2026-12-07 产品级跟进两项**：① 聊天室首屏历史覆盖竞态——首屏结果与「加载期间到达的消息」
  （乐观气泡 / WS 广播）合并、同 id 以首屏为准，E2E 断言按本次唯一文件名收口；② 界面偏好缺省值单一来源——
  `utils/responsive.ts` 的注入链路复用 `layoutPreferences.ts` 的 `buildConfigureDefaults`
  （`includeTitle` 区分两条链路，键顺序不变），`responsive.ts` 200 → 50 行；平台参数门禁接受可选链并把
  缺省值表纳入注入键扫描面，全链路漂移守护同步合并两文件。
  **验证**：vitest 629 文件 / 4381 例、typecheck、lint 与 `check:*` 全量、行数 / 文件 / 首屏闭包门禁、
  构建与首屏体积预算通过；E2E 双浏览器 chat（竞态用例）/ 布局偏好 / 配置持久化 / 语言 / 标签栏 /
  `smoke` 170 例全过。
- **2026-12-06 组件库余项拆分（测试先行）**：`RePlusSearch` 拆出选中逻辑纯函数与列表勾选同步 hook，
  `ReTaskLogDialog` 的任务日志数据源按建连 / 轮询 / 共享状态拆分，`ReTableAction` 拆出主操作与
  「更多」下拉两段渲染（契约不变）；补特征测试 73 例与 E2E `table-action`（流程版本历史抽屉，
  此前该操作列无真实浏览器守护）；超长函数基线 39→36——**`src/components/` 下超长函数清零**。
  **验证**：vitest 594 文件 / 3912 例、typecheck、lint、`check:*` 全量与行数门禁、生产构建与首屏
  体积预算通过；E2E 双浏览器——`table-action` / 任务日志 / 定时任务 / 审批流 / 审批规则 /
  数据权限 / 全局搜索 44 例全过。
- **2026-12-06 数字滚动 / 分段控制器 / 下载中心拆分（测试先行）**：`ReCountTo` 拆出逐帧取值、格式化与
  动画控制器，`ReSegmented` 拆出选中 / 悬停逻辑与选项渲染，下载中心 `useRecordCenter`（209 行）按
  进度轮询 / 操作按钮 / 列渲染拆分（契约不变）；补挂载级特征测试 76 例；超长函数基线 42→39，
  `src/components/` 下余 3 项。修复数字滚动在「减弱动效」偏好下落定帧显示 `NaN`（时长为 0 时
  进度与时长之比参与插值）；动态词条登记随列渲染迁移（`i18n-dynamic-allowlist.json`）。
  **验证**：vitest 588 文件 / 3839 例、typecheck、lint、`check:*` 全量与行数门禁、生产构建与
  首屏体积预算通过；E2E 双浏览器——下载中心三件套 + `cropper` / `qrcode` / `split-pane` 18 例、
  `smoke` / `a11y` / 偏好面板 / 菜单管理 / 部门管理员 188 例全过。
- **2026-12-06 分栏与二维码拆分（测试先行）**：`ReSplitPane` 拆出指针拖拽 hook、键盘换算与几何纯函数，
  `ReQrcode` 把渲染器与 logo 合成下沉为模块级函数（契约不变）；补挂载级特征测试 46 例与 E2E `qrcode`
  （此前二维码无真实浏览器守护）；超长函数基线 44→42。
- **2026-12-06 裁剪器拆分与导入弹窗去重（测试先行）**：`ReCropper` 按引擎 / 产出 / 图片来源 / 右键菜单 /
  工具栏拆分（契约不变）；补挂载级特征测试 50 例与 E2E `cropper`（双浏览器）；超长函数基线 46→44；
  修复导入弹窗多选文件时保留的那份被解析两次（表头解析与模板列表各多发一次请求）。
- **2026-12-06 前端热点拆分（测试先行）**：`RePureTableBar`、列表页工具栏、`ImportData` 按职责拆分（契约不变）；
  补挂载级特征测试 134 例与 E2E `table-bar`；超长函数基线 47→46；修复列序重排把选择列甩到队尾的缺陷。
- **2026-12-05 5.0.x 原地升级批次（遗留开发项收口）**：①**对齐器扩展**——补列改走 Django `add_field`
  （字段级索引 / 外键 / 默认值回填与 `migrate` 同语义），新增「缺失迁移的减法/变更」执行（删旧列 /
  删旧唯一约束 / 安全扩宽，两阶段处理新表）、安全加宽判定（`varchar(n)→varchar(m)`/`→text`）。
  ②**判定**：`upgrade_check` 对「切分后旧链（5.0.x）」判 `legacy-inplace-capable`（联合
  `orphan_apps ⊆ chain_apps` + 只读预演），安装器复用既有「探询 → 预演 → 确认 → 执行」链路。
  ③**样本库生成器**：支持切分后 tag（自动发现 app / 模型存根 / 迁移内业务模块导出 / 三方 app 表），
  `legacy_sample_db.py --tag v5.0.2` 可产出真实结构样本库。④**实测**：v5.0.2 样本库对齐后与全新安装
  列 / 索引 / 约束 0 差异、数据与主键保留、`migrate` 无待应用、`post_upgrade` 通过；对齐与二次执行
  幂等。⑤**守护**：`TestPostSplitAlignment` 3 例 + `test_upgrade_check` post-split 判定 5 例；文档
  （ADR-103 / upgrade-stock / upgrade-5.0 / FAQ / 4x-to-5x / CHANGELOG / 文档站 / 安装器提示）口径同步。
- **2026-12-05 依赖窗口 + 发版准备批次**：① **Django 6.0.8 → 6.0.11**——6.0.9 / 6.0.10 / 6.0.11 三个安全发布均漏升
  （6.0.11 含 2 个 high）；发布清单「6.0 线已退出安全支持」的前提更正，ADR-004 追加复审；**`pip-audit` / OSV 对 Django 公告
  不可见**（只登记 commit 区间、无 PyPI 版本区间），审计零漏洞不能替代人工核对官方发布说明。同批 `tornado` 6.6 → 6.6.2
  （低危开放重定向，补丁此前只合进 main）；client `dompurify` 3.4.17 → 3.5.1、`vue-i18n` 11.4.14 → 11.4.25
  （`pnpm audit --prod` high 0 / moderate 1，剩 `i18next` 传递依赖登记接受项）。② **Node 26 LTS 转正落地**（v26.14.0）：
  `.nvmrc` / `Dockerfile-base` / `engines` / CI 6 处同步；**官方 Node 26 镜像不再自带 corepack**（容器实测），改
  `npm i -g pnpm@11.25.0`；安装器 `base-images.yml` 登记 `node:26.14.0-slim`（待 `sync-base-image-mirror`）。
  ③ **存量库升级口径**：补 ADR-103；`upgrade_check` 新增列定义漂移守护；真实 v5.0.2 库实测判定 `legacy-chain`
  （清库重建），删孤儿记录后由缺列兜底为 `schema-drift`（两路都拦）；**5.0.x 原地升级可行性已验证**——通用对齐器可补
  16 列 / 4 表并重写账本，剩 3 处列宽加宽、3 个 CHECK、约 6 个索引、1 个外键、2 个过时唯一对象需扩展，列为后续批次；
  4.2.5 样本库在重建基线上原地对齐通过（14 改名 / 182 列 / 57 索引 / 22 约束，数据保全；样本 fixture 缺 admin 账本
  导致收尾 migrate 报已存在，属生成器缺口）。④ **发版准备 5.1.0**：版本号 8 处同步、CHANGELOG `[Unreleased]` 重写。
  ⑤ 验证：后端全量 pytest 通过（1 例 xdist 时序抖动，隔离复跑通过）；文档事实 33 条全绿；`makemigrations --check` 无漂移；
  跨仓一致性 fast 档全绿；client 与 E2E 结果见本批收口记录。

## 一、近期待办（2026-10 ~ 2026-11）

| # | 事项 | 验收 / 触发口径 |
|---|---|---|
| 1 | ~~工作区改动复核入库~~ | **已完成（2026-10-09）**：server `35d8e0dc` / `45c3c8a8` + installer `3348910` 入库并推送；门禁全量复验通过 |
| 2 | ~~F6 容器化测试验收终判~~ | **已完成（2026-10-09）：通过（达标）**——时长 ✅ + 9 个红 run 全部分诊收敛（零真库基建故障）；字面「连续 2 周绿」余窗顺延至 10-21 观察；处置方案（回退 sqlite）不适用 |
| 3 | ~~T5 Renovate 验收~~ | **已完成（2026-10-16）**：修 `renovatebot/github-action@v41` → `v46.3.8`（该 action 无 major tag，此前 workflow 从未成功运行过），两仓 `gh workflow run renovate.yml` 均 success，且已实际开出 PR（`renovate/pypi-pyjwt-vulnerability`） |
| 4 | T6 SLO 校准 | 数据成熟（满 3 个月）即校准回填 `docs/metrics.md` |
| 5 | ~~5.0 端到端升级演练（4.2.5 实例 → 5.0）~~ | **已完成（2026-10-17）**：虚拟机以 4.2.5 库跑九项验收全通过（导出 → 清库重建 → 回灌 → 计数/关联/附件/旧密码/幂等 → `upgrade_check`=up-to-date + health 四项 true）。**结论 = 切分前旧库原地升级不可行**，当时路径为清库重建 + 回灌（手册 `docs/ops/upgrade-4x-to-5x.md`）；方向已由 #8 改写。**同轮修复升级通道三处缺陷**（installer：镜像 tag 带 `v` → `manifest unknown`、备份开关缺 `${VAR:-}` 缺省、基线门禁误判）+ PG 大版本数据目录迁移。 |
| 6 | ~~文档站死链与口径守护补强~~ | **已完成（2026-10-17）**：新增 `scripts/check_docs_site_links.py`（锚点级 + 跨仓路径引用校验，进 docs CI），抓出并修复 8 处锚点死链；升级门槛串纳入事实门禁（+3 条）。 |
| 7 | ~~回灌链路端到端集成测试~~ | **已取消（2026-10-17，用户决策）**：回灌路径对二开损失面过大（旧迁移引用须人工改写、表文件不搬、审批/表单/数据集/日志/任务/PAT 不在搬运面内），转 #8；回灌保留为逃生舱。 |
| 8 | **真·原地升级立项与分批实施** | **已立项（2026-10-17）**：决策 [ADR-094](../adr/ADR-094-inplace-upgrade-for-legacy-libraries.md) + 方案 [原地升级立项与方案-2026.10.md](原地升级立项与方案-2026.10.md)。**第一~四批已交付**。**2026-12-05 复核**：口径归并至 [ADR-103](../adr/ADR-103-migration-baseline-rebuild-and-upgrade-paths.md)——**4.2.5 原地升级保留**（以 `upgrade_check=legacy-inplace-capable` 为前提；重建基线后的样本库实测通过），`upgrade_ledger` 认领路径退役；**5.0.0 ~ 5.0.2 存量库已支持原地升级**（同批交付：对齐器补做补列 / 补表 / 删旧列 / 删旧唯一约束 / 安全扩宽 / 补字段级索引与外键 / 账本重写，`upgrade_check` 判 `legacy-inplace-capable`，安装器复用既有对齐链路；真实 v5.0.2 结构样本库实测：对齐后列 / 索引 / 约束与全新安装 0 差异、数据与主键保留、`migrate` 无待应用、`post_upgrade` 完成；回归 `TestPostSplitAlignment`）；清库重建 + 回灌降为逃生舱 |
| 9 | ~~应用级种子拆分（五批次）~~ | **已交付（2026-10-17）**：种子按 app 落 `<app>/seeds/`（平台层保留 `loadjson/`），12 个 manifest 自声明依赖与归属；`load_init_json --list/--check/--apps` + `seed_split` + `dump_init_json --split-apps`；角色授权改声明式 grants 并集（破除 loaddata m2m 覆盖清零）；决策 [ADR-095](../adr/ADR-095-per-app-seed-layering.md)，执行记录见 [执行计划](应用级种子拆分执行计划-2026.10.md) |
| 10 | ~~前端框架一致性收敛（表单字段元数据化 + 弹窗全屏按钮体验缺口）~~ | **已完成（2026-10-18）**：调查、迁移与验证证据见 方案（历史文档已清理） §九。① ReDialog 全屏按钮默认渲染；② `check-handwritten-forms.mjs` 门禁 + 豁免登记进 CI；③ post / tag / login-policy / subscription / mcp / api-app / screen / approval-rule 八页迁至元数据表单（混合形态用字段渲染器或扩展字段）；④ 选型判定写入 component-handbook §六；⑤ 顺带修 `headerRenderer` DOM 泄漏、`time` 协议、`tag.color` 类型、MCP `pk` 只读、`formProps.rules` 整块覆盖；⑥ 最大化态强制显示还原按钮（`lay-tag/index.vue`，避免进入最大化后无可见出口）。数据集/报表因联动列维持豁免。验证：vitest 2312、后端 103 passed、E2E 双浏览器 60+（含 `tag-bar` 最大化还原 6 例） |
| 11 | **下一版本 5.1.0 发布（升级口径已收敛）** | 版本号已同步（5.1.0，8 处）、CHANGELOG `[Unreleased]` 已重写；待（用户明确指示前不做推送 / 发版）：dev → main 合并（两仓 main 与 dev 最后同步在 11-02）、目标机干净安装与升级实测（**4.2.5 与 5.0.x 两条原地升级路径都要跑**）、按 server·client → web → docs → installer 顺序出镜像与阿里云同步。**发布说明置顶：4.2.5 与 5.0.0 ~ 5.0.2 均可原地升级（数据保留）；仅无法自动对齐的库才清库重建 + 回灌（非无损）** |
| 12 | **4.2.5 旧镜像回填 + 目标机旧库升级复跑** | **已登记（2026-10-23）**：`postgres:16.8` / `redis:7.4.3` 已入 `xadmin-installer/utils/base-images.yml`；待 push 触发 `sync-base-image-mirror` + `gh workflow run sync-image-mirror.yml -f version=4.2.5` 补 `xadmin-web`，再目标机 `./xadmin.sh upgrade v<version>` 复跑，验收 `upgrade_check=up-to-date`、健康全 true、数据保留。**2026-12-05 复核**：4.2.5 原地路径已在重建基线上用样本库复验通过（见 #8），目标机复跑仍待执行 |
| 13 | ~~R5 首屏 LCP 靶心优化~~ | **✅ 已完成（2026-10-23）**：welcome 生产口径 LCP **792 → 244 ms（-69%）**、CLS 0.0095 → 0.0088–0.0095、FCP/TBT 持平；改动 = 移除欢迎卡片入场动画 + 活跃用户卡预占位；证据见 `xadmin-client/docs/perf-firstscreen.md` §六 |
| 14 | **双篇审查整改批次（2026-10-28，代码修复完成，全量验收已跑）** | P0 5 → B 篇立即/次周 → A 篇 P1 47 编号（含版本化 2 项补测试）→ B 篇 P1 34；月度/结构性 16 项顺延，P2 backlog 按域归组。批次状态已归档；验收口径 = 每项带测试 + 门禁全绿 + 后端改动 E2E fresh |
| 15 | **双篇审查第二轮整改（2026-10-29，已全量收口）** | A 篇 P0×1 / P1×1 / P2×6 + B 篇 P2×15 + FE-SET-01 及候选池已修复；重点为 DS-P0-01 数据掩码、KRN-P1-01 任务字段权限；单测/门禁/E2E `smoke:fresh` 全绿。结构性决策见 [ADR-099](../adr/ADR-099-http-only-refresh-token.md) / [ADR-100](../adr/ADR-100-review-retained-decisions.md) |
| 16 | **main 与 dev 同步（夜间 E2E 恢复）** | 两仓 `main` 与 `dev` 的最后同步均在 11-02；client 夜间 E2E 在 main 上自 11-28 起连续 7 次失败（视觉基线 7 条漂移：main 的基线停在 10-14，dev 已在 11-06 更新；全量作业另有一条失败，明细需登录 gh 查看）。处置：合并 `dev → main` 后复跑夜间；E2E 稳定性观察期从合并后重新起算（最近一次有记录的一次通过率 92.5%，目标 99%） |
| 17 | **安全依赖跟进（2026-12-05，工作区已完成）** | Django 6.0.11 / tornado 6.6.2 / dompurify 3.5.1 / vue-i18n 11.4.25；剩余 `i18next` 传递依赖登记接受项（`asvs-mapping.md`）；随 5.1.0 一并出镜像 |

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
| 宽泛异常吞噬（`except Exception`） | 余量只减不增（存量已治理 36+ 处） | 随改动面清理 + code review |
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
| `system/utils/platform` 工具 vs 服务边界 | 命名分区已登记 + 代表模块已迁 services；全量重构登记滚动 |

**另行立项已销项（2026-12-06）**：前端模块环已清零（`check-module-cycles.mjs` 报 0 环），无需另立项。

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
