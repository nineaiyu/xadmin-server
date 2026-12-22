# xadmin 6.0.0 发布清单（发版台账）

> 状态行：**2026-12-22 收口完成（dev，含源码插件与最小核心批次）**——6.0.0 代码与验证已在
> `feature/plugin_architecture_20261216`（server / client / docs）与 `dev`（installer / web）
> 完成并合并推送至 **dev**（server `4d85bc75` 起、后续 `99d6ef2c` / `17c286b4` / `69ce6cf9`；
> client `d5849913a` 起、后续 `5060a219b` / `7aab508d5`；installer `410f054` → 收口 `0abdcd4`
> （随后 `bcf803a` 精简 AGENTS 行数）、web `54f426f`、docs feature `c493008` → 收口 `bc3a808`；
> 含基座镜像 workflow 的 Dockerfile 回写提交 `81dca32d` / `91a205591`）；按用户指令
> **未动 main、未打 `v6.0.0` tag、未执行任何发布动作**，正式发版待用户授权后按 §五 执行。
> 本版为**大版本**：插件体系与模块化架构全量落地（统一清单、运行时框架、扩展点、权限与信任、
> 官方包级摘除与独立版本化分发、统一归档与独立 CLI/SDK、自建 PyPI/npm 仓库发布链路），
> 收口权限内核与数据/字段权限分级；2026-12-22 追加最小核心源码导出、`xadmin plugin` 源码插件
> 安装器、`ldap`/`ops_monitor`/`datamask` 模型与表迁入源码插件包（ADR-113，不兼容旧表名/
> 旧数据）、扩展语言包按需懒加载与客户端扩展源码插件化（官方包清单 22 包 / 26 模块）。

## 一、发布结论

**待发布（准备态）**。`server/const.py` 的 `VERSION`、client `package.json` 的 `version`、
`platform-config.json`、docs `guide/demo.md` 等版本同步面均为 `6.0.0`；`v6.0.0` tag 与 main
分支尚未操作。目标机（6.0.0 干净安装 / 5.1.1 旧库按 upgrade-stock §三 清库重建与回灌 /
生产镜像构建）验证尚未执行，属正式发布前目标机门禁。

## 二、改动清单

| 仓库 | 分支 | 内容 |
|------|------|------|
| `xadmin-server` | `feature/plugin_architecture_20261216` → `dev` | 6.0.0 全套：统一包清单 `xadmin.json`（schemaVersion 2）与包/模块注册表、插件运行时框架（DI / 扩展点 / 沙箱 / 生命周期 / 热重载与持久 worker）、权限与信任（授权账本、严格模式、`.xadminpkg` 校验/签名/本地完整性）、统一归档与 `xadmin runtime` / `distro` CLI；官方 app 迁入 `packages/xadmin-*`；官方包级摘除（ADR-110，`PACKAGE_DISABLE` / `PACKAGE_PROFILE` 与 6 个可摘包）；官方包独立版本化与发布链路（ADR-111、`strip_disabled_packages.py` 镜像/Distro 硬剥离）；扩展点唯一化与 SDK 2 契约收口（移除 capability 兼容层、`HostState`/`RuntimeHostContract`/`LifecycleState`）；权限内核收敛与声明式权限码双轨、角色数据权限与字段只读分级；T54 open-platform 阶段 3 余项（3 个内核契约提供方切 `open_platform.contracts`）；自建 PyPI 仓库发布适配与 `verify-publish` 核验、`ops/registry/` 参考部署。**2026-12-22 追加**：最小核心源码导出 `scripts/export_minimal_source.py`（10 个可选官方包仅留 `xadmin.json` 存根、默认开发 DEBUG 配置）、`xadmin plugin install/list/remove`（目录 / zip / tar.gz / `file://` git、依赖闭包、冲突 `--force`、台账与回滚、`verify_minimal_source_install.py`）、`build_official_plugin_sources.py` 官方源码包批量归档 + 手动 Actions workflow（仅 artifact）、`ldap`/`ops_monitor`/`datamask` 模型/迁移/种子/admin 全量迁包（`LdapUserBinding`→`ldap_ldapuserbinding`、`Monitor`/`MonitorAlert`→`ops_monitor_monitor`/`ops_monitor_monitoralert`、`DataMaskRule`→`datamask_datamaskrule`，新增 `ops_monitor.contracts`/`datamask.contracts` 与摘包空实现），官方包清单 22 包 / 26 模块 |
| `xadmin-client` | `feature/plugin_architecture_20261216` → `dev` | 插件管理页与运行时扩展加载器、SDK 自包含 bundle（SDK 2）、角色数据权限/字段只读/权限预览页面、`VITE_PACKAGE_DISABLE` 包级构建裁剪与模块清单、摘包态 E2E 与 `package-trim` CI、npm 自建 registry 支持（`XADMIN_NPM_REGISTRY_URL` / `XADMIN_NPM_PUBLISH_TOKEN`、provenance 策略、发布后核验 `verify-published-package.mjs`）、视觉/E2E 稳定性修复。**2026-12-22 追加**：官方前端统一迁至 `src/extensions/**` 并新增 `ldap`/`ops_monitor`/`datamask` 扩展（`src/modules/manifest.json` 22 包 / 26 模块）；扩展语言包按需懒加载（首屏 i18n 账本 55.6 KB、closure 533.6 KB）；新增 `check-core-extension-boundary.mjs` 核心禁止静态依赖扩展门禁；共享 API/类型下沉（`chat/sharedTypes`、`system/monitorShared`） |
| `xadmin-installer` | `dev` | 包级 profile（`config package-profile`）、插件隔离档（`PLUGIN_ISOLATION=1/2` 与 Ubuntu userns 提示）、bwrap worker 隔离 compose 档、离线包生命周期（verify/install/upgrade/remove）与升级健康检查加固、compose `PYTHONPATH` 同步；收口 `0abdcd4` 移除 6.0 旧升级链并补大版本门禁（随后 `bcf803a` 精简 AGENTS 行数） |
| `xadmin-web` | `dev` | CSP 同步放行 `blob:` 与内联 importmap 哈希、health/robots 安全头修复、nginx 基础镜像升级 |
| `xadmin-docs` | `feature/plugin_architecture_20261216` | 6.0.0 插件开发文档与 API 参考（后端/前端/CLI/沙箱/分发运维）、权限与模块裁剪文档同步、版本事实 `v6.0.0`；收口 `bc3a808` 将 6.0 升级文档改为清库重建口径并移除旧升级工具说明 |

## 三、升级注意（破坏性变更与迁移）

- **BREAKING：`ldap` / `ops_monitor` / `datamask` 模型与表归属迁入官方源码插件包（ADR-113）**：
  `LdapUserBinding` → `ldap_ldapuserbinding`、`Monitor` / `MonitorAlert` →
  `ops_monitor_monitor` / `ops_monitor_monitoralert`、`DataMaskRule` → `datamask_datamaskrule`；
  核心 `identity` / `system` / `audit` 初始迁移不再创建这些表，源码插件包自带 `0001_initial`；
  移除 `identity/ldap` 代理目录与旧任务名（LDAP 任务统一为 `ldap.tasks.sync_ldap_directory_job`）。
  **6.0 不兼容旧表名 / 旧数据**：5.x / 4.x 存量库升级到 6.0.0 统一按
  [upgrade-stock.md](../ops/upgrade-stock.md) §三「备份 + 清库重建 + 数据回灌」处理；
  安装器 `verify_upgrade_version` 对目标 ≥ 6.0.0 且当前 < 6.0.0 直接阻断并输出重建指引；
  `upgrade_check` / `legacy_align` / `upgrade_ledger` / `legacy_export` / `legacy_import` 等旧升级链
  工具已从 6.0 移除，历史口径不作为 6.0.0 存量库升级步骤。
- **BREAKING：v1 `plugin.json` 不再被发现**，只发现 v2 `xadmin.json`（`schemaVersion: 2`）；
  存量第三方插件须按 v2 格式准备 `xadmin.json` → `xadmin package validate` → 重启 / 重新安装；
  6.0 不再提供 v1 清单自动迁移命令
  （详见 CHANGELOG 6.0.0 升级注意）。
- **BREAKING：capability 兼容层已移除**，通知渠道 / AI 动作 / 审批渲染器统一由标准扩展点承载；
  插件 SDK 代次升至 2（`sdk.backend: ">=2,<3"`，24 份清单同步）；官方包 / 示例 / 模板
  `host` 约束为 `>=6.0,<7`。
- **迁移基线重建（6.0.0 大版本收口）**：除 `common` 空基线外，核心业务 app 的迁移重建为单一
  初始基线（`audit` / `file` / `identity` / `ai` / `approval` / `dataset` / `demo` 跨 app 循环依赖
  app 由 Django 拆为 `0001_initial` + `0002_initial`）；`ldap` / `ops_monitor` / `datamask` 的模型与表
  归各自源码插件包并由包内 `0001_initial` 创建；6.0 新增结构（`devtools` 控制面表、权限/字段只读、
  文件哈希、用户角色规则等）全部并入新基线。**6.0.0 升级口径**：6.0 不兼容旧表名 / 旧数据，
  5.x / 4.x 存量库不要直接 `migrate`，按
  [upgrade-stock.md](../ops/upgrade-stock.md) §三 备份、清库重建、回灌；全新空库直接
  `migrate` 后执行 `python manage.py post_upgrade`（种子变更）。
- **最小核心与源码插件**：`scripts/export_minimal_source.py` 可导出最小核心源码树（仅保留核心
  7 个 root app 与内核包，可选官方包只留 `xadmin.json` 存根）；第三方源码插件通过
  `xadmin plugin install <dir|zip|tar.gz|git-url> --server-dir ... --client-dir ...` 安装到
  `<server>/plugins/<id>/` 与 `<client>/src/extensions/<ext>/` 并完成配置、迁移、种子、doctor 与
  台账；官方源码插件归档由 `scripts/build_official_plugin_sources.py` 生成（手动 workflow 仅产出
  artifact）。源码插件是开发期受信通道，不替代 `.xadminpkg` runtime 插件通道。
- **官方包与模块**：官方包清单 22 包 / 26 模块（含新增 `ldap` / `ops_monitor` / `datamask` 可选包
  [`ops_monitor` 模块 id 为 `ops`] 与 `oauth_server` 模块）；`PACKAGE_DISABLE` / `PACKAGE_PROFILE`
  默认 `full` 行为不变；`captcha` / `mfa` 保留内核常驻。
- **npm 发布策略**：npmjs 公网发布强制 `--provenance`（不再接受仅 `--otp` 直发）；自建 registry
  必须经仓库 secret `XADMIN_NPM_REGISTRY_URL` 显式配置并 `--allow-private-registry` + `--no-provenance`
  （摘要标注 provenance 关闭）。

## 四、验证状态（发布前，2026-12-22 回填）

| 面 | 命令 / 方式 | 结果 |
|----|-------------|------|
| 后端全量单测 | `uv run pytest -n 8 -q`（12-21）；`uv run pytest -q tests/unit --disable-warnings`（12-22） | ✅ 12-21 `12843 passed / 29 skipped`（收集 12872，exit 0）；12-22 模型归属迁移后 `pytest tests/unit` exit 0（含新增模型归属/契约守护用例） |
| 后端静态 | `ruff format --check` / `ruff check` / `mypy` / `makemigrations --check --dry-run` / `load_init_json --check` | ✅ 通过（ruff 2767 文件；mypy 1454 文件无问题；`No changes detected`；`load_init_json --check` exit 0） |
| 后端门禁 | `check_cross_app_imports` / `check_package_dependencies` / `check_file_length` / `check_function_length` / `check_broad_exceptions` / `check_release_channels` / `package validate` / `module list` | ✅ 通过（契约缝登记更新含 `ops_monitor.contracts` / `datamask.contracts`；依赖基线 0/0；超 500 行文件 0；超 100 行函数 0；宽泛异常 0；22 包 0 问题；26 模块） |
| 后端集成回归 | LDAP API / 密码重置 / 监控设置 / 日报 API / 数据集输出脱敏 / 操作日志脱敏 / 全局搜索（7 文件） | ✅ 全部通过（模型/契约迁移后回归） |
| 最小核心与源码插件安装 | `export_minimal_source.py` 导出 → 隔离库 `manage.py check` + `migrate` → `verify_minimal_source_install.py` 安装 3 个官方源码归档（ldap / ops_monitor / datamask）→ remove/reinstall | ✅ 最小树迁移无旧表；安装后仅新建 `ldap_ldapuserbinding` / `ops_monitor_monitor` / `ops_monitor_monitoralert` / `datamask_datamaskrule` / `datamask_datamaskrule_roles`，`manage.py check` 返回 `problems: []`；卸载恢复官方清单存根并写回 `PACKAGE_DISABLE`，重装通过 |
| 前端静态 | `pnpm typecheck` / `pnpm lint:eslint:check` / `pnpm lint:prettier:check` / `pnpm lint:stylelint:check` | ✅ 通过（typecheck 无错误；lint 三类检查通过） |
| 前端单测 | `pnpm test:run` | ✅ 12-21 792 文件 / 5599 用例；12-22 809 文件 / 5671 用例通过 |
| 前端构建 | `vite build` / 全量 `check:*` 门禁（含 `check-core-extension-boundary.mjs`） | ✅ exit 0（版本文件 6.0.0；首屏 i18n 账本 55.6 KB、closure 533.6 KB，基线已刷新并记录于 `docs/perf-firstscreen.md`） |
| 前端全量 E2E | `pnpm test:e2e:parallel`（双浏览器全量 matrix，8 分片 fresh，12-22 最终） | ✅ 922 passed / 76 skipped / 0 failed（exit 0，719.2s；3 例并行首轮抖动重试通过：notice-crud / screen-designer / webkit global-search）；定向 E2E（ldap / monitor / data-mask / plugin-market）8 passed |
| 摘包态 E2E | `pnpm test:e2e:trim` | ✅ 5 passed（29.5s，exit 0） |
| 文档门禁 | `check_doc_index` / `check_doc_paths` / `check_doc_size` / `check_doc_facts` / `check_agent_guides` / `check_ai_skills` / 契约缝与核心边界门禁 | ✅ 全部通过（本次 12-22 收口后复跑，见 `docs/ci-gates.md`）；文档站 `pnpm docs:build` + `check_docs_site_links.py --require-dist` + `check_docs_site_nav.py` 通过 |
| 安装器门禁 | `bash -n` / `shellcheck -S warning` / `set-u-guard.sh` / `https-cert-guard.sh` / `check_images.sh --check-mapping` | ✅ 全部通过；新增 6.0.0 大版本门禁回归（当前 5.1.1 → 目标 6.0.0 阻断、当前 6.0.0 → 目标 6.0.0 放行） |
| 工作区一致性 | `python3 xadmin-server/scripts/workspace_health.py --tier fast` | ✅ 通过（fast 档降级跳过重门禁） |
| 自建仓库实机验证 | test 机 `ops/registry/`（devpi + Verdaccio + Caddy） | ✅ 上传 `xadmin-common 0.3.0` / `@xadmin-io/sdk 1.0.1` 并干净环境安装；匿名写 401、非白名单来源 403、非 `@xadmin-io` scope 403；备份/恢复演练通过并已清理 |
| 迁移基线重建验证 | 临时库全链/新基线两次 `migrate` 的 `pg_dump --schema-only` 归一化比对（忽略表内列序）；`makemigrations --check --dry-run`；v5.1.1 结构样本库 `upgrade_check` → `legacy_align --apply` → 复检（12-21，表归属迁包前） | ✅ 归一化差异 0 行；`No changes detected`；5.1.1 样本库判 `legacy-inplace-capable`（补列 3 / 新建 11 / 阻断 0）→ `legacy_align --apply` 后复检 `up-to-date`（已应用 88 / 待应用 0 / 缺失 0 / 漂移 0）。**12-22 口径变更**：`ldap`/`ops_monitor`/`datamask` 表改名且不兼容旧表名/旧数据，6.0 存量库统一走 `upgrade-stock.md` §三 重建 + 回灌，原 5.1.1 原地升级结果不再作为 6.0 发布门禁 |
| 目标机安装/升级/镜像 | 6.0.0 干净安装、5.1.1 旧库按 `upgrade-stock.md` §三 清库重建 + 回灌演练、生产镜像构建 | 未执行（正式发布前目标机门禁；需用户授权后在目标机执行） |
| CI（推送后） | server `Unit Tests`（run `50742757269`）/ `Lint Code`（run `50742757279`）on dev `d523c7e8`；client `Lint Code`（run `50741388952`）/ `E2E Tests`（run `50741388987`）on dev `d5849913a` | ✅ 12-21 全部 success；**12-22 提交已推送至 dev（server 含 `17c286b4` / `69ce6cf9`，client 含 `7aab508d5`，installer `0abdcd4`，docs `feature/plugin_architecture_20261216` `bc3a808`）；CI 结果待推送后复核（本机 `gh` 未登录，未核实）** |

## 五、发布步骤（待授权，未执行）

0. **前置**：用户明确授权发版；CI 全绿；本台账 §四 回填完成；从 `dev` 收口后合并 `main`
   （两仓 server/client 先 main 对齐，web/docs/installer 同理）。
1. `v6.0.0`（`xadmin-server`，main）：版本门禁（tag ↔ `const.py` ↔ client `package.json`）→ 依赖审计 +
   SBOM → OpenAPI 导出 → Trivy → 多架构构建推送 → Release 资产。
2. `v6.0.0`（`xadmin-client`，main）：单测 + 静态门禁 → 依赖审计 + SBOM → Trivy → 多架构构建推送。
3. `v6.0.0`（`xadmin-web`，main）：等待 client 镜像后产出。
4. `v6.0.0`（`xadmin-docs`，main）：多架构构建推送。
5. `v6.0.0`（`xadmin-installer`，main）：生成 `xadmin-installer-v6.0.0.tar.gz` + `.md5`，
   `sync-image-mirror` 同步阿里云（server / web 必需、docs 可选）。
6. 目标机验证：6.0.0 干净安装；5.1.1 旧库按 `upgrade-stock.md` §三 清库重建 + 回灌演练（6.0 不兼容旧表名 / 旧数据，见 ADR-113）；生产镜像构建与健康检查。

> 只有用户明确指示时才打 tag / 动 main。tag 顺序即正确性：web 依赖 client 镜像，
> installer 镜像同步依赖 server / web 已产出；同步失败用
> `gh workflow run sync-image-mirror.yml -R nineaiyu/xadmin-installer -f version=6.0.0` 补跑。

## 六、已知边界与遗留

- **main / tag / 发布未执行**：按用户指令只合并推送到 `dev`；正式发布窗口另行确认。
- **PM-84（PyPI CI 真发布）部分验证、真实发布仍阻塞**：仓库 secrets 仅 `KERNEL_PUBLISH_*`
  与 `XADMIN_CLI_PUBLISH_*` 就绪，`XADMIN_DEVTOOLS_*` / `XADMIN_IO_*` / `XADMIN_OFFICIAL_PUBLISH_*`
  缺失（真实上传不做）；`publish-kernel.yml` dry-run dispatch 通过（run `50739052245`），
  并修复 dry-run 判定恒真（`inputs.dry_run && '' || '--upload'`）与空 `UV_PUBLISH_*` 凭据冲突；
  `publish-pypi.yml` / `publish-xadmin-cli.yml` / `publish-sdk.yml` / `publish-cli.yml` 因
  workflow 文件尚未进入默认分支 main（本轮不动 main），`workflow_dispatch` API 返回 404 无法触发，
  其脚本 check/build/publish dry-run 与 workflow 接线单测已通过，待发版窗口合入 main 后验证。
- **自建仓库未覆盖真实域名/TLS/公网**：参考部署用 `*.localhost` 自签 CA 实机验证；devpi
  第三方依赖端到端解析在测试机因外网索引超时未完成（仅 `--no-deps` 验证包本体安装）。
- **6.0.0 目标机升级与镜像未验证**：见 §四；`bwrap` 在无特权宿主的隔离边界仍按
  `plugin-distribution-and-ops.md` §七之二口径（Ubuntu 24.04 需宿主放开 userns + 容器
  `seccomp/systempaths/apparmor=unconfined`，`PLUGIN_ISOLATION=2`）。
- **全量 E2E 唯一失败已修复（测试侧）**：`captcha-risk` light 用例在 450ms 延迟入场淡入期间被 axe 采样到半透明文字（瞬态 color-contrast），动画终态对比度达标；测试改用公共 `scanBlockingViolations` 动画终态复扫，双浏览器隔离复跑 6 passed。CI 夜间全量矩阵在合并 `dev` 后继续复核。
- **2026-12-22 源码插件 / 最小核心批次遗留边界**：最小核心真实安装闭环已在隔离临时库与临时树验证（`verify_minimal_source_install.py`），尚未在目标机容器环境运行；官方源码插件归档仅由 `build_official_plugin_sources.py` 与手动 Actions workflow 产出 artifact，未接自动发布；`ldap`/`ops_monitor`/`datamask` 表改名不兼容旧表名/旧数据，5.x 存量库目标机升级按 §三 重建 + 回灌验证（见上）。
- **12-22 提交已推送，CI 结果待复核**：server dev 已含 `17c286b4` / `69ce6cf9`（含基座镜像 workflow 的 Dockerfile 回写提交 `81dca32d`），client dev 已含 `7aab508d5`（含基座镜像 workflow 的 Dockerfile 回写提交 `91a205591`），installer dev 已推送 `0abdcd4`（移除 6.0 旧升级链 + 大版本门禁；随后 `bcf803a` 精简 AGENTS 行数），docs 分支 `feature/plugin_architecture_20261216` 已推送 `bc3a808`（6.0 升级文档改为清库重建口径）；本机 `gh` 未登录，CI 结果未核实、不表示已绿，待推送后复核。

## 七、收口验收中发现并修复的问题（2026-12-21）

| 问题 | 根因 | 修复 |
|------|------|------|
| CI ruff 报 29 处 I001（本地缓存下不漏报） | 官方包迁入 `packages/` 后 `ruff.toml` 的 `known-first-party` 未补 `demo_seed` / `integrations`，本地缓存掩盖 | 补齐 `known-first-party` 并按 isort 调整 2 个 integrations 模块导入顺序 |
| CI OpenAPI 契约漂移（4 处 description） | 近期接口 docstring 改动后未按「migrate + load_init_json + dump_openapi」重导出 | 重导出 `docs/schema/openapi.json` 并 `pnpm sync:contract` 同步 client 镜像与类型 |
| CI 单仓文档门禁 3 处路径失效 | 文档把客户端路径写成 `packages/xadmin-sdk/...`，跨仓引用未带 `xadmin-client/` 前缀 | 统一改为 `xadmin-client/packages/...`（单仓检出自动跳过） |
| `publish-kernel.yml` dry-run 实际执行 `--upload` 且空凭据冲突 | `inputs.dry_run && '' \|\| '--upload'` 中空串为假恒取后者；Actions 将未配置 secret 置空串，uv 收到 token + 空 username 报冲突；dry-run 带 `--check-url` 查占位域名 DNS 失败 | 表达式改为 `inputs.dry_run == false && '--upload' \|\| ''`；脚本清理空 `UV_PUBLISH_*`；`--check-url` 仅 `--upload` 时附加，补单测并 dispatch 复验成功 |
| 全量 E2E 首轮 1 例失败（`captcha-risk` light） | 登录隐私提示 450ms 延迟入场淡入期间被 axe 采样到半透明文字（瞬态 color-contrast） | 测试改用公共 `scanBlockingViolations` 动画终态复扫；移除失效 `wait-for-timeout-allowlist.json` 条目；双浏览器隔离复跑 6 passed，全量重跑 exit 0 |
| 客户端 CI coverage 门禁 6 例超时（`buildSdkBundle` / `sdkPackage`） | 覆盖统计下解析大产物超过默认 5s 超时 | 6 个用例显式 60s 超时（断言不变），定向测试 17 passed |
| 服务端 CI 单仓 / Linux 环境 62 例失败 | ① Linux runner 可探测到 `bwrap`，插件 subprocess 用例目标在 `tests` 包而 bwrap 不绑宿主仓根；② Python 3.14.10+ tarfile 对超大 PAX 头提前抛 `EOFHeaderError`，与旧版流式上限文案不同；③ 兼容矩阵「真实仓库」2 例依赖兄弟仓 `../xadmin-client`（单仓 CI 缺失） | ① `tests/conftest.py` 默认 `XADMIN_PLUGIN_WORKER_ISOLATION=off`（隔离行为用例显式覆盖）；② `archive_safety` 归一化两版报错为「tar 元数据头非法或超过大小上限」并同步断言；③ 该 2 例单仓缺兄弟仓时 `pytest.skip`（生产脚本仍按 `XADM-PKG-209` fail-closed）；相关 871 passed |

**2026-12-22 源码插件 / 最小核心收口中发现并修复的问题**：

| 问题 | 根因 | 修复 |
|------|------|------|
| 官方源码插件首次安装启动报 `No module named 'plugin_market'` | 子进程先加载 Django 设置/装配，此时落位目录尚未 editable 安装 | `plugin_install.py` 子进程 env 前置 `PYTHONPATH=<backend_dest>`，并用 `plugin_install_support.py` 保留子进程 exit_code/stdout_tail/stderr_tail 诊断与回滚 |
| `xadmin package install --json` stdout 混入 migrate/load/doctor 人类日志 | 子命令直接写 stdout 破坏单 JSON 协议 | `_call_command` 在 `--json` 模式将人类输出导向 `stderr` |
| 无 `migrations/` 的 app 安装 migrate 报错 | 对无迁移 app 仍调用 `migrate` | `package_install_runtime.app_has_no_migrations` 跳过无迁移 app |
| `file://` 本地 git 仓库来源被拒 | `GIT_URL_RE` 未包含 `file://` | 补齐协议分支并覆盖测试 |
| 最小核心导出前端启动失败（缺 `mock` / `e2e/insecure-host.ts`；默认配置 `DEBUG`/`ALLOWED_HOSTS` 不可开发） | 最小导出白名单漏文件且核心配置偏向生产 | `CLIENT_DIRS` 补 `mock`、导出补 `e2e/insecure-host.ts`，核心 `config_example.yml` 默认开发用 `DEBUG: true` / `ALLOWED_HOSTS: ["*"]` |
| 扩展 i18n 懒加载后首屏账本仍增长 | 各扩展语言包被静态汇入主 chunk | 构建期 virtual module 映射 `extensionLocaleLoaders` / `extensionLocaleNamespaces` + `ensureExtensionLocale` / 路由声明包装，首屏 i18n 账本回到 55.6 KB / closure 533.6 KB |
| 客户端 `src/plugins/i18n.ts` 因懒加载实现增至 574 行，`check-file-length.mjs` 失败 | 懒加载状态 / 加载器与宿主状态耦合在同一文件 | 拆出 `src/plugins/i18nLocaleLoader.ts`（235 行），`i18n.ts` 降至 416 行；i18n 相关 10 文件 83 用例、ESLint / Prettier / typecheck 与 `workspace_health --tier fast` 全部通过 |
