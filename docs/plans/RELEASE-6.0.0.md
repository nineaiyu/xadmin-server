# xadmin 6.0.0 发布清单（发版台账）

> 状态行：**2026-12-21 收口完成（dev）**——6.0.0 代码与验证已在
> `feature/plugin_architecture_20261216`（server / client / docs）与 `dev`（installer / web）
> 完成并合并推送至 **dev**（server `4d85bc75` 起、client `d5849913a`、installer `410f054`、
> web `54f426f`、docs feature `c493008`；含基座镜像 workflow 的 Dockerfile 回写提交）；按用户指令
> **未动 main、未打 `v6.0.0` tag、未执行任何发布动作**，正式发版待用户授权后按 §五 执行。
> 本版为**大版本**：插件体系与模块化架构全量落地（统一清单、运行时框架、扩展点、权限与信任、
> 官方包级摘除与独立版本化分发、统一归档与独立 CLI/SDK、自建 PyPI/npm 仓库发布链路），
> 并收口权限内核与数据/字段权限分级。

## 一、发布结论

**待发布（准备态）**。`server/const.py` 的 `VERSION`、client `package.json` 的 `version`、
`platform-config.json`、docs `guide/demo.md` 等版本同步面均为 `6.0.0`；`v6.0.0` tag 与 main
分支尚未操作。目标机（5.1.1 → 6.0.0 原地升级 / 6.0.0 干净安装 / 生产镜像构建）验证尚未执行，
属正式发布前目标机门禁。

## 二、改动清单

| 仓库 | 分支 | 内容 |
|------|------|------|
| `xadmin-server` | `feature/plugin_architecture_20261216` → `dev` | 6.0.0 全套：统一包清单 `xadmin.json`（schemaVersion 2）与包/模块注册表、插件运行时框架（DI / 扩展点 / 沙箱 / 生命周期 / 热重载与持久 worker）、权限与信任（授权账本、严格模式、`.xadminpkg` 校验/签名/本地完整性）、统一归档与 `xadmin runtime` / `distro` CLI；官方 app 全部迁入 `packages/xadmin-*`（18 个工作区成员，导入名/app_label/表/URL/权限码/任务名不变）；官方包级摘除（ADR-110，`PACKAGE_DISABLE` / `PACKAGE_PROFILE` 与 6 个可摘包）；官方包独立版本化与发布链路（ADR-111、`oauth_server` 25 模块、`strip_disabled_packages.py` 镜像/Distro 硬剥离）；扩展点唯一化与 SDK 2 契约收口（移除 capability 兼容层、`HostState`/`RuntimeHostContract`/`LifecycleState`）；权限内核收敛与声明式权限码双轨、角色数据权限与字段只读分级；T54 open-platform 阶段 3 余项（3 个内核契约提供方切 `open_platform.contracts`）；自建 PyPI 仓库发布适配与 `verify-publish` 核验、`ops/registry/` 参考部署 |
| `xadmin-client` | `feature/plugin_architecture_20261216` → `dev` | 插件管理页与运行时扩展加载器、SDK 自包含 bundle（SDK 2）、角色数据权限/字段只读/权限预览页面、`VITE_PACKAGE_DISABLE` 包级构建裁剪与模块清单（18 包 / 25 模块）、摘包态 E2E 与 `package-trim` CI、npm 自建 registry 支持（`XADMIN_NPM_REGISTRY_URL` / `XADMIN_NPM_PUBLISH_TOKEN`、provenance 策略、发布后核验 `verify-published-package.mjs`）、视觉/E2E 稳定性修复 |
| `xadmin-installer` | `dev` | 包级 profile（`config package-profile`）、插件隔离档（`PLUGIN_ISOLATION=1/2` 与 Ubuntu userns 提示）、bwrap worker 隔离 compose 档、离线包生命周期（verify/install/upgrade/remove）与升级健康检查加固、compose `PYTHONPATH` 同步 |
| `xadmin-web` | `dev` | CSP 同步放行 `blob:` 与内联 importmap 哈希、health/robots 安全头修复、nginx 基础镜像升级 |
| `xadmin-docs` | `feature/plugin_architecture_20261216` | 6.0.0 插件开发文档与 API 参考（后端/前端/CLI/沙箱/分发运维）、权限与模块裁剪文档同步、版本事实 `v6.0.0` |

## 三、升级注意（破坏性变更与迁移）

- **BREAKING：v1 `plugin.json` 不再被发现**，只发现 v2 `xadmin.json`（`schemaVersion: 2`）；
  存量插件按 `xadmin package migrate-plugin` → `validate` → 重启 / 重新 `runtime install` 迁移
  （详见 CHANGELOG 6.0.0 升级注意）。
- **BREAKING：capability 兼容层已移除**，通知渠道 / AI 动作 / 审批渲染器统一由标准扩展点承载；
  插件 SDK 代次升至 2（`sdk.backend: ">=2,<3"`，24 份清单同步）；官方包 / 示例 / 模板
  `host` 约束为 `>=6.0,<7`。
- **迁移基线重建（6.0.0 大版本收口）**：除 `common` 空基线外，全部业务 app 的 46 个历史迁移文件
  归档重建为 22 个文件（8 个 app 单一 `0001_initial`；`audit` / `file` / `identity` / `ai` /
  `approval` / `dataset` / `demo` 7 个跨 app 循环依赖 app 由 Django 拆为 `0001_initial` + `0002_initial`），表结构与收口前
  全链 `pg_dump --schema-only` 归一化比对一致（仅表内列顺序按模型字段序）；6.0 新增结构
  （`devtools` 控制面表、权限/字段只读、文件哈希、用户角色规则等）全部并入新基线。**5.x 存量库
  不要直接 `migrate`**：先 `python manage.py upgrade_check`，判 `legacy-inplace-capable` 走
  `legacy_align` 原地对齐（预演 → `--apply` → 复检 → `migrate` → `post_upgrade`）；无法对齐的按
  [upgrade-stock.md](../ops/upgrade-stock.md) 清库重建 + 回灌；全新空库直接 `migrate` 后执行
  `python manage.py post_upgrade`（种子变更）。
- **官方包与模块**：18 个官方包迁入 `packages/xadmin-*` 并支持独立版本发布（不受平台 tag 影响）；
  新增 `oauth_server` 模块（模块总数 25，默认启用）；`PACKAGE_DISABLE` / `PACKAGE_PROFILE`
  默认 `full` 行为不变；`captcha` / `mfa` 保留内核常驻。
- **npm 发布策略**：npmjs 公网发布强制 `--provenance`（不再接受仅 `--otp` 直发）；自建 registry
  必须经仓库 secret `XADMIN_NPM_REGISTRY_URL` 显式配置并 `--allow-private-registry` + `--no-provenance`
  （摘要标注 provenance 关闭）。

## 四、验证状态（发布前，2026-12-21 回填）

| 面 | 命令 / 方式 | 结果 |
|----|-------------|------|
| 后端全量单测 | `uv run pytest -n 8 -q` | ✅ 12843 passed / 29 skipped（收集 12872，exit 0） |
| 后端静态 | `ruff format --check` / `ruff check` / `mypy` / `makemigrations --check` / `load_init_json --check` | ✅ 通过（ruff 2711 文件；mypy 1407 文件无问题；No changes detected；load_init_json --check exit 0） |
| 后端门禁 | `check_cross_app_imports` / `check_package_dependencies` / `check_file_length` / `check_function_length` / `check_broad_exceptions` / `check_release_channels` / `package validate` / `module list` | ✅ 通过（跨 app allowlist 18 / 契约缝 10；依赖基线 0/0；1466 文件超 500 行 0；函数超 100 行 0；宽泛异常 0；18 包 0 问题；25 模块） |
| 前端静态 | `pnpm typecheck` / `pnpm lint:eslint:check` / `pnpm lint:prettier:check` / `pnpm lint:stylelint:check` | ✅ 通过（typecheck 无错误；lint 三类检查通过） |
| 前端单测 | `pnpm test:run` | ✅ 792 文件 / 5599 用例通过 |
| 前端构建 | `VITE_PACKAGE_DISABLE=open_platform pnpm build` | ✅ exit 0（版本文件 6.0.0） |
| 前端全量 E2E | `pnpm test:e2e:parallel`（双浏览器全量 matrix，fresh） | ✅ 修复后重跑 919 passed / 76 skipped / 0 failed / 1 flaky（996 例，4 分片 exit 0，17.1~21.8m；flaky=notice-crud 首次负载抖动重试通过，README 已登记的并发已知项）；首轮唯一失败 `captcha-risk` light（axe 入场淡入期瞬态 color-contrast）已修复为公共扫描件终态复扫并双浏览器隔离复跑 6 passed |
| 摘包态 E2E | `pnpm test:e2e:trim` | ✅ 5 passed（29.5s，exit 0） |
| 文档门禁 | `check_doc_index` / `check_doc_paths` / `check_doc_size` / `check_doc_facts` / `check_agent_guides` / `check_ai_skills` | ✅ 全部通过（DEV-TASKS 归档后 38 KB 预算内；6 份指南 / 11 个 skill 合规） |
| 工作区一致性 | `python3 xadmin-server/scripts/workspace_health.py --tier fast` | ✅ 通过（fast 档降级跳过重门禁） |
| 自建仓库实机验证 | test 机 `ops/registry/`（devpi + Verdaccio + Caddy） | ✅ 上传 `xadmin-common 0.3.0` / `@xadmin-io/sdk 1.0.1` 并干净环境安装；匿名写 401、非白名单来源 403、非 `@xadmin-io` scope 403；备份/恢复演练通过并已清理 |
| 迁移基线重建验证 | 临时库全链/新基线两次 `migrate` 的 `pg_dump --schema-only` 归一化比对（忽略表内列序）；`makemigrations --check --dry-run`；v5.1.1 结构样本库 `upgrade_check` → `legacy_align --apply` → 复检 | ✅ 归一化差异 0 行；`No changes detected`；5.1.1 样本库判 `legacy-inplace-capable`（补列 3 / 新建 11 / 阻断 0）→ `legacy_align --apply` 后复检 `up-to-date`（已应用 88 / 待应用 0 / 缺失 0 / 漂移 0） |
| 目标机安装/升级/镜像 | 5.1.1 → 6.0.0 原地升级、6.0.0 干净安装、生产镜像构建 | 未执行（正式发布前目标机门禁；需用户授权后在目标机执行） |
| CI（推送后） | server `Unit Tests`（run `50742757269`）/ `Lint Code`（run `50742757279`）on dev `d523c7e8`；client `Lint Code`（run `50741388952`）/ `E2E Tests`（run `50741388987`）on dev `d5849913a` | ✅ 全部 success（server `Unit Tests` 首次尝试跑到 100% 后进程 abort，workflow 自动重试第 2 次 `12813 passed, 61 skipped in 553.58s`） |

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
6. 目标机验证：5.1.1 → 6.0.0 原地升级（`upgrade_check` → 判 `legacy-inplace-capable` 走 `legacy_align` 预演/`--apply` → `migrate` → `post_upgrade`）与干净安装。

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
