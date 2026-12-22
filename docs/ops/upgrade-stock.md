# 存量库升级通道（版本间迁移口径）

> **一句话结论（2026-12-22 6.0.0 模型与表归属迁包后）**：**6.0.0 是大版本且不兼容旧表名 / 旧数据**
> （[ADR-113](../adr/ADR-113-source-plugin-model-ownership.md)）：`ldap` / `ops_monitor` / `datamask`
> 的模型与表已迁入官方源码插件包，表名切换为 `ldap_ldapuserbinding` / `ops_monitor_monitor` /
> `ops_monitor_monitoralert` / `datamask_datamaskrule`，不保留旧表兼容。**5.x / 4.x 存量库升级到
> 6.0.0 统一走 §五 + §七「备份 → 清库重建 → 数据回灌」**（数据损失面见 §五）；**仅全新空库直接
> `migrate` → `post_upgrade`**。本文 §2.1（5.0.0 ~ 5.1.1 原地对齐）与 §2.2（4.x 原地升级）的
> `legacy_align` 通道为 **6.0.0 之前版本的历史口径与工具说明，不作为 6.0.0 存量库升级步骤**；
> 升级前仍可跑 `python manage.py upgrade_check` 了解判定，但请按本节与
> [RELEASE-6.0.0](../plans/RELEASE-6.0.0.md) §三处置，不要按版本号自行判断。
>
> **历史口径**：5.0 曾在「四域切分之后、5.0 合并之前」的 4.x 链上支持 `upgrade_ledger --apply`
> 账本认领；2026-10-29 当前基线整体重建迁移后该通道不再适用（命令保留作兼容，对任何存量库为
> no-op，**不是升级步骤**），历史说明保留在下方。

## 一、为什么会有「不能直接升级」的库

截至 6.0.0 迁移链经历过六轮**清库重建式**整理（业务 app 历史迁移全部删除、按当前模型
重新生成全新初始迁移；前五轮在 2026-10，第六轮为 6.0.0 大版本收口）：

| 轮次 | 范围 | 依据 |
|------|------|------|
| 第一轮 | approval / ai / dataset 等 app 的初始迁移由「零 DDL 认领」改为真实建表 | [ADR-058](../adr/ADR-058-system-migration-squash.md) |
| 第二轮 | system `0004~0011` 合并；dataset / approval / ai / message 全链合并为单一初始迁移；表归域改名 | [ADR-084](../adr/ADR-084-migration-squash-2026h2.md) |
| 第三轮 | system 拆分为 identity / file / audit / task 四域，全业务 app 迁移再次重建 | [system四域切分映射-2026.10.md](../plans/system四域切分映射-2026.10.md) |
| 第四轮（5.0） | 全部业务 app 收敛为初始迁移（每 app `0001_initial`，必要时 `0002_initial`），表结构与 4.2.5 逐行等价 | [升级 5.0](upgrade-5.0.md) |
| 第五轮（2026-10-29） | 全部业务 app 再次重建为全新 `0001/0002` 基线，不保留历史迁移与数据兼容 | [ADR-103](../adr/ADR-103-migration-baseline-rebuild-and-upgrade-paths.md) |
| 第六轮（6.0.0，2026-12-21 ~ 12-22） | 除 `common` 空基线外，核心业务 app 与官方源码插件包各自收敛为单一初始基线（跨 app 循环依赖 app 为 `0001_initial` + `0002_initial`）；12-22 将 `ldap` / `ops_monitor` / `datamask` 的模型 / 表 / 迁移 / 种子迁入官方源码插件包（各自 `0001_initial`，新表名见 ADR-113）；表结构与收口前全链 `pg_dump --schema-only` 归一化等价（仅列顺序按模型字段序） | [RELEASE-6.0.0](../plans/RELEASE-6.0.0.md) / [ADR-113](../adr/ADR-113-source-plugin-model-ownership.md) |

重建后，旧版库的 `django_migrations` 记录与当前代码链**不再对应**（记录名不存在于
代码中，或同名迁移的内容已变化导致表结构漂移）——直接执行 `migrate` 会造成迁移状态
错乱。`upgrade_check` 命令就是为识别这些情况而存在的。

**「同名陷阱」是本轮的关键**：第五轮与以往不同——它把各业务 app 的 `0001_initial` /
`0002_initial` **按原文件名原地重写**（22 个基线迁移内容变化、23 个增量迁移删除）。Django 以
迁移名判定「已应用」，所以 5.0.x 建出的库里 `identity.0001_initial` 早已记为已应用，重写后的
内容永远不会执行：`migrate` 不报错，库却永久停在旧定义上（例如
`identity_userinfo.otp_secret_key` 仍是 `varchar(64)`，而模型已要求 `varchar(256)`）。

**分界线（6.0.0 之前版本的历史口径）**：在 6.0.0 之前版本，原地升级曾适用于两类库——**四域切分
之前**的 4.x 库（表名仍是 `system_userinfo` / `system_deptinfo` / `system_uploadfile` /
`system_operationlog`，字段集也更少）与 **5.0.x 同名基线重写之前**的库（表名已新、但基线内容变过并
残留旧链记录）。前者靠「表改名 + 补列 + 补表」收敛（§2.2）；后者靠「补列 / 补表 / 删旧列 /
删旧唯一对象 / 安全扩宽 / 补索引与外键 / 账本重写」收敛（§2.1）。**6.0.0 起（ADR-113）上述原地
对齐仅作历史说明，旧库统一走 §五 + §七 清库重建 + 回灌**（见文首结论）。

## 二、支持矩阵（先判断你的库属于哪一档）

### 2.1 5.0.0 ~ 5.1.1 存量库（6.0.0 之前的历史口径，仅供追溯）

> **6.0.0 大版本说明（ADR-113，2026-12-22）**：`ldap` / `ops_monitor` / `datamask` 的模型与表已归
> 源码插件包（`ldap_ldapuserbinding` / `ops_monitor_monitor` / `ops_monitor_monitoralert` /
> `datamask_datamaskrule`），6.0 不兼容旧表名 / 旧数据；**5.x 存量库升级到 6.0.0 按文首结论走
> §五 + §七（备份 → 清库重建 → 回灌）**，不使用下面的 `legacy_align` 原地对齐链路。
> 下方记录（含 12-21 表归属迁包前的 5.1.1 样本实测：游离记录、补列 / 新建规模与复检结果）为
> 6.0.0 之前版本的历史口径与工具说明，仅作追溯，不再作为 6.0.0 升级步骤。

由 `v5.0.0` / `v5.0.1` / `v5.0.2` 建出的库，`upgrade_check` 判 **`legacy-inplace-capable`
（退出码 0）**，并给出预演规模（形如「切分后旧链（5.0.x 同名重写）：改名 0 张，补列 19 列，
加宽 3 列，新建 4 张」）。原因是第五轮重建把同名 `0001/0002` 原地重写后，这些库与当前基线
存在可枚举的结构差异：

- 未知游离记录 1 条：`audit.0003_operationlog_trgm_indexes`（当前链已换成
  `audit.0003_operationlog_idx_oplog_mod_obj_created`）；
- 重建时并入同名基线的新表 / 新列：4 张表（`captcha_captchalog` / `captcha_captcharule` /
  `dataset_reportversion` / `dataset_screenversion`）与 13~14 处缺列；
- 基线重写留下的删改：`ai_aiknowledgechunk.embedding` 旧列、聊天旧唯一约束
  `uniq_chat_msg_sender_client_id`、`system_datapermission.name` 的全局唯一约束；
- 列定义差异：`identity_userinfo.otp_secret_key` `varchar(64) → varchar(256)`、
  `task_webhookdelivery.response_body` `varchar(500) → text`、`mfa_mfarecoverycode.code_hash`
  `varchar(64) → varchar(128)`。

**处置（原地升级，数据保留）**：备份 → `legacy_align` 预演 → `--apply` → 复检
`upgrade_check`（应为 `up-to-date`）→ `migrate` → `post_upgrade`。安装器在体检判
`legacy-inplace-capable` 后自动走「探询 → 预演 → 确认 → 执行」（§2.2 的同一链路）。

```bash
python manage.py upgrade_check --tag v5.0.2                 # 判 legacy-inplace-capable（退出码 0）
python manage.py legacy_align --tag v5.0.2                  # 预演：列出补列 / 删改 / 扩宽 / 账本
python manage.py legacy_align --tag v5.0.2 --apply          # 执行（结构 + 引用 + 账本，单事务）
python manage.py upgrade_check --tag v5.0.2                 # 复检：up-to-date
python manage.py migrate && python manage.py post_upgrade
```

对齐器对 5.0.x 做的事（2026-12-05 起）：按当前模型补列补表（走 Django `add_field` /
`CreateModel`，字段级索引与外键一并建出）、补 `Meta.indexes` / `Meta.constraints`、执行旧账本
缺记录的项目迁移里的**减法 / 变更**（删列 / 删旧唯一约束 / 安全扩宽）、重写迁移账本；实测对齐后
与全新安装的列 / 索引 / 约束逐项一致，数据与主键原样保留。**不要**删除游离记录、跳过预检
（`SKIP_UPGRADE_CHECK=1`）或手工 `migrate`——同名迁移不会重跑，得到的只会是「记录看着对、
结构不对」的库。

> 仍会留给人工复核的只有「非安全加宽」的类型变更（缩窄 / 数值 / 时间类型等，5.0.x 当前没有）。
> 清库重建 + 回灌（§五 / §七）仍是逃生舱：数据损失面见下。

> ⚠️ **清库重建 + 回灌的数据损失面（仅逃生舱路径需要告知）**：回灌只搬运组织、角色、用户、
> 数据权限、系统与个人配置、附件、公告、消息订阅、字段权限等核心数据；**审批流、动态表单、
> 数据集 / 仪表盘 / 报表 / 大屏、任务中心、开放平台配置（PAT / OAuth / Webhook）、AI 知识库与
> 会话、聊天记录、登录与操作日志不在搬运面内**。

### 2.2 四域切分前的 4.x 库（如 4.2.5）（6.0.0 之前的历史口径）

> **6.0.0 口径（2026-12-22）**：4.x 旧库升级到 6.0.0 同样统一按文首结论走 §五 + §七（备份 →
> 清库重建 → 回灌）；以下 `legacy_align` 原地通道为 6.0.0 之前版本的历史口径与工具说明，
> 不作为 6.0.0 存量库升级步骤。

这类库**只有在**体检判 `legacy-inplace-capable`（退出码 0）时原地升级；判
`legacy-chain-pre-split`（退出码 1，输出里列出阻断项）时按 §五 + §七 清库重建 + 回灌。
早于 4.2.5 的版本不在原地升级范围内（安装器直接拒绝，只支持清库重建）。

```bash
# 结构差异报告（只读）：给出「表改名 / 补列 / 由 migrate 新建 / 阻断项」四类结论
python manage.py legacy_schema_report --dsn "postgresql://..." --tag v4.2.5 --plan
# 原地升级（默认 dry-run；--apply 执行结构对齐 + 引用重指 + 账本重写）
python manage.py legacy_align --dsn "postgresql://..." --tag v4.2.5 [--apply]
python manage.py legacy_align --probe [--tag v4.2.5]   # 四态退出码：0 需要 / 1 已一致 / 2 阻断 / 3 无法判定
# 安装器消费 `inplace-needed` / `inplace-none` / `inplace-blocked` / `inplace-unknown` 标记行，
# 不只看退出码：目标镜像没有该命令时 manage.py 以 1 退出，与「已一致」同码。
# 二开 app 的旧引用改写（FK 目标 / 依赖节点），默认只出 diff
python manage.py legacy_rewrite_app_refs --app-path ../my_app --tag v4.2.5 [--apply]
# 一键（安装器 + 含原地升级能力的目标镜像）：判定 → 预演 → 确认 → 执行 → 复检 → migrate → post_upgrade
cd /opt/xa-installer-5x && INPLACE_ALIGN=1 ./xadmin.sh upgrade <目标版本>
# 旧结构样本库（验证靶）：用历史 tag 的迁移真实建库，可灌样本数据
python ops/legacy_sample_db.py --tag v4.2.5 --dsn "postgresql://.../xadmin_legacy_sample" --with-data
```

覆盖范围与边界见 [原地升级立项与方案-2026.10.md](../plans/原地升级立项与方案-2026.10.md) §八：
**结构对齐（表改名 / 补列 / 补表 / 补索引与约束 / 前置扩展）+ 内容类型与存量字符串重指 + 迁移账本
重写已可一键执行**（实测 4.2.5 结构：改名 14 张 / 建表 78 张 / 补列 178 / 补索引 56 / 补约束 16，
数据与主键原样保留，复检残留改名 0、缺失表 0）；剩余的人工复核项（可调用默认值的 NOT NULL 列、
目标端已删除的旧列、列类型变更）与三方 app 的版本增量在报告里逐条列出。

**安装器已接线**（探询 → 预演 → 确认 → 执行；`INPLACE_ALIGN=1` 无人值守、`SKIP_INPLACE_ALIGN=1` 跳过），
**真实 4.2.5 库已完成一站式实机验证**（2026-10-17：827 用户 / 15.6 万日志 / 二开表；结构复检残留 0、
数据逐表零差异、`upgrade_check`=up-to-date、收尾自动补字段白名单）；`v4.1.3` / `v4.2.3` / `v4.2.5`
三代结构样本同样全绿。升级前请务必先备份，并先跑 `upgrade_check --dsn ... --tag ...` 看判定与阻断项。

### 2.3 七种体检结论与处置

| 结论 | 退出码 | 含义 | 下一步 |
|------|--------|------|--------|
| `up-to-date` | 0 | 库与当前代码一致 | 无需迁移 |
| `needs-migrate` | 0 | 存在未应用迁移（含全新空库） | `python manage.py migrate` → `post_upgrade`（§四） |
| `legacy-inplace-capable` | 0 | 旧链库（切分前 4.x 或 5.0.x 同名重写前），结构差异可自动对齐（**6.0.0 起不作为存量库升级通道，统一走 §五 + §七**） | §2.1 / §2.2 仅历史说明；6.0.0 按 §五 + §七 |
| `legacy-chain-reconcilable` | 0 | 游离记录全部命中历史 4.x 白名单（不对应任何已发布版本），仅作兼容保留 | 按标准流程升级（§四），不需要手工认领 |
| `schema-drift` | 1 | 记录完整但缺表 / 缺列，或定长 varchar 长度与模型声明不符 | 核对版本来源与结构变更；旧版同名迁移的漂移库按 §五 清库重建 |
| `legacy-chain-pre-split` | 1 | 切分前旧库，且存在无法自动对齐的阻断项 | 处理阻断项，或 §五 + §七 |
| `legacy-chain` | 1 | 存在不在当前链中的迁移记录，且无法自动对齐（游离记录来自未知 app / 存在阻断项） | §五 + §七（有数据损失面） |

## 三、升级前体检（只读）

```bash
python manage.py upgrade_check           # 人类可读报告（按结论与退出码处置）
python manage.py upgrade_check --json    # JSON 输出（供脚本 / 安装器消费）
```

输出四个层面：迁移记录对账（已应用 / 待应用 / 4.x 游离 / 未知游离）、表结构体检（缺失表 /
缺列 / 列定义漂移）、结论与处置建议、退出码（`0` = 可继续升级；`1` = 需人工介入）。

**账本认领的定位**：`upgrade_ledger` 命令保留作兼容（三方代码可能调用），但自 2026-10-29 基线
重建起，它对任何存量库都是 no-op，**不是升级步骤**，任何流程都不需要手工执行 `--apply`；
`post_upgrade` 首步会调用一次（行为不变，仅作兼容）。

> 说明：向量列（`ai_aiknowledgechunk.embedding_vector`）随 pgvector 扩展可选，
> 扩展缺失的库该列不存在属设计内降级（检索回退词频通道），不参与漂移判定。
> 列定义漂移检查只看模型声明为定长 `varchar(n)` 的列，且待应用迁移（`AlterField`）会改写的列
> 不计入（那是 `migrate` 的正常增量）。

两个命令同时被安装器升级流程调用（见 §六）；也可以在任意版本上单独执行。

## 四、标准升级流程（已是当前链 / 全新空库）

前置：`upgrade_check` 结论为 `up-to-date` / `needs-migrate`（`legacy-chain-reconcilable` 同此流程）。

1. **备份先行**：确认最近一次 `db-backup` 产出完好（或手动 `pg_dump` 一次）；
2. 读 Release Notes 的「升级注意」段落；
3. 拉取新版本并**先体检**：`python manage.py upgrade_check`；
4. 按 [deployment-upgrade.md §6.1](deployment-upgrade.md) 执行迁移与滚动重启
   （`python manage.py migrate` → 单实例迁移 → 重启 → healthz 四项全 `true`）；
5. 涉及新增菜单/权限点、文案或 API 前缀调整的版本，执行 `python manage.py post_upgrade`
   （API 前缀平移 `migrate_api_prefixes --apply` → 种子导入 → 语言包编译 → 缓存失效；安装器已自动调用）；
6. 验证：`python manage.py upgrade_check` 复跑应为 `up-to-date`；再做登录冒烟。

回滚以**备份恢复**为准（Django 迁移原则上不做反向回滚），见 [deployment-upgrade.md §6.2](deployment-upgrade.md)
与 [runbook.md](runbook.md) 的「migrate 卡住 / 恢复」条目。

### 升级后「有菜单、没有列」怎么办

5.x 的列表列由接口下发并按**字段权限**裁剪（fail-closed：没配置 = 零字段）。升级库常见两类原因：
老权限菜单没有「接口自身模型」绑定（`menu.model` 只绑了关联模型）；角色的字段白名单没覆盖该模型。

自本批改动起，`post_upgrade` 收尾会**自动**补「菜单→模型」绑定、按接口自身模型补齐白名单并清缓存
（只加不减，不动管理员已配置的裁剪）。仍无列时依次排查：

```bash
docker exec xadmin-server python manage.py post_upgrade    # 幂等；看输出是否补齐
docker exec xadmin-server python manage.py upgrade_check  # 结构是否 up-to-date
```

> 5.x 的菜单/字段权限**按角色**生效：**没有任何角色的账号**（4.x 里常见）升级后拿不到字段与菜单权限，
> 需要绑定角色（或用超管）。这是权限模型的语义变化，不是升级丢数据。

## 五、清库重建流程（6.0.0 旧链库 / 存量库统一升级路径）

> **6.0.0 升级口径（2026-12-22）**：4.x / 5.x 存量库升级到 6.0.0 统一使用本流程（含因表归属
> 迁包而不兼容旧表名 / 旧数据的 `ldap` / `ops_monitor` / `datamask`，见 ADR-113）。
>
> **语义边界**：迁移链重建按「大版本升级、不兼容老数据」口径执行——**数据不会自动迁移**。
> **重建 + 回灌不是无损迁移**：回灌（§七）只搬运组织、角色、用户、数据权限、系统与个人配置、
> 附件、公告、消息订阅、字段权限等核心数据；**审批流、动态表单、数据集 / 仪表盘 / 报表 / 大屏、
> 任务中心、开放平台配置（PAT / OAuth / Webhook）、AI 知识库与会话、聊天记录、登录与操作日志
> 不在搬运面内**。重建前须评估这部分数据的去留（原库备份保留，必要时人工迁移）。
> **重建不可逆，备份是唯一退路**。

1. **备份**：`pg_dump` 全库留档（保留到升级验收通过之后）；
2. **导出需要保留的业务数据**（可跳过——若确认数据可丢弃）：
   - 常用办法：`python manage.py dumpdata <app> --indent 2 > <app>.json` 按 app 导出；
   - 跨过五轮重建的表名/字段有差异，回灌时需按新结构核对（`loaddata` 只认当前模型结构）；
   - 只保关键业务（表单提交、审批实例、消息等）时，建议按 app 逐个评估，宁少勿滥；
   - 回灌工具的搬运面与自然键口径见 §七，超出面的数据只能人工迁移或保留备份；
3. **停服**：停止 web / worker 容器（避免写入）；
4. **重建库**：`DROP DATABASE` + `CREATE DATABASE`（或安装器的重装流程）；
5. **初始化**：`python manage.py migrate` → `python ops/init_data.py`（幂等；演示数据可加 `--with-demo`）；
6. **回灌**（可选）：按 §七 把核心数据导入（`legacy_import` 或业务导入模板）；
7. **收尾**：`python manage.py post_upgrade` → 重启容器 → `upgrade_check` 复跑应为 `up-to-date`；
8. **验收**：登录冒烟 + 关键业务抽查（表单提交、审批、通知）。

安装器部署可直接走其「备份 → 重装/升级」流程（内部即上述步骤的自动化版本）。

## 六、安装器集成

> **6.0.0 口径（2026-12-22）**：5.x / 4.x 存量库升级到 6.0.0 统一走 §五 + §七（备份 → 清库重建 →
> 回灌）；以下 `upgrade_check` → `legacy_align` 流程与 `verify_upgrade_version` 基线为 6.0.0 之前
> 版本的历史集成说明，不作为 6.0.0 存量库升级步骤（以发版通道的安装器脚本更新为准）。

安装器的升级流程（`7_upgrade.sh` → `perform_db_migrations`）在停服迁移前依次调用
`upgrade_check` →（切分前旧库按需 `legacy_align`）→ `migrate`，随后 `post_upgrade`：

- 结论 `up-to-date` / `needs-migrate` / `legacy-inplace-capable` / `legacy-chain-reconcilable`
  （退出码 0）：继续升级；
- 结论 `legacy-chain-pre-split` / `legacy-chain` / `schema-drift`（退出码 1）：**中止**并按结论打印
  指引（`legacy-chain` → 清库重建 + 回灌步骤与数据损失面；`legacy-chain-pre-split` → 阻断项清单）；
  需人工确认走 §五 / §七（或显式跳过预检，见安装器脚本内的环境变量开关）；
- 流程中还保留一次 `upgrade_ledger --apply` 调用，仅作兼容 no-op，不是升级步骤；
- 升级基线：`verify_upgrade_version` 要求当前版本 ≥ `v4.2.5`（更早版本需先清库重建）。

## 七、数据回灌（核心数据；不是无损迁移）

> **完整操作手册（逐步命令 / 验收清单 / 回滚 / 实测记录）见 [upgrade-4x-to-5x.md](upgrade-4x-to-5x.md)**；
> 本节只列要点。**回灌只覆盖下表的实体，其余数据不搬运**（见文末「不搬运」）。

四域切分前的旧库（表名 `system_userinfo` 等）与任何需要重建的库：新库由当前代码建出干净
结构，再用下面两条命令把核心业务数据搬过去。**关联一律按自然键**（`code` / `username` / `name`），
旧库的 UUID 不保留；菜单与权限点由种子（`load_init_json`）提供，不参与搬运。

```bash
# 1) 旧库导出：JSON + 附件目录
#    用独立脚本（只依赖数据库驱动，不依赖旧版本代码有没有这条命令）：
#    把新版本的 ops/legacy_export.py 拷到旧库容器/任意能连库的机器上执行
python ops/legacy_export.py --dsn "postgresql://server:pwd@postgresql:5432/xadmin" \
    --output /tmp/xadmin-legacy --media-root /data/xadmin-server/data/upload
#    --include users,depts 可只搬部分实体

# 2) 新库（已 migrate + init_data / load_init_json）回灌
python manage.py legacy_import --input /tmp/xadmin-legacy --dry-run   # 先空跑核对
python manage.py legacy_import --input /tmp/xadmin-legacy
```

> 同版本内也可以用 `manage.py legacy_export`（走模型、按当前结构导出）做工具链自检；
> **真实升级请用上面的独立脚本**——旧版本代码里没有 `legacy_export` 命令。

搬运范围：

| 实体 | 内容 | 关联键 |
|------|------|--------|
| `depts` | 部门树（含父子关系） | `code` |
| `roles` | 角色 + 菜单授权 | `code` / 菜单 `name` |
| `users` | 用户（含密码哈希、状态、加入时间、超级用户标记） | `username` |
| `data_permissions` | 数据权限规则 + 授权菜单 | `name` |
| `system_configs` | 系统配置键值 | `key` |
| `files` | 附件记录 + 物理文件 | `filename` + `filesize` |
| `notices` | 公告 + 目标（用户/部门/角色）+ 已读状态 | `title` |
| 个人配置 / 消息订阅 / 字段权限 | 用户个人偏好、通知渠道订阅、角色 × 菜单 × 字段白名单 | 自然键 + 菜单 `name` |

**不搬运**（重建后不保留，除非另行人工迁移）：登录与操作日志、导出记录、任务执行历史、临时文件，
以及**审批流定义与实例、动态表单定义与提交数据、数据集 / 仪表盘 / 报表 / 大屏、任务中心数据、
开放平台配置（PAT / OAuth / Webhook）、AI 知识库与会话、聊天室消息**。需要留档请保留数据库备份。
**密码哈希原样搬运**（PBKDF2 / argon2 都能继续验证）。

幂等：按自然键 upsert，重复执行只更新不重复建；同名记录若在回收站（软删）会被恢复。
引用缺失（例如角色绑定了当前种子中不存在的菜单）会计数并汇总告警而不中断导入，按清单核对即可。

回灌完成后：`python manage.py upgrade_check`（应为 `up-to-date`）→ 重启后端容器 →
登录冒烟 + 抽查组织 / 角色 / 用户 / 公告。

## 八、常见问题

| 现象 | 原因与处置 |
|------|-----------|
| 5.0.x（`v5.0.0` ~ `v5.0.2`）的库判 `legacy-inplace-capable` | 6.0.0 不兼容旧表名 / 旧数据，统一按 §五 + §七 备份、清库重建、回灌；§2.1 为 6.0.0 之前版本的历史口径，不使用 `legacy_align` 原地升级 |
| `migrate` 报 `Table ... already exists` | 库不是当前链（或上次迁移中途失败）。`upgrade_check` 判定为 `legacy-chain`/`schema-drift` 时按 §五 重建；`needs-migrate` 时检查是否有并发迁移实例 |
| `upgrade_check` 报 `legacy-inplace-capable` / `legacy-chain-pre-split` | 6.0.0 存量库统一按 §五 + §七 处理；`legacy-inplace-capable` 的 `legacy_align` 预演/`--apply` 仅为 6.0.0 之前版本的历史通道（§2.1 / §2.2）；`legacy-chain-pre-split` 先看阻断项，处理不了就按 §五 + §七 重建 + 回灌 |
| `upgrade_check` 报 `schema-drift` | 核对版本来源与结构变更：缺表 / 缺列 / 定长 varchar 长度与模型不符。旧版同名迁移的漂移库按 §五 清库重建 |
| `upgrade_ledger` 还有用吗 | 命令保留作兼容（三方代码可能调用），对任何存量库都是 no-op；**不是升级步骤**，升级不需要手工执行 `--apply` |
| 升级后部分页面 403 / 菜单缺失 | 权限点未灌库：`python manage.py post_upgrade` 后重启（与迁移链无关） |
| 升级后用户 / 文件 / 日志 / 任务接口 404 或 403 | 存量库未执行 API 前缀平移（四域已迁至 `/api/identity|file|audit|task/`）：`python manage.py migrate_api_prefixes --apply`（`post_upgrade` 已包含），并确认后端已重启加载新路由 |
| 中文界面回退英文 | 语言包未编译：`python manage.py compilemessages`（`post_upgrade` 已包含） |
| 能不能只升一部分（比如只升前端） | 前后端版本必须一致（发布 tag 门禁强校验）；数据库升级以 §二 判定为准，不支持跨链部分升级 |
