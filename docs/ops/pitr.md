# PITR（WAL 归档）方案与演练

> 候选池「PITR（WAL 归档）」交付物：备份 RPO 6h（pg_dump 逻辑备份）→ **分钟级**。
> 本文给出现状、启用步骤、成本口径、演练流程与回滚。
> **✅ 2026-09-16 已启用**（发布窗口执行：archive_mode=on 重启 + gzip 压缩归档 + 归档滞后告警接线，
> 归档卷为同盘独立目录——单机退让决策与迁移条件见 §6）。
> **2026-10-31 修复**：归档目录属主启动自愈 + 归档命令改为原子写（Linux bind mount 目录默认
> `root:root` 曾导致归档全部失败、`pg_wal` 无限增长；事故处置见 §7）。
> **2026-12-13 保留期接线**：`db-backup` 每轮按 `WAL_ARCHIVE_KEEP_DAYS`（默认 14 天）清理
> 超期的已归档段——此前只有「保留期建议」而无实现，归档目录自启用起只增不减
> （生产实测约 9.9GB / 88 天，见 §6）。
> 相关：[deployment.md](deployment.md)（备份总览）、（既有演练记录已清理）、`ops/pitr_drill.sh`（链路检查助手）。

## 1. 现状与目标

| 维度 | 现状（逻辑备份） | PITR 后 |
|------|------------------|---------|
| 恢复点 | 最近一次 pg_dump（RPO ≤ 6h） | 任意时间点（RPO ≈ archive_timeout，建议 60s） |
| 恢复粒度 | 整库 | 整库 + 时间点（可回放到误操作前 1 分钟） |
| 成本 | 备份盘 + 异地副本 | 额外 WAL 归档存量（约 16MB/段 × 写入量，典型 < 20GB/月） |
| 风险 | — | 归档链路故障需告警；归档目录不可与数据同盘（同盘丢失无意义） |

## 2. 启用步骤（发布窗口执行）

### 2.1 PostgreSQL 侧（`xadmin-server/docker-compose.yml` 的 postgresql 服务，已按此启用）

```yaml
    # Linux 上 bind mount 目录由 Docker 以 root:root 创建，而归档器以容器内 postgres 执行；
    # 启动时先探测可写性并修正属主，否则归档失败会让 WAL 永不回收
    entrypoint:
      - /bin/sh
      - -c
      - |
        mkdir -p /var/lib/postgresql/archive
        if ! gosu postgres test -w /var/lib/postgresql/archive; then
          chown postgres:postgres /var/lib/postgresql/archive 2>/dev/null || true
        fi
        if ! gosu postgres test -w /var/lib/postgresql/archive; then
          echo "[xadmin] WARN: WAL archive dir is not writable by postgres; archive_mode=on will retain WAL forever (check host dir ownership/mount options)" >&2
        fi
        exec /usr/local/bin/docker-entrypoint.sh "$$@"
      - --
    command:
      - postgres
      - -c
      - max_connections=200
      - -c
      - archive_mode=on
      - -c
      - archive_timeout=60
      - -c
      - "archive_command=gzip -c < %p > /var/lib/postgresql/archive/%f.gz.tmp && mv /var/lib/postgresql/archive/%f.gz.tmp /var/lib/postgresql/archive/%f.gz"
    volumes:
      - ${VOLUME_DIR:-../}/xadmin-postgresql/data:/var/lib/postgresql/data
      # 独立卷；换独立盘/NFS 时只改宿主路径：PITR_ARCHIVE_DIR=/mnt/pitr-archive
      - ${PITR_ARCHIVE_DIR:-${VOLUME_DIR:-../}/xadmin-postgresql/archive}:/var/lib/postgresql/archive
```

要点：

1. `archive_mode=on` **需要重启** PostgreSQL 才生效（`archive_command` 可 reload，`archive_mode` 不可）；
2. `archive_command` **先写 `%f.gz.tmp` 再原子 `mv`**：直接写目标文件时，一次中途失败
   （磁盘满等）会留下半截 `.gz`；若再叠加 `test ! -f` 存在性守卫，该段就会永久归档失败、
   整条链路卡死。`mv` 覆盖是幂等的，重试天然安全；
3. 归档采用 **gzip 压缩**：空段 16MB → KB 级，持续写入段约压 5~10 倍，
   磁盘成本几乎归零（实测：16MB 段压缩后 1.4MB，见 §6）；恢复端需 gunzip（见 §3）；
4. **归档目录必须与数据目录分盘/分卷**（同盘故障时两者同失，归档失去意义）。
   当前部署为**同盘独立目录**（单机退让，用户 2026-09-16 确认）：目录独立于数据目录，
   但与数据同盘；换独立盘后仅需把 compose 中该卷的**宿主路径**改为挂载点（容器内路径不变）；
5. 归档目录应纳入异地副本同步链路（`BACKUP_REMOTE_TYPE` 当前未启用，随异地副本一并规划）；
   **保留期已接线**：`db-backup` 每轮按 `WAL_ARCHIVE_KEEP_DAYS`（默认 14 天）清理超期的
   已归档段（只删完成的 `*.gz`，不碰归档器正在写的 `*.gz.tmp`），清理失败走备份告警通道；
   保留窗口必须覆盖最近一次可用于回放的基础备份/数据目录副本；
6. **归档目录属主**：bind mount 目录在 Linux 上由 Docker 以 `root:root` 创建，而归档器以容器内
   `postgres`（uid 999）执行。上面的 entrypoint 会在启动时探测可写性并修正属主（macOS 开发
   环境本就可写，不做变更）；手工部署或用旧版 compose 时必须执行
   `chown -R <data 目录属主> <archive 目录>`，否则归档全部失败、WAL 永久滞留（见 §7）。

### 2.2 告警（已接线：`ops/db_backup.sh` 的 `check_wal_archive`）

`db-backup` 容器每轮备份后执行一次归档巡检（`archive_mode=on` 才生效），两个信号都
**不依赖库空闲**（空闲不切段，「最新归档时间」在静默期会误报，故不用它做判据）：

1. **归档器失败态**：`pg_stat_archiver.last_failed_time` 晚于 `last_archived_time`
   （目录不可写/磁盘满/权限 → 告警 `wal archive failing`）；
2. **待归档积压**：`pg_wal/archive_status` 有 `.ready` 滞留且最老者超过
   `WAL_ARCHIVE_STALL_SECONDS`（默认 600s）——`archive_command` 挂死或归档器停转时
   没有失败计数，只有积压能暴露（告警 `wal archive stalled`）。

告警经既有 `send_alert` 通道上报（`BACKUP_ALERT_URL`/`BACKUP_ALERT_TOKEN`，未配置时仅落 WARN 日志）。

## 3. 时间点回放演练（`ops/pitr_drill.sh`）

| 步骤 | 命令/动作 |
|------|-----------|
| 1. 链路检查 | `./ops/pitr_drill.sh`（只读：打印 archive_mode / 归档文件数 / 最新归档时间） |
| 2. 选时间点 | 记录 `2026-09-15 12:00:00`（先制造一条可辨识的测试数据再"误删"） |
| 3. 隔离恢复 | 在**临时容器 + 副本数据目录**（切勿覆盖生产数据目录）执行基础备份恢复 + `recovery_target_time` |
| 4. 校验 | `psql -c "select count(*) …"` 对比预期；确认误删数据回来了、其后的正常数据未被回退（按时间点语义） |
| 5. 记录 | 演练结果追加到本文件 §5 记录表（RTO/RPO 实测） |

标准恢复配置（临时实例；归档段为 gzip 压缩，restore 端解压，兼容未压缩段）：

```
restore_command = 'if test -f /var/lib/postgresql/archive/%f.gz; then gunzip < /var/lib/postgresql/archive/%f.gz > %p; else cp /var/lib/postgresql/archive/%f %p; fi'
recovery_target_time = '2026-09-16 12:00:00+08'
recovery_target_action = 'promote'
```

另需**与主库兼容的实例参数**（否则启动即中止，2026-09-16 演练实测）：
`max_connections` 必须 ≥ 主库值（本部署主库为 200），默认 100 时报
`FATAL: recovery aborted because of insufficient parameter settings`——
临时恢复实例以 `postgres -c max_connections=200` 启动（其余 `-c` 参数如 `archive_*` 恢复实例不需要）；
数据目录清空前先 `docker rm -f` 容器，避免旧实例持有目录。

## 4. 回滚

- 关闭：`archive_mode=off` + 重启（归档文件保留可继续用于历史回放）；
- 归档目录占满：`db-backup` 每轮自动清理超期段；未升级到含保留期清理的版本时手工执行
  `find <archive 目录> -type f -name '*.gz' -mtime +14 -delete`（先 `df -h` 核对空间，
  只删 `.gz`、不碰 `pg_wal`），再重启（PG 会重试待归档段，不会丢段）。

## 5. 演练记录（逐次追加）

| 日期 | 操作人 | 目标时间点 | RTO（到可查询） | RPO（实际丢失窗口） | 结论 |
|------|--------|-----------|-----------------|--------------------|------|
| 2026-09-16 | 运维（用户授权） | 12:55:37+08（演练表 INSERT 后 / DROP 前） | 回放 <1s（数据量 21MB）；含解压基础备份约 30s | 0（目标点前数据零丢失；归档滞后 34s，RPO ≤ archive_timeout=60s） | ✅ 首次时间点回放演练通过：误删表与数据完整恢复、`pg_last_xact_replay_timestamp` 停在 INSERT 时刻（12:55:32）；对照恢复到 INSERT 前（12:55:25）确认表不存在，时间点语义精确 |
| 2026-09-16 | 演练备注 | — | 一次中止（参数不足） | — | 首次启动因 `max_connections=100 < 主库 200` 中止（见 §3 新增参数要求）；补参后断点续传成功。生产库演练表已 DROP 无残留、`pg_stat_archiver` 无失败记录 |

## 6. 成本评估口径（2026-09-16 实测口径）

- 实测基线：库 21MB；启用前 7 小时累计 WAL 写入 55MB（≈ 190MB/天业务数据量，轻负载）；
- gzip 压缩归档：空段 16MB → KB 级，含真实写入段 16MB → 1.4MB（实测首个归档段）；
  archive_timeout=60（RPO 1 分钟）下磁盘成本几乎归零，14 天保留预算 < 1GB；
- 2026-12-13 实测复盘：某生产实例归档目录自启用起只增不减，累积约 9.9GB（≈115MB/天，
  数据目录 559MB），实际写入量明显高于上述基线，且长期无保留期清理；接线自动清理后
  14 天水位约 1.6GB，增长量与写入量同阶；
- 若未来写入量级增长（WAL > 数 GB/天），复核方向：archive_timeout 提到 300s（RPO 5 分钟）
  或保留期下调；
- **独立盘迁移条件**：当前归档目录与数据同盘（单机退让，同盘故障两者同失的风险已标注）；
  迁移动作已收敛为**只改宿主路径**——`PITR_ARCHIVE_DIR=/mnt/pitr-archive docker compose up -d postgresql`
  （容器内路径 `/var/lib/postgresql/archive` 恒定，归档器与恢复脚本零改动；存量归档先拷到新盘再重建容器）；
- 演练频次：与季度备份演练同一周期（`backup-drill-reminder.yml` 提醒 workflow 复用）。

## 7. 故障处置：归档失败与 `pg_wal` 膨胀

**症状**：`pg_wal` 持续变大（16MB/段，数天可达几十 GB），但 `data/base` 很小；`archive/`
为空或不再新增文件；`db-backup` 日志出现 `wal archive failing` / `wal archive stalled`。
典型原因：Linux 上归档目录由 Docker 以 `root:root` 创建，容器内 postgres（uid 999）不可写
（macOS 的 Docker Desktop 会抹平属主，本地开发不复现）。

**确认（只读）**：

```shell
# 从未成功归档 / 持续失败（archived_count=0 且 failed_count 增长）
docker exec xadmin-postgresql sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc \
  "select archived_count, failed_count, last_archived_time, last_failed_time from pg_stat_archiver"'
# 待归档积压段数（健康时应接近 0）
docker exec xadmin-postgresql sh -c 'ls /var/lib/postgresql/data/pg_wal/archive_status | grep -c "\.ready"'
# 目录属主与可写性（postgres 应可写）
ls -ld ${VOLUME_DIR}/xadmin-postgresql/archive
docker exec -u postgres xadmin-postgresql sh -c 'test -w /var/lib/postgresql/archive && echo writable || echo NOT-writable'
```

**修复**（严禁手动删除 `pg_wal` 内文件，会让 PG 崩溃）：

```shell
# 属主对齐数据目录（data 已被镜像 entrypoint 修正为 postgres）
owner=$(docker exec xadmin-postgresql stat -c '%u:%g' /var/lib/postgresql/data)
chown -R "$owner" ${VOLUME_DIR}/xadmin-postgresql/archive

# 使用新版 compose 时也可直接重建容器：entrypoint 自动修正属主并切换为原子归档命令
docker compose up -d postgresql
```

归档器约 1 分钟内开始追赶（`archived_count` 上涨、`.ready` 归零），随后执行
`psql -c "checkpoint"`（或等自动 checkpoint）让 PG 回收 WAL，`pg_wal` 会回落到
`max_wal_size` 附近。用 `ops/pitr_drill.sh` 复检（已含归档目录可写性探测）。
