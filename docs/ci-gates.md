# CI 门禁清单（统一登记处）

> 服务端仓库全部 CI 门禁的统一索引：每个门禁守护什么、落在哪个 workflow、如何本地复跑。
> 新增门禁（守护脚本 / 守护测试 / 流水线 job）必须在此登记一行——门禁的存在与位置本身
> 也是需要防漂移的事实。前端仓门禁见 `xadmin-client` 仓内文档，跨仓门禁在表中注明。

## 门禁总览（PR 触发）

| workflow | job / 步骤 | 守护内容 | 守护物 | 本地复跑 |
|---|---|---|---|---|
| `lint.yml` | ruff | 代码风格（format --check + check） | — | `ruff format --check . && ruff check .` |
| `lint.yml` | Cross-app import gate | app 间依赖方向：框架层 `common` 禁止 import `server` 及越权横向依赖（allowlist 只减不增） | `scripts/check_cross_app_imports.py` | `python scripts/check_cross_app_imports.py` |
| `lint.yml` | Cross-app dependency gate | 跨 app 服务 / 工具 / 适配器 SDK 的模块级顶层依赖（`<app>.services` / `utils` / `sdk`，不含 `<app>.contracts`、同 app 与函数内惰性 import）：按 `(file, module)` 基线只减不增，基线外新条目或计数增长即失败，低于基线仅提示；`--report` 仅报告不失败 | `scripts/check_package_dependencies.py` + `scripts/package_dependency_baseline.json` | `python scripts/check_package_dependencies.py` |
| `lint.yml` | Package boundary gate | 可摘除官方包（`backend.assembly="optional"`，可经 `PACKAGE_DISABLE` 摘除）放行前的内核边界：内核代码根（`packages/xadmin-common/common`、`server`、`ops` 与全部常驻官方 app）不得在模块级 import 可摘包（函数内惰性 import 仅作观察项；被 `if is_package_enabled("<包 id>")` 守卫包住的同包 import 为合法例外），非 optional 官方包的 `core` 模块不得 `depends` 可摘包拥有的模块，optional 包必须有合法且与 `backend.apps` 等量的 `backend.appConfigs`；按 `(file, module)` 基线只减不增，基线外新违例即失败，基线条目消失仅提示，`--report` 仅报告不失败，官方清单不可解析退出码 2（纯标准库，不依赖 Django） | `scripts/check_package_boundaries.py` + `scripts/package_boundary_baseline.json` + 守护测试 `tests/unit/scripts/test_gate_scripts.py` | `python scripts/check_package_boundaries.py` |
| `lint.yml` | Plugin compat matrix gate | 官方包 / 示例 / 模板清单（`xadmin.json`）与前端 runtime 扩展清单（`xadmin.extension.json`）兼容矩阵：可加载且注册表校验 0 问题、`host` 含当前宿主版本、`sdk.backend` 含后端 `PLUGIN_SDK_VERSION`、`sdk.frontend` 含前端 SDK 版本（缺 `../xadmin-client` 时打印 `[skip]` 跳过）、`requires` 可满足且 `load_order` 可求解、`contracts.requires` 主版本有 `provides`、`modules.depends` 闭合且无环；`--host-versions 6.0.0` 可做多宿主静态矩阵（`plugin-compat-matrix.yml` 夜间复用）；`--json` 输出 `{ok, checked, packages, skipped}`，任一问题退出码 1；独立读取版本事实源，不依赖 Django settings / 数据库 | `scripts/check_plugin_compat_matrix.py` + 守护测试 `tests/unit/scripts/test_plugin_compat_matrix.py` | `python scripts/check_plugin_compat_matrix.py`（需机读结果加 `--json`；多宿主加 `--host-versions`） |
| `lint.yml` | Plugin watch budget gate | 运行时插件 watcher 统计字段与性能预算：注入 fake `watchdog` 验证事件驱动路径（`driver="watchdog"`、`watch_events` / `polls` 递增、线程干净退出）与阻断导入的轮询回退路径（`driver="polling"`、`watch_events=0`），`watch_stats` 字段完整；`--soak-seconds N` 追加短基准（`driver` / `polls` / `watch_events` / `cpu_percent` 与 `budget_ok`）；不依赖真实 `watchdog` / Django / 数据库 | `scripts/check_plugin_watch_budget.py` | `python scripts/check_plugin_watch_budget.py --json` |
| `lint-code.yml`（xadmin-client） | Declarative overlay gate | 弹层选型收口：直接手写 `<el-dialog>` / `<el-drawer>` 必须改走 addDialog / addDrawer；存量按文件基线只减不增（理由登记在 `xadmin-client/scripts/declarative-overlays-baseline.json`） | `xadmin-client/scripts/check-declarative-overlays.mjs` | `cd ../xadmin-client && pnpm check:overlays` |
| `lint-code.yml`（xadmin-client） | Extension boundary gate | 扩展越界导入：`src/extensions/**` 只能从 `@/sdk/plugin` 门面（精确匹配）、同扩展相对路径与白名单共享依赖（`vue` / `vue-router` / `pinia` / `element-plus` / `@element-plus/icons-vue`）导入，禁止其它 `@/...`、跨扩展相对路径、绝对路径与其它裸包；`--report` 仅报告不失败 | `xadmin-client/scripts/check-extension-boundary.mjs` | `cd ../xadmin-client && pnpm check:extension-boundary` |
| `lint-code.yml`（xadmin-client） | Core extension boundary gate | 宿主核心源码（`src/**` 排除 `src/extensions/**` 与测试文件）禁止静态 import / 动态 import / require 插件源码 `src/extensions/**`，保证最小核心源码导出与插件卸载后仍可独立构建；共享能力只经 `src/api/**` 等核心契约；`--report` 仅报告不失败 | `xadmin-client/scripts/check-core-extension-boundary.mjs` + `build/__tests__/coreExtensionBoundary.spec.ts` | `cd ../xadmin-client && pnpm check:core-extension-boundary` |
| `lint-code.yml`（xadmin-client） | Module manifest gate | 前端模块清单 `src/modules/manifest.json` 结构 / 模块等级与依赖闭合 / `packages` 官方包归属映射（包 id / assembly / 模块归属）/ `views`、`api` 归属 glob 不重叠且命中文件 / i18n 命名空间唯一且与模块语言包顶层键一致；同工作区检出服务端时核对模块 `id` / `level` / `depends`、`ownership` 归属与 `packages` 包归属与官方 `xadmin.json` 一致（缺失打印 `[skip]` 退出码 0）；`--report` 仅报告不失败 | `xadmin-client/scripts/check-module-manifest.mjs` + `scripts/module-manifest-lib.mjs` | `cd ../xadmin-client && pnpm check:module-manifest` |
| `lint-code.yml`（xadmin-client） | Package trim build | 官方包级前端裁剪通道真实构建：`VITE_PACKAGE_DISABLE=open_platform pnpm build`，验证清单 `packages` 包归属与 `resolveEnabledModules` 解析链路把包归属模块排除出虚拟加载表与产物，产物断言失败即红 | `xadmin-client/scripts/module-manifest-sync.mjs` + `scripts/module-manifest-lib.mjs` + `build/modulePrune.ts` | `cd ../xadmin-client && VITE_PACKAGE_DISABLE=open_platform pnpm build` |
| `e2e.yml`（xadmin-client） | Package trim E2E | 摘包态运行链路（ADR-110）：`PACKAGE_DISABLE=open_platform` + `VITE_PACKAGE_DISABLE=open_platform` 同摘后，验证健康检查/登录/内核页面可用、侧栏与 `/api/system/routes` 不含开放平台入口、被摘包 API 返回 404、模块管理页把 `open_platform`/`webhook` 标记「所属包已摘除」且开关锁定；触发档与 full/visual 一致（PR / main / 夜间 / 手动，不拖慢 dev push）；`e2e-setup` 安装全部 `packages/xadmin-*` 工作区成员以适配官方 app 迁移后的当前分支 | `xadmin-client/e2e/package-trim.e2e.ts` + `scripts/e2e-run.mjs`（trim mode） + `playwright.config.ts` | `cd ../xadmin-client && pnpm test:e2e:trim` |
| `e2e.yml`（xadmin-client） | Package trim 生产镜像验证（手工 / 发布前） | 生产镜像硬剥离与容器可用性：按 `--build-arg PACKAGE_DISABLE=<list>` 构建镜像 → 断言被摘包源码 `.py` 不存在且 `xadmin.json` 清单保留 → 起临时 PG/Redis/server 执行 check/migrate/load_init_json、健康检查/登录/菜单/模块管理/被摘包 API 404 → 重启容器验证幂等 → 清理临时资源（Dockerfile `PACKAGE_DISABLE` / `PACKAGE_PROFILE` / `PACKAGE_LOCK` 构建参数消费 `scripts/strip_disabled_packages.py`，被摘包源码 `.py` 剥离、清单保留） | `scripts/verify_package_trim_image.sh` + `tests/unit/scripts/test_verify_package_trim_image.py` | `bash scripts/verify_package_trim_image.sh --image <ref> [--no-build] [--disable open_platform]` |
| `lint.yml` | Menu permission reconcile gate | 菜单种子权限点 ↔ 前端消费点双向对账（种子无消费 / 前端无种子 / 页面 URL=目录例外），白名单见 `docs/guide/menu-maintenance.md` §5，脚本归前端仓 | `xadmin-client/scripts/check-menu-permissions.mjs`（本仓检出客户端就地执行） | `XADMIN_SERVER_DIR=.. node ../xadmin-client/scripts/check-menu-permissions.mjs` |
| `lint.yml` | Type check | 全仓 mypy；**common 框架层 + 全部业务 app 启用 strict 子集**（`[[tool.mypy.overrides]]` 逐 app 入列：captcha / demo / devtools / integrations / mfa / server / settings + audit / file / demo_seed / notifications / task / message / dataset / approval / ai / system / identity；2026-10-09 收口，无未推广面） | `pyproject.toml [tool.mypy]` + 守护 `tests/unit/test_mypy_strict_pilot.py` | `mypy` |
| `lint.yml` | File length gate | 单文件 >500 行新增即失败（存量基线只减不增） | `scripts/check_file_length.py` | `python scripts/check_file_length.py` |
| `lint.yml` | Function length gate | 单函数 ≥100 有效代码行（剔除空行/纯注释/docstring）新增即失败（存量基线只减不增） | `scripts/check_function_length.py` | `python scripts/check_function_length.py` |
| `lint.yml` | Broad exception gate | 未声明（无 `# noqa: BLE001 <理由>`）的 `except Exception` / 裸 `except` 按文件基线只减不增；新增文件或计数增长即失败，已声明的降级边界不计入（存量已清零，基线 0） | `scripts/check_broad_exceptions.py` + `scripts/broad-exceptions-baseline.json` | `python scripts/check_broad_exceptions.py` |
| `lint.yml` | Ledger id gate | 源码 / 测试 / 种子 / 配置里禁止出现 `ADR-090`、`T03-01`、`O10-2`、`TG-3`，以及 `LOG-P1-01`、`FE-DATA-P1-04`、`C-03` 一类评审编号（只允许提交信息与 `docs/` 台账本体） | `scripts/check_ledger_ids.py` | `python scripts/check_ledger_ids.py` |
| `lint.yml` | Legacy mechanism gate | Phase 4 旧机制残留：已删除的旧内核模块 / 旧命令文件不得复活、源码 / 测试 / 模板不得 import 已删模块、仓内不得存在 v1 旧清单文件、活跃代码 / 脚本 / 非历史文档不得引用旧命令与旧入口点（历史 `docs/plans/`、`docs/adr/`、`CHANGELOG*` 排除）；同工作区检出 `xadmin-docs` 时同步扫描文档站（单仓检出跳过） | `scripts/check_legacy_mechanisms.py` | `python scripts/check_legacy_mechanisms.py` |
| `lint.yml` | Captcha coverage gate | 匿名写端点必须调用 `require_human` / `check_token_and_captcha`，或在脚本 `EXEMPTIONS` 写明豁免理由（新增匿名接口漏挂人机校验 = CI 红） | `scripts/check_captcha_coverage.py` | `python scripts/check_captcha_coverage.py` |
| `lint.yml` | Captcha clean-cut gate | 旧图片码模式 / `CaptchaStore` / `CaptchaAuth` / `captcha_key` / `captcha_code` 不得复活（统一协议是唯一路径） | `scripts/check_captcha_legacy.py` | `python scripts/check_captcha_legacy.py` |
| `lint.yml` | Captcha asset gate | 背景图库 manifest：许可 / 来源 / 路径穿越 / 扩展名 / sha256 / 2MB 体积；空 files = 程序化兜底 | `scripts/check_captcha_assets.py` | `python scripts/check_captcha_assets.py` |
| `lint.yml` | Menu title gate | 视图类与 `@action` 的 docstring 首行 ≤24 字（首行 = 菜单显示名 / 操作日志 module，详细说明下沉后续段落） | `scripts/check_menu_titles.py` | `python scripts/check_menu_titles.py` |
| `lint.yml` | I18n catalog gate | 服务端词条是否需要重新生成：源码 gettext 字面量 ↔ zh/en po 语义同步（漏译 / 空译文 / 源码已不再引用的陈旧 msgid / fuzzy / 重复 / 动态 `_()` 传变量）任一命中即红；不比对 `#:` 位置注释（行号漂移不算漂移） | `scripts/check_i18n_catalog.py` | `python scripts/check_i18n_catalog.py` |
| `lint.yml` | Task acks policy gate | Celery `@shared_task` 必须显式声明投递语义：`acks_late=True`（一次性任务，实现体须幂等）/ 周期·启动任务自愈（伴随 `@register_as_period_task` / `@after_app_ready_start`）/ `EXEMPT` 表登记豁免理由——新增任务漏声明即红（worker 崩溃丢消息 = 丢工作） | `scripts/check_task_acks.py` | `python scripts/check_task_acks.py` |
| `lint.yml` | Doc facts gate | 文档"当前事实"防漂移（版本 / 端口 / workflow 参数等，FACTS 表逐条登记） | `scripts/check_doc_facts.py` | `python scripts/check_doc_facts.py` |
| `lint.yml` | Doc index gate | 文档索引覆盖（防孤儿文档：`docs/` 内容型文档必须登记索引）；若存在 `plans/archive/`：逐篇登记 plans/README，且不得出现在 docs/README 主索引（当前归档区已清空，规则保留） | `scripts/check_doc_index.py` | `python scripts/check_doc_index.py` |
| `lint.yml` | Doc paths gate | 组件手册（主册 + `handbook-backend/frontend` 分册）/ 活跃文档引用的代码路径必须可达 | `scripts/check_doc_paths.py` | `python scripts/check_doc_paths.py` |
| `lint.yml` | AI skills gate | 通用 AI 编程技能规范源（`xadmin-server/.agents/skills/`）：核心 skill 集合、单行 frontmatter 与触发/边界说明、README 目录与相对链接、随附文件与跨 skill 引用、工具专属措辞与绝对用户路径、工作区根只读镜像漂移与归属清单；单仓检出跳过镜像校验，`--sync` 仅重建带清单的镜像 | `scripts/check_ai_skills.py` + 守护测试 `tests/unit/scripts/test_check_ai_skills.py` | `python scripts/check_ai_skills.py`（镜像漂移时 `python scripts/check_ai_skills.py --sync`） |
| `lint.yml` | Release channels gate | 发布通道防遗漏（唯一矩阵 `docs/ops/release-channels.md`）：发布型 workflow 必须登记、矩阵引用必须存在、PyPI / npm tag 前缀从实现源码读取并逐项对账、发布 skill 与五仓「发布通道事实卡」必须存在且链接矩阵、自建 PyPI/npm 仓库目的地与凭据名称（`XADMIN_NPM_REGISTRY_URL` / `XADMIN_NPM_PUBLISH_TOKEN`）及方案文档必须登记；单仓检出跳过缺失兄弟仓，五仓工作区全量校验 | `scripts/check_release_channels.py` + 守护测试 `tests/unit/scripts/test_release_channels.py` | `python scripts/check_release_channels.py` |
| `lint.yml` | AGENTS guide gate | 常驻 AI 指南体量与路由：根入口 ≤100 行 / 8 KiB、每仓 ≤80 行 / 8 KiB、六份合计 ≤40 KiB；根入口须路由所有 skill、相对链接可达且不逃出工作区；五仓须有「发布通道事实卡」并链接 playbook / skills README / ci-gates / release-channels（单仓检出跳过缺失兄弟仓） | `scripts/check_agent_guides.py` + 守护测试 `tests/unit/scripts/test_check_agent_guides.py` | `python scripts/check_agent_guides.py` |
| `lint.yml` | Tutorial mirror gate | 教程中的 manage.py 命令 / CLI 参数 / demo 路径与代码一致 | `scripts/check_tutorial_mirror.py` | `python scripts/check_tutorial_mirror.py` |
| `lint.yml` | ADR status gate | ADR 生命周期：状态行归一且取值落闭集 / supersede 链（目标存在·无环·双向一致）/ 触发制项登记 / `adr/README.md` 状态列锁步 | `scripts/check_adr_status.py` | `python scripts/check_adr_status.py` |
| `lint.yml` | Doc size gate | 文档体积预算（单篇 >40 KB 新增即失败；`plans/archive/` 前缀豁免——当前归档区已清空，规则保留；单篇豁免只减不增） | `scripts/check_doc_size.py` | `python scripts/check_doc_size.py` |
| `test.yml` | pytest（真 PG + 真 Redis） | 全量单测 + 集成测试 + 守护测试；覆盖率阈值门禁（`--cov-fail-under`，值见 workflow 注释） | `tests/` 全树 | `pytest -n auto`（先 `docker compose -f compose.test.yml up -d`） |
| `test.yml` | Django system check | 数据库标记检查（索引名超长 / GinIndex 前置条件等仅 `check --database` 可见的模型缺陷） | `manage.py check --database default` | 同左（需真 PG） |
| `security.yml` | pip-audit | 生产依赖已知漏洞（requirements.txt 口径，PR + 每周定时） | `pip-audit -r requirements.txt` | 同左 |
| `docs-build.yml`（xadmin-docs） | VitePress build | 对外站点构建：**页级**死链与构建错误（vitepress 不校验 `#fragment`，锚点级由下一行守护） | `xadmin-docs` 全站 markdown | `cd ../xadmin-docs && pnpm docs:build` |
| `docs-build.yml`（xadmin-docs） | Site links & references | 站点内链接**锚点级**可达性（对构建产物的 `id=` 核对，slug 以产物为准）+ 正文反引号里的跨仓路径引用（`docs/` `ops/` 服务端、`scripts/` 安装器） | `scripts/check_docs_site_links.py` | `cd ../xadmin-docs && pnpm docs:build && python ../xadmin-server/scripts/check_docs_site_links.py` |
| `docs-build.yml`（xadmin-docs） | Doc facts / Site nav | 跨仓"当前事实"防漂移（含安装器 `scripts/7_upgrade.sh` 的升级基线 `required_version`）+ 站点导航覆盖（防孤儿页面） | `scripts/check_doc_facts.py` · `scripts/check_docs_site_nav.py` | `python scripts/check_doc_facts.py` · `python scripts/check_docs_site_nav.py` |
| —（**本地 / 夜间**档，需真库，不进 CI 快档） | 列表端点重复 SQL | 无参 GET 端点在超管身份下按「字面量归一后同一 SQL 重复次数 ≥2」定位 N+1：框架语句（SAVEPOINT / 事务控制 / `SET` / advisory lock）排除，探测失败（非 200 / 异常）单列不计入，`--baseline` 登记已知豁免；命中即退出码 1。基线格式为「端点 + 允许次数」（`{"endpoint": "...", "max_repeat": N, "reason": "...", "sql_hint": 可选子串}`，按端点命中、`sql_hint` 收窄、超过 `max_repeat` 仍报） | `scripts/check_query_counts.py` + 守护测试 `tests/unit/common/test_query_count_guard.py` | `python scripts/check_query_counts.py --max-endpoints 40 --baseline scripts/query_count_baseline.json`（宿主无直连开发库时：`DJANGO_SETTINGS_MODULE=tests.settings_real uv run python scripts/check_query_counts.py --prepare-db --seed --create-user --max-endpoints 40 --baseline scripts/query_count_baseline.json`） |

## 随 pytest 全量进 CI 的守护测试（专项产出的结构性回归点）

以下守护测试以 pytest 用例形态存在，由 `test.yml` 的全量 pytest 天然纳入（新增守护测试
放对目录即自动生效，无需改 workflow）；在此登记其守护语义，供新增同类时对齐形态。

| 守护测试 | 守护语义 | 位置 |
|---|---|---|
| 配置转发表驱动守护 | `server/settings/setting.py` 的 `FORWARD_KEYS` 声明式转发：CONFIG 新增键必须落在「转发清单 ∪ 装配模块直接引用 ∪ 豁免登记」三处之一，新键漏接线即红 | `tests/unit/server/test_settings_forwarding.py` |
| 审批回写注册制 | 业务 app 以 `APPROVAL_BIZ_SYNCERS` 声明回写同步器、注册表声明优先内置兜底——新增审批回写零核心文件改动，注册表可解析即绿 | `tests/unit/approval/test_biz_sync.py` |
| 门禁脚本自测 | 上述门禁脚本自身的违例识别 / allowlist / 方向规则 / 契约缝漂移（CI 裁判也要被裁判） | `tests/unit/scripts/test_gate_scripts.py` |
| 发布后核验与自建源兼容 | 发布脚本在 PyPI 兼容索引（公网 / 自建）下的凭据/索引解析、发布后干净 venv 核验命令装配、凭据不进 argv/日志、workflow 核验步骤接线与 tag 门禁不放宽 | `tests/unit/scripts/test_verify_pypi_publish.py` · `tests/unit/scripts/test_release_pypi_package.py` · `tests/unit/test_kernel_release.py` | `uv run pytest tests/unit/scripts/test_verify_pypi_publish.py tests/unit/scripts/test_release_pypi_package.py tests/unit/test_kernel_release.py -q` |
| 摘包启动探针 | 官方可摘包被 `PACKAGE_DISABLE` 摘除后宿主仍可启动：子进程探针 `tests/package_trim_probe.py` 逐阶段验证 settings → django.setup → 路由 / asgi → 模块与包校验 → 契约入口点 → check → 迁移漂移；不摘包（baseline）与逐包摘除 / 全部摘除按官方清单里的 optional 包参数化，非法名单（摘除非 optional 包）必须在 settings 导入期 fail-fast | `tests/unit/common/test_package_trim_boot.py` |
| 认证 Cookie 单一读取入口 | 全仓非测试代码的 `parse_cookie` / `HTTP_COOKIE` 直读只允许出现在 `common/core/auth/authentication.py:read_auth_cookie`（HttpOnly 双模式下解析口径不得分叉；绕开入口即红） | `tests/unit/common/test_auth_cookie_entry.py` |
| 敏感配置键注册表全量渲染守护 | `SENSITIVE_SETTING_KEYS` 每个键按参数化过「非敏感键写 `{{ KEY }}` 只能渲染出掩码」——新增敏感键无需改测试即自动纳入（SEC-M2 根因收口） | `tests/unit/common/test_config_render_value.py::TestSensitiveRegistryFullCoverage` |
| 覆盖率阈值门禁 | `--cov-fail-under` 汇入全量 pytest（`tests/unit/test_coverage_gate.py` 守护其配置存在性） | `tests/unit/test_coverage_gate.py` |
| 依赖清单一致性 | 依赖清单（requirements ↔ uv.lock ↔ Dockerfile 安装面）漂移即红；含工作区骨架（内核成员 editable 锁定 / wheel 只收内核包本体 / 内核依赖落在运行产物中） | `tests/unit/test_dependency_manifest.py` |
| 内核 settings 契约锁步 | 框架内核读取的 settings 键 ↔ 契约面（`packages/xadmin-common/common/settings_contract.py`）双向一致：缺省表达式 / 消费方清单 / 文档表（[kernel-package.md](architecture/kernel-package.md) §三）逐项锁步 | `tests/unit/common/test_settings_contract.py` |
| mypy 严格度试点配置 | 内核与业务 app 覆盖块逐项 flag 齐备且同口径、**未改用 `strict = true`**（mypy 2.x per-module strict 会全局生效）、已推广 app 清单（`PROMOTED_APPS`）与配置块双向一致、全局段不含试点 flag | `tests/unit/test_mypy_strict_pilot.py` |
| 二开插件三通道装配 | 示例插件（entry point / `AppConfig.ready()` / 应用级扩展点）三条通道真实驱动：契约面解析到插件实现、模块声明进清单并随预设开关、停用后路由 404 / WS 4404 / 权限点前缀拦截（清理纪律：注册表与 app registry 复原） | `tests/integration/plugins/test_plugin_demo.py` |
| 数据权限菜单范围与种子表名 | 显式 action 授权覆盖同资源 list 回退（可编译才算已配置）；list 未配置时详情/预览回退 list；字段权限保持精确隔离；规则表名必须是当前 app registry 中的有效模型 label | `tests/unit/common/test_data_scope_menu.py` · `tests/unit/common/test_data_permission_filter.py` · `tests/unit/common/test_serializer_field_permission.py` · `tests/unit/demo_seed/test_demo_permissions.py` |

## 非阻塞 / 定时档

| workflow | 内容 | 触发 |
|---|---|---|
| `test-nightly-pg.yml` | PG 容器测试档（每周六 UTC 18:30）：方言 / 连接池 / pk 序列类缺陷分诊 | schedule（红不阻断 PR） |
| `sql-sampling.yml` | N+1 抽样常态档：`scripts/sql_sampling.py` 在真 PG + Redis 上实测含 `SerializerMethodField` 的 list 端点（页宽 5 / 40）每请求 SQL 数，斜率 ≥ 0.5 判 N+1；JSON + markdown 摘要落 artifact，摘要进 step summary | schedule（每日 UTC 19:30）+ workflow_dispatch（红不阻断 PR） |
| `perf.yml` | k6 性能基线对比（CI 断崖档） | workflow_dispatch / schedule |
| `e2e-perf.yml`（xadmin-client） | 前端体验基线 linux-ci 档：`e2e/perf.e2e.ts` 采集 TTFB/FCP/LCP/CLS，同环境基线存在时按断崖档比对（TTFB ×3 / LCP ×2.5 / CLS +0.05，cap 固定上限），指标落 `perf-metrics` artifact；`mode=update` 只录制基线 artifact（由人工确认提交，CI 不改仓库文件） | schedule（每日 UTC 21:00）+ workflow_dispatch（红不阻断 PR） |
| `build-base-image.yml` / `build-image.yml` | 镜像构建（多架构推送 + 镜像构建溯源 attestation + SBOM 随 Release 分发） | push / release |
| `publish-kernel.yml` | 内核分发包发布：SBOM + 构建溯源 + 私有源上传 + 发布后干净 venv 核验（`verify-publish`）+ Release（`prerelease`；dry-run 默认） | workflow_dispatch |
| `publish-pypi.yml` | PyPI 独立分发包统一发布：版本 / 专属 tag 门禁 + 构建验包 + SBOM / 构建溯源 + 上传到 PyPI 兼容索引（公网或自建）+ 发布后干净 venv 核验 + Release（`prerelease`；dry-run 默认） | workflow_dispatch / workflow_call |
| `build-official-plugin-sources.yml` | 全部 10 个可选官方源码插件归档批量构建（`scripts/build_official_plugin_sources.py`，输出 `index.json` + 每包 `.sha256`，zip / tar.gz）；自检索引 / sha256 后只上传 Actions artifact，不创建 Release / tag、不上传包 | workflow_dispatch |
| `build-official-plugin-market-index.yml` | 官方插件市场索引构建（`scripts/build_official_plugin_market_index.py`，签名 `.xadminpkg` + `xadmin-plugin-index.json`）；从 secret `XADMIN_OFFICIAL_MARKET_SIGNING_KEY` 取私钥并用可信公钥验签，复验摘要后只上传 Actions artifact，不创建 Release / tag、不发布文档站 | workflow_dispatch |
| `plugin-compat-matrix.yml` | 多宿主版本静态兼容矩阵（`check_plugin_compat_matrix.py --host-versions`）：按多个宿主版本分别校验官方包 / 示例 / 模板清单与前端扩展清单的 `host` / `sdk` 区间；真实制品级矩阵待制品环境（`host_versions` 输入预留占位） | schedule（每日 UTC 18:00）+ workflow_dispatch |
| `publish-sdk.yml` / `publish-cli.yml`（xadmin-client） | 前端分发包发布：`@xadmin-io/sdk` 与 `@xadmin-io/cli`（npm；默认 `dry_run=true`，真实发布需 `NPM_TOKEN` / `NODE_AUTH_TOKEN` 与包名归属） | workflow_dispatch |
| `publish-xadmin-cli.yml` | 独立 CLI 分发入口包 `xadmin-cli` 发布：经 `publish-pypi.yml` 执行版本一致性校验 + `uv build` + wheel 内容校验 + CycloneDX SBOM + 发布后干净 venv 核验（默认 `dry_run=true`；真实上传需 `XADMIN_CLI_PUBLISH_URL` / `XADMIN_CLI_PUBLISH_TOKEN`） | workflow_dispatch |
| `renovate.yml` | 依赖升级 PR | schedule |

## 新增门禁的登记约定

1. 守护脚本放 `scripts/check_*.py`（可被 `tests/unit/scripts/test_gate_scripts.py` 反向自测），
   守护测试放 `tests/` 对应目录（pytest 自动收集）；
2. 挂到 `lint.yml`（静态）或 `test.yml`（需依赖）对应 job；
3. 在本文件「门禁总览」或「守护测试」表登记一行——含守护语义与本地复跑命令；
4. 门禁豁免（allowlist / 基线）只减不增，新增必须注明理由与去向。
