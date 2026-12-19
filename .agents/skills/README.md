# xadmin AI 编程 skills

面向所有 AI 编码代理（不绑定具体工具或厂商）的**工作区级施工规范**。它把根 `AGENTS.md` / 子仓 `AGENTS.md`、施工手册、门禁与运维文档组织成可发现、可路由、可验证的 skill，让不同 agent 在 xadmin 里按同一套流程工作。

## 目录与同步模型

- **规范源（随仓库版本化）**：`xadmin-server/.agents/skills/`。只改这里，不改生成物。
- **工作区镜像（生成物）**：工作区根 `.agents/skills/`，供从工作区根启动的 agent 自动发现。根目录不在任何 git 仓库内，镜像由脚本生成，不手工编辑、不提交。
- 生成/校验入口（工作区根执行）：

```bash
python3 xadmin-server/scripts/check_ai_skills.py --sync   # 从规范源重建工作区镜像
python3 xadmin-server/scripts/check_ai_skills.py          # 校验规范源 + 镜像（CI/门禁）
```

若某个 agent 只能从子仓目录启动、无法发现工作区根 `.agents/skills/`，显式让它加载规范源 `xadmin-server/.agents/skills/<name>/SKILL.md`，或在加载时说明工作区根路径。规范源在服务端单仓检出下也自洽可用。

## 技能目录

| skill | 何时加载 | 边界 / 不负责 |
|---|---|---|
| [`xadmin-dev`](xadmin-dev/SKILL.md) | **任何代码改动的总入口**：任务不清、跨域、需要规划与验收时先加载 | 管路由、范围、验证与报告；不替代专项细则 |
| [`xadmin-backend-dev`](xadmin-backend-dev/SKILL.md) | Django / DRF / ViewSet / 权限 / 种子 / 迁移 / Celery / 后端测试 | 前端实现交 `xadmin-frontend-dev`；发布交 `xadmin-release` |
| [`xadmin-frontend-dev`](xadmin-frontend-dev/SKILL.md) | Vue 3 页面 / 组件 / 弹层 / hook / 路由 / 样式 / i18n / E2E | 后端接口与契约真源交 `xadmin-backend-dev` |
| [`xadmin-plugin-dev`](xadmin-plugin-dev/SKILL.md) | 不改宿主的插件 / runtime 扩展：扩展原语、脚手架、权限沙箱、打包安装与热更新 | 内建宿主改动交 `xadmin-backend-dev` / `xadmin-frontend-dev`；发布交 `xadmin-release` |
| [`xadmin-release`](xadmin-release/SKILL.md) | 平台版本 `vX.Y.Z`、五仓镜像/Release 顺序、平台发布门禁与补救 | 包级发布交下方三个 release skill；真实部署/升级验证交 `xadmin-deploy`；故障交 `xadmin-troubleshoot` |
| [`xadmin-pypi-release`](xadmin-pypi-release/SKILL.md) | PyPI 兼容 index：`xadmin-common`、`xadmin-devtools`、`xadmin-cli`、`xadmin-io` 独立版本与专属 tag 发布 | 平台镜像交 `xadmin-release`；npm 交 `xadmin-npm-release`；真实安装/升级交 `xadmin-deploy` |
| [`xadmin-npm-release`](xadmin-npm-release/SKILL.md) | npm：`@xadmin-io/sdk`（`npm-sdk-v*`）、`@xadmin-io/cli`（`npm-cli-v*`）发布、provenance 与干净安装 | 平台镜像交 `xadmin-release`；不擅自发版；真实部署交 `xadmin-deploy` |
| [`xadmin-installer-release`](xadmin-installer-release/SKILL.md) | 安装器 release tarball + `.md5`、`static.env` 注入、基础镜像与安装器镜像同步/补跑 | 平台五仓总序交 `xadmin-release`；真实机器安装/升级/回滚交 `xadmin-deploy` |
| [`xadmin-deploy`](xadmin-deploy/SKILL.md) | 本地起栈、生产部署、升级、回滚、备份恢复、HTTPS/Docker 运维 | 发布物构建/发布链交 `xadmin-release` |
| [`xadmin-troubleshoot`](xadmin-troubleshoot/SKILL.md) | 故障、回归、静默失效、E2E 抖动、环境/数据/权限异常 | 修复回到开发 skill；发布/安装链路排障交叉运维 skill |
| [`xadmin-code-review-startup`](xadmin-code-review-startup/SKILL.md) | 只读启动审查、跨仓库现状盘点、按协议产出审查报告 | 专用审查启动协议；不修改待审代码 |

**默认顺序**：不确定时先 `xadmin-dev`，它负责路由到专项 skill；不要同时堆叠多个重叠 skill。所有 skill 最终以根与子仓 `AGENTS.md`、代码与可复现命令为准。

## 通用约定

- 所有内容用工作区相对路径（如 `xadmin-server/docs/...`），不写个人绝对路径、不绑定工具名或斜杠命令。
- 触发条件与边界写在 YAML `description` 的同一行；正文用一级标题与可扫描的小节。
- 不在 skill 中复制大段易过期手册；给权威文档入口、关键硬门禁、停止条件与证据口径。
- skill 是规范，不是免检通道：不能跳过测试、提交、安全与破坏性操作规则；未验证必须明说。

## 新增 / 修改 skill

1. 在规范源新建 `xadmin-server/.agents/skills/<xadmin-*>/SKILL.md`（目录名与 `name` 一致、小写 kebab-case），长材料放同目录 `references/`，可执行辅助放 `scripts/`。
2. frontmatter 仅用单行 `name:` 与单行 `description:`；description 写清触发场景（含 `Use when` 或 `Use for`）与边界。
3. 同步更新本 README 的目录与 `xadmin-server/scripts/check_ai_skills.py` 的 `CORE_SKILLS`（仅新增核心 skill 时），并补充守护测试。
4. 运行 `python3 xadmin-server/scripts/check_ai_skills.py --sync` 重建镜像，再运行不带 `--sync` 的校验。
5. 相关门禁：`python3 xadmin-server/scripts/check_ai_skills.py`（已接入 `lint.yml` 与 `workspace_health --tier fast`）；文档与背景入口见根 `AGENTS.md`、`xadmin-server/docs/ai-dev-playbook.md`。

## 与现有文档的关系

- **不是规则的第二来源**：与 `AGENTS.md` 冲突时以规则原文和代码为准，并回写过时处。
- 任务级权威入口仍是 `xadmin-server/docs/ai-dev-playbook.md`；全部门禁索引是 `xadmin-server/docs/ci-gates.md`；**全部发布通道的唯一矩阵**是 `xadmin-server/docs/ops/release-channels.md`（版本线、tag、触发、产物、顺序、凭据入口与防遗漏门禁），五仓 `AGENTS.md` 各维护一张「本仓发布通道事实卡」并链接该矩阵。
- 发版总控先读 `xadmin-release`，再按包/交付通道进入 `xadmin-pypi-release`、`xadmin-npm-release`、`xadmin-installer-release`；真实安装/升级/回滚始终由 `xadmin-deploy` 执行。
- 旧工具专属技能目录已退役并由本目录替代，不再作为入口维护。
