# 菜单维护口径（种子 / 路径 / 映射）

> 本文是菜单种子与前端路由目录关系的维护口径登记处。种子自 2026-10 起按应用分层：
> 平台共享层 `loadjson/`（目录菜单、平台级页面/权限点、角色/配置/字典）+ 各应用
> `<app>/seeds/menu.json`；归属由 `manage.py load_init_json --check` 校验，禁止手工跨层搬行。
> 防止后续"顺手修齐"造成断链。权限点双向对账 CI 门禁落地时，
> 以本文登记的例外清单为白名单依据。

## 1. 基本口径

- 菜单种子（平台层 `loadjson/menu.json` + 各应用 `seeds/menu.json`）是唯一权威：`path` = 前端路由 URL，
  `component` = 页面组件相对路径——宿主页面在 `src/views/` 下，源码插件 / 已迁移官方扩展页面在
  `src/extensions/<ext>/` 下且种子写 `extensions/<ext>/<inner>`。二者**默认相等**（URL=目录），
  不相等属历史显式映射，必须登记于本文第 3 节例外清单，禁止未登记就改。
- 扩展组件 `extensions/<ext>/<inner>` 与 URL 比较时忽略 `extensions/<ext>/` 前缀（归一为 `<inner>`
  后按默认口径比较）；对账门禁 `xadmin-client/scripts/check-menu-permissions.mjs` 同时按原始 key
  与去扩展前缀后的 key 查例外表。
- 种子经 `load_init_json`（loaddata 按 pk 覆盖）落库；线上库菜单行已按既有
  `path` 落库并被角色授权引用，**改种子的 path 不会自动迁移线上数据**，
  旧 URL 上的书签/收藏/历史/外部链接会全部断链。

### 1.1 例外：demo 模块的菜单与权限点是运行期注入

`demo`（示例 app）的菜单与权限点**不由 JSON 种子装载**：由
`python manage.py seed_demo_book`（`demo_seed/management/commands/seed_demo_book.py`）
在运行期幂等灌入（`update_or_create`：目录「示例」+ 页面「图书管理」+
`PERMISSION_PLAN` 的 19 个权限点，含 `batchDestroy` / 回收站 / 导入导出等
`generate_crud` 默认种子之外的 action）。口径上它仍是"种子"，只是载体是命令而非 JSON：

- **对账覆盖**：客户端对账门禁 `xadmin-client/scripts/check-menu-permissions.mjs`
  除解析各层菜单种子（平台层 + 应用层）外，还解析 `seed_demo_book.py` 的 `MENU_NAME` /
  `PERMISSION_PLAN` 作为第二种子源，demo 页面的权限检查（`push:DemoBook` 等）
  不会按"种子无码"误报；
- **与分层种子的关系**：平台层 `loadjson/` 仍是共享菜单的唯一权威，
  demo 注入是该口径唯一的运行期例外；其余业务 app 一律按 §4 新增页面规范
  用 `generate_crud` 生成到本应用 `seeds/`（自动登记 manifest），**不再往
  `loadjson/` 塞新文件**。

### 1.2 模块裁剪与孤儿权限点清理

`python manage.py sync_menu_permissions --prune` 只把「匹配不到任何已装配路由」的权限点
当孤儿；同步/审计加载权限点时会先过运行期同一套模块裁剪过滤（`filter_menu_queryset`），
停用模块的权限点只是隐藏，不会被 `--prune` 物理删除。操作顺序仍建议先 `--dry-run`
核对，再执行 `--prune`；`--strict` 可用于上线前门禁。

## 2. 分析域 URL≠目录 映射（口径结论，2026-10）

**决策：保留映射，不修齐。**

"数据分析"菜单区（父菜单 `fc447510-2820-524c-a802-d7241bd71e5f`）4 个页面中，
2 个 URL=目录、2 个 URL≠目录：

| 菜单 | URL (path) | 组件 (component) | URL=目录 |
|---|---|---|---|
| DataDashboard | `/analysis/dashboard/index` | `extensions/dataset/dashboard/index` | ✗ |
| DataDataset | `/analysis/dataset/index` | `extensions/dataset/dashboard/dataset/index` | ✗ |
| DataReport | `/analysis/report/index` | `extensions/dataset/analysis/report/index` | ✓ |
| DataScreen | `/analysis/screen/index` | `extensions/dataset/analysis/screen/index` | ✓ |

不修齐的理由：

1. 线上库菜单行已按 `/analysis/dataset/index` 落库并被角色绑定；改 URL 需要数据
   迁移配合，否则升级即断链（"统一 URL=目录"不是改一行种子那么简单）。
2. 改组件目录（`src/extensions/dataset/dashboard/dataset/` → `src/extensions/dataset/analysis/dataset/`）
   对用户零收益，却要动 import 面、e2e 与种子三处，回归面大于收益。
3. 仪表盘页 `src/extensions/dataset/dashboard/index.vue` 的"数据集"跳转
   （`goDatasetPage`）依赖该 URL，两处已加护栏注释。

**约束**：任何人想"统一口径"前，必须先在本文更新决策并按第 3 节流程做迁移
方案评审；禁止在无迁移方案的情况下改种子 path 或移动组件目录。

## 3. 例外清单（URL≠目录 显式映射，对账门禁白名单）

| 菜单 name | URL | 组件 | 登记来源 |
|---|---|---|---|
| UserInfo | `/user/info/index` | `account/index` | 历史口径：个人中心 URL 与组件目录独立演化 |
| DataDashboard | `/analysis/dashboard/index` | `extensions/dataset/dashboard/index` | 历史口径（与 DataDataset 同源，见 §2） |
| DataDataset | `/analysis/dataset/index` | `extensions/dataset/dashboard/dataset/index` | menu.json 该行 description 有同文护栏（见 §2） |
| FormDesigner | `/form-collection/designer/index` | `extensions/dataset/form/designer/index` | 历史口径：表单域 URL 前缀 `/form-collection`，组件在 `form/` 下 |
| FormMySubmission | `/form-collection/my/index` | `extensions/dataset/form/my/index` | 历史口径：同 FormDesigner |
| FormData | `/form-collection/data/index` | `extensions/dataset/form/data/index` | 历史口径：同 FormDesigner |
| AiMcpServers | `/integration/ai/mcp` | `extensions/ai/integration/ai/mcp/index` | 历史口径：URL 不带 `/index` 后缀 |
| PluginMarket | `/system/plugin-market/index` | `extensions/plugin_market/index` | 源码插件前端统一落 `xadmin-client/src/extensions/<ext>/`（URL 保持历史路径） |
| SettingLdap | `/settings/ldap` | `extensions/ldap/settings/ldap/index` | 源码插件前端统一落 `xadmin-client/src/extensions/ldap/`，URL 与目录不等（URL 不带 index 后缀；组件实际在 settings 子路径下且带扩展前缀，对账门禁归一化后等价放行） |

## 4. 新增页面规范

- 新页面：URL 与 `src/views/` 目录保持一致；源码插件 / 已迁移官方扩展页面与
  `src/extensions/<ext>/<inner>` 的 `<inner>` 保持一致（扩展前缀比较时透明，参照 DataReport/DataScreen）；
- 需要偏离时：先在本文第 3 节登记例外与理由，再改种子；
- 菜单 description 字段（≤256 字符）可用于在该行种子上留下护栏说明。
- **新增应用 / 首次落菜单时要接通授权声明**：该应用 `seeds/manifest.json` 必须声明
  `"grants": "grants.json"`，并在本层 `grants.json` 给「管理员」角色声明本层页面**与权限点**。
  缺 `grants` 声明时该应用菜单不授予任何种子角色（管理员侧栏整块缺失）；只给页面不给
  权限点则「页面能开、页内操作 403」。两类缺口由
  `tests/unit/system/test_seed_grants.py::TestDeclarationIntegrity::test_admin_role_covers_every_active_page_and_point`
  拦截。

## 5. 对账白名单（预期偏差登记）

权限点双向对账门禁（`xadmin-client/scripts/check-menu-permissions.mjs`）的登记处。
方向 **A** = 种子有权限点、前端无消费证据；方向 **B** = 前端有权限检查、种子无对应码。
登记后该项跳过对账；新增条目必须注明理由。**机器事实源是门禁脚本的
`WHITELIST_A` / `WHITELIST_B` / `URL_EXCEPTIONS` 清单，本表为同步登记的人类可读版，
两处需同步更新。**

| 权限点 | 方向 | 理由 |
|---|---|---|
| `retrieve:Spectacular` | A | 文档外链类：API 文档页由菜单链接直达，前端无 hasAuth 校验位属预期 |
| `retrieve:SpectacularSwaggerView` | A | 文档外链类：同上（Swagger UI） |
| `retrieve:SpectacularRedocView` | A | 文档外链类：同上（Redoc） |
| `retrieve:SystemFlower` | A | 文档外链类：Celery Flower 监控页外链打开 |
| `create:SystemFlower` | A | 文档外链类：同上（该点仅配对方法位存在，无前端交互） |
| `enable:SystemTask` | A | 前端任务启停走批量端点（batch-enable / partialUpdate），单任务 enable 端点无前端交互 |
| `syncRepoStatus:AiKnowledge` | A | 前端只调 sync-repo 触发同步，状态经列表刷新获得，status 查询端点无前端消费 |
| `routes:SystemPlugin` | A | 运行时插件只读路由表（`GET /api/xadmin/plugins/routes`）：供 CLI / 运维诊断使用，前端暂无独立调用位 |
| `update:SystemApprovalFlow` | B | 编辑兼容口径：前端 OR 检查 update/partialUpdate（两页编辑保存均走 partialUpdate，权限授予习惯不同，只认其一会让另一类角色看不到编辑入口），种子只授 partialUpdate |
| `update:SystemApprovalRule` | B | 编辑兼容口径：同 SystemApprovalFlow |

另：`retrieve:SystemGlobalSearch` 与 `list:SystemImportTemplate` 在门禁脚本的
`MUST_CODE_EVIDENCE` 清单中——这两处曾"端点有人调、权限没人查"，后补的前端
hasAuth 校验不得回退删除。

## 6. 权限码语义口径（页签显隐 / 同端点多权限点）

页签类功能无独立路由菜单，其显隐/按钮权限码挂在宿主页面菜单下；同端点挂多个
权限点属于**有意的授权粒度设计**，维护时不得按"疑似重复"清理：

| 权限码 | 口径 |
|---|---|
| `list:SystemImportRecord` | 下载中心「导入记录」页签显隐开关（`views/system/export/index.vue`），挂在 SystemExportRecord 菜单下；权限点标题已注明「控制导入页签显隐」 |
| `retrieve/partialUpdate:SettingWatermark` | 基本设置「水印设置」页签独立权限位，与 `SettingBasic` 两点同 path（`api/settings/basic$`）：读取仍为 OR 语义（任一点授权即可读全部设置字段；设置项非敏感值，读隔离需按角色分片元数据缓存，收益低）；写入时后端按提交字段校验所属权限码——水印前缀字段需 Watermark 码、其余字段需 Basic 码，越权字段返回 400；前端页签按 Watermark 码独立判权。存量自定义角色需显式勾选后水印页签才可见 |
| `cancel/rerun:SystemTaskExecution` | 执行历史页取消/重跑按钮，走聚合端点 `/api/task/unified/{cancel,rerun}`；权限码归执行历史资源名（2026-10 由 `SystemTaskCenter` 改名，任务中心菜单已删除，pk 未变故存量授权自动延续） |
| `SettingChannel` / `SettingAccountSecurity` | 设置页重组：渠道配置从 `SettingMessage` 拆到「通知渠道」，账号策略从 `SettingSecurity` 拆到「账号安全」；权限码不变，仅换父菜单。6.0 种子已含新页面授权，`post_upgrade` 不再为自定义角色自动回填；存量自定义角色需在角色管理手动勾选新页面 |
| `SystemPlugin` | 运行时插件/扩展管理从「代码生成」页（`SystemCodeGen`）拆出独立「插件管理」页（2026-12）：11 个权限点由 `*:SystemCodeGen` 改名 `*:SystemPlugin`，`list/install/remove:ExtensionAdmin` 换父菜单到新页面；权限码改名但 pk 未变，存量权限授权自动延续，旧页面不再能代表插件管理入口；6.0 种子已含新页面授权，`post_upgrade` 不再为自定义角色自动回填，存量自定义角色需在角色管理手动勾选 |
