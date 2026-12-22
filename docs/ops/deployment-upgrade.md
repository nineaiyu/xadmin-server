# 部署与运维手册 · 升级与回滚（deployment-upgrade）

> 本文为《部署与运维手册》子页（§6 升级与回滚）。
> 概览（本地开发与排查）见 [deployment.md](deployment.md)；容器部署见 [deployment-docker.md](deployment-docker.md)。
> 存量库升级口径见 [upgrade-stock.md](upgrade-stock.md)：6.0.0 起 4.x / 5.x 旧库不兼容旧表名 /
> 旧数据（[ADR-113](../adr/ADR-113-source-plugin-model-ownership.md)），统一按「备份 → 清库重建 →
> 按需回灌」处理；仅全新空库或已处于当前 6.0 迁移链的库直接 `migrate`。

## 6. 升级与回滚

> **跨版本升级先备份并判断库状态**：仅全新空库或已处于 6.0 当前迁移链的库走本节标准流程；
> 4.x / 5.x 存量库按 [upgrade-stock.md](upgrade-stock.md) §三「备份 → 清库重建 → 按需回灌」。

### 6.1 升级流程（当前迁移链 / 全新空库）

1. **备份先行**：确认最近一次 `db-backup` 产出完好（或手动 `pg_dump` 一次），并保留媒体目录与配置；
2. **读变更说明**：Release Notes 的「升级注意」段落（破坏性变更、新增必配项）；
3. **拉取新镜像 / 代码**：`docker compose pull`（或 `git pull` + 重建）；
4. **单实例迁移**：迁移只能执行一次（避免 DDL 互相锁）。生产形态推荐用一次性迁移服务先执行，
   成功后再起 web / worker：

   ```bash
   # 生产 overlay（代码烘焙进镜像）
   docker compose -f docker-compose.yml -f docker-compose.prod.yml build server
   docker compose -f docker-compose.yml -f docker-compose.prod.yml run --rm migrate
   docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d
   ```

   > **prod overlay 的配置注入边界**：生产形态 `config.yml` 不进镜像（构建期清空），容器配置只认
   > 环境变量——compose 仅向应用容器透传 `DB_PASSWORD` / `REDIS_PASSWORD` / `DEBUG`。`SECRET_KEY`
   > （生产必填）与 `ALLOWED_HOSTS`（`DEBUG=false` 时强制校验，缺失时连 healthcheck 都会 400）等
   > 其余键，需以临时 overlay 给应用容器补 `environment:` 声明并写入 `.env`
   > （列表型配置用 JSON 数组，如 `ALLOWED_HOSTS=["xadmin.example.com"]`，env 值经 `json.loads` 解析）。
   > `docker compose run` 单次动作可直接 `-e SECRET_KEY=...`。

   多副本 / 滚动发布必须同时给 web 侧配 `AUTO_MIGRATE=false`（web 容器不再在启动时迁移，
   由上述 `migrate` 服务承担）；单副本默认 `AUTO_MIGRATE=true`。源码挂载形态（开发 compose）亦可手动
   `python manage.py migrate` 或 `docker compose run --rm -e AUTO_MIGRATE=false server migrate`；
5. **升级后收尾**：执行 `python manage.py post_upgrade`（幂等：内置种子 `load_init_json` →
   `compilemessages` → 失效配置缓存 → 权限点缺口扫描 / 字段白名单补齐）；涉及新增菜单 / 权限点或
   gettext 文案的版本必须执行，否则非超管角色不会看到新入口（接口 403）、中文界面可能回退英文；
6. **滚动重启**：`docker compose up -d` 逐服务重建，观察 healthz 四项全 `true` 再继续；
7. **验证**：登录冒烟（登录 → 菜单加载 → 任一列表页 → 一次导入导出）。

> 多副本 / 横向扩展（迁移一次性、beat 单例、nginx 多后端轮询、扩缩容与回退）见
> [scale-out.md](scale-out.md)；**要求零停机**（发布期间不断连）改用 [blue-green.md](blue-green.md)
> 的叠加滚动发布（前置：`stop_grace_period` + gunicorn `--graceful-timeout` + nginx `resolve`）。

> **PostgreSQL 大版本（16 → 17，5.0 起）**：旧 PG 16 数据目录与大版本镜像不兼容（直接启动会报
> `FATAL: database files are incompatible with server`）。处置：用旧镜像 `pg_dump -Fc` 导出 →
> 归档旧数据目录并用新镜像初始化空目录 → `pg_restore` 恢复。安装器形态的升级脚本已内置该步骤
> （`SKIP_PG_DATA_MIGRATION=1` 可跳过）。Redis 7.4 → 8.10 数据目录兼容，无需处置。

### 6.2 回滚

- 镜像回滚：`docker compose` 中把镜像 tag 固定到上一版本 `up -d`（Release 附件中的镜像 tag 见 release 页面）；
- 数据库回滚：**Django 迁移原则上不做反向回滚**——先恢复服务到旧版本运行，数据问题走
  [runbook.md](runbook.md) 备份恢复（清空重建，RTO ≤30 分钟）；仅当上一版本明确依赖旧表结构且新迁移
  破坏读兼容时，才评估 `migrate <app> <旧迁移号>`；
- 升级失败快速止损顺序：服务回滚 → 确认 healthz → 数据恢复（最后手段）。

### 6.3 镜像与供应链

- 发布镜像经 trivy 扫描（HIGH/CRITICAL 阻断）并随 release 附 CycloneDX SBOM（T5.5），升级前可在
  release 页面核对 SBOM 变更；
- base 镜像由 `build-base-image.yml` 自动构建回写（触发路径：`uv.lock` / `pyproject.toml` /
  `requirements.txt` / `Dockerfile-base`；CI 提交新的 base tag 到 `Dockerfile`），基础层 CVE 修复通过
  重建 base 镜像消化。
