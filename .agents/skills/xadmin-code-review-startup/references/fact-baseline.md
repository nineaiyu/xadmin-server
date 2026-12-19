# xadmin 事实底座锚点

> 仅用于审查启动时的**漂移比对与取证口径**，不作为审查结论。
> 本文件只保留稳定的来源与约束，不写死版本号、页面/组件/hooks/app 计数、活跃审查文档清单等易过期值；
> 需要数值时以 `scripts/collect_startup_facts.sh` 输出与下方权威源为准。代码与本文口径冲突时以代码为准；
> 审查期间不更新本文件，另开任务复核后再改来源或口径。

## 事实来源锚点（启动时实时读取）

| 项 | 权威来源 / 采集方式 | 口径 |
|----|--------------------|------|
| 工作区布局 | 目录结构：`xadmin-server/` 与 `xadmin-client/` | 工作区根不是 git 仓库；不要在工作区根执行 git；两仓分别记录 |
| 后端版本 | `xadmin-server/server/const.py` 的 `VERSION` | 脚本输出 `SERVER_VERSION`；根/仓 README 版本横幅可能滞后，不作为事实源 |
| 前端版本 | `xadmin-client/package.json` 的 `version` | 脚本输出 `CLIENT_VERSION`；不以文档或镜像 tag 反推 |
| 页面 `.vue` 计数 / 一级目录数 | 脚本 `VIEWS_VUE_COUNT` / `VIEWS_TOP_DIRS` | 统计 `xadmin-client/src/views/`；不写死期望值 |
| 组件条目数 | 脚本 `COMPONENT_ENTRY_COUNT` | 统计 `xadmin-client/src/components/` 一级条目，排除 `__tests__` / `README.md` / `overlay` |
| hooks 文件数 | 脚本 `HOOKS_FILE_COUNT` | 统计 `xadmin-client/src/hooks/` 文件数 |
| 后端 app 数与清单 | 脚本 `SERVER_APP_COUNT` / `SERVER_APPS` | 顶层 `apps.py`（深度 2），排除 `packages` / `tests` / `examples` |
| 活跃审查文档 / 目标存在性 | 脚本 `ACTIVE_REVIEW_DOCS` / `ACTIVE_REVIEW_DOC_FILES` / `TARGET_A` / `TARGET_B` | 运行态，不写入本文件；目标命名见下 |
| 规则与索引 | `AGENTS.md`、`xadmin-server/AGENTS.md`、`xadmin-client/AGENTS.md`、`xadmin-server/docs/README.md`、`xadmin-server/docs/ci-gates.md`、`xadmin-server/docs/plans/README.md` | 启动时按 SKILL.md 顺序读；门禁清单以 `docs/ci-gates.md` 为准 |
| 清理去向 | `xadmin-server/docs/plans/README.md` 末尾「已清理文档与去向」 | 启动时实时读取；历史日期与份数不写死在本文件 |

## 稳定约束锚点（不随版本变化）

- 审查范围：仅 `xadmin-server/` + `xadmin-client/` 双仓只读审查；默认 A 篇优先、单会话串行，A 篇落盘并完成收尾自检后才开 B 篇。
- 工作区根不是 git 仓库；两仓未提交改动只记录、不归属、不修改。
- 审查文档是临时工作产物：不提交 git、不参与 `check_doc_size.py` 的 40KB 限制、不因体积强制拆 part；按批次/主题自然拆分只为续跑，不为体积门禁拆分或压缩。
- 行数门禁（业务代码/脚本，不针对审查文档）：单文件 ≤ 500 行、单函数 ≤ 100 有效代码行（剔除空行、纯注释行与 docstring）；以根与两仓 `AGENTS.md` 的现行条款为准。
- 权限点是数据、契约真源在 `xadmin-server/docs/schema/`、i18n 词条 zh/en 对称、不改已发布迁移等长期约定，以根与两仓 `AGENTS.md` 为准，本文件不复制易变细则。
- 审查结束清理：先确认结论已收敛到长期台账（`xadmin-server/docs/plans/DEV-TASKS.md`、ADR 等）或已写交接块，再 `mv` 到工作区 `_delete/<YYYY-MM-DD>-code-review-cleanup/`，不 `rm`。

## 目标文档命名

- A 篇（全栈功能审查）：`xadmin-server/docs/plans/code-review-fullstack-<YYYY-MM-DD>.md`
- B 篇（前端专项审查）：`xadmin-server/docs/plans/code-review-frontend-<YYYY-MM-DD>.md`
- 用户或审查提示词指定路径时，以指定路径为准；日期默认执行日（脚本 `DATE`，可用 `--date` 指定）。

## 手工复核命令

`scripts/collect_startup_facts.sh` 不可用时，在工作区根执行：

```bash
printf 'server_head='; git -C xadmin-server rev-parse --short HEAD
printf 'server_dirty='; git -C xadmin-server status --short | wc -l
printf 'client_head='; git -C xadmin-client rev-parse --short HEAD
printf 'client_dirty='; git -C xadmin-client status --short | wc -l
sed -n 's/^VERSION = "\(.*\)"$/\1/p' xadmin-server/server/const.py
node -p "require('./xadmin-client/package.json').version"
find xadmin-client/src/views -type f -name '*.vue' | wc -l
find xadmin-client/src/views -mindepth 1 -maxdepth 1 -type d | wc -l
find xadmin-client/src/components -mindepth 1 -maxdepth 1 ! -name '__tests__' ! -name 'README.md' ! -name 'overlay' | wc -l
find xadmin-client/src/hooks -type f | wc -l
find xadmin-server -mindepth 2 -maxdepth 2 -name 'apps.py' \
  -not -path '*/packages/*' -not -path '*/tests/*' -not -path '*/examples/*' | sort
find xadmin-server/docs/plans -maxdepth 1 -type f -name 'code-review-*' | sort
```

不要在工作区根执行 git；工作区根不是 git 仓库。

## 漂移记录口径

- 逐项记录：字段、基线值、当前值、来源；
- 审查提示词给出具体事实底座数值时，优先与其逐项对照；未给出数值时按本文件来源实时读取脚本输出与当前代码，不把历史快照当当前事实；
- 代码为准；不为了对齐基线修改代码或本文件；
- 漂移数量写入启动状态卡，详细差异在第一批落盘时写入审查文档。
