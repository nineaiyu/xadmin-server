---
name: xadmin-dev
description: xadmin 全部代码改动的总路由与通用施工纪律：开工先读规则链、核对现场并限定改动面，再按任务切换后端/前端/插件/发版/部署/排障/启动审查专项 skill，收尾按验证矩阵提交真实证据。Use when 任何 xadmin 代码改动、修 bug、加功能、重构、配置或文档同步，也包括不确定该用哪个 skill 的时候。边界：只负责分流、流程约束与完成判据；具体施工细节交给对应专项 skill，平台发版/包发布/部署/纯运维排障直接加载对应 release、`xadmin-deploy` 或 `xadmin-troubleshoot`。
---

# xadmin 开发总路由

这是 xadmin 多仓工作区的**唯一总入口**。目标不是“尽快写出代码”，而是让改动一次满足项目约定：
范围不越界、规则先对齐、联动面不漏、验证证据真实。专项 skill 是细则，本 skill 是流程与路由。

## 1. 规则优先级与必读链

规则冲突时按此优先级执行：**用户当前指令 > 子仓库 `AGENTS.md` > 工作区根 `AGENTS.md` > 专项 skill / 手册**。
文档与代码冲突时，以**当前代码、配置与可复现命令**为准，并把过时内容回写相应文档。

开工按顺序读取，缺一不可：

1. 工作区根 `AGENTS.md`：布局、版本事实源、通用门禁、安全禁区、验证与发布口径。
2. 目标子仓 `AGENTS.md`（可能同时涉及 `xadmin-server/` 与 `xadmin-client/`）：本仓命令、红线与测试纪律。
3. 本次任务对应的权威文档：先在 `xadmin-server/docs/ai-dev-playbook.md` 找到任务类型，再进入其指定的架构/指南文档；不要凭记忆写命令或字段。
4. 同域现有实现：先查 recipes、组件手册、工具函数、同类 ViewSet / 页面 / hook / 脚本；**没查现成实现就新建 = 返工**。
5. 当前 git 现场：`git -C <repo> status --short` 与 `git -C <repo> diff --stat`。工作区根不是 git 仓库，禁止在工作区根跑裸 git；多窗口共存的未提交改动不是你的，不回滚、不 stash、不覆盖、不误暂存。

若任务跨仓，逐仓读取规则；若上下文被压缩、切换模型或隔了很久继续，先重新核对规则与当前 diff，不凭摘要猜文件状态。

## 2. 专项 skill 路由

| 场景 | 先加载 | 职责边界 |
|---|---|---|
| 任何代码改动、任务不清、要规划流程 | 本 skill `xadmin-dev` | 路由、范围、验证计划与最终报告 |
| 后端接口 / ViewSet / 模型 / 迁移 / 种子 / 权限 / Celery / 后端测试 | `xadmin-backend-dev` | 后端施工与后端门禁；涉及前端联动时同时看前端 skill |
| 前端页面 / 组件 / 弹层 / hook / 路由 / i18n / 样式 / E2E | `xadmin-frontend-dev` | 前端施工与前端门禁；契约变更先经后端 skill |
| 二开插件 / runtime 扩展 / 扩展点贡献 / `xadmin package` / `xadmin runtime` | `xadmin-plugin-dev` | 插件原语选型、脚手架、权限沙箱与打包安装；内建宿主改动仍归后端/前端 |
| 平台版本同步、`vX.Y.Z` 打 tag、五仓镜像/Release 顺序、发布补救 | `xadmin-release` | 平台主轴总控；包级发布、真实装机/升级验证交给对应 skill |
| PyPI 兼容 index 发布（common / devtools / cli / io） | `xadmin-pypi-release` | 独立版本、专属 tag、依赖顺序、干净 venv 复核；平台镜像不归它 |
| npm 发布（@xadmin-io/sdk、@xadmin-io/cli） | `xadmin-npm-release` | 独立版本、`npm-sdk-v*` / `npm-cli-v*`、provenance、干净安装复核 |
| 安装器 tarball + md5、static.env、基础镜像/installer 镜像同步与补跑 | `xadmin-installer-release` | 平台 tag 下的交付资产与镜像通道；真实安装升级交部署 skill |
| 本地起栈、生产部署、升级、回滚、备份恢复、日常运维 | `xadmin-deploy` | 把产物落到环境并验证可运行；发布构建不归这里 |
| 故障、回归、静默失效、E2E 抖动、环境/数据异常 | `xadmin-troubleshoot` | 证据驱动的分诊与最小复现；修复仍回到开发 skill |
| 代码审查 / 启动盘点 / 需要先建立只读审查现场 | `xadmin-code-review-startup` | 只读启动协议与审查资源；多轮审查按其输出卡执行 |

规则：**路由不是跳过规则链**。加载专项 skill 后仍先读该 skill 声明的权威文档。不要同时堆叠多个重叠 skill；只在跨域时按「主责施工 + 对方约束」并行参考。调用方式用当前 agent 自带的 skill 加载机制，本工作区不绑定任何特定厂商工具或斜杠命令。

## 3. 通用施工循环

1. **对齐需求与验收**：把用户目标转成可验证的完成判据（改什么、什么算过、不允许破坏什么）。如果存在歧义、需要改契约/权限模型、需新增依赖、范围明显超出任务、或多种方案取舍无依据，先停下来问用户；不要猜。
2. **勘现场**：读取相关实现、调用方、测试、种子、契约与文档；在仓库状态中区分自己的改动与他人改动。
3. **列改动面与验证计划**：动手前写下要改的文件面（后端 / 前端 / 种子 / 契约 / 测试 / 文档）和要跑的门禁。清单之外的文件不碰。
4. **按层序施工**：契约（`xadmin-server/docs/schema/` 等真源）→ 后端 → 前端（`pnpm sync:contract`）→ 权限 / 菜单种子 → 测试。先复现再修复；新增行为配守护用例。
5. **接入完整联动面**：接口要登记权限点；菜单/路由要菜单元数据；接口结构要契约；新增 `_()` 文案补译文；新增缓存键要登记；新增模块进装配清单；改种子要检查与复灌。专项 skill 会给具体清单。
6. **验证分级**：先定向测试，再按改动风险跑对应门禁；后端运行时代码要重载/重启后真实环境验证；涉及接口/元数据/权限按口径跑 E2E `*:fresh` 或说明为何不需要。详细门禁以 `xadmin-server/docs/ci-gates.md` 与子仓 `AGENTS.md` 为准。
7. **收尾复核**：逐项检查 diff、门禁结果、测试是否被弱化、是否漏文件/误加文件。超出范围或顺手改动要移除；不能移除的说明原因。
8. **报告证据**：只按事实汇报。

## 4. 所有改动都适用的硬约束

- **最小改动**：只改任务相关代码；不顺手重构、格式化、升级依赖或改无关文案。
- **不造平行机制**：优先复用现有基类、组件、hook、utils、处方与脚本；新增抽象要有第二个使用方，或写明不可替代的理由。
- **不伪造绿色**：不删测试、不跳门禁、不放宽断言、不通过重建库/重启掩盖问题。测试环境脏了按 `xadmin-server/ops/test_env_reset.sh` 或 `*:fresh` 变体处理。
- **不提交、不发布**：只有用户明确要求「提交 / commit / 发版」才执行 `git commit`、打 tag、推送或发布；否则只改工作区。
- **删除走回收站**：需要删除工作区文件时用 `mv` 移到工作区 `_delete/`（加日期后缀）；不 `rm -rf`，不动 `.codebuddy/` 与本地数据卷/备份目录。代码中的只读生成器清理只允许操作自己的受管镜像。
- **凭据不入仓**：真实口令、密钥、令牌不写进源码、种子、测试、截图或文档；凭据定义处遵循根 `AGENTS.md`。
- **版本只认事实源**：当前版本读 `xadmin-server/server/const.py` 的 `VERSION`（及相关同步面），不凭 README 横幅或记忆。
- **多 agent 协作**：共享文件系统，拆分任务时写入范围必须互斥；每个文件同一时间只有一个写者。整合者复查最终 diff 并跑相关验证，不能只收集子任务自报的“完成”。

## 5. 按改动面选择最低验证

| 改动面 | 最低验证（在对应仓库根执行；权威清单见门禁索引） |
|---|---|
| 纯文档 / skill / 索引 | 文档路径、索引、大小与相关专项门禁；本次用到的链接与命令逐条核对 |
| 前端单文件局部逻辑 / 样式 | 相关 vitest（若有）、目标页真实浏览器路径 + 截图；必要时 eslint / 相关 `pnpm check:<name>`；有接口/权限影响才升级到全链 |
| 前端接口 / 契约 / 路由 / 权限 / 全局组件 | `pnpm typecheck`、`pnpm lint`、`pnpm test:run`、相关 `check:*`（契约、i18n、菜单权限、组件、tables 等）与定向 E2E |
| 后端小范围逻辑 / 接口 | 相关 pytest；按改动面跑 ruff / mypy / 专项 `check_*.py`；重载服务后真实请求验证 |
| 后端模型 / 种子 / 权限 / 迁移 / 异步 | 对应迁移与种子检查、权限对账、任务 ack、缓存键等专项门禁；相关 pytest；真实环境复灌/重载后验证，并按口径跑 E2E `*:fresh` |
| 插件 / runtime 扩展 | 按 `xadmin-plugin-dev`：`package validate --deep`、`dev --once`、`runtime health`、`package list`、`doctor --plugin`、权限缺口 0、插件 pytest；改宿主插件内核再跑对应后端门禁 |
| 依赖 / 版本 / 发布物 | 按对应 `xadmin-release` / `xadmin-pypi-release` / `xadmin-npm-release` / `xadmin-installer-release` 与 `xadmin-deploy` 完整链路；不得只凭单元测试发布 |

常用入口（不要机械全跑；先按上表与 `ci-gates.md` 选）：

```bash
# 后端（xadmin-server 根）
uv run pytest <相关用例> -q
uv run ruff format --check . && uv run ruff check . && uv run mypy
python scripts/check_file_length.py && python scripts/check_function_length.py
python manage.py makemigrations --check --dry-run
python manage.py load_init_json --check
# 修改后端运行时代码后（开发栈）：
docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy

# 前端（xadmin-client 根）
pnpm typecheck && pnpm lint && pnpm test:run
# 按改动面追加，例如：pnpm check:i18n / check:contract / check:menu-permissions / check:tables

# 跨仓事实（工作区根，单仓缺失项会按规则 skip）
python3 xadmin-server/scripts/workspace_health.py --tier fast
```

约束：同一测试栈同一时间只跑一轮 pytest；E2E 定向 spec 用 `node scripts/e2e-run.mjs run <spec> --project=chromium`，不要用 `pnpm test:e2e -- <spec>`；涉及后端运行时代码必须用 `*:fresh` 变体。命令细节与例外以子仓 `AGENTS.md`、`xadmin-client/e2e/README.md`、`xadmin-server/docs/ai-dev-playbook.md` 为准。

## 6. 停止并升级给用户的条件

出现以下任一情况，停止扩大改动，汇报已知事实、已排除假设与可选方案，请用户决定：

- 需求或验收口径有歧义，继续只能靠猜；
- 需要改公共契约、权限模型、已发布迁移、数据模型方向，或改动范围明显超出任务；
- 需要新增依赖、外部服务、生产凭据、真实发布/安装/升级或不可逆数据操作；
- 需要覆盖/回滚/暂存他人的未提交改动；
- 关键验证环境不可用，且无法用等价证据替代；
- 同一问题多轮排查仍无进展，或修复会让测试/门禁变弱才能通过。

环境问题最多做有限次重试并记录边界；不要用“应该可以”“理论上通过”带过未验证部分。

## 7. 报告契约

最终报告用中文，简洁但必须有证据：

1. **结论**：完成了什么、是否达成验收；没有完成的部分直说。
2. **改动面**：按仓库列出关键文件与作用；注明是否涉及权限/契约/迁移/种子/发布物。
3. **验证证据**：给出实际执行的命令 + 关键输出（通过数/退出码/截图路径）；未执行的说明原因与风险。不要贴无关长日志。
4. **未验证 / 已知风险**：环境限制、跳过的门禁、需要用户执行的步骤。
5. **提交状态**：是否已 commit / push / tag / 发布；若用户未要求，明确写“未提交”。

复核用一句话自检：**范围是否只有任务相关改动？联动面是否同步？新增行为是否有守护？失败/未验证是否明说？** 四项有任一为否，就不算完成。
