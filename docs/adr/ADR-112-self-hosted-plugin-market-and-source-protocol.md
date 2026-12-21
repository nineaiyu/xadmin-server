# ADR-112：自托管插件市场与插件源协议

- 状态：**已接受**
- 日期：2026-12-21
- 关联：[ADR-045](ADR-045-modular-trimmable-architecture.md)（D1 修订）、
  [ADR-104](ADR-104-package-module-architecture.md)（统一包 / 模块模型）、
  [ADR-105](ADR-105-unified-manifest-and-compatibility.md)（清单与兼容策略）、
  [ADR-107](ADR-107-distro-lock-offline-package-signing.md)（离线包签名与分发，修订）、
  [ADR-109](ADR-109-plugin-runtime-framework.md)（插件运行时框架，修订）、
  [ADR-110](ADR-110-official-package-trimming.md)（官方包级摘除）、
  [ADR-111](ADR-111-official-package-independent-versioning.md)（官方包独立版本与分发）、
  [插件市场方案-2026.12.md](../plans/插件市场方案-2026.12.md)（技术方案与分期验收）、
  [self-hosted-registry.md](../ops/self-hosted-registry.md) §十二（自建 PyPI / npm 仓库边界）、
  [plugin-distribution-and-ops.md](../guide/plugin-distribution-and-ops.md)（运维与 HTTP 端点）

## 一、背景

既有决策对「插件市场」保持否定：ADR-045 D1「明确不做插件市场与在线安装」、
ADR-107「不做公共插件市场」、ADR-109 触发条件「需要公网插件市场、插件计费或远程签名信任升级」。
这些表述在当时的语境下指向的是**公共交易市场 / 在线支付 / 平台级账号体系**，而不是管理员
自托管的插件发现与分发入口。

2026-12-21 现场实测与评审结论：

- 官方 18 个包均为 Django app「installed」形态，随镜像交付，只能在模块管理启停，市场页看不到；
  运行时插件目录默认 `plugins_runtime`，演示栈既无目录也无已装 `.xadminpkg`；
  扩展管理（`extensions/acme-demo/1.0.0`）与运行时上传各自为政，没有目录 / 更新 / 评价概念；
- 既有能力可直接复用：`.xadminpkg` 打包 / 校验 / 签名 / SBOM、`RuntimePluginHost` 安装 / 升级 /
  回滚 / 卸载、`trust_store`（默认 `signed-only`）、`PackagePermissionGrant`、`PackageArtifact`
  与多节点收敛、`discover_package_records()`、`record_plugin_audit`、`register_as_period_task`；
- **管理员自托管插件市场**（目录发现 + 插件源 + 在线安装升级 + 更新检测 + 评价审核）与
  「公共交易市场 / 在线支付 / 账号体系」是两件事：市场只做发现与元数据，所有安装 / 升级 /
  启停仍走既有签名、授权账本与沙箱信任链，不引入新的信任根。

同期评审还确认了自建 PyPI / npm 仓库的边界（[self-hosted-registry.md](../ops/self-hosted-registry.md) §十二）：
默认托管优先，自建栈仅为内网 / air-gapped 备选，不在 xadmin 内实现 registry 协议或管理面。

## 二、决策

### D1 交付形态：独立官方包 `xadmin-market`

- 插件市场以**独立官方包** `xadmin-market` 交付：包 id / Django app 名 `plugin_market`，
  清单 `backend.assembly: optional`，包内声明模块 `plugin_market`（`level: optional`，`full`
  预设全开；是否进 `standard` 预设实施时按预设矩阵确认）。
- 走 **Django app（installed）通道**：自带模型 / 迁移 / 种子 / DRF 视图 / 周期任务；
  前端为 bundled 模块与新菜单页 `PluginMarket`（系统管理目录下，path `/system/plugin-market/index`，
  组件 `system/plugin-market/index`），i18n 命名空间 `pluginMarket`；不改现有插件管理页
  `SystemPlugin`（仍归 devtools 的 `devtools` 模块），两页互链。
- 独立版本与分发：分发名 `xadmin-market`，专属 tag 前缀 `xadmin-market-v`，走既有 PyPI 兼容索引与
  `publish-pypi.yml`（ADR-111），不复用平台 `v*` tag。
- **不做 runtime `.xadminpkg` 插件，不放进 `devtools` 内核**：
  - runtime 通道解析期拒绝 `models` / `migrations`，且不能贡献 Celery 周期任务，无法承载市场的表与
    定时刷新；市场本身是安装 / 验签 / 授权信任链入口，不能依赖被它管理的宿主去加载；
    按 [extension-primitives.md](../architecture/extension-primitives.md) §一原语选择矩阵应走 Django app 通道；
  - `devtools` 为 `assembly: core`（模块裁剪只拦运行时六层，后端代码仍随核心包进镜像）；独立官方包可按
    `PACKAGE_DISABLE` / `PACKAGE_PROFILE` 整体摘除，并走独立版本与发布通道（ADR-110 / ADR-111）。

### D2 插件源与索引协议

源类型（`PluginMarketSource.source_type`，`builtin` 为虚拟不落表）：

| 类型 | `source_type` | 说明 |
| --- | --- | --- |
| 官方内置包 | `builtin`（虚拟） | `discover_package_records()` 现场投影，只读，不可安装 / 删除；跳转模块管理启停 |
| 官方静态索引源 | `index`（默认内置一条 `is_system=true`） | 只读不可删、不可改 URL / 类型，仅可刷新；`enabled` 可切换 |
| 自定义索引源 | `index` | 管理员新增；URL 仅 `http(s)`、禁 userinfo；默认拒绝回环 / 私网 / 链路本地 / 元数据地址，需显式 `allow_private_network=true`；可选 `allowed_hosts[]` 与 Token 引用 |
| GitHub Releases 源 | `github` | `repo`（`owner/name`）、`asset_pattern`（默认 `*.xadminpkg`）、`include_prereleases`（默认 false）、`max_releases`（默认 20，上限 50）；**仅解析 Release 的 `.xadminpkg` 资产**，`draft` 跳过、`prerelease` 默认跳过 |
| 本机上传 | 不落源表 | 保留既有 `/api/xadmin/plugins/install|upgrade`（multipart，≤20 MiB） |

索引协议 `xadmin-plugin-index.json`（`schemaVersion: 1`）：

- 顶层：`schemaVersion` / `source{id,name}` / `generatedAt` / `plugins[]`；
- 插件：`id` / `name` / `summary` / `description` / `categories[]` / `tags[]` / `author` / `license` /
  `homepage` / `repository` / `icon` / `latest` / `versions[]`；
- 版本：`version` / `host` / `sdk{backend}` / `publishedAt` / `size` / `sha256` / `signature{algorithm,keyId,value}` /
  `downloadUrl` / `permissions[]` / `changelog` / `deprecated`；可选索引自身 `index_signature`（Phase 3，
  防篡改目录，**不替代包签名**）；
- 约束：`downloadUrl` 支持相对索引 URL 解析或绝对 URL，绝对 URL 主机必须落在「源 URL 主机 +
  源配置 `allowed_hosts` + 该源类型固定白名单（GitHub 仅 `github.com` / `objects.githubusercontent.com` /
  `release-assets.githubusercontent.com`，重定向逐跳校验）」内；每源条目 ≤500、每插件版本 ≤50、
  描述 ≤8 KB、图标 ≤512 KB、索引 ≤2 MiB（`XADMIN_PLUGIN_MARKET_INDEX_MAX_BYTES`），超限按
  `XADM-PKG-441`；兼容性用既有 `validate_package_manifest(..., host_version=)` 语义过滤，不兼容版本
  可查看但标记不可装；
- **索引是不可信元数据**：只做展示与候选，不执行、不信任；安装后以归档内 `xadmin.json` 为准，
  强制比对归档清单 `id` / `version` 与请求条目一致（不一致 `XADM-PKG-443`）；
- GitHub 摘要来源优先级：① Release asset `digest`（`sha256:<hex>`）；② 同名 `.sha256` 旁路资产；
  ③ 源配置 `pinned_sha256`（按版本映射）。三者皆无 → 条目标记不可安装并记录源问题，不做「盲信下载」；
  403 / 429 限流写 `last_error` 并在 UI 提示重置时间；Token 不入库明文（DB 只存敏感配置键名，值走敏感配置
  加密存储或 `XADMIN_PLUGIN_MARKET_GITHUB_TOKEN` 兜底，API 只回显「已配置 / 掩码」）；
- 刷新失败保留旧快照，仅更新 `last_error`（`XADM-PKG-440`），不清空目录。

### D3 信任链不变

在线安装 / 升级严格复用既有链路，不新造信任根：

1. 校验权限、源 / 条目存在与版本兼容（`XADM-PKG-442`）；`fetcher` 下载归档到临时目录（默认上限
   20 MiB 与 `XADMIN_PLUGIN_UPLOAD_MAX_BYTES` 一致、连接 / 读取超时、重定向跳数与主机白名单、
   SSRF 防护：解析与每次重定向都重新校验 IP / 主机）；
2. 计算下载字节 `sha256` 与索引条目比对，解析归档清单校验 `id` / `version` 与请求一致
   （不一致 `XADM-PKG-443`）；失败不落半截，临时目录随请求清理；
3. Ed25519 验签（沿用 `trust_store` 与 `XADMIN_PACKAGE_SIGNATURE_POLICY`，生产默认 `signed-only`，
   未签名仅显式 `allow-unsigned`；`XADM-PKG-403`）；
4. 经契约缝（D5）调用宿主 `install_archive` / `upgrade_archive`：安全解包、`validate_package_registry`、
   原子落盘、`PackageInstallation` + `PackageArtifact`（多节点收敛沿用）；**不绕过**
   `PackagePermissionGrant` / `PermissionPolicy`（严格模式空授权 fail-closed，沿用 `XADM-PKG-410` /
   `execution_denial` 语义）、沙箱与 `bump_permission_generation()`；
5. 市场层追加 `record_plugin_audit`（`market_install` / `market_upgrade`，detail 含 `source_id` /
   `package_id` / `version` / `sha256` / `problems`）；源变更与审核写 `OperationLog`（带 `request.user`）。

授权管理衔接：新增 `GET/PUT /api/xadmin/plugins/<id>/grants`（权限点 `listGrants:SystemPlugin` /
`updateGrants:SystemPlugin`，复用既有 grant 服务、`bump_permission_generation()`、审计与 fail-closed 语义），
否则严格模式下市场装完无法在页面启用。安装确认弹层展示清单 `permissions` 与当前授权态；插件管理页提供授权管理入口。

评价与审核：`PluginMarketReview` 本地存储（`package_id` + `user` 唯一，每用户每插件一条可编辑覆盖）；
`rating` 1~5 整数、`content` ≤2000 字纯文本（Vue 插值 / `textContent`，不 v-html，不做 HTML / Markdown
渲染）；默认发布即展示（`status=published`），管理员可 `hidden`；设置
`XADMIN_PLUGIN_MARKET_REVIEW_PREMODERATE=1` 时写入 `pending` 先审后发（默认关闭）；
评价提交按用户 30/min 限流；详情只展示 `published`，`pending` / `hidden` 仅管理端
`list:PluginMarketReview` 可见。

接口与权限：全部挂 `/api/xadmin/plugin-market/`（不复用 `/api/xadmin/plugins/market/...`，避免既有权限
正则 `api/xadmin/plugins/(?P<pk>[^/.]+)$` 把 `market` 当作插件 id），DRF 默认鉴权 + 菜单权限点，种子落
`plugin_market/seeds/`，共 14 个权限点：
- `PluginMarket`：`catalog` / `retrieve` / `updates` / `install` / `upgrade` / `review`（6）；
- `PluginMarketSource`：`list` / `create` / `update` / `remove` / `refresh` / `test`（6）；
- `PluginMarketReview`：`list` / `moderate`（2）。

周期任务 `refresh_plugin_market_sources_job`（`register_as_period_task`，默认 6h，
`XADMIN_PLUGIN_MARKET_REFRESH_SECONDS` 覆盖，0 关闭自动刷新仍可手动）；单源刷新加锁避免并发覆盖。
模块裁剪：路由前缀 `^/api/xadmin/plugin-market` 归 `plugin_market` 模块（`depends: ["core_rbac", "plugin_runtime"]`）；
模块停用后市场 API 全 404、周期刷新跳过（保留表数据，重新启用恢复）；`plugin_runtime` 停用时市场因依赖 /
契约不可用而失败；`PACKAGE_DISABLE=plugin_market` 整体摘除。

问题码（登记于 `docs/exception-handling.md`）：

| 码 | 含义 |
| --- | --- |
| `XADM-PKG-440` | 插件源不可达 / 超时 / HTTP 错误 / 限流 |
| `XADM-PKG-441` | 索引格式非法 / 字段越界 / 超出上限 |
| `XADM-PKG-442` | 条目或版本不存在 / 与当前宿主或 SDK 不兼容 |
| `XADM-PKG-443` | 下载归档 sha256 或包内清单 `id`/`version` 与索引不一致 |
| `XADM-PKG-444` | 下载被拒（大小超限 / 主机不在白名单 / 非法重定向 / 私网拦截） |
| `XADM-PKG-445` | 源配置非法 / 重名 / 官方源不可改删 |
| `XADM-PKG-446` | 评价非法（评分越界 / 内容超长 / 无权限） |

既有安装 / 验签 / 兼容问题码（`401` / `402` / `403` / `406` / `409` / `410` / `427` / `428` 等）原样透传。

### D4 自建 PyPI / npm 仓库不做 xadmin 组件

- **不做成 xadmin 模块 / 插件，不做管理面，不在 xadmin 内实现 registry 协议**；
- 消费端是 `pip/uv/pnpm/npm` 与 CI，不是后台用户；协议 / 大文件流式 / 上游代理 / 备份恢复属于专用制品库职责；
- 保持 [self-hosted-registry.md](../ops/self-hosted-registry.md) §十二 的决策：默认托管优先，`ops/registry/`
  （devpi + Verdaccio）自建栈仅内网 / air-gapped 备选；xadmin 侧只维护发布脚本、门禁与文档。

### D5 契约缝 `devtools.contracts.plugin_runtime_admin`

- 宿主动作经 `devtools.contracts` 的契约门面提供（PEP 562 惰性转发，不复制实现）：
  `list_installed_packages` / `list_runtime_plugins` / `runtime_status` / `runtime_install_archive` /
  `runtime_upgrade_archive` / `runtime_rollback` / `runtime_remove_archive` / `trusted_keys` /
  `package_signature_policy` / `record_plugin_audit`（及授权读写）；
  `devtools/xadmin.json` 的 `contracts.provides` 声明 `plugin_runtime_admin` v1，
  `plugin_market/xadmin.json` 的 `contracts.requires` 要求该主版本；
- 跨包只走契约（不 import `devtools.services.*` / `devtools.models`），由 `check_cross_app_imports.py` 守护；
  不足时补缝而非放宽门禁。

## 三、安全边界

| 风险 | 控制 |
| --- | --- |
| SSRF / 内网探测 | 源 URL 仅 `http(s)`、禁 userinfo；默认拒绝回环 / 私网 / 链路本地 / 元数据地址，需源级 `allow_private_network=true` 显式开启；解析与每次重定向重校验；下载 URL 主机限源主机 / `allowed_hosts` / 类型白名单 |
| 恶意索引 / 供应链 | 索引视为不可信元数据（长度 / 数量 / 类型上限、不执行）；下载后强制 sha256 + 包内清单 `id`/`version` 一致 + Ed25519 验签（默认 `signed-only`）；GitHub 只认 Release 资产且摘要必填 |
| 大文件 / 压缩炸弹 / 超时 | 索引 ≤2 MiB、归档 ≤`XADMIN_PLUGIN_UPLOAD_MAX_BYTES`（默认 20 MiB）；连接 / 读取超时与并发上限；归档内部限制沿用 `verify_archive`（4096 条目 / 32 MiB 单条 / 128 MiB 累计 / 压缩比 200） |
| 权限提升与凭据 | 不绕过 `PackagePermissionGrant` / `PermissionPolicy`（严格模式空授权 fail-closed、空授权 `XADM-PKG-410`）；源 Token 走敏感配置加密 / 环境变量引用，API 只回掩码，日志不打印 Token 与查询串 |
| 评价 UGC | 纯文本渲染防 XSS；长度 / 评分校验；每用户每插件唯一；频率限制；管理员可隐藏；不做 HTML / Markdown 渲染 |
| 前端直连第三方源 | 所有外发请求由后端代理，不扩张 CSP `connect-src`、不向浏览器暴露源 Token |
| 越权与审计 | 全部端点挂权限点；源变更 / 安装 / 升级 / 审核写 `OperationLog`（带 `request.user`） |
| 模块裁剪与缓存 | `^/api/xadmin/plugin-market` 归 `plugin_market` 模块，停用后 404 / 刷新任务跳过；首期以 DB 快照为准，不引入额外 Django cache 键 |

## 四、否决方案

- **公共交易市场 / 在线支付 / 账号体系**：与产品定位不符，并引入计费结算、平台级运营与评价水军对抗；
  **仍不做**（ADR-045 D1、ADR-107 的否定口径收窄到此类公共交易市场并对本决策继续有效）。
- **runtime `.xadminpkg` 插件承载市场**：runtime 通道无模型 / 迁移 / 周期任务（解析期拒绝 `models` /
  `migrations`），市场本身又是安装 / 验签 / 授权信任链入口，不能依赖被它管理的宿主加载。
- **放进 `devtools` / 写死内核**：`devtools` 为 `assembly: core` 不可摘除；独立官方包可按
  `PACKAGE_DISABLE` / `PACKAGE_PROFILE` 整体摘除，并走独立版本与发布通道（ADR-110 / ADR-111）。
- **xadmin 内置自建 PyPI/npm registry 协议 / 管理面**：消费端不在后台，协议与运维复杂度属制品库职责
  （见 D4 与 self-hosted-registry §十二）。
- **GitHub 源码分支直装 / 跟随默认分支**：不可复现、不可校验；只允许固定 Release 资产 + 摘要 + 签名。
- **无确认的自动升级 / 后台静默更新**：安装与升级始终是管理员显式动作。

## 五、后果

- 新增一个官方包注册点：`packages/xadmin-common/common/core/package/assembly.py` 的 `OFFICIAL_PACKAGE_IDS` 增 `plugin_market`；
  根 `pyproject.toml`（依赖 / `[tool.uv.sources]` editable / mypy 文件面）、Dockerfile 的 `PYTHONPATH`；
  PyPI 发布规格与 tag 前缀（`release_pypi_artifacts.py::PACKAGE_SPECS`、`release_pypi_tags.py::TAG_PREFIXES`
  的 `xadmin-market-v`、`publish-pypi.yml` choices）；官方包快照测试、依赖清单与
  `check_plugin_compat_matrix.py` 清单；`docs/ops/official-package-release.md` 与 `docs/ops/release-channels.md`。
- 带来发行工程成本（独立版本、wheel 发布、镜像 `PYTHONPATH`、快照 / 兼容矩阵门禁）；约 3 张新表
  （`PluginMarketSource` / `PluginMarketEntry` / `PluginMarketReview`）、约 6 个前端组件、14 个权限点、
  新增契约缝 `devtools.contracts.plugin_runtime_admin` v1。
- 管理员获得可自托管的多源目录、更新检测、在线安装 / 升级与评价审核；现有插件管理页
  （已安装 / 扩展管理 / 本机上传）与 `SystemPlugin` 菜单保持不变，两页互链。
- 官方 installed 包仍走镜像 + `xadmin distro` / PyPI 分发，市场只读展示并跳转模块管理，**不纳入在线安装**。
- 迁移仅新增 `plugin_market/migrations/0001_initial.py`，不改 6.0.0 已合并的既有迁移基线；
  `makemigrations --check --dry-run` 必须输出 `No changes detected`。
- 外部网络不作为测试依赖：索引 / GitHub / 下载全走可注入 fetcher 与本地桩，真实网络仅人工验证。

## 六、与 ADR-045 / ADR-104 / ADR-107 / ADR-109 的关系

- **修订而非推翻**：ADR-045 D1「不做插件市场与在线安装」、ADR-107「不做公共插件市场」、ADR-109
  触发条件「公网插件市场」中的「插件市场」口径收窄为「公共交易市场 / 在线支付 / 平台级账号体系」；
  **仍不做公共交易市场**，但允许管理员自托管插件市场（本 ADR，独立官方包可选装配）。
- 信任链与既有决策一致：`.xadminpkg` 签名 / 摘要与离线分发沿用 ADR-107；沙箱 / 权限上下文 /
  授权账本沿用 ADR-109；包与模块模型沿用 ADR-104 / ADR-105；官方包独立版本、分发与摘除沿用
  ADR-110 / ADR-111。
- 自建 PyPI/npm 仓库边界与 ADR-104/112 一致：不在 xadmin 内做管理面或模块/插件（self-hosted-registry §十二）。

## 七、触发条件（命中后复审本 ADR）

- 需要引入公共交易市场、在线支付、计费或第三方账号体系；
- 索引自身签名、多信任根或 sigstore 等第二签名体系落地 / 变更；
- 官方源托管位置、GitHub 源策略或评价内容合规要求发生实质变化；
- 官方 installed 包需要纳入在线安装 / 升级（超出「只读展示 + 跳转模块管理」范围）。
