---
name: xadmin-troubleshoot
description: 排障、诊断、改完没效果、静默失效、403/菜单不显示、列表空单元格、i18n 回退、E2E 假失败/flaky、测试栈互踩、迁移漂移与升级异常时使用。Use when 线上或本地出现异常、上线后行为不符预期，先要证据再假设、按分诊树定位根因。**边界：版本/镜像/发布链路问题交叉 xadmin-release；安装、升级、备份恢复、回滚的执行动作交 xadmin-deploy；本 skill 负责只读采集、分诊与最小修复验证，不做猜测式改动。**
---

# xadmin 排障与诊断（troubleshoot）

> 适用：xadmin 任意形态（源码开发栈、compose 生产 overlay、Linux 安装器、测试/E2E 栈）的异常定位与修复验证。
> 第一原则：**先证据、后假设；停止猜测式改动**；保留失败现场；一次只改一个变量；修复后补复现用例与回归证据。

## 一、适用与边界

- 适用：改完没效果、403/菜单不显示、列表空单元格、i18n 回退、E2E 假失败/fresh 复用旧进程、测试栈互踩、迁移漂移/存量升级异常、缓存键/生成物漂移、Docker/安装器启动失败。
- 本 skill 做：只读采集、分诊、最小复现、根因定位、最小修复、补守护用例与验证口径。
- **不做**：不自行发版或改发布流水线（→ `xadmin-release`）；不在未读文档情况下执行升级/恢复/回滚等执行动作（→ `xadmin-deploy`）；不删测试、不跳门禁、不重建库来制造绿灯。

## 二、开工必读规则链

1. `AGENTS.md`（工作区根：§八常见陷阱索引、§十一开发与排障工作法、§九验证口径）。
2. `xadmin-server/docs/dev-pitfalls.md`（"没报错但没效果"先查）、`xadmin-server/docs/ai-dev-playbook.md` 缺陷修复章节。
3. `xadmin-server/docs/guide/troubleshooting.md` 与 `xadmin-server/docs/guide/upgrade-faq.md`。
4. `xadmin-client/e2e/README.md`（运行表、陷阱表、历史教训速查）、`xadmin-server/docs/ops/monitoring-stack.md` 与 `observability.md`。
5. 对应现场的权威文档：`docs/architecture/metadata-protocol.md`、`permission.md`、`docs/ops/upgrade-stock.md`、`upgrade-5.0.md`、`pitr.md`、`docs/ops/workspace-health.md`，以及 `xadmin-installer/AGENTS.md`。
6. 先看状态：`git -C <repo> status --short`、`docker compose ps`；确认谁改过什么、进程是否已重载，再排查。

## 三、分诊树（按层逐步排除）

| 层级 | 先问 | 只读采集 |
|---|---|---|
| 规则层 | 是否符合项目约定/门禁？ | 读 AGENTS、playbook、`docs/guide/troubleshooting.md`；查是否踩"常见陷阱" |
| 环境/进程 | 服务是否健康、是否已重载、端口/依赖是否就绪？ | `docker compose ps`；`docker logs <container>`；`python manage.py doctor`；health 端点；`bash ops/check_celery.sh [celery\|heavy]` |
| 数据/种子/缓存 | 种子是否复灌、缓存是否旧值/旧键、测试库是否被污染？ | `python manage.py load_init_json --check`；`sync_menu_permissions --dry-run`；`sync_field_permissions --dry-run`；清缓存后重试 |
| 配置/权限 | 权限点是否入库、角色是否授权、配置是否生效、环境变量是否注入？ | 权限种子文件、用户角色、`doctor`、配置源与生效位置 |
| 契约/代码 | 契约漂移？序列化器/视图层缺字段或未混入 Action？迁移漂移？ | `makemigrations --check --dry-run`；`pnpm check:contract`；`workspace_health.py --tier fast`；读相关代码与测试 |
| 测试数据/负载 | 是否复用旧进程、并发互踩、种子重复、分页/时序/资源不足？ | 复跑隔离 spec/单测、fresh 变体、查看 E2E 日志与截图、`pg_stat_activity`、资源占用 |

- 命中即停：定位到某一层后**先在该层取足证据再改**，不要跨层乱改。
- 一次一变量：每次只改一个假设变量并立即验证，保留失败现场日志/请求/堆栈。

## 四、常规只读采集命令（先跑这些）

```bash
# 在工作区/对应子仓根目录执行
git -C <repo> status --short
docker compose ps
docker logs --tail 200 xadmin-server
curl -fsS http://127.0.0.1:8896/api/common/api/health
docker exec xadmin-server python manage.py doctor
docker exec xadmin-server python manage.py upgrade_check
docker exec xadmin-server python manage.py load_init_json --check
docker exec xadmin-server python manage.py sync_menu_permissions --dry-run
docker exec xadmin-server python manage.py sync_field_permissions --dry-run
docker exec xadmin-server python manage.py makemigrations --check --dry-run
python scripts/workspace_health.py --tier fast        # 跨仓一致性（server 仓根）
```

- 日志：`data/logs/server.log`、`drf_exception.log`、`unexpected_exception.log`；用响应头/请求 ID 关联（`X-Request-Id`）。
- 未激活 `.venv` 时，后端命令前加 `uv run`；`<repo>` 与 `<container>` 以实际现场为准。

## 五、常见现场速查

| 现象 | 高概率根因 | 处置 / 验证 |
|---|---|---|
| 改完没效果 | 后端未重启/未重载；Celery/Beat 未重启；种子改了未复灌；配置改了但运行时读旧值或缓存；生产 overlay 改 `config.yml` 无效；新增 app 未登记 `XADMIN_APPS`；镜像形态仍跑旧镜像 | `docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy`（Celery 任务/配置变更加 `xadmin-celery-beat`）；种子 `load_init_json --check` → `load_init_json` → 重启；确认配置生效位置；清缓存；镜像形态需重建。注意 `dev_up.sh --hot` 只让 web 热加载，不代表后端生效 |
| 403 / 菜单不显示 | 权限点是数据未入种子；`sync_menu_permissions` 有缺口；角色未授权；同一 `(path, method)` 登记多权限码互相覆盖；升级后未 `post_upgrade`；字段/菜单模型回填未做 | 查 `<app>/seeds/menu.json`、`menumeta.json`；`sync_menu_permissions --dry-run` 确认缺口 0；复核授权；升级场景 `post_upgrade` + 重启；新增/改名权限点用 `--update-seed` 回写 |
| 列表空单元格 / 列缺失 | 视图未混入 `SearchFieldsAction` + `SearchColumnsAction`，或缺 `table_fields`/`filterset_class`；序列化器字段缺失；角色字段白名单未回填；契约漂移 | 按 `docs/architecture/metadata-protocol.md` 检查视图能力混入与 `table_fields`；`sync_field_permissions --dry-run` 后 `--update-seed`；前端 `pnpm check:contract` |
| i18n 回退英文 | `.mo` 未编译（本地无 gettext 或未跑 `compilemessages`）；zh `.po` 缺译文；测试断言未兼容双语 | `python manage.py compilemessages`（`post_upgrade` 含）；`scripts/check_i18n_catalog.py`；用例断言用双语写法 |
| E2E 假失败 / flaky | 复用旧后端进程（18896）或旧前端（8848）导致改动未生效；数据污染（种子重复、分页首屏陷阱）；双浏览器共享库相互干扰；负载或异步时序；`pnpm test:e2e -- <spec>` 实际跑全量 | 改了后端必须用 `fresh` 变体：`pnpm test:e2e:fresh`；定向 spec 用 `node scripts/e2e-run.mjs run e2e/xxx.e2e.ts --project=chromium`；单 spec 隔离复跑仍失败才按回归处理；用例保持幂等、唯一命名、自清理；查 `e2e/README.md` 陷阱表；`pnpm test:e2e:quarantine` 识别已知不稳定项；保留 trace/截图/日志 |
| DB/Redis 测试栈互踩 | 两轮 pytest 并发，`django_db_setup` 互相 DROP/CREATE 测试库；xdist worker 超硬上限 15；残留旧测试环境 | 同一测试栈只跑一轮 pytest；默认 8 worker，**15 是硬上限**（每 worker 独占 Redis 逻辑库）；不设 `XADMIN_ALLOW_CONCURRENT_PYTEST=1`；环境脏用 `bash xadmin-server/ops/test_env_reset.sh` 重置；E2E 独立库 `xadmin_e2e` |
| 迁移漂移 / 存量升级异常 | 模型变更未生成迁移；存量库旧基线或数据漂移；迁移报 "Table already exists"/"不存在"；多副本抢跑迁移；升级缺 `post_upgrade` | `makemigrations --check --dry-run` 必须 `No changes detected`；`upgrade_check` 看结论（`legacy-inplace-capable` 走 `legacy_align` 先探后 apply；`schema-drift`/`legacy-chain*` 按升级文档分流，勿手工 migrate 或删历史迁移记录）；单实例迁移；升级后 `post_upgrade`；菜单 403/API 404 先确认 API 前缀迁移与种子回填 |
| 缓存键 / 生成物漂移 | 缓存键未登记或前缀不合规；清缓存不彻底；契约/版本/权限种子/CSP 跨仓不一致；前端生成物与后端契约不同步 | `python scripts/check_cache_keys.py --strict`；`python scripts/workspace_health.py --tier fast`；接口或元数据变更先改 `docs/schema/` 再 `pnpm sync:contract`；`pnpm check:version` / `check:contract` |
| Docker / 安装器失败 | fail-fast 配置缺失（`SECRET_KEY`、`ALLOWED_HOSTS`、`CAPTCHA_TICKET_SECRET`，或 compose 缺 `DB_PASSWORD`/`REDIS_PASSWORD`）；`USER 1001` 数据目录权限；`pg_wal` 归档目录属主；nginx 上游解析失败；安装器磁盘/镜像/`set -u` 陷阱；镜像同步缺失 | 看 `docker logs` 与安装器输出；`./xadmin.sh status`、`./xadmin.sh version`；补齐配置后重启；`chown 1001:1001` 数据目录；归档目录属主修复见 `pitr.md`，**不删 `pg_wal`**；安装器检查磁盘 ≥5GiB、`check_images.sh --check-mapping`、镜像仓同步；在干净机复跑 `quick_start.sh` |

## 六、现场记录与最小复现

每次排障先留一份可复核的记录，再动手：

- **现象**：发生时间、环境形态、访问入口与账号角色、期望与实际结果；截图/录屏/响应体与状态码。
- **现场**：相关 `git -C <repo> status --short`、最近重启/升级时间、容器状态与日志尾部、浏览器控制台/网络面板、`X-Request-Id` 关联的服务端日志行。
- **复现**：最小命令或单测/单 spec；无法稳定复现时记录触发条件与频率，并保留失败现场（不先重启、清库或重装）。
- **假设与证据**：每条假设对应采集到的证据与排除理由；一次只验证一个变量。

补充只读采集（按现场选用，不要一次全跑）：

```bash
# 后端服务/安装器形态
./xadmin.sh status && ./xadmin.sh version            # Linux 安装器目标机
docker compose ps && docker logs --tail 200 <container>
python manage.py check --database default
python scripts/check_cache_keys.py --strict          # 缓存键登记（server 仓根）
# 前端与 E2E（xadmin-client 仓根）
pnpm check:contract && pnpm check:version
node scripts/e2e-run.mjs run e2e/xxx.e2e.ts --project=chromium
# 安装器脚本自检（xadmin-installer 仓根，只在被授权改动脚本时）
bash -n xadmin.sh && bash .github/scripts/set-u-guard.sh && bash .github/scripts/https-cert-guard.sh
```

## 七、最小复现与修复闭环

1. **能复现的先固化**：写失败用例或最小命令；不能复现的先用日志/请求/截图固化现场，不猜。
2. **缩小范围**：稳定复现 → 缩到单测/单文件/单 spec/单请求 → 判定是代码、数据、环境还是负载。
3. **一次一变量**：改后立即验证；不要先重启、清库、重装来"看看好没好"——那会覆盖现场证据。
4. **最小修复**：遵循 `docs/ai-dev-playbook.md` 缺陷修复流程；契约 → 后端 → 前端 → 权限/种子按层推进；修复缺陷先补能复现的守护用例；同步更新必要断言。
5. **回归与门禁**：跑与该改动对应的最小测试集；涉及后端运行时按 §五重启并在真实运行环境验证；涉及跨仓一致性跑 `workspace_health.py --tier fast`；不以单测代替真实环境验证。
6. **记录**：在工单/台账/报告中写清现象、复现命令、根因、修复 commit、验证证据与遗留项。

## 八、红线与禁止动作

- 不删测试、不跳门禁、不放宽断言、不注释守护、不重建库/重置种子来掩盖失败（不制造假绿）。
- 不伪造证据；未实际执行的验证写成"未验证"；不把猜测当结论。
- 不动工作区他人未提交改动；不回滚、不 stash、不覆盖；不 `--force`、不 `--amend`、不改 `git config`。
- 不随意清理生产数据/缓存/日志/备份；破坏性操作先确认并给出回滚；删除文件走工作区 `_delete/`，不 `rm -rf`。
- 不绕过 `upgrade_check`、不修改已发布迁移、不手改 `.env`；不在源码/种子/文档写真实凭据或台账编号（台账编号仅限 `docs/plans/`、`docs/adr/`、说明文档与 commit message）。

## 九、验证与证据口径

- 每条结论给出**命令 + 关键输出**（日志行、断言、状态码），并标明发生在哪个环境。
- 修复证据 = 失败复现用例（修前红）→ 修复后转绿 → 受影响门禁/回归结果 → 真实运行环境验证（接口/页面/E2E/健康检查）。
- 环境类问题（测试栈未起、端口占用、依赖缺失）单列，不混入代码回归结论。
- 本 skill 未对当前工作区执行任何测试或排障命令；文中命令仅为执行口径。

## 十、停止与升级条件

- 一轮排查无进展：停止继续改，汇报已排除假设、已采集证据与下一步所需信息。
- 环境失败（依赖未启动、浏览器路径、容器/网络不可用）最多重试一次，仍失败则记录并降级；不反复重跑整套验证。
- 出现数据损坏风险、安全事件、凭据泄露、需要跨仓/发布链路变更，或需破坏性恢复 → 停止并升级给用户/对应 skill。
- 耗时明显超预期时先停下调整验证策略，不继续叠加步骤。

## 十一、收尾与交付清单

- [ ] 已按分诊树给出根因（或明确未能定位的层级与证据）；
- [ ] 失败复现用例已补，修复后通过；相关测试/门禁/跨仓检查结果齐全；
- [ ] 后端改动已按形态重启或重建，并在真实运行环境验证；E2E 改动按需跑 fresh；
- [ ] 现场证据已保留，临时进程/容器/脚本已停止或说明归属；
- [ ] 未验证项、环境限制、后续跟进人写明。

## 十二、跨 skill 路由

- 发布窗口、version/tag、镜像构建与阿里云同步失败 → 加载并切换到 `xadmin-release`（同步补跑、发布台账）。
- 需要执行安装、升级、备份恢复、回滚或环境部署配置 → 加载并切换到 `xadmin-deploy`；本 skill 只给定位结论与验证口径。
- 一般功能开发与门禁 → 按 `AGENTS.md` 与 `xadmin-server/docs/ai-dev-playbook.md` 执行。
