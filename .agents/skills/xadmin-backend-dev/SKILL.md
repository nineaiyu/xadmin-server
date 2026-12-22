---
name: xadmin-backend-dev
description: xadmin 后端开发工作流（xadmin-server）：新增列表页/接口/权限点、表单弹层后端、模型迁移种子字典、新 app/模块、缺陷修复、重构性能、依赖升级、异步任务、i18n 与契约变更时使用；给出规则链、任务路由、施工顺序、后端红线、分级验证证据与停止条件；边界：不替代发版/部署/前端/审查 skill；二开插件、runtime 扩展与插件安装升级交 xadmin-plugin-dev。Use when developing or changing xadmin-server backend code, metadata, permissions, seeds, migrations, or backend tests in the xadmin workspace.
---

# xadmin 后端开发

> 本 skill 是跨 AI agent 通用的**可执行工作流**，不是项目说明文档。
> 命令默认为 `xadmin-server/` 根目录；前端/跨仓命令另标 `cd xadmin-client` 等。未激活 `.venv` 时，`python manage.py` 与 `python scripts/...` 前加 `uv run`。
> 事实冲突时以代码、配置与权威文档为准；权威入口是 `xadmin-server/docs/README.md`。

## 一、适用与边界

**适用**：`xadmin-server/` 内的后端开发——模型与迁移、序列化器、ViewSet/`@action`、元数据协议、权限点与菜单种子、数据/字段权限、契约、Celery 任务、缓存、i18n、后端测试与门禁、缺陷修复、拆分/性能重构、后端依赖升级。

**不适用（切换 skill）**：纯前端页面与组件（`xadmin-frontend-dev`）；二开插件 / runtime 扩展（`xadmin-plugin-dev`）；根因未明的排障与环境故障（`xadmin-troubleshoot`）；只读代码审查（`xadmin-code-review-startup`）；发版/打 tag/版本同步（`xadmin-release`）；安装/升级执行/容器与部署运维（`xadmin-deploy`）；工作区级编排（`xadmin-dev`）。跨边界时只完成本 skill 的后端侧改动，并在清单中注明交接项。

**通用纪律**：最小改动；先查现成实现再动手；不造平行机制；不顺手重构、格式化、升级依赖或改无关文案；范围外发现只报告不修；不把台账/评审编号写进源码、测试、种子、配置；不伪造或夸大验证结果。

## 二、开工规则链（按序，不跳步）

1. **读规则链**：`AGENTS.md`（工作区根）→ `xadmin-server/AGENTS.md` → 任务对应的 `xadmin-server/docs/ai-dev-playbook.md` 章节及其「必读」→ 本 skill。用户当前指令优先级最高；只改前端也要先读根 `AGENTS.md`。权威文档读不到就停下报告，不凭记忆施工。
2. **查现成实现**：`xadmin-server/docs/guide/recipes.md`（扩展处方）、`xadmin-server/docs/architecture/framework-cookbook.md`（选型/覆写红线）、`xadmin-server/docs/architecture/component-handbook.md`、`xadmin-server/docs/guide/secondary-dev-quickref.md`，再搜同域代码。**没查就新建 = 返工**；新增抽象须有第二使用方或写明不可替代理由。
3. **查工作区状态**：`git -C xadmin-server status --short`（前端同理 `git -C xadmin-client`）。多窗口共用工作区，未提交改动可能不是你的：不回滚、不 stash、不覆盖、不顺手修复；工作区根不是 git 仓库，git 只在子仓执行。
4. **列改动面清单**：要改的文件（模型/序列化器/视图/路由/种子/契约/测试）；跨仓影响（`xadmin-client` 契约与类型/页面、`xadmin-docs` 文档站）；需同步的登记面（权限点/菜单/字段权限/i18n/错误码/缓存键/模块声明）。清单之外的文件不碰。
5. **定验证计划**：按后文「验证分级」写出定向 pytest、静态检查、定向 `check_*.py`、迁移/种子/权限对账、是否需重启容器与 E2E `*:fresh`。写不出验证计划，说明任务没想清楚，先回去对齐需求。
6. **开工输出（简短）**：任务类型与对应章节、改动面清单、验证计划、需用户确认的问题（如有）。
7. **静默失效先查陷阱**：出现「改了没效果 / 没报错但功能失效」先读 `xadmin-server/docs/dev-pitfalls.md` 与 `xadmin-server/docs/guide/troubleshooting.md`，再读源码与日志；以可执行事实为准。

## 三、任务路由（任务 → 权威章节/入口）

| 任务 | 必读权威（`xadmin-server/docs/` 下） | 样例/入口与要点 |
|---|---|---|
| 新增列表页/管理页 | `ai-dev-playbook.md` §一；`architecture/metadata-protocol.md`；`guide/menu-maintenance.md`；`architecture/permission.md`；`guide/recipes.md` | 后端样例 `xadmin-server/system/views/platform/tag.py`；前端样例 `xadmin-client/src/views/system/role/index.vue`；`generate_crud` 主线见 `guide/first-module-30min.md` |
| 新增接口/`@action`/集成端点 | `ai-dev-playbook.md` §二；`architecture/framework-cookbook.md`；`architecture/permission.md`；`exception-handling.md` | `xadmin-server/packages/xadmin-demo/demo/views.py` 的 `push` 范例；共享权限声明在 `xadmin-server/packages/xadmin-common/common/core/permission_meta.py` |
| 表单/弹层/前端组件 | `ai-dev-playbook.md` §三；`architecture/component-handbook.md` §六；`guide/recipes.md` | 后端只做序列化器/元数据/校验/字典；页面、`addDialog`/`addDrawer`、样式交 `xadmin-frontend-dev` |
| 模型/迁移/种子/字典 | `ai-dev-playbook.md` §四；`guide/recipes.md`；`dev-pitfalls.md`；`guide/menu-maintenance.md`；`architecture/cache.md` | 字段权限用 `sync_field_permissions`；字典用 `DictChoiceField` + 归属层 `seeds/datadict.json`；种子口径见 `guide/menu-maintenance.md` |
| 新 app/模块 | `ai-dev-playbook.md` §五；`guide/first-module-30min.md`；`architecture/模块化与功能裁剪.md` | `generate_crud`、`generate_module`、`manage.py xadmin module list` |
| 二开插件 / runtime 扩展 | 先加载 `xadmin-plugin-dev`；`ai-dev-playbook.md` §五；`guide/plugin-quickstart.md`；`guide/plugin-15min.md` | `xadmin package create/install` 主线与插件验收见该 skill；插件样例 `xadmin-server/examples/plugins/xadmin-demo-plugin` |
| 缺陷修复/静默失效 | `ai-dev-playbook.md` §六；`dev-pitfalls.md`；`guide/troubleshooting.md` | 先复现再分诊：缩到单测/单接口/单请求，判断代码/数据/环境/负载；一次只改一个变量，保留失败现场 |
| 重构/拆分/性能优化 | `ai-dev-playbook.md` §七；`architecture/framework-cookbook.md`；`architecture/cache.md`；`metrics.md` | 行为不变先立证（特征测试/响应形状/基准数据）；N+1 先测量后修；行数超限按域拆分，不登记基线 |
| 依赖/运行时升级 | `ai-dev-playbook.md` §八；`ci-gates.md`；`ops/release-checklist.md`；`plans/触发制任务清单-长期.md` §四 | 时间窗纪律，条件未到不立项；`uv` / `pnpm` 锁文件是唯一入口，不手改锁文件、不混无关升级 |
| 存量库升级/迁移兼容 | `ops/upgrade-stock.md`；`guide/upgrade-faq.md` | 按版本区间判定库状态：全新空库 / 6.0 当前迁移链走标准 `migrate` + `post_upgrade`；4.x / 5.x 旧库 6.0 不兼容旧表名/旧数据，走 `upgrade-stock.md` §三「备份 → 清库重建 → 按需回灌」；旧 `upgrade_check` 已移除 |
| 上线前自检 | `xadmin-server/AGENTS.md` §二；`guide/troubleshooting.md` | `python manage.py doctor`；种子/权限/模块种子缺口以命令输出为准 |

## 四、施工顺序（契约 → 后端 → 前端 → 权限/种子 → 测试，不跳层）

1. **契约先行**：接口响应结构或元数据形状变更，先改 `xadmin-server/docs/schema/`（`search-columns.schema.json` / `search-fields.schema.json` / `api-response.schema.json` / `routes-payload.schema.json` / `ws-frame.schema.json`），再改后端代码，最后在 `xadmin-client/` 执行 `pnpm sync:contract`（OpenAPI 变更先 `python manage.py dump_openapi` 再同步；`ws-frame.schema.json` 由 `python scripts/gen_ws_frame_schema.py` 生成，不手改生成物）。破坏性契约变更先征得用户确认。
2. **后端实现**：模型 → 迁移 → 序列化器/服务 → ViewSet/`@action`/路由 → 信号/异步任务。响应统一 `ApiResponse`（成功 `code=1000`）；业务失败用 `code != 1000` + `detail`（前端依赖 `detail` 展示）；新错误码先在 `xadmin-server/docs/exception-handling.md` 登记；客户端错误不得伪装成 HTTP 200，未预期异常只回通用文案并记日志。
3. **前端消费（如涉及）**：契约/元数据就绪后再同步前端（`BaseApi` + `RePlusPage` 消费，不手写 `el-table` + 权限逻辑替代元数据驱动）；本任务不含前端时在改动面清单写明需交接的接口/字段/词条/类型。前端细节切换 `xadmin-frontend-dev`。
4. **权限/种子与登记面**：新增接口 → 所属应用 `xadmin-server/<app>/seeds/menu.json`（权限点，`动作:组件名`）与 `xadmin-server/<app>/seeds/menumeta.json`（前端路由/按钮元数据）；只有平台级目录与跨域页面才落 `xadmin-server/loadjson/`。按需同步字段权限、i18n、错误码、缓存键、模块声明；新 app 注册进 `xadmin-server/config.yml` 的 `XADMIN_APPS`。
5. **测试与验证**：新增行为补守护测试；修缺陷先写失败用例；权限相关测「已授权可用 + 未授权 403」；文案断言用 zh/en 双语写法；跨仓守护测试在兄弟仓缺失时 `skip`；最后按「验证分级」跑门禁并收集证据。

## 五、后端红线（违反即返工）

### 元数据协议与 ViewSet
- 元数据四件套：`search-columns`、`search-fields`、`choices`、列表 `?with_meta=1`；**序列化器是唯一真源**。字段进接口看 `Meta.fields`；进列表默认列看 `Meta.table_fields`；搜索字段进 `filterset_class` 且同时列入 `Meta.fields`；排序白名单 `ordering_fields`。
- 有 `table_fields` 或 `filterset_class` 的 ViewSet **必须同时混入** `SearchFieldsAction` 与 `SearchColumnsAction`，否则前端列/搜索元数据缺失（表现为有数据但单元格为空、表头无列）。`BaseModelSet` 默认已含；自组 mixin 时逐个核对。
- ViewSet 选型默认 `BaseModelSet`；只读/更新/无详情等按 `xadmin-server/docs/architecture/framework-cookbook.md` 选对应基类或 mixin。自定义动作用 DRF `@action` + `ApiResponse`，`docstring` / `summary` 必写。
- 覆写红线：批量删除需要触达 `perform_destroy` 副作用时，二选一——覆写 `batch_destroy`（保留 `@extend_schema` + `@action` 装饰器，否则路由 405）或覆写 `_needs_rowwise_delete()` 返回 `True`；覆写 `perform_destroy` / `batch_destroy` / `get_queryset` 必须补守护测试（参照 `xadmin-server/tests/unit/common/test_modelset_override_guard.py`）。
- 查询统一走 `filter_queryset` / `get_filter_queryset`，禁止手写裸 `.filter()` 绕过数据权限与审计口径；关联加载按序列化器声明自动推断 `select_related` / `prefetch_related`，不手写绕过。
- 类型判定 `get_field_type` 用 `isinstance`（子类如 `DictChoiceField` 必须命中 `labeled_choice`），不用类名精确匹配；新增/调整 `input_type` 同步 `xadmin-server/docs/architecture/metadata-protocol.md`、Schema 与前端四通道登记。
- 字典驱动字段（`DictChoiceField` / `LabeledChoiceField`）的写入路径必须有测试（历史缺陷：choices 反向映射写坏）；`upload` 关联写路径空值必须 None 安全。

### 权限点与种子
- **权限点是数据不是代码**：权限码 `动作:组件名`；**同一 `(path, method)` 只登记一个权限码**（运行时权限解析以 path 为字典键，多码互相覆盖，字段权限/菜单上下文可能绑错）。`PUT` 等生成器不产出的方法需手工登记。
- 共享端点用 `@shared_permissions` 在视图声明处登记（注册表优先，兜底表仅兼容期保留），**不得直接改权限解析**；并补/更新守护 `xadmin-server/tests/unit/common/test_core_permission.py`。与父级 list 同权限或回退场景用 `@shared_list_action` / `@parent_fallback_action` 声明式登记。
- 新增 action/端点要同步给已拥有该页面的内置角色授权：在所属应用 `xadmin-server/<app>/seeds/grants.json` 补权限点名，且 `xadmin-server/<app>/seeds/manifest.json` 声明 `"grants": "grants.json"`；缺失时该层菜单不授予任何种子角色。只给页面不给权限点会导致「页面能开、页内接口 403」。
- 种子回写与对账：`python manage.py sync_menu_permissions --update-seed` 按归属回写各层，改完 `python manage.py sync_menu_permissions --dry-run` 确认「缺口 0 条」；前端双向对账见 `xadmin-client` 的 `pnpm check:menu-permissions` 与 `xadmin-server/docs/guide/menu-maintenance.md` 白名单口径。
- 新增字段后跑 `python manage.py sync_field_permissions --update-seed`（字段树 + 新增字段白名单，不动历史裁剪），用 `--dry-run` 预览影响面。字段权限 fail-closed，漏配会让非超管静默缺列。
- 权限缓存 fail-closed：缓存/查询异常按 403 处理，不得降级放行；绕过 ORM 的写路径必须补信号或手动失效缓存。

### 迁移、docstring、i18n
- **不改已发布的初始/基线迁移**；结构变更用 `makemigrations` 生成新迁移；迁移中无法自动生成的 DDL（扩展、索引等）以 `RunPython` 放链首，失败只告警不阻断（检索能力降级）；改完 `python manage.py makemigrations --check --dry-run` 必须 `No changes detected`。存量库升级路径按 `xadmin-server/docs/ops/upgrade-stock.md`，不跳过预检、不手工改迁移账本。
- **docstring 首行 = 菜单显示名**：视图类与 `@action` 的 docstring 首行必须是精炼名词短语（≤24 字、不带句号），详细说明下沉到空行之后的段落。首行会被权限点同步取作 `MenuMeta.title`；守护 `python scripts/check_menu_titles.py`。
- **i18n**：后端新增 `_()` 文案必须补 `xadmin-server/locale/zh/LC_MESSAGES/django.po` 的 zh 译文（无空译文、无 fuzzy、无重复）；模型 `verbose_name` 用 `_()` 包裹；改完跑 `python scripts/check_i18n_catalog.py`。测试断言与语言环境无关（zh/en 双语或 gettext 同源取值）。
- 改种子（`loadjson/` 或 `<app>/seeds/`）后：`python manage.py load_init_json --check` 0 error → `python manage.py load_init_json` 复灌 → 重启容器；种子文件改动不会自动生效。演示账号权限面回弹时按 `xadmin-server/docs/dev-pitfalls.md` 补 `seed_demo_admin`。

### 缓存、异步任务、模块与代码约束
- 缓存键必须**单文件前缀**命名并在 `xadmin-server/scripts/check_cache_keys.py` 体系登记；新增/改动跑 `python scripts/check_cache_keys.py --strict`，并在 `xadmin-server/docs/architecture/cache.md` 登记键、TTL、失效路径与失效矩阵。响应缓存只用于读多写少、按用户隔离的 GET；写路径与导出不得缓存。任何 raw SQL / `bulk_update` 等绕过 ORM 的写路径必须手动失效权限/响应缓存或补信号。
- Celery 任务：`@shared_task` 必须显式声明投递语义——一次性任务 `acks_late=True` 且实现体幂等；周期/启动任务由 `@register_as_period_task` / `@after_app_ready_start` 自愈；确需豁免在 `EXEMPT` 表登记理由；守护 `python scripts/check_task_acks.py`。周期任务放 `xadmin-server/<app>/tasks.py`，`module=` 填所属可裁剪模块 id；重活经 `xadmin-server/<app>/config.py` 的 `TASK_ROUTES` 路由到 heavy 队列。
- 模块裁剪：新增模块入口在 `xadmin-server/<app>/xadmin.json` 的 `modules` 中用 `generate_module` 写入/合并（`ModuleSpec` 声明 menus/permissions/routes/ws/depends，含 `ws_routes` 归属；唯一声明源），否则裁剪预设漏项；验证 `python manage.py xadmin module list` 与 `doctor`。新 app 未进 `config.yml` 的 `XADMIN_APPS` 时其 `seeds/` 被静默忽略。
- 行数门禁：单文件 ≤500 行、单函数 ≤100 有效代码行（剔除空行、纯注释行与 docstring）；超限按域拆分，不登记基线；守护 `python scripts/check_file_length.py`、`python scripts/check_function_length.py`。
- 依赖方向：业务 → 工程 → 内核，禁止反向 import；跨 app 调用走目标 app 的 `services` 契约层，不直接 import 其 models/views；守护 `python scripts/check_cross_app_imports.py`、`python scripts/check_package_dependencies.py`。`except Exception` / 裸 except 必须带理由声明且按基线只减不增，不得吞异常掩盖失败；守护 `python scripts/check_broad_exceptions.py`。
- **禁止伪绿**：不删/跳过/注释测试，不放宽断言，不上调基线/白名单，不用重建库或重启掩盖问题，不静默扩大改动范围；测试环境脏了走 `bash xadmin-server/ops/test_env_reset.sh` 或 `*:fresh`。不把真实口令/密钥/令牌写进种子、测试、文档。删除文件一律 `mv` 到工作区根 `_delete/` 回收站，不 `rm -rf`；不改 `git config`、不强推、不 `--amend`；`git add/commit/stash` 仅在用户明确要求时执行，且提交前全量暂存并用 `git show --stat` + `git status --short` 双核对。

## 六、验证分级与完整证据

**按改动面选门禁，不是无脑全量堆砌**；全量门禁统一索引是 `xadmin-server/docs/ci-gates.md` 与 `xadmin-server/AGENTS.md` §六。

- **定向级（每次必做）**：相关 pytest（单文件/单用例）；`uv run ruff format --check . && uv run ruff check .`；按改动面跑定向 `check_*.py`。只改内部实现也要跑相关用例与静态检查。
- **高风险级（接口/元数据/权限/契约/迁移/种子/异步/跨仓事实）**：加 `uv run mypy`、受影响定向守护脚本、迁移漂移、`load_init_json --check`、`sync_menu_permissions --dry-run`、`sync_field_permissions --dry-run`；按需跑相关 E2E；跨仓事实跑 `cd xadmin-server && python3 scripts/workspace_health.py --tier fast`；提交前跑全量 pytest `uv run pytest -n auto`（先起真 PG + 真 Redis 测试栈 `docker compose -f compose.test.yml up -d`，在 `xadmin-server/` 执行）。
- **测试栈纪律**：同一测试栈只跑一轮 pytest（两轮并发会在 `django_db_setup` 互踩测试库；`xadmin-server/tests/conftest.py` 用 PG advisory lock 串行化，确需并发才设 `XADMIN_ALLOW_CONCURRENT_PYTEST=1`，不推荐）；缺省档位是真 PG + 真 Redis 的 `settings_real`。
- **运行期验证**：改后端运行时代码后必须重启容器并在真实环境实测——`docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy`（约 5s；改 Celery 任务/配置时加 `xadmin-celery-beat`；长任务可加 `-t 3`；`--hot` 只让 web 容器自动重载，Celery / beat / 配置变更仍须 restart）。重启后在真实开发栈/页面/接口验证改动路径、未授权 403、列表列与表单行为；**单测通过 ≠ 做完**。
- **E2E `*:fresh` 规则**：改了后端（模型/视图/迁移/配置）必须用 `*:fresh` 变体（杀旧进程 + 重置独立 `xadmin_e2e` 库），否则复用旧进程得到假结果。在 `xadmin-client/` 执行：`node scripts/e2e-run.mjs smoke:fresh`，全量双浏览器 `pnpm test:e2e:fresh`；定向 spec 用 `node scripts/e2e-run.mjs run e2e/xxx.e2e.ts --project=chromium`，**不要用 `pnpm test:e2e -- <spec>`**（会跑全量）。失败先按 `xadmin-client/e2e/README.md` 分诊；隔离复跑仍失败或双浏览器同点失败才按回归处理；用例须幂等（双浏览器共享种子库）。
- **文档改动（若触及 `xadmin-server/docs/`）**：新增文档登记 `xadmin-server/docs/README.md`，跑 `python scripts/check_doc_facts.py`、`check_doc_index.py`、`check_doc_paths.py`、`check_doc_size.py`、`check_adr_status.py`、`check_tutorial_mirror.py` 等对应项（完整清单见 `xadmin-server/docs/ci-gates.md`）。

```bash
cd xadmin-server

# 相关用例（单文件 / 单用例）
uv run pytest tests/unit/<app>/test_xxx.py -q
uv run pytest tests/integration/<app>/test_xxx.py::TestX::test_y -q

# 静态（高风险改动加 mypy）
uv run ruff format --check . && uv run ruff check . && uv run mypy

# 迁移、种子、权限对账（按改动面）
python manage.py makemigrations --check --dry-run   # 必须 No changes detected
python manage.py load_init_json --check             # 0 error
python manage.py sync_menu_permissions --dry-run    # 缺口 0 条
python manage.py sync_field_permissions --dry-run   # 动字段时预览影响面

# 定向守护脚本（按改动面从 xadmin-server/docs/ci-gates.md 取对应项）
python scripts/check_menu_titles.py
python scripts/check_i18n_catalog.py
python scripts/check_cache_keys.py --strict
python scripts/check_task_acks.py

# 运行期验证
docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy

# E2E（改后端必须 *:fresh；实际在 xadmin-client/ 执行）
cd xadmin-client && node scripts/e2e-run.mjs smoke:fresh
```

**证据格式**：每条结论给「命令 + 关键输出」（用例数、退出码、关键响应、截图路径）；失败、跳过、未验证部分明确写出并说明原因；不编造结果，不把单测通过说成已完成。收尾报告固定包含：变更摘要、验证证据、未验证/失败项、diff 审查清单结果。

## 七、停止并询问用户（不猜、不硬做）

- 需求歧义、验收口径不明，或需要自行猜测业务语义。
- 需要修改接口契约（尤其破坏性变更）、权限模型、数据/字段权限模型，或改动跨 app 边界。
- 需要新增依赖、升级运行时/框架版本、修改已发布迁移，或存量库升级路径取舍不定。
- 多套方案取舍不定，或改动范围超出任务、需要动清单外文件或跨仓协调。
- 需要删除文件、重置数据库、执行破坏性操作（先确认；删除走 `_delete/` 回收站）。
- 工作区已有未提交改动与改动面冲突，或需覆盖他人正在写的文件。
- 需要 `git commit` / 推送 / 打 tag / 发版，但用户未明确授权。
- 验证环境不可用且无等价替代（容器、真 PG/Redis 起不来）：环境问题最多重试一次，仍失败就报告阻断、已排除的假设与所需支持，不伪造验证、不绕过门禁。
- 实际实现与权威文档或本 skill 冲突且无法在最小改动内对齐：停下报告差异，先对齐再动手。

## 八、收尾清单（diff / 证据 / 完成判据）

- **Diff**：`git -C xadmin-server status --short` 与 `git -C xadmin-server diff --stat`（含暂存面时看 `--cached`）；只包含改动面清单内文件；无顺手重构/格式化/无关生成物；不覆盖他人改动；未提交（除非用户明确要求）。
- **复用与抽象**：查过 `xadmin-server/docs/guide/recipes.md`、组件手册与同域实现；没有平行造轮；新增抽象有第二使用方或写明不可替代理由。
- **同步面**：契约（`xadmin-server/docs/schema/` + `xadmin-client` 镜像/类型）、权限点与菜单（`seeds/` + grants）、字段权限、i18n（zh `.po`）、错误码（`xadmin-server/docs/exception-handling.md`）、缓存键（`xadmin-server/docs/architecture/cache.md` + 门禁）、迁移、模块声明——按任务类型逐一确认已同步或写明不适用。
- **测试与证据**：新增行为有守护用例；缺陷有复现用例并转绿；相关既有用例不回归；定向门禁、迁移漂移、种子/权限对账、重启后真实环境验证、E2E `*:fresh`（如适用）均有命令与关键输出；未验证/失败项已列明。
- **完成判据**：相关 pytest 与定向门禁全绿；迁移无漂移（动模型时）；种子 `load_init_json --check` 0 error 且需要时已复灌；权限对账缺口 0；后端运行时代码已重启并实测；接口/元数据/权限改动已跑相关 E2E 或说明为何不需要；`git status` 只剩预期改动。全部满足才报完成。

## 九、跨 skill 路由与边界

| Skill | 何时加载/切换 | 边界 |
|---|---|---|
| `xadmin-dev` | 任务类型未定、需要工作区级开工/收工协议或跨仓编排时 | 负责整体规划与通用纪律；后端施工细节以本 skill 为准 |
| `xadmin-frontend-dev` | 需要改 `xadmin-client/` 页面、组件、`utils/hook.tsx`、弹层、样式、前端词条、前端单测或 E2E spec 时 | 前端四通道、组件与门禁由它负责；本 skill 只准备后端契约/元数据/种子并给出对账要求 |
| `xadmin-plugin-dev` | 新增 / 修改二开插件、runtime 扩展、扩展原语贡献或插件安装升级时 | 插件路线与插件验收由它负责；宿主内建 API 与公共契约改动仍归本 skill 主责 |
| `xadmin-release` | 用户明确要求发版、打 tag、版本号同步、发布 checklist 或镜像链路时 | 本 skill 不改版本事实源、不打 tag、不执行发布 |
| `xadmin-deploy` | 安装、升级执行、容器/Compose 运维、备份恢复、存量库升级实操时 | 本 skill 只改后端代码、迁移判定口径与文档；不改部署脚本与运行环境 |
| `xadmin-troubleshoot` | 现象不稳定、根因未明、怀疑环境/数据/负载问题，需要系统分诊时 | 本 skill 负责已定位的后端修复与验证；纯环境与只读排查交它 |
| `xadmin-code-review-startup` | 只读代码审查、审查启动/续跑、启动状态卡时 | 审查流程零写入；本 skill 的写入类施工不适用 |

切换时保留当前改动面清单与已验证证据，避免重复开工；不越过其他 skill 的写入范围。
