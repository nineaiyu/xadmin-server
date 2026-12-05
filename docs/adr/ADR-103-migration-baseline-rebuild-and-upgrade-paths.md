# ADR-103：迁移基线同名重写后的存量库升级口径（5.0.x 清库重建，切分前 4.x 原地升级）

- 状态：**已接受**
- 日期：2026-12-05
- 关联：[ADR-084](ADR-084-migration-squash-2026h2.md)（上一轮清库重建窗口）、
  [ADR-093](ADR-093-migration-consolidation-and-ledger-claim.md)（账本认领）、
  [ADR-094](ADR-094-inplace-upgrade-for-legacy-libraries.md)（切分前旧库的原地升级）、
  [ops/upgrade-stock.md](../ops/upgrade-stock.md)（运维口径）

> **性质：决策归并，不新增范围。** 2026-10-29 的基线重建提交、`migration_ledger.py` 中
> 「账本认领退居 fail-closed 识别」的注释、已接受的切分前旧库原地升级决策（ADR-094）都是
> 既成事实；本条只把它们收拢成一条可引用的升级口径，并补上一道缺失的守护（D4）。

## 一、背景

### 第五轮重建：同名迁移被原地重写

2026-10-29 的提交 `1c3f5db0`（`refactor(db): 重建全新迁移基线（不兼容存量库）`）把全部业务
app 的 `0001_initial` / `0002_initial` **按原文件名原地重写**（22 个基线迁移文件内容变化、
23 个增量迁移删除）。前几轮整理（ADR-058 / ADR-084 / 四域切分 / 5.0 合并）改变的是迁移文件的
组织方式与表名；这一轮的不同之处在于**文件名没变、内容变了**，例如：

| 列 | `v5.0.0` ~ `v5.0.2` 发布版 | 当前基线 |
|----|---------------------------|----------|
| `identity_userinfo.otp_secret_key` | `varchar(64)` | `varchar(256)`（`EncryptedCharField`） |
| `task_webhookdelivery.response_body` | `varchar(500)` | `text` |
| 新增表 / 列 | — | 并入基线：`captcha_captchalog` / `captcha_captcharule` / `dataset_reportversion` / `dataset_screenversion`，`audit_operationlog.model_label`、`approval_approvalflow.initiator_roles` 等 |

（并非所有长度变化都来自同名重写：`mfa_mfarecoverycode.code_hash` 的 `varchar(64)` →
`varchar(128)` 是之后新增的**增量迁移** `mfa.0002`，这一类由常规 `migrate` 收敛，不属于本条
所说的漂移——列定义漂移检查也按这个口径排除它，见 §四。）

### 同名陷阱

Django 以**迁移名**判定「已应用」。5.0.x 的库里 `identity.0001_initial` 早已记为已应用，
重写后的 `0001_initial` 永远不会执行——`migrate` 不报错，库却永久停在旧定义上。这种漂移对
两项既有检查都不可见：迁移记录对账只比**名字**，表结构体检只找**缺失**的表 / 列（表在、列也在）。

### 今天为什么仍然拦得住（以及缺口的真实形状）

当前迁移链共 29 条记录；`v5.0.0` / `v5.0.1` / `v5.0.2` 三个发布 tag 上各有且仅有一条记录不在
当前链里（`audit.0003_operationlog_trgm_indexes`；当前链对应的是
`audit.0003_operationlog_idx_oplog_mod_obj_created`）。这条「未知游离记录」让 `upgrade_check`
判出 `legacy-chain`（退出码 1）。

但它**不是唯一的判据**：重建时并入同名基线的新表 / 新列还触发缺表缺列检查——同一份报告里缺失
4 张表、缺列 13 处，删掉那条游离记录后结论仍是 `schema-drift`（退出码 1）。今天是**两条独立
判据**在拦。

缺口因此比「依赖一条碰巧的记录」更窄、也更隐蔽：**两条判据都依赖「重建顺带增删了表 / 列」**。
若将来某次重建只改**列定义**（扩宽 / 类型变更）、既不留下游离记录也不增删表列，两条判据都会失明，
旧库会被放行到 `needs-migrate`（退出码 0），`migrate` 对同名迁移静默 no-op——D4 补的正是这一刀。

### 账本认领已不是升级路径

`LEGACY_4X_CHAIN` 白名单里的链名不对应任何已发布 tag（`v4.2.5` 是四域切分**之前**的库，
迁移都在 `system` app 下）。迁移基线重建之后，`upgrade_ledger --apply` 对任何真实数据库都是
no-op（`post_upgrade` 首步的调用仅作兼容保留）。

## 二、决策

### D1 5.0.0 ~ 5.0.2 的库当前不支持原地升级

> **本节按当前状态记录**（结构差异真实存在：AI 文档 ingest 列、审批 `initiator_roles` /
> `source_instance_id`、聊天唯一约束、MFA 哈希扩列等）。若后续评估出 5.0.x 的原地升级能力，
> 只需替换本节与各文档对应的小节，其余口径（D2 ~ D4）不变。

由 `v5.0.0` / `v5.0.1` / `v5.0.2` 建出的库**当前只能清库重建**：`upgrade_check` 判
`legacy-chain`（退出码 1），安装器据此中止。路径为**备份 → 清库重建 → 旧版本 `legacy_export` /
新版本 `legacy_import` 回灌**。不得靠删除游离记录、跳过预检（`SKIP_UPGRADE_CHECK=1`）等方式
放行——同名迁移不会重跑，得到的是「记录看着对、结构不对」的库。

> ⚠️ **数据损失面（必须写进升级告知）**：清库重建 + 回灌**不是无损迁移**。回灌只搬运组织、
> 角色、用户、数据权限、系统与个人配置、附件、公告、消息订阅、字段权限等核心数据；**审批流、
> 动态表单、数据集 / 仪表盘 / 报表 / 大屏、任务中心、开放平台配置（PAT / OAuth / Webhook）、
> AI 知识库与会话、聊天记录、登录与操作日志不在搬运面内**，重建前须评估这部分数据的去留
> （原库备份保留，必要时人工迁移）。

### D2 四域切分前的 4.x 库保留原地升级

以 4.2.5 为代表的切分前旧库（表名仍是 `system_userinfo` 等）**不适用 D1**：

- `upgrade_check` 判 `legacy-inplace-capable`（退出码 0）时原地升级——`legacy_align` 先预演
  （不加 `--apply`）再 `--apply` 执行；安装器的 `inplace_align_if_needed` 即此流程；
- 判 `legacy-chain-pre-split`（退出码 1，存在阻断项）时按 D1 的路径清库重建 + 回灌（同样适用
  上面的数据损失面）。

对齐引擎面向**活模型与活迁移链**（不按迁移名对账），不受同名重写影响，ADR-094 的决策继续有效。
早于 4.2.5 的版本不在范围内（安装器 `verify_upgrade_version` 直接拒绝，只支持清库重建）。

### D3 账本认领不再是任何存量库的升级路径

`upgrade_ledger` 命令保留（三方代码可能调用），`post_upgrade` 首步的调用保留为**无害的兼容
no-op**，行为不变；但任何文档、注释、docstring、安装器提示都**不得**再把
`upgrade_ledger --apply` 写成升级步骤。`legacy-chain-reconcilable` 判定同样仅作兼容保留
（其链名不对应任何已发布版本）。

### D4 只改列定义的重建也必须被识别

`upgrade_check` 增加**列定义漂移检查**：模型声明为定长 `varchar(n)` 的列，逐一比对库内实际
长度，不一致即判 `schema-drift`（退出码 1）。今日的 5.0.x 库还有游离记录与缺表缺列两条判据在拦；
这一项补的是「某次重建既不留下游离记录、也不增删表列、只改列定义」的情形——那种库旧代码会放行到
`needs-migrate`（退出码 0），`migrate` 静默 no-op。判定优先级不变：它排在缺表缺列检查之后。

## 三、后果

**谁必须清库重建**：`v5.0.0` / `v5.0.1` / `v5.0.2` 建出的库，以及任何带着重建前迁移记录的库
（回灌的数据损失面见 D1）。

**七种结论与下一步**（`upgrade_check`，实现见 `system/management/commands/upgrade_check.py`）：

| 库的情况 | 结论 | 退出码 | 下一步 |
|----------|------|--------|--------|
| 与当前代码一致 | `up-to-date` | 0 | 无需动作 |
| 有待应用迁移（含全新空库） | `needs-migrate` | 0 | `migrate` → `post_upgrade` |
| 切分前的旧库，结构差异可自动对齐 | `legacy-inplace-capable` | 0 | `legacy_align` 预演 → `--apply` → 复检 → `migrate` → `post_upgrade` |
| 历史白名单链（不对应任何已发布版本） | `legacy-chain-reconcilable` | 0 | 兼容判定，按标准流程升级 |
| 迁移记录完整但缺表 / 缺列 / 列定义漂移 | `schema-drift` | 1 | 人工排查；旧版同名迁移的漂移库须清库重建 |
| 切分前的旧库，存在阻断项 | `legacy-chain-pre-split` | 1 | 处理阻断项，或清库重建 + 回灌 |
| 存在不在当前链中的迁移记录（含全部 5.0.x 库） | `legacy-chain` | 1 | 备份 → 清库重建 → 回灌（有数据损失面） |

**安装器**（`xadmin-installer/scripts/utils.sh`）：`preflight_migration_check` 在体检退出码非 0
时中止并按结论给出提示（`legacy-chain` → 清库重建 + 回灌步骤与数据损失面；`legacy-chain-pre-split`
→ 阻断项清单）；`legacy-inplace-capable` 时由 `inplace_align_if_needed` 完成预演与执行。流程中
保留的 `upgrade_ledger --apply` 调用仅作兼容 no-op，不改逻辑。

**数据面**：清库重建不自动迁移数据；回灌范围与自然键口径见
[ops/upgrade-4x-to-5x.md](../ops/upgrade-4x-to-5x.md)。

## 四、守护

- **列定义漂移检查**：`system/utils/platform/schema_drift.py`（只读；一条
  `information_schema.columns` 查询，PostgreSQL / MySQL / MariaDB 通用）采集
  `schema.column_drift`（表 / 列 / 应为长度 / 实际长度），`evaluate` 在缺表缺列检查之后判定。
  报告为增量变更，既有键不改名、不删除。**待应用迁移会改写的列不计入**：`AlterField` 会按模型
  当前定义重写列类型，这类差异由 `migrate` 正常收敛（如 `mfa.0002` 扩列）。局限：只覆盖模型
  声明为定长 `varchar(n)` 的列；`text` / `json` / 数值 / 约束 / 默认值 / 索引，以及「模型声明
  `text`、库里仍是定长 varchar」的反向情形不在范围内。
- **测试**（`tests/unit/system/test_upgrade_check.py`、`test_migration_ledger.py`）：当前链迁出的
  库零漂移；把 `identity_userinfo.otp_secret_key` 改回 `varchar(64)` 后判 `schema-drift`、
  退出码 1；仅有待应用 `AlterField` 解释的长度差异（`mfa.0002` 场景）仍判 `needs-migrate`；
  既有各分支优先级不变；三个发布 tag 的记录集减当前链非空（当前链不得重新采用全部旧记录名）；
  5.0.x 形态的账本被 `upgrade_ledger --apply` 拒绝且不写入。切分前旧库的原地升级由
  `tests/integration/system/test_legacy_inplace.py` 在三代样本库上守护。
- **实测**（2026-12-05，用 `v5.0.2` 的迁移真实建库后以当前代码体检）：判 `legacy-chain`、退出码 1，
  未知游离 1 条、缺失 4 表、缺列 13 处（启用 demo 应用的样本为 14 处——`demo_book` 的三列同样是
  重建时并入基线的）、列定义漂移 1 处（`identity_userinfo.otp_secret_key` 应为 `varchar(256)`、
  实际 `varchar(64)`）。**删掉那条游离记录后结论仍是 `schema-drift`（退出码 1）**——缺列检查独立
  兜住了它，所以今天的拦截并不只靠那条记录。
- **D4 补的洞**（守信用例直接复现）：把 `identity_userinfo.otp_secret_key` 改回 `varchar(64)` 后，
  库不缺表、不缺列、也没有游离记录——旧代码对这样的报告判 `needs-migrate`（退出码 0），`migrate`
  对同名迁移静默 no-op；加入漂移检查后判 `schema-drift`（退出码 1）。

## 五、与既有 ADR 的关系

- **ADR-058 / ADR-084**（前几轮清库重建窗口）：历史事实不变。本条记录第五轮，区别在
  「同名原地重写」及其对存量库判定的影响。
- **ADR-093**（账本认领）：其 D2 / D3 把 `upgrade_ledger --apply` 作为切分后 4.x 库的升级路径与
  安装器链路的一环；按本条 D3，自基线重建起它不再是任何存量库的升级路径，命令与安装器调用
  保留作兼容。状态词不改（能力已交付且保留），存量库升级口径以本条为准。
- **ADR-094**（切分前旧库的原地升级）：仍是该项的有效决策，未被取代；本条 D2 重申它，并以
  `legacy-inplace-capable` 判定为执行前提。
