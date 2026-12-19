---
name: xadmin-deploy
description: 部署、起停服务栈、生产升级、回滚、备份恢复、PITR 与配置权限变更时使用。Use when 需要在源码开发栈、docker compose 生产 overlay 或 Linux 一键安装器上执行安装、升级、备份、恢复、重启、回滚及真实环境验证。**边界：发布产物构建、版本同步与镜像同步归 xadmin-release；故障定位与静默失效排查归 xadmin-troubleshoot；本 skill 不擅自发版、不猜参数。**
---

# xadmin 部署、升级与运维操作（deploy）

> 适用：把 xadmin 跑起来，并安全地做**部署形态变更、升级、备份恢复、回滚**。
> 核心：先确认环境形态与变更类型，再选动作；破坏性操作先确认并给回滚；未实测不报完成。

## 一、适用与边界

- 适用：本地起栈/停栈、生产 compose 部署、Linux 一键安装器 `install`/`upgrade`/`backup_db`/`restore_db`、配置与凭据变更、数据目录权限、HTTPS 验证、升级前体检、回滚与恢复。
- **不做**：构建/推送镜像、版本同步、打 tag、镜像仓同步 → 加载并切换到 `xadmin-release`；线上故障定位、E2E/测试栈排障 → 加载并切换到 `xadmin-troubleshoot`。
- 本 skill 不自行发版；执行前必须已获得用户对目标环境、目标版本与窗口的明确授权。

## 二、开工必读规则链

1. `AGENTS.md`（工作区根：§三常用命令、§五红线、§六/§十版本与发布、§七安全禁区）。
2. `xadmin-server/AGENTS.md`（§二命令、§四迁移纪律）、`xadmin-server/docs/ai-dev-playbook.md`。
3. `xadmin-server/docs/ops/deployment-docker.md`（含备份/恢复与演练口径）、`deployment-upgrade.md`、`upgrade-stock.md`、`upgrade-5.0.md`、`upgrade-4x-to-5x.md`、`pitr.md`、`monitoring-stack.md`、`runbook.md`。
4. `xadmin-installer/README.md`、`xadmin-installer/AGENTS.md`（§二改动约定、§三验证）、`xadmin-installer/config-example.txt`。
5. `xadmin-server/docs/guide/upgrade-faq.md`、`xadmin-server/docs/ops/release-checklist.md` 与当前版本 Release Notes（升级注意与破坏性变更）。
6. 先只读核对事实：`git -C <repo> status --short`、当前版本（`server/const.py` 的 `VERSION`、目标机 `./xadmin.sh version`）、`python manage.py upgrade_check`。

## 三、先判定环境形态

| 形态 | 典型场景 | 启动 / 配置 / 代码生效 |
|---|---|---|
| 源码本地开发 | 本仓开发、调试 | `uv sync --all-groups`；`bash ops/init_config.sh`；`uv run python manage.py migrate`；`python ops/init_data.py`；`python manage.py start all\|web\|task\|gunicorn\|flower\|celery_default\|celery_heavy\|beat`；`python manage.py status`；停止 `python manage.py stop`。`ops/init_data.py` 创建的超管 `xadmin` 密码随机打印一次（可用 `XADMIN_ADMIN_PASSWORD` 指定）；`--with-demo` 才有演示账号 `admin/admin123` |
| Docker compose 开发栈 | 本机全栈联调 | `docker compose up -d`（nginx:8896）；推荐 `bash ops/dev_up.sh --with-demo --hot`；停止 `bash ops/dev_down.sh`。`.env` 是派生缓存，由脚本从 `config.yml` 同步，勿手改；改后端须 `docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy`（改 celery 任务/配置加 `xadmin-celery-beat`；长任务 `-t 3`）；`--hot` 仅 web 热加载 |
| 生产 compose overlay | 自管 Docker 主机 | `docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build`（compose ≥ 2.24.4）；镜像内烘焙代码、`USER 1001`、无源码挂载；bind `./data` 首次需 `chown 1001:1001 ./data`；配置见 §五 |
| Linux 一键安装器 | 客户离线/在线主机（仅 Linux x86_64） | `./quick_start.sh` 或 `./xadmin.sh install`；restart 用 `./xadmin.sh restart`；停止 `stop` / 关闭 `close`；`./xadmin.sh status`。`xadmin.sh` 在 macOS / MINGW 直接拒绝；务必在干净 Linux 目标机或等价容器目标验证 |

- 目标机约束：`xadmin-installer` 目标可为 CentOS 7（bash 4.2）；脚本 `set -euo pipefail`；可选开关一律 `${VAR:-默认值}`；版本入参归一化 `v` 前缀（镜像 tag 不含 `v`，文档命令为 `./xadmin.sh upgrade vX.Y.Z`）。这些是硬约束，操作与验证都以安装器脚本为准。

## 四、任务路由

| 现场 / 诉求 | 形态 | 动作去向 |
|---|---|---|
| 本机起栈联调 | compose 开发栈 | `ops/dev_up.sh` / `ops/dev_down.sh` |
| 生产首次部署 | 生产 overlay 或安装器 | 配置/凭据 → 数据目录权限 → 启动 → 健康检查 |
| 生产升级 | 安装器或 overlay | §七 升级链路（先备份、先体检） |
| 回滚 / 数据恢复 | 生产 | 先确认影响面与备份点 → 停服 → 恢复 → 健康验证 → 记录 |
| 定期备份与演练 | 生产 | `db-backup` 容器 + `backup_drill.sh` + 异地副本（§八） |
| 证书/HTTPS 变更 | 安装器或反向代理 | `./xadmin.sh config ssl` 导入并验证 HTTPS 形态（§九） |
| 镜像缺 tag / 发布失败 | 发布链路 | 路由 `xadmin-release`，不在目标机现场修补 |
| 升级后异常、权限/菜单/缓存/迁移报错 | 任意 | 先 `xadmin-troubleshoot` 留证定位，再回到本 skill 执行回滚/重配 |

## 五、配置与凭据单一真源

- **凭据**：数据库 / Redis 密码权威定义处是应用 `config.yml`；compose 只保留开发默认兜底，生产必须用 env/overlay 覆盖并与 `config.yml` 一致；**禁止复用示例里的公开密码**。安装器侧 `${CONFIG_DIR}/config.txt` 是唯一配置源（`.env` 与 `compose/.env` 是指向它的软链接，不手改）；初始超管密码由 `init_default_data` 回写 `XADMIN_ADMIN_PASSWORD`。
- **开发栈**：`bash ops/init_config.sh` 幂等补齐 `SECRET_KEY` 等；`config.yml` 由 `.gitignore` 保护，不提交、不写真实口令进种子/测试/文档。
- **生产 overlay**：镜像不注入 `config.yml`，容器配置只认环境变量；compose 默认只透传 `DB_PASSWORD` / `REDIS_PASSWORD` / `DEBUG`，其余关键项用临时 overlay 的 `environment:` 与 `.env` 注入；列表值按 JSON 写（如 `ALLOWED_HOSTS=["xadmin.example.com"]`，`config_loader` 用 `json.loads` 解析）。只改挂载外的 `config.yml` 不会生效。
- **fail-fast 必查项**（`DEBUG=false` 时缺即拒绝启动）：
  - `SECRET_KEY`（显式配置；自动生成仅限 `SECRET_KEY_AUTO_GENERATE=true` 的显式选择）；
  - `ALLOWED_HOSTS`；
  - `CAPTCHA_TICKET_SECRET`（缺失报 `captcha.E002` 拒启；多实例必须一致）；`CAPTCHA_TICKET_AUDIENCE` 按 `SITE_URL`/主机推导，缺失报 `captcha.W002`；
  - `DB_PASSWORD` / `REDIS_PASSWORD`（compose 侧 `${VAR:?}` 校验，缺失直接拒绝编排）。
- **安装器升级补键**：版本门槛 → preflight（磁盘 ≥5GiB、关键容器健康、备份目录可写）→ 配置迁移（`ensure_allowed_hosts`、`ensure_captcha_ticket_secret`、`set_secret_key`）→ 后续步骤；旧 4.2.x 配置缺 `ALLOWED_HOSTS` / `CAPTCHA_TICKET_SECRET` 必须补齐。
- **配置自检**：`python manage.py doctor`（检查配置源、DB、Redis、locale、权限缺口、裁剪、契约镜像等），非 0 即未完成。

## 六、服务起停与变更生效矩阵

| 改动类型 | 开发栈 | 生产 overlay | 安装器形态 |
|---|---|---|---|
| 后端 Python 代码 | `docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy` | 重建镜像后 `up -d --build` | 安装器自带升级/换镜像 |
| Celery 任务新增或删除 | 上述容器 + `xadmin-celery-beat` | `up -d --build` 后确认 beat | 新镜像启动 |
| 前端代码 | `pnpm dev`（:8848）或 `pnpm build` | 重建前端静态/镜像并发布 | 新镜像随之替换 |
| `config.yml` | 改后重启相关容器 | `config.yml` 不生效，改 env / overlay 并重建 | 改 `config.txt` 后 `./xadmin.sh restart` |
| 运行时系统配置（`SysConfig`） | 改后清对应缓存/登录重取 | 清缓存并重启相关服务 | 同左 |
| 种子（`<app>/seeds/`、`loadjson/`） | 先 `load_init_json --check`，再 `load_init_json`，再重启 | 容器内同左 | 安装/升级链内执行或手动同左 |
| 迁移新增 | `uv run python manage.py migrate` | 单实例 `AUTO_MIGRATE=false` 运行 migrate；不要多副本抢跑 | 升级链内执行 |
| 内核包 `packages/xadmin-common` 变更 | 源码挂载形态重启即可；镜像形态需重建 | 重建镜像 | 通过新镜像 |
| 依赖 / compose 变更 | 重新 `uv sync` / `docker compose up -d` | `up -d --build` | 以安装器发布为准 |

## 七、生产升级链路与顺序

1. **升级前**：确认目标版本与 Release Notes 升级注意；备份 DB、配置与媒体目录（§八）；确认备份可读、异地副本存在。
2. **体检**：`python manage.py upgrade_check`（只读；`--json` 可选），按结论分流：
   - `up-to-date`：无需迁移；`needs-migrate`：走标准迁移；
   - `legacy-inplace-capable`（5.0.0～5.0.2 旧基线原地对齐，数据与主键保留）：`legacy_align --tag vX.Y.Z` 先 dry-run 再 `--apply`，复查 `up-to-date`，再 `migrate` + `post_upgrade`；安装器在升级中通过 `inplace_align_if_needed` 自动探询执行（`INPLACE_ALIGN=1` 无人值守，`SKIP_INPLACE_ALIGN=1` 跳过）；**不能只看某一步退出码**；
   - `schema-drift` / `legacy-chain` / `legacy-chain-pre-split`（exit 1）：安装器会中止并给指引，**不要** `SKIP_UPGRADE_CHECK=1` 或擅自手工 `migrate`；仅无法自动对齐库存量走清库重建 + `legacy_export` / `legacy_import` 回灌（有业务数据损失面，见 `upgrade-stock.md`），且需用户明确同意；
   - 5.0.1 及更早镜像无 `legacy_align`，需目标版本镜像 ≥5.0.2 才能做原地对齐；4.2.x PG16 数据目录不能直接给 PG17 用，按升级文档导出→归档旧目录→新实例恢复。
3. **升级执行**：
   - 安装器：`./xadmin.sh upgrade vX.Y.Z`（或 `./xadmin.sh upgrade` 默认版本）。其内置顺序为版本门槛 → preflight → 配置迁移 → 加载镜像 → 备份 DB 与配置 → 停服 → 迁移账本认领（兼容 no-op，不再是升级路径）→ `migrate` → `post_upgrade` → Docker 工具升级 → 启动与健康校验 → 询问清理旧镜像（默认 `n`，保留以便离线回滚）→ 版本落账；健康校验失败会保留旧镜像并打印带本次 DB/配置备份路径的回滚指引；
   - compose overlay：备份 → 拉取/构建新镜像 → 用 `AUTO_MIGRATE=false` 的单次 migrate（如 `docker compose -f docker-compose.yml -f docker-compose.prod.yml run --rm -e AUTO_MIGRATE=false migrate`）→ 滚动 `up -d` → 等健康检查 → 运行 `post_upgrade` 如升级涉及菜单/权限/i18n/API 前缀 → 复核 `upgrade_check` 为 `up-to-date` → 登录冒烟。
4. **升级后**（幂等补充，需要时执行）：`python manage.py post_upgrade`（`load_init_json` + 编译文案 + 清缓存 + 权限缺口扫描 + 字段/菜单模型回填）；权限点/种子改动后 `load_init_json --check` 确认 0 error；`sync_menu_permissions --dry-run` 缺口 0；新增字段 `sync_field_permissions --dry-run` 预览，再 `--update-seed`。
5. **PG 大版本切换**：`ensure_pg_data_version` / 文档流程先 dump 再归档旧数据目录，新实例初始化后恢复；不要删除旧数据目录，归档以保留回退可能。
6. **单实例迁移纪律**：多副本/滚动升级时 web 必须设 `AUTO_MIGRATE=false`，只跑一次迁移。

## 八、备份、恢复与 PITR

- **自动备份**：`db-backup` 每 `BACKUP_INTERVAL` 默认 6h 执行 `db_backup.sh`，`pg_dump | gzip` 到 `${VOLUME_DIR}/xadmin-db-backups/`（文件 `<db>_<ts>.sql.gz` + `.sha256`，`gzip -t` 校验），`KEEP_DAYS` 默认 7 滚动清理；`BACKUP_MEDIA=true`（默认）生成媒体归档。`BACKUP_REMOTE_TYPE`（local/rsync/rclone）与 `BACKUP_REMOTE_TARGET` 为空即不异地；`BACKUP_REMOTE_REQUIRED=1` 时远端不可用报错并告警，单次模式退出 1；`BACKUP_ONCE=1` 单次执行，`docker exec -e BACKUP_ONCE=1 xadmin-db-backup bash /ops/db_backup.sh`。告警 `BACKUP_ALERT_URL` / `BACKUP_ALERT_TOKEN`。
- **恢复**：`sh ops/db_restore.sh <backup.sql.gz> <db>` **会 DROP/CREATE 目标库**，执行前必须确认目标库与备份点、告知停机与回滚方案，并按脚本要求传 `YES_I_KNOW=1`（媒体 `RESTORE_MEDIA=1`）；恢复后启动服务并做健康 + 登录冒烟。不要把测试库或生产库名弄混。
- **演练**：`bash ops/backup_drill.sh`（备份 → 校验远端 → 临时库恢复 → 行数对比 → 报告）；`BACKUP_REMOTE_DIR` 指向自定义路径时一并演练；季度演练记录落 `xadmin-server/docs/ops/backup-drill-<year>-<q>.md`。
- **PITR**：`archive_mode=on`、`archive_timeout=60`、gzip 归档写 `${VOLUME_DIR}/xadmin-postgresql/archive`；`WAL_ARCHIVE_KEEP_DAYS` 默认 14（0 仅检查清理）；`ops/pitr_drill.sh` 只读核对归档链。若 `pg_wal` 持续增长或归档失败，检查归档目录属主（bind mount 下可能 root:root）与 `pg_stat_archiver`；**禁止手删 `pg_wal`**。恢复实例需 `max_connections=200`；恢复完成后关闭归档，按 `pitr.md` 步骤核实。

## 九、HTTPS、健康与媒体

- 统一入口 nginx；安装器证书由 `./xadmin.sh config ssl` 导入 `${CONFIG_DIR}/nginx/cert`（权限 600），模板不携带证书/私钥。
- 应用侧启用 HTTPS：`SECURITY_HTTPS_ENABLED: true`（HSTS、Secure Cookie）；`SECURITY_HTTPS_REDIRECT_ENABLED` 仅在反代传 `X-Forwarded-Proto: https` 时开启，TCP 流代理误开会重定向死循环。
- 验证必须分形态：HTTP 形态查 `curl -fsS http://<host>:<PORT>/api/common/api/health`；HTTPS 形态另查 `curl -k https://<host>:<HTTPS_PORT>/web/health/` 返回 `{"status":"ok"}`；只测 HTTP 不算验证 HTTPS。
- 健康端点 `GET /api/common/api/health`（免认证）返回 `status` / `db_status` / `redis_status` / `celery_status` 等；`celery_status=false` 表示异步能力不可用，不能报“全部正常”。
- 媒体 `/media/`（`/media/avatars/` 除外）需要登录态；nginx 静态加速前缀由 `MEDIA_X_ACCEL_PREFIX` 决定。
- 日志位置：`data/logs/server.log`、`drf_exception.log`、`unexpected_exception.log`；请求 ID 用 `X-Request-Id` 串联。

## 十、红线与禁止动作

- 不执行破坏性操作（`restore_db`、清库、重建、`down -v`、停生产、删除备份/数据目录）前未确认、未给出回滚；删除文件走工作区 `_delete/`，不 `rm -rf`。
- 不跳过备份就升级/恢复；不在多副本下放任各自 `migrate`；不手工修改已执行迁移，不删迁移记录（orphan 记录交升级文档路径处理）。
- 不绕过 `upgrade_check`（不设 `SKIP_UPGRADE_CHECK=1` 硬闯）或用 `legacy_align` 处理不在其支持范围的库。
- 不手改 `.env`、`compose/.env` 派生缓存；生产不靠容器内临时改 `config.yml` 当配置方案；不把真实凭据写进脚本、文档、日志或仓库；用完临时 secret 文件及时清理。
- 不直接 `migrate`/`upgrade` 绕过版本门槛与兼容规则；镜像格式/版本不够时改用合规镜像或用安装器升级。
- 不声称"已验证"除非在目标环境执行了对应命令并取得输出；不把单测或 compose 语法校验当成真实安装/升级证据。

## 十一、验证与证据口径

- **部署/升级证据**：目标环境的 `./xadmin.sh status` 或 `docker compose ps` 全部健康、`/api/common/api/health` 四项正常、版本与目标一致、`upgrade_check` 结论、升级日志与关键门禁输出、登录与核心页面冒烟。未执行就明确写"未验证"。
- **备份证据**：备份文件与 `.sha256` 存在、`gzip -t` 通过、`backup_drill.sh` 对比结果、异地副本位置与最近一次成功时间；PITR 查归档链完整性。
- **配置证据**：`doctor` 通过、`load_init_json --check` 0 error、`sync_menu_permissions --dry-run` 缺口 0、`makemigrations --check --dry-run` 为 `No changes detected`。
- **安装器改动**（若被授权改脚本）：`bash -n`、`shellcheck -S warning`、`set-u-guard.sh`、`https-cert-guard.sh`、`check_images.sh --check-mapping`、合并 compose `config -q`，并在干净目标机复跑真实 `install`/`upgrade`；无目标环境必须写明边界。
- 本 skill 未对当前工作区执行任何实际部署、升级或恢复命令；以上均为执行口径。

## 十二、停止与升级条件

- 目标环境、目标版本、备份点或维护窗口任一未确认，或凭据/证书缺失、fail-fast 校验失败、健康检查失败、`upgrade_check` 返回阻断项 → 停止，不继续升级或恢复。
- `restore_db`、清库、破坏性迁移、回灌等会丢数据的动作须用户明确确认；无法回滚时先不执行。
- 同一环境问题最多按文档重试一次；仍失败则保留现场、汇报已排除假设与所需权限/环境协助，不反复重装掩盖问题。
- 出现跨仓版本/镜像/发布产物缺失 → 停止本地修补，交接 `xadmin-release`。

## 十三、收尾与交付清单

- [ ] 实际环境形态、目标版本、命令与关键输出已记录；
- [ ] 升级前备份可读、备份/恢复或回滚预案已给出并获确认；
- [ ] 健康端点、服务状态、迁移与 `post_upgrade` 结果、`doctor` 结果已留证；
- [ ] 配置与凭据只落在权威位置，临时 secret 已清理；
- [ ] 旧镜像/旧数据目录保留策略明确；失败时的回滚指引路径已知；
- [ ] 未验证项、遗留项、后续动作（发布台账/交接人）写明。

## 十四、跨 skill 路由

- 发版、版本同步、镜像构建/同步、内核包发布与发布台账 → 加载并切换到 `xadmin-release`。
- 部署后异常、升级失败、权限/菜单/缓存/迁移/测试栈问题定位 → 加载并切换到 `xadmin-troubleshoot`，定位后回到本 skill 执行修复或回滚。
- 普通功能开发与门禁 → 按 `AGENTS.md` 与 `xadmin-server/docs/ai-dev-playbook.md`，无需本 skill。
