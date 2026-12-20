# 插件 CLI 与 HTTP 管理端点参考

> 插件运行时框架的**命令行、HTTP 端点、环境变量与 watcher 浸泡脚本**参考，以代码为准。
> 后端 SDK 核心见 [plugin-api-reference.md](plugin-api-reference.md)；前端 SDK 见 [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)；
> 架构与流程见 [plugin-framework.md](../architecture/plugin-framework.md)；上手见 [plugin-quickstart.md](plugin-quickstart.md)；
> 能力边界见 [plugin-limitations-and-roadmap.md](plugin-limitations-and-roadmap.md)，专项验证与遗留待办见
> [plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md)。

## 一、CLI 参考

入口：`manage.py xadmin`、console script `xadmin` 或 `python -m xadmin_cli`。`DJANGO_SETTINGS_MODULE` 显式照用；未设时发现 `server.settings` 否则回退 `xadmin_cli.minimal_settings`（零宿主：文件类命令/`dev init/once` 可用；`dev up` 无宿主 `manage.py` 走最小运行时 Docker，`--host-repo` 显式宿主仓）。`--json` stdout 仅单 JSON；退出码 `0`/`1`/`2`。

**独立分发**：`xadmin` console script 由 `packages/xadmin-cli`（`xadmin_cli.entrypoint:main`）唯一声明；`uv build --package xadmin-cli` 可离线构建。

### `xadmin dev [--policy dev|strict] <plugin_dir> [--once] [--json] [--interval <秒>]`

- 校验清单 → 独立 `PluginRuntimeManager` 注册 / 加载 / 启用 → 输出状态、扩展点贡献、服务计数、能力与健康快照；退出移除插件（不写 `.runtime-state.json`、不访问数据库、不改宿主配置）。
- 子命令独立解析器：默认调试 `xadmin dev <plugin_dir> [--policy] [--once] [--interval] [--json]`；`init|up|clean` 各自 parser 支持 `--help`，选项互不串用（如 `dev init --once` 报错码 2），`xadmin dev --help` 列子命令；仅**非真实目录**的 `init`/`up`/`clean` 位置参数按子命令（同名目录用 `./init` 调试）。
- `--policy dev|strict`（默认 `dev`）：`dev` 用 `PermissionPolicy(dev_mode=True)`（敏感扩展点免开关、不强制授权 / 执行信任；越权 `XADM-PKG-410`）；`strict` 与生产托管一致（`enforce_trust`/`enforce_grants`、敏感点需 host opt-in，无 DB 账本时未托管包按空授权 fail-closed）。两种策略均按严格策略复核并输出 `strict_warnings`（敏感扩展点、inprocess 未授权、subprocess 无隔离、授权缺口）。
- `--once`：只跑一次并退出（成功 `0` / 失败 `1`；清单非法 `state="invalid"`，加载 / 启用失败 `state="failed"`）。
- 非 `--once`：单线程轮询（`--interval` 默认 `0.5` 秒，最小 `0.01`），变化 `reload()` 并输出事件；`KeyboardInterrupt` 优雅退出（`0`）。
- `--json`：单次一个 JSON；监听模式按行 JSONL（每事件一行合法 JSON），问题写 stderr。
- JSON 字段：`ok`、`plugin_dir`、`package_id`、`name`、`version`、`state`、`enabled`、`status`（`PluginStatus.to_dict()` 或 `null`）、`policy`、`policy_note`、`strict_warnings`、`registered`（含 `routes` 计数）、`services: {"count": n}`、`extensions`（`point_id`/`contribution_id`/`version`/`priority`/`metadata`）、`capabilities`、`health`、`problems`；监听事件另含 `"event": "initial" | "reload"`。

### `xadmin dev init [--dir <path>] [--force] [--preset core|standard|full] [--json]`

生成最小开发工作区（默认 `./xadmin-dev`，`--preset` 取 `MODULE_PRESET` 默认 `core`；`plugin_dir` 传 `init` 等价）：`config.yml`（`MODULE_PRESET`、`XADMIN_APPS: []`、`XADMIN_PLUGIN_RUNTIME_DIR: <root>/plugins_runtime`、`XADMIN_PLUGIN_RUNTIME_STATE_BACKEND: file`）、`README.md`（`xadmin dev up` 与 `ops/dev_up.sh --hot` 二选一）、`plugins/.gitkeep`、`plugins_runtime/.gitkeep`。目标非空且未 `--force` 返回 `XADM-PKG-429` 且不写文件；`--force` 仅覆盖生成文件。`--json` 载荷 `{ok, root, preset, files, next_steps}`；退出码 `0`/`1`。

### `xadmin dev up [--dir <path>] [--port 8896] [--host 0.0.0.0] [--with-demo] [--no-serve] [--dry-run] [--isolated-db] [--db-name <name>] [--container] [--container-image <image>] [--container-network <net>] [--container-name <name>] [--runtime-image <image>] [--host-repo <path>] [--json]`

一键起本地开发宿主：补齐工作区（已有 `config.yml` 不覆盖）→ `migrate` → `load_init_json` → 可选 `seed_demo_all`（`--with-demo`，`admin/admin123`）→ 子进程 `manage.py runserver <host>:<port> --noreload`（注入 `XADMIN_PLUGIN_RUNTIME_DIR`、`XADMIN_PROCESS_ROLE=web`）。`--isolated-db` 确保独立库（缺省 `xadmin_dev_<8位sha1>`，仅 PostgreSQL，`xadmin dev clean` 清理）；`--container` 用独立 Docker 容器（默认 `nineaiyu/xadmin-server:<宿主版本>`，本地 `--container-image xadmin-server:latest`，挂载 repo/workspace，Ctrl-C `docker stop -t 5`）；无宿主 `manage.py` 走最小运行时（镜像 `--runtime-image` > `XADMIN_RUNTIME_IMAGE` > 默认，`--host-repo` 指定宿主仓）。失败码：`429` 工作区、`430` 库名、`431` 建/删库、`432` 缺 `manage.py`/`--host-repo`、`433` Docker 不可用、`434` 容器启动、`435` 管理命令、`436` 宿主进程启动/非零退出。`--dry-run`/`--no-serve` 只打印计划/只准备库种子（载荷含 `steps`/`warnings`/`next_steps`）。

### `xadmin dev clean [--dir <path>] [--db-name <name>] [--confirm <db_name>] [--dry-run] [--json]`

删除 `dev up --isolated-db` 独立库（省略 `--db-name` 按工作区派生 `xadmin_dev_<8位sha1>`，仅 PostgreSQL；不存在幂等）。非 `--dry-run` 须 `--confirm <db_name>` 精确匹配否则 `XADM-PKG-407`；`--dry-run` 只探测（`database`/`exists`/`would_drop`）；删除前终止连接，库名非法 `430` / 删除失败 `431`；`--json` stdout 单 JSON。

### `xadmin runtime ...`

通用参数 `--dir <root>`（省略取 `XADMIN_PLUGIN_RUNTIME_DIR`，再 `<PROJECT_DIR>/plugins_runtime`）、`--json`。`clear-storage` 的 `--collection` 非法 → `XADM-PKG-409`，空 package id → `XADM-PKG-102`。载荷 `plugins` 条目含 `id/version/state/enabled/desired_enabled/available/path/error/error_details/integrity/observed/drift/runtime_capabilities/requires_restart`（`error_details: [{source, code, message}]`；非法清单 `state="invalid"`）。

| 子命令 | 参数 | 行为 / 载荷要点 | 退出码 |
| --- | --- | --- | --- |
| `list` | `[--dir] [--json]` | **只读**：`{ok, dir, order, plugins, problems}`；条目含 `integrity`、`error_details` | 0/1 |
| `status <id>` | `[--dir] [--json]` | 同 `GET /api/xadmin/plugins/<id>`（含 `watcher`、`integrity`、`error_details`、`degraded`）；未找到 `XADM-PKG-301` | 0/1 |
| `health` | `[--dir] [--url] [--token] [--json]` | **当前 CLI 进程视角**（`perspective`/`note`）；`{ok, degraded, root, watching, watcher, order, counts, desired, actual, drift, observed, plugins, error_details, problems, manager}`；未加载插件时 `watching=false`/`polls=0` 正常 | 0/1 |
| `verify <id>` | `[--dir] [--json]` | 按制品锚点复核本地与前端目录（全文件 / 多余 / 符号链接 / 清单身份）：`integrity`（`ok`/`mismatch`/`skipped`/`unavailable`）；策略 `XADMIN_PLUGIN_LOCAL_VERIFY`；不一致 `XADM-PKG-402` | 0/1 |
| `routes` | `[--url] [--token] [--json]` | **当前 CLI 进程视角**路由表只读快照：`{ok, routes[], perspective, note}`，条目含 `pattern/methods/package_id/name/requires_auth/public/permission/metadata` | 0/1 |
| `metrics` | `[--format prometheus\|json] [--url] [--token] [--json]` | **当前 CLI 进程视角**本进程指标（`{ok, format, metrics, perspective, note}`）；运行中服务抓 `GET /api/common/api/metrics` | 0/1 |
| `enable <id>` | `[--dir] [--json]` | 校验存在与阻塞问题 → 持久化启用意图 → `sync()`；失败回滚；载荷 `action="enable"`、`plugin`、`plugins`、`problems`、`server_apply="next-poll"`（服务下轮询周期收敛） | 0/1 |
| `disable <id>` | `[--dir] [--json]` | 移除启用意图并停用 / 卸载；未找到 `XADM-PKG-301`；`server_apply="next-poll"` | 0/1 |
| `reload <id>` | `[--dir] [--json]` | 热重载（未注册先 `sync()`；保留启用状态；失败回滚）；写按包重载标记（权限代次），watcher 只热重载该包；`server_apply="next-poll"` | 0/1 |
| `rollback <id>` | `[--dir] [--json]` | 把 `<root>/.history/<id>/` 最新历史换回 `<root>/<id>` 并 `sync()`（保留启用状态；同步失败尝试换回原版）；无历史 `XADM-PKG-409`，未知 `XADM-PKG-301`；载荷 `action="rollback"`、`server_apply="next-poll"` | 0/1 |
| `install <archive.xadminpkg>` | `[--dir] [--enable] [--force] [--key <pubkey>] [--trusted-keys <dir>] [--signature-policy <signed-only\|allow-unsigned>] [--json]` | 校验（401/402/403）→ 安全解包 → 兼容 → 原子替换 `<root>/<package_id>/`（旧版入 `.history`，留最近 2 份）；已存在未 `--force` `409`；`--enable` 失败回滚；`--key` 优先可信公钥目录；载荷同安装（含 `frontend`/`signer_key_id`） | 0/1 |
| `upgrade <archive.xadminpkg>` | `[--dir] [--key <pubkey>] [--trusted-keys <dir>] [--signature-policy <signed-only\|allow-unsigned>] [--json]` | 覆盖安装并保留启用状态（旧版入 `.history`）；版本变化热更新 / 同版本热重载；`action="upgrade"`，载荷同 `install` | 0/1 |
| `clear-storage <id>` | `[--collection <name>] [--dir] [--confirm <id>] [--dry-run] [--json]` | 清理 runtime 存储（省略 `collection` = 全部）；`--dry-run` 只计数；非 dry-run 需 `--confirm <id>` 否则 `407`；目录不存在也可清；写审计 | 0/1 |
| `remove <id>` | `[--dir] [--confirm <id>] [--json]` | 卸载（删目录 / 历史 / 启用意图 / 安装记录 / 制品）；缺 / 不匹配 confirm `XADM-PKG-407`；未知 `301`；写 `remove` 审计 | 0/1 |

**进程视角与 `--url`**：`routes`/`metrics`/`health` 默认读**当前 CLI 进程**（空正常、不联网）；加 `--url <base_url>` 与 `--token <tok>`（缺省 env：`routes`/`health` 用 `XADMIN_API_TOKEN`，`metrics` 用 `XADMIN_API_TOKEN`/`METRICS_TOKEN`；`--token` 优先）后只读 GET：`routes`→`/api/xadmin/plugins/routes`（`Authorization: Pat`）；`health`→`/api/xadmin/plugins/health`（PAT；退出码随远端 `ok`）；`metrics`→`/api/common/api/metrics`（`Authorization: Bearer`；Prometheus 原文 + `# perspective: server` 或 JSON `metrics`/`metrics_text`，需 `METRICS_ENABLED=true` 与 `METRICS_TOKEN`）。载荷带 `perspective:"server"`/`source_url`/`endpoint`/`note`；失败（4xx/5xx/连接/非 JSON/非法 URL）返回 `XADM-PKG-439`、非零码、无 traceback；省略 `--url` 行为不变。

`health`/`status` 顶层 `degraded` 三项（`list` 不含）：`permission_ledger {active,message,since,failures,last_success_at}`、`integrity {active,mode:strict|warn|off|unknown,unavailable,mismatch,message}`、`worker_isolation {active,configured,effective,available,message}`；`health.ok` 仍只由 problems/errors 决定。

**统一归档前端联动安装**：含 `frontend/` 时校验并安装到 `<extensions_dir>/<ext_id>/<version>/`（默认 `settings.BASE_DIR/extensions`），失败回滚；载荷 `frontend`/`frontend_id`/`frontend_version`/`frontend_trust`/`frontend_trusted`/`frontend_signer`/`extensions_dir`/`signer_key_id`；内层清单按全局策略校验（`signed-only` 未签/未受信 `XADM-PKG-403` 且不落位一半）。**制品库**：写 `PackageArtifact`（`XADMIN_PLUGIN_ARTIFACT_MAX_BYTES` 默认 20 MiB；超限且无 `XADMIN_PLUGIN_ARTIFACT_DIR` 回退时安装失败 `XADM-PKG-427`）并按最新 sha 清理旧制品供其它节点 `sync()` 拉取。

### `xadmin extension ...`

管理前端 runtime 扩展离线产物（`xadmin-ext`/`pnpm build:runtime-extension` 输出 `<out>/<id>/<version>/`），托管目录默认 `<BASE_DIR>/extensions`；`--json` 单 JSON。子命令：`list`（双布局：`id`/`version`/`path`/`layout`/`trust`/`trusted`/`signed`）；`verify <built_dir>`（清单/相对路径/`files` SHA-256/未声明文件与符号链接/Ed25519；`signed-only` 拒未签）；`install <built_dir>`（冲突 `XADM-PKG-409`）；`remove <id> [--version <v>]`（不存在 `XADM-PKG-301`）；`pack <built_dir> --output <zip>`（先 `verify`，`<id>/<version>/...` 布局）；`publish <built_dir> --url <host_base_url> [--token <bearer_token>] [--force]`（校验打包 → `POST <url>/api/xadmin/extensions-admin/install` multipart + `Authorization: Bearer`；令牌 `--token` > `XADMIN_EXT_PUBLISH_TOKEN`；本地失败 `XADM-PKG-437`，远端问题码原样保留）。均支持 `--trusted-keys`/`--signature-policy`。

**两种前端打包物**：`xadmin extension pack` 打独立 zip（`extension publish` 路）；`package build --frontend-dir` 打统一归档 `.xadminpkg`（fullstack 路，`runtime install/upgrade` 随包联动安装）。两者最终落 `<extensions_dir>/<id>/<version>/`；统一归档内层 `xadmin.extension.json` 同按签名策略校验（`signed-only` 缺签/未受信 `XADM-PKG-403`，外层签名只保证归档完整性）。

### `xadmin distro ...`

`plan`/`build --output <lock> [--force] [--package-disable <list>]`/`verify <lock> [--runtime-dir <root>]`/`export <lock> --output <tar.gz> [--artifacts <dir>] [--force]`/`inspect <bundle>`/`apply <lock|bundle> --dir <root> [--artifacts <dir>] [--enable] [--dry-run] [--json]`：锁、离线介质与消费端（锁内 `packageDisable` 记录摘除包）。输出已存在 `421`、锁非法 `406`、锁漂移/运行期不一致 `438`、模块/摘包组合非法 `103`、缺制品 `401`；`export --artifacts` 只打包锁内包 id 的 `.xadminpkg`（锁外跳过记 `warnings`/`skipped_artifacts`）。**对账**：`verify --runtime-dir` 只读比对运行时根清单/`.runtime-state.json`、`resolve_modules()` 与锁内模块/包集合，漂移报 `438` 带 `drift`/`runtime`。**消费端**：`apply` 接受锁/介质 `tar.gz`/目录，复用 `verify` 校验并核对 `*.xadminpkg`，经 `RuntimePluginHost` 落位 `<root>/<id>/`（同版本跳过；`--enable` 走严格门禁；`--dry-run` 只出 `plan`）；载荷 `{ok, action, source, dir, dry_run, enable, drift, applied[], enabled[], problems}`，失败退出码 1。

**状态后端与代次**：直接构造 `RuntimePluginHost` 默认 `file`；`get_runtime_host()` / CLI 用 `auto`（`XADMIN_PLUGIN_RUNTIME_STATE_BACKEND`，非法回落 `auto`；显式 `db` 不可用抛错）。DB 控制面（迁移 `0008`）；`db_update_state` 锁行更新并递增激活代次，授权变更推进 `permission_generation`；`sync()` 载荷含 `generation`/`state_backend`/`activated`/`reloaded`/`permission_reload_failed`；`on_activate` 经 `claim_activation_state` 租约 + `commit_activation`（失败回滚退避），权限重载失败 fail-closed 留 dirty。**存量文件 → DB 迁移**：`import_file_state(root, *, force=False)`/`ensure_file_state_imported(root)` 首次导入 `.runtime-state.json`。
**单写者租约锁**：`control_plane_lock(owner, lease_seconds=300, timeout=10.0, required=False, renew_interval=None)` 基于 `leader_id` + `lease_expires_at`（短事务持行锁；忙 `XADM-PKG-409`；同 owner 可重入；DB 不可用 no-op，`required=True` 抛错）；后台线程续租。接入 `install_archive`/`upgrade_archive` 与 `package install|upgrade|remove|purge`（非 dry-run）；文件状态后端另持 `<root>/.control-plane/install-<id>.lock` 的 `flock`。**边界**：进程退出/强杀后租约到期失效；非 POSIX 无文件跨进程锁。

### `xadmin_outbox <list|dispatch|dead-letters|replay> [event_id] [--status] [--limit] [--loop] [--interval] [--json]`

领域事件出箱运维（`--limit` 默认 100，`--status` 仅 `list` 有效）：

- `list [--status <s>] [--limit N]`：`{ok, items, count}`，条目含 `event_id/name/version/source/payload/status/delivered_handlers/failed_handlers/attempts/max_attempts/next_retry_at/last_error/created_at/updated_at/delivered_at`；`dead-letters` 等价 `list --status dead`。
- `dispatch [--limit N] [--loop [--interval 5]]`：调 `dispatch_outbox(limit=N)`（回收过期租约 → 领取本进程有订阅方未处理的行 → 跳过已处理订阅方 → 完成 / 合并 / 退避 / 死信），载荷统计 `{ok, disabled, claimed, delivered, merged, failed, dead, pending_released, skipped_no_handlers, lease_reclaimed, errors}`；`--loop` 每轮一行 JSON，SIGINT / Ctrl-C 干净退出；`ok=false` 退出码 1。
- `replay <event_id>`：调 `replay_dead_letter(event_id)` 把 `dead` 复位 `pending`（`attempts=0`、清 `last_error`）；缺 `event_id` 或目标不存在 / 非 `dead` 报错退出码 1。
- `purge [--older-than-days N]`：调 `purge_delivered_outbox(older_than_days)` 清理超过保留期的 `delivered` 行（缺省 `XADMIN_EVENT_OUTBOX_RETENTION_DAYS`，默认 7 天），载荷 `{ok, action, purged, older_than_days}`；`dead`/`pending` 保留。
- 自动分派：watcher `_poll_once()` 与 devtools 周期任务 `dispatch_event_outbox_job` 经 `maybe_dispatch_outbox(limit=...)` 按 `XADMIN_EVENT_OUTBOX_DISPATCH_INTERVAL_SECONDS` 节流，并按 `XADMIN_EVENT_OUTBOX_PURGE_INTERVAL_SECONDS` 顺带清理；无 celery 用 `dispatch --loop`。**投递语义**：`emit_event` 先本地同步分发再入箱，同一事件对每个订阅方恰好处理一次（本地失败至少一次）——出箱只补投给尚未处理它的订阅方，本进程订阅方都已处理的行不领取；入箱失败计数见 `outbox_enqueue_failure_stats()`。

### `xadmin package create <name> --template ...`

`--template` 取 `fullstack`/`fullstack-runtime`/`backend`/`adapter`/`widget`（省略默认）。通用参数：`--with-demo-model`、`--no-frontend`、`--path <输出根>`、`--frontend-root <根>`、`--host <版本区间>`（省略推导 `>=主.次,<下一主版本`，回落 `>=6.0,<7`）、`--trusted-inprocess`（等价 `XADMIN_PACKAGE_TRUSTED_INPROCESS=1`）、`--force`、`--dry-run`、`--json`；前端仓根优先级 `--frontend-root` > `XADMIN_CLIENT_DIR` > 同级 `xadmin-client`。命名归一：`my-notes`/`my_notes` → 包 id `my_notes`、组件 `MyNotes`、前端目录 `my-notes`，缺省输出 `<宿主工程>/plugins/<dir>`。`--json` 载荷 `{ok, package_id, files, manifest, problems}`；目标非空且未 `--force` 报 `XADM-PKG-301`。`--help` 与模板 README 首段含「模板 → 信任模型 → 启用命令 → 是否重启」表；`permissions`/`sandbox` 只约束 runtime `plugin.py`。

| 模板 | 后端 / 前端产物 | 清单要点 |
| --- | --- | --- |
| `fullstack` | v2 骨架（`xadmin.json`（含 `modules`）/ `apps.py`/`config.py` / 迁移 / 种子 / 测试）+ `plugin.py`；`--with-demo-model` 追加示例 | 有前端仓根时生成 `src/extensions/<dir>/`；缺根仅后端并告警；`backend.apps=(id,)`、`modules` 1 个、`seeds=("seeds",)`、`permissions=["extension.register","event.subscribe"]`（`--trusted-inprocess` 另含 `service.register`）、`sandbox` `{"mode":"subprocess","timeoutMs":5000,"maxConcurrency":4}` |
| `fullstack-runtime` | 独立前端源码（包根 `frontend/`）+ 运行时 `plugin.py`（默认 `subprocess`；`--trusted-inprocess` 仅声明）+ 冒烟；无需宿主前端仓；`--with-demo-model` 追加模型 / CRUD / 迁移 / 权限点 | 包根 `frontend/`：`xadmin.extension.json`/`entry.ts`/`style.css`/`locales/`/`README.md`；`sandbox.mode="subprocess"`、`backend.apps=()`、`frontend.mode="runtime"`、`frontend.extensions=<dir>`、`permissions=["extension.register"]`、`runtime.capabilities=["menus","extensions","frontend"]`；`--with-demo-model` 时 `backend.apps=(id,)`；与 `--no-frontend` 同用 `XADM-PKG-001` |
| `backend` | 同 `fullstack` 后端 + `plugin.py` | 强制不生成前端（`frontend.extensions=""`）；同 `fullstack`（不含 `service.register`） |
| `adapter` | `pyproject.toml`/`README.md`/`__init__.py`/`xadmin.json`/`apps.py`/`adapter.py`（`register_adapter()` + `register_capability`）/ 冒烟 | `backend.apps=(id,)`、无 `modules`/`seeds`；不声明 `permissions`/`sandbox`（宿主源码 Django app 通道，`apps.py::ready()` 登记） |
| `widget` | `pyproject.toml`/`README.md`/`__init__.py`/`xadmin.json`（无 `apps`）/ 冒烟 | 必须前端仓根：`src/extensions/<dir>/`（`index.ts` 用 `defineExtension` + `registerExtension` 贡献 `shellSlots: navbar-actions`、`Widget.vue`、`style.css`、`README.md`、`locales`）；`frontend.extensions=<dir>`、`sdk.frontend="^1"`、`permissions=["extension.register"]`、`sandbox` 同默认；缺根 / `--no-frontend` `XADM-PKG-001` |
| 省略 | 既有 v2 骨架（无 `plugin.py`） | 无 `permissions`；`sandbox` 省略；有前端仓根时生成扩展页与 locales |

标准模板完整样例见 [`examples/plugin-templates/`](../../examples/plugin-templates/README.md)（单测与生成器逐文件比对）；其余 `xadmin package` 动作：`list`/`show`/`validate`/`settings`/`adopt`/`migrate-plugin`/`check`/`why`/`install`/`contracts`/`seeds`/`build`/`verify`/`upgrade`/`remove`/`purge`/`restore`/`grant`/`revoke`/`grants`（`package install` 支持 `--dry-run`、`--no-install`、`--skip-migrate`、`--skip-seeds`、`--no-enable`）。

### `xadmin package install <target> ...` / `remove <id> --confirm <id>`

- `install`：校验 → `uv pip install -e`（无 uv 退回 pip）→ 写 `config.yml` 的 `XADMIN_APPS` → `migrate <app>` → `load_init_json` + 权限缺口扫描 → `doctor --plugin <id>`。首次安装 app 未进当前进程 `INSTALLED_APPS` 时自动子进程重跑（`XADMIN_PACKAGE_INSTALL_RERUN=1`；`--json` 透传输出，stdout 单 JSON）；不可用时三步标 `pending-restart`，返回 `ok:false` + `pending_restart:true` + 步骤状态（退出码 1）；其它失败 `{ok:false, error, problems, steps}`。收尾提示 `uv sync --all-groups --inexact`、重启提示与 `modules_notice`/`disabled_modules`。
- `remove`：不依赖插件可导入（`discover_package_records` 未命中时依次从墓碑、`plugins/` 目录清单、`config.yml` 的 `XADMIN_APPS` 定位），非 dry-run 需 `--confirm <package_id>` 精确匹配；只移除配置项、保留数据，可定位清单时写墓碑归档供 `purge` 使用；重复 remove 幂等。
- `doctor --plugin <id>`：`XADMIN_APPS` 中无法导入的 app 报失败，给出 `xadmin package install <插件目录>`/`uv pip install -e <插件目录>` 或 `xadmin package remove <id> --confirm <id>` 恢复路径。

### `xadmin package build` / `verify`

- `build <package_dir> --output <file> [--frontend-dir <built_ext_dir>] [--force] [--sign-key <pem>] [--key-id <id>] [--json]`：生成确定性归档；`--frontend-dir` 为含 `xadmin.extension.json` 的前端目录（缺 / 非法 `XADM-PKG-401`）；`frontend/` 与 `files/` 同入 `checksums.txt`/`sbom.json`；构建前校验宿主 / SDK（不兼容 `206`）；输出已存在未 `--force` `421`；忽略 `.venv/venv/dist/build/*.egg-info/.pytest_cache/__pycache__/.git/node_modules/*.pyc/*.pyo/.DS_Store/.env/.env.*（模板除外）/*.pem/*.key` 与包根 `.xadminignore`。`--sign-key` 写带 `keyId` 的 `signature.ed25519`（缺省取文件名去 `.priv/.pem/.key/.raw` 后缀，`--key-id` 覆盖）。载荷 `{ok, package_id, version, output, files, frontend, frontend_files, checksum, signature, warnings, problems}`；`--frontend-dir` 按策略校验内层清单（`signed-only` 未签 / 未受信 `XADM-PKG-403`；`allow-unsigned` 放行并警告）；漏洞扫描严格模式 `XADM-PKG-405`。
- `verify <file> [--key <pubkey>] [--trusted-keys <dir>] [--host-version <ver>] [--json]`：按签名策略校验；按当前宿主 / `--host-version` 校验 `host`/`sdk.backend`（不兼容 `206`）；覆盖 `frontend/` 哈希与未声明文件（篡改 `402`）；载荷含 `frontend_files`/`signer_key_id`。

### `xadmin package adopt` / `migrate-plugin`

- `adopt <target> [--output PATH] [--force] [--id ID] [--name NAME] [--version VER] [--json]`：app label 或目录只读生成 v2 草案（默认预览；覆盖需 `--force`；目标不存在 `301`、输出 / 已有 `xadmin.json` 未 `--force` `421`；不访问 DB）；载荷 `{ok, action:"adopt", target, package_id, output, written, files, manifest, warnings, problems}`。
- `migrate-plugin <path> [--output PATH] [--force] [--json]`：v1 → v2（缺 `host`/`sdk`/`apps` 补默认告警；缺 `sandbox` 默认 `inprocess` 告警；未知字段 `diff: dropped`；原文件只读）；坏 JSON `101`、字段非法 `102`/`103`、缺失 `301`、输出已存在 `421`、同源 `423`；载荷同 `adopt`（含 `source`/`diff`）。

### `xadmin package grant <package_id> <permissions...> [--actor] [--reason] [--json]` / `revoke` / `grants <id> [--json]`

- 管理**托管包**显式权限授权账本（托管包 = `PackageInstallation` 有记录，经 `xadmin runtime install/upgrade` 归档安装写入）；未托管包返回 `XADM-PKG-301`，权限名校验失败 `XADM-PKG-103`。
- `grant` 拒绝通配 `*`（允许 `prefix.*`），写 `PackagePermissionGrant` 与 `grant` 事件；`revoke` 删指定授权并写 `revoke` 事件；`grants` 只读列出（`granted_by`/`reason`/`created_at`）；`--json` 载荷 `{ok, action, package_id, permissions, granted[], granted_permissions[], problems, server_apply="next-poll"}`。授权只写 DB 控制面并推进包权限代次：watcher 下轮询只热重载受影响包（不重复 `on_activate`；撤权后被拒则 fail-closed 停用）。严格模式未托管运行时插件按空授权 fail-closed，需先归档安装并 `grant`。

**归档签名策略与可信公钥**：`--trusted-keys <dir>` 省略读 `<BASE_DIR>/extensions/trusted_keys/*.pub`（`keyId` = 文件名去 `.pub`）；`--signature-policy` 省略由 `package_signature_policy()` 解析（env → settings → pytest / `DEBUG` `allow-unsigned` → 生产与独立脚本 `signed-only`）。`signed-only` 拒未签（`XADM-PKG-403`）；带 `signature.ed25519` 须验签（`--key` 优先，否则按 `keyId` 命中可信公钥；旧裸签名兼容），签发者写 `signer_key_id`（旧裸 / 未签为 `null`）。`upgrade` 默认拒降级（`426`，`--allow-downgrade` 放行）；`grant`/`revoke`/`inprocess-opt-in` 写失败 `424`；`restore` 按 sidecar `sha256` 校验（不一致 `408`）；`purge` 删除 / `restore` 装载失败 `425`。

**公开扩展索引 / 资产**：`/api/xadmin/extensions/index.json` 跳过缺 `entry`/`files` 或非法清单（告警）；清单解析与信任判定按（mtime/size + 策略 + 可信公钥目录指纹）缓存，资产返回前校验 `files` SHA-256（不一致 404）；一级 `<id>/` 布局仅读取兼容并弃用告警；解包与统一归档共用 4096 条目 / 32 MiB / 128 MiB / 压缩比 200 限额。

### `xadmin package inprocess-opt-in <id>` / `inprocess-opt-out` / `inprocess-opt-ins [<id>]`

- 管理员**逐包**授权第三方 `inprocess`（支持 `--actor`/`--reason`/`--json`）：写 `PackageLifecycleEvent` 的 `inprocess_opt_in`/`inprocess_opt_in_revoked` 并推进该包权限代次；watcher 下轮询周期收敛（撤销后重载被门禁拒绝即停用，fail-closed）；成功载荷 `server_apply="next-poll"`；`--trusted-inprocess` 仅生成期声明。

### `xadmin package settings [<id>] [--json]`

只读展示包配置 Schema 与键映射诊断（不访问 DB）。省略 `<id>` 列全部 `backend.settingsSchema` 摘要；指定输出条目表（`KEY` / 类型 / 默认值 / 密钥 / 需重启 / 模块 / 存储键）与 `diagnostics`（`mappings`/`new_keys`/`legacy_without_alias`/`conflicts`）。`--json` 载荷 `{ok, package_id, package, settings_schema, diagnostics, problems}`（省略为 `{ok, count, packages, diagnostics, problems}`）；未知包 `XADM-PKG-301`、冲突退出码 `1`。

### `xadmin package validate <path> [--host <ver>] [--deep] [--strict] [--json]`

`--deep` 仅对单包路径追加深度校验，**默认严格**（`strict = strict or deep`；`--strict` 也隐含 `--deep`）：导入边界（`XADM-PKG-501`）、种子 / 权限点对账（`502`）、前端贡献 / 词条 / 导入边界（`503`）、四向对账（`504`）；问题合并进 `problems`，载荷增加 `"deep": true`；省略路径的注册表模式跳过并显式 `"deep": false` + `notice`。

- `XADM-PKG-501`：AST 扫描包根 `.py`（跳过 `tests`/`migrations` / 构建与隐藏目录），宿主黑名单与 worker 沙箱同源（`common`/`server` + 宿主 app，含 `settings`/`demo`/`demo_seed`），`common` 内只允许 `common.plugin_sdk`/`common.core.modules`，另允许 `xadmin.sdk`；相对导入放行；默认递归检查函数 / 类内延迟导入；语法错误同码。
- `XADM-PKG-502`：种子目录存在、`manifest.json`/`menu.json`/`menumeta.json` 合法 JSON、`menu.json` 数组字段完整 / `name` 唯一 / 权限点 `path` 非空；模块 `menus` 须在种子或平台 `loadjson/menu.json` 存在。
- `XADM-PKG-503`：`frontend.extensions` 目录存在时须含源码（同时探测宿主前端仓 `${XADMIN_CLIENT_DIR:-<workspace>/xadmin-client}/src/extensions/<dir>`；两处未找到给 warning）；`locales` 下 `zh-CN.yaml ↔ en.yaml` 成对、可解析、嵌套键对称；后端 `locales/*.json` 按 zh/en 配对校验；前端源码与 `frontend/` 禁止 `@/`（`@/sdk/` 除外）、`@build/`、宿主模块与相对越界路径。
- `XADM-PKG-504`：菜单种子 `component`/`name` ↔ 前端 `pages` ↔ 权限点 ↔ 清单 / 种子四向对账（`pages` 支持嵌套对象）。

### `xadmin package check [--host <ver>] [--json]`

对 `discover_package_records()` 调 `validate_package_registry(records, host_version=target)`；载荷 `{ok, host, checked, registered, problems}`；有问题退出码 `1`。

### `xadmin package why <name> [--json]`

按 package id / app label / module id / permission / `routes`/`ws`/`tasks`/`menus` 子串 / contracts 匹配归属；载荷 `{ok, query, count, matches:[{package, version, kind, id, detail}]}`；未命中 `{ok:false, query, count:0, matches:[], problems:[XADM-PKG-301]}`、退出码 `1`。

### `xadmin package profile list [--json]` / `show <name> [--json]`

列出/展示包级 profile 快捷档（`full`/`standard`/`minimal`，单一事实源 `common/core/package/profiles.py`）：禁用包清单、`env.PACKAGE_DISABLE`/`env.VITE_PACKAGE_DISABLE` 与装配校验结果。`list` 载荷 `{ok,count,profiles,problems}`，`show` 载荷 `{ok,profile,problems}`（profile `{name,disabled,env,ok,problems}`）；未知 profile 或校验失败 `XADM-PKG-103`/退出码 `1`；清单不可用沿用清单错误码。

## 二、HTTP 管理端点（`/api/xadmin/plugins`）

与 `xadmin runtime` CLI 对齐；路径无尾斜杠，挂载 `server/urls.py` 的 `^api/xadmin/` 下。默认 DRF 权限链（`IsAuthenticated` + 菜单权限点，挂 `system/seeds/menu.json` 的 `SystemPlugin` 页面，`admin` 角色由 `system/seeds/grants.json` 授予；未登录 401、无权限 403）。运行时根取进程级默认宿主（尊重 `XADMIN_PLUGIN_RUNTIME_DIR`），上传经独立临时目录并随请求清理。

响应信封 `{code, detail, requestId, timestamp, data}`：成功 `code=1000`/200；失败 `code=1001`、`data` 结构化（`problems[]` 含码）；`XADM-PKG-301`→404、`XADM-PKG-409`/`407`→409、其余 400。

| 方法与路径 | 权限码 | 参数 / 行为 | 成功 `data` 要点 |
| --- | --- | --- | --- |
| `GET /api/xadmin/plugins` | `list:SystemPlugin` | 只读扫描 | `{ok, dir, order, plugins[], problems[]}`；条目含 `error_details`/`integrity`/`observed`/`drift` |
| `GET /api/xadmin/plugins/health` | `health:SystemPlugin` | 健康快照；有插件问题仍 200（`ok=false`） | `{ok, degraded, root, watching, watcher, order, counts, desired, actual, drift, observed, plugins, error_details, problems, manager}` |
| `GET /api/xadmin/plugins/routes` | `routes:SystemPlugin` | runtime 路由表只读快照 | `{routes: [{pattern, methods, package_id, name, requires_auth, public, permission, metadata}]}` |
| `GET /api/xadmin/plugins/<id>` | `retrieve:SystemPlugin` | 单插件详情；未知 404 | `{ok, id, name, version, kind, path, state, enabled, desired_enabled, available, integrity, error, error_details, degraded, manifest, plugin, manager_status, registered, service_count, extensions, capabilities, health, watcher, problems}` |
| `POST /api/xadmin/plugins/<id>/enable` | `enable:SystemPlugin` | 校验存在与依赖 → 持久化启用意图并加载；失败回滚 | `{ok, action:"enable", id, plugin, error, problems, order, plugins}`；阻塞依赖 400 |
| `POST /api/xadmin/plugins/<id>/disable` | `disable:SystemPlugin` | 移除启用意图并停用 / 卸载；未知 404 | 同上，`action:"disable"` |
| `POST /api/xadmin/plugins/<id>/reload` | `reload:SystemPlugin` | 热重载（保留启用状态）；失败回滚 | 同上，`action:"reload"`，另含 `state`、`version` |
| `POST /api/xadmin/plugins/<id>/rollback` | `rollback:SystemPlugin` | 恢复 `.history` 最新版并 `sync()`；无历史 / 同步失败 409，未知 404 | 同上，`action:"rollback"`，另含 `state`、`version` |
| `POST /api/xadmin/plugins/<id>/remove` | `remove:SystemPlugin` | 卸载（删目录 / 历史 / 启用意图 / 安装记录 / 制品）；`confirm` 须精确匹配，否则 409 / `XADM-PKG-407`；写 `remove` 审计 | `{ok, action:"remove", package_id, removed[], order, plugins, problems}` |
| `POST /api/xadmin/plugins/install` | `install:SystemPlugin` | multipart：`file`（必填 `.xadminpkg`）、`enable`、`force`；按可信公钥与策略验签；已存在未 `force` 409 | `{ok, action:"install", package_id, version, path, enabled, plugin, error, problems, order, plugins}` |
| `POST /api/xadmin/plugins/upgrade` | `upgrade:SystemPlugin` | multipart：`file`（必填）；验签；覆盖并保留启用状态（版本变化热更新 / 同版本重载） | 同上，`action:"upgrade"` |

**上传 / 签名 / 审计**：上传上限默认 **20 MB**（`XADMIN_PLUGIN_UPLOAD_MAX_BYTES`），落盘名 `archive.xadminpkg`；缺 `file` / 空文件 400、超限 413；归档损坏 / 校验和或签名失败 400（`401/402/403`）；冲突 / 写盘失败 409；未知 404。HTTP 用 `trusted_keys()` 与 `package_signature_policy()`。enable / disable / reload / rollback / remove / install / upgrade 写 `OperationLog`（HTTP `request.user`，CLI `--actor`/`XADMIN_CLI_ACTOR` 缺省 `cli`；失败也记），`xadmin extension install/remove` 同样写审计；`extension list` 支持 `--trusted-keys`。

**runtime 扩展管理端点（`/api/xadmin/extensions-admin`）**：默认 DRF 权限链（权限点挂 `SystemPlugin`）：

| 方法与路径 | 权限码 | 参数 / 行为 | 成功 `data` 要点 |
| --- | --- | --- | --- |
| `GET /api/xadmin/extensions-admin` | `list:ExtensionAdmin` | 列出已安装扩展 | `{ok, dir, count, extensions[], problems[]}`；条目含 `id/version/path/manifest_path/layout/trust/trusted/signed` |
| `POST /api/xadmin/extensions-admin/install` | `install:ExtensionAdmin` | multipart：`file`（zip）、可选 `force`；复用上传上限 / 安全解包 / 验签后原子安装 | `{ok, action:"install", extension_id, version, path, trust, signed, policy, warnings, problems}` |
| `POST /api/xadmin/extensions-admin/remove` | `remove:ExtensionAdmin` | JSON `{id, version?}` | `{ok, action:"remove", extension_id, removed[], problems}`；不存在 404 |

错误码映射同插件端点。前端入口：插件管理页「扩展管理」抽屉（`ExtensionAdminPanel.vue`，挂 `SystemPlugin` 页面，`list|install|remove:ExtensionAdmin` 门控）。

## 三、watcher 浸泡脚本

### 3.1 watcher 运行统计与抖动配置

`health()`（`watching` + `watcher`）、`status` 与 `watch_stats()` 共用快照：`interval`/`fallback_interval`（`min(max(interval,0.05)×5,30)`）/ `jitter_ratio`/`started_at`/`stopped_at`/`last_poll_at`/`last_change_at`/`polls`/`changes`/`reloads`/`syncs`/`failures`/`last_error`/`watcher_alive`/`watcher_threads`/`driver`（`watchdog`/`polling`）/ `watch_events`；`start_watcher` 清零，`stop_watcher()` 记 `stopped_at` 并 `join`；`watchdog>=4` 默认依赖（缺失回退轮询）。

**抖动**：每轮 `interval * (1 + uniform(-jitter_ratio, +jitter_ratio))`；参数优先，否则 `XADMIN_PLUGIN_RUNTIME_WATCH_JITTER`（默认 `0.1`，`0` 关，`0~1`，非法回落 / 越界 `ValueError`）。仅 `web` 角色 `sync()` + watcher（`worker`/`beat`/`cli`/`test` 跳过）；多进程共享根经 `.runtime-state.lock`（`flock`）串行合并；DB 后端无文件变化时也比较 `generation` 与 `applied_generation`。

### 3.2 浸泡脚本与多进程实测

`scripts/plugin_runtime_watch_soak.py`：临时目录创建 `soak_plugin`，循环「原子替换 `plugin.py` → 每 5 轮切换状态文件 → 每 7 轮手动 `reload`」；导入 Django 前固定 `XADMIN_PLUGIN_RUNTIME_WATCH=0` 与 `XADMIN_PLUGIN_RUNTIME_DIR=<root>`，不触碰工作区数据并自动清理；`--workers N`（`1~16`）派生子进程共享根。

参数：`--dir`、`--duration`（默认 `30.0`）、`--interval`（默认 `0.05`）、`--cycles`（默认 `0`）、`--workers`（默认 `1`）、`--json`、`--tracemalloc`。结果字段：`ok/root/duration/interval/cycles/reloads/failures/polls/changes/syncs/last_error/watch_stats/module_count/module_growth/module_peak/watcher_alive/watcher_threads/watcher_threads_after_stop/memory_peak_mb/elapsed/worker_results`（多进程另含 `worker_summary`）。`ok` 判据：`failures == 0`、`cycles > 0`、`watcher_alive=true`、`module_count == 1` 且 `module_growth == 0`、`watcher_threads_after_stop == 0`、`cleanup=true`；多进程另要求全部子进程收敛、无失败、无泄漏。**实测**：120s / 1s → `cycles=85`、`failures=0`；3 workers 60s → `cycles=1032` 全收敛；60s / 0.05s → `cycles=255`、`module_growth=0`；分钟级短时，不覆盖天级驻留与子进程插件。

## 四、环境变量

| 变量 | 默认 |
| --- | --- |
| `XADMIN_PLUGIN_RUNTIME_DIR` | `<PROJECT_DIR>/plugins_runtime` |
| `XADMIN_PLUGIN_RUNTIME_WATCH` | 未设置 / 空串 = 开启 |
| `XADMIN_PLUGIN_RUNTIME_WATCH_JITTER` | `0.1` |
| `XADMIN_PLUGIN_RUNTIME_STATE_BACKEND` | `auto` |
| `XADMIN_PROCESS_ROLE` | 按 argv 识别 |
| `XADMIN_PACKAGE_SIGNATURE_POLICY` | 按环境判定（生产 `signed-only`） |
| `XADMIN_OFFICIAL_PACKAGES` | 空 |
| `XADMIN_PLUGIN_STRICT_SECURITY` | 按环境判定（生产语义开启） |
| `XADMIN_PLUGIN_UPLOAD_MAX_BYTES` | `20971520`（20 MB） |
| `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS` | 空 |
| `XADMIN_PLUGIN_WORKER_ISOLATION` | `auto` |
| `XADMIN_PLUGIN_WORKER_WRAPPER` | 空 |
| `XADMIN_PLUGIN_ACTIVATION_CLAIM_TTL_SECONDS` | `120` |
| `XADMIN_PLUGIN_LOCAL_VERIFY` | `strict` |
| `XADMIN_PLUGIN_ARTIFACT_SYNC_VERSION` | 未设置（开启） |
| `XADMIN_PACKAGE_AUDIT`/`XADMIN_PACKAGE_AUDIT_STRICT` | 空 |
| `XADMIN_PLUGIN_DATA_DIR_ROOT` | `<module_root.parent>/.plugin-data` |
| `XADMIN_CLIENT_DIR` | 同级 `../xadmin-client` |
| `XADMIN_EXT_PUBLISH_TOKEN` | 空 |
| `XADMIN_API_TOKEN` | 空（`runtime --url` 令牌，`--token` 优先） |
| `METRICS_TOKEN` | 空（`metrics --url` Bearer 回退） |
| `XADMIN_PACKAGE_TRUSTED_INPROCESS` | 空 |
| `XADMIN_PACKAGE_INSTALL_RERUN` | 空 |
| `XADMIN_PLUGIN_RESTART_HINT` | 通用重启提示 |
| `DJANGO_SETTINGS_MODULE` | `server.settings` |
| `XADMIN_PLUGIN_ARTIFACT_MAX_BYTES` | `20971520`（20 MiB） |
| `XADMIN_PLUGIN_LIFECYCLE_EVENT_RETENTION_DAYS` | `30` |
| `XADMIN_PLUGIN_TRUST_CACHE_TTL_SECONDS` | `2.0` |
| `XADMIN_INSTANCE` | 空 |
| `XADMIN_EVENT_OUTBOX_ENABLED` | 按环境判定（生产语义开启） |
| `XADMIN_EVENT_OUTBOX_MAX_ATTEMPTS` | `5` |
| `XADMIN_EVENT_OUTBOX_RETRY_BASE_SECONDS` | `5` |
| `XADMIN_EVENT_OUTBOX_LEASE_SECONDS` | `300` |
| `XADMIN_EVENT_OUTBOX_DISPATCH_INTERVAL_SECONDS` | `1` |
| `XADMIN_EVENT_OUTBOX_DELIVERED_RESCAN_SECONDS` | `300` |
| `XADMIN_EVENT_OUTBOX_RETENTION_DAYS` | `7` |
| `XADMIN_EVENT_OUTBOX_PURGE_INTERVAL_SECONDS` | `3600` |

启动期角色与跳过规则：`process_role()` 优先 `XADMIN_PROCESS_ROLE`，否则按 argv 识别 pytest / `manage.py test` → `test`、`xadmin` / 管理命令 → `cli`、`celery`/`beat` → `worker`/`beat`、其余 `web`；仅 `web` 执行 `sync()` + watcher；`DevtoolsConfig.ready()` 非 `test`/`cli` 注册审计钩子（`OperationLog.module="plugin:lifecycle"`）。

watcher 用 `os.scandir` 比较根（忽略缓存 / 符号链接）；`reload_changed()` 跳过 `sync()` 已重载包，仅对签名未变的变更插件 `reload()`，异常保留旧快照，单个失败隔离；watchdog 空闲 tick 只计 `polls`/`last_poll_at` 并分出箱；`fallback_interval`；`stop_watcher()` 退出并 `join`；统计经 `health()["watcher"]`/`status(id)["watcher"]`/`watch_stats()`。

