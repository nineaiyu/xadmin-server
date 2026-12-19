---
name: xadmin-npm-release
description: xadmin 前端 npm 分发包（@xadmin-io/sdk 与 @xadmin-io/cli）发布时使用：独立版本与专属 tag、构建与 pack 校验、dry-run、真实发布审批与 provenance、干净安装及回退。Use when 用户明确要求发布、补发、核验或回退 @xadmin-io/sdk 或 @xadmin-io/cli。**边界：平台 vX.Y.Z 镜像发版交 xadmin-release；PyPI 分发包交 xadmin-pypi-release；离线安装器交 xadmin-installer-release；不改代码实现，不擅自发版。**
---

# xadmin npm 包发布

> 本 skill 只管两个 npm 包的发布动作与证据，不承担前端页面开发、平台镜像发版或真实部署。
> 标签与平台 `vX.Y.Z` 严格分离；任何真实发布都必须获得用户明确授权。

## 一、适用与边界

- 适用：`@xadmin-io/sdk`、`@xadmin-io/cli` 的版本确认、发布前校验、dry-run、真实发布、发布后干净安装验证、dist-tag 回退与 deprecate。
- 不适用：平台五仓镜像/Release 列车 → `xadmin-release`；PyPI → `xadmin-pypi-release`；安装器/基础镜像同步 → `xadmin-installer-release`。
- 不在本 skill 内修改业务源码或契约；发现包构建/内容问题回到 `xadmin-frontend-dev` 修复后再发布。
- 未获用户明确「发布 / 发版 / 打 tag」指令时，只做只读核验与 dry-run，不推 tag、不上传、不改 dist-tag。

## 二、规则链与权威入口

1. 工作区根 `AGENTS.md`（§六 提交纪律、§七 安全禁区、§十二 skill 路由）。
2. `xadmin-client/AGENTS.md` 的「发布通道（本仓事实卡）」与 §六/§七。
3. `xadmin-server/docs/ops/release-channels.md`（所有发布通道、tag 命名与顺序的唯一矩阵）。
4. `xadmin-client/.github/workflows/publish-sdk.yml`、`publish-cli.yml`；`scripts/lib/publish-policy.mjs`、`scripts/verify-release-tag.mjs`、`scripts/publish-sdk.mjs`、`scripts/publish-cli.mjs`。
5. 两个包各自 `package.json`、`README.md`（当前版本、入口、peer 依赖与构建约束以文件为准）。

## 三、tag 与版本约定

| 包 | tag | 版本事实源 |
|---|---|---|
| `@xadmin-io/sdk` | `npm-sdk-vX.Y.Z` | `xadmin-client/packages/xadmin-sdk/package.json` 的 `version` |
| `@xadmin-io/cli` | `npm-cli-vX.Y.Z` | `xadmin-client/packages/xadmin-cli/package.json` 的 `version` |

- **平台 tag `v*` 与包 tag 不可混用**：包版本独立于平台 `vX.Y.Z`，与平台版本不要求相等。
- 真实发布必须同时满足：`github.ref_type == tag`、`github.ref_name == <专属前缀><包版本>`、`git tag --points-at HEAD` 含该 tag；脚本会拒绝 `vX.Y.Z`、裸 `X.Y.Z`、错误版本与另一包的 tag。
- `--tag-prefix` 必须与包名匹配（sdk → `npm-sdk-v`，cli → `npm-cli-v`）；workflow 的 `RELEASE_TAG` 只能来自 `github.ref_name`，不要加自由填写 tag 的 input。
- 两个包版本独立，无互相依赖；分别发布、分别核验，不假设必须同版本。

## 四、真实发布前必做

1. 确认授权：用户明确说发布哪个包/版本；工作区改动归属清楚，不把无关脏改动带入发布提交。
2. 核对版本与 tag 目标：在 `xadmin-client` 确认默认分支 `dev`、目标 commit 已含本次修复；不要用未提交改动发版。
3. 先跑本地 dry-run（不联网上传）：
   ```bash
   cd xadmin-client
   pnpm build:sdk
   pnpm check:sdk
   pnpm publish:sdk:dry
   pnpm publish:cli:dry
   ```
   若构建校验需重建产物，只处理本包受管产物；不要把 `dist/` 等构建产物提交进仓。
4. 按项目完整门禁跑前端相关检查与测试；供应链相关至少覆盖 `publishHardening` / `sdkPublish` / `sdkPublishE2e` 等发布单测（以仓库当前 package scripts 为准）。
5. 检查包内容与元数据：`files` 白名单、`main`/`exports`/`bin`/`types`、版本与依赖字段、README；SDK 的 bundle/类型须与源码同步，CLI 的 `bin` 入口必须可用。
6. 真实上传只走 workflow（带 provenance、审批环境与固定 SHA actions），不要本地直接 `npm publish` 绕过：`publish-sdk.yml` / `publish-cli.yml` 均默认 `dry_run=true`，先以 `dry_run=true` 演练，再以对应 **专属 tag** 为 ref 触发 `dry_run=false`。
7. 凭据与权限：`NPM_TOKEN` / `NODE_AUTH_TOKEN`、`npm-release` environment 审批、OIDC `id-token: write` 与 `--provenance` 均按现有 workflow 要求，不写进仓库；缺凭据/权限 fail-fast，不降级为无 provenance 上传。

## 五、发布后核验（必须留证据）

- **registry 核验**：确认目标版本确实出现在 npm registry，`dist.tarball`、`dist.integrity` 与 provenance 可查；dist-tag（通常 `latest`）指向预期版本（`npm view <包>@<版本> dist-tags version`）。
- **干净环境安装**：在离开工作区与仓库缓存的临时目录中只从 registry 安装精确版本：
  ```bash
  tmp=$(mktemp -d) && cd "$tmp" && npm init -y >/dev/null
  npm install --ignore-scripts @xadmin-io/sdk@<版本>
  node --input-type=module -e "import '@xadmin-io/sdk'; console.log('sdk ok')"
  npm install --ignore-scripts @xadmin-io/cli@<版本>
  npx --no-install xadmin-ext --help
  ```
  另检查 `npm pack @xadmin-io/sdk@<版本> --dry-run` / CLI 入口；在工作区目录安装的结果不算干净验证。可用 `xadmin-server/scripts/verify_release_channels.py --mode npm` 做统一核验（以脚本 `--help` 为准）。
- **证据**：记录 workflow run URL/结论、版本号、tag 指向 commit、registry 元数据、干净安装命令与关键输出。
- 发布后回归：确认宿主/消费者按 README 的导入路径与 CLI 入口可正常工作；发现内容缺陷先停止扩散并评估下一个补丁版本。

## 六、回退与异常处理

- npm 版本发布后不可覆盖；不要试图重传同版本。缺陷修复走新补丁版本；严重问题可 `npm deprecate <包>@<版本> "原因"`，并把 `latest` 用 `npm dist-tag` 指回上一个已验证版本（dist-tag 操作也必须有用户授权并留证）。
- tag 打错/指向错 commit：**不要移动或强推已发布 tag**；停止发布并报告，用户确认后按新版本另打正确 tag。
- workflow 在 tag 上失败：修复后提交并打**新**专属 tag；不要靠重跑旧 tag 工作流假装修复（旧 tag 仍指向旧提交）。
- 权限/OIDC/provenance 失败、registry 冲突、包内容校验失败 → 停止并输出失败步骤与日志，不绕过门禁。
- 需要撤销已发布版本属于不可逆公共动作：先说明风险并取得用户明确同意。

## 七、红线

- 不用 `v*` 平台 tag、裸版本或其他包前缀发布 npm 包；不把平台镜像构建与 npm 发布绑在同一次 tag 触发上。
- 不跳过 dry-run、不绕过 workflow 本地直发、不关闭 `--provenance`、不取消审批环境。
- 不在仓库写 token/cookie/凭据；不提交 `dist`、tarball、缓存或测试产物。
- 不覆盖他人未提交改动、不 `--force`、不删/移动已推 tag、不擅自 deprecate/unpublish。
- 不把「测试通过」当成「已发布」或「干净安装通过」；未真实执行就写明未验证。

## 八、停止条件与交付

- 版本不一致、tag 规则不满足、dry-run 失败、包内容不符、凭据/审批缺失、用户未确认 → 停止，不发布。
- 发布后干净安装失败或 registry 版本不符 → 停止扩大发布，保留日志并报告。
- 交付至少写清：包与版本、tag 与 commit、dry-run 与真实 workflow 结果、registry 与干净安装证据、剩余风险与未验证项。

## 九、跨 skill 路由

- 修改 npm 包代码/构建脚本/测试 → 回到 `xadmin-frontend-dev`（涉及后端联动按 `xadmin-dev` 路由）。
- 平台镜像 `vX.Y.Z` 发版 → `xadmin-release`；PyPI → `xadmin-pypi-release`；安装器 → `xadmin-installer-release`。
- 发布后发现线上问题 → `xadmin-troubleshoot` 先定位，再按本 skill 做 dist-tag/deprecate 或新版本修复。
- 真实主机安装/升级/回滚 → `xadmin-deploy`，不在本 skill 内执行。
