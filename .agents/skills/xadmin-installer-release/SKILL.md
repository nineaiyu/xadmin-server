---
name: xadmin-installer-release
description: xadmin 离线安装器 release 与交付通道发布时使用：平台 tag 产物（xadmin-installer-v*.tar.gz 与 .md5、static.env 注入）、第三方基础镜像同步、阿里云自有镜像同步补跑、发布后下载/校验与清洁机验证。Use when 用户要求发布安装器、核对 installer/基础镜像同步、补跑镜像同步或验证交付物。**边界：平台镜像构建与全列车顺序归 xadmin-release；真实机器安装/升级/回滚执行归 xadmin-deploy；PyPI/npm 包归对应 skill；本 skill 不擅自发版。**
---

# xadmin 安装器 / 交付通道发布

> 安装器是客户交付入口：发布正确不仅要「workflow 绿」，还要产物可下载、校验通过、清洁机可安装。
> 平台 `vX.Y.Z` 是唯一版本主轴；installer 仓 `static.env` 保持 `dev`，发布时由打包流程注入。

## 一、适用与边界

- 适用：installer 仓 `vX.Y.Z` 发布登记；`release-drafter.yml` 生成的 tarball / `.md5` 核验；`sync-image-mirror.yml`、`sync-base-image-mirror.yml` 的触发与补跑；发布后下载/校验证据。
- 不适用：平台 server/client/web/docs 镜像构建顺序与版本同步 → `xadmin-release`；真实主机安装/升级/回滚/备份恢复 → `xadmin-deploy`；PyPI/npm 分发包 → `xadmin-pypi-release` / `xadmin-npm-release`。
- 不在本 skill 内修改安装脚本或 compose；发现脚本缺陷回到 `xadmin-dev` / `xadmin-installer` 规范修复，并补 `scripts-check`。

## 二、规则链与权威入口

1. 工作区根 `AGENTS.md`（§十 发布与镜像链路、§七 安全禁区、§十二 skill 路由）。
2. `xadmin-installer/AGENTS.md`「本仓发布通道事实卡」与 §二（脚本约定）、§三（验证）、§四（发布与镜像同步）。
3. `xadmin-server/docs/ops/release-channels.md` 的 installer / 基础镜像通道与矩阵。
4. `xadmin-installer/.github/workflows/release-drafter.yml`、`sync-image-mirror.yml`、`sync-base-image-mirror.yml`、`scripts-check.yml`。
5. `xadmin-installer/README.md` 的 release 资产与 `quick_start.sh` 的 md5 校验约定；`scripts/check_images.sh --check-mapping` 为镜像映射门禁。

## 三、发布通道与资产

| 通道 | 触发/入口 | 产物或结果 | 关键事实 |
|---|---|---|---|
| installer release | `v*` tag → `release-drafter.yml` | `xadmin-installer-vX.Y.Z.tar.gz` + `.tar.gz.md5` | 打包时把 tarball 内 `static.env` 的 `VERSION` 改为 tag 版本；仓内 `static.env` 保持 `dev` |
| 第三方基础镜像同步 | `sync-base-image-mirror.yml` | 阿里云仓中的第三方基础镜像 | 依据 `utils/base-images.yml`；季度核对/缺映射看 `scripts/check_images.sh --check-mapping` |
| 自有镜像同步（阿里云） | `v*` tag → `sync-image-mirror.yml`；或 `workflow_dispatch -f version=X.Y.Z` | `registry.cn-beijing.aliyuncs.com/nineaiyu/{xadmin-server,xadmin-web,xadmin-docs}` | 必需 server/web；docs 可选；等待源镜像有时限，失败按补跑命令重试 |
- 所有发布 tag 风格是平台 `vX.Y.Z`（installer 也不例外）；installer 不放 PyPI/npm 包。
- installer tarball 与 platform Release 资产不同：前者由 installer 仓 `release-drafter.yml` 生成，后者由各仓 `build-image.yml` 等上传。

## 四、真实发布前必做

1. 用户明确要求发布且确认版本 `X.Y.Z`；确认默认分支 `main` 上目标提交包含本次修复与工作流改动。
2. 先读 `release-channels.md`，确认版本同步五仓主轴（`server/const.py`、`client/package.json` 与 tag）已一致；installer `static.env` 不要手工改成发布版本（保持 `dev`，由 tarball 注入）。
3. 核对镜像映射与脚本门禁（以 workflow 为准）：
   ```bash
   cd xadmin-installer
   bash -n xadmin.sh quick_start.sh
   bash .github/scripts/set-u-guard.sh
   bash .github/scripts/https-cert-guard.sh
   bash scripts/check_images.sh --check-mapping
   ```
   `scripts-check.yml` 还会跑 shellcheck、compose config 校验、裸变量守卫等；相关改动必须全绿。
4. 核对 `utils/base-images.yml` 与 compose/`utils.sh` 的第三方镜像版本一致；新增第三方镜像需同步 `third_party_image_source`。
5. 确认上游产物已存在：`server` / `web` 源镜像已推 Docker Hub，`xadmin-client` 镜像已推（web 依赖它）；`docs` 可选。
6. 触发/确认 `vX.Y.Z` 的 installer release 与镜像同步。同步失败时不要只 rerun 旧 tag；使用有界轮询与补跑入口：
   ```bash
   gh workflow run sync-image-mirror.yml -R nineaiyu/xadmin-installer -f version=X.Y.Z
   ```
   补跑针对目标 tag 指向的当前工作流；发布 tag 必须打在含工作流修复的提交上。
7. 绝不以手工 `--clobber` 覆盖发布资产替代缺失的上游产物；不移动已发布 tag。

## 五、发布后核验（必须留证据）

- **资产下载与校验**：在干净临时目录从 GitHub Release 下载 tarball 与 `.md5`，执行 `md5sum -c`；解包后确认目录名、`static.env` 的 `VERSION` 已被注入为 `X.Y.Z`。
- **脚本冒烟**：在 Linux 目标机/干净容器检查 `./xadmin.sh version`、帮助与关键入口；安装器脚本面向 Linux，Darwin 拒绝执行，不能在 macOS 直接宣称验证通过。
- **镜像可拉取**：在可访问阿里云仓的环境核对 `nineaiyu/xadmin-server:X.Y.Z`、`nineaiyu/xadmin-web:X.Y.Z`（必须）与 `nineaiyu/xadmin-docs:X.Y.Z`（可选）存在；第三方基础镜像按 `utils/base-images.yml` 核对。
- **端到端交付验证**：发布前在干净 Linux 机器实际执行 `./quick_start.sh` / 文档安装与升级路径（`./xadmin.sh upgrade vX.Y.Z`），确认健康检查通过；未做就如实写未验证，不能以单测替代。
- **证据**：workflow run URL、tag→commit、Release 资产与 `.md5` 校验输出、镜像是否存在/可拉取、清洁机验证记录、未验证项。

## 六、回退与异常处理

- installer `v*` tag 推错：不要强推/移动 tag；报告后按新补丁版本重新打 tag。`--clobber` 只能用于同一 tag 的未完成故障补传，不能覆盖已验收的发布资产。
- 镜像同步缺某个 tag/平台：先用 `workflow_dispatch -f version=X.Y.Z` 补跑；确认上游构建成功与等待窗口（server/web/docs 可能 10–20 分钟，有界轮询），仍失败则定位是哪个环（构建/同步/仓拒绝）。
- 阿里云仓拒绝 OCI 1.1 溯源附件（`application/vnd.oci.empty.v1+json` / unknown manifest class）→ 检查 build 侧 `provenance: false` 与同步侧重建立 index，不要绕过平台限制或强推。
- 服务端启动失败先查 fail-fast 配置（`SECRET_KEY` / `ALLOWED_HOSTS` / `CAPTCHA_TICKET_SECRET`）与 `USER 1001` 数据目录属主；安装器升级问题先看 `docs/ops/upgrade-stock.md` 与 `xadmin-deploy`，不要通过改发布资产掩盖。
- 回滚：发布资产/镜像的旧版本保留；真实流程回滚交 `xadmin-deploy` 的 `print_rollback_guide` 与备份恢复路径，不在本 skill 里手工清库。

## 七、红线

- 不改写发布 tag、不 `--force` 推默认分支/tag、不擅自取消审批或跳过门禁。
- 不把 `static.env` 手工改为发布版本（仓内应保持 `dev`）；不在 tag 外发布、不以 `workflow_dispatch` 绕过 tag 验收。
- 不把「镜像源已出现」当作「干净机器已安装成功」；不在旧 tag 的旧工作流上 rerun 修同步缺陷。
- 不提交 tarball / 构建产物 / 凭据；不覆盖别人工作区脏改动。
- 没有用户授权不真实安装/升级/回滚生产主机。

## 八、停止条件与交付

- 版本未对齐、`scripts-check` 失败、镜像映射缺失、上游镜像未产出、tarball 校验失败、清洁机安装失败、凭据不足 → 停止。
- 交付至少写清：版本与 tag、installer workflow 结果、tarball + md5 + static.env 证据、镜像/基础镜像同步状态、清洁机验证（或未验证边界）、剩余风险。

## 九、跨 skill 路由

- 平台版本同步、五仓 tag 顺序、server/client/web/docs 镜像 → `xadmin-release`。
- 真实 Linux 安装、升级、回滚、备份恢复 → `xadmin-deploy`。
- PyPI / npm 包 → `xadmin-pypi-release` / `xadmin-npm-release`；安装器脚本 bug → `xadmin-troubleshoot` 或 `xadmin-dev` 路由。
- 发布后安装失败先按 `xadmin-troubleshoot` 采集证据，再判断是否回到本 skill 补发镜像或 `xadmin-deploy` 回滚。
