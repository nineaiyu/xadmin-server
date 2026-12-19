---
name: xadmin-release
description: xadmin 平台版本发版总控：版本同步、平台 tag vX.Y.Z、五仓镜像与 Release 顺序、发布门禁、发布后核验与失败补救。Use when 用户明确要求平台发版/出包/打 tag/核查发布门禁或五仓镜像链路时。**边界：PyPI 包交 xadmin-pypi-release；npm 包交 xadmin-npm-release；安装器 tarball/基础镜像同步交 xadmin-installer-release；真实安装、升级、备份与回滚交 xadmin-deploy；现场故障定位交 xadmin-troubleshoot；本 skill 不擅自发版。**
---

# xadmin 平台发版与发布（release）

> 适用：平台版本 `vX.Y.Z` 的版本同步、门禁、tag 与五仓镜像/Release 列车。
> 本 skill 只做**平台主轴总控与发布通道分流**；各独立分发通道有专属 skill，避免把不同版本线混在一起。

## 一、适用与边界

- 适用：用户明确要求「平台发版 / 出包 / 发布 / 打 tag / 发布窗口 / 核查平台发布门禁」。
- 管：平台版本事实源同步、发版前门禁、发布台账、平台 `vX.Y.Z` tag 与 push、五仓镜像构建/同步顺序、发布后核验和补救。
- **不做 / 路由出去**：
  - PyPI 四包（`xadmin-common`、`xadmin-devtools`、`xadmin-cli`、`xadmin-io`）→ `xadmin-pypi-release`；
  - npm 两包（`@xadmin-io/sdk`、`@xadmin-io/cli`）→ `xadmin-npm-release`；
  - installer tarball + `.md5`、`static.env` 注入、基础镜像同步、installer 镜像补跑 → `xadmin-installer-release`；
  - 真实 Linux 干净安装/升级/备份恢复/回滚 → `xadmin-deploy`；现场故障定位 → `xadmin-troubleshoot`。
- 各包版本独立于平台 `vX.Y.Z`；平台发版不自动触发 PyPI/npm 包发布。

## 二、开工必读规则链

按序读权威文档，优先级：**用户当前指令 > 子仓 AGENTS.md > 工作区根 AGENTS.md > 本 skill**。

1. 工作区根 `AGENTS.md`（§六 提交与发布纪律、§七 安全禁区、§十 发布与镜像链路、§十二 skill 路由）。
2. `xadmin-server/AGENTS.md`、`xadmin-client/AGENTS.md`、`xadmin-installer/AGENTS.md`、`xadmin-web/AGENTS.md`、`xadmin-docs/AGENTS.md`。
3. **唯一发布通道矩阵**：`xadmin-server/docs/ops/release-channels.md`（版本线、tag、触发、产物、顺序、凭据入口、负责人）。
4. `xadmin-server/docs/ci-gates.md`、`docs/ops/release-checklist.md`、`docs/ops/upgrade-stock.md`。
5. 各仓 `git -C <repo> status --short` 与当前分支；工作区根不是 git 仓库，不要在那里跑裸 git。

## 三、平台版本事实源与同步面

- **主轴**：`xadmin-server/server/const.py` 的 `VERSION` ↔ `xadmin-client/package.json` 的 `version` ↔ 平台 tag `vX.Y.Z`。`check-version` / `pnpm check:version` 会校验。
- **同步面**（以权威规则当前口径为准，不凭记忆）：`xadmin-client/public/platform-config.json`；根 `README.md` 与 server/client README 版本横幅；受 `check_doc_facts` 保护的文档事实；`xadmin-docs/guide/demo.md` 构建注入。版本读取命令见根 `AGENTS.md` §六。
- **installer**：`xadmin-installer/static.env` 保持 `VERSION=dev`，由 release tarball 打包时按 tag 注入；不要在源码仓提交真实版本号。
- **独立包版本不在这里同步**：common/devtools/cli/io 看各自包版本源，npm sdk/cli 看各自 `package.json`；规则与 tag 见 §四与对应 skill。

## 四、任务路由

| 用户诉求 | 去哪个 skill | 备注 |
|---|---|---|
| 平台版本 `vX.Y.Z` 发版 / 五仓列车 / 镜像构建与同步 | 本 skill | 只管平台 `v*` tag 与四仓镜像/Release |
| 发布 `xadmin-common` / `xadmin-devtools` / `xadmin-cli` / `xadmin-io` 到 PyPI 兼容 index | `xadmin-pypi-release` | 独立版本与专属 tag，如 `common-vX.Y.Z` |
| 发布 `@xadmin-io/sdk` / `@xadmin-io/cli` 到 npm | `xadmin-npm-release` | 独立版本与专属 tag，`npm-sdk-v*` / `npm-cli-v*` |
| 安装器 tarball + `.md5`、`static.env`、基础镜像、installer 镜像同步/补跑 | `xadmin-installer-release` | 平台 tag 触发，但产物与门禁独立核验 |
| 目标 Linux 机安装、升级、回滚、备份恢复 | `xadmin-deploy` | 发布前实测必须由它执行并留证 |
| 某个镜像缺 tag / 阿里云同步失败 | 本 skill §八 + `xadmin-installer-release` | 定位链路环，补跑同步；不要 rerun 旧 tag 工作流 |
| 发布后线上异常 | 先 `xadmin-troubleshoot`，再 `xadmin-deploy` | 保留现场，回滚/恢复交部署 skill |
| 只改代码/常规门禁 | 不需要本 skill | 走 `xadmin-dev` 与子仓规则 |

## 五、平台发版前必做

1. **工作区状态**：五仓 `git status --short` 核对；无关脏改动隔离报告，不回滚、不 stash、不覆盖；确认默认分支（server/client 为 `dev`，installer/web/docs 为 `main`）。
2. **全量门禁**（细节以 `ci-gates.md` 与各仓 AGENTS 为准）：
   - 服务端：ruff format/check、mypy、pytest、`check_*.py` 家族、`makemigrations --check --dry-run`、`load_init_json --check`、文档/契约/跨仓门禁；同一测试栈只跑一轮 pytest。
   - 客户端：`pnpm typecheck`、`pnpm lint`、`pnpm test:run`、`check:contract` / `check:bundle-size` / `check:i18n` / `check:version` 等；涉及后端/接口/权限用 `*:fresh` E2E。
   - 安装器：bash -n、shellcheck、set-u-guard、https-cert-guard、`check_images.sh --check-mapping`（scripts-check 同口径，详见 `xadmin-installer-release`）。
   - 文档站构建；跨仓 `python3 xadmin-server/scripts/workspace_health.py --tier fast`（缺兄弟仓不静默）。
   - 改动到 skills：`python3 xadmin-server/scripts/check_ai_skills.py`；发布通道门禁：`python3 xadmin-server/scripts/check_release_channels.py`。
3. **真实安装/升级实测**：干净 Linux 目标机跑 `./xadmin.sh install` 与 `./xadmin.sh upgrade vX.Y.Z`；由 `xadmin-deploy` 执行并回传证据，macOS/本机 compose 不能替代。
4. **备份与窗口**：确认备份与异地副本、发布窗口公告；单副本重建会短暂断连，零停机按 blue-green 文档。
5. **发布台账**：`xadmin-server/docs/plans/RELEASE-<版本>.md` 记录范围、门禁、目标机证据、备份/回滚、遗留项；更新 `DEV-TASKS.md`。台账编号只允许出现在文档/提交信息，不进源码/种子/测试名。
6. **凭据与产物**：仓库无真实口令/令牌/私钥；不提交 dist、报告、缓存等产物；包发布凭据只在 secrets/环境变量，由对应 skill 核验。

## 六、平台 tag 与五仓顺序

1. **提交（仅用户明确要求时）**：Conventional Commits，subject 中文开头；client header ≤ 108 且 type 白名单。`git add -A` 全量暂存后 commit，再 `git show --stat` + `git status --short` 复核。禁止 `--amend`/`--force`/改 `git config`。
2. **平台 tag 纪律**：`vX.Y.Z` 打在各自默认分支且指向**含修复提交**的 commit；tag 事件运行该 commit 里的工作流定义与脚本。只推授权 tag/分支。
3. **列车顺序（前序成功再下一个）**：
   - `xadmin-server` / `xadmin-client` → 构建并推 Docker Hub（版本校验、测试/安全扫描、`provenance: false`、GitHub attestation、SBOM）。
   - `xadmin-web` → 依赖 `nineaiyu/xadmin-client:VERSION`，工作流有界等待。
   - `xadmin-docs` → 文档站镜像。
   - `xadmin-installer` 最后 → 其同步依赖 server/web 镜像，推送后同步到阿里云仓（installer 资产与同步细节 → `xadmin-installer-release`）。
   - 包级 tag（`common-v*`、`xadmin-*-v*`、`npm-sdk-v*`、`npm-cli-v*`）是**独立通道**：不得复用平台 `v*` tag，也不由本轮平台 tag 自动触发。
4. **OCI 陷阱**：构建侧保持 `provenance: false`；阿里云仓拒绝 OCI 1.1 溯源附件（`application/vnd.oci.empty.v1+json` / unknown manifest class），同步侧按 `linux/amd64` / `linux/arm64` manifest 重建 index；GitHub attestation 不受影响；不要改回 image-syncer 整包同步。
5. **安装器两条硬约束**：可选环境开关 `${VAR:-默认值}`；版本入参归一化 `v` 前缀；发布前确认，细节见 `xadmin-installer-release`。

## 七、通道边界（不要在本 skill 展开）

- **PyPI**：四个包有独立版本、专属 tag、依赖顺序与发布 workflow；严禁把平台 `v*` tag 当作包发布入口。详见 `xadmin-pypi-release` 与矩阵。
- **npm**：SDK 与 CLI 独立版本、tag 前缀 `npm-sdk-v` / `npm-cli-v`、workflow dry-run/provenance/审批；详见 `xadmin-npm-release`。
- **installer**：发布资产、基础镜像同步、补跑命令、清洁机交付核验；详见 `xadmin-installer-release`。
- **common-v* 内核包**：版本源是 `packages/xadmin-common/common/__init__.py`，独立 changelog 与发布脚本；不要再用本 skill 的旧流程当权威。按 `xadmin-pypi-release` 执行。

## 八、发布后核验与失败补救

1. **发布后 30 分钟观察**（真实环境）：`/api/common/api/health` 四项、server 日志、`docker compose ps`、Celery 队列、登录→菜单→列表→导入导出冒烟、Docker Hub 与阿里云仓目标 tag、GitHub Release 资产/SBOM。
2. **按环定位**：tag 未触发/版本不一致 → check-version 与 tag 提交；构建失败 → 对应仓 workflow；同步失败 → 阿里云 index；安装失败 → `xadmin-deploy` 与 `xadmin-installer-release`。
3. **同步补跑**：tag 触发的同步失败不能靠 rerun 旧 tag 工作流修复；用 `gh workflow run sync-image-mirror.yml -R nineaiyu/xadmin-installer -f version=<版本>`（详见 `xadmin-installer-release`）；补跑后确认目标 tag。
4. **回滚交接**：镜像问题回上一版本，数据问题走备份恢复（迁移不做反向回滚）；执行归 `xadmin-deploy`，恢复后验证 health/登录并记录台账。

## 九、红线

- 不擅自 commit / tag / push / 发版 / 删 tag 或 Release；不 `--force`、不 `--amend`、不改 git config。
- 不把口令/密钥/令牌/私钥/证书写入仓库或日志；不提交构建/测试产物。
- 不跳过门禁、不弱化断言、不用「单测绿」替代发布证据；未验证如实写。
- 不把 `static.env` 改成真实版本；不手改 `xadmin-docs/guide/demo.md` 注入版本代替同步。
- 不混用平台 `v*` 与包级专属 tag；不颠倒五仓顺序；不绕过阿里云 OCI 限制。
- 不覆盖他人未提交改动；删除走工作区回收站。

## 十、证据口径

- 版本：`check-version` / `pnpm check:version` / `check_doc_facts` 输出与 tag→commit。
- 门禁：pytest 汇总、client check 结果、installer scripts-check、workspace_health、ai-skills/release-channels 门禁结果。
- 镜像：workflow run、`docker buildx imagetools inspect` / digest、双镜像仓目标 tag。
- 安装/升级：`xadmin-deploy` 的目标 Linux 实测记录；未执行写「未验证」。
- 包级发布证据由对应 skill 归档，不在平台发版报告中冒充已完成。

## 十一、停止条件

- 任一发布前门禁失败、版本不一致、目标机安装/升级未通过、备份不可用 → 停止并给失败项与证据。
- 出现他人未提交改动、意外分支、未授权变更或凭据外泄风险 → 停止报告。
- 同一环节修复后仍失败（环境/权限/上游延迟）→ 至多按文档重试一次，仍失败即列排除假设与所需权限。
- 数据恢复/清库等破坏性回滚必须先确认，交 `xadmin-deploy` 执行。

## 十二、收尾清单

- [ ] 版本事实源与同步面一致（含安装器 `dev` 口径）；平台 tag 合规且含修复。
- [ ] 全量门禁、跨仓健康、目标机安装/升级证据齐全。
- [ ] 五仓顺序与 GitHub Release / 阿里云镜像 / tarball md5 已核验。
- [ ] 发布台账与 DEV-TASKS 更新；30 分钟观察与回滚预案归档。
- [ ] 未验证项、遗留项与交接明确。

## 十三、跨 skill 路由

- 干净安装/升级/备份恢复/回滚 → `xadmin-deploy`；发布后异常 → 先 `xadmin-troubleshoot` 再回部署。
- PyPI → `xadmin-pypi-release`；npm → `xadmin-npm-release`；installer 资产/基础镜像 → `xadmin-installer-release`。
- 只做开发/常规门禁 → `xadmin-dev` 与子仓规则。
