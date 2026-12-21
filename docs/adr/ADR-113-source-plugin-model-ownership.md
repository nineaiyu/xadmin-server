# ADR-113：源码插件包与核心域模型归属边界（6.0 一步到位）

- 状态：**已交付**
- 日期：2026-12-22
- 关联：[ADR-104](ADR-104-package-module-architecture.md)（包 / 模块统一模型）、
  [ADR-103](ADR-103-migration-baseline-rebuild-and-upgrade-paths.md)（6.0.0 迁移基线）、
  [ADR-108](ADR-108-seed-declaration-and-package-data-retention.md)（包数据保留）、
  [ADR-110](ADR-110-official-package-trimming.md)（官方包级摘除）、
  [ADR-111](ADR-111-official-package-independent-versioning.md)（独立版本与分发）、
  [ADR-112](ADR-112-self-hosted-plugin-market-and-source-protocol.md)（源码插件协议）、
  [minimal-source-and-source-plugins.md](../guide/minimal-source-and-source-plugins.md)

## 一、背景

`ldap` / `ops_monitor`（模块 `ops`）/ `datamask` 的控制面、前端扩展与种子已迁为官方源码
插件包。若模型、表与初始迁移继续留在核心 app，最小核心仍会创建可选包的表、包无法拥有
独立 schema 与迁移，且与「最小核心 + 按需安装源码插件」的边界不一致。6.0 是大版本，
不要求兼容旧数据/旧表名，本批直接完成模型归属迁移，不留双写或兼容代理。

## 二、决策

### D1 模型 / 表 / 迁移 / 种子全部归源码插件包

| 源码插件包 | 模型 | 归属 app | 表名 |
|---|---|---|---|
| `xadmin-ldap` | `LdapUserBinding` | `ldap` | `ldap_ldapuserbinding` |
| `xadmin-ops` | `Monitor` / `MonitorAlert` | `ops_monitor` | `ops_monitor_monitor` / `ops_monitor_monitoralert` |
| `xadmin-datamask` | `DataMaskRule`（含 `roles` M2M） | `datamask` | `datamask_datamaskrule` |

- 模型定义、`migrations/0001_initial.py`、种子（含字段树 `modellabelfield` 等）与 admin
  全部归各包；核心 `identity` / `system` / `audit` 初始迁移不再包含这些模型或建表操作。
- 6.0 直接切换 app_label / 表名，不保留旧表名、旧 `identity.ldap` 代理目录或旧 Celery
  任务名（LDAP 任务统一为 `ldap.tasks.sync_ldap_directory_job`）。
- 模型 label 同步切换：`ldap.ldapuserbinding`、`ops_monitor.monitor`、
  `ops_monitor.monitoralert`、`datamask.datamaskrule`；种子与历史引用登记表同步。

### D2 核心共享能力与契约缝

- **LDAP**：`identity` 仅保留改密/重置/第三方绑定判定所需的纯查询 helper
  `identity.utils.ldap_binding.user_has_ldap_binding`，在 `is_package_enabled("ldap")` 且模型
  存在时经 app registry 查询；`AUTHENTICATION_BACKENDS` 按 `PACKAGE_DISABLE` 条件挂载
  `ldap.auth.LdapBindBackend`，摘包时完全退回本地认证。
- **运维监控**：`ops_monitor.contracts` 提供 `Monitor` / `MonitorAlert` /
  `MonitorSerializer` 及告警事件查询函数；`common.contracts` 将其提供方切到
  `ops_monitor.contracts`，并在摘包时提供显式空实现。`common` 心跳线程、保留期清理与
  资源告警写流水在检测到提供方摘除时跳过，不再访问被摘包模型。
- **脱敏**：`DataMaskRule` 模型、规则加载/降级/缓存失效与信号处理归 `datamask` 包
  （`datamask.mask_rules` / `datamask.signal_handler` / `datamask.contracts`）；核心
  `audit.utils.mask` 只保留与规则模型无关的纯函数（`apply_mask` 等）与操作日志脱敏，
  规则经 `common.contracts.get_mask_rules` 消费；datamask 摘除时契约返回空规则列表（不脱敏）。
- 插件包只允许经契约面消费核心/其它域模型；守护测试锁定模型归属、契约导出、种子 label
  与核心初始迁移不含搬迁模型。

### D3 最小核心与摘包语义

- `export_minimal_source.py` 产物核心迁移不再创建 `ldap_ldapuserbinding` /
  `ops_monitor_monitor*` / `datamask_datamaskrule`；可选包仅留 `xadmin.json` 存根。
- 安装源码插件包时由包内 `migrations/0001_initial.py` 建表；`xadmin package install` 对
  确实无 migrations 的第三方包仍自动跳过 migrate。
- 被 `PACKAGE_DISABLE` 摘除时：契约缝返回空实现/显式抛错占位，核心心跳/清理/告警/
  脱敏均安全降级；启动探针覆盖逐包与全量摘除。

### D4 保持不动

- `task_center` 任务引擎、`demo` 宿主样例、`devtools` / `plugin_runtime` 内核包仍留核心；
  `scim` / `search` 不迁移。

## 三、后果

- 最小核心不再为可选功能建表；源码插件包拥有完整的数据面与 schema 演进能力。
- 6.0 升级不兼容旧表名/旧数据：旧库不提供原地迁移，按大版本重新初始化。
- 核心不再反向依赖可选包模型；共享行为通过契约与显式摘包守卫保持可裁剪。
