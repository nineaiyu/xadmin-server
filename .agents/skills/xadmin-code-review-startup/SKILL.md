---
name: xadmin-code-review-startup
description: 启动或续跑 xadmin 双仓（xadmin-server / xadmin-client）只读代码审查时加载本技能：读取规则与文档索引、只读采集 git 基线与未提交改动、判定目标审查文档为续跑或新建、核对事实来源锚点并只输出固定字段的启动状态卡。Use when 用户要求开始或继续 xadmin 双仓只读代码审查、粘贴审查提示词要求按启动约定执行，或需要判断审查文档续跑/新建时；边界：只覆盖启动检查与状态卡，不替代审查提示词的审查口径、检查清单与完成判据，不修改业务代码或他人改动。
---

# xadmin 代码审查启动协议

## 适用场景

- 用户要求开始或继续 xadmin 双仓（`xadmin-server/` + `xadmin-client/`）的只读代码审查；
- 用户粘贴长篇审查提示词，要求按其中的启动约定执行；
- 需要判断审查文档是「续跑」还是「新建」，或需要输出启动状态卡。

本 Skill 只覆盖启动检查与状态卡，不替代审查提示词的审查口径、检查清单与完成判据。

## 目录与加载

- **规范源（canonical）**：`xadmin-server/.agents/skills/xadmin-code-review-startup/`，随 `xadmin-server` 仓库版本化；本目录下 `SKILL.md`、`references/fact-baseline.md`、`scripts/collect_startup_facts.sh` 三件套是唯一可编辑源。
- **工作区根镜像**：`.agents/skills/xadmin-code-review-startup/`，由 `python xadmin-server/scripts/check_ai_skills.py --sync` 从规范源生成，内容一致、只读；不要直接编辑镜像。
- **加载方式**：在支持技能目录的 AI agent 中加载或切换到 `xadmin-code-review-startup`；本 Skill 不绑定任何具体工具的命令语法、斜杠命令或专属目录。
- 镜像生成属于维护动作，不在只读的审查启动阶段执行；发现镜像缺失、漂移，或工作区 / 仓库缺失时，报告环境未满足，不自行改写镜像。
- 规范源随 `xadmin-server` 仓库版本化：单独打开 `xadmin-server` 时直接可见；以整个工作区为根启动时经工作区根镜像可见。工作区根不是 git 仓库，镜像不随任一子仓提交。

## 硬约束

1. **启动阶段零写入**：只读。唯一允许的后续写入是审查文档本身；如需索引行，按提示词在 `xadmin-server/docs/plans/README.md` 追加一行，并在清理时移除。不改业务代码、配置、种子、迁移、测试；不提交 git；不重启容器；不跑构建、安装、迁移、种子或开发服务器；采集脚本只读。
2. **首条回复只输出状态卡**：不写审查结论、不开始读业务文件。读规则、索引、审查文档与运行事实采集脚本是允许的。
3. **一次只推进一个批次**：1 个后端 app 或 3~5 个页面；每批结束立即落盘，再开下一批。
4. **全量阅读是硬约束**：读不完就标「未审」并写交接块；禁止抽样、按比例外推、用 grep 命中代替通读、用子代理摘要代替主审阅读，禁止推断未读内容。子代理只用于只读定位/取证，其路径与行号必须由主审打开原文复核。
5. **代码是事实源**：审查提示词、文档、种子与代码冲突时以代码为准，记录「提示词事实漂移」，不擅自改审查口径。
6. **工作区根不是 git 仓库**：不要在工作区根执行 git 命令；两仓分别记录。
7. **未提交改动只记录**：可能是用户其他窗口的工作，不修改、不归属。
8. **单写者**：同一目标文档只允许一个审查会话写入；发现目标文档刚被其他会话创建或修改时，先报告并等待用户确认，不并发写。
9. **审查文档不受 40KB 限制**：审查文档是临时工作产物，不提交 git、不参与 `check_doc_size.py` 的单篇 40KB 限制、不因体积强制拆 part；按批次/主题自然拆分只为续跑。审查提示词中的「单篇 ≤40KB / 超限拆 part」要求以本条为准。临时文档若触发文档门禁的体积或索引告警，记录为「临时产物预期告警」，不为此压缩内容；门禁结论以提交面为准。
10. **信息不足先提问**：环境、路径、续跑判定、审查范围或验收口径不明确时，先向用户确认；不猜测需求、不擅自开始审查或写文档。

## 启动流程

### 1. 读规则与索引

按顺序读取：

- 工作区根 `AGENTS.md`；
- `xadmin-server/AGENTS.md`、`xadmin-client/AGENTS.md`；
- `xadmin-server/docs/README.md`、`xadmin-server/docs/ci-gates.md`、`xadmin-server/docs/plans/README.md`；
- `xadmin-client/docs/README.md`、`xadmin-client/e2e/README.md`（只作对照，不要求跑 E2E）。

不要在本步读业务源码或页面文件。

### 2. 运行事实采集脚本

在工作区根执行（规范源路径；也可换成工作区根镜像下的同路径脚本）：

```bash
bash xadmin-server/.agents/skills/xadmin-code-review-startup/scripts/collect_startup_facts.sh --workspace .
```

- 脚本靠 `--workspace` / `XADMIN_WORKSPACE` / 当前目录定位工作区，不依赖 skill 自身所在路径或工具专属目录，规范源与镜像路径都可直接运行。
- 若当前目录不是工作区根，把 `--workspace` 指向实际工作区根；支持 `--date YYYY-MM-DD` 指定目标文档日期，默认当天。
- 脚本只读、不写工作区，输出稳定 `KEY=VALUE`：`WORKSPACE`、`DATE`、`WORKSPACE_GIT`、`SERVER_HEAD`、`SERVER_DIRTY_COUNT`、`CLIENT_HEAD`、`CLIENT_DIRTY_COUNT`、`SERVER_VERSION`、`CLIENT_VERSION`、`VIEWS_VUE_COUNT`、`VIEWS_TOP_DIRS`、`COMPONENT_ENTRY_COUNT`、`HOOKS_FILE_COUNT`、`SERVER_APP_COUNT`、`SERVER_APPS`、`ACTIVE_REVIEW_DOCS`、`ACTIVE_REVIEW_DOC_FILES`、`TARGET_A`、`TARGET_A_PATH`、`TARGET_B`、`TARGET_B_PATH`。
- 若脚本不可用或非 0 退出：读 stderr，按 `references/fact-baseline.md` 中的手工命令采集，并在状态卡「事实漂移」中注明「脚本未使用」；仍不可用则报告环境未满足。

### 3. 判定目标审查文档

默认命名（以执行日为准）：

- A 篇（全栈功能审查）：`xadmin-server/docs/plans/code-review-fullstack-<YYYY-MM-DD>.md`
- B 篇（前端专项审查）：`xadmin-server/docs/plans/code-review-frontend-<YYYY-MM-DD>.md`

用户或审查提示词指定了路径时，以指定路径为准。活跃审查文档属运行态，以脚本输出的 `ACTIVE_REVIEW_DOCS` / `ACTIVE_REVIEW_DOC_FILES` 为准，不预设一定为空或一定存在。

**若目标文档存在（续跑）**：

- 读进度表、批次日志、发现登记簿与「未验证事项」；
- 存在多个 part 时先读主篇的 part 索引；
- 从第一个未完成项继续，不重审、不覆盖已完成章节；
- 若全部完成，状态卡写「已完成：全部」「下一批：无（待用户指令）」。

**若目标文档不存在（新建）**：

- 扫描 `xadmin-server/docs/plans/code-review-*` 是否有可续跑的活跃文档；
- 读 `xadmin-server/docs/plans/README.md` 末尾的清理去向，确认旧审查快照是否已归档；
- 无续跑基线时标记「不存在，新建」；
- 本回复不创建骨架；等用户确认开始后，在第一批创建骨架、进度表、发现登记簿与三张清单。

存在其他日期的活跃审查文档且用户未明确要求续跑时，不要擅自复用；按执行日新建并说明发现的旧文档。

### 4. 对照事实底座

优先对照审查提示词的事实底座章节（节号以提示词实际声明为准）；提示词未提供时对照 `references/fact-baseline.md` 的来源锚点与约束。以脚本输出和当前代码核对提示词或基线给出的数值。

逐项比较脚本输出与基线值，记录每一条漂移：字段、基线值、当前值、来源。审查期间不更新基线；需要更新时另开任务。代码与基线冲突时以代码为准。提示词与基线均未给出固定数值时，状态卡「事实漂移」写「无（以脚本输出为准）」。

### 5. 输出状态卡

本条回复只输出下面这张卡，不附加审查结论或计划正文：

```text
【启动状态】
当前篇：A / B
目标文档：<路径>（存在，续跑 / 不存在，新建）
基线：server <sha> / client <sha>
未提交改动：server <n> 项 / client <n> 项（只记录，不归属）
已完成：<批次/章节>
下一批：<app 或 页面组>
事实漂移：无 / <n> 条（对照提示词事实底座或 references/fact-baseline.md）
上下文策略：本批预计 <n> 文件 / <n> 行；不足则在批次边界停止
```

字段口径：

- 「当前篇」默认 A；用户明确只做 B 时写 B。
- 「目标文档」写实际路径与存在性判断。
- 「基线」写两仓短 SHA；git 不可用时写 `unknown`。
- 「已完成」写已落盘的批次/章节；尚未开始时写「无（待启动）」；已全部完成时写「全部」。
- 「下一批」写一个 app 或一组 3~5 个页面；全部完成时写「无（待用户指令）」。
- 「事实漂移」只写数量与对照源；详细差异在第一批落盘时写入审查文档。
- 「上下文策略」给出本批预计文件数/行数；上下文不足 20% 时在批次边界停止。

## 批次推进

用户确认开始后：

1. 新建文档骨架、进度表、发现登记簿；
2. 建三张清单：页面清单、后端 app 清单、链路映射表；
3. 从第一个子域开始，按 1 个 app 或 3~5 个页面分批；
4. 每批结束立即写文档、更新进度、自检，再开下一批；
5. A 篇落盘并完成收尾自检（按审查提示词的核数脚本与完成判据）后，才开 B 篇；B 篇开始先读 A 文档并引用其编号；
6. 上下文不足或无法读完时，停在批次边界，写交接块：未读文件、未验证事项、下一批范围；不硬撑、不抽样、不推断未读内容。

## 审查文档清理

审查结束（A/B 均完成或用户叫停）后：

1. 先确认审查结论已收敛到长期台账（`xadmin-server/docs/plans/DEV-TASKS.md`、ADR 等）或已写交接块；未收敛的结论先交接，不直接删。
2. 按工作区规则把审查文档 `mv` 到工作区 `_delete/<YYYY-MM-DD>-code-review-cleanup/`，不要 `rm`。
3. 若在 `xadmin-server/docs/plans/README.md` 加过索引行，一并删除；临时文档不长期保留。
4. 不把审查文档提交 git；不为了通过文档体积门禁而拆分或压缩临时文档。

## 异常处理

- **工作区或仓库缺失**：停止，报告环境未满足；不猜测路径。
- **git 不可用**：两仓 HEAD / 未提交数写 `unknown`，继续其他检查；不在工作区根执行 git。
- **目标文档存在但无进度表**：报告不一致，不覆盖；请用户决定按新建处理还是修复后再续跑。
- **脚本非 0 退出**：读 stderr，改用 `references/fact-baseline.md` 中的手工命令；仍不可用则报告环境未满足。
- **计数与基线不一致**：记为事实漂移，以代码为准；不为对齐基线去改代码或文档。
- **目标文档同名冲突**：按执行日新建；旧文档保留，不覆盖。
- **信息不足或口径歧义**：先向用户提问确认，不猜测、不擅自落盘。

## 资源

- `scripts/collect_startup_facts.sh`：只读采集两仓基线、版本、页面/组件/hooks/app 计数、活跃审查文档与目标文档存在性；输出稳定 `KEY=VALUE`；`--workspace` / `--date` 参数见脚本 `--help`。
- `references/fact-baseline.md`：事实来源锚点、稳定约束锚点、目标文档命名、手工复核命令与漂移记录口径；不固化易过期版本号与计数，数值以脚本输出和权威源为准。
