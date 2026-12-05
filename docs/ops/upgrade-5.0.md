# 升级到 5.0（4.x → 5.0 升级指南）

> **历史指南说明**：本文描述 5.0 发布时的迁移链与升级步骤（含当时的**账本认领**）。当前代码基线
> （2026-10-29）把各业务 app 的基线迁移**按原文件名原地重写**：5.0.0 ~ 5.0.2 的库与当前基线存在
> 可枚举差异，自 2026-12-05 起由对齐器**原地升级**（体检判 `legacy-inplace-capable`）；
> `upgrade_ledger --apply` 自重建起对任何存量库都是 no-op，**不再是升级步骤**。当前口径以
> [upgrade-stock.md](upgrade-stock.md) §2.1 / §2.3 与
> [ADR-103](../adr/ADR-103-migration-baseline-rebuild-and-upgrade-paths.md) 为准。

> **一句话结论**：**四域切分之后**的 4.x 库（表名为 `identity_userinfo` / `file_uploadfile` /
> `audit_operationlog` 等，含 5.0.0 ~ 5.0.2 建出的库）与当前基线不再逐行等价，但差异可自动对齐：
> 体检判 `legacy-inplace-capable` 时用 `legacy_align` 原地升级（补列 / 删改旧对象 / 账本重写，
> [upgrade-stock.md](upgrade-stock.md) §2.1）。**四域切分之前**的库（表名仍是 `system_userinfo`
> 等）判 `legacy-inplace-capable` 时原地升级，否则清库重建 + 回灌——逐步命令与验收清单见
> [upgrade-4x-to-5x.md](upgrade-4x-to-5x.md)。
>
> 判据一次说清：**升级前先跑** `python manage.py upgrade_check`，按它的结论与退出码行事即可。
>
> ⚠️ 重建 + 回灌**不是无损迁移**：只搬运组织、角色、用户、数据权限、系统与个人配置、附件、公告、
> 消息订阅、字段权限；审批流、动态表单、数据集 / 仪表盘 / 报表 / 大屏、任务中心、开放平台配置
> （PAT / OAuth / Webhook）、AI 知识库与会话、聊天记录、登录与操作日志不在搬运面内。

## 一、5.0 的关键变化

| 变化 | 说明 | 对升级的影响 |
|------|------|--------------|
| **迁移链合并** | 全部业务 app 的分散迁移收敛为初始迁移（每 app `0001_initial`，跨 app 循环依赖处为 `0001_initial` + `0002_initial`），发布当时与四域切分后的 4.x 链逐行等价（`pg_dump --schema-only` 归一化比对）；四域切分之前（`system_*` 表名）的库不等价 | 发布当时等价链可认领账本；**该等价关系已被 2026-10-29 的同名重建打破**，见页首说明 |
| **迁移账本认领（历史能力，已退居兼容）** | 5.0 新增 `manage.py upgrade_ledger`（`--apply` 认领）+ `upgrade_check` 新增 `legacy-chain-reconcilable` 判定 | 自基线重建起对任何存量库为 no-op、**不是升级步骤**；判定仅作兼容保留 |
| **演示模式** | 演示账号 `admin/admin123` 挂「演示模式」角色（破坏性写操作已裁剪）；安装器支持 `WITH_DEMO_DATA=1` 一键灌演示数据 | 体验/演示环境用；生产环境不启用 |
| **版本号口径** | 平台版本 `server/const.py` 与 `xadmin-client/package.json` 同步为 `5.0.0`（发布 tag 门禁三方校验） | 前后端必须同批发布 |
| 其余功能变更 | 见 [CHANGELOG.md](../../CHANGELOG.md) 与各 ADR | 升级后执行 `post_upgrade` 即可（幂等） |

> **为什么当时可以认领、现在不行**：5.0 的合并链只改变「迁移文件的组织方式」，不改变表结构，
> 因此发布当时对结构等价的库只需认领账本。2026-10-29 的第五轮重建把同名基线迁移**原地重写**
> （列定义与新增表 / 列都变了）——Django 按迁移名判定「已应用」，旧库里重写后的迁移永远不会执行，
> 结构停旧且 `migrate` 不报错。判定口径与处置见
> [upgrade-stock.md](upgrade-stock.md) §2.1 与 [ADR-103](../adr/ADR-103-migration-baseline-rebuild-and-upgrade-paths.md)。

## 二、升级前检查清单

```bash
# 1. 备份（升级唯一退路）
bash ops/db_backup.sh          # 或安装器：./xadmin.sh backup_db

# 2. 体检：确认当前库的判定
docker exec -i xadmin-server python manage.py upgrade_check        # 旧版本执行也可
#   或本机源码形态：python manage.py upgrade_check

# 3. 记录当前版本号，便于回滚
docker exec -i xadmin-server python manage.py shell -c "from server.const import VERSION; print(VERSION)"
```

| `upgrade_check` 结论 | 退出码 | 含义 | 下一步 |
|----------------------|--------|------|--------|
| `up-to-date` | 0 | 已是当前链 | 直接升级（`migrate` 无动作） |
| `needs-migrate` | 0 | 有未应用迁移（含全新空库） | 常规 `migrate` → `post_upgrade` |
| `legacy-inplace-capable` | 0 | 四域切分之前的旧库，结构差异可自动对齐 | 原地升级（[upgrade-4x-to-5x.md](upgrade-4x-to-5x.md) §零） |
| `legacy-chain-reconcilable` | 0 | 仅作兼容保留（链名不对应任何已发布版本） | 按标准流程升级；无需手工认领 |
| `schema-drift` | 1 | 缺表 / 缺列 / 定长 varchar 长度与模型不符 | 人工排查后清库重建（[upgrade-stock.md §五](upgrade-stock.md)、§七） |
| `legacy-inplace-capable` | 0 | 旧链库（切分前 4.x 或 5.0.x 同名重写前），结构差异可自动对齐 | `legacy_align` 预演 → `--apply` → 复检 → `migrate`（§2.1 / §2.2） |
| `legacy-chain` | 1 | 存在不在当前链中的迁移记录，且无法自动对齐（未知 app / 阻断项） | 清库重建 + 回灌（有数据损失面） |
| `legacy-chain-pre-split` | 1 | 四域切分之前的库，且存在阻断项 | 处理阻断项，或清库重建 + 回灌 |

## 三、升级步骤（当前口径）

### 3.1 安装器（推荐）

```bash
cd /path/to/xadmin-installer          # 安装器脚本目录
./xadmin.sh upgrade vX.Y.Z
```

安装器会自动完成：升级前体检（按结论分流，退出码 1 即中止并打印指引）→ 备份数据库与配置 →
`migrate` → `post_upgrade`（API 前缀平移 / 种子导入 / 语言包编译 / 缓存失效）→ 清理旧镜像。
5.0 发布时的链路里还有一步「迁移账本认领」，**已退役**（对任何存量库为 no-op）。
升级基线校验：当前版本需 ≥ `v4.2.5`，更早版本会直接中止并提示清库重建路径。

### 3.2 docker compose（手工）

```bash
# 1. 拉取/加载目标版本镜像（或更新源码后重建）
docker compose pull

# 2. 停服（避免迁移期间写入）
docker compose stop server celery-worker celery-heavy celery-beat

# 3. 执行迁移（按 upgrade_check 的结论：needs-migrate 为真迁移；已当前链则为 No migrations to apply）
docker compose run --rm server python manage.py migrate

# 4. 升级后补全（种子 / 语言包 / API 前缀平移 / 缓存）
docker compose run --rm server python manage.py post_upgrade

# 5. 起服并验证
docker compose up -d
```

### 3.3 本机源码形态

```bash
source .venv/bin/activate
python manage.py migrate                  # 1. 迁移（结论为 needs-migrate 时）
python manage.py post_upgrade             # 2. 补全种子/文案/缓存
```

> 前端需同步发布对应版本构建产物（`pnpm build` 后部署 `dist`）；前后端版本必须一致。

## 四、验证清单

| 检查项 | 命令 / 位置 | 期望 |
|--------|-------------|------|
| 迁移对账 | `python manage.py upgrade_check` | `up-to-date` |
| 权限点完整性 | `python manage.py sync_menu_permissions --dry-run` | `缺口 0 条` |
| 健康检查 | `GET /api/common/api/health` | 各项 `true` |
| 登录冒烟 | 浏览器登录 → 菜单加载 → 任一列表页 → 一次导入导出 | 无 403/404/500 |

## 五、回滚

1. 停服：`docker compose stop`（或 `./xadmin.sh stop`）；
2. 恢复数据库：`bash ops/db_restore.sh <备份文件>`（安装器：`./xadmin.sh restore_db <文件>`）；
3. 镜像/版本回退：把 compose 的镜像 tag 固定回旧版本（或 `static.env` 回退版本后重新加载镜像）；
4. 起服验证。

> 回滚的实质是「回到旧版本代码 + 旧数据」，以备份恢复为准；Django 迁移原则上不做反向回滚。
> 详见 [deployment-upgrade.md §6.2](deployment-upgrade.md)。

## 六、常见问题

| 现象 | 原因与处置 |
|------|-----------|
| `migrate` 输出 `No migrations to apply` | 正常：库已是当前链（`upgrade_check` = `up-to-date`），无需 DDL |
| 升级后容器反复重启，日志报 `captcha.E002` | 新版本要求 `CAPTCHA_TICKET_SECRET`（`DEBUG=false` 缺失即拒启）：源码部署重跑 `ops/init_config.sh`；安装器升级会自动补齐（旧 `config.txt` 也可再执行 `./xadmin.sh reconfig`） |
| `upgrade_check` 报 `legacy-inplace-capable`（5.0.0 ~ 5.0.2 的库） | 正常：同名基线迁移被原地重写，差异可自动对齐——`legacy_align` 预演 → `--apply` → 复检 → `migrate`（[upgrade-stock.md](upgrade-stock.md) §2.1；数据保留） |
| `upgrade_ledger` 还有用吗 | 命令保留作兼容（三方代码可能调用），对任何存量库都是 no-op；**不是升级步骤** |
| 升级后新入口 403 / 菜单缺失 | `python manage.py post_upgrade`（灌种子 + 清缓存）后重启后端 |
| 中文界面回退英文 | `python manage.py compilemessages`（`post_upgrade` 已包含） |
| 升级后用户/文件/日志/任务接口 404 | 存量库未做 API 前缀平移：`python manage.py migrate_api_prefixes --apply`（`post_upgrade` 已包含） |
| `upgrade_check` 报 `legacy-chain-pre-split` | 库停留在四域切分之前（`system_userinfo` 等旧表名）且有阻断项：先看阻断项；处理不了按 [upgrade-stock.md](upgrade-stock.md) §五、§七 清库重建 + 回灌 |
| 升级后 PG 容器反复重启、日志报 `database files are incompatible` | 4.x 的 PG 数据目录是 16，而 5.0 起镜像为 `pgvector:pg17`（大版本不兼容）：先用旧镜像 `pg_dump`，再用 pg17 初始化新目录并 `pg_restore`（见 [deployment-upgrade.md](deployment-upgrade.md) 的「PostgreSQL 大版本」段） |
| 想验证「没漏东西」 | `upgrade_check` = `up-to-date` 且 `sync_menu_permissions --dry-run` 缺口 0，即为完整 |
