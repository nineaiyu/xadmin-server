# 框架能力速查（二开 CookBook）

> 面向二次开发者：一页看全"框架给了什么、在哪里覆写、前端怎么对上"。
> 分工：组件的"是什么 / 怎么配 / 往哪扩"见 [component-handbook.md](component-handbook.md)；
> 按任务找步骤见 [../guide/recipes.md](../guide/recipes.md)、方案对比见 [方案选型与对比.md](方案选型与对比.md)——
> 本文聚焦**选型与覆写红线**。
> "为什么这样设计"见同目录各机制篇章；"第一次建业务模块"见
> [../guide/first-module-30min.md](../guide/first-module-30min.md)（生成器主线）与 xadmin-docs
> `example/new-app-*.md` 五篇教程（手写理解版）。本文所有代码引用均可在仓库内找到真实出处；
> **`demo` app 是官方示例**（`demo/views.py` + `demo/serializers/` + `demo/services.py` + `demo/tasks.py`，
> 含上架审批 / 敏感操作二次确认 / 回收站与变更历史 / 定时任务接入，与框架同步演进）。

## 〇、三层职责与依赖方向

> 改代码前先定位自己在哪一层：**业务 → 工程 → 内核，禁止反向依赖**。
> 详细边界规则见 [packages/xadmin-common/common/README.md](../../packages/xadmin-common/common/README.md)。

```
┌─────────────────────────────────────────────────────────────────────┐
│ 业务层（business）  system / settings / message / notifications /    │
│                     mfa / captcha / demo / 使用方的自有 app          │
│                     models · serializers · views · services · tasks  │
├─────────────────────────────────────────────────────────────────────┤
│ 工程层（project）   server/：urls · asgi · celery · middleware ·      │
│                     settings/ 拼装 · conf/（config.yml 装载）        │
│                     —— 只做装配与编排，不含业务语义                   │
├─────────────────────────────────────────────────────────────────────┤
│ 内核层（kernel）    common/：core/（权限/元数据/DRF 基类/响应/缓存/   │
│                     模块裁剪）· drf/ · fields/ · base/ · cache/ 等    │
│                     —— 不知道任何业务 app 的存在                      │
└─────────────────────────────────────────────────────────────────────┘
依赖方向：业务 → 工程 → 内核（`check_cross_app_imports.py` 门禁强制）；
反向引用（内核 import 业务、业务 import 业务）即坏味道。
```

| 判断题 | 答案 |
|--------|------|
| 一个工具类/装饰器想被多个 app 复用 | 放 `packages/xadmin-common/common/`（内核），**不得**反过来 import 业务 app |
| 跨 app 调用另一个 app 的能力 | 走目标 app 的 `services` 契约层，不直接 import 其 models/views |
| 业务专属的字段/渲染逻辑 | 留在业务 app 的 serializer（`input_type` 已是开放扩展点） |
| 工程级装配（新中间件/路由注入） | `server/`；业务可插拔配置走 `config.yml` + `xadmin.json` 的 `modules` |

## 一、一个业务模块的最小组件链

> 骨架可用代码生成器一键产出：`python manage.py generate_crud <app_label>.<ModelName>`
> （序列化器/视图/路由/配置 + 前端页面三件套 + 菜单种子，加 `--with-module` 顺带写入 / 合并
> `{app}/xadmin.json` 的 `modules` 可裁剪声明；见 [ADR-027](../adr/ADR-027-code-generator.md)）。
> 生成的代码是普通仓库代码、按本页范式产出，仍需 **人工复核关联字段 `input_type` 与菜单挂载位置**后再提交；
> 输出尾部的「后续步骤」清单给出权限点灌库 / 授权 / 自检的可复制命令。

```
demo/models.py          模型（继承 common.core.models.DbAuditModel）
demo/serializers/       序列化器（继承 BaseModelSerializer，声明式字段 → 驱动前端渲染）
demo/views.py           视图（继承 BaseModelSet + Mixin；filterset_class 声明搜索）
demo/urls.py            SimpleRouter 注册
demo/config.py          URLPATTERNS（自动注入总路由）+ PERMISSION_WHITE_REURL（白名单）
                        + TASK_ROUTES（celery 队列路由声明，走 packages/xadmin-common/common/celery/routing.py 合并）
app 自带 routing.py     WebSocket 路由（urlpatterns，asgi 按 INSTALLED_APPS 自动收集，无需改工程层；参照 system/routing.py）
config.yml              XADMIN_APPS 注册 app
菜单注册                 权限码/菜单/模型关联（xadmin-docs example/new-app-menu.md）
```

## 二、ViewSet 选型（packages/xadmin-common/common/core/modelset/viewsets.py）

| ViewSet | 组成 | 适用 |
|---|---|---|
| `BaseModelSet` | 全量 CRUD + 批量删 + 元数据 | 绝大多数业务资源（默认选它） |
| `ListDeleteModelSet` | 只读 + 删除 + 批量删 | 日志/记录类 |
| `DetailUpdateModelSet` | 详情 + 更新 | 个人设置类 |
| `OnlyListModelSet` | 只读列表 | 下拉数据源 |
| `NoDetailModelSet` | 更新 + 详情（无列表） | 少见 |

不满足时按 mixin 自行组合（每个 Mixin 独立成模块，见下表）。

## 三、内建 Action ↔ 前端 BaseApi 方法对照

| Mixin（modelset/） | 后端 Action | 前端 `BaseApi` 方法（src/api/base.ts） |
|---|---|---|
| ListAction | `list`（GET；`with_meta=1` 内联元数据） | `list()` |
| CreateAction | `create` | `create()` |
| DetailAction | `retrieve` | `retrieve(pk)` / `detail(pk)` |
| UpdateAction | `update` / `partialUpdate`（审计 diff 挂钩 `_audit_*`） | `update()` / `partialUpdate()` |
| DestroyAction | `destroy` | `destroy(pk)` |
| BatchDestroyAction | `batch_destroy`（软删除模型走 `_needs_rowwise_delete` 行级判断） | `batchDestroy(pks)` |
| SearchFieldsAction / SearchColumnsAction / ChoicesAction | `search-fields` / `search-columns` / `choices` | `fields()` / `columns()` / `choices()` |
| OnlyExportDataAction | `export_data`（同步）/ `export_async`（heavy 队列） | `exportData()` / `exportAsync()` |
| ImportAsyncAction | `import_data` / `import_async` / `import_validate` / `import_headers` / `import_templates` | `importData()` 等 5 个 |
| RecycleBinAction | `recycle` / `recycle_restore` / `recycle_purge`（软删除三通道） | `recycleList()` / `recycleRestore()` / `recyclePurge()` |
| RankAction | `rank`（拖拽排序） | — |
| UploadFileAction | `upload` / `get_upload_size` | `http.upload()` |

自定义 action 直接用 DRF `@action`，返回 `ApiResponse`；**docstring 必写**（菜单与访问日志的显示名取自它，见 demo/views.py 的 `push` 范例）。
需要「与父级 list 权限同口径」或「父级兜底」的子 action，改用 `@shared_list_action` / `@parent_fallback_action`（`packages/xadmin-common/common/core/permission_meta.py`，声明即登记，勿在权限核心类加后缀特例）。

## 四、常用覆写点（BaseViewSet，modelset/base.py）

| 覆写点 | 用途 |
|---|---|
| `get_queryset()` / `filter_queryset()` | 数据权限全局挂载（`BaseDataPermissionFilter`），**不要绕过** |
| `get_serializer_class()` | 框架支持 **action 级序列化器**：类属性 `{action}_serializer_class`（如 `list_serializer_class`） |
| `get_serializer_related_fields()` / `optimize_queryset()` | 按序列化器**声明字段自动推断** select_related/prefetch_related（列表页消 N+1；勿手写） |
| `paginate_queryset()` | 已内建"导出（`?type=csv|xlsx`）绕过分页"；一般无需覆写 |
| `perform_destroy()` | 删除前钩子 |
| `_needs_rowwise_delete()` | 批量删除路径选择：默认按模型判定（软删 / 文件清理走逐行）；**视图层有逐行副作用时覆写返回 True**（范例 `UserOnlineViewSet`：踢线/令牌失效只在 perform_destroy 中） |
| `filterset_class` | 搜索字段（django-filter + `BaseFilterSet`；`PkMultipleFilter` 自定义前端 input_type，见 demo/views.py） |
| `pagination_class` | `DynamicPageNumber(1000)` 控制最大页大小 |
| `ordering_fields` | 排序白名单 |

序列化器侧：`BaseModelSerializer` 已自动生成关联/choice 字段形态（demo/serializers/book.py
有注释说明），自定义输入形态用 `input_wrapper`（下拉/表格选择器/Tab 列等）。

### 覆写红线（新增覆写必读）

1. **批量删除不走 `perform_destroy` 的两个分支**：框架 `batch_destroy` 的非逐行分支直接
   `queryset.delete()`（单条 SQL），只在逐行分支才逐条调 `perform_destroy`。覆写
   `perform_destroy` 承担副作用（踢线、派生数据清理、保护性校验）时，必须让批量路径触达它，
   二选一：
   - **覆写 `batch_destroy` 自担批量语义**（范例 `KnowledgeViewSet`、`UserViewSet`）；
     覆写**必须保留 `@extend_schema` + `@action` 装饰器**——DRF 按方法的 mapping 属性收集
     额外路由，裸覆写会让 `batch-destroy` 路由 405；
   - **覆写 `_needs_rowwise_delete()` 返回 True**（范例 `UserOnlineViewSet`）。
   漏网组合由守护测试 `tests/unit/common/test_modelset_override_guard.py` 拦截（扫描全部
   暴露 batch-destroy 路由的 ViewSet，豁免需登记理由）。
2. **非 ORM 数据源**：`get_queryset` 返回 list（如安全设置 IP 拦截名单，数据源是 Redis 键）
   的视图，框架批量分支的 QuerySet 能力不可用，必须自带 `batch_destroy`（范例
   `SecurityBlockIpViewSet`）。
3. **数据权限不可绕过**：查询集过滤统一走 `filter_queryset` / `get_filter_queryset`，
   手写裸 `filter()` 会同时绕过数据权限与审计口径。
4. **覆写必须附守护测试**：新增/调整上述覆写点（尤其 `perform_destroy` / `batch_destroy` /
   `get_queryset`）时，同步补一条覆盖该语义的测试（单测或 E2E），随 PR 一起提交。

## 五、约定与红线

1. **响应**：统一 `ApiResponse`（`code=1000` 成功）；协议已 JSON Schema 冻结（`docs/schema/`），改动先改 Schema 再补 `tests/unit/common/test_contract_schemas.py`；
2. **审计**：请求级中间件自动落 OperationLog（UpdateAction 做 diff 含 M2M），业务代码**不要手写审计**；
3. **并发防护**：测试库为 sqlite `:memory:`（不支持 `select_for_update`），状态流转用**条件更新 CAS**（范例 `approval/services/approval/`）；
4. **数据权限**：查询集过滤统一走 `get_filter_queryset`，手写裸 filter 会绕过数据权限与审计口径；
5. **权限码**：PERMISSION 菜单 `name` = `动作:组件名`，且必须关联 `model`（见 example/new-app-menu.md）；
6. **新业务能力一律独立 app**，`system` 不再扩容（ADR-015 / T17 评估结论）。

## 六、前端契约（xadmin-client）

### BaseApi（src/api/base.ts）

构造 `new BaseApi("/api/<资源>/")` 即获得上表全部方法；子类只加自定义 action 方法
（范例 `src/api/system/task.ts`）。`formatParams` 自动处理序列化，勿在页面手拼查询串。

### RePlusPage（src/components/RePlusPage/）

- **Props 权威源**：`src/components/RePlusPage/src/utils/types.ts` 的 `RePlusPageProps`
  （api / auth / localeName / selection / immediate / operation / isTree / recycleBin /
  pagination / plusSearchProps / pureTableProps / addOrEditOptions /
  operationButtonsProps / tableBarButtonsProps / listColumnsFormat / detailColumnsFormat /
  searchColumnsFormat / baseColumnsFormat / searchResultFormat / beforeSearchSubmit ...）；
- **emits**：`rowClick`、`searchComplete`（携带 routeParams/searchFields/dataList 响应式引用）；
- **expose**：`dataList` / `searchFields` / `getTableRef` / `getSelectPks` / `getPageColumn` /
  `handleGetData` / `handleAddOrEdit`；
- **用法**：`new BaseApi(...) + <RePlusPage :api :auth locale-name .../>`；
  逻辑写在页面 `utils/hook.tsx`，单文件 ≤400 行（CONTRIBUTING 红线）；
- 页面组件 `name` 必须唯一——它是权限码 `动作:组件名` 的匹配键。

### 新增 input_type（字段类型）检查清单

服务端元数据的 `input_type` 驱动前端「搜索 / 列表 / 详情 / 表单」四条渲染通道，四者
互不兜底（**详情只认 `render` / `valueType`，列表只认 `cellRenderer`**），漏写一侧即出现
空白列 / `[object Object]` 类问题。新增或调整字段类型时逐项核对：

1. **服务端类型判定**：`packages/xadmin-common/common/drf/metadata.py::get_field_type` 必须用 `isinstance` 而非
   类名精确匹配（子类如 `DictChoiceField` 要命中 `labeled_choice`）；改判定即补
   `tests/unit/system/test_data_dict.py` 同款守护测试；
2. **契约同步**（若涉及 Schema）：改 [docs/schema](../schema/README.md) → client 仓库
   `pnpm sync:contract` 一键同步镜像并重新生成 → 提交生成的 `src/api/types/*.d.ts`
   （`pnpm check:contract` 校验镜像一致）；
3. **四通道渲染（xadmin-client）**：`RePlusPage/src/utils/renderers-detail.tsx` 登记；
   对象 / 数组值**同时**提供详情 `render` 与列表 `cellRenderer`（走 valueType 通道的也必须补
   `cellRenderer`），并在 `renderers-pairing.spec.ts` 的分类清单登记（未分类即测试失败）；
   表单通道补 `renderers-form.tsx`（详情有渲染器的类型必须能在表单编辑，否则登记
   `FORM_EXEMPT_TYPES` 并写明理由），搜索通道补 `renderers-search.tsx`（新键须登记
   `SEARCH_REGISTRY_TYPES`）；
4. **取值口径**：LabeledChoice 系列值形状为 `{value,label,color?}`——列表读 `.label`
   （行内 `color` 优先），详情 `prop` 指到 `.value` 并用 `render` 渲染彩色 tag；`ElTag`
   传 `color` 需同时覆盖文字 / 边框（统一入口 `src/utils/dict.ts` 的 `dictTagProps` /
   `statusTagProps`）；
5. **门禁**：`pnpm vitest`（成对守护）+ `pnpm typecheck`（strict 全仓单轨）+ `pnpm check:contract`；
   改后端元数据后重启容器再跑 `pnpm test:e2e:fresh` 覆盖该字段的列表与详情。

> 类型全集（Django 模型字段 → DRF → `input_type` → 四通道归宿）与逐类型校验归属见
> [field-types.md](field-types.md)；全量视图集的词表闭包 + Schema 校验由
> `tests/unit/common/test_metadata_schema.py` 守护。

### 权限

- 页面级：`usePageAuth([...自定义动作])` 生成权限 map；
- 按钮级：`hasAuth("动作:组件名")` 或 `<Auth value="...">`；
- 权限机制（API/数据/字段 + 应用级授权）见 `docs/architecture/{permission,data-permission,field-permission}.md`。

## 七、功能模块与裁剪（二开起点）

功能按 `core / standard / optional` 三级声明在 `packages/xadmin-common/common/core/modules/`，通过 config.yml 裁剪，
不改代码即可得到轻量后台（清单、语义红线与路线图见
[模块化与功能裁剪.md](模块化与功能裁剪.md)）：

```yaml
MODULE_PRESET: standard   # full（默认）/ standard（去掉 11 个可选模块）/ core（仅内核）
MODULE_DISABLE: [analysis, chat]
```

```bash
python manage.py xadmin module list --preset standard --config   # 预演并输出可粘贴的配置片段
```

裁剪生效于六层：请求路由（404）、WS 通道（close 4404）、菜单与权限点（隐藏）、周期任务（不注册）、
新装库的种子导入（不入库）、启动时的相关缓存清理；**关闭模块不删任何业务数据**。

管理页：**系统管理 → 模块管理**（只读清单 + 可复制的配置片段）。
物理移除：`python manage.py module remove <id>`（计划）→ `--apply`（种子清理 + 归档回滚）。

新增业务模块：`generate_crud` 起骨架 → `XADMIN_APPS` 注册 →
`python manage.py generate_module` 写入 / 合并 `{app}/xadmin.json` 的 `modules` 声明（legacy `{app}/modules.py` 仅兼容读取；内置走同名清单）
→ `python manage.py xadmin module list` 验证（详见架构文档 §七/§九）。
