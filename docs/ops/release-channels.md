# 发布通道矩阵（Release Channels）

> **唯一事实矩阵**：列出 xadmin 全部**对外发布通道**的版本事实源、tag 命名、触发方式、自动化、产物与顺序。
> 发版前先核对本页，再进入对应 skill；五仓 `AGENTS.md` 只保留本仓「发布通道事实卡」并链接本页。
> 本页描述规则与入口，不代表任何一次真实发布已发生。

## 一、为什么 skill 按「任务通道」拆分，而不是每仓复制一套

平台发版是五仓一列的发布列车，包级发布却是**若干条独立版本线**：`xadmin-common`、PyPI 工具包、npm SDK/CLI、installer release 各自有版本源和 tag，不能与平台 `vX.Y.Z` 混用。按仓库复制技能会把同一套规则抄五份、在 tag/顺序上很快漂移；现行结构是：

| 层 | 放什么 | 约束 |
|---|---|---|
| 任务 skills（`xadmin-server/.agents/skills/`，工作区根镜像由 `check_ai_skills.py --sync` 生成） | 11 个**任务导向**通用 skill；发布相关为 `xadmin-release`（平台总控）+ `xadmin-pypi-release`、`xadmin-npm-release`、`xadmin-installer-release` | 任意 agent 从工作区或 server 单仓可发现；不放某工具专有目录/命令 |
| 五仓 `AGENTS.md`「发布通道事实卡」 | 该仓**有什么通道、由谁触发、本仓红线、去哪看矩阵**；1 小段，不整篇复制 | `xadmin-web`/`xadmin-docs` 没有独立 skill，只在事实卡与总控 skill 中路由 |
| 本页 `release-channels.md` | 全部通道的**唯一明细矩阵**与新增通道清单 | 每次新增/改名通道必须同步本页、事实卡与门禁 |
| workflow / 脚本 / 各包版本源 | 可执行真相；tag 前缀映射、dry-run 与凭据校验 | 门禁直接校验这些实现，不只检查文档 |

结论：**不按仓库建 5 套重复 skill**；一个任务 skill 管跨仓同类发布，仓级差异放事实卡，通道明细集中在本页，防止遗漏靠单个矩阵 + 自动门禁。

## 二、通道总表

| 通道 | 版本事实源 | tag / 触发 | 自动化入口 | 产物与目的地 | 顺序 / 依赖 |
|---|---|---|---|---|---|
| 平台 server | `xadmin-server/server/const.py` 的 `VERSION` | 平台 `vX.Y.Z` tag（server 仓） | `xadmin-server/.github/workflows/build-image.yml`、`xadmin-server/.github/workflows/release-drafter.yml` | Docker Hub `nineaiyu/xadmin-server:X.Y.Z`；GitHub Release：`sbom-server.cdx.json`、`openapi.json`、`quick_start.sh` | 平台列车起点之一（与 client 并行）；release-drafter 负责 Release 与 quick_start 版本注入 |
| 平台 client | `xadmin-client/package.json` 的 `version`，须与 server `VERSION` 相等 | 平台 `vX.Y.Z` tag（client 仓） | `xadmin-client/.github/workflows/build-image.yml`、`xadmin-client/.github/workflows/release-drafter.yml` | Docker Hub `nineaiyu/xadmin-client:X.Y.Z`；GitHub Release：`sbom-client.cdx.json`、`xadmin-client-vX.Y.Z.tar.gz` + `.md5` | 与 server 并行；web 依赖其镜像 |
| 平台 web | 使用平台 `vX.Y.Z`（构建参数 `VERSION`，无独立版本源） | 平台 `vX.Y.Z` tag（web 仓） | `xadmin-web/.github/workflows/build-image.yml`、`xadmin-web/.github/workflows/release-drafter.yml` | Docker Hub `nineaiyu/xadmin-web:X.Y.Z`；GitHub Release 发布说明（无源码包） | **在 client 镜像成功之后** |
| 平台 docs | 平台 `vX.Y.Z`；`guide/demo.md` 构建时注入 | 平台 `vX.Y.Z` tag（docs 仓） | `xadmin-docs/.github/workflows/build-image.yml`、`xadmin-docs/.github/workflows/docs-build.yml`、`xadmin-docs/.github/workflows/release-drafter.yml` | 文档站镜像；GitHub Release `xadmin-docs-vX.Y.Z.tar.gz` + `.md5` | 在平台链中；docs 镜像在阿里云同步中**可选** |
| 基础镜像 server | `xadmin-server/Dockerfile-base` 及 `uv.lock` / `pyproject.toml` / `requirements.txt` 的依赖摘要 | push `main` / `dev` 且依赖文件变动，或 `workflow_dispatch` | `xadmin-server/.github/workflows/build-base-image.yml` | Docker Hub `nineaiyu/xadmin-server-base:<YYYYMMDD_HHMMSS>`；成功后回写 `xadmin-server/Dockerfile` 的 `FROM` | 独立于平台 `vX.Y.Z`；不进入阿里云镜像同步 |
| 基础镜像 client | `xadmin-client/Dockerfile-base` 及 `package.json` / `pnpm-lock.yaml` / `scripts/**` | push `main` / `dev` 且上述输入变动，或 `workflow_dispatch` | `xadmin-client/.github/workflows/build-base-image.yml` | Docker Hub `nineaiyu/xadmin-client-base:<YYYYMMDD_HHMMSS>`；成功后回写 `xadmin-client/Dockerfile` 的 `FROM` | 独立于平台 `vX.Y.Z`；不进入阿里云镜像同步 |
| installer release | tag 版本；仓内 `xadmin-installer/static.env` 保持 `VERSION=dev` | 平台 `vX.Y.Z` tag（installer 仓，`main`） | `xadmin-installer/.github/workflows/release-drafter.yml` | Release `xadmin-installer-vX.Y.Z.tar.gz` + `.tar.gz.md5`（打包时把 `static.env` 注入为 tag 版本） | 发布顺序最后；见 `xadmin-installer-release` |
| 自有镜像同步（Docker Hub → 阿里云） | 平台 `X.Y.Z` | `v*` tag，或 `workflow_dispatch -f version=X.Y.Z` | `xadmin-installer/.github/workflows/sync-image-mirror.yml` | 阿里云 `registry.cn-beijing.aliyuncs.com/nineaiyu/{xadmin-server,xadmin-web,xadmin-docs}` | 等源镜像产出；**必需 server/web，docs 可选**；整条链最后 |
| 第三方基础镜像同步 | `xadmin-installer/utils/base-images.yml` | push 到 `main`/`dev` 且改动该文件 | `xadmin-installer/.github/workflows/sync-base-image-mirror.yml` | 阿里云仓第三方基础镜像 | 独立于平台 `VERSION`；缺映射由 `check_images.sh --check-mapping` 拦 |
| PyPI `xadmin-common` | `xadmin-server/packages/xadmin-common/common/__init__.py` 的 `__version__`（动态） | `common-vX.Y.Z` | `xadmin-server/.github/workflows/publish-kernel.yml`（`workflow_dispatch`，`dry_run` 默认 true） | 配置的 PyPI 兼容 index：wheel + sdist；GitHub Release（`common-v*`，附 SBOM，dry-run 不建） | PyPI 链第 1 步 |
| PyPI `xadmin-devtools` | `packages/xadmin-devtools/devtools/xadmin.json` 的 `version` = `pyproject.toml` 的 `project.version` | `xadmin-devtools-vX.Y.Z` | `xadmin-server/.github/workflows/publish-pypi.yml`（`package=xadmin-devtools`） | 同上（各自 index 配置） | 第 2 步；要求 `xadmin-common>=0.3.0,<1` |
| PyPI `xadmin-cli` | `packages/xadmin-cli/xadmin_cli/__init__.py` 的 `__version__` = `pyproject.toml` | `xadmin-cli-vX.Y.Z` | `xadmin-server/.github/workflows/publish-pypi.yml`（`package=xadmin-cli`）或薄包装 `xadmin-server/.github/workflows/publish-xadmin-cli.yml`（固定 cli，二选一；同名 `concurrency` 组 `xadmin-cli-publish` 串行 + `--check-url` 幂等，重复 / 并行 dispatch 不竞争） | 同上；console script `xadmin` | 第 3 步；要求 `xadmin-devtools>=1.0.0,<2` |
| PyPI `xadmin-io` | `packages/xadmin-io/xadmin_io/__init__.py` 的 `__version__` = `pyproject.toml` | `xadmin-io-vX.Y.Z` | `xadmin-server/.github/workflows/publish-pypi.yml`（`package=xadmin-io`） | 同上 | 第 4 步；要求 `xadmin-cli>=1.0.0,<2` |
| PyPI `xadmin-demo` | `packages/xadmin-demo/demo/xadmin.json` 的 `version` = `packages/xadmin-demo/pyproject.toml` 的 `project.version` | `xadmin-demo-vX.Y.Z` | `xadmin-server/.github/workflows/publish-pypi.yml`（`package=xadmin-demo`） | 同上（官方 app 包统一 secrets `XADMIN_OFFICIAL_PUBLISH_*`） | 官方包线；要求 `xadmin-common>=0.3.0,<1` |
| PyPI `xadmin-chat` | `packages/xadmin-chat/message/xadmin.json` 的 `version` = `packages/xadmin-chat/pyproject.toml` 的 `project.version` | `xadmin-chat-vX.Y.Z` | `xadmin-server/.github/workflows/publish-pypi.yml`（`package=xadmin-chat`） | 同上（官方 app 包统一 secrets `XADMIN_OFFICIAL_PUBLISH_*`） | 官方包线；要求 `xadmin-common>=0.3.0,<1` |
| PyPI `xadmin-dataset` | `packages/xadmin-dataset/dataset/xadmin.json` 的 `version` = `packages/xadmin-dataset/pyproject.toml` 的 `project.version` | `xadmin-dataset-vX.Y.Z` | `xadmin-server/.github/workflows/publish-pypi.yml`（`package=xadmin-dataset`） | 同上（官方 app 包统一 secrets `XADMIN_OFFICIAL_PUBLISH_*`） | 官方包线；要求 `xadmin-common>=0.3.0,<1` |
| PyPI `xadmin-ai` | `packages/xadmin-ai/ai/xadmin.json` 的 `version` = `packages/xadmin-ai/pyproject.toml` 的 `project.version` | `xadmin-ai-vX.Y.Z` | `xadmin-server/.github/workflows/publish-pypi.yml`（`package=xadmin-ai`） | 同上（官方 app 包统一 secrets `XADMIN_OFFICIAL_PUBLISH_*`） | 官方包线；要求 `xadmin-common>=0.3.0,<1` |
| PyPI `xadmin-approval` | `packages/xadmin-approval/approval/xadmin.json` 的 `version` = `packages/xadmin-approval/pyproject.toml` 的 `project.version` | `xadmin-approval-vX.Y.Z` | `xadmin-server/.github/workflows/publish-pypi.yml`（`package=xadmin-approval`） | 同上（官方 app 包统一 secrets `XADMIN_OFFICIAL_PUBLISH_*`） | 官方包线；要求 `xadmin-common>=0.3.0,<1` |
| PyPI `xadmin-auth-extras` | `packages/xadmin-auth-extras/mfa/xadmin.json` 的 `version` = `packages/xadmin-auth-extras/pyproject.toml` 的 `project.version` | `xadmin-auth-extras-vX.Y.Z` | `xadmin-server/.github/workflows/publish-pypi.yml`（`package=xadmin-auth-extras`） | 同上（官方 app 包统一 secrets `XADMIN_OFFICIAL_PUBLISH_*`） | 官方包线；要求 `xadmin-common>=0.3.0,<1` |
| PyPI `xadmin-open-platform` | `packages/xadmin-open-platform/open_platform/xadmin.json` 的 `version` = `packages/xadmin-open-platform/pyproject.toml` 的 `project.version` | `xadmin-open-platform-vX.Y.Z` | `xadmin-server/.github/workflows/publish-pypi.yml`（`package=xadmin-open-platform`） | 同上（官方 app 包统一 secrets `XADMIN_OFFICIAL_PUBLISH_*`） | 官方包线；要求 `xadmin-common>=0.3.0,<1` |
| PyPI `xadmin-integrations` | `packages/xadmin-integrations/integrations/xadmin.json` 的 `version` = `packages/xadmin-integrations/pyproject.toml` 的 `project.version` | `xadmin-integrations-vX.Y.Z` | `xadmin-server/.github/workflows/publish-pypi.yml`（`package=xadmin-integrations`） | 同上（官方 app 包统一 secrets `XADMIN_OFFICIAL_PUBLISH_*`） | 官方包线；要求 `xadmin-common>=0.3.0,<1` |
| PyPI `xadmin-demo-seed` | `packages/xadmin-demo-seed/demo_seed/xadmin.json` 的 `version` = `packages/xadmin-demo-seed/pyproject.toml` 的 `project.version` | `xadmin-demo-seed-vX.Y.Z` | `xadmin-server/.github/workflows/publish-pypi.yml`（`package=xadmin-demo-seed`） | 同上（官方 app 包统一 secrets `XADMIN_OFFICIAL_PUBLISH_*`） | 官方包线；要求 `xadmin-common>=0.3.0,<1` |
| PyPI `xadmin-market` | `packages/xadmin-market/plugin_market/xadmin.json` 的 `version` = `packages/xadmin-market/pyproject.toml` 的 `project.version` | `xadmin-market-vX.Y.Z` | `xadmin-server/.github/workflows/publish-pypi.yml`（`package=xadmin-market`） | 同上（官方 app 包统一 secrets `XADMIN_OFFICIAL_PUBLISH_*`） | 官方包线；要求 `xadmin-common>=0.3.0,<1` |
| PyPI `xadmin-ldap` | `packages/xadmin-ldap/ldap/xadmin.json` 的 `version` = `packages/xadmin-ldap/pyproject.toml` 的 `project.version` | `xadmin-ldap-vX.Y.Z` | `xadmin-server/.github/workflows/publish-pypi.yml`（`package=xadmin-ldap`） | 同上（官方 app 包统一 secrets `XADMIN_OFFICIAL_PUBLISH_*`） | 官方包线；要求 `xadmin-common>=0.3.0,<1` |
| PyPI `xadmin-ops` | `packages/xadmin-ops/ops_monitor/xadmin.json` 的 `version` = `packages/xadmin-ops/pyproject.toml` 的 `project.version` | `xadmin-ops-vX.Y.Z` | `xadmin-server/.github/workflows/publish-pypi.yml`（`package=xadmin-ops`） | 同上（官方 app 包统一 secrets `XADMIN_OFFICIAL_PUBLISH_*`） | 官方包线；要求 `xadmin-common>=0.3.0,<1` |
| PyPI `xadmin-datamask` | `packages/xadmin-datamask/datamask/xadmin.json` 的 `version` = `packages/xadmin-datamask/pyproject.toml` 的 `project.version` | `xadmin-datamask-vX.Y.Z` | `xadmin-server/.github/workflows/publish-pypi.yml`（`package=xadmin-datamask`） | 同上（官方 app 包统一 secrets `XADMIN_OFFICIAL_PUBLISH_*`） | 官方包线；要求 `xadmin-common>=0.3.0,<1` |
| npm `@xadmin-io/sdk` | `xadmin-client/packages/xadmin-sdk/package.json` 的 `version` | `npm-sdk-vX.Y.Z` | `xadmin-client/.github/workflows/publish-sdk.yml`（`workflow_dispatch`，dry-run 默认） | npm registry `@xadmin-io/sdk@X.Y.Z`（public，provenance） | npm 独立线；不依赖 CLI，不随平台 tag |
| npm `@xadmin-io/cli` | `xadmin-client/packages/xadmin-cli/package.json` 的 `version` | `npm-cli-vX.Y.Z` | `xadmin-client/.github/workflows/publish-cli.yml`（同上） | npm registry `@xadmin-io/cli@X.Y.Z`（public，bin `xadmin-ext`） | 与 SDK 独立；不依赖平台版本 |

> 平台 server/client 的 `vX.Y.Z` 必须同版本；web/docs/installer 使用同一个平台版本。**包级版本与平台版本互不绑定**，包级 tag 也绝不复用平台 `v*`。
>
> 官方源码插件归档（开发期 `xadmin plugin install` 使用，不属于 PyPI / npm 分发）由
> `xadmin-server/.github/workflows/build-official-plugin-sources.yml`（`workflow_dispatch`，仅上传
> Actions artifact，不创建 Release / tag、不上传包）调用 `scripts/build_official_plugin_sources.py`
> 批量构建全部 10 个可选官方包；包集合复用 `PACKAGE_PROFILES["minimal"]` 与
> `release_pypi_artifacts.py::PACKAGE_SPECS`，输出 `index.json` 与每包 `.sha256`；详见
> [official-package-release.md](official-package-release.md) §三。

### 新增分发目的地：自建 PyPI / npm 仓库

自建仓库是上表 PyPI / npm 通道的**新增分发目的地**，不新增包、版本线或 tag 前缀（版本事实源、专属 tag、发布顺序与 dry-run 口径全部不变），方案与 Phase 0 决策见 [self-hosted-registry.md](self-hosted-registry.md)：

| 目的地 | 承载通道 | 与现有通道的关系 | 凭据 / 配置（只列名称） |
|---|---|---|---|
| 自建 PyPI 兼容索引（devpi 等 + 反向代理） | 上表全部 PyPI 通道（`xadmin-common` 与 16 个独立分发包） | 切换/追加 repository secrets 的 `*_PUBLISH_URL` 指向自建索引；公网通道保留，双发拆独立 mirror job（后置，同一产物不重构建） | 沿用 5 组 `*_PUBLISH_URL` / `*_PUBLISH_TOKEN`；Basic Auth 源共用可选 secrets `XADMIN_PYPI_PUBLISH_USERNAME` / `XADMIN_PYPI_PUBLISH_PASSWORD`（映射为脚本环境 `UV_PUBLISH_USERNAME` / `UV_PUBLISH_PASSWORD`）；可选 `XADMIN_PYPI_CHECK_URL`（幂等检查地址）、`XADMIN_PYPI_INDEX_URL`（发布后核验索引）；发布后核验由 workflow `verify-publish` 步骤 / `scripts/verify_pypi_publish.py` 执行 |
| 自建 npm registry（Verdaccio 等 + 反向代理） | 上表 npm `@xadmin-io/sdk`、`@xadmin-io/cli` | 仅切换 registry 地址；公网 npmjs 保留，`--provenance` 仅公网开启，自建源按能力显式关闭并记录 | `XADMIN_NPM_REGISTRY_URL` / `XADMIN_NPM_PUBLISH_TOKEN`（client 侧发布 workflow 使用，写权限仅限 `@xadmin-io` scope） |

- 读取侧凭据（只读 token / IP 白名单）与管理员凭据不进 CI，按 [self-hosted-registry.md](self-hosted-registry.md) §七 治理；凭据值只存在 GitHub secrets / 私有配置，不写入仓库、日志与文档。
- 自建仓库的域名、读取策略、选型与双发策略默认值及待业务确认项见 [self-hosted-registry.md](self-hosted-registry.md) §十二。

## 三、tag / 版本与触发规则

1. **平台线**：`vX.Y.Z` 是唯一平台 tag；打在各自默认分支（server/client 为 `dev`，installer/web/docs 为 `main`）且指向含本次修复提交。只推用户授权的 tag/分支。
2. **PyPI 线**：前缀固定映射 `common-v` / `xadmin-devtools-v` / `xadmin-cli-v` / `xadmin-io-v` 与官方 app 包 `<dist>-v`（`xadmin-demo-v` / `xadmin-chat-v` / `xadmin-dataset-v` / `xadmin-ai-v` / `xadmin-approval-v` / `xadmin-auth-extras-v` / `xadmin-open-platform-v` / `xadmin-integrations-v` / `xadmin-demo-seed-v` / `xadmin-market-v` / `xadmin-ldap-v` / `xadmin-ops-v` / `xadmin-datamask-v`）；`release_pypi_tags.py` / `release_pypi_package.py` 是映射与 tag 门禁事实源。真实上传要求 `GITHUB_REF_TYPE=tag` 且 `GITHUB_REF_NAME=<prefix><version>`；普通分支只能 dry-run。
3. **npm 线**：`publish-policy.mjs` 的 `RELEASE_TAG_PREFIX_BY_PACKAGE` 是前缀事实源（sdk → `npm-sdk-v`，cli → `npm-cli-v`）；`verify-release-tag.mjs --tag-prefix` 校验包名匹配、tag==`<prefix><version>`、HEAD 被该 tag 指向。`vX.Y.Z`、裸版本、另一包的 tag 都会被拒绝。
4. **package workflows 只做 `workflow_dispatch`（及 cli 薄包装的 `workflow_call`）**，不会因 push tag 自动上传：真实发布必须由用户明确授权后，**把专属 tag 作为 workflow ref 触发、`dry_run=false`**；不新增可自由填 tag 的 input。
5. **稳定顺序**：
   - 平台：server/client（并行）→ web → docs → installer release → 阿里云镜像同步。任何前序未成功不推后序；同步失败用 `workflow_dispatch` 补跑，**不要 rerun 旧 tag 的工作流**。
   - PyPI：`xadmin-common` → `xadmin-devtools` → `xadmin-cli` → `xadmin-io`；官方 app 包在 `xadmin-common` 就绪后可按清单 `requires` 拓扑独立发布（如 `xadmin-demo-seed` 依赖 `demo` / `approval` / `ai` / `dataset` / `message` / `open_platform`）。每一步在目标 index 可安装后再发下游。
   - npm：SDK 与 CLI 独立，无互相依赖，可分别发布；不要假设同版本。
   - 基础镜像：server / client 的依赖层底座由各自 push 变更或手动触发，自动构建并回写 Dockerfile，不属于平台 `vX.Y.Z` 列车。
   - 第三方基础镜像同步由 `base-images.yml` 变更触发，独立于平台发布。
6. **回险原则**：PyPI/npm 版本发布后不可覆盖；修复走新补丁版本，撤回（yank/deprecate/dist-tag）需用户明确授权；不移动已推 tag、不 `--force` 默认分支、不 `--amend`。

## 四、凭据与权限入口（只列名称，不放值）

| 通道 | 领据/权限位置 | 说明 |
|---|---|---|
| PyPI common | GitHub secrets `KERNEL_PUBLISH_URL`、`KERNEL_PUBLISH_TOKEN`；workflow 内映射 `XADMIN_COMMON_PUBLISH_URL`、`UV_PUBLISH_TOKEN` | 索引地址可指向 pypi.org 或私有 PyPI 兼容源；缺失时真实发布 fail-fast |
| PyPI devtools/cli/io | secrets `XADMIN_DEVTOOLS_PUBLISH_URL` / `_TOKEN`、`XADMIN_CLI_PUBLISH_URL` / `_TOKEN`、`XADMIN_IO_PUBLISH_URL` / `_TOKEN` | 每个包独立；脚本凭据环境 `XADMIN_PYPI_PUBLISH_URL`、`UV_PUBLISH_TOKEN` |
| PyPI 官方 app 包（demo/chat/dataset/ai/approval/auth-extras/open-platform/integrations/demo-seed/market/ldap/ops/datamask） | secrets `XADMIN_OFFICIAL_PUBLISH_URL` / `XADMIN_OFFICIAL_PUBLISH_TOKEN` | 官方 app 包共用一组凭据；脚本凭据环境同为 `XADMIN_PYPI_PUBLISH_URL`、`UV_PUBLISH_TOKEN`；缺失时真实发布 fail-fast，dry-run 不需要 |
| npm sdk/cli | GitHub environment `npm-release`（审批）与 secret `NPM_TOKEN`（workflow 内 `NODE_AUTH_TOKEN`）；`id-token: write` OIDC | 公网 npmjs：`--provenance` 必须开启，不本地直发绕过 |
| 自建 PyPI 索引（作为 PyPI 通道目的地） | 沿用上表 5 组 PyPI secrets，将 `*_PUBLISH_URL` 指向自建索引；`XADMIN_*_PUBLISH_TOKEN` / `KERNEL_PUBLISH_TOKEN` 为发布写 token；Basic Auth 源用可选共用 secrets `XADMIN_PYPI_PUBLISH_USERNAME` / `XADMIN_PYPI_PUBLISH_PASSWORD`（workflow 映射为脚本环境 `UV_PUBLISH_USERNAME` / `UV_PUBLISH_PASSWORD`）；可选 repository secrets `XADMIN_PYPI_CHECK_URL`（`--check-url` 幂等检查索引）、`XADMIN_PYPI_INDEX_URL`（发布后核验索引） | 写权限仅限发布包范围；读取侧只读 token 不进 CI |
| 自建 npm registry（作为 npm 通道目的地） | secrets `XADMIN_NPM_REGISTRY_URL` / `XADMIN_NPM_PUBLISH_TOKEN`（client 侧发布 workflow 使用） | 写权限仅限 `@xadmin-io` scope；自建源显式关闭 provenance 并记录，不默认关闭公网 provenance |
| 基础镜像 server/client | GitHub secrets `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN` | workflow 构建并推送 `*-base` 镜像，随后自动提交 Dockerfile 的 `FROM` 回写 |
| installer 镜像同步 | secrets `ALIYUN_REGISTRY_USER` / `ALIYUN_REGISTRY_PASSWORD`（installer sync workflows） | 只配置 secrets，不写入任何仓库文件 |
| 平台镜像/Release | 各仓 GitHub Actions 默认 `GITHUB_TOKEN` 与既有登录 secrets | `provenance: false` 保阿里云兼容；GitHub attestation 不受影响 |

> 上表所有值只存在 GitHub secrets/environment；仓库、skill、文档、日志与命令输出里不得出现 token/口令。

## 五、发布前后必须核验的共用门禁

```bash
# skill 规范与工作区根镜像（工作区根执行）
python3 xadmin-server/scripts/check_ai_skills.py
# 发布通道防遗漏（server 单仓或工作区可跑；缺兄弟仓按规则 skip）
python3 xadmin-server/scripts/check_release_channels.py
# 跨仓健康（工作区根执行）
python3 xadmin-server/scripts/workspace_health.py --tier fast
```

- 各通道细分门禁与证据：平台 → `xadmin-release`；PyPI → `xadmin-pypi-release`；npm → `xadmin-npm-release`；installer → `xadmin-installer-release`。
- 各包 workflow 的 dry-run/验包单测见 `xadmin-server/tests/unit/scripts/test_release_pypi_package.py`、`tests/unit/scripts/test_verify_pypi_publish.py`、`xadmin-client/build/__tests__/publishHardening.spec.ts` 等；真实发布/干净安装证据由对应 skill 要求。
- 发布后不得只凭 CI 绿宣称完成：每个通道必须查验 registry/index 目标版本，并在离开工作区的干净环境安装（PyPI venv / npm 临时目录 / Linux 目标机 / 镜像拉取）。PyPI workflow 的真实发布路径已内置 `verify-publish` 干净 venv 核验步骤；本地可复用 `python scripts/verify_pypi_publish.py --package <包名>`。

## 六、新增或改名发布通道的强制清单

1. **定版本线与 tag**：明确版本事实源、tag 前缀（不得与平台 `v*` 或其他包冲突）、触发方式（默认 dry-run、真实发布仅限 tag ref）。
2. **落实现**：workflow + 版本/tag 门禁（脚本或 policy）+ 产物内容校验 + SBOM/溯源（若适用）+ 凭据 fail-fast + dry-run。
3. **落测试**：门禁拒绝错误 tag/错误版本的负例、构建与验包正例、workflow 参数/命令引用能对真实脚本；不能只有文本断言。
4. **落文档**：本矩阵、该仓 `AGENTS.md` 发布通道事实卡、对应 skill（若无专属 skill 则明确归哪个总控）与 `docs/README.md`/`ci-gates.md` 索引。
5. **落门禁**：更新 `scripts/check_release_channels.py` 的期望通道/短语或映射，确保「新增 workflow 未登记」会红；同步 `scripts/check_ai_skills.py` 的 `CORE_SKILLS`（新 skill 时）与测试。
6. **落核验**：写清干净环境安装命令、发布后证据与回退路径；真实发布前至少完成一次 dry-run；不实际发版不改公开版本。
7. **同步版本策略**：独立包版本只在包事实源改，不复制平台 `VERSION`；依赖区间变化同步 pyproject、脚本规格与测试。

## 七、相关权威文档

- `docs/ops/kernel-release.md`：`xadmin-common` 的版本、changelog、SBOM/溯源与宿主升级边界。
- `docs/ops/official-package-release.md`：官方 app 分发包的独立版本、wheel 发布 / 前端裁剪 / 升级与回滚 / 许可。
- `docs/ops/self-hosted-registry.md`：自建 PyPI / npm 仓库方案、Phase 0 决策记录、安全治理与分阶段实施。
- `docs/ci-gates.md`：全部门禁索引与 CI 归属（含 `AI skills gate` / 发布门禁）。
- `../guide/plugin-distribution-and-ops.md`：插件分发与用户侧运维说明（不代替本矩阵）。
- 五仓 `AGENTS.md`：工作区根与各仓「发布通道事实卡」；平台总控 `xadmin-release` 与三个通道 skill 在 `.agents/skills/`。
