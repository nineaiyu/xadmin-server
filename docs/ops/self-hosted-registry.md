# 自建 PyPI / npm 仓库方案与建设指南

> 状态：**方案选型已确认（2026-12-21 业务决策）**——默认**托管优先**：公网/开源分发直发 PyPI + npmjs；需要私有读取时优先复用企业已有制品库或支持 PyPI + npm 的托管服务；**`ops/registry/` 自建栈保留为内网/离线（air-gapped）交付与数据主权硬需求时的备选方案**，当前不部署生产自建实例。§十二 记录 Phase 0 十项默认值与本次选型回写。
> 关联文档：[release-channels.md](release-channels.md)（发布通道唯一矩阵）、[official-package-release.md](official-package-release.md)（官方 app 包发布）、[kernel-release.md](kernel-release.md)（内核包发布）、[plugin-distribution-and-ops.md](../guide/plugin-distribution-and-ops.md)（插件分发与 `.xadminpkg` 运维）、[plugin-api-reference-frontend.md](../guide/plugin-api-reference-frontend.md)（`@xadmin-io/sdk`）、[plugin-api-reference-cli.md](../guide/plugin-api-reference-cli.md)（`@xadmin-io/cli` / `xadmin-ext`）。

## 一、目标与非目标

### 1.1 目标

搭建 xadmin 自有域名下的 **PyPI 兼容索引** 与 **npm registry**，让内部团队、交付项目与离线客户直接从自有仓库安装 xadmin 生态包：

1. **统一入口**：`pip` / `uv` / `pnpm` / `npm` 通过固定自家 URL 获取 xadmin 官方包、SDK 与 CLI，不依赖公共源可用性；
2. **可控发布**：发布只来自 CI 的已校验产物（版本事实源一致、tag 门禁通过、SBOM/校验和齐全），禁止手工覆盖已发布版本；
3. **可缓存/可代理**：私有仓库同时代理公共 PyPI / npmjs 依赖，客户端只需配置一个 index / registry；
4. **可审计与回滚**：token 分权、发布与访问日志可查、版本不可变、支持 yank/deprecate 与离线导出/导入；
5. **离线/企业交付**：支持内网镜像、air-gapped 介质导入，满足客户无法访问公网的环境；
6. **不破坏现有事实源**：版本号、tag 前缀、依赖区间、兼容矩阵仍以仓库内脚本/清单为唯一事实源（[release-channels.md](release-channels.md)），自建仓库只是新增分发目的地。

### 1.2 非目标

- **不托管平台 Docker 镜像与离线安装器**：平台本体仍走 `xadmin-server` / `xadmin-client` / `xadmin-web` / `xadmin-docs` 镜像与 `xadmin-installer` 发布通道（见 [release-channels.md](release-channels.md)）。
- **不把平台 server 打成单个 Python wheel**：`xadmin-server` 是 Django 项目仓库；自建 PyPI 托管的是框架内核包、工具包、CLI/SDK 与官方 app 分发包（见 §二）。
- **不在本文交付生产基础设施**：发布脚本/workflow/矩阵门禁与参考部署（`ops/registry/`）已随 2026-12-21 批次落地并在 test 机实机验证（§六、§十二）；正式域名/TLS/高可用/监控运维仍按 §八 由团队建设，验收口径见 §九～§十。
- **不消除 D-3 的包 id / 分发名双轨**：`package.id` 是 Django `app_label` 与运行期身份，分发名是 PyPI/wheel 发布身份；映射以 `scripts/release_pypi_artifacts.py::PACKAGE_SPECS` 与 `scripts/release_pypi_tags.py::TAG_PREFIXES` 为唯一事实源。
- **不替代第三方依赖维护**：公共依赖通过上游代理或受控 extra-index 获取；不承诺承担第三方包的安全更新。
- **不在 xadmin 内实现 registry 协议或管理模块/插件（2026-12-21 评审确认）**：仓库本体保持独立服务（devpi + Verdaccio / 企业制品库），不在后台新增制品库管理面、不以模块或插件形式承载 registry 协议；xadmin 侧仅维护发布脚本、门禁与文档（评估依据见 [插件市场方案](../plans/插件市场方案-2026.12.md) §2.4）。

## 二、托管对象与命名映射

### 2.1 PyPI 分发包（13 个）

**工具链 / 内核包（4 个）**：

| 分发名 | 源码位置 | 版本事实源 | 专属 tag 前缀 |
|---|---|---|---|
| `xadmin-common` | `packages/xadmin-common` | `packages/xadmin-common/common/__init__.py::__version__`（动态） | `common-v` |
| `xadmin-devtools` | `packages/xadmin-devtools` | `pyproject.toml` 的 `project.version` = `devtools/xadmin.json` 的 `version` | `xadmin-devtools-v` |
| `xadmin-cli` | `packages/xadmin-cli` | `xadmin_cli/__init__.py::__version__` = `pyproject.toml` | `xadmin-cli-v` |
| `xadmin-io` | `packages/xadmin-io` | `xadmin_io/__init__.py::__version__` = `pyproject.toml` | `xadmin-io-v` |

**官方 app 分发包（9 个）**（明细分发名 / 成员目录 / 导入包 / tag 前缀见 [official-package-release.md](official-package-release.md) §一）：

| 分发名 | 导入包（`app_label`） | 专属 tag 前缀 |
|---|---|---|
| `xadmin-demo` | `demo` | `xadmin-demo-v` |
| `xadmin-chat` | `message` | `xadmin-chat-v` |
| `xadmin-dataset` | `dataset` | `xadmin-dataset-v` |
| `xadmin-ai` | `ai` | `xadmin-ai-v` |
| `xadmin-approval` | `approval` | `xadmin-approval-v` |
| `xadmin-auth-extras` | `mfa` + `captcha` | `xadmin-auth-extras-v` |
| `xadmin-open-platform` | `open_platform` | `xadmin-open-platform-v` |
| `xadmin-integrations` | `integrations` | `xadmin-integrations-v` |
| `xadmin-demo-seed` | `demo_seed` | `xadmin-demo-seed-v` |

**包 id vs 分发名（D-3 口径）**：

- `package.id` / `app_label` 是运行期身份（`xadmin.json` 的 `id`、`INSTALLED_APPS`、表 / 迁移 / 权限 / 种子键），**不可按分发名反推**；
- 分发名是 PyPI / wheel / tag 发布身份，可与包 id 不同（如 `message` → `xadmin-chat`，`mfa` + `captcha` → `xadmin-auth-extras`）；
- 自建仓库后该映射不变；现有发布脚本与测试已对 `PACKAGE_SPECS ↔ TAG_PREFIXES ↔ OFFICIAL_PACKAGE_IDS ↔ xadmin.json ↔ publish-pypi.yml choices` 做双向守护。

### 2.2 npm 包（2 个）

| 包名 | 源码位置（xadmin-client 仓） | 版本事实源 | 专属 tag 前缀 |
|---|---|---|---|
| `@xadmin-io/sdk` | `packages/xadmin-sdk/package.json` | `package.json` 的 `version` | `npm-sdk-v` |
| `@xadmin-io/cli` | `packages/xadmin-cli/package.json` | `package.json` 的 `version`（bin：`xadmin-ext`） | `npm-cli-v` |

- npm 侧 scope 固定 `@xadmin-io`；自建 registry 可托管任意 scope，但应保持现有包名与 tag 门禁不变；
- 官方 app 前端目前为 **bundled**（随宿主 `xadmin-client` 构建），不单独发布 npm 包；插件前端产物走 `.xadminpkg` 的 `frontend/` 或 runtime 扩展通道。

### 2.3 平台本体（不进入自建 PyPI/npm）

- `xadmin-server` / `xadmin-client` / `xadmin-web` / `xadmin-docs` 通过平台 `vX.Y.Z` tag 发布 Docker 镜像与 Release；
- 离线安装走 `xadmin-installer-vX.Y.Z.tar.gz` + 镜像同步（见 [release-channels.md](release-channels.md)）；
- 自建 PyPI/npm 可用于企业内部构建镜像时的 `uv sync` / 前端构建依赖加速，但不替代平台镜像/安装器发布链路。

## 三、总体架构

```text
                  ┌──────────────────────────────┐
  开发者 / CI ───▶ │ 构建（uv build / pnpm pack） │
                  │ 版本/tag/产物/校验和校验     │
                  └──────────────┬───────────────┘
                                 │ 发布 token（写权限，仅 CI）
                                 ▼
  ┌─────────────────────────────────────────────────────────────┐
  │  反向代理（HTTPS / TLS 终止 / 访问日志 / 限流）              │
  │  ├── pypi.<domain>  → PyPI 兼容索引（Simple API + 上传）      │
  │  │        └─ 可选上游代理/缓存 → pypi.org                    │
  │  └── npm.<domain>   → npm registry（scope 路由 + 发布）       │
  │           └─ 可选 uplink 代理/缓存 → registry.npmjs.org      │
  └──────────────────────────────┬──────────────────────────────┘
                                 │ 读取（按客户/网络策略：公开 / token / IP 白名单）
                                 ▼
  用户环境：pip / uv / pnpm / npm / npx → 解析依赖 → 下载 → 校验 hash/SRI
```

### 3.1 组件职责

| 组件 | 职责 |
|---|---|
| 反向代理 | TLS 终止、HTTP/2、访问日志、速率限制、可选 IP 白名单 / Basic 鉴权、上传体积限制 |
| PyPI 索引 | PEP 503 Simple API、上传（或独立 publish 入口）、包索引更新、上游代理缓存、权限与配额 |
| npm registry | npm 协议、scope 路由、发布/撤销、uplink 代理、token 管理、tarball 完整性 |
| 持久存储 | 包文件与索引元数据、数据库（用户/token/审计）、备份；建议对象存储或独立数据卷 |
| CI 发布器 | 基于版本事实源的 `check` / `build` / `check-tag` / `publish`；只上传 CI 产物；发布后干净环境复核 |
| 可观测 | 健康检查、磁盘容量、上游同步失败、发布失败、401/403/429/5xx、审计日志 |
| 离线同步 | 导出/导入指定包的 wheel/sdist 与 npm tarball，hash 校验，air-gap 介质流转 |

### 3.2 产品选型对比

| 方案 | 优点 | 代价 / 约束 | 适用 |
|---|---|---|---|
| **devpi**（PyPI） | Python 生态专用、上游代理与缓存、索引继承/暂存（staging）、可脚本化 | 需维护 devpi 服务、数据目录与备份；需配置反向代理与权限 | 推荐：自主部署轻量/中等规模 |
| **Nexus / Artifactory** | PyPI + npm + RBAC 统一、企业级审计、高可用成熟 | 资源占用与许可成本高；部署运维重 | 公司已有制品库平台 |
| **pypiserver / 静态 PEP 503（S3/R2 等）** | 极简、低成本、易 CDN | 无上游代理；需自行处理上传/鉴权/索引刷新；依赖解析需额外 index | 只托管自家包且有额外代理时 |
| **Verdaccio**（npm） | 轻量、npm 协议兼容、scope/uplink 代理、token/插件机制 | 单进程默认非 HA，需持久卷 + 备份；高可用需外部存储/多实例方案 | 推荐：自主部署 npm 端点 |
| **GitHub Packages / 其他 SaaS** | 托管省运维 | 读取通常需 token、网络可达性依赖外部、provenance/归属受限、数据出境评估 | 仅在公司既有平台策略允许时 |

**推荐基线**：自建场景 = `devpi + Verdaccio + 反向代理`；已有企业制品平台 = `Nexus/Artifactory` 统一承载。具体选型在 §十一 决策后冻结。

### 3.3 域名与 URL 约定（待确认）

以下为占位示例，不是已上线域名；落地前在 §十一 中确定并统一写入发布配置与文档：

- PyPI Simple：`https://pypi.<domain>/simple/`（`pip`/`uv` 的 `index-url`）
- PyPI 上传：`https://pypi.<domain>/<upload-endpoint>`（具体路径按 devpi/Nexus/制品库实际 API 确定）
- npm registry：`https://npm.<domain>/`（`.npmrc` 中 `@xadmin-io:registry=...`）

## 四、PyPI 仓库设计

### 4.1 索引与依赖解析

- **首选单索引代理**：自建索引代理 `pypi.org`，客户端只配一个 `--index-url`，避免 `--extra-index-url` 的依赖混淆风险；
- 若选择不代理上游的方案，客户端需显式追加公共源，并接受以下约束：
  - 仅允许官方包名（`xadmin-*`）由自建源提供，第三方依赖从公网解析；
  - 禁用 `--trusted-host`（必须有效 TLS）；
  - 发布权限严格限制，禁止非管理员上传同名的公共包。
- 建议对内部项目启用 **package allowlist**（仅 `xadmin-common` / `xadmin-devtools` / `xadmin-cli` / `xadmin-io` / 9 个官方 `xadmin-*` app 包）与审计日志。

### 4.2 发布与版本不可变

- 上传只允许来自 CI 的已构建产物（wheel + sdist，必要时附带 SBOM 文件到 Release 而非索引目录）；
- **版本不可变**：同一分发名 + 版本禁止覆盖或重复上传；修复必须升补丁版本；
- 保留现有专属 tag 门禁：真实发布要求 `GITHUB_REF_TYPE=tag` 且 `GITHUB_REF_NAME=<prefix><version>`，平台 `v*` tag 与其他包 tag 一律拒绝；
- 发布顺序与依赖约束保持 [release-channels.md](release-channels.md)：
  - `xadmin-common` → `xadmin-devtools` → `xadmin-cli` → `xadmin-io`；
  - 官方 app 包在 `xadmin-common` 就绪后按 `xadmin.json` 的 `requires` 拓扑发布（如 `xadmin-demo-seed` 依赖 `demo`/`approval`/`ai`/`dataset`/`message`/`open_platform`）；
  - 每步在目标 index 可安装后再推进下游。
- 现有 workflow `publish-pypi.yml` 的 secrets 映射到脚本环境变量 `XADMIN_PYPI_PUBLISH_URL` / `UV_PUBLISH_TOKEN`，本身即为可配置 PyPI 兼容索引设计；指向自建源时只需切换对应 5 组 secrets 的 URL/token（见 §六）。脚本层与 workflow 已兼容 Basic Auth 源：可选共用 repository secrets `XADMIN_PYPI_PUBLISH_USERNAME` / `XADMIN_PYPI_PUBLISH_PASSWORD`（映射为脚本环境 `UV_PUBLISH_USERNAME` + `UV_PUBLISH_PASSWORD`，替代 token，凭据仍经环境变量传递）；`XADMIN_PYPI_CHECK_URL` 可覆盖幂等检查地址（默认同发布地址，自建源 simple 地址不同时设置）；真实发布后 workflow 自动执行 `verify-publish` 在干净临时 venv 从同一索引安装并核验版本/入口。

### 4.3 用户侧配置（示例）

```bash
# 单索引（推荐：自建索引已代理上游）
pip install --index-url https://pypi.example.com/simple xadmin-ai
uv add --index https://pypi.example.com/simple xadmin-ai

# 或使用 uv 配置文件（pyproject.toml，示例）
# [[tool.uv.index]]
# name = "xadmin"
# url = "https://pypi.example.com/simple"
# default = true

# 若自建源不代理公共依赖（需按安全策略确认后使用）
pip install --index-url https://pypi.example.com/simple \
  --extra-index-url https://pypi.org/simple xadmin-ai
```

- 私有只读场景通过 `~/.netrc` / keyring / CI secret 注入凭据，**不要把 token 写入命令行、仓库文件或文档**；
- 安装后需能通过 `pip show xadmin-common` / `python -c "import common"` / `xadmin --help` 验证来源与版本。

### 4.4 离线 / air-gapped 模式

- 方案 A（索引级）：使用 devpi 导出/导入或制品库原生导出功能搬运整个索引/租户；
- 方案 B（包级）：`pip download` / 制品构建脚本按精确版本下载 wheel + sdist（及必要依赖），生成 `SHA256SUMS`，内网导入到离线索引或本地目录；
- 验收必须覆盖：
  - 版本与 hash 与公网/构建产物一致；
  - 内网干净环境使用同一 `pyproject.toml` / lock 可安装（若 lock 记录源 URL/hash 需在新源重建并对比依赖集合与版本）；
  - 离线导入后 `xadmin package validate` / `pip check` 通过。

## 五、npm 仓库设计

### 5.1 Scope 与配置

- 保持包名 `@xadmin-io/sdk`、`@xadmin-io/cli` 不变；自建 registry 只切换 registry 地址；
- 用户侧 `.npmrc`（放在用户目录/项目私有配置，权限 600，不提交 token）：

```ini
@xadmin-io:registry=https://npm.example.com/
//npm.example.com/:_authToken=${XADMIN_NPM_TOKEN}
```

- 若 registry 允许公开读取，可仅配置 scope 路由；若私有只读，需要只读 token；
- 上游依赖（如 `vue` / TypeScript 生态）通过 registry 的 uplink 代理到 `https://registry.npmjs.org/`，或允许客户端同时配置公共 registry（需评估依赖混淆与 scope 隔离）。

### 5.2 发布与 CI 改造点（2026-12-21 批次约定）

当前仓库 `xadmin-client/.github/workflows/publish-sdk.yml` / `publish-cli.yml` 固定 `https://registry.npmjs.org/` 并要求 `--provenance`（GitHub OIDC 溯源，见 [release-channels.md](release-channels.md)）。接入自建 registry 的约定（client 侧同批实施，凭据名称已定稿）：

1. **registry 可配置**：凭据名固定为 `XADMIN_NPM_REGISTRY_URL` / `XADMIN_NPM_PUBLISH_TOKEN`（GitHub secrets，只写名称不写值），未设置时默认仍为 npmjs；
2. **provenance 策略**：公网 npmjs 保持 `--provenance` 开启；自建 registry 若不支持 OIDC provenance，允许按 registry 显式关闭并在发布记录中标注（不得默认关闭）；
3. **门禁更新**：同步修改 `xadmin-client/scripts/publish-policy.mjs`（registry 白名单/专属 tag 校验）与相关测试；
4. **tag 门禁不变**：`npm-sdk-vX.Y.Z` / `npm-cli-vX.Y.Z` 专属 tag；版本不可覆盖；SDK 与 CLI 独立版本线、互不依赖；
5. **发布后核验**：临时空目录 + 全新 cache 执行 `npm view @xadmin-io/sdk --registry ...`、`pnpm add @xadmin-io/sdk`、`npx --registry ... xadmin-ext --help`（或安装后直接执行 `xadmin-ext --help`），校验版本、完整性（SRI/sha512）与导出。

### 5.3 离线 / air-gapped 模式

- 发布后 `npm pack @xadmin-io/sdk@<version>` / `npm pack @xadmin-io/cli@<version>` 生成 `.tgz`，记录 sha512；
- 内网安装：`pnpm add ./xadmin-io-sdk-<version>.tgz` 或导入内网 npm registry；
- 与 PyPI 离线验证同样要求 hash 对比、干净环境安装与依赖解析验证。

## 六、CI 发布与现有通道改造清单

> 以下清单对应 2026-12-21 实施批次：xadmin-server 侧 PyPI 发布脚本/workflow 发布后核验、npm 侧 registry/policy/workflow（client）、`ops/registry/` 参考部署与实机验证、发布通道矩阵与门禁登记均已落地（本批次不改动真实 secrets 值）。
> 触发限制：GitHub `workflow_dispatch` 要求 workflow 文件已存在于默认分支（main）；6.0.0 新增的 `publish-pypi.yml` / `publish-xadmin-cli.yml` / `publish-sdk.yml` / `publish-cli.yml` 在当前 main 上尚不存在，需随发版窗口合入 main 后才能手动触发 dry-run（本地脚本 check/build/publish dry-run 与 workflow 接线单测已覆盖）。

### 6.1 现有可复用能力

| 通道 | 现状 | 指向自建源所需改动 |
|---|---|---|
| PyPI 内核/工具/官方 app 包 | `scripts/release_pypi_package.py` 支持 `check` / `meta` / `check-tag` / `build` / `publish` / `verify-publish`（默认 dry-run），通过 `XADMIN_PYPI_PUBLISH_URL` / `UV_PUBLISH_TOKEN`（或 Basic Auth 共用 secrets `XADMIN_PYPI_PUBLISH_USERNAME` + `XADMIN_PYPI_PUBLISH_PASSWORD` → 脚本环境 `UV_PUBLISH_USERNAME` + `UV_PUBLISH_PASSWORD`）发布，`XADMIN_PYPI_CHECK_URL` 可覆盖幂等检查地址；`publish-pypi.yml` 已有 5 组 secrets（`KERNEL_*` / `XADMIN_DEVTOOLS_*` / `XADMIN_CLI_*` / `XADMIN_IO_*` / `XADMIN_OFFICIAL_PUBLISH_*`）+ 可选 `XADMIN_PYPI_CHECK_URL` / `XADMIN_PYPI_INDEX_URL`；`release_kernel.py` 负责 `xadmin-common`（同样支持 `verify-publish` 与 `XADMIN_COMMON_CHECK_URL`） | **已落地**：切换 secrets 的 `*_PUBLISH_URL` 指向自建 index、配置对应 token 即可；workflow 真实发布路径已内置 `verify-publish` 干净 venv 核验（仅 `!dry_run`）；如需要双发（公网 + 自建）拆独立 mirror job（后置），避免同 job 双重发布不可回滚 |
| PyPI dry-run/构建 | 13 个分发本地 `check` / `build` 已可执行（见 `plugin-distribution-and-ops.md` 与 `official-package-release.md`） | 每次改动 registry 配置后复跑 13 分发 `check` + `build`，并在干净环境从自建 index 安装（可复用 `scripts/verify_pypi_publish.py`） |
| npm SDK/CLI | `publish-sdk.yml` / `publish-cli.yml` 支持 secrets `XADMIN_NPM_REGISTRY_URL` / `XADMIN_NPM_PUBLISH_TOKEN`（默认空=保持 npmjs + `--provenance` 必开）；自建源 `--allow-private-registry --no-provenance` 并在摘要标注 provenance 关闭；`scripts/verify-published-package.mjs` 发布后干净目录/独立 cache 核验版本与 `dist.integrity` | **已落地**：registry 仅来自仓库 secret 非自由输入，policy 校验仅 https；`build/__tests__/publishHardening.spec.ts` / `sdkPublish*.spec.ts` / `verifyPublishedPackage.spec.ts` 守护 |
| 发布通道矩阵与门禁 | `scripts/check_release_channels.py` 校验 workflow/文档登记；`release-channels.md` 是唯一矩阵 | **已落地**：自建 PyPI/npm 仓库作为新增分发目的地已登记矩阵与凭据名称；门禁新增校验方案文档、目的地与 npm 凭据名登记；`docs/README.md` / `docs/ci-gates.md` 已同步 |

### 6.2 凭据与权限（只列名称，不放值）

| 凭据 | 用途 | 建议权限 |
|---|---|---|
| 现有 5 组 PyPI `*_PUBLISH_URL` / `*_PUBLISH_TOKEN` | CI 发布对应分发包（可指向公网或自建 PyPI 兼容索引） | 写权限仅限发布对应包范围；按组隔离、可轮换；可选 Basic Auth 共用 secrets `XADMIN_PYPI_PUBLISH_USERNAME` / `XADMIN_PYPI_PUBLISH_PASSWORD`（workflow 映射为脚本环境 `UV_PUBLISH_USERNAME` / `UV_PUBLISH_PASSWORD`，不经 argv/日志） |
| `XADMIN_NPM_REGISTRY_URL` / `XADMIN_NPM_PUBLISH_TOKEN`（已约定名称） | CI 发布 `@xadmin-io/*` 到自建 npm registry | 写权限仅限 `@xadmin-io` scope，`publish-policy` 校验 registry；未设置时保持 npmjs |
| 可选配置（非凭据值）`XADMIN_PYPI_CHECK_URL` / `XADMIN_PYPI_INDEX_URL` | 覆盖 `uv publish --check-url` 与发布后核验索引（workflow 已映射同名 repository secrets） | 自建源 simple 地址与上传端点不同时设置；只存 GitHub secrets / 环境变量 |
| 用户/客户只读凭据 | 私有读取 | 只读、可撤销、不共享管理员账号 |
| 管理员/应急凭据 | 索引管理、yank、备份恢复 | 独立账号 + 强认证（SSO/2FA），操作留审计，不放入 CI |

- 凭据只存在 GitHub secrets / 私有配置 / 密钥管理系统；**禁止写入仓库、镜像层、文档、日志与命令历史**；
- 发布账号与读取账号分离；轮换周期与吊销流程在 §八 登记。

### 6.3 发布流水线建议（目标态）

1. **构建**：按版本事实源与专属 tag 校验版本 → 构建 wheel/sdist 或 npm tarball → 生成校验和 / SBOM（与现有流程一致）；
2. **静态预检**：`check` / `check-tag` / `check-config`（PyPI）与 `publish-policy`（npm）；真实发布前必须跑一次 dry-run；
3. **上传**：使用发布 token 上传到自建 registry；上传后立即读取索引确认版本、元数据、hash 可见；
4. **干净环境验证**：临时 venv（`pip install --index-url ...` / `uv add`）与临时 npm cache / 空目录（`pnpm add` / `npm view`），断言安装版本、依赖解析、入口命令、hash；PyPI 侧已实现为 `scripts/verify_pypi_publish.py`（workflow `verify-publish` 步骤，凭据经权限 600 临时 netrc 传递）；
5. **记录与回滚**：流水线日志保留发布结果；失败不推进下游包；版本不可变，必要时按 §八 yank/回退指引处理；
6. **同步策略**：若同时维护公网 PyPI/npm 与自建仓库，明确主发顺序与镜像方式（推荐：先发公网并通过同一产物镜像到自建源，或先自建源验证后发公网；两者不得重新构建不同产物）。

## 七、安全与治理

1. **传输与鉴权**：仅 HTTPS（TLS 1.2+）；写接口必须 token 认证；读取按客户/网络策略选择公开、token 或 IP 白名单；禁用匿名上传。
2. **权限最小化**：CI 发布 token 按通道/scope 隔离；禁止使用管理员 token 发布；管理员操作走独立账号与 2FA/SSO。
3. **供应链完整性**：
   - 只上传 CI 构建产物（同一 workflow 产出，不在本地手工构建上传，应急除外且需审计）；
   - 保留现有 SBOM（CycloneDX）、校验和与 GitHub attestation；真实发布记录与 Release 关联；客户端应校验 `sha256` / npm `integrity`；
   - 版本不可变；禁止覆盖已发布版本；下架采用 yank/deprecate（需人工授权并记录原因），不物理删除历史版本；
   - 公共依赖代理缓存应有来源与完整性校验，防范上游投毒与依赖混淆。
4. **依赖混淆防护**：优先单索引代理；自建源保留包名/scope allowlist；严禁允许外部用户向自建源上传 `xadmin-*` / `@xadmin-io/*` 之外的同名包；禁止关闭 TLS 校验。
5. **审计与监控**：记录发布、yank、token 创建/吊销、登录失败、读取下载审计（按合规要求保留）；异常告警（发布失败、401/403 激增、磁盘/同步异常）。
6. **备份与恢复**：包文件、索引元数据、账号/token 配置、TLS 证书、审计日志纳入备份；定期演练恢复（RPO/RTO 在决策阶段确定）。
7. **事件响应**：明确恶意/误发版本处置流程（yank、通知客户、保留证据、轮换 token）；严重漏洞时提供受影响版本清单与回退建议。

## 八、部署与运维方案（后续实施）

### 8.1 部署拓扑（建议起点）

- 单机/小规模：反向代理（Caddy/Nginx）→ devpi（Python 服务 + 持久数据目录）与 Verdaccio（npm + 持久卷 + uplink 配置）；数据库/元数据落本地持久卷，纳管备份；
- 生产/多团队：参考企业制品库高可用拓扑（独立数据卷/对象存储、数据库备份、只读副本或 CDN 缓存、监控与告警）；
- 网络：管理面（上传/运维）限制内网/跳板机访问；读取面按客户范围开放；对公网暴露时加 WAF/限流与访问日志。

### 8.2 运维项

| 项 | 要求 |
|---|---|
| 健康检查 | 反向代理、devpi、Verdaccio 的 `/health` 或轻量探测；纳入监控告警 |
| 容量 | 监控磁盘/对象存储使用率与增长（wheel/sdist/npm tarball 及依赖缓存）；预留离线导出与备份空间 |
| 上游同步 | 监控代理缓存命中/回源失败/延迟；上游不可用时已缓存包可继续提供，未命中依赖报错需可诊断 |
| 备份 | 定时全量/增量备份数据卷与配置；每季度或发版前演练恢复并记录证据 |
| 升级 | 先在测试实例验证版本升级与数据迁移，再滚动升级；升级前备份 |
| 凭据轮换 | 发布 token/只读 token 定期轮换，离职/泄露立即吊销；轮换后跑发布 dry-run 与安装验证 |
| 日志与审计 | 反向代理访问日志、registry 审计日志集中留存；时间同步；脱敏禁止记录 token |
| 故障降级 | registry 不可用时：已缓存依赖 + 本地离线包/上次镜像；文档给出离线回退与恢复步骤 |

### 8.3 网络与域名前置

- 域名/DNS/TLS 证书由团队统一管理；证书自动续期与到期告警；
- 若客户网络仅允许内网，提供内网镜像地址与离线介质两种分发方式；
- 是否对公网开放读取需结合商业/支持策略在 §十一 决策。

## 九、分阶段实施计划（2026-12-21 批次已启动）

| 阶段 | 内容 | 交付 / 验收 | 回滚 |
|---|---|---|---|
| **Phase 0 决策冻结** | 确认 §十一 开放项（域名、产品、读写权限、是否双发、是否做 meta 包、SLA/RPO/RTO）；如需结构性变更先补 ADR | 决策记录见 §十二 + 本文状态更新（本批次采用推荐默认值，待业务确认项已标注） | 不适用 |
| **Phase 1 基础设施** | 部署 devpi/Verdaccio（或 Nexus/Artifactory）+ 反向代理 TLS + 持久卷 + 备份 + 监控；配置读写账号/token | 服务健康；HTTPS/鉴权/匿名写入拒绝验证；备份恢复演练 | 拆除/下线新服务，不改现有通道 |
| **Phase 2 试点发布** | 选 `xadmin-common` + `xadmin-io` + `@xadmin-io/sdk` 试点（使用已有 dry-run/构建产物）；上传到自建源；干净环境安装验证 | 3 个试点包可 `pip`/`uv`/`pnpm` 安装；版本/hash/入口验证通过；yank/回退演练 | 删除试点上传（按 registry 能力安全操作，不覆盖版本）；不影响公网通道 |
| **Phase 3 全量接入** | 13 个 PyPI 分发按顺序发布 + npm SDK/CLI；按 §六 改造 workflow/policy/secrets（需独立开发与测试）；发布后干净环境矩阵验证；离线导出/导入演练 | 全量包可从自建源安装；CI dry-run 与真实发布前检查通过；新增通道登记 [release-channels.md](release-channels.md) 与门禁；离线演练通过 | 切回公网源/既有 secrets；保留自建源只读备份；版本不回滚覆盖，按 yank/新版本处理 |
| **Phase 4 稳定运营** | 监控告警、备份演练、token 轮换、容量评估、事件响应、客户接入文档与支持流程 | 运维手册/on-call 流程；季度备份恢复演练记录；安全复核通过 | 按事件响应流程处理 |

> 注意：2026-12-21 实施批次已落地 xadmin-server 侧 PyPI 发布脚本（自建索引凭据/check-url 兼容 + Basic Auth 可选 secrets）+ workflow 发布后核验步骤 + `verify_pypi_publish.py` + 单测、客户端 npm registry/policy/workflow 与发布后核验、`ops/registry/` 参考部署、发布通道矩阵与 `check_release_channels.py`/`docs/ci-gates.md`/`docs/README.md` 登记。`ops/registry/` 已在 test 机（Ubuntu 24.04）实机验证：上传 `xadmin-common` 0.3.0 与 `@xadmin-io/sdk` 1.0.1、干净环境安装与哈希一致、匿名写 401 / 非白名单来源 403 / 非 `@xadmin-io` scope 403、备份恢复演练通过并清理；未验证项（正式域名/TLS、devpi 上游依赖端到端解析、离线导出导入、CI secrets 切换）不视为已通过。

## 十、验收清单（落地时逐项勾选）

**基础设施**
- [ ] 域名 TLS 有效、HTTP 拒绝或跳转 HTTPS、证书续期告警可用
- [ ] PyPI Simple API 与 npm registry 协议端点通过 `curl`/客户端基线探测
- [ ] 写接口匿名请求被拒绝；只读/写 token 权限隔离验证
- [ ] 持久数据与备份恢复演练通过（记录 RPO/RTO 与证据）

**PyPI**
- [ ] 13 个分发 `check` / `build` 通过（`release_pypi_package.py` / `release_kernel.py`）
- [ ] 按依赖顺序发布后，自建索引可见全部版本与正确元数据
- [ ] 全新 venv 使用单一 `--index-url` 安装 `xadmin-common`、`xadmin-io`、`xadmin-ai`、`xadmin-auth-extras` 等成功
- [ ] 依赖解析不依赖 `--extra-index-url`（或按安全决策验证）；hash 与构建产物一致
- [ ] `pip check`、模块导入、CLI 入口验证通过；离线导入/安装验证通过

**npm**
- [ ] `@xadmin-io/sdk` 与 `@xadmin-io/cli` 可发布到自建 registry；版本不可覆盖
- [ ] 全新 cache/空目录按 `.npmrc` 安装成功；`npm view` 版本与完整性正确；`xadmin-ext --help`（或包提供 CLI）可执行
- [ ] 如启用 provenance：公网 npmjs 保持开启、自建源按能力显式配置并有记录

**治理与文档**
- [ ] 发布只由 CI 产出；SBOM/校验和/Release 记录可追溯；应急本地发布有审计
- [ ] 凭据无泄露（仓库/文档/日志/命令历史）；轮换与吊销流程已验证
- [ ] 更新 [release-channels.md](release-channels.md)（新增通道/目的地）、接入指南与运维文档；相关门禁通过
- [ ] 监控/告警/备份/事件响应文档与演练证据齐全

## 十一、开放决策（实施前需确认）

> 每项推荐默认值与待业务最终确认标记见 §十二；未确认前按 §十二 默认值实施，不切换现有公网 secrets。

1. **域名与品牌**：`pypi.<domain>` / `npm.<domain>` 的正式域名与证书归属；是否区分内网/公网地址。
2. **产品选型**：devpi + Verdaccio 自建，还是公司已有 Nexus/Artifactory；HA/容量/SLA 需求。
3. **读取权限**：公开匿名读取、客户 token、IP 白名单或混合；是否需要按客户做下载审计/配额。
4. **发布策略**：只发自建源，还是公网 PyPI/npm + 自建源双发；双发的主次与构建产物复用方式。
5. **npm provenance**：自建 registry 是否支持 OIDC provenance；不支持时公网/自建分别的开关策略与合规记录。
6. **Meta 包**：是否提供类似 `xadmin-full` 的聚合 Python 分发包（依赖组合官方 app 包），方便一条命令安装；是否只做索引文档推荐。
7. **离线策略**：索引级导出 vs 包级同步；air-gapped 客户介质格式、校验与更新频率。
8. **凭据管理**：GitHub secrets 的名称/归属与轮换责任人；是否迁移到组织级 secret / vault。
9. **运维归属**：服务 owner、监控告警接收方、备份演练周期、故障分级与客户通知口径。
10. **与现有通道的关系**：是否调整 `release-channels.md` 的唯一性定义（新增自建仓库目的地后，原公网通道保留为上游/开源分发还是并存）。

## 十二、Phase 0 决策记录（2026-12-21 实施批次）

> 说明：以下为 §十一 十项开放决策的**推荐默认值**，本批次按默认值落地脚本/门禁/文档；「待确认」表示业务最终拍板并可能需要回写域名、secrets 或运维 Runbook，未确认前不切换现有公网发布通道。

| 编号 | 议题 | Phase 0 推荐默认值（本批次采用） | 是否需业务最终确认 | 落地状态 |
|---|---|---|---|---|
| 1 | 域名与品牌 | 先用占位变量 `pypi.<domain>` / `npm.<domain>`，**不写死真实域名**；索引/registry 地址一律经 GitHub secrets 或环境变量注入，内网/公网地址可按环境切换 | **已随选型收敛**（默认托管：无需自建域名/证书；启用自建备选时再确认正式域名、证书归属与内/公网划分） | 文档与脚本均使用环境变量，无硬编码域名 |
| 2 | 产品选型 | **默认托管优先，自建备选**：公网/开源分发直发 PyPI + npmjs；需要私有读取优先复用企业已有制品库或支持 PyPI + npm 的托管服务（注意 GitHub Packages 目前无原生 PyPI 源）；**仅当内网/离线（air-gapped）或数据主权为硬需求时使用 `ops/registry/` 自建栈**（devpi + Verdaccio + 单机 Docker Compose，或私有化部署的 Artifactory/Nexus） | **已确认（2026-12-21 业务决策）**；托管服务具体选型/配额/HA/SLA 在采购落地时确认 | `ops/registry/` 保留为参考部署与离线备选（已实机验证）；发布脚本按通用 PyPI 兼容 + npm 接口实现，切换托管仅改 URL/secrets |
| 3 | 读取权限 | 默认**私有只读 token**；公网匿名读取暂不开放（后续可按客户/网络策略放开或加 IP 白名单） | **待托管/自建落地时确认**（客户读取方式、公网匿名策略、下载审计/配额） | 发布后核验支持 token / Basic Auth / 匿名读取环境；只读凭据不进 CI |
| 4 | 发布策略 | 公网通道保留不变（PyPI + npmjs 作为开源分发/上游）；需要私有源时分发目的地按环境变量指向企业制品库或托管服务；如需双发（公网 + 私有源）拆独立 mirror job（可后置），复用同一构建产物、不重复构建 | **默认已采用；双发开关/主次顺序待托管落地时确认** | `publish-pypi.yml` / `publish-kernel.yml` 通过环境变量指向任意 PyPI 兼容索引；未改现有公网 secrets |
| 5 | npm provenance | 公网 npmjs 保持 `--provenance` 开启；**自建源显式关闭 provenance 并在发布记录中标注**（不得默认全局关闭）；托管源是否支持 OIDC provenance 在选型时逐项确认 | **待托管选型时确认**（合规记录口径） | client 侧同批约定；server 侧门禁登记凭据名称 |
| 6 | Meta 包 | **暂不提供** `xadmin-full` 类聚合 Python 分发包，仅在索引/文档推荐组合安装命令 | **待确认**（后续是否需要一键安装） | 未新增分发名/tag 前缀，13 个 PyPI 分发清单不变 |
| 7 | 离线策略 | **索引级导出为主**（devpi/制品库导出导入）；包级用 `pip download` + `npm pack` 生成 wheel/sdist/tarball 与 `SHA256SUMS`/SRI 清单，air-gapped 介质按此流转；启用自建备选时按此执行 | **待自建备选启用时确认**（客户介质格式、更新频率与校验流程） | 沿用 §4.4/§5.3 方案；验收清单待实机演练 |
| 8 | 凭据管理 | 沿用 GitHub repository secrets；PyPI 使用现有 5 组 `*_PUBLISH_URL` / `*_PUBLISH_TOKEN`（Basic Auth 源用可选共用 secrets `XADMIN_PYPI_PUBLISH_USERNAME` + `XADMIN_PYPI_PUBLISH_PASSWORD`，workflow 映射为 `UV_PUBLISH_USERNAME` + `UV_PUBLISH_PASSWORD`）；新增 npm 凭据名固定为 **`XADMIN_NPM_REGISTRY_URL` / `XADMIN_NPM_PUBLISH_TOKEN`**；轮换责任人待定 | **待托管落地时确认**（责任人、轮换周期、是否迁组织级 secret/vault） | 名称已写入矩阵与门禁；脚本/测试断言凭据不落 argv 与日志 |
| 9 | 运维归属 | 默认托管服务由厂商运维（SLA 按采购约定）；`ops/registry/` 自建备选才需要单机 Docker Compose 部署 + 备份脚本 + **季度备份恢复演练** + 监控告警 | **已随选型收敛**（托管：选型时确认 SLA/支持渠道；自建备选启用时再确认 owner/RPO/RTO） | 部署参考与运维 Runbook 由部署批次在 `ops/registry/` 维护 |
| 10 | 与现有通道的关系 | 自建/托管仓库都是**新增分发目的地**，不改变版本事实源、专属 tag、发布顺序与 dry-run 口径；[release-channels.md](release-channels.md) 保持唯一矩阵，公网通道保留为开源分发/上游 | 已采用（如业务坚持调整唯一性定义再回写矩阵） | 矩阵新增「新增分发目的地」章节与凭据行，`check_release_channels.py` 增加登记校验 |

**2026-12-21 方案选型回写（业务决策）**：

- **默认推荐并采纳托管优先**：① 只面向公网/开源用户 → 直发 PyPI + npmjs（零运维、生态标准、npm 保留 provenance）；② 需要私有读取且公司已有制品库 → 复用已有 Nexus/Artifactory/云厂商制品库；③ 需要私有但不想运维 → 选支持 PyPI + npm 的托管服务（避开不支持 PyPI 的 GitHub Packages）；④ 仅当核心客户为内网/air-gapped 或要求数据完全自主时，才启用 `ops/registry/` 自建栈（或私有化部署 Artifactory/Nexus）。
- **当前执行姿态**：不自建生产实例、不新增服务器/域名/证书、不切换现有公网 secrets；`ops/registry/` 与自建链路（`verify-publish`、`verify-published-package.mjs`、Basic Auth/`XADMIN_NPM_PUBLISH_TOKEN` 支持）保留为离线备选，方案切换只需改 URL 与 secrets，无需改代码。
- **待确认清单（收敛后）**：6（Meta 包是否需要）、7（自建备选启用时的离线介质流程）；3/4/5/8（读取权限、双发开关、provenance 合规口径、凭据归属与轮换）在托管服务选型落地时确认；1/2/9（域名/证书、托管选型/配额/SLA、运维归属）随托管落地或自建启用分别确认。
- **依据**：托管对象仅 13 个 PyPI 包 + 2 个 npm 包且发布频率低；迁移/发布链路已按通用接口实现；自建单机的证书、备份恢复、升级、安全补丁与单点故障是长期隐性成本，当前域名归属与运维 owner 均未确定。
- **xadmin 侧形态边界（2026-12-21 评审确认）**：自建 PyPI / npm 仓库**不**做成 xadmin 模块或插件，也**不**新增后台管理面；registry 协议 / 存储 / 流式下载 / 上游代理 / 备份恢复由独立制品库承担（`ops/registry/` 参考栈或企业 Nexus / Artifactory），xadmin 仅保留发布脚本、门禁与文档集成。评估结论与插件市场的关系见 [插件市场方案](../plans/插件市场方案-2026.12.md) §2.4。

---

> 维护约定：本文为方案与 Phase 0 决策记录，落地实施时按阶段回写实际选型、域名、secrets 名称、验收证据与运维 Runbook；涉及新增发布通道时同步 [release-channels.md](release-channels.md)、五个仓库的相关指南与 `check_release_channels.py` 门禁。
