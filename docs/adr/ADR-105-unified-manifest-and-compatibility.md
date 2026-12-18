# ADR-105：统一清单 `xadmin.json`、契约、SDK 与宿主版本兼容策略

- 状态：**已接受**
- 日期：2026-12-16
- 状态变更（2026-12-18，v6.0.0）：**D1 的 v1 兼容条款已被取代**——6.0 只发现 v2 `xadmin.json`
  （`schemaVersion: 2`），v1 `plugin.json` 不再发现、`legacy.py` 适配器已移除；下文 D1 中
  「v1 `plugin.json`、无清单的内置 app、`{app}/modules.py` 由 legacy 适配器派生」仅保留为历史决策记录。
  存量插件迁移：`python manage.py xadmin package migrate-plugin <plugin.json> --output <xadmin.json>`，
  随后 `python manage.py xadmin package validate <xadmin.json>`；说明见 CHANGELOG 6.0.0 升级注意。
- 关联：[ADR-104](ADR-104-package-module-architecture.md)、
  [ADR-079](ADR-079-contract-seam-interface.md)（契约缝）、
  [ADR-081](ADR-081-contract-provider-injection.md)（契约提供方注入）、
  [插件化Phase2-数据结构-2026.12.md](../plans/插件化Phase2-数据结构-2026.12.md)、
  [插件化Phase3-接口协议-2026.12.md](../plans/插件化Phase3-接口协议-2026.12.md)、
  `packages/xadmin-common/common/core/package/manifest.py`（加载与校验实现）、
  `packages/xadmin-common/common/core/package/validation.py`（注册表校验）

## 一、背景

清单必须成为安装、装配、模块注册、种子对账、配置界面、`doctor` 与 CLI 的**唯一事实源**；
同时官方包、第三方包与平台/SDK 各自独立演进，必须有一套可执行、fail-fast 的兼容策略，
避免版本漂移在运行期以隐式行为失败。

## 二、决策

### D1 唯一清单（schemaVersion 2）

- 文件名固定 `xadmin.json`，`schemaVersion` 固定 `2`；**未知字段拒收**（`XADM-PKG-102`），
  禁止在清单上挂未声明扩展键。
- 字段面：
  - 身份：`id`（`^[a-z][a-z0-9_-]*$`）、`name`、`version`（PEP 440 / 语义化版本）、`kind`（`official` / `third-party`）、`description`；
  - 兼容：`host`（宿主版本范围）、`sdk.{backend,frontend}`、`requires`（包依赖 PEP 440 范围）；
  - 契约：`contracts.provides[]` / `contracts.requires[]`（`name` + `version`）；
  - 模块：`modules[]`（`id`/`name`/`level`/`depends`/`routes`/`ws`/`tasks`/`menus`/`permissions`/`owner`/`note`）；
  - 后端：`backend.{apps,settingsSchema}` + Phase 2 扩展 `backend.{appConfigs,assembly,order}`；
  - 前端：`frontend.{package,mode,i18n,contributions}`（`mode`：`bundled` / `runtime`）；
  - 种子：`seeds[]`（安全相对路径）；数据：`data.{retention,purge}`。
- v1 `plugin.json`、无清单的内置 app、`{app}/modules.py` 由 legacy 适配器派生为 v2 清单，
  派生字段统一 `assembly="manual"`、`order=0`、`appConfigs=[]`。

### D2 版本语义（三套版本互不混用）

| 维度 | 事实源 | 语义 |
| --- | --- | --- |
| 宿主版本 | `server/const.py` 的 `VERSION` | 平台能力基线；清单用 `host` 声明兼容区间（如 `>=5.1,<6`） |
| SDK 版本 | 后端 `PLUGIN_SDK_VERSION`、前端 `PLUGIN_SDK_VERSION` | 稳定公开面版本；清单用 `sdk.{backend,frontend}` 声明 |
| 包版本 / 契约版本 | 各包 `xadmin.json` 的 `version`；契约 `<name>@<major>` | 语义化版本；破坏性变更仅升主版本；契约主版本不同即不兼容 |

- 官方包版本独立（当前统一 `1.0.0`），不随平台 `VERSION` 漂移；平台兼容性一律由 `host` 约束。
- SDK 弃用至少跨 2 个小版本并提供 codemod；官方包与第三方共用兼容矩阵 CI。

### D3 校验与问题码（fail-fast）

- 校验点四处：`xadmin package validate`（清单+注册表）、`xadmin package doctor`（诊断）、
  启动装配（`server/settings/apps.py` 经 `assembly.py`）、安装/升级预检
  `xadmin package check --host <ver>`。
- 问题码分段（统一定义在 `common/core/package/` 与 CLI 输出层，`Problem{code,message,package,module,path}`）：
  - `XADM-PKG-101`~`106`：清单 IO/JSON/字段/格式/相对路径/契约声明非法；
  - `XADM-PKG-201`~`207`：注册表级冲突（包 id 重复、模块 id 重复、包依赖缺失、模块依赖缺失、
    契约缺失或主版本不匹配、宿主/SDK 不兼容、模块依赖环）；
  - `XADM-PKG-301`：CLI 目标缺失；
  - `XADM-PKG-401`~`406`：归档/签名/Distro 锁问题，见 ADR-107。
- 宿主/SDK/契约任一不满足即阻断并给出修复命令，不做「警告后继续加载」。

### D4 发现与模块来源规则

- 包发现顺序：已安装 app 的 `xadmin.json` 与 `xadmin.packages` 入口点 → v1 插件（legacy）→
  内置 app（legacy）→ `PROJECT_DIR/*/xadmin.json` 官方包补全（未装配者 `registered=false`）；
  同一路径/同一 app 去重，同 id 冲突报 `XADM-PKG-201`。
- 模块事实源优先级：已安装官方 app 的 `xadmin.json` → `PROJECT_DIR` 官方清单扫描 →
  第三方 v2 清单 → 无清单已装 app 的 `<app>.modules` → `catalog.MODULES` 兼容镜像（仅兜底，Phase 4 删除）。
- 官方装配语义 `backend.assembly`：`core`（核心段按 `(order, id)` 升序）、`xadmin-apps`（仅经 `XADMIN_APPS` 接入）、
  `demo-seed`（demo 条件注册）、`manual`（不参与装配扫描）；`assembly != "manual"` 时
  `appConfigs` 长度必须等于 `apps`（否则 `XADM-PKG-103`）。

## 三、后果

- 清单增加/变更字段必须先改本 ADR 与数据结构文档，再改 `models.py`/`manifest.py`/`validation.py` 与测试；
  Phase 2 新增的 `modules[].note`、`backend.appConfigs/assembly/order` 即按此流程落地。
- `catalog.py` / `builtin.py` 退化为兼容镜像，由守护测试锁定与官方清单逐字段一致。
- 启动期清单异常 fail-fast 并带文件名与问题码；不允许以「跳过坏清单」方式启动。

## 四、触发条件（命中后复审本 ADR）

- 需要 schemaVersion 3（如破坏性字段变更）或示例化多份清单；
- 引入契约次版本协商或运行时动态契约解析；
- 兼容矩阵 CI 无法覆盖宿主 × SDK × 官方包的组合规模。
