# 组件手册 · 后端组件（xadmin-server）

> 本文为《组件手册》后端分册（§一）。全景图、工程化设施与扩展点速查见
> [component-handbook.md](component-handbook.md)；前端组件见 [handbook-frontend.md](handbook-frontend.md)。

## 一、后端组件（xadmin-server）

### 1.1 模型基类与模型字段

| 组件 | 职责 | 使用方式（继承/引用即用） |
|---|---|---|
| `DbUuidModel` | UUID 主键（不可枚举、种子可派生固定 pk） | 所有业务模型默认基类 |
| `DbBaseModel` | `created_time` / `updated_time` / `description` | 经 `DbAuditModel` 自带 |
| `DbAuditModel` | `creator` / `modifier` / `dept_belong`（审计与数据归属） | `class Customer(DbAuditModel)` |
| `SoftDeleteModel` | 软删（`deleted_at` + `objects`/`all_objects`），配套回收站三通道 | **必须放 MRO 首位**：`class Menu(SoftDeleteModel, DbAuditModel, DbUuidModel)` |
| `AutoCleanFileMixin` | 保存/删除时自动清理旧文件 | 模型含 `FileField`/`ImageField` 或关联 `system.UploadFile` 时混入 |
| `AESCharField` / `AESTextField` | 模型字段级加密（`aes:::` 前缀，落库密文） | 少量高敏字段：`from common.fields.char import AESCharField` |
| `signer`（值级加密） | HKDF+AES-GCM（`v3:` 前缀），用于 JSON 值内的敏感键 | `packages/xadmin-common/common/base/crypto.py::signer.encrypt/decrypt`（webhook secret / AI api_key 同款） |
| `upload_directory_path` | 统一上传路径 `{app}/{model}/{creator}/{pk}/{uuid5}.{ext}` | `upload_to=upload_directory_path` |

- 依赖：仅依赖 `django.db`；`DbAuditModel.dept_belong` 关联 `system.DeptInfo`（数据权限的归属字段）。
- 配置项：无需配置；`Meta.ordering` 必须给默认排序（列表分页依赖，缺失有告警）。
- 扩展点：新增通用字段时在 `packages/xadmin-common/common/core/models.py` 加抽象基类（内核），**不要**改 `DbAuditModel` 既有字段语义。
- 权威源：`packages/xadmin-common/common/core/models.py`、`packages/xadmin-common/common/fields/char.py`、`packages/xadmin-common/common/base/crypto.py`。

### 1.2 序列化器与字段形态（`BaseModelSerializer`）

| 能力 | 说明 |
|---|---|
| 字段权限裁剪 | 按请求用户的字段白名单直接移除 `self.fields`（元数据同步消失），无需业务代码处理 |
| `Meta.fields` / `table_fields` | `fields` = 接口字段；`table_fields` = 列表默认列与顺序（`index+1` 即元数据 `table_show`） |
| `id` → `pk` | 自动转换，无需声明 |
| `Meta.tabs` | `TabsColumn("分组名", ["字段", ...])` 表单分栏 |
| action 级序列化器 | ViewSet 类属性 `{action}_serializer_class`（如 `list_serializer_class`） |

常用字段形态（均在 `packages/xadmin-common/common/core/fields.py`）：

| 字段 | 元数据 `input_type` | 用途 |
|---|---|---|
| `LabeledChoiceField` | `labeled_choice`（值 `{value,label,color?}`） | 枚举下拉；`DictChoiceField` 是其字典驱动子类 |
| `LabeledMultipleChoiceField` | `labeled_multiple_choice` | 多选枚举 |
| `DictChoiceField(dict_code=..., fallback_choices=..., merge_fallback=...)` | 同上（走字典） | 枚举文案可运营化（字典页在线维护，不发版） |
| `BasePrimaryKeyRelatedField`（`attrs` + `format`） | `object_related_field` | 外键下拉；`attrs: ["pk"]` 输出 `{pk,label,format 渲染结果}` |
| `ManyRelatedField` | `m2m_related_field` | 多对多 |
| `input_wrapper(serializers.SerializerMethodField)(read_only=True, input_type="boolean")` | 自定义 | 只读展示字段 / 自定义渲染类型的注入口 |
| `PkMultipleFilter(input_type="api-search-user")` | 见 §1.4 | 搜索区的远程选择/多选 |

- 依赖：`packages/xadmin-common/common/core/fields.py`、`packages/xadmin-common/common/drf/metadata.py`（`input_type` 判定，**必须 isinstance**）。
- 配置项：`extra_kwargs`（`input_type` / `attrs` / `format` / `required`）；`Meta.fields_unexport`（导入导出忽略列）。
- 扩展点：自定义 JSON 校验走 `validate()`；新增字段类型 → 先在 `packages/xadmin-common/common/drf/metadata.py::get_field_type` 加 isinstance 分支，再走前端四通道（§4.2）。
- 权威源：`packages/xadmin-common/common/core/serializers.py`、`packages/xadmin-common/common/core/fields.py`；协议见 [metadata-protocol.md](metadata-protocol.md)。

### 1.3 ViewSet 体系（`packages/xadmin-common/common/core/modelset/`）

**预组合基类**（`viewsets.py`）——选型直接继承：

| 基类 | 组成 | 适用 |
|---|---|---|
| `BaseModelSet` | 全量 CRUD + 批量删 + 元数据 | 绝大多数业务资源（默认） |
| `ListDeleteModelSet` | 列表 + 详情 + 删除 + 批量删 | 日志/记录类 |
| `DetailUpdateModelSet` | 详情 + 更新 | 个人设置类 |
| `OnlyListModelSet` | 只读列表 | 下拉数据源 |
| `NoDetailModelSet` | 更新 + 详情（无列表） | 少见 |

**Mixin 清单**（每个可单独混入；与前端 `BaseApi` 方法一一对应见 [framework-cookbook.md](framework-cookbook.md) §三）：

| Mixin | 端点 | 说明 |
|---|---|---|
| `CreateAction` / `DetailAction` / `ListAction` / `UpdateAction` / `DestroyAction` | `create` / `retrieve` / `list` / `update`+`partial_update` / `destroy` | CRUD 五件；`UpdateAction` 挂审计 diff |
| `BatchDestroyAction` | `batch-destroy` | 软删/文件清理类模型自动逐行；覆写红线见 cookbook |
| `RankAction` | `rank` | 拖拽排序（上限 1000 条） |
| `ChoicesAction` / `SearchFieldsAction` / `SearchColumnsAction` | `choices` / `search-fields` / `search-columns` | 元数据三端点（后两者**必须成对**，预组合基类已内建） |
| `OnlyExportDataAction` / `ImportAsyncAction` / `ImportExportDataAction` | `export_data` / `export_async` / `import_*` 等 | 同步导出、异步导入导出（heavy 队列，无 worker 自动降级同步） |
| `RecycleBinAction` | `recycle` / `recycle/restore` / `recycle/purge` | 软删模型三通道 |
| `UploadFileAction` | `upload` / `get_upload_size` | 扩展名白名单 + 魔数校验 |
| `SuggestionsAction` | `suggestions` | 远程联想（`suggestion_fields` 白名单） |
| `CacheDetailResponseMixin` / `CacheListResponseMixin` | — | 响应级缓存（配 `cache_response`） |
| `BaseViewSet` | — | 自动 `select_related/prefetch_related` 推断、`paginate_queryset`、action 级序列化器 |

**典型用法**：

```python
class BookViewSet(BaseModelSet, ImportExportDataAction):
    """书籍"""  # docstring 首行 = 操作日志 module 与菜单显示名，必写

    queryset = Book.objects.all()
    serializer_class = BookSerializer
    ordering_fields = ["created_time"]
    filterset_class = BookFilter
    pagination_class = DynamicPageNumber(1000)  # 缺省最大 100 条
```

**docstring 首行口径**（`check_menu_titles.py` 守护）：

- 首行是**精炼的名词短语**（≤24 字、不带句号），例如 `书籍` / `审批委托` / `文件`；
- 视图类首行还会被 `@action` 的 `{cls}` 模板复用（`获取{cls}的列表`），因此写成纯名词，
  不要写「XX 管理」——否则会拼成「获取文件管理器的列表」；
- 详细说明、协议、边界条件全部下沉到空行之后的段落；
- 权限点自动同步（`sync_menu_permissions`）会把首行写入 `MenuMeta.title`；写长会撑破菜单树
  与批量授权选择器，过度依赖生成器截断还会出现省略号。

- 依赖：`packages/xadmin-common/common/core/modelset/` 各模块 + `packages/xadmin-common/common/core/response/__init__.py`。
- 配置项（类属性）：`queryset` / `serializer_class` / `filterset_class` / `pagination_class` / `ordering_fields` / `select_related_fields` / `prefetch_related_fields` / `{action}_serializer_class`。
- 审计大表（OperationLog / UserLoginLog）使用 `KeysetPageNumber`：顺序翻页传 `cursor`，跳页或自定义 `ordering` 自动回退 page 模式；cursor 响应含 `next_cursor` / `has_more`，可能省略 `total`（沿用上一页）。
- 扩展点：覆写点表与红线见 [framework-cookbook.md](framework-cookbook.md) §四；自定义动作 `@action` + `@extend_schema` + `ApiResponse`。
- 权威源：`packages/xadmin-common/common/core/modelset/viewsets.py`、`packages/xadmin-common/common/core/modelset/base.py`。

### 1.4 过滤与搜索

| 组件 | 职责 | 使用方式 |
|---|---|---|
| `BaseFilterSet` | 预置 `pk` / `created_time` / `updated_time` / `creator` / `dept_belong` 等常用过滤器 | `class BookFilter(BaseFilterSet): ...` |
| `PkMultipleFilter(input_type=...)` | 关联字段搜索（默认多选 pk；`input_type="input"` 变输入框、`"api-search-user"` 变远程选择） | FilterSet 类属性 |
| `BaseDataPermissionFilter` | **数据权限全局挂载点**（默认 filter_backends 已含，勿绕过） | 不改即可；自定义查询走 `get_filter_queryset` |
| 联想（`SuggestionsAction`） | 大表关联字段的远程候选（候选集与写入校验同源） | ViewSet 声明 `suggestion_fields = ("delegate",)`，前端自动升级 `SuggestSelect` |

- 约束：FilterSet 声明的过滤器**必须同时列入 `Meta.fields`**，否则 `search-fields` 不产出。
- 权威源：`packages/xadmin-common/common/core/filter.py`、`packages/xadmin-common/common/core/data_scope/`；设计见 [permission.md](permission.md)。

### 1.5 元数据通道

两个只读端点（由 §1.3 的 Mixin 提供）：

| 端点 | 来源 | 消费方 |
|---|---|---|
| `GET {base}/search-columns` | 序列化器 + `Meta.table_fields` + `Meta.tabs` | 前端列/表单/详情渲染 |
| `GET {base}/search-fields` | `filterset_class` | 前端搜索区 |
| `GET {base}/choices` | `choices_models` 聚合 | 下拉数据源 |

`input_type` 推断链：字段自带 `input_type`（最高）→ `input_type_prefix/suffix` → `packages/xadmin-common/common/drf/metadata.py::get_field_type` 类型判定 → DRF 默认。协议全文（字段语义 / 注册表 / 与字段权限关系 / 失败可见性）见 [metadata-protocol.md](metadata-protocol.md)；性能开关 `?with_meta=1` 把三请求合并为一。

### 1.6 权限组件

| 层 | 组件 | 位置 |
|---|---|---|
| API/菜单权限 | `IsAuthenticated`（白名单 → `get_user_permission` → 菜单 pk 解析） | `packages/xadmin-common/common/core/permission.py` |
| 数据权限 | `get_filter_queryset` + `core/data_scope/`（16 种规则，fail-closed） | `packages/xadmin-common/common/core/filter.py` |
| 字段权限 | `BaseModelSerializer` 自动裁剪 | `packages/xadmin-common/common/core/serializers.py` |
| 应用级授权 | `identity/utils/api_grant.py`（仅 PAT 凭证，只收敛不提权） | 三处挂载 |
| 权限点治理 | `get_view_permissions` / `scan_gaps` / `sync_menu_permissions` / `doctor` | `system/utils/platform/menu.py`、`system/services/permission_sync/` |
| 前端消费 | `hasAuth("动作:组件名")` / `<Auth>` / `usePageAuth` | 见 §2.6 |

- 权限码约定 `{action}:{ViewSetName}`；**新增端点必须登记权限点**（生成器种子或 `sync_menu_permissions`），漏登记 = 非超管 403。
- 深入：[permission.md](permission.md)（体系、配置与排障；原独立教程已清理）。

### 1.7 统一响应与异常

- `ApiResponse(data=..., detail=...)` → `{code, detail, requestId, timestamp, data}`，`code=1000` 成功；前端 `isSuccess(res)` / `listRows(res)` 唯一拆包点。
- 异常：`common_exception_handler` 统一脱敏归一（JWT 40001/40002、ProtectedError 998、未预期 500 通用文案）；错误码登记制见 [exception-handling.md](../exception-handling.md)。
- 扩展点：新错误码先登记文档再使用；业务失败用 `ApiResponse(code=..., detail=...)`，不要自造响应形状。

### 1.8 中间件与请求上下文

请求链（顺序即执行序，`server/settings/base.py::MIDDLEWARE`）：

```
RequestMiddleware（request_id + 当前请求上下文）
→ ModuleGateMiddleware（停用模块 404）
→ …（Cors / Locale / Csrf / Auth / Message / XFrame）
→ RefererCheckMiddleware（可选开关）
→ CSPModeMiddleware
→ ApiLoggingMiddleware（操作日志，异步落库）
```

- 常用上下文：`packages/xadmin-common/common/local.py`（`get_current_request` / `set_current_request`，当前请求与当前用户；DB 表前缀信号见 `packages/xadmin-common/common/core/db/prefix.py`）；异步任务构造请求用 `packages/xadmin-common/common/core/task_request.py::build_task_request`。
  `bind_view_task_context` 负责六个契约（视图请求/action/kwargs/format_kwarg/thread-local/字段权限），
  其中字段权限经 `IsAuthenticated.has_permission` 同源装载——新增任务链必须复用它，
  不要手工拼 `request.fields`。
- 扩展点：新增中间件写类后插入 `MIDDLEWARE`（注意响应阶段自内向外）；需要开关时 `raise MiddlewareNotUsed`。范例 `server/middleware.py`。

### 1.9 Celery 任务

| 组件 | 用途 |
|---|---|
| `@shared_task` | 普通异步任务（`{app}/tasks.py`，autodiscover 自动发现） |
| `@register_as_period_task(crontab=… 或 interval=…, name=…, module=…)` | 周期任务声明（`module=` 归属可裁剪模块：模块停用即不注册） |
| `@after_app_ready_start` / `@after_app_shutdown_clean_periodic` | 启动即注册 / 关停清理 |
| `background_task_view_set_job` + `run_view_by_celery_task` | 把 ViewSet action 丢进 heavy 队列跑（批量导入导出用，**无活跃 worker 自动降级同步**） |
| `CELERY_TASK_ROUTES` | 队列路由（default / heavy 双队列，重活加条目） |

- 权威源：`packages/xadmin-common/common/celery/decorator.py`、`packages/xadmin-common/common/tasks.py`；范例 `system/tasks/`（报表分发、清理任务）。

### 1.10 通知中心（`notifications/`）

| 组件 | 职责 |
|---|---|
| `BACKEND` 枚举 | 渠道清单（email / site_msg / sms / dingtalk / wecom / feishu） |
| `backends/<name>.py` | 渠道客户端：模块级 `backend`（`BackendBase` 子类）即被 `load_backend_clients()` 自动加载——**新增渠道 = 新增一个文件** |
| `register_backend_msg` | 消息类型 ↔ 渠道渲染映射（`notifications/notifications.py`） |
| `@register_message` / `publish` | 消息类型注册与发送入口（站内信/邮件/短信多通道分发） |

- 配置项：渠道开关与凭据在「系统设置 → 通知设置」（值级加密存储）；两层可达性过滤（渠道开关 × 用户订阅）。
- 深入：[notification-channels.md](notification-channels.md)。

### 1.11 配置体系

```
config.yml（config.py）→ 同名环境变量 → 代码默认值   ← server/conf/ 装载
数据库态 SysConfig（管理页可改，热更新）             ← packages/xadmin-common/common/core/config/
个人级 UserConfig（真实个人行优先，缺席继承系统级）
```

| 我要加…… | 放在 |
|---|---|
| 一个部署期配置（重启生效） | `config_example.yml` + `server/conf/defaults.py`（两处同名键） |
| 一个运行期配置（管理页可改） | `packages/xadmin-common/common/core/config/system_conf.py` 注册 property + `settings/seeds/systemconfig.json` 种子（按 app 分层，平台层在 `loadjson/`）+ `settings/`（系统设置 app）管理页表单 |
| 一个个人配置 | `packages/xadmin-common/common/core/config/user_conf.py` + 个人设置页 |

- 取值链细节与配置速查表（键 ↔ 环境变量 ↔ 默认值 ↔ 生效方式）见 [../ops/config-reference.md](../ops/config-reference.md) §9。
- 权威源：`server/conf/`、`packages/xadmin-common/common/core/config/`。

### 1.12 种子与初始化

| 组件 | 职责 |
|---|---|
| `loadjson/*.json` | 平台共享层种子（目录菜单 / 平台级页面与权限点 / 角色 / 站点配置 / 登录策略 / 跨域字典 / 公共字段节点） |
| `<app>/seeds/*.json` | 应用层契约种子（菜单与权限点、字段白名单、字段树、配置、字典、内置流程定义），`manifest.json` 声明 `depends` / `url_prefixes` / `config_keys` / `dict_codes`，按依赖拓扑顺序装载 |
| `<app>/seeds/sample/*.json` | 应用层**示例数据**（数据集/看板/大屏/报表/表单/提交）：默认不装，`init_data` 与 `load_init_json --with-sample` 才装 |
| `manage.py load_init_json` | 幂等装载：发现两层 → 依赖拓扑 → 模块裁剪 → 自然键冲突预检（跳过并告警）→ 导入 → 授权并集 → 时间戳回填 → 缓存失效；`--check` 只校验、`--apps` 单域装载 |
| `manage.py dump_init_json` | 反向导出；`--split-apps [--apps] [--output]` 直接按归属分层（新应用会自动初始化 `seeds/manifest.json`） |
| `manage.py seed_split` | 纯文件重排（写盘前逐行等价校验），把扁平种子收敛到各层 |
| `loaddata <app>/seeds/menu.json <app>/seeds/menumeta.json` | 生成器产出的模块种子（pk 由 uuid5 派生，可重复装载；menumeta 先于 menu） |
| `ops/init_data.py` | 新库初始化：migrate → load_init_json → 建超管（幂等） |
| `seed_demo_*` 命令族 | 演示数据一键装载 / 卸载（`--clean-only` 对称） |

- 纪律：种子禁引特定环境用户；新权限点要么进生成器种子、要么 `sync_menu_permissions --update-seed` 回写（
  该命令已按归属写各层，无需再跑 `seed_split`）；新增应用必须先进 `XADMIN_APPS`，否则 `seeds/` 被静默忽略。

### 1.13 管理命令（自检与脚手架）

| 命令 | 一句话 |
|---|---|
| `manage.py doctor` | 十项自检：配置密钥 / 数据库 / Redis / 语言包 / 权限点缺口 / 内置种子 / 模块裁剪 / AI 声明 / 契约镜像 / 版本一致性，输出问题 + 修复命令，失败非零退出 |
| `manage.py post_upgrade` | 升级后三件套（种子 + 语言包 + 缓存 + 权限缺口扫描），幂等 |
| `manage.py generate_crud <app>.<Model>` | 模型 → 后端四件套 + 前端页面 + 菜单种子（`--dry-run` 预览、`--with-import-export`、`--with-module`、`--parent`） |
| `manage.py generate_module` | 写入 / 合并 `{app}/xadmin.json` 的 `modules` 可裁剪声明（唯一声明源） |
| `manage.py sync_menu_permissions` | 权限点缺口补齐（`--dry-run` 只报告、`--update-seed` 回写种子） |
| `manage.py sync_field_permissions` | 新增字段后一键同步：字段树 + 本次新增字段的角色白名单 + 种子（`--dry-run` / `--update-seed --app <app>`） |
| `manage.py sync_model_field` | 只重建字段权限树（底层能力；日常新增字段用 `sync_field_permissions`） |
| `manage.py xadmin module list` | 模块清单与配置预演（`--config` / `--impact`） |
| `manage.py module remove <id>` | 模块硬裁剪（归档可回滚） |
| `manage.py start/stop/status/restart` | 自研进程管理（启动前自动 migrate / 收集静态 / 编译语言包 / 自检） |

### 1.14 SDK（对外能力的唯一入口）

| SDK | 用途 |
|---|---|
| `integrations/sdk/ai/chat.py` | `chat(messages, **overrides)` / `chat_stream(...)`（OpenAI 兼容，凭据取激活档案） |
| `integrations/sdk/im/` | 钉钉 / 企微 / 飞书消息发送（token 缓存） |
| `integrations/sdk/sms/` | 短信发送 |

业务调用 AI/IM/短信一律走 SDK，不要自己拼 HTTP。

### 1.15 领域逻辑归属（services vs utils）

| 位置 | 放什么 | 判定 |
|------|--------|------|
| `<app>/services/` | 有状态编排、跨模型事务、外部副作用（重试 / 缓存失效 / 审批回写 / 审计） | 一个用例一个入口，ViewSet 只做参数校验与响应 |
| `<app>/utils/` | 纯函数、单模型查询装配、无副作用格式化 | 可被 services 与视图共同复用 |

- 存量差异：`dataset` 的领域逻辑主要落 `utils/`（历史形态），`ai` / `identity` 以
  `services/` 为中心；新增逻辑按上表口径放 `services/`，不要继续扩大 `utils/` 的事务面。
- 反例：在 `utils/` 里写跨模型写库 + 重试 —— 重试/回滚语义会散落在调用方，
  `check_cross_app_imports` 管不到，只能靠 review。
- 新 app 由 `generate_crud` 生成的骨架默认按 services 分层，照生成的目录放业务实现。

### 1.16 平台能力三件套的可演示口径（文件 / 报表 / 验证码）

三块能力各自的「能用、看得见、可回归」口径，出问题先按这里的入口与配置项核对。

**分片上传 / 断点续传 / 秒传**（`file/utils/upload_chunk.py`，端点 `/api/file/file/chunk/*`）

| 环节 | 端点 | 行为 |
|------|------|------|
| init | `POST chunk/init` | `content_hash`（整文件 SHA-256）必填；命中未完成会话 → 返回已收分片（断点续传）；命中**已上传的同内容文件**（同属主 + 同指纹 + 同大小）→ 直接返回 `{instant: true, upload}`（秒传，免传分片） |
| part | `POST chunk/part` | 单分片幂等重传；已作废/非本人会话一律业务码拒绝 |
| complete | `POST chunk/complete` | 两段式事务合并：校验分片行完整性 → CAS 认领 `PENDING→MERGING` → 锁外合并 → 收口；合并期同时计算 md5 与指纹并落库（指纹是秒传命中依据） |
| abort | `POST chunk/abort` | 清理分片并把会话置 `aborted`（合并中的会话拒绝作废） |

- 政策校验（扩展名 / 大小上限 / 配额 / 分片计划）在 init 与秒传共用 `_validate_plan`，
  秒传不会成为绕过配额与扩展名策略的通道；单请求直传不计算指纹（秒传只在分片链路生效）。
- 过期会话（客户端中途放弃 / 合并崩溃残留）由 `auto_clean_upload_sessions` 定时回收。

**在线预览类型矩阵与 Office 前置检查**（`file/utils/preview/`）

| `preview_kind` | 判定 | 响应 |
|---|---|---|
| `image` | MIME `image/*` | 按需生成 JPEG 缓存（`?size=thumb\|preview`）inline |
| `pdf` | MIME/后缀 pdf | inline `application/pdf` |
| `text` | `text/*` 或文本后缀（csv/json/md…） | `text/plain`，截断标记走 `X-Preview-Truncated` |
| `office` | docx/xlsx/pptx/odt/rtf… | LibreOffice 转 PDF 后 inline；转换中 1006/425（前端轮询） |
| `null` | 其余（含 `.env`/`.pem` 等敏感后缀） | 1005 不支持预览，只给下载 |

Office 前置检查不可用时**给出具体原因**（`office_preview_block_reason`）：
`converter_missing`（未装 LibreOffice）/ `too_large`（超 `FILE_OFFICE_MAX_BYTES`）/
`disabled`（`FILE_OFFICE_PREVIEW_ENABLED=false`）/ `source_missing`（源文件不在）。
四种处置方式不同，因此不再统一回「不支持预览」。

**定时报表投递计划**（`GET /api/dataset/reports/{pk}/schedule-preview`）

- 返回调度配置（cron 或三档频次）+ **下次投递时刻** + 最近一次结果 + 投递渠道与收件人数；
- `valid=false` 表示调度配置不可解析（非法 cron / `send_time`），该报表不会投递——
  这是「配错了」的可见信号，不必等一期投递才发现；
- 计算口径见 `dataset/utils/report_schedule.py`：严格未来（恰好在命中分钟时给下一期），
  `cron_expression` 优先于三档频次，与分发侧 `dataset/analysis_tasks.py` 同一套语义。

**验证码风险策略（可见 / 可测）**（`/api/settings/captcha/risk/*`）

- `GET .../risk/policy`：生效快照——运行档位（`off/shadow/enforce`）、四档阈值与分数区间、
  当前启用规则（code/分值/优先级/作用域）。数据源与运行期完全同源（`load_rules` /
  `thresholds` / `current_risk_mode`），页面看到的即实际拦截的；
- `POST .../risk/simulate`：`{hits: [规则 code...]}` 按当前规则加权，或 `{score: 0~100}`
  直接给分，返回 `score / reasons / decision`；调完规则或阈值可立即验证，不必等真实流量。
  运维口径见 [验证码风险分级运行手册](../ops/captcha-risk-runbook.md)。

