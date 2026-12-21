# ADR-104：目标包/模块架构与统一 Package 规范

- 状态：**已接受**
- 日期：2026-12-16
- 状态变更（2026-12-18，v6.0.0）：**部分被取代**——Phase 4 的旧机制清理已随 6.0.0 落地：
  `common/core/package/legacy.py` 适配器与 v1 `plugin.json` 发现已移除，6.0 只发现 v2 `xadmin.json`；
  下文 D4「legacy 过渡」与「legacy 适配器只读兼容」段落仅保留为历史决策记录，不代表当前实现。
  迁移与升级说明见 CHANGELOG 6.0.0 升级注意及 ADR-105 状态变更。
- 关联：[架构插件化评估与演进路线-2026.12.md](../plans/架构插件化评估与演进路线-2026.12.md)、
  [插件化Phase2-技术设计-2026.12.md](../plans/插件化Phase2-技术设计-2026.12.md)、
  [插件化Phase3-技术设计-2026.12.md](../plans/插件化Phase3-技术设计-2026.12.md)、
  [ADR-045](ADR-045-modular-trimmable-architecture.md)（模块化与可裁剪前身）、
  [ADR-057](ADR-057-system-app-domain-split.md)（app 域拆分）、
  [ADR-095](ADR-095-per-app-seed-layering.md)（种子分层）

## 一、背景

现状并存三套声明：17 个 Django app 的 `ModuleSpec` 软裁剪、v1 `plugin.json` 插件、
各 app `seeds/manifest.json`；`XADMIN_APPS`、`catalog.py`、`apps.py` 各自硬编码装配与归属。
目标是让官方内置能力、可选业务域与第三方插件**共用同一套** `Package/Module/Manifest/Contract/Capability`
模型，避免「软裁剪」与「插件」长期双轨，同时保证存量数据、权限、菜单、URL 与升级链路不断。

## 二、决策

### D1 一个概念一套机制

| 名词 | 定义 |
| --- | --- |
| Kernel（内核） | 不可裁的 `xadmin-common`（ORM/DRF 基座、元数据、权限引擎、缓存、任务基础、契约与能力注册表、包运行时、种子对账框架、SDK）与 `xadmin-core`（身份/RBAC/菜单/配置/字典/文件/审计/任务/通知内核/全局搜索/PAT） |
| Shell（宿主壳） | `xadmin-client` 核心：布局/路由/权限/设计令牌/RePlusPage 内核/扩展运行时 |
| Package（包） | 独立安装/升级/卸载的分发单元，可含后端 wheel 与前端 bundle；官方包与第三方包同规范，唯一差别是 `kind`（`official` / `third-party`）与信任等级 |
| Module（模块） | 包内可独立启停/裁剪的功能单元（`level`：`core` / `standard` / `optional`），决定菜单/路由/WS/任务/种子可见性 |
| Manifest（清单） | 唯一机器可读声明 `xadmin.json`（schemaVersion 2） |
| Contract（契约） | 跨包同步调用面：`<domain>.<capability>@<major>`（Python Protocol + 数据形状） |
| Capability（能力/SPI） | 框架公开扩展点注册表（通知渠道、AI 动作、表单控件、输入渲染器、存储适配等） |
| Distro（发行组合） | 预设/部署选择的包集合与版本锁（`xadmin.lock`），见 ADR-107 |

禁止新增平行的模块/插件体系；现有机制经 legacy 适配器投影到本模型，不再扩缝。

### D2 边界与依赖单向

1. 跨包同步调用只允许经版本化 Contract；异步解耦走领域事件；SPI 贡献走 Capability 注册。
2. 禁止跨包直接 `import` 内部实现（`models/serializers/views/services/utils`）；
   业务 app 对外唯一导入面是 `<app>/contracts.py`（同源再导出，对象 `is` 恒等），
   `common` 侧出口仍是 `packages/xadmin-common/common/contracts.py`。
3. 依赖方向由清单 `requires` / `modules.depends` / `contracts.requires` 声明，
   由 `scripts/check_cross_app_imports.py` 与 `scripts/check_package_dependencies.py` 双重守护。
4. 官方包不得调用私有 API；内核不感知具体包，只认清单与注册表。
5. 官方 17 个 app 当前仍是 `xadmin-core` 的组成部分（`backend.assembly=core`），
   物理拆包与 wheel 独立分发按路线 §10 分批推进，不改本 ADR 的边界口径。

### D3 不改存量身份

- `app_label`、物理表名、迁移链（已发布迁移不改）、URL 前缀、权限码、菜单 component 映射、
  周期任务名、ContentType 与 ModelLabelField **保持历史身份**，包归属变化不触发改名。
- 新增包使用统一前缀（表名/包 id 遵循 `xadmin_<pkg>_*` 约定）；存量包迁出时以
  `adopt_app()` / `<app>/contracts.py` 认领，不搬表、不重跑迁移。
- 数据连续性优先：迁移只做 expand-contract（先加后删跨版本），见 ADR-108。

### D4 迁移分期与 legacy 过渡

| 阶段 | 范围 | 退出判据 |
| --- | --- | --- |
| Phase 0 | 方案冻结：ADR 集、清单 Schema、SDK 草案、迁移验收矩阵 | 文档与规范就位，不改运行时 |
| Phase 1 | 统一注册表与「认领式」包化（只读发现 + 统一 CLI + SDK 稳定面） | 所有内置 app 走统一清单，接口/表/权限零变化 |
| Phase 2 | 17 个 app 官方清单驱动装配与模块事实源；前端构建期模块化与 i18n 命名空间 | 可选域可独立启停，禁用模块不进产物，边界门禁 0 违例 |
| Phase 3 | 第三方独立分发：runtime 扩展包、离线 `.xadminpkg`、Distro 锁、安装器 profile | 第三方不改宿主源码完成全链路 |
| Phase 4 | 清理旧机制：`catalog.py` 手写清单、`plugin.json` / `plugin_*` / `modules` 别名、legacy 适配器 | 仓库内无旧机制残留，门禁只认统一模型 |

legacy 适配器（`packages/xadmin-common/common/core/package/legacy.py`）只服务于迁移：v1 `plugin.json`、
无清单的内置 app、`{app}/modules.py` 扩展点在迁移期只读兼容并打印弃用提示，Phase 4 删除。

## 三、后果

- 统一模型落在 `packages/xadmin-common/common/core/package/`（清单/注册表/装配/验证/legacy）与
  `devtools/services/xadmin_cli/`（统一 CLI），前端落在 `xadmin-client/src/modules/manifest.json` 与
  `src/sdk/plugin/`。
- 迁移期存在「清单为事实源 + 兼容镜像」双份，镜像由守护测试锁定一致，Phase 4 移除；
  不得以镜像为准新增能力。
- 旧命令（`plugin_*` / `modules`）保留为透明别名到 Phase 4，不新增第二套入口。

## 四、触发条件（命中后复审本 ADR）

- 需要引入独立的进程级隔离（微服务 / 伪沙箱）或公共插件市场；
- 存量身份（表名 / 权限码 / URL / 任务名）因架构调整必须变更；
- Phase 4 清理后仍需保留第二套模块/插件机制。

> 修订（2026-12-21）：触发条件中的「公共插件市场」指**公共交易市场 / 在线支付**；管理员
> **自托管**插件市场按 [ADR-112](ADR-112-self-hosted-plugin-market-and-source-protocol.md) 以独立官方包
> `xadmin-market` 交付（包 / 模块模型沿用本 ADR、经契约缝访问宿主），不引入平行机制，不触发本条。
