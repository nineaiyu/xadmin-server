# 插件框架远程 Linux 实机与跨主机多节点验证（2026-12-19 ~ 2026-12-20）

> 本页是 [plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md) 的远程实机验证分页，
> 记录 Tailscale 内网两台 Linux 节点上的跨主机多节点、干净 Linux 安装/升级、签名包、bwrap 与
> watcher 多 worker 实机结果。验证完成后远端测试容器、数据目录、临时 SSH 密钥与安装产物均已清理。

## 一、环境与隔离范围

- **节点**：`ubuntu`（Tailscale `100.104.141.107` / 内网 `172.16.33.151`，Ubuntu 24.04 x86_64，
  kernel `6.8.0-151-generic`，Docker 29.1.3 / Compose 2.40.3）与 `test`（Tailscale `100.76.34.45` /
  内网 `172.16.33.152`，同内核，Docker 29.10.1 / Compose v5.8.1）；两机同处 `172.16.33.0/24` 内网。
- **隔离**：源码同步至 `/opt/xadmin-verify/`；跨主机验证使用独立容器与共享测试库
  `xadmin_multinode`（PG17 + Redis 8.10.4 临时容器，端口仅内网可达，验证后删除）；
  安装验证使用 `/opt/xadmin/` 与独立容器名前缀，未触碰两机既有业务与既有容器。
- **镜像**：在 `ubuntu` 上由当前工作区源码构建 `linux/amd64` 镜像
  `nineaiyu/xadmin-server:6.0.0`（`Dockerfile-base` + `Dockerfile`；国内源加速仅用于构建期），
  web 镜像由当前 `xadmin-web` 仓库 `Dockerfile`（含 HEAD `default.conf`）与最新前端 `dist` 构建
  `nineaiyu/xadmin-web:6.0.0`；离线镜像包（`scripts/images/*.zst`，共 545 MB）经安装器加载。

## 二、跨主机多节点（ubuntu ↔ test）— PASS

- **制品分发与激活单写**：节点 A（ubuntu）安装启用 `acme_alpha 1.0.0`（generation=1），
  节点 B（test）安装启用 `acme_beta 1.0.0`（generation=2）；两节点 `sync()` 均收敛到同一
  generation=2，插件列表 `acme_alpha` / `acme_beta` 均 `enabled`、`integrity=ok`、`problems=[]`，
  各自本地根目录都出现了对端插件目录（跨主机从 `PackageArtifact` 拉取）。
  `PackageInstallation.path` 仍分别指向原安装节点（`/node-a/acme_alpha`、`/node-b/acme_beta`）；
  `on_activate` 本地标记仅出现在安装节点（A 仅 `activated-acme_alpha`、B 仅 `activated-acme_beta`），
  `activated_generation` 分别 1/2，`activation_claim_generation=-1`（无重复激活）。
- **跨主机版本强收敛**：A 升级 `acme_alpha 2.0.0`（generation=3），B `sync()` 后本地 `acme_alpha`
  自动覆盖为 2.0.0、`applied_generation=3`、`problems=[]`，标记仍仅 `activated-acme_beta`（未重复激活）。
- **跨主机单写者租约**：A 持有租约（owner=`node-a-holder`，epoch=5）；B `lease-try` 等待 1.530s
  后按持有者拒绝（`XADM-PKG-409`）；`kill -9` 强杀 A 持有进程后，B 重新获取等待 2.302s 成功
  （epoch=6 > 5），租约过期接管与 fencing 生效。
- **watcher 驱动出箱**：A 经 `emit_event` 入箱 5 条事件，B 启动 `RuntimePluginHost` watcher
  （`driver=watchdog`，`polls=2`、`watch_events=1`）自动分派并全部消费（`seen_count=5`）。
- **跨主机并发出箱竞争消费**：A 入箱 200 条事件（`mnrace2-*`），A/B 两节点同时以
  `limit=5, sleep=0` 循环 `dispatch_outbox()`；A 消费 110、B 消费 90，合计 200 唯一事件、
  重复 0、缺失 0、多余 0；DB 最终 `total=200 / delivered=200 / pending=0 / dead=0`。

## 三、干净 Linux 安装 / 升级 / 签名包（ubuntu）— PASS

- **离线安装**：将当前构建镜像保存为 `scripts/images/*.zst` 并移除本地同名镜像标签，执行
  `bash ./xadmin.sh install < /dev/null` → `EXIT=0`（离线镜像全部从 zst 加载）；随后
  `bash ./xadmin.sh start` 启动 server / web / celery / redis / postgresql 全部 `healthy`；
  `/api/common/api/health` 返回 `status/db_status/redis_status/celery_status/storage_status` 全 true。
- **Web 健康端点头修复复验**：`GET /web/health/` → 200、`Content-Type: application/json`（无重复）、
  `X-Content-Type-Options: nosniff`、`Referrer-Policy`、完整 `Content-Security-Policy` 均存在；
  `/` 200 text/html、`/robots.txt` 200 text/plain。当前 HEAD 的 `xadmin-web` 配置在本地构建镜像上
  通过（已发布镜像仍待发版包含，见验证页待办 #1）。
- **签名包验签矩阵**：Ed25519 PEM 密钥对；`xadmin_demo_plugin 0.1.0` 签名 / 未签名归档经
  `./xadmin.sh package verify`：正确公钥通过；错误公钥 `XADM-PKG-403`；未签名且默认
  `signed-only` 返回 `XADM-PKG-403`。
- **签名包安装 / 卸载 / purge / upgrade_check 闭环**：`./xadmin.sh package install <signed> --key <pub>`
  → `EXIT=0`，迁移、种子与插件自检通过（doctor：通过 6 / 警告 2 / 失败 0）；`package remove`
  → `EXIT=0`（写入 `.removed` 墓碑、移出 `XADMIN_APPS`、保留数据）；`package purge --dry-run`
  识别墓碑模型 `xadmin_demo_plugin.PluginNote`（表 `xadmin_demo_plugin_pluginnote`）；
  `package purge --backup ... --confirm xadmin_demo_plugin` → `ok=true`、备份 fixture 落盘、
  `audit_log_id=1`；`upgrade_check` 在 remove 后与 purge 后均 `EXIT=0`、`up-to-date`，
  卸载记录仅以「已卸载插件保留记录（不阻断升级）：xadmin_demo_plugin.0001_initial」列出，
  无游离阻断项（表数 112）。
- **生产签名策略与兼容路径**：`xadmin runtime install <unsigned> --dir ...` 在默认 `signed-only`
  下返回 `XADM-PKG-403`；显式 `XADMIN_PACKAGE_SIGNATURE_POLICY=allow-unsigned` 时安装成功；
  签名包带 `--key` 在默认策略下安装成功。
- **平台升级**：`./xadmin.sh upgrade v6.0.0` 完整走通预检（磁盘 ≥5 GiB）/ 备份 DB（1.2 MB dump）
  与配置 / 迁移 + `post_upgrade` / 启动健康校验（容器 healthy + API health 全 true）/ 回滚指引
  打印，探针数据（`Tag` 行）升级后保留；同时验证了无人值守路径
  `INPLACE_ALIGN=1 ./xadmin.sh upgrade v6.0.0 < /dev/null`（安装器主确认在显式开关下跳过，
  否则 `/dev/null` 会按默认 n 退出 3；已补 `set-u-guard` 守卫用例）→ `EXIT=0`、全容器 healthy、
  探针数据保留、回滚指引含本次 DB / 配置备份路径。

## 四、bwrap 与 user namespace 前提（ubuntu）— 7/7 PASS（特权容器 root）

- 镜像内置 `bubblewrap 0.12.0`：`--privileged --user 0` 容器内运行
  `scripts/verify_worker_bwrap_linux.py` → **7/7 PASS**（模块根只读可读、数据目录可写、模块根写入拒绝、
  宿主/工作区秘密文件不可读、断网、`auto/off/wrapper` 选择、真实持久 worker 启停与 `invoke`）。
- **真实宿主机前提（Ubuntu 24.04）**：`kernel.unprivileged_userns_clone=1`、
  `user.max_user_namespaces=63640`，但 `kernel.apparmor_restrict_unprivileged_userns=1`；
  宿主机 `uid=1001` 执行 `bwrap --unshare-all ...` 报 `loopback: Failed RTM_NEWADDR: Operation not permitted`、
  `unshare -Ur` 报 `write failed /proc/self/uid_map: Operation not permitted`；宿主机 root 与
  `--privileged --user 0` 容器 7/7 通过；默认非特权容器（`uid=1001`）探测失败并如实降级
  `effective=none`（`degraded.worker_isolation.active=true`）、第三方 subprocess 在严格模式下被拒。
  结论：目标机需允许非特权 user namespace（或配置经实测生效的 `XADMIN_PLUGIN_WORKER_WRAPPER`，或管理员逐包
  `xadmin package inprocess-opt-in <id>` 走 inprocess；不要以 `--privileged` 或关闭严格模式作为默认方案）。
  `doctor --plugin <id>` 已把「严格模式 + effective=none + 第三方 subprocess」列为阻断项并输出上述处置入口；
  部署前提完整口径见 [plugin-distribution-and-ops.md](plugin-distribution-and-ops.md) §七之二。

## 五、watcher 长时 / 多进程 / gunicorn ASGI 多 worker — PASS

- **多进程共享根浸泡**：`plugin_runtime_watch_soak.py --workers 3 --duration 60 --interval 0.05 --json`
  → `ok=true`、`failures=0`、`elapsed=64.73s`；3 个子进程 `watchdog` 驱动、`polls` 13547~14562、
  `reloads` 848~860、`syncs` 1321~1365、`max_peak_mb=139.85`、`last_errors=[]`（每子进程收敛一致、
  无模块增长 / 线程残留）。
- **长时单进程浸泡（900 秒）**：`plugin_runtime_watch_soak.py --duration 900 --interval 1 --tracemalloc --json`
  → `ok=true`、`cycles=12931`、`reloads=12931`、`state_toggles=2586`、`manual_reloads=1847`、`failures=0`、
  `failure_samples=[]`、`module_growth=0`、`watcher_threads_after_stop=0`、`memory_peak_mb=158.51`、
  `tracemalloc_current_mb=5.591` / `tracemalloc_peak_mb=5.921`、`driver=watchdog`、`polls=20212`、
  `changes=18103`、`elapsed=906.676s`、`cleanup=true`（15 分钟连续驻留）。
- **24 小时天级浸泡（86400 秒，ubuntu）**：容器 `xadmin-soak-24h`（`--network host`、`DEBUG=false`、
  SQLite 本地库 + Redis sidecar `redis:8.10.4` 映射 `127.0.0.1:56379`）内运行
  `plugin_runtime_watch_soak.py --duration 86400 --interval 1 --tracemalloc --json`；
  2026-12-19 03:19 UTC 起至 2026-12-20 03:19 UTC 止，`EXIT=0`、`ok=true`、`elapsed=86402.893s`、
  `loop_elapsed=86400.044s`、`cycles=1675530`、`reloads=1675530`、`state_toggles=335106`、
  `manual_reloads=239361`、`failures=0`、`failure_samples=[]`、`last_error=""`。
  `module_count_initial=1` / `module_count=1` / `module_growth=0` / `module_peak=1`，
  `watcher_alive=true`、`watcher_threads_peak=1`、`watcher_threads_after_stop=0`、`thread_count=11` →
  `thread_count_after_stop=6`、`cleanup=true`；`memory_peak_mb=171.58`、
  `tracemalloc_current_mb=16.356` / `tracemalloc_peak_mb=23.554`；`polls=2502994`、`changes=2345742`、
  `syncs=2345742`、`watch_events=2502995`、`driver=watchdog`。
- **gunicorn ASGI 3 worker 生产形态**：独立数据库 `xadmin_mw_verify` 与共享运行根，容器以
  `start web`（`gunicorn server.asgi:application -k uvicorn_worker.UvicornWorker -w 3`，无 `--reload`、
  `DEBUG=false`）启动；插件注册 runtime 路由 `GET /api/xadmin-ext/mw_plugin/value`。
  热更新前 60 次请求 3 个 worker（pid 35/36/37）全部返回 `v1`（22/18/20）；原子替换 `plugin.py`
  为 `v2` 后 90 次请求同一组 pid 全部返回 `v2`（29/30/31），gunicorn 主进程 pid 未变、无重启、
  日志无异常——多 worker 各自 watcher 独立收敛、无重复托管 / 状态错乱。

## 六、SDK / CLI 干净消费（npm 已发布包）

- `@xadmin-io/sdk@1.0.1` 在全新临时项目 `npm install` 成功（含 6 个 optional peer，共 105 packages）；
  包内 8 个文件与 `verify:sdk:package` 清单一致（`dist/*` + `dist-bundle/*` + `README.md` +
  `package.json`）；`import { defineExtension, PLUGIN_SDK_VERSION } from "@xadmin-io/sdk/bundle"`
  经 Vite 构建成功（产物未残留 `@xadmin-io/sdk` 说明符、无未解析外部依赖）；TypeScript 7.1.2
  `tsc --noEmit` 在仅解析 `vue` 类型 + DOM lib（消费者按需补 CSS 副作用导入声明
  `declare module "@xadmin-io/sdk/bundle/style.css" {}`）下通过。
- `@xadmin-io/cli@1.0.2` 干净安装成功，`xadmin-ext --help` 入口正常输出。

## 七、复跑命令

```bash
# 跨主机多节点：两台同局域网 Linux 节点各跑服务器镜像（DB 控制面），共享 PG/Redis
# 推荐脚本流程见本页验证时的 multinode.py 子命令（install / sync / lease-hold / lease-try /
# outbox-enqueue / outbox-consume / outbox-watch），远端测试后清理容器与数据目录
# 干净 Linux 安装（离线镜像在 scripts/images/*.zst）
cd <installer-dir> && bash ./xadmin.sh install < /dev/null
bash ./xadmin.sh start
# 签名包校验 / 安装 / 卸载后 purge 与体检
bash ./xadmin.sh package verify <signed.xadminpkg> --key <public.pem>
bash ./xadmin.sh package install <signed.xadminpkg> --key <public.pem>
bash ./xadmin.sh package remove <id>
docker exec -i xadmin-server python manage.py xadmin package purge <id> --dry-run --json
docker exec -i xadmin-server python manage.py upgrade_check
# 无人值守升级（显式跳过主确认；等价于交互确认 y）
INPLACE_ALIGN=1 ./xadmin.sh upgrade vX.Y.Z < /dev/null
# watcher 多进程 / 长时浸泡（容器内）
python scripts/plugin_runtime_watch_soak.py --workers 3 --duration 60 --interval 0.05 --json
python scripts/plugin_runtime_watch_soak.py --duration 900 --interval 1 --tracemalloc --json
# 24 小时天级浸泡（独立容器 DEBUG=false + 本地 Redis sidecar；结束后清理容器与 /opt/xadmin-verify）
python scripts/plugin_runtime_watch_soak.py --duration 86400 --interval 1 --tracemalloc --json
```
