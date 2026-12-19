---
name: xadmin-frontend-dev
description: xadmin 前端开发通用工作流，适用于 xadmin-client 的列表页/元数据协议、表单与弹层、组件、按钮权限、i18n、契约同步、样式令牌、缺陷修复与 E2E；Use when 新增或修改前端页面、组件、词条、契约消费并需按门禁与验证分级交付时加载；不适用于纯后端实现、插件/runtime 扩展、发版、部署或通用排障。
---

# xadmin 前端开发

> 可执行的工作流约束：规定动手顺序、任务路由、红线、验证分级与停止条件；不替代权威文档与源码。
> 事实冲突时以源码与更高优先级规则为准：用户当前指令 > `xadmin-client/AGENTS.md` / `xadmin-server/AGENTS.md` > 根 `AGENTS.md`。本 skill 不堆全量命令，完整门禁索引见 `xadmin-server/docs/ci-gates.md`。

## 一、适用与不适用边界

**适用（加载本 skill）**：修改 `xadmin-client/` 下的页面（`src/views/**`）、组件（`src/components/**`）、组合式函数与工具（`src/hooks/**`、`src/utils/**`）、API 调用层（`src/api/**`）、词条（`locales/**`）、样式与令牌（`src/style/**`）、插件装配（`src/plugins/**`）、E2E（`e2e/**`）以及项目参数（`public/platform-config.json`）。

**不适用（切换边界）**：
- 后端模型 / 序列化器 / ViewSet / 迁移 / 种子 / 权限解析 / 缓存键 → 切换到 `xadmin-backend-dev`；跨仓任务编排先加载 `xadmin-dev`。
- 二开插件 / runtime 扩展的前端贡献（`src/extensions/`、`xadmin.extension.json`） → 切换到 `xadmin-plugin-dev`。
- 发版、版本号同步面、tag 与发布说明 → 切换到 `xadmin-release`；安装 / 升级 / 部署与环境容器问题 → 切换到 `xadmin-deploy`。
- 分诊后仍无法定位、反复失败或涉及多组件链路排障 → 切换到 `xadmin-troubleshoot`。
- 代码评审 / 审查启动 → 切换到 `xadmin-code-review-startup`。
- 纯 UI 视觉定稿或产品需求取舍：先向用户确认验收口径，不自行发明交互。

## 二、开工规则链（按序，缺一不动手）

1. **读规则**：工作区根 `AGENTS.md`（E2E 铁律、安全禁区、验证口径）→ `xadmin-client/AGENTS.md` → `xadmin-client/CONTRIBUTING.md`（上游不可覆盖清单、移植规范）→ `xadmin-server/docs/ai-dev-playbook.md` 对应任务章节；按需读 `xadmin-server/docs/architecture/component-handbook.md`、`metadata-protocol.md`、`permission.md` 与 `xadmin-client/docs/README.md`。
2. **看状态**：`git -C xadmin-client status --short`（触及后端再看 `git -C xadmin-server status --short`）。工作区可能有他人未提交改动：不回滚、不 stash、不覆盖、不顺手格式化无关文件；发现无关脏改动先隔离并报告。
3. **先查现成实现**（没查就新建 = 返工）：
   - 扩展处方：`xadmin-server/docs/guide/recipes.md`（按任务索引的流程处方）；
   - 组件与扩展点：`xadmin-server/docs/architecture/component-handbook.md`（含「表单选型判定」「依赖关系与扩展点速查」）、`xadmin-server/docs/architecture/framework-cookbook.md`、`xadmin-client/src/components/README.md`；
   - 同域页面 / 组件 / hook：镜像目标页的 `xadmin-client/src/views/<域>/.../index.vue` + `utils/hook.tsx` + `components/*Form.vue`，以及 `xadmin-client/src/components/RePlusPage/src/utils/` 的渲染器注册表；
   - 元数据消费方式：`xadmin-client/docs/metadata-driven-crud.md`、`xadmin-server/docs/architecture/metadata-protocol.md`。
4. **写改动面清单**：动手前列出要改的文件（页面 / hook / 表单 / API / 词条 / 种子 / 契约 / 测试）与跨仓影响；清单之外不碰。新增抽象必须有第二个使用方或写明不可替代的理由。
5. **定验证计划**：按「验证分级」先写清要跑的单测、`check:*`、浏览器路径、是否需要 `*:fresh` E2E 与后端重启；写不出验证计划说明需求还没想清楚。

## 三、任务路由

| 任务 | 先读 | 落点与关键动作 |
|---|---|---|
| 列表页 / 管理页 | `metadata-protocol.md`、`recipes.md`、同域页面 | 后端 ViewSet 混入 `SearchFieldsAction` + `SearchColumnsAction` 并声明 `table_fields`；前端 `src/views/<域>/<页面>/index.vue` 壳 + `utils/hook.tsx`（`listColumnsFormat` / `searchColumnsFormat` / `operationButtonsProps`），由 RePlusPage 消费元数据；只读或无批量操作页 `:selection="false"`；同步菜单种子与按钮权限点 |
| 表单 / 弹层 | `component-handbook.md`「表单选型判定」、`xadmin-client/AGENTS.md` | 先选型：标准模型 CRUD 走元数据表单 `addOrEditOptions`；混合形态用 `addOrEditOptions.props.columns` 扩展字段 + `beforeSubmit` / `apiReq`；仅无模型元数据 / schema 不同源 / 元数据表达不了才手写 `XxxForm.vue` + `getPayload()` 并登记豁免；弹层 `addDialog` / `addDrawer`，常驻面板 `OverlayDialog` / `OverlayDrawer` |
| 组件 / 渲染器 | `component-handbook.md`「依赖关系与扩展点速查」、`framework-cookbook.md`、`xadmin-client/src/components/README.md` | 先查既有组件与 `registry.ts` 四通道；新用 Element Plus 组件同时登记组件与样式入口 `src/plugins/elementPlus.ts`；新增 `input_type` 按 `metadata-protocol.md` 的通道登记清单补齐列表 / 详情 / 表单 / 搜索四通道与配对守护 |
| 权限 / 按钮 | `permission.md`、`xadmin-server/docs/guide/menu-maintenance.md` | 权限点是数据：按钮用 `动作:组件名`；默认按钮由框架按组件名推导，跨资源 / 自定义按钮用 `hasAuth("动作:组件名")`；新增 action 同步所属应用 `xadmin-server/<app>/seeds/menu.json` + `menumeta.json`（平台级才落 `xadmin-server/loadjson/`），回写后 `--dry-run` 缺口 0，并与 `check:menu-permissions` / `check:menu-components` 对账 |
| i18n 词条 | `xadmin-client/AGENTS.md`、`recipes.md` 的 i18n 处方 | 同步改 `xadmin-client/locales/zh-CN.yaml` 与 `en.yaml`，zh/en 键集合、值类型、插值占位符对称；YAML 重复路径键会让语言包解析失败导致页面整页白屏；静态引用键两侧必须存在 |
| 契约消费 | `xadmin-server/docs/schema/`、`metadata-protocol.md` | 先改后端 schema 真源 → 后端实现 → `cd xadmin-client && pnpm sync:contract`（镜像 `contract/schema` 并重生成类型）；不手改镜像与生成类型；跑 `check:contract`、`check:contract-usage`、`check:openapi-types`、`check:api-routes` |
| 样式 / 布局 | `xadmin-client/src/style/tokens/`、`xadmin-client/src/style/tailwind.css`、`xadmin-client/docs/layout-modes.md` | 只走语义令牌与 Tailwind 原子类；不写死颜色 / 字号 / 间距 / 字重 / 行高 / 阴影 / 层级；定尺寸优先布局令牌或数值类；暗色走 `html.dark` 令牌；视口高度走 `--layout-chrome-h` / `useFullHeightPanel` / flex 流式分配 |
| 缺陷修复 | `xadmin-server/docs/dev-pitfalls.md`、`xadmin-client/e2e/README.md`（历史教训速查与陷阱表） | 先复现（失败用例或最小命令）→ 缩到单测 / spec / 请求 → 判定代码、数据、环境还是负载 → 一次只改一个变量；保留失败现场，不靠重启 / 清库 / 删测试掩盖问题；环境问题最多重试一次，仍失败则停止询问 |
| E2E | `xadmin-client/e2e/README.md`、`xadmin-client/e2e/helpers.ts` | 写用例前先读陷阱表；用 `helpers.openList` 先过滤再断言，不依赖目标行在首页；唯一名 + 自清理保证双浏览器共享库幂等；web-first 断言代替固定延时；隔离清单与视觉基线不随手扩 / 重录 |
| 项目参数 / 偏好 | `xadmin-client/AGENTS.md` 的偏好新增流程 | 只改 `xadmin-client/src/store/modules/siteConfigFields.ts` 注册表 + `types/global.d.ts` 两处类型 + `public/platform-config.json` 与后端 `WEB_SITE_CONFIG` 同值；跑 `pnpm check:platform-config` 与偏好相关单测；平台层 `loadjson/` 不再承载站点配置 |

## 四、核心红线（违反即返工）

### 4.1 页面、表单与交互

- **列表页走元数据协议**：RePlusPage + 后端元数据，页面只写列 / 搜索 / 按钮格式化；**不手写 `el-table` + 权限判断**，不手写重复 CRUD 模板。只读 / 弹窗内表格用 `DataTable`（直接写 `<el-table>` 会被 `pnpm check:tables` 拦下，存量基线只减不增）。
- **无批量操作的页面显式 `:selection="false"`**，避免出现「能勾选但无动作」的死交互。
- **弹层统一 `addDialog` / `addDrawer`**；随组件生命周期存续的常驻面板用 `OverlayDialog` / `OverlayDrawer`；直接写 `<el-dialog>` / `<el-drawer>` 会被 `pnpm check:overlays` 拦下（只读展示型确需内联的须登记理由）。
- **表单先选型再写**：元数据能表达的字段一律由后端元数据驱动（`addOrEditOptions`，字段、必填、只读、校验规则来自元数据，不关闭 `auth.create/update/partialUpdate`）。只有无模型元数据、schema 不同源或元数据表达不了的混合形态才手写 `XxxForm.vue`：暴露 `getPayload()`，校验失败返回 `null` 以保持弹层，并登记 `xadmin-client/scripts/handwritten-forms-exempt.json`（`pnpm check:forms` 会拦）；禁止用前端 `if` 散写本可由元数据表达的联动隐藏。
- **刷新顺序**：先 `done()` 关闭弹层，再 `await load*()` 刷新列表 / 详情，避免关闭动画期间的数据竞态。
- **API 调用约定**：统一走 `BaseApi` 家族；手写调用点 `.catch(normalizeError)`（`@/utils/apiError`），不手写 `String(error)` 或同构错误映射。RePlusPage / `defineListPage` 的请求与错误反馈由框架内部消化，页面零 `try/catch`。
- **HTTP 200 + 业务码失败必须页面显式处理**：`res.code !== SUCCESS_CODE` 的分支要 `ElMessage.error`（http 拦截器只管 4xx/5xx），业务失败文案依赖 `detail`。
- **SFC 单根**，模板注释写在根元素内部（`<template>` 后不要直接跟 `<!-- -->`）。根级注释会让组件在开发态成为多根，与布局的 Transition 组合后离开页面内容区永久空白且切页不恢复，由 `pnpm check:template-root` 拦截。

### 4.2 权限与种子

- **权限点即数据**：未入库的权限点 = 非超管恒 403。新增 action / 视图要同步所属应用 `xadmin-server/<app>/seeds/menu.json` + `menumeta.json`；`sync_menu_permissions --update-seed` 按归属回写，再 `--dry-run` 确认「缺口 0 条」；`load_init_json --check` 要求 0 error。
- **同一 `(path, method)` 只登记一个权限码**：运行时权限解析以 path 为键，多码会互相覆盖并导致字段 / 菜单上下文绑错；共享端点用 `@shared_permissions` 在视图声明处登记，由 `tests/unit/common/test_core_permission.py` 守护，不得直接改权限解析。
- **按钮权限从 `auth` 快照来**：默认按钮由框架按 `动作:组件名` 判定；跨资源 / 自定义按钮用 `hasAuth("动作:组件名")` 显式判定，`getDefaultAuths` 只按组件名拼通用动作清单。
- **对账门禁**：`pnpm check:menu-components` 确认种子里的组件片段按 `src/router/utils/resolve-component.ts` 候选链落到真实页面（防静默断路由）；`pnpm check:menu-permissions` 做前端消费点与种子权限点双向对账（需同工作区 `xadmin-server` 或 `XADMIN_SERVER_DIR`，单仓检出跳过）。页面文件移动 / 改名必须同步菜单种子组件路径。
- **字段权限由服务端裁剪元数据**：列 / 表单字段「消失」先查序列化器字段权限与 `table_fields`，不在前端硬编码补列。

### 4.3 契约同步

- 契约唯一真源是 `xadmin-server/docs/schema/`；顺序固定为 **真源 schema → 后端实现 → `cd xadmin-client && pnpm sync:contract`**。不要手改 `xadmin-client/contract/` 镜像或生成类型，不要绕过后端先改前端类型。
- 契约四件套都要过：`pnpm check:contract`（镜像与真源一致）、`check:contract-usage`（类型用点）、`check:openapi-types`（防生成类型过期）、`check:api-routes`（防手写 URL 漂移）。
- 新增错误码先在后端 `docs/exception-handling.md` 登记；接口失败用 `code != 1000` + `detail`，前端页面显式处理 200 业务失败。

### 4.4 i18n

- **zh/en 必须对称**：`xadmin-client/locales/zh-CN.yaml` 与 `en.yaml` 键集合、值类型、插值占位符完全一致；静态引用的每个 key 必须两侧都存在（缺键不报错，页面会直接显示原始 key）。守护：`pnpm check:i18n`（同时扫描 `src/extensions/*/locales`、`src/modules/*/locales` 的成对性）。
- **YAML 重复路径键会让整页白屏**：同一父路径下重复键会导致词条解析 / 装载失败，页面无法渲染；同文件内不要重复定义、复制词条块后务必去重。
- 值里的裸 `@` 是 linked message 语法、`|` 是复数分隔符，必须写成字面量插值 `{'@'}` / `{'|'}`；禁止全角 `｛｝`；词条值不得含 HTML 标签形态（`<tag>` / `</tag>`），否则编译期报错。
- 动态键：模板字面量的静态前缀必须能命中至少一条词条，否则登记 `xadmin-client/scripts/i18n-dynamic-allowlist.json` 并写明理由，不扩大放行面。

### 4.5 样式、令牌与结构门禁

- **颜色 / 字号 / 间距 / 尺寸只走语义令牌**：令牌定义在 `xadmin-client/src/style/tokens/`，经 `xadmin-client/src/style/tailwind.css` 的 `@theme` 桥接；禁止写死颜色与字号字面量，禁止 Tailwind 调色板类（如 `text-gray-500`、`bg-white`），禁止刻度外 px 与裸字重、行高、阴影、z-index。守护：`pnpm check:color-literals`、`check:font-size-literals`、`check:spacing-literals`、`check:size-literals`。
- **定尺寸只减不增**：width/height 等优先复用布局令牌或数值类；私有固定尺寸登记并注释语义（`pnpm check:size-literals` 基线只减不增）。**视口高度**不用 `calc(100vh - 字面量px)` 魔数，走 `--layout-chrome-h` / `useFullHeightPanel` / 列内 flex 流式分配；vh 高度声明必须带 dvh 伴随（`pnpm check:viewport-heights`）。
- **暗色模式**走 `html.dark` 令牌分支，不用 `!important` 堆叠。图表统一走 `useECharts` 封装。
- **Element Plus 新组件登记**：组件与 `element-plus/es/components/xxx/style/css` 样式入口同时登记到 `xadmin-client/src/plugins/elementPlus.ts`。
- **行数门禁**：单文件 ≤500 行（`node scripts/check-file-length.mjs`，扫描 `src/` 的 `.ts/.tsx/.vue/.js`）；单函数 ≤100 有效代码行（剔除空行与纯注释行，`pnpm check:function-length`）；hook 形态文件（`use*.ts(x)`、`hook.tsx` 等）达到 120 行即被 `pnpm check:hook-length` 拦截（新文件直接失败，存量基线只减不增）。超限一律按域拆分，**不登记基线**来绕过。
- **其他结构门禁**：`pnpm check:module-cycles` 拦模块依赖环；`pnpm check:as-unknown` 拦新增 `as unknown as` 双重断言；`pnpm check:ledger-ids` 拦源码 / 测试 / 基线里写台账编号（需要交代来龙去脉时写自足的语义说明）；eslint 的 `no-explicit-any` 为 error。新增交互链路注意 `pnpm check:request-races`（远程搜索 / 防抖 + API 缺请求序号守卫）与 `check:candidate-lists`（候选列表缺 combobox/listbox/option 语义）。

## 五、验证分级与证据

| 级别 | 触发面 | 必跑验证 | 证据要求 |
|---|---|---|---|
| 轻量 | 单文件内联逻辑、样式微调、文案修正 | 启动 `pnpm dev` 在真实浏览器走目标路径并截图；加与改动直接相关的 eslint / 单点 `check:*` 或定向单测。不做全量链 | 截图路径 + 相关命令关键输出 |
| 常规 | 页面、组件、hook、表单行为、词条、样式体系 | `cd xadmin-client && pnpm test:run <相关 spec>`；`pnpm typecheck`；`pnpm lint`；与改动相关的 `pnpm check:<name>`；真实浏览器覆盖正常路径与边界（校验失败、取消、关闭后状态；按影响面覆盖暗色与窄屏） | 单测用例数 + 退出码、typecheck/lint 结果、check 名称与结果、截图 / 操作路径 |
| 跨层 / 高风险 | 接口、元数据、权限、契约、种子、后端改动 | 常规全项 + 契约四件套 + `check:menu-components` / `check:menu-permissions`（触及权限或菜单时）+ 后端 `sync_menu_permissions --dry-run`（缺口 0）与 `load_init_json --check` + E2E `*:fresh`；改后端运行时代码后按根规则重启容器；跨仓再跑 `python3 xadmin-server/scripts/workspace_health.py --tier fast` | 每条命令 + 关键输出、E2E 通过摘要、容器重启记录、跨仓健康检查结果 |

**E2E 命令（在 `xadmin-client/` 下执行）**：

```bash
node scripts/e2e-run.mjs run e2e/<spec>.e2e.ts --project=chromium    # 纯前端定向 spec（前提：后端未改）
node scripts/e2e-run.mjs fresh e2e/<spec>.e2e.ts --project=chromium  # 涉及接口/元数据/权限/契约/后端：杀旧进程 + 重置独立 E2E 库
node scripts/e2e-run.mjs smoke:fresh                                 # 冒烟
node scripts/e2e-run.mjs fresh                                       # 全量双浏览器
```

- **定向 spec 一律用 `node scripts/e2e-run.mjs ...` 透传**，不要用 `pnpm test:e2e -- <spec>`（追加参数不生效，实际会跑全量）。
- **改了后端（模型 / 视图 / 迁移 / 配置 / 种子）必须用 `*:fresh`**：否则复用旧后端进程或旧库，结果是假失败 / 假通过。前端改动跑批期间不要改源码（热更新会制造瞬态失败）。
- 写或改 E2E 先读 `xadmin-client/e2e/README.md` 与 `xadmin-client/e2e/helpers.ts`；用例必须幂等（双浏览器共享库，唯一名 + 自清理），只读巡检不造脏数据。视觉基线、a11y 豁免表、隔离清单不得为过门禁而随手扩增；基线差异先看 diff 图判断是布局还是数据。
- 环境类失败（栈未起、端口占用、库脏）走 `xadmin-server/ops/test_env_reset.sh` 或 `*:fresh` 处理，环境问题最多重试一次；不通过删测试、改断言、清库或重启来制造假绿。失败先按 `xadmin-client/e2e/README.md` 与 `xadmin-server/docs/dev-pitfalls.md` 分诊，缩到单测 / 单 spec / 单请求再定性。

**证据口径**：最终答复必须给「命令 + 关键输出（用例数、退出码、门禁名与结果、截图路径）」；未运行、失败、跳过、依赖环境的部分明确写出，不粉饰、不声称运行过未执行的命令。不得把「单测通过」当作 UI 验证或跨层验证完成的证据。

## 六、停止并询问用户的条件

出现以下任一情况立即停止改动并向用户确认，不猜测、不擅自扩大范围：
- 需求或验收口径有歧义（交互形态、字段归属、权限范围、兼容要求不定）。
- 需要改契约真源结构、权限模型、权限解析，或新增共享端点 / 新权限码归属。
- 需要新增依赖、升级运行时 / 构建配置、引入第二套机制，或关闭 `auth.create/update/partialUpdate` 等偏离框架默认的能力。
- 任务只授权前端但实际必须改后端模型 / 视图 / 迁移 / 种子；或改动面超出已列清单。
- 需要登记 / 扩大豁免基线、放宽断言、跳过门禁，或涉及删除文件与数据重置。
- 一轮分诊后仍无法定位根因，或 E2E / 门禁连环失败且有环境或数据不确定性。
- 用户要求提交、发版、部署或改版本号（本 skill 不默认执行提交；只有用户明确要求才 `git commit`）。

## 七、收尾：diff 审查与完成判据

- **范围核对**：`git -C xadmin-client status --short` 与 `git -C xadmin-client diff --stat`（触及后端再看 `xadmin-server`）；改动仅含改动面清单内文件，无无关格式化、无顺手重构、无未跟踪临时文件。
- **同步核对**：契约 / 权限点 / 菜单种子 / i18n / 豁免登记 / 测试按任务类型已同步；新增行为有守护用例，缺陷修复先有复现用例并已转绿；新增表单 / 弹层 / 表格符合选型，没有用新增基线掩盖超限。
- **门禁核对**：按验证分级跑完对应命令；涉及后端已重启容器并按 `*:fresh` 验证；涉及接口 / 元数据 / 权限已跑相关 E2E 或说明为何不需要；未遗留 dev server、watcher、后台任务。
- **报告核对**：已给命令与关键输出、失败或跳过项；未擅自 `git add/commit/stash`；工作区中原有的他人改动未被覆盖。
- 以上全部满足才可宣告完成；未验证部分如实标注为「未验证」并说明原因。

## 八、跨 skill 路由

| 场景 | 加载 / 切换到 | 说明 |
|---|---|---|
| 不确定任务属于哪条线、需要工作区级总流程与跨仓编排 | 加载 `xadmin-dev` | 总入口与跨仓任务路由 |
| 需要改后端模型、序列化器、ViewSet、元数据能力、种子同步、迁移、缓存键 | 切换到 `xadmin-backend-dev` | 前端消费侧红线仍参考本 skill 的契约与权限章节 |
| 二开插件前端（`src/extensions/`）或 runtime 前端扩展（`xadmin.extension.json`） | 加载 `xadmin-plugin-dev` | 插件通道与 `@xadmin-io/sdk` 公共面以它为准；页面通用红线仍参考本 skill |
| 发版、版本号同步面、tag、发布说明 | 切换到 `xadmin-release` | 版本号多处一致与发布门禁 |
| 安装、升级、部署、容器与环境问题 | 切换到 `xadmin-deploy` | 栈启动、镜像、离线安装升级 |
| 反复失败、环境不确定、跨组件链路排障 | 切换到 `xadmin-troubleshoot` | 先保留现场与证据再切换 |
| 代码评审、变更审查与启动检查 | 切换到 `xadmin-code-review-startup` | 按评审清单执行 |

## 九、权威索引与分组关键命令

- 规则与验证口径：`AGENTS.md`（根）、`xadmin-client/AGENTS.md`、`xadmin-client/CONTRIBUTING.md`、`xadmin-server/AGENTS.md`。
- 任务施工图与门禁总索引：`xadmin-server/docs/ai-dev-playbook.md`、`xadmin-server/docs/ci-gates.md`。
- 前端权威文档：`xadmin-client/docs/README.md`、`metadata-driven-crud.md`、`layout-modes.md`、`perf-firstscreen.md`、`e2e/README.md`、`src/components/README.md`。
- 跨仓协议文档：`xadmin-server/docs/architecture/metadata-protocol.md`、`permission.md`、`component-handbook.md`、`framework-cookbook.md`、`xadmin-server/docs/guide/recipes.md`、`menu-maintenance.md`、`xadmin-server/docs/dev-pitfalls.md`、`exception-handling.md`。
- 门禁名统一以 `xadmin-client/package.json` 的 `scripts` 为准，脚本实现在 `xadmin-client/scripts/check-*.mjs`。分组关键命令（在 `xadmin-client/` 下执行）：
  - 基础：`pnpm test:run`、`pnpm typecheck`、`pnpm lint`、`pnpm dev`（:8848，代理 `/api` `/media` `/api-docs` `/ws` → :8896）、`pnpm build`。
  - 页面 / 组件：`pnpm check:tables`、`check:overlays`、`check:forms`、`check:template-root`、`check:docs-components`、`check:platform-config`。
  - 契约 / 权限 / 词条：`pnpm check:contract`、`check:contract-usage`、`check:openapi-types`、`check:api-routes`、`check:menu-components`、`check:menu-permissions`、`check:i18n`、`check:ledger-ids`。
  - 样式 / 结构：`pnpm check:color-literals`、`check:font-size-literals`、`check:spacing-literals`、`check:size-literals`、`check:viewport-heights`、`check:function-length`、`check:hook-length`、`node scripts/check-file-length.mjs`、`check:module-cycles`、`check:as-unknown`、`check:bundle-size`、`check:entry-closure`。
  - 交互 / 模块：`pnpm check:success-code`、`check:request-races`、`check:candidate-lists`、`check:e2e-waits`、`check:module-manifest`、`check:extension-boundary`、`check:quarantine`、`check:version`（需同工作区 `xadmin-server` 或 `XADMIN_SERVER_DIR`）。
  - 同步命令：`pnpm sync:contract`（先改 `xadmin-server/docs/schema/`）、`pnpm sync:module-manifest`（模块清单与官方清单对齐时）。
- 后端联动（在 `xadmin-server/` 执行）：`uv run python manage.py sync_menu_permissions --update-seed` → `--dry-run`（缺口 0 条）；`uv run python manage.py load_init_json --check`（0 error）；改种子后 `load_init_json` 复灌；改运行时代码后 `docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy`（改 celery 任务 / 配置追加 `xadmin-celery-beat`）。
