# AI 施工手册（任务级开工指引）

> 面向所有 AI 编码代理（Cursor / Claude Code / Codex / CLI 等）以及人类开发者的**任务级施工图**：
> 按任务类型取对应章节，每节给「必读 → 样例 → 步骤 → 门禁 → 完成判据」。
>
> **定位**：工作区根 `AGENTS.md` 与各仓 `AGENTS.md` 是「在这个仓库里该怎么做」的规则，
> 本手册是「这类活具体怎么干」的施工说明。规则细节不在这里复制——冲突时以 AGENTS.md
> 与代码为准，并回写本手册。按任务选择 `.agents/skills/` 下的通用 skill 即可获得规则入口与完成判据。

## 任务路由表

| 你要做的事 | 章节 | 第一入口 |
|---|---|---|
| 新增列表页 / 管理页面 | [§一](#一新增列表页元数据协议) | `docs/guide/recipes.md` R9 |
| 新增接口 / `@action` / 集成端点 | [§二](#二新增接口--权限点viewset-action) | `docs/guide/framework-cookbook.md` |
| 表单 / 弹层 / 前端组件 | [§三](#三新增表单--弹层--前端组件) | `docs/architecture/component-handbook.md` §六 |
| 模型 / 迁移 / 种子 / 字典 | [§四](#四模型变更--迁移--种子) | `docs/guide/recipes.md` R1 |
| 新增 app / 模块 | [§五](#五新增-app--模块) | `docs/guide/first-module-30min.md` |
| 二开插件 / runtime 扩展 | [§五](#五新增-app--模块)；先加载 `xadmin-plugin-dev` | `docs/guide/plugin-quickstart.md` |
| 修 bug / 回归 / 静默失效 | [§六](#六缺陷修复) | `docs/dev-pitfalls.md` |
| 重构 / 拆分 / 性能优化 / UI 一致性 | [§七](#七重构--拆分--性能优化) | `docs/architecture/framework-cookbook.md` |
| 依赖 / 运行时版本升级 | [§八](#八依赖升级--版本窗口) | `docs/plans/触发制任务清单-长期.md` §四 |

---

## 〇、通用开工协议（所有任务先过这一节）

### 0.1 开工前四步

1. **读规则链**：工作区根 `AGENTS.md` → 目标仓库 `AGENTS.md` → 本手册对应章节。
   只改前端也要读根 AGENTS.md（E2E 铁律、安全禁区、验证口径都在那里）。
2. **查现成实现**：先查 `docs/guide/recipes.md`（23 条扩展处方）、
   `docs/architecture/component-handbook.md`（组件与扩展点速查）与同域代码 grep。
   **没查就新建 = 返工**。
3. **写改动面清单**：动手前列出要改的文件（后端 / 前端 / 种子 / 契约 / 测试）、跨仓影响、
   需要同步的登记面（权限点 / 菜单 / i18n / 错误码 / 缓存键）。清单之外的文件不碰。
4. **定验证计划**：单测 / 门禁子集 / E2E 变体 / 是否需要重启容器。写不出验证计划，
   说明任务还没想清楚，先回去对齐需求。

### 0.2 施工纪律（红线）

- **最小改动**：只改与任务相关的代码；不做顺手重构、格式化、依赖升级、无关文案。
- **不造平行机制**：先搜同能力实现（组件 / hook / utils / service / 处方），确实没有才新增；
  新增抽象必须有第二个使用方，或写明不可替代的理由。
- **层序正确**：契约（`docs/schema/`）→ 后端 → 前端 → 权限 / 种子 → 测试。
  跨层改动按序推进，不跳层。
- **不确定就停**：需求歧义、需要改契约 / 权限模型 / 新增依赖、要改的范围超出任务、
  多套方案取舍不定——先问用户，不猜。
- **不换假绿**：不删测试、不跳门禁、不放宽断言、不用「重建库 / 重启」掩盖问题；
  测试环境脏了走 `ops/test_env_reset.sh` 或 `*:fresh` 变体。
- **不提交**：只有用户明确说「提交 / commit / 发版」才执行 `git commit` / 推送。

### 0.3 收工前的 diff 审查清单（与两仓 PR 模板同款）

- [ ] **复用检查**：查过 recipes / 组件手册 / 同类实现，没有平行造轮
- [ ] **抽象检查**：新增抽象有第二个使用方，或写明不可替代理由
- [ ] **范围检查**：diff 只含任务相关文件，无顺手重构 / 格式化 / 无关文件
- [ ] **同步检查**：契约 / 权限点 / 菜单 / i18n / 迁移 / 错误码按任务类型已同步
- [ ] **测试检查**：新增行为有守护用例，修缺陷有复现用例
- [ ] **证据检查**：给出命令 + 关键输出；失败、跳过、未验证部分明确写出

### 0.4 验证证据怎么给

- **后端改动**：相关 pytest + 门禁子集通过后，还要
  `docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy`（约 5s；
  改 celery 任务 / 配置时加 `xadmin-celery-beat`）后在真实环境实测——单测通过 ≠ 做完。
  改了后端必须用 E2E `*:fresh` 变体（杀旧进程 + 重置独立库），否则是假失败。
- **前端改动**：vitest + `pnpm typecheck` + `pnpm lint` + 相关 `check:*`；
  UI 改动要启动 `pnpm dev`（:8848）在浏览器实测正常 / 边界路径。
- **证据格式**：命令 + 关键输出（用例数 / 退出码 / 截图路径）；
  失败或未验证的部分明确写出来，不粉饰。

---

## 一、新增列表页（元数据协议）

**适用**：新增管理列表页、带增删改查的页面。

**必读**：`docs/architecture/metadata-protocol.md`（元数据协议语义）、
`docs/guide/recipes.md` R9~R14（页面级定制）、
`docs/guide/menu-maintenance.md`（种子 path ↔ 组件目录口径）、
`docs/architecture/permission.md`（权限码 = `动作:组件名`）。

**参考样例**：

- 后端 ViewSet（元数据四件套 + 动作）：`system/views/platform/tag.py`
- 权限种子：`system/seeds/menu.json` + `system/seeds/menumeta.json`
- 前端页面壳 + 列/按钮工厂：`src/views/system/role/index.vue` +
  `src/views/system/role/utils/hook.tsx`（客户端仓库）

**施工步骤**：

1. 模型与序列化器（见 §四）；`BaseModelSerializer`，列表用 `select_related` / `prefetch_related`。
2. ViewSet：`BaseViewSet` 按需混入 `SearchFieldsAction` + `SearchColumnsAction`——
   **有 `table_fields` 或 `filterset_class` 必须同时混入**，否则前端列元数据缺失
   （表现为有数据但单元格为空）。
3. 权限点与菜单：所属应用的 `<app>/seeds/menu.json`（权限点 `动作:组件名`）+
   `<app>/seeds/menumeta.json`（路由 / 按钮元数据）；平台级目录 / 跨域页面才落 `loadjson/`。
   用 `sync_menu_permissions --update-seed` 按归属回写，再 `--dry-run` 确认「缺口 0 条」。
4. 视图类与 `@action` 的 docstring 首行 = 菜单显示名（精炼名词短语、≤24 字、不带句号）。
5. 前端：`src/views/<域>/<页面>/index.vue` 壳 + `utils/hook.tsx`
   （`listColumnsFormat` / `searchColumnsFormat` / `operationButtonsProps`）。
   只读页或无批量操作页显式传 `:selection="false"`；不手写 `el-table` + 权限判断。
6. i18n 词条 zh / en 对称；菜单组件路径与前端目录一致。

**门禁**：

```bash
# 后端
uv run pytest <相关用例> -q
uv run ruff format --check . && uv run ruff check . && uv run mypy
python scripts/check_file_length.py && python scripts/check_function_length.py
python scripts/check_broad_exceptions.py              # 未声明 except Exception 只减不增
python manage.py sync_menu_permissions --dry-run      # 缺口 0
python manage.py load_init_json --check               # 0 error

# 前端（xadmin-client）
pnpm test:run && pnpm typecheck && pnpm lint
pnpm check:menu-components && pnpm check:menu-permissions && pnpm check:i18n
pnpm check:tables && pnpm check:contract && pnpm check:contract-usage
```

**完成判据**：超管菜单可见、列表 / 搜索 / 按钮可见性符合权限点、空单元格 0、
同步登记缺口 0、门禁全绿、`git status` 中只有改动面清单内的文件。

---

## 二、新增接口 / 权限点（ViewSet action）

**适用**：给已有资源加动作接口、独立非 CRUD 接口、对外集成端点。

**必读**：`docs/architecture/framework-cookbook.md`（ViewSet 选型 / 覆写红线）、
`docs/guide/recipes.md` R2 / R3、`docs/architecture/permission.md`、
`docs/exception-handling.md`（错误码规范）。

**施工步骤**：

1. **契约先行**：响应结构或元数据形状有变更，先改 `docs/schema/`，再改代码，
   前端执行 `pnpm sync:contract`；两侧漂移由 `check:contract` 拦截。
2. `@action` 实现，docstring 首行名词短语（≤24 字、无句号），详细说明放空行之后。
3. 权限点入种子：所属应用的 `seeds/menu.json` + `seeds/menumeta.json`；
   **同一 `(path, method)` 只登记一个权限码**；共享端点用 `@shared_permissions`
   在视图声明处登记（不得直接改权限解析），并补 / 更新
   `tests/unit/common/test_core_permission.py` 守护。
4. 新错误码先登记 `docs/exception-handling.md`；业务失败用 `ApiResponse`
   `code != 1000` + `detail`（前端依赖 `detail` 展示）。
5. 新缓存键：单文件前缀命名并过 `check_cache_keys.py --strict`。
6. 前端调用走 `BaseApi` 家族；手写调用点 `.catch(normalizeError)`；
   **HTTP 200 + 业务码失败要在页面显式处理**（拦截器只管 4xx/5xx）。
7. 补测试：接口行为 + 权限（授权 / 拒绝两侧）。

**门禁**：

```bash
uv run pytest <相关用例> -q
uv run ruff format --check . && uv run ruff check . && uv run mypy
python scripts/check_cache_keys.py --strict
python manage.py sync_menu_permissions --dry-run      # 缺口 0
python manage.py load_init_json --check
# 前端
pnpm check:contract && pnpm check:contract-usage && pnpm check:openapi-types && pnpm check:api-routes
```

**完成判据**：权限点已入库（dry-run 缺口 0）、未授权恒 403 / 授权后可用、
契约两侧一致、错误提示可读、新行为有守护用例。

---

## 三、新增表单 / 弹层 / 前端组件

**适用**：新增 / 修改弹窗表单、抽屉、常驻面板、可复用组件。

**必读**：`docs/architecture/component-handbook.md` §六（表单选型判定）、
`docs/guide/recipes.md` R10 / R12、`xadmin-client/AGENTS.md`（前端红线）
（客户端仓库）、`src/components/README.md`（客户端组件三范式）。

**施工步骤**：

1. **表单选型**（先判定再动手）：
   - 标准模型 CRUD → 元数据表单（`addOrEditOptions`，字段来自后端元数据）；
   - schema 不同源 / 元数据表达不了的混合形态 → 手写 `XxxForm.vue` + `getPayload()`，
     校验失败返回 `null` 以保持弹层，并登记 `scripts/handwritten-forms-exempt.json`；
   - 联动隐藏 / 动态显隐走元数据联动，不在前端散写 if。
2. **弹层**：统一 `addDialog` / `addDrawer`；随组件生命周期存续的常驻面板用
   `OverlayDialog` / `OverlayDrawer`（同一 overlay 内核）。
   直接写 `el-dialog` / `el-drawer` 会被 `check:overlays` 拦下（存量基线只减不增）。
3. **刷新顺序**：先 `done()` 关弹层，再 `await load*()` 刷新列表。
4. **样式**：只走语义令牌（颜色 / 字号 / 间距 / 尺寸），禁 Tailwind 调色板类与字面量；
   暗色适配走 `html.dark` 令牌分支，不堆 `!important`。
5. **SFC 单根**，模板注释写在根元素内部（根级注释 + 布局 Transition 会整页空白）。
6. 新用 Element Plus 组件：组件与 `element-plus/es/components/xxx/style/css`
   同时登记 `src/plugins/elementPlus.ts`。
7. 组件 props / emit 契约与文档示例保持一致（`check:docs-components` 对账）。

**门禁**（xadmin-client）：

```bash
pnpm test:run && pnpm typecheck && pnpm lint
pnpm check:forms && pnpm check:overlays && pnpm check:tables && pnpm check:i18n
pnpm check:font-size-literals && pnpm check:color-literals
pnpm check:spacing-literals && pnpm check:size-literals && pnpm check:template-root
pnpm check:docs-components
```

**完成判据**：浏览器实测覆盖正常提交 / 校验失败 / 取消 / 关闭后状态；
深色与窄屏不破版；挂载级特征测试已补；用户可见流程必要时补 E2E。

---

## 四、模型变更 / 迁移 / 种子

**适用**：加字段 / 加模型 / 改约束 / 新增枚举字典 / 新增站点配置键。

**必读**：`docs/dev-pitfalls.md`（「没报错但没效果」先查）、
`docs/architecture/cache.md`、`docs/guide/menu-maintenance.md`、
`docs/architecture/permission.md`。

**施工步骤**：

1. 模型基类：`DbAuditModel` / `DbUuidModel`；需要回收站用软删模型；
   `Meta.ordering` 影响列表默认序，按业务定。
2. 迁移：`makemigrations` 生成**新迁移**；**不改已发布的初始迁移**；
   无法自动生成的 DDL（扩展 / 索引）用 `RunPython` 放链首，失败只告警不阻断。
3. **字段权限**：新增字段后跑 `sync_field_permissions --update-seed`
   （字段树 + 新增字段白名单，不动历史裁剪），`--dry-run` 预览会补到哪些角色。
4. 枚举接入数据字典（`docs/guide/recipes.md` R7）：字典种子按归属进 `<app>/seeds/`。
5. **站点配置键**：成组登记——`public/platform-config.json` 缺省值 →
   类型声明 + 注入缺省 → 读写消费点 → `siteConfig` 读写清单 →
   后端种子 `settings/seeds/systemconfig.json` 的 `WEB_SITE_CONFIG` →
   `pnpm check:platform-config`（死参数 / 断链双检）。
6. 缓存：新缓存键单文件前缀 + 登记（`check_cache_keys.py --strict`）。
7. 种子生效链：`load_init_json --check`（0 error）→ `load_init_json` → 重启容器
   （种子文件改动不会自动生效）。

**门禁**：

```bash
python manage.py makemigrations --check --dry-run     # 必须 No changes detected
uv run pytest <相关用例> -q
python manage.py load_init_json --check
python manage.py sync_field_permissions --dry-run      # 确认新增字段白名单面
python scripts/check_cache_keys.py --strict            # 动了缓存才需要
```

**E2E**：后端模型 / 行为变化必须 `node scripts/e2e-run.mjs smoke:fresh`
（或相关 spec 的 `*:fresh` 变体）。

**完成判据**：空库单链 `migrate` 直达、存量库 `upgrade_check` 无漂移、
字段权限白名单符合预期、种子复灌后真实环境生效。

---

## 五、新增 app / 模块

**适用**：新增业务 app、可裁剪模块、二开插件。二开插件先加载 `xadmin-plugin-dev`，
按 `plugin-quickstart.md` / `plugin-15min.md` 的插件通道走，不把插件混进宿主 app 的改动面。

**必读**：`docs/guide/first-module-30min.md`（生成器主线）、
`docs/architecture/模块化与功能裁剪.md`（六层裁剪）、
`docs/guide/plugin-quickstart.md`（插件三步接入）、`docs/guide/plugin-15min.md`（完整插件主线）、
`docs/guide/plugin-development.md`（插件机制与边界）、
`docs/plans/应用级种子拆分执行计划-2026.10.md`（种子归属）。

**施工步骤**：

1. **优先复用主线**：业务模块走 `generate_crud`；二开优先
   `examples/plugins/xadmin-demo-plugin` 模式（entry point + `ready()` 双路径）。
2. **注册**：新 app 必须进 `config.yml` 的 `XADMIN_APPS`，否则其 `seeds/` 被静默忽略
   （`doctor` 会告警）。
3. **种子**：`<app>/seeds/manifest.json` 自声明 `depends` / `url_prefixes` /
   `config_keys` / `dict_codes`；menu / menumeta / grants / fieldpermission 按归属落位。
4. **模块声明**：在 `ModuleSpec` 中声明（含 `ws_routes` 归属），否则裁剪预设漏项。
5. URL 前缀与 app 边界对齐：新域用独立前缀（namespace = app 名），
   存量路径平移用 `migrate_api_prefixes` 口径。
6. 补测试与守护（app 装配 / 模块裁剪六层拦截）。

**门禁**：

```bash
python manage.py doctor                               # 0 失败
python manage.py load_init_json --check
python manage.py sync_menu_permissions --dry-run
python manage.py xadmin module list                   # 模块清单自检
uv run pytest <相关用例> -q
python scripts/check_tutorial_mirror.py               # 动了 demo / 教程才需要
```

**完成判据**：超管可见菜单；`MODULE_DISABLE` 下路由 / WS / 权限点 / 菜单拦截生效；
全新库安装可复现；`doctor` 全绿。

---

## 六、缺陷修复

**适用**：任何 bug、回归、「没报错但没效果」的静默失效。

**施工步骤**：

1. **先复现**：写失败用例或最小复现命令；不能复现先对齐验收口径，不猜需求。
2. **再分诊**：稳定复现 → 缩到单测 / 单 spec / 单请求，判断是代码、数据、环境还是负载。
   先查 `docs/dev-pitfalls.md`、`docs/guide/troubleshooting.md` 与
   `xadmin-client/e2e/README.md` 的历史教训——多数「像回归」的现场是环境 / 数据 / 种子。
3. **根因修复**：一次只改一个变量；保留失败现场（日志 / 请求 / 堆栈），
   不先重启、清库、重装来掩盖问题；不引入第二套机制。
4. **回归测试**：修复前先写能复现的用例，修完转绿；
   断言与环境 / 语言无关（locale / 时区 / 排序）。
5. **真实环境验证**：后端改动重启容器实测 + `*:fresh` E2E；
   前端改动浏览器实测；数据或种子修复写清复灌步骤。

**完成判据**：复现用例转绿、相关既有测试不回归、证据完整、
影响面与数据修复需求写明（是否需要种子复灌 / 存量数据修补）。

---

## 七、重构 / 拆分 / 性能优化

**适用**：拆文件拆函数、收敛重复实现、性能优化、UI 一致性重构。

**必读**：`docs/architecture/framework-cookbook.md`（覆写红线）、
`docs/architecture/component-handbook.md`、`xadmin-client/docs/perf-firstscreen.md`
（客户端仓库，首屏画像与预算）、`docs/metrics.md`（基线口径）。

**施工步骤**：

1. **行为不变先立证**：特征测试先行，公开导出面不变；
   先记录改动前行为（响应形状 / 渲染快照 / 基准数据），再动代码。
2. **行数门禁是拆分信号**：单文件 ≤500 行、单函数 ≤100 有效代码行、hook ≥120 行被拦——
   超限就按域拆分，**不登记基线**。
3. **不混提交**：重构与功能 / 修复分开；不顺手改无关文件。
4. **性能优化先测量**：后端用 `scripts/sql_sampling.py`（SQL 计数）/ k6 基线 /
   `EXPLAIN`；前端用 `xadmin-client/e2e/perf-baseline.json` 与 `e2e-run.mjs perf`。
   **禁止预防性优化**（预防性 GIN 索引 / 分区 / 缓存都是触发制项，条件未到不做）。
5. **N+1 防线**：列表查询必须 `select_related` / `prefetch_related`；
   缓存键登记 + 失效矩阵（`docs/architecture/cache.md`）。
6. **UI 一致性重构**：走既有壳（RePlusPage / DataTable / Overlay）与语义令牌；
   视觉基线差异先看 diff 图判断布局还是数据，别直接重录基线；
   a11y 相关改动跑 `e2e-run.mjs a11y`。
7. 前端拆分同步：新模块登记 `entry-closure`（首屏闭包），
   包体 / 首屏预算超限需在 PR 说明后 `--update`。

**门禁**：

```bash
# 后端
uv run pytest -n auto
uv run ruff format --check . && uv run ruff check . && uv run mypy
python scripts/check_file_length.py && python scripts/check_function_length.py
python scripts/check_broad_exceptions.py
# 前端
pnpm test:run && pnpm typecheck && pnpm lint
pnpm check:function-length && pnpm check:hook-length && pnpm check:module-cycles
pnpm check:bundle-size && pnpm check:entry-closure
node scripts/check-file-length.mjs
# E2E
node scripts/e2e-run.mjs run <相关 spec> --project=chromium
node scripts/e2e-run.mjs smoke
```

**完成判据**：行为对比证据（响应形状 / 测试全绿 / 渲染一致）、
门禁全绿、无新增基线登记、性能改动有测量前后对比数据。

---

## 八、依赖升级 / 版本窗口

**适用**：Python / Node / 前端依赖升级、运行时版本、基础镜像。

**必读**：`docs/plans/触发制任务清单-长期.md` §四（D1~D5 时间窗与阻断物）、
`docs/ci-gates.md`、`docs/ops/release-checklist.md`。

**施工步骤**：

1. **时间窗纪律**：D1~D5 等触发条件，**条件未到不立项、不做预备工作**；
   窗口内独立分支 + 兼容矩阵 + 全量门禁。安全补丁跟进属于例外（每窗口人工核对
   官方发布说明）。
2. **锁文件是唯一入口**：后端 `uv`（`pyproject.toml` + `uv.lock`），
   前端 `pnpm`（lockfile）；不混入无关升级、不手改锁文件。
3. **版本同步面**：Node / TS 升级同步 `.nvmrc` / `Dockerfile-base` / `engines` /
   CI `node-version`；后端升级核对 Django / DRF / Celery 全家桶兼容。
4. **安全审计**：`pip-audit` / `pnpm audit --prod`；无法升级的接受项登记
   `docs/asvs-mapping.md`（附理由与重开条件）。
5. **升级后验证**：后端重启容器 + 全量 pytest + `*:fresh` E2E；
   基础镜像 tag 变更随镜像构建流水线验证（`sync-base-image-mirror`）。

**门禁**：

```bash
uv sync --all-groups && uv lock --check
uv run pytest -n auto
uv run ruff format --check . && uv run ruff check . && uv run mypy
python manage.py makemigrations --check --dry-run
# 前端
pnpm install --frozen-lockfile && pnpm test:run && pnpm typecheck && pnpm lint
# E2E
node scripts/e2e-run.mjs smoke:fresh
```

**完成判据**：全量门禁 + E2E 通过、审计无新增 high、升级说明与回滚路径写明；
版本号变更涉及发版时，按 `docs/ops/release-checklist.md` 的多处同步面执行。

---

## 附：门禁速查

| 面 | 命令 | 备注 |
|---|---|---|
| 后端全量 | `cd xadmin-server && uv run pytest -n auto` | 真 PG / 真 Redis；同一测试栈只跑一轮 |
| 后端静态 | `uv run ruff format --check . && uv run ruff check . && uv run mypy` | mypy 业务 app 全量入列 |
| 迁移漂移 | `python manage.py makemigrations --check --dry-run` | 必须 No changes detected |
| 种子 | `python manage.py load_init_json --check` | 0 error 才算通过 |
| 权限点 | `python manage.py sync_menu_permissions --dry-run` | 缺口 0 条 |
| 前端单测 | `cd xadmin-client && pnpm test:run` | vitest |
| 前端类型 / lint | `pnpm typecheck && pnpm lint` | lint 含 prettier / stylelint |
| 前端门禁 | `pnpm check:<name>` | 全量清单见 `docs/ci-gates.md` |
| E2E | `node scripts/e2e-run.mjs <mode>` | 改了后端必须 `*:fresh` |
| 跨仓一致性 | `python3 xadmin-server/scripts/workspace_health.py --tier fast` | 版本 / 契约 / 种子 / 词条 / CSP |

**文档类改动的附加门禁**：新增文档必须在 `docs/README.md` 登记索引；
单篇 ≤40KB；引用的代码路径必须可达；然后跑
`python scripts/check_doc_size.py && python scripts/check_doc_index.py && python scripts/check_doc_paths.py`。
