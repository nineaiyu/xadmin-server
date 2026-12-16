# ADR-108：种子声明化与包归属对账、包卸载/回滚数据保留与清理语义

- 状态：**已接受**
- 日期：2026-12-16
- 关联：[ADR-095](ADR-095-per-app-seed-layering.md)（按应用种子分层）、
  [ADR-104](ADR-104-package-module-architecture.md)、
  [ADR-103](ADR-103-migration-baseline-rebuild-and-upgrade-paths.md)（存量库升级口径）、
  [架构插件化评估与演进路线-2026.12.md](../plans/架构插件化评估与演进路线-2026.12.md) §3.2/§4.3、
  `devtools/services/xadmin_cli/seeds.py`（种子声明对账实现）、
  `packages/xadmin-common/common/core/package/manifest.py`（`seeds` / `data` 字段校验）

## 一、背景

种子（菜单、权限点、menumeta、字段树/白名单、字典、配置默认值、角色 grants）是「权限点是数据」
红线的落点。统一包模型下，每个包必须自声明种子归属并可对账，且包的生命周期操作
（disable / remove / purge / upgrade / 回滚）不得误解「隐藏」与「删数据」。

## 二、决策

### D1 种子声明化与自然键对账

- 包清单 `xadmin.json` 的 `seeds[]` 声明种子目录（安全相对路径）；目录内 `seeds/manifest.json`
  （`schemaVersion: 1`）声明 `app`、`depends`、`url_prefixes`、`menu_roots`、`config_keys`、
  `dict_codes`、`files`、`sample`、`grants`（含 `kind`：`contract` / `generated` / `sample`）。
- 宿主按自然键幂等对账（菜单/权限点按路径与动作、字典按 code、配置按 key、角色按 code），
  并记录归属（package/module）；禁用模块的种子自动过滤、启用时补齐。
- 手工 `sync_menu_permissions --update-seed` 保留为 `--check` 只读诊断与迁移期工具；
  新增能力不再要求人工同步。
- `load_init_json` 仍为唯一装载入口（幂等），改种子后先 `load_init_json --check`（0 error）再复灌。

### D2 归属对账与问题码（`xadmin package seeds`，只读、不访问数据库）

| 问题码 | 语义 |
| --- | --- |
| `XADM-SEED-001` | 声明的种子目录不存在，或目录缺少 `manifest.json` |
| `XADM-SEED-002` | 种子清单无法解析 / 结构非法 / 声明的种子或 grants 文件缺失 |
| `XADM-SEED-003` | 种子清单 `app` 不属于所属包 `backend.apps` |
| `XADM-SEED-004` | 已装配 app 存在 `seeds/manifest.json` 但未被任何包清单声明（孤儿种子） |
| `XADM-SEED-005` | `url_prefixes` / `config_keys` / `dict_codes` 跨包重复声明（归属冲突） |

- 问题码段固定，CLI 人类/JSON 输出与退出码（0/1）遵循既有约定；新增问题码须先改本表与测试。

### D3 生命周期数据语义

| 操作 | 代码/资产 | 数据与表 | 说明 |
| --- | --- | --- | --- |
| disable（软裁剪） | 保留 | 保留 | 路由 404（含 `code=1001, module`）、WS 4404、菜单/权限隐藏、周期任务不注册、种子过滤、缓存失效 |
| enable | 保留 | 保留 | 依赖校验 + 种子对账 + 缓存失效；按模块声明决定是否需重启 |
| remove | 移除 | **默认保留** | 移除代码与注册，保留表与已入库数据以便再装回；不自动删表 |
| purge | 移除 | **显式清理** | 独立显式命令：必须全量备份 + 写审计 + 支持 dry-run + 二次确认 |
| upgrade | 替换 | expand-contract | 按包迁移链 + 配置键迁移 + 种子对账；失败回滚代码与数据快照 |
| rollback | 还原 | 兼容窗口内 | 包降级受最小数据版本保护（防旧代码读新结构） |

- 清单 `data.retention` 默认 `keep-on-disable`，`data.purge` 唯一合法值 `explicit`；
  schema 虽接受 `purge-on-remove` 声明，但 Phase 3 不启用自动清理语义，`remove` 一律保留数据，
  清理只能走显式 `purge`。
- 禁用/卸载不删除用户数据与历史审计；`purge` 仅清理包声明的表与数据，不触碰其他包的数据与身份。

### D4 迁移与回滚约束

- 包迁移只做 **expand-contract**：先加新列/新表并双写双读 → 切流 → 下个大版本再删旧；
  已发布迁移不可改，不得用「删表重建」替代迁移。
- 包降级/回滚前检查数据版本（最小兼容版本），旧代码读到新结构即 fail-fast；
  升级前必须备份数据库与代码快照，失败回滚到快照。
- 所有生命周期事件（安装/启用/禁用/升级/卸载/回滚/purge）写审计：操作者、包 id/版本、
  变更前后状态、迁移清单；`purge` 额外记录备份位置与确认凭据。

## 三、后果

- Phase 3 首批仅落地种子对账（只读 `xadmin package seeds`）与 `data` 字段校验；
  `remove` / `purge` / 回滚命令与备份/审计为后续批次实现，实现时须遵守本 ADR 语义。
- 存量 app 的 `seeds/manifest.json` 保持在原目录不动，归属由 `xadmin.json` 的 `seeds` 声明；
  未声明者由 `XADM-SEED-004` 门禁暴露。
- 不删表、不隐式清理数据，使「卸载后再装回」成为可预期路径。

## 四、触发条件（命中后复审本 ADR）

- 引入不可逆数据清理（如自动清理 strategy）或软删除/回收站语义变更；
- 种子对账改为运行时自动改写数据库结构，或需要新增 `XADM-SEED-006` 以上问题码类别；
- 包级数据版本保护无法覆盖跨包外键/共享表场景。
