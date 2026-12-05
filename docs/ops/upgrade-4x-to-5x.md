# 4.x → 5.x 存量升级操作手册（切分前旧库原地升级优先，清库重建 + 回灌兜底）

> **一句话**：5.0 起按域切分了表名（用户 / 文件 / 日志 / 任务分别落到 `identity_*` /
> `file_*` / `audit_*` / `task_*`）。**四域切分之前**的库（表名仍是 `system_userinfo` 等）
> 在体检判 `legacy-inplace-capable` 时**原地升级**（本文 §零）；判 `legacy-chain-pre-split`
> 或结构已被人为破坏时走**备份 → 清库重建 → `legacy_export` / `legacy_import` 回灌 → 验收**（§一以下）。
>
> **5.0.0 ~ 5.0.2 的库同样支持原地升级**（同名基线迁移被原地重写，结构差异可枚举并对齐）：体检判
> `legacy-inplace-capable` 后用 §零 的同一链路处理；清库重建 + 回灌仅作逃生舱（**有数据损失面**，§八）。
> 判据统一以 `python manage.py upgrade_check` 的结论与退出码为准
> （详见 [upgrade-stock.md](upgrade-stock.md) §2.3、[ADR-103](../adr/ADR-103-migration-baseline-rebuild-and-upgrade-paths.md)）。
> 账本认领（`upgrade_ledger --apply`）自基线重建起不再是任何存量库的升级路径，本文不含该步骤。

> **切分前的旧库支持「原地升级」（推荐，前提是判定成立）。**
> 数据、主键、附件、二开表都保留，不需要清库重建；PG 16 → 17 由安装器自动完成。
> 本文的「清库重建 + 回灌」是**兜底路径**（原地升级被判阻断、或结构已被人为破坏时使用）。

## 零、原地升级（四域切分前的旧库；以 `legacy-inplace-capable` 为前提，已在真实 4.2.5 库验证）


### 0.1 一键升级（标准安装器部署）

```bash
# 前提：旧版 4.2.5 在跑（xadmin.sh status 全 healthy），以 root 登录服务器

# 1) 准备目标版本的安装器（发布包解压即可；原地升级能力自 5.0.1+ 的本批改动起）
cd /opt && ls xa-installer-5x/static.env           # 确认 VERSION=5.0.1、REGISTRY 指向可用镜像源

# 2) 升级前体检（只读）：结论必须是 legacy-inplace-capable
cd /opt/xa-installer-5x
docker run --rm --network xadmin_net \
  --env-file /opt/xadmin/config/config.txt \
  -e ALLOWED_HOSTS='["<本机IP>","127.0.0.1"]' \
  --entrypoint python registry.cn-beijing.aliyuncs.com/nineaiyu/xadmin-server:5.0.1 \
  -c "import os,sys; sys.path.insert(0,'/data/xadmin-server'); os.chdir('/data/xadmin-server'); \
      os.environ.setdefault('DJANGO_SETTINGS_MODULE','server.settings'); import django; django.setup(); \
      from django.core.management import call_command; call_command('upgrade_check', tag='v4.2.5')"

# 3) 备份（安装器第 3/4 步也会自动备份，这一步是双保险）
docker exec xadmin-postgresql pg_dump -U postgres -Fc -f /tmp/pre.dump xadmin
docker cp xadmin-postgresql:/tmp/pre.dump /root/xa-pre-$(date +%F).dump
cp /opt/xadmin/config/config.txt /root/xa-config-$(date +%F).conf

# 4) 一键升级（无人值守：判定 → 预演 → 执行（含账本重写）→ 复检 → migrate → post_upgrade）
INPLACE_ALIGN=1 ./xadmin.sh upgrade 5.0.1

# 5) 启动与验收
./xadmin.sh start
docker exec xadmin-server python manage.py upgrade_check      # 期望：up-to-date
docker ps --format '{{.Names}}\t{{.Status}}'                  # 期望：5 个 healthy
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1/    # 期望：200
```

### 0.2 手工分步（非安装器部署 / 需要逐步确认时）

```bash
# 全部命令都在 5.x 的 server 容器内执行（容器内才有 5.x 的模型与命令）
./xadmin.sh stop                      # 停旧版（安装器会自动做 PG 16→17 的数据目录迁移）

# 预演（只读，先看计划）
docker exec -i xadmin-server python manage.py legacy_align --tag v4.2.5
# 执行（表改名 / 补列 / 补表 / 内容类型与存量引用重指 / 账本重写；单事务）
docker exec -i xadmin-server python manage.py legacy_align --tag v4.2.5 --apply

python manage.py migrate                  # 期望：No migrations to apply（结构已对齐）
python manage.py post_upgrade             # 种子 / 语言包 / 缓存 / 字段白名单自动补齐
```

### 0.3 验收清单（原地升级）

| 项 | 期望 |
|---|---|
| `upgrade_check` | `up-to-date`（0 待应用 / 0 游离 / 缺表 0 / 缺列 0） |
| 容器 | web / server / celery / postgresql / redis 全 healthy，首页 200 |
| 数据 | 用户/部门/角色/公告/附件/日志行数与升级前一致（主键、UUID、密码哈希不变） |
| 二开表 | 行数与关联不变，外键自动指向新表名（`identity_*` / `file_uploadfile`） |
| 页面 | 用**非超管**账号逐页检查：列表有列、数据正常（见 §十 常见问题「有菜单没有列」） |
| 账本 | `系统 app 记录 == 当前链`；三方 app 记录保持原样 |

### 0.4 回滚

1. 停服：`./xadmin.sh stop`；2. 还原数据库：`bash scripts/6_db_restore.sh`（或 `pg_restore` 本文 0.1 的 dump）；
3. 还原配置：`cp <备份的 config> /opt/xadmin/config/config.txt`；4. 把 `static.env` 的 `VERSION` 改回旧版本并重新加载镜像后 `./xadmin.sh start`。

## 一、适用范围（清库重建 + 回灌 = 兜底路径）

| 场景 | 是否适用本文 |
|------|--------------|
| 4.2.5 及更早（`system_userinfo` 等旧表名）升级到 5.x | ✅ 先看 §零（原地升级）；判 `legacy-chain-pre-split` 时按本文重建 + 回灌 |
| 5.0.0 ~ 5.0.2 的库 | ✅ 先看 §零（原地升级，`legacy-inplace-capable`）；判 `legacy-chain` 时按本文重建 + 回灌 |
| 当前基线建出的库 | ❌ 走 [deployment-upgrade.md](deployment-upgrade.md) §6（标准升级） |

**代价先说清**：库是**重建**的——自增主键、UUID、`created_time` 等由新库重新生成；回灌只搬运
§八 列出的**核心数据**（组织、账号、权限、配置、附件、公告、字段权限、消息订阅）。**回灌不是
无损迁移**：审批流、动态表单、数据集 / 仪表盘 / 报表 / 大屏、任务中心、开放平台配置
（PAT / OAuth / Webhook）、AI 知识库与会话、聊天记录、登录与操作日志都不在搬运面内，
重建前须评估这部分数据的去留（原库备份保留，必要时人工迁移）。

## 二、升级前准备

1. **停机**：`./xadmin.sh stop`（安装器形态）或 `docker compose stop server celery-worker
   celery-heavy celery-beat`（compose 形态）。
2. **备份三件套**（回滚唯一退路）：

   ```bash
   # ① 数据库
   pg_dump -U <DB_USER> -d <DB_DATABASE> | gzip > backup-$(date +%F_%H%M).sql.gz
   # ② 媒体与数据目录（附件物理文件在里面）
   tar czf data-$(date +%F_%H%M).tar.gz -C <VOLUME_DIR>/server data
   # ③ 配置文件（SECRET_KEY / 数据库口令）
   cp <CONFIG_FILE> config-backup-$(date +%F_%H%M).conf
   ```

3. **确认判定**（在旧库上执行）：`python manage.py upgrade_check`
   - `legacy-chain-pre-split` → 继续本文；
   - 其他结论 → 按 `upgrade-stock.md` 对应处置。

## 三、导出（在旧库环境执行）

导出走**独立脚本** `ops/legacy_export.py`（只依赖 `psycopg` / `psycopg2`，不依赖旧版本代码
里有没有这条命令）：把新版本仓库里的该文件拷到旧库容器或任意能连库的机器上执行。

```bash
python ops/legacy_export.py \
    --dsn "postgresql://<DB_USER>:<DB_PASSWORD>@<DB_HOST>:5432/<DB_DATABASE>" \
    --output /tmp/xadmin-legacy \
    --media-root <VOLUME_DIR>/server/data/upload      # 附件根目录（容器内一般 /data/xadmin-server/data/upload）
```

- `--include users,depts`：只导出部分实体（默认全部）；
- 产物：`export.json`（业务数据）+ `files/`（附件与用户头像等物理文件，按原存储路径组织）；
- 末尾会打印每个实体的行数与附件拷贝/缺失数量。**附件缺失只导出记录**（导入侧会跳过该记录）。

> 同版本自检可以用 `python manage.py legacy_export --output <dir>`（走模型、按当前结构导出），
> 真实升级请用上面的独立脚本。

## 四、清库重建（新库）

```bash
# 1) 建全新库（示例：PostgreSQL）
psql -U <DB_USER> -c "drop database if exists <DB_DATABASE>;" -c "create database <DB_DATABASE>;"

# 2) 迁移
python manage.py migrate

# 3) 先建超级管理员，再灌种子（种子文件引用了 creator_id=1，空库直接灌会外键失败）
python manage.py shell -c "from identity.models import UserInfo; u,_=UserInfo.objects.get_or_create(username='xadmin'); u.is_superuser=True; u.is_staff=True; u.set_password('<新密码>'); u.save()"
python manage.py load_init_json            # 菜单 / 权限点 / 内置角色 / 字典 / 系统配置
python manage.py post_upgrade              # 幂等补全（种子收尾 / 语言包 / 缓存）
```

容器形态把上述命令换成 `docker exec -i xadmin-server python manage.py <命令>`。

> **PG 大版本**：4.x 的 PG 数据目录是 16，5.0 起镜像是 `pgvector:pg17`，需先按
> [deployment-upgrade.md](deployment-upgrade.md) 的「PostgreSQL 大版本」段用
> `pg_dump` / `pg_restore` 跨版本迁移数据目录（安装器升级流程已内置该步骤）。

## 五、回灌（在新库执行）

```bash
python manage.py legacy_import --input /tmp/xadmin-legacy --dry-run   # 先空跑核对
python manage.py legacy_import --input /tmp/xadmin-legacy
```

- **幂等**：按自然键 upsert，重复执行只更新不重复建；同名记录若在回收站（软删）会被恢复；
- **引用缺失会告警不中断**：例如旧库角色绑定了新库种子中已不存在的权限点，会按
  `roles.menu=<权限码>: N` 列出（多为跨版本权限点调整），核对后可忽略；
- **单实体失败只跳过该实体**（其余实体与收尾步骤照常执行），错误在末尾统一列出；
- `--include` 可只导入部分实体。

## 六、验收清单

| # | 检查项 | 命令 / 位置 | 期望 |
|---|--------|-------------|------|
| 1 | 迁移与账本 | `python manage.py upgrade_check` | `up-to-date`（无待应用 / 无游离记录） |
| 2 | 权限点缺口 | `python manage.py sync_menu_permissions --dry-run` | 缺口 0 |
| 3 | 组织与账号 | 用户 / 部门 / 角色列表页 | 层级、数量、禁用状态与旧库一致 |
| 4 | 角色授权 | 角色管理 → 菜单授权 | 授权项数量与旧库一致 |
| 5 | 数据权限 | 用户 / 部门的「数据权限」 | 规则（rules）内容一致 |
| 6 | 系统配置 | 系统管理 → 系统配置 | 自定义配置键值一致 |
| 7 | 个人配置 | 对应账号登录后看个人偏好 | 与旧库一致 |
| 8 | 附件 | 文件管理 + 下载 | 记录与物理文件可下载（缺失文件已在导入时告警） |
| 9 | 公告 | 我的通知 | 公告正文、目标（用户/部门/角色）、已读状态、附件一致 |
| 10 | 登录 | 用**旧密码**登录 | 成功（密码哈希原样搬运） |
| 11 | 健康检查 | `GET /api/common/api/health` | `status` / `db_status` / `redis_status` / `storage_status` 为 `true`（未起 worker 时 `celery_status` 为 false 属正常；首次请求较慢，超时给足 10s） |
| 12 | 冒烟 | 登录 → 菜单 → 列表页 → 导入导出 | 无 403/404/500 |

## 七、回滚

1. 停服；
2. 恢复数据库：`psql -U <DB_USER> -d <DB_DATABASE> < backup-*.sql.gz`（或安装器 `restore_db`）；
3. 恢复媒体目录与配置（`tar xzf data-*.tar.gz` / `cp config-backup-*.conf <CONFIG_FILE>`）；
4. 镜像 / 版本回退到升级前，起服验证。

## 八、搬运范围

| 搬运 | 不搬运 |
|------|--------|
| 部门（含层级 / 停用 / 部门角色与数据权限） | 登录日志、操作日志 |
| 角色（含停用）与其菜单授权 | 导出记录、任务执行历史 |
| 用户（含密码哈希、状态、加入时间、超管标记、多角色、数据权限、头像） | 临时文件（`is_tmp`）与上传分片 |
| 数据权限（rules JSON）、系统配置（JSON 与标量）、用户个人配置 | 会话 / 令牌 / 缓存 |
| 系统设置（`Setting`）；**加密项只搬元信息**，取值需重新填写 | 菜单与权限点（由 `load_init_json` 种子提供） |
| 字段权限（角色 × 菜单 × 字段树）、用户 / 系统消息订阅 | 性能监控、验证码等临时数据 |
| 附件记录与物理文件 | 二开 app 的表默认不搬（用 `--extra-tables auto` 整表搬运，见文末附录） |
| 公告（正文 / 目标用户·部门·角色 / 附件 / 已读状态） | |

> **不搬运（重建后不保留）**：登录与操作日志、导出记录、任务执行历史、临时文件与上传分片、
> 会话 / 令牌 / 缓存、菜单与权限点（由种子提供）、性能监控与验证码等临时数据，以及
> **审批流定义与实例、动态表单定义与提交数据、数据集 / 仪表盘 / 报表 / 大屏、任务中心数据、
> 开放平台配置（PAT / OAuth / Webhook）、AI 知识库与会话、聊天室消息**。这部分数据如需保留，
> 只能保留原库备份或人工迁移——**回灌不是无损迁移**。

## 九、实测记录

### 9.1 原地升级（2026-10-17，测试服 CentOS 7 / Docker 27，真实 4.2.5 库）

- 输入：827 用户 / 156556 条登录日志 / 9873 公告 + 9826 已读 / 18 部门 / 9 角色 / 3 本二开书（含 `demo_book*` 4 张表）
- 一条命令 `INPLACE_ALIGN=1 ./xadmin.sh upgrade 5.0.1`，**约 2 分钟**跑完（镜像已预拉时）
- 结构：改名 14 张 / 建表 70 / 补列 172 / 补索引 56 / 补约束 16；复检残留 0；`migrate` = No migrations to apply
- PG：16.8 → 17.11（导出 → 归档旧目录 → 初始化 → 恢复，自动完成）
- 数据：逐表行数与关键哈希零差异（登录日志 156556 → 156556，0 行改动；用户仅 1 行密码哈希在登录时升级为 argon2）
- 收尾自动完成：权限菜单补模型绑定 318 个、字段白名单补齐 570 个、清缓存；`admin`（非超管）逐页恢复有列（公告 16 / 已读 6 / 用户 25 / 部门 14 / 角色 11）
- 人工复核项：`identity_userinfo.mode_type`、`identity_deptinfo.mode_type`（旧列，保留不删，不影响运行）

### 9.2 清库重建 + 回灌（2026-10-17，虚拟机 CentOS 7 / Docker 24）

| 项 | 结果 |
|----|------|
| 旧库规模 | 10 部门（含停用）/ 7 角色（含停用）/ 11 用户（含禁用与超管）/ 13 数据权限 / 8 系统配置 / 2 个人配置 / 4 附件 / 3 公告 / 5 条日志 |
| 导出 | `export.json` + 附件 2 个（另 2 条记录物理文件缺失，按设计只导出记录） |
| 重建 + 回灌 | 用户 10 新建、部门 6 新建、角色 3 新建、个人配置 2、公告 3、公告附件关联与已读齐全 |
| 关联校验 | 用户→部门→角色→数据权限逐条一致（含多层部门 `D111→D110→D100`、双角色、禁用角色）；角色菜单授权 14 / 5 / 2 与旧库一致 |
| 登录 | 用旧库密码（PBKDF2 哈希）在新库登录成功 |
| 幂等 | 复跑全部为「更新」，无重复行 |
| 账本 | `upgrade_check` = `up-to-date`（86 迁移 / 0 待应用 / 0 游离）；`sync_menu_permissions --dry-run` 缺口 0 |
| 服务冒烟 | 5.0 应用（gunicorn 4 worker）连重建库启动，`/api/common/api/health`：`status` / `db_status` / `redis_status` / `storage_status` 全 `true`（`celery_status=false`，未起 worker） |
| 引用缺失 | 16 处：附件物理文件缺失（旧库文件已丢失）+ 旧库角色绑定的权限点在新库已调整（预期，核对后忽略） |
| 补齐说明 | 本轮并补「系统设置 / 字段权限 / 用户·系统消息订阅」三类实体的搬运（含加密设置的特殊处置），守护测试增至 20 例 |

## 附：做过二次开发（自定义 app / 自定义字段）的升级

框架自带的数据按前文回灌即可；**二开部分**按下表处理：

| 你的改动 | 处理方式 |
|----------|----------|
| 自己写的 app（自带模型与迁移） | 导出时加 `--extra-tables auto`（自动识别非框架表），导入时**整表原样写回**（保留主键） |
| 指向框架对象的外键（`user_id` / `dept_id` / `role_id` 等） | **无需处理**：回灌沿用旧库主键（`UserInfo` 自增、部门/角色 UUID），外键值与外部系统保存的 ID 都保持有效 |
| 在框架模型上新增的字段 | 需要你自己的迁移处理：5.0 把 `system` 域拆成了 `identity` / `file` / `audit` / `task`，原迁移里的 `app_label` 与表名要一起改（如 `system.UserInfo` → `identity.UserInfo`、`system_userinfo` → `identity_userinfo`） |
| 二开表里的文件字段 | 当前工具只搬框架附件（`UploadFile`）的物理文件；二开表的文件请手工同步媒体目录 |
| 改了框架自带的 app 名 / 表名 | 属于深度定制：表名对不上时导入会**告警跳过**（不会写错数据），需要你自行扩展映射 |

用法（导出侧）：

```bash
python ops/legacy_export.py --dsn "postgresql://..." --output /tmp/xadmin-legacy \
    --media-root <VOLUME_DIR>/server/data/upload --extra-tables auto
```

> `--extra-tables auto` 会列出识别到的二开表；也可以显式写表名（逗号分隔）。
> 导入侧（`manage.py legacy_import`）自动处理 `export.json` 里的 `extra_tables` 段：
> 目标库存在同名表就整表写回（主键相同的行跳过），不存在则告警跳过。
>
> 回灌结束会**自动重置自增序列**（按原值写入主键后必须把序列推到最大值，否则新建记录会撞主键）。


## 十、常见问题

| 现象 | 原因与处置 |
|------|-----------|
| `upgrade_check` 报 `legacy-chain-pre-split` | 预期：库停留在四域切分之前且存在阻断项，先看 §零 的阻断项；处理不了按本文重建 + 回灌 |
| `upgrade_check` 报 `legacy-inplace-capable`（5.0.0 ~ 5.0.2 的库） | 正常：同名基线迁移被原地重写，差异可自动对齐——按 §零 预演 → `--apply` → 复检 → `migrate`（数据保留） |
| `upgrade_check` 报 `legacy-chain` | 库无法自动对齐（游离记录来自未知 app / 阻断项）：备份 → 清库重建 → 回灌（本文 §一以下；数据损失面见 §八） |
| 导入后提示 `files.missing=...` | 旧库里该附件的物理文件已丢失（记录存在、文件不在），已跳过该记录；不影响其他数据 |
| 导入后提示 `roles.menu=xxx: N` | 旧库角色绑定的权限点在新库种子中已调整/移除，属跨版本正常差异；如需保留请在角色管理重新勾选 |
| 用旧密码登录失败 | 确认导出包含 `users` 实体且回灌时未手工改过密码；哈希原样搬运，PBKDF2 / argon2 都支持 |
| 回灌提示「加密设置 N 项未搬运取值」 | 密文由旧库 `SECRET_KEY` 签发，换库后解密失败属预期：记录已建（含分类/开关），取值请在设置页重新填写 |
| 回灌后数据都在，但 ID / 时间戳变了 | 预期：库是重建的，主键与时间戳由新库生成；请按业务自然键（用户名 / 部门编码 / 角色编码）核对 |
| 想要「真·原地升级」（保留原 UUID 与时间戳） | 已交付：**四域切分前的旧库**与 **5.0.0 ~ 5.0.2 的库**都适用（体检须判 `legacy-inplace-capable`）：同库结构对齐（表重命名 / 补列 / 删旧对象 / 安全扩宽 / 权限与存量串重指 / 账本重写）替代清库重建，决策见 [ADR-094](../adr/ADR-094-inplace-upgrade-for-legacy-libraries.md)、口径见 [ADR-103](../adr/ADR-103-migration-baseline-rebuild-and-upgrade-paths.md)、§零 为操作步骤。只有无法自动对齐的库才重建 + 回灌（§八 的数据损失面） |
| 附件在旧库是远程存储（S3 等） | `--media-root` 会失效：先按 [storage.md](storage.md) 把文件取回本地目录，或导出后手工补齐 `files/` 目录 |
