# 升级常见问题（二开 / 运维 FAQ）

> 定位：面向**二次开发者与运维使用者**的升级常见问题，每条 = 问题 → 现象 / 原因 → 处置 → 相关文件 / 命令。
>
> 与相邻文档的分工：
>
> - **升级口径与存量库处置**：[ops/upgrade-stock.md](../ops/upgrade-stock.md)；
> - **升级步骤、滚动重启、回滚**：[ops/deployment-upgrade.md](../ops/deployment-upgrade.md)；
> - **部署形态与配置**：[ops/deployment-docker.md](../ops/deployment-docker.md) / [ops/deployment.md](../ops/deployment.md)；
> - **升级过程报错**：[troubleshooting.md](troubleshooting.md)。
>
> **一句话前提**：6.0.0 是大版本且不兼容旧表名 / 旧数据（[ADR-113](../adr/ADR-113-source-plugin-model-ownership.md)）。
> 4.x / 5.x 存量库升级到 6.0.0 统一按「备份 → 清库重建 → 按需回灌」；仅全新空库或已处于 6.0
> 当前迁移链的库可直接 `migrate` → `post_upgrade`。

## 一、升级前

### 1. 我的库能直接 `migrate` 吗？

- **仅全新空库，或已经处于 6.0 当前迁移链的库**可以直接 `migrate` → `post_upgrade`。
- **4.x / 5.x 或其他旧链库**（`django_migrations` 与当前代码链不对应，或表名仍为旧表名）：
  6.0 不兼容旧表名 / 旧数据，必须先备份，再清库重建并（可选）人工回灌，见
  [ops/upgrade-stock.md](../ops/upgrade-stock.md) §三。
- 不要凭「库里有数据 / 之前升过」自行判断，也不要去改 `django_migrations` 凑迁移。

### 2. 4.x / 5.x 的库升级到 6.0.0，数据怎么办？

- 6.0 不提供跨版本自动迁移 / 回灌工具；**清库重建不是无损迁移**。
- 需要保留的数据请在重建前自行备份并按新结构导出 / 导入（如 `dumpdata` 按 app 导出）；
  审批流、动态表单、数据集 / 仪表盘 / 报表 / 大屏、任务中心、开放平台配置、AI 知识库与会话、
  聊天记录、登录与操作日志等不在自动搬运面内。
- 完整边界与步骤见 [ops/upgrade-stock.md](../ops/upgrade-stock.md) §三。

### 3. 能不能只升级前端，或只升级后端？

- **不能**：前后端版本必须一致（发布 tag 门禁强校验）；
- 按发布说明整批升级；自定义前端改动请先合入你自己的分支再一起构建部署。

### 4. 升级要停机吗？

- **默认会有短暂影响**：compose 单副本滚动重建会断开在途连接（重启 3–10 秒内 502 / 断连属预期）；
  离线安装器升级是**停机迁移**。提前公告窗口与影响面。
- 要求零停机：改用 [ops/blue-green.md](../ops/blue-green.md) 的叠加滚动发布（记录旧 image id 供回滚）。

## 二、升级执行

### 5. 生产形态下改 `config.yml` 怎么不生效？

- **原因**：生产镜像**不烘焙 `config.yml`**，容器配置只认环境变量，且 compose 只透传少数键
  （`DB_PASSWORD` / `REDIS_PASSWORD` / `DEBUG`）；`SECRET_KEY`（生产必填）、`ALLOWED_HOSTS` 等需在
  overlay 的 `environment:` 显式声明（列表 / 字典型用 JSON 串）。
- **处置**：把需要的键加进生产 overlay 的 `environment:`（或 `.env`），重建应用容器；
  `docker compose run` 单次动作可临时 `-e KEY=...`。
- 相关：[ops/deployment-upgrade.md §6.1](../ops/deployment-upgrade.md)。

### 6. 多副本 / 横向扩展下的迁移注意什么？

- **迁移只跑一次**（避免 DDL 互相锁）：web 侧配 `AUTO_MIGRATE=false`，由一次性 `migrate` 服务承担；
  单副本默认 `AUTO_MIGRATE=true`。
- **beat 必须单例**；扩容与回退步骤见 [ops/scale-out.md](../ops/scale-out.md)。

### 7. 一次标准升级的完整动作序列

```bash
# 1) 备份先行（数据库 + 媒体 + 配置）
bash ops/db_backup.sh

# 2) 迁移（生产 overlay：一次性 migrate 服务）
docker compose -f docker-compose.yml -f docker-compose.prod.yml build server
docker compose -f docker-compose.yml -f docker-compose.prod.yml run --rm migrate

# 3) 升级后补全（种子 + 语言包 + 缓存失效 + 权限点/字段白名单，幂等）
docker compose -f docker-compose.yml -f docker-compose.prod.yml run --rm server post_upgrade

# 4) 启动 / 滚动重启并验证
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d
curl -fsS http://127.0.0.1/api/common/api/health
```

> 安装器形态的 `./xadmin.sh upgrade vX.Y.Z` 会自动完成上述迁移与 `post_upgrade`，仅适用于
> 兼容的版本链路（6.0 起跨大版本需先清库重建）。

### 8. 升级后新增菜单 / 按钮 403 怎么办？

- `post_upgrade`（或其第 1 步 `load_init_json`）会把内置种子与新增权限点灌库，并扫描权限点缺口；
- 非超管角色还需要在角色管理里勾选新增权限点（内置角色 / 演示角色按种子授权）；
- 若仍异常，重跑 `python manage.py post_upgrade` 并重启后端，再检查路由 / 元数据缓存。

### 9. 升级后「有菜单、没有列」怎么办？

- 字段权限是 fail-closed 的零字段口径：角色在该权限点上的字段白名单未覆盖模型时，列表输出空对象、
  `search-columns` 返回空数组；
- `post_upgrade` 收尾会按权限点绑定模型补齐字段白名单并失效元数据缓存（只增不减，保留管理员裁剪）；
- 排查：确认权限菜单已绑定模型、角色已获授权；必要时重跑
  `python manage.py post_upgrade` 或 `python manage.py sync_menu_permissions --fix-field-permissions --update-seed`。

### 10. 升级后中文界面回退英文 / 文案没有更新？

- 执行 `python manage.py compilemessages`（`post_upgrade` 已包含并会编译语言包）；
- 检查容器内是否生成了 `.mo` 文件，以及部署是否重建了对应镜像。

### 11. 升级后媒体文件 404 / 需要重新登录？

- `/media/` 走应用鉴权（无匿名直链），请确认 nginx / 应用配置与当前版本一致；
- 升级可能使旧会话失效（令牌版本 / Cookie 策略变化），重新登录即可。

## 三、回滚

- 停服 → 恢复数据库备份 → 恢复媒体与配置 → 回退代码 / 镜像版本 → 起服验证；
- 详见 [ops/deployment-upgrade.md §6.2](../ops/deployment-upgrade.md) 与 [ops/runbook.md](../ops/runbook.md)。

## 四、相关

- 存量库升级口径：[ops/upgrade-stock.md](../ops/upgrade-stock.md)
- 部署与升级步骤：[ops/deployment-upgrade.md](../ops/deployment-upgrade.md)
- 故障排查：[troubleshooting.md](troubleshooting.md)
