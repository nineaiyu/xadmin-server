# 存量库升级口径（6.0.0 起）

> **一句话结论**：**6.0.0 是大版本且不兼容旧表名 / 旧数据**（[ADR-113](../adr/ADR-113-source-plugin-model-ownership.md)）。
> `ldap` / `ops_monitor` / `datamask` 的模型与表已迁入官方源码插件包，表名切换为
> `ldap_ldapuserbinding` / `ops_monitor_monitor` / `ops_monitor_monitoralert` / `datamask_datamaskrule`；
> 6.0 不兼容 4.x / 5.x 的旧表名与旧迁移记录。**4.x / 5.x 或其他旧链库升级到 6.0.0 统一按「备份 →
> 清库重建 → 按需回灌」处理；仅全新空库或已处于 6.0 当前迁移链的库可直接 `migrate`**。
>
> 迁移链重建的历史背景见 [ADR-103](../adr/ADR-103-migration-baseline-rebuild-and-upgrade-paths.md) 与
> [RELEASE-6.0.0](../plans/RELEASE-6.0.0.md)；5.0 / 4.x 时期的原地对齐与账本工具（`legacy_align` /
> `upgrade_check` / `upgrade_ledger` / `legacy_export` / `legacy_import` 等）已从 6.0 代码中移除，
> 本文只描述当前可执行的升级流程。

## 一、适用范围

| 你的库 | 升级方式 | 入口 |
|--------|----------|------|
| 全新空库 | 直接 `migrate` → `post_upgrade`（或 `ops/init_data.py`） | §四 |
| 已处于 6.0 当前迁移链的 6.x 库 | 标准升级：换代码 / 镜像 → 单实例 `migrate` → `post_upgrade` | §四 / [deployment-upgrade.md](deployment-upgrade.md) |
| 4.x / 5.x 旧链库（含所有 5.0.0 ~ 5.1.1 存量库） | **不兼容旧表名 / 旧数据**：备份 → 清库重建 → 按需回灌 → 验收 | §三 |
| 结构异常 / 迁移中途失败的库 | 备份后清库重建（不要手工改 `django_migrations` 凑迁移） | §三 |

## 二、为什么旧库不能直接 `migrate`

6.0.0 收口时经历了迁移基线重建与官方包模型归属迁包：

- 各业务 app 与官方源码插件包各自收敛为单一初始基线（跨 app 循环依赖处为 `0001_initial` +
  `0002_initial`）；旧库里的 `django_migrations` 记录与当前代码链不再对应；
- `ldap` / `ops_monitor` / `datamask` 的模型、表、迁移与种子迁入官方源码插件包，表名变化且不做旧表兼容；
- 旧链的同名迁移即使被 Django 视为已应用，也不会按新基线重新建表，直接 `migrate` 会得到
  「记录看着对、结构不对」的库。

因此 6.0 不做旧库原地对齐、不保留旧数据回填逻辑；旧库统一重建。

## 三、旧库升级步骤（4.x / 5.x → 6.0.0）

> **重建不可逆，备份是唯一退路。** 重建 + 回灌**不是无损迁移**（见下方数据边界）。

### 3.1 备份

1. **数据库**：`pg_dump` 全库留档（保留到升级验收通过之后）；
2. **媒体与数据目录**：附件、头像等物理文件；
3. **配置文件**：`config.yml`（或安装器的 `config.txt`，含 `SECRET_KEY` / 数据库口令等）。

### 3.2 评估需要保留的数据（可选）

6.0 不提供跨版本专用回灌工具；如需保留业务数据，请按当前模型结构自行导出 / 人工迁移：

- 常用办法：`python manage.py dumpdata <app> --indent 2 > <app>.json` 按 app 导出；
- `loaddata` 只认当前模型结构，旧库字段 / 表名差异需要先转换；
- **不自动搬运 / 默认随清库丢失**：审批流定义与实例、动态表单定义与提交、数据集 / 仪表盘 /
  报表 / 大屏、任务中心数据、开放平台配置（PAT / OAuth / Webhook）、AI 知识库与会话、聊天记录、
  登录与操作日志等。需要留档请保留数据库备份或另行编写迁移脚本；
- 组织、角色、用户、数据权限、系统配置、附件、公告等核心数据也需自行按新结构导入，
  请先在测试库验证导入脚本。

### 3.3 清库重建

1. **停服**：停止 web / worker / beat 等写入进程；
2. **重建空库**：`DROP DATABASE` + `CREATE DATABASE`（或安装器的重装流程）；
3. **迁移**：`python manage.py migrate`；
4. **初始化**：`python ops/init_data.py`（幂等；演示数据可加 `--with-demo`）或按部署方式执行
   `load_init_json` + `post_upgrade`；
5. **回灌（可选）**：导入 3.2 中自行准备好的数据；
6. **收尾**：`python manage.py post_upgrade`；
7. **启动并验收**：重启后端与 worker → 健康检查 → 登录冒烟 + 关键业务抽查。

## 四、标准升级（当前迁移链 / 全新空库）

1. **备份先行**：数据库 + 媒体 + 配置；
2. 读 Release Notes 的「升级注意」；
3. 拉取新版本镜像或代码（`docker compose pull` / `git pull` + 重建）；
4. 按 [deployment-upgrade.md §6.1](deployment-upgrade.md) 执行单实例 `migrate`
   （`python manage.py migrate`；多副本时由一次性 `migrate` 服务执行，web 侧 `AUTO_MIGRATE=false`）；
5. 执行 `python manage.py post_upgrade`（幂等：内置种子 `load_init_json` → `compilemessages` →
   失效配置缓存 → 权限点缺口扫描 / 字段白名单补齐）；
6. 重启服务并验收：`GET /api/common/api/health` 各项为 `true`，登录、菜单加载、列表页与导入导出冒烟。

回滚以**备份恢复**为准（Django 迁移原则上不做反向回滚），步骤见
[deployment-upgrade.md §6.2](deployment-upgrade.md) 与 [runbook.md](runbook.md)。

## 五、安装器集成

- 安装器 `7_upgrade.sh` 的升级基线：`verify_upgrade_version` 要求当前版本 ≥ `v4.2.5`
  （更早版本需先清库重建）；
- 目标版本 ≥ `6.0.0` 且当前版本 < `6.0.0` 时，安装器会在版本门禁直接阻断并提示按 §三
  「备份 → 清库重建 → 按需回灌」处理；
- 6.x 内部的升级流程：预检（磁盘 / 健康 / 备份目录 / 版本门槛）→ 加载镜像 → 数据库与配置备份 →
  PostgreSQL 数据目录大版本迁移（按需）→ `migrate` → `post_upgrade` → 启动并做健康校验 →
  可选清理旧镜像。安装器不再调用 `upgrade_check` / `legacy_align` / `upgrade_ledger` 等旧迁移工具。

## 六、常见问题

| 现象 | 原因与处置 |
|------|-----------|
| 旧库直接 `migrate` 报 `Table ... already exists` 或结构异常 | 6.0 不兼容旧表名 / 旧数据：按 §三备份 → 清库重建 → 按需回灌 |
| 升级后部分页面 403 / 菜单缺失 | 权限点未灌库：`python manage.py post_upgrade` 后重启后端 |
| 升级后「有菜单、没有列」 | 字段白名单缺口：`post_upgrade` 会自动补齐并清元数据缓存；仍异常时重跑 `post_upgrade` 并检查角色配置 |
| 中文界面回退英文 | 语言包未编译：`python manage.py compilemessages`（`post_upgrade` 已包含） |
| 能不能只升一部分（比如只升前端） | 前后端版本必须一致（发布 tag 门禁强校验），不支持跨链部分升级 |
| 升级后 PG 容器反复重启，日志报 `database files are incompatible` | 旧 PG 数据目录与大版本镜像不兼容：先导出 / 初始化新目录 / 恢复（见 [deployment-upgrade.md](deployment-upgrade.md) 的 PostgreSQL 段） |
| 旧版本升级工具去哪了 | 6.0 已移除 `upgrade_check` / `legacy_align` / `upgrade_ledger` / `legacy_export` / `legacy_import` 等旧升级链工具；当前口径以本文为准 |
