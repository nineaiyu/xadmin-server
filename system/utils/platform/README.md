# `system/utils/platform/` 分区说明

平台通用工具（字典 / 菜单 / 标签 / 规则文案等）。本目录按
「服务型 / 只读查询型 / 纯工具型」三类分区，**服务型**模块已全部下沉到
`system/services/`；代码生成、监控与旧版本迁移三个域已按归属迁出本目录
（见下方「按域迁出」）。归类口径与术语与 [`docs/plans/system四域切分映射-2026.10.md`](../../../docs/plans/system四域切分映射-2026.10.md)
（四域切分）保持一致；原 utils / services 阶段映射文档已清理。

## 判据

| 类别 | 判据 | 归属 |
|---|---|---|
| **服务型** | 写库 / 事务 / 文件落盘 / 外部副作用（发送、改配置、生成产物）；或承载业务语义的聚合读服务（预览 / 试算 / 影响面复算等按业务规则演进的查询，无写副作用也算） | 下沉 `system/services/` |
| **只读查询型** | 只读库 / 只读外部系统，按通用口径取数（与业务语义解耦的读取适配），无写副作用 | 留在本目录 |
| **纯工具型** | 无 IO，纯计算 / 协议 / 常量 / 适配（序列化、编码、文案、推导、mixin 编排面） | 留在本目录 |

判据以「模块自述职责 + 是否存在写副作用 + 是否承载业务语义」为准：仅因被视图调用、或名字含
`monitor`/`codegen` 等不改变类别；`cache.set`（缓存写）不计入服务型写副作用。
读服务（`permission_preview/` / `module_impact.py`）与通用读取适配（`dict.py`）的区分口径：
随业务规则演进的预览 / 试算 / 复算落 `services`，被多处基础设施复用、口径稳定的读取留本目录。
同一业务域成对提供的能力整体归一个目录，不按单个文件的读写拆散：升级体检域的
`migration_ledger.py`（写迁移记录）与 `schema_drift.py`（只读列漂移）一并在 `services`，
`ops/legacy/` 只保留 DDL / 数据搬运引擎（对齐、导入、引用改写）。

## 逐文件归属清单

### 服务型（已全部下沉 `system/services/`）

| 文件 | 职责 | 迁移状态 |
|---|---|---|
| `modelfield.py` | 模型字段标签同步（写 `ModelLabelField`） | **已迁** `system/services/modelfield.py` |
| `modelset.py` | ViewSet 共用动作编排（含角色权限变更写库、配置缓存失效） | **已迁** `system/services/modelset.py` |
| `seed.py` | 内置种子装配（写 fixture 文件 + 空时间戳回填落库） | **已迁** `system/services/seed.py` |
| `tags.py` | 通用标签中心（打标读写落库） | **已迁** `system/services/tags.py` |
| `permission_sync/` | 权限点同步（写菜单 / 权限点） | **已迁** `system/services/permission_sync/` |
| `credential.py` | 凭据治理（轮换 / 重加密 + 审计落库） | **已迁** `system/services/credential.py` |
| `credential_rotate.py` | 凭据轮换动作（落库 + 审计 + 缓存失效） | **已迁** `system/services/credential_rotate.py` |
| `permission_preview/` | 权限三级只读预览 + 数据权限实时试算（按业务规则演进的读服务） | **已迁** `system/services/permission_preview/` |
| `module_impact.py` | 功能裁剪影响面预演（按裁剪口径复算，CLI 与页面共用） | **已迁** `system/services/module_impact.py` |
| `migration_ledger.py` | 迁移账本对账与认领（写 `django_migrations` 记录，不执行 DDL） | **已迁** `system/services/migration_ledger.py` |
| `schema_drift.py` | 列定义漂移采集（与账本成对的只读体检） | **已迁** `system/services/schema_drift.py` |

### 只读查询型（留在本目录）

| 文件 | 职责 |
|---|---|
| `dict.py` | 数据字典读取（带缓存，信号失效） |

### 纯工具型（留在本目录）

| 文件 | 职责 |
|---|---|
| `capacity_doctor.py` | 大表容量自检口径（行数与体积估算，纯只读统计） |
| `captcha_doctor.py` | 验证码风险档自检口径（反代信任 / 网段兜底 / 影子期样本，纯计算） |
| `menu.py` | 菜单 / 权限点推导（URL registry + 模型内省，无 IO） |
| `ops_doctor.py` | 运维可靠性自检口径（Redis 持久化 / 周期调度存活） |
| `package_doctor.py` | 包注册表自检口径（清单字段 / 冲突 / 依赖 / 契约 / 模块环，只读体检） |
| `plugin_doctor.py` | 插件清单 / 装配 / 迁移 / 种子 / 前端扩展自检口径（只读体检） |
| `report_marks.py` | doctor 输出状态标记常量（✅ / ⚠️ / ❌ 的唯一事实源） |
| `rule_meta.py` | 数据权限规则文案与配置端元数据常量（无 IO；被配置端 choices 下发与预览服务共用，见下） |
| `security_doctor.py` | 安全基线三态自检口径（CSRF 兜底 / HTTPS / CSP 档位） |

`rule_meta.py` 保持在本目录的判据：**纯常量、无 IO、无编排**，且被两个方向同时消费——配置端
`system/views/admin/modelfield.py` 直接下发其 choices 元数据，权限预览服务消费其文案常量；
放进任一服务包都会让另一方向产生反向依赖，属「不为搬而搬」。

### 按域迁出（不在本目录）

| 原文件 | 新位置 | 归属依据 |
|---|---|---|
| `codegen_fields.py` | `devtools/services/codegen/fields.py` | 代码生成器字段计划（开发工具域） |
| `codegen_gui.py` | `devtools/services/codegen/gui.py` | 代码生成器 GUI 适配（开发工具域） |
| `monitor_events.py` | `system/services/monitor/events.py` | 监控事件查询（监控域服务层） |
| `monitor_export.py` | `ops_monitor/services/monitor/export.py` | 监控报表编码（运维监控 ops_monitor 包服务层） |
| `monitor_history.py` | `ops_monitor/services/monitor/history.py` | 监控趋势聚合（运维监控 ops_monitor 包服务层） |
| `monitor_metrics.py` | `ops_monitor/services/monitor/metrics.py` | 监控指标采集（运维监控 ops_monitor 包服务层） |
| `legacy_align.py` | `ops/legacy/align.py` | 旧版本结构对齐（运维升级域） |
| `legacy_app_refs.py` | `ops/legacy/app_refs.py` | 旧版本 app 引用改写（运维升级域） |
| `legacy_importer.py` | `ops/legacy/importer.py` | 旧版本数据导入（运维升级域） |
| `legacy_refs.py` | `ops/legacy/refs.py` | 旧版本存储引用改写（运维升级域） |
| `legacy_schema.py` | `ops/legacy/schema.py` | 旧版本结构内省（运维升级域） |
| `legacy_structure.py` | `ops/legacy/structure.py` | 旧版本结构对比（运维升级域） |
| `legacy_transfer.py` | `ops/legacy/transfer.py` | 旧版本数据搬运（运维升级域） |

## 迁移滚动方向

- 服务型模块**逐一下沉**，每个模块独立保持行为零变化（接口/文案/业务码不变，
  仅移动模块并更新全仓引用，含测试 `monkeypatch` 目标）；
- 调用方（视图 / 管理命令 / 其他 app）改从 `system.services.<模块>` 导入；
  `system/services/__init__.py` 契约门面按需增补惰性导出；
- 迁移完成即在「迁移状态」列标注 `已迁`，本目录不再保留同名实现（禁止双实现）；
- 当前状态：服务型条目已全部迁出。第一批把两个按业务规则演进的读服务
  （`permission_preview/`、`module_impact.py`）下沉 `services`；第二批把升级体检域的
  `migration_ledger.py`、`schema_drift.py` 一并下沉（`ops/legacy/` 仅留 DDL / 数据搬运引擎），
  并补全本清单此前漏登的 doctor 自检条目与输出标记常量。本目录现只剩
  `dict.py`（通用读取适配）与纯工具型模块（doctor 自检口径 / 菜单与权限点推导 /
  规则文案常量 / 输出标记）。新增模块先按上方判据归类，判为服务型者直接落
  `system/services/`，不再回流本目录。
