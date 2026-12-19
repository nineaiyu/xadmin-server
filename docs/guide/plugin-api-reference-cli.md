# 插件 CLI 与 HTTP 管理端点参考

> 插件运行时框架的**命令行、HTTP 端点、环境变量与 watcher 浸泡脚本**参考，以代码为准。
> 后端 SDK 核心见 [plugin-api-reference.md](plugin-api-reference.md)；前端 SDK 见 [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)；
> 架构与流程见 [plugin-framework.md](../architecture/plugin-framework.md)；上手见 [plugin-quickstart.md](plugin-quickstart.md)；
> 能力边界见 [plugin-limitations-and-roadmap.md](plugin-limitations-and-roadmap.md)，专项验证与遗留待办见
> [plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md)。

## 一、CLI 参考

入口：`manage.py xadmin`、console script `xadmin` 或 `python -m xadmin_cli`。`DJANGO_SETTINGS_MODULE` 显式设置照用；未设置时可发现 `server.settings` 则用之，无则回退 `xadmin_cli.minimal_settings`（零宿主：文件类命令/`dev init/once` 可用；`dev up` 无宿主 `manage.py` 走最小运行时 Docker，`--host-repo` 显式宿主仓）。`--json` 时 stdout 仅单个合法 JSON；退出码：`0`/`1`/`2`。

**独立分发**：`xadmin` console script 由 `packages/xadmin-cli`（`xadmin_cli.entrypoint:main`）唯一声明；`uv build --package xadmin-cli` 可离线构建。

### `xadmin dev <plugin_dir> [--once] [--json] [--interval <秒>]`

- 行为：校验清单 → 独立 `PluginRuntimeManager` 注册 / 加载 / 启用 → 输出状态、扩展点贡献、服务计数、能力与健康快照；
  退出时移除插件，不残留模块缓存与线程（不写 `.runtime-state.json`、不访问数据库、不修改宿主配置）。
- 位置参数 `plugin_dir`：插件目录（含 `xadmin.json` 与可选 `plugin.py`）。
- `--once`：只跑一次并退出（成功 `0` / 失败 `1`；清单非法时 `state="invalid"`，加载 / 启用失败 `state="failed"`）。
- 非 `--once`：单线程轮询插件目录文件变化（`--interval` 默认 `0.5` 秒，最小有效值 `0.01`），变化时 `reload()` 并输出事件；
  `KeyboardInterrupt` 优雅退出（退出码 `0`）。
- `--json`：单次输出单个 JSON；监听模式按行输出 JSONL（每事件一行合法 JSON），问题写 stderr。
- JSON 字段：`ok`、`plugin_dir`、`package_id`、`name`、`version`、`state`、`enabled`、`status`（`PluginStatus.to_dict()` 或 `null`）、
  `registered`（含 `routes` 计数）、`services: {"count": n}`、`extensions`（`point_id` / `contribution_id` / `version` / `priority` / `metadata`）、
  `capabilities`、`health`、`problems`；监听事件额外含 `"event": "initial" | "reload"`。

### `xadmin dev init [--dir <path>] [--force] [--preset core|standard|full] [--json]`

- 生成最小开发工作区（`plugin_dir` 传 `init` 等价）；默认目录 `./xadmin-dev`，`--preset` 取 `MODULE_PRESET` 预设（默认 `core`）。
- 生成物：`config.yml`（`MODULE_PRESET`、`XADMIN_APPS: []`、`XADMIN_PLUGIN_RUNTIME_DIR: <root>/plugins_runtime`、`XADMIN_PLUGIN_RUNTIME_STATE_BACKEND: file`，不含密钥）、`README.md`、`plugins/.gitkeep`、`plugins_runtime/.gitkeep`；不拉起容器。
- 目标目录非空且未 `--force` 返回 `XADM-PKG-409` 且不写任何文件；`--force` 仅覆盖上述生成文件、不删除其他文件。
- `--json` 载荷：`{ok, root, preset, files, next_steps}`（失败含 `problems`）；退出码 `0` / `1`。

### `xadmin dev up [--dir <path>] [--port 8896] [--host 0.0.0.0] [--with-demo] [--no-serve] [--dry-run] [--isolated-db] [--db-name <name>] [--container] [--container-image <image>] [--container-network <net>] [--container-name <name>] [--runtime-image <image>] [--host-repo <path>] [--json]`

- 一键本地开发宿主（`plugin_dir` 传 `up` 等价）：自动补齐工作区缺失文件（已有 `config.yml` 不覆盖）→ `migrate` → `load_init_json` → 可选 `seed_demo_all`（`--with-demo`，`admin/admin123`）→ 子进程启动 `manage.py runserver <host>:<port> --noreload`（注入 `XADMIN_PLUGIN_RUNTIME_DIR=<root>/plugins_runtime`、`XADMIN_PROCESS_ROLE=web`）。
- `--isolated-db [--db-name <name>]`：在宿主 PostgreSQL 上确保独立库（缺省 `xadmin_dev_<8位sha1>`；非 PostgreSQL / 建库失败 `409`），内存切换默认连接执行数据库步骤，子进程追加 `DB_DATABASE` 与 `XADMIN_CONFIG_OVERRIDES`；独立库用 `xadmin dev clean` 清理。
- `--container`：数据库步骤在宿主执行，宿主进程改在独立 Docker 容器（默认 `xadmin-server:latest`、自动探测 `xadmin-server_net`、挂载 repo 与 workspace）；`KeyboardInterrupt` 执行 `docker stop -t 5 <name>`；Docker 不可用 / 非零退出 `XADM-PKG-409`。
- **最小运行时**（无宿主 `manage.py` 且未显式设置 `DJANGO_SETTINGS_MODULE`）：镜像按 `--runtime-image` > `XADMIN_RUNTIME_IMAGE` > `nineaiyu/xadmin-server:<VERSION>` 解析，启动常驻容器后经 `docker exec` 执行独立库创建 / `migrate` / `load_init_json` / `seed_demo_all` 与 `runserver`；Docker 不可用返回结构化问题（`XADM-PKG-409`）与修复指引；`--host-repo <path>` 显式指定宿主仓库（含 `manage.py`）沿用本地子进程路径。
- `--dry-run`：不触库 / 不启进程，载荷 `{ok, dry_run, root, preset, port, with_demo, isolated_db, database, db_name, steps, next_steps}`；`--no-serve`：只准备库与种子，载荷 `{ok, prepared, root, demo_account?, database, next_command, steps, problems}`。步骤失败 `XADM-PKG-409` 并短路；`KeyboardInterrupt` 终止子进程 / 停容器返回 0。

### `xadmin dev clean [--dir <path>] [--db-name <name>] [--confirm <db_name>] [--dry-run] [--json]`

- 删除 `dev up --isolated-db` 创建的独立开发库（`plugin_dir` 传 `clean` 等价）；`--db-name` 省略按工作区派生
  `xadmin_dev_<8位sha1>`，仅 PostgreSQL；库不存在幂等成功。
- 非 `--dry-run` 必须 `--confirm <db_name>` 精确匹配，否则 `XADM-PKG-407`；`--dry-run` 只探测存在性
  （payload 含 `database` / `exists` / `would_drop`）；删除前终止该库连接，失败 `XADM-PKG-409`；`--json` stdout 单 JSON。

### `xadmin runtime ...`

通用参数 `--dir <root>`（省略取 `XADMIN_PLUGIN_RUNTIME_DIR`，再回落 `<PROJECT_DIR>/plugins_runtime`）、`--json`。
`clear-storage` 的 `--collection` 非法 → `XADM-PKG-409`，空 package id → `XADM-PKG-102`。
载荷中 `plugins` 条目含 `id/version/state/enabled/desired_enabled/available/path/error/error_details/integrity/observed/drift/runtime_capabilities/requires_restart`（`error_details: [{source: manager|integrity|host, code, message}]`；非法清单 `state="invalid"`；`requires_restart` = 清单声明或 `backend.apps`）。

| 子命令 | 参数 | 行为 / 载荷要点 | 退出码 |
| --- | --- | --- | --- |
| `list` | `[--dir] [--json]` | **只读**（不改状态文件、不加载插件）：`{ok, dir, order, plugins, problems}`；条目含 `integrity`、`error_details` | 0/1 |
| `status <id>` | `[--dir] [--json]` | 字段同 HTTP `GET /api/xadmin/plugins/<id>`（含 `watcher`、`integrity`、`error_details`、`degraded`）；未找到 `XADM-PKG-301` | 0/1 |
| `health` | `[--dir] [--json]` | `{ok, degraded, root, watching, watcher, order, counts, desired, actual, drift, observed, plugins, error_details, problems, manager}` | 0/1 |
| `verify <id>` | `[--dir] [--json]` | 按制品锚点复核本地与前端目录（全文件、多余、符号链接、清单身份）：`integrity`（`ok`/`mismatch`/`skipped`/`unavailable`）；策略 `XADMIN_PLUGIN_LOCAL_VERIFY`；不一致 XADM-PKG-402 | 0/1 |
| `routes` | `[--json]` | 进程内 runtime 路由表只读快照：`{ok, routes[]}`，条目含 `pattern/methods/package_id/name/requires_auth/public/permission/metadata`（实现 `xadmin_cli/runtime_routes.py`） | 0/1 |
| `enable <id>` | `[--dir] [--json]` | 校验存在与阻塞问题 → 持久化启用意图 → `sync()`；失败回滚状态文件。载荷含 `action="enable"`、`plugin`、`plugins`、`problems` | 0/1 |
| `disable <id>` | `[--dir] [--json]` | 持久化移除启用意图并停用 / 卸载；未找到 `XADM-PKG-301` | 0/1 |
| `reload <id>` | `[--dir] [--json]` | 热重载（未注册先 `sync()`；保留启用状态）；失败由管理器回滚旧版本 | 0/1 |
| `rollback <id>` | `[--dir] [--json]` | 把 `<root>/.history/<id>/` 最新历史版本换回 `<root>/<id>` 并 `sync()` 重载（保留启用状态；同步失败尝试换回原版本）；无历史版本 `XADM-PKG-409`，未知插件 `XADM-PKG-301`；载荷含 `action="rollback"` | 0/1 |
| `install <archive.xadminpkg>` | `[--dir] [--enable] [--force] [--key <pubkey>] [--trusted-keys <dir>] [--signature-policy <signed-only\|allow-unsigned>] [--json]` | 校验归档（401/402/403）→ 安全解包 → 兼容校验 → 原子替换 `<root>/<package_id>/`（旧版本入 `.history`，留最近 2 份）；已存在且未 `--force` → `409`；`--enable` 失败回滚；`--key` 优先可信公钥目录；载荷同安装（含 `frontend` 等字段） | 0/1 |
| `upgrade <archive.xadminpkg>` | `[--dir] [--key <pubkey>] [--trusted-keys <dir>] [--signature-policy <signed-only\|allow-unsigned>] [--json]` | 覆盖安装并保留启用状态（旧版本入 `.history`）；版本变化/同版本重装由 `sync()` 热更新/热重载；`action="upgrade"`，载荷同 `install` | 0/1 |
| `clear-storage <id>` | `[--collection <name>] [--dir] [--confirm <id>] [--dry-run] [--json]` | 清理 runtime 存储（`collection` 省略=全部）；`--dry-run` 只计数；非 dry-run 需 `--confirm <id>` 否则 `407`；目录不存在也可清；写审计 | 0/1 |
| `remove <id>` | `[--dir] [--confirm <id>] [--json]` | 卸载运行时插件（删目录/历史/启用意图/安装记录/制品）；缺 confirm/不匹配 `XADM-PKG-407`；未知 `301`；成功写 `remove` 审计 | 0/1 |

`health` / `status` 顶层 `degraded` 三项（`list` 不含）：`permission_ledger {active,message,since,failures,last_success_at}`（读取失败标 `active=true`，按读前 token 恢复）；`integrity {active,mode:strict|warn|off|unknown,unavailable,mismatch,message}`（`active` = warn/off/unknown 或 unavailable/mismatch>0）；`worker_isolation {active,configured,effective,available,message}`（`effective=unknown`，或 configured≠off 且 effective=none 为 active；显式 off 且 none 为 false；bwrap/wrapper 生效为 false）。`health.ok` 仍只由 problems/errors 决定。

**统一归档前端联动安装**：归档含 `frontend/` 时校验前端产物，后端替换成功后安装到 `<extensions_dir>/<ext_id>/<version>/`（默认 `settings.BASE_DIR/extensions`），失败回滚；载荷带 `frontend` / `frontend_id` / `frontend_version` / `extensions_dir`。**制品库**：成功写 `PackageArtifact`（`XADMIN_PLUGIN_ARTIFACT_MAX_BYTES` 默认 8 MiB，超限 / 摘要不符告警）并按最新 sha 清理旧制品供其他节点 `sync()` 拉取（见限制页 §1.15）。

### `xadmin extension ...`

管理前端 runtime 扩展离线产物（`xadmin-ext` / `pnpm build:runtime-extension` 输出 `<out>/<id>/<version>/`），托管目录默认 `<BASE_DIR>/extensions`（`--dir` 覆盖）。
通用参数 `--json` 输出单个合法 JSON，错误行进 stderr，退出码 0/1。

| 子命令 | 参数 | 行为 / 载荷要点 | 退出码 |
| --- | --- | --- | --- |
| `list` | `[--dir] [--json]` | 扫描双布局返回已安装扩展（`id` / `version` / `path` / `layout` / `trust` / `trusted` / `signed`） | 0/1 |
| `verify <built_dir>` | `[--trusted-keys <dir>] [--signature-policy signed-only\|allow-unsigned] [--json]` | 校验清单字段 / 安全相对路径 / `files` SHA-256 / 未声明文件与符号链接 / Ed25519 签名（`signed-only` 拒未签名） | 0/1 |
| `install <built_dir>` | `[--dir] [--force] [--trusted-keys <dir>] [--signature-policy ...] [--json]` | 先 `verify` 再临时目录 + 原子复制到 `<extensions_dir>/<id>/<version>/`；同版本冲突未 `--force` → `XADM-PKG-409` | 0/1 |
| `remove <id>` | `[--version <v>] [--dir] [--json]` | 移除指定版本或该 id 全部版本；不存在 `XADM-PKG-301` | 0/1 |
| `pack <built_dir>` | `--output <zip> [--trusted-keys <dir>] [--signature-policy ...] [--json]` | 先 `verify`，通过后按 `<id>/<version>/...` 布局打 zip（临时文件 + 原子替换）；校验失败不产出文件 | 0/1 |
| `publish <built_dir>` | `--url <host_base_url> --token <bearer_token> [--force] [--trusted-keys <dir>] [--signature-policy ...] [--json]` | 本地校验并打包 → `POST <url>/api/xadmin/extensions-admin/install`（multipart + `Authorization: Bearer`）→ 解析统一响应；网络错误转 `XADM-PKG-409` | 0/1 |

**状态后端与代次**：直接构造 `RuntimePluginHost` 默认 `file`；`get_runtime_host()` / CLI 用 `auto`（`XADMIN_PLUGIN_RUNTIME_STATE_BACKEND`，非法回落 `auto`；显式 `db` 不可用抛错）。DB 控制面（迁移至 `0008`）；`db_update_state` 锁行按差异更新并递增激活代次，授权变更推进包级 `permission_generation`。`sync()` 载荷含 `generation` / `state_backend` / `activated` / `reloaded` / `permission_reload_failed` 等；权限代次读取失败跳过对账（展示上次值）；`on_activate` 经 `claim_activation_state` 租约 + `commit_activation` 提交（失败回滚退避），权限重载失败 fail-closed 并留 dirty。

**存量文件 → DB 迁移**：`import_file_state(root, *, force=False)` / `ensure_file_state_imported(root)` 首次导入 `.runtime-state.json` 启用意图（已有行且非 `force` 不覆盖）。

**单写者租约锁**：`control_plane_lock(owner, lease_seconds=300, timeout=10.0, required=False, renew_interval=None)` 基于 `leader_id` + `lease_expires_at`（短事务持行锁；忙时 `XADM-PKG-409`；同 owner 可重入；DB 不可用默认 no-op，`required=True` 抛错）；后台线程续租。接入 `install_archive` / `upgrade_archive` 与 `package install|upgrade|remove|purge`（非 dry-run）。**边界**：进程退出 / 强杀后租约到期失效；非 POSIX 无文件跨进程锁。

### `xadmin_outbox <list|dispatch|dead-letters|replay> [event_id] [--status] [--limit] [--loop] [--interval] [--json]`

领域事件出箱运维（`--limit` 默认 100，`--status` 仅 `list` 有效）：

- `list [--status <s>] [--limit N]`：`{ok, items, count}`，条目含 `event_id/name/version/source/payload/status/attempts/max_attempts/next_retry_at/last_error/created_at/updated_at/delivered_at`；`dead-letters` 等价 `list --status dead`。
- `dispatch [--limit N] [--loop [--interval 5]]`：调 `dispatch_outbox(limit=N)`（回收过期租约 → 仅领取本地有订阅方的事件 → 成功 / 退避重试 / 死信），载荷为统计 `{ok, disabled, claimed, delivered, failed, dead, pending_released, skipped_no_handlers, lease_reclaimed, errors}`；`--loop` 按间隔持续投递（每轮一行 JSON，SIGINT / Ctrl-C 干净退出）；`ok=false` 退出码 1。
- `replay <event_id>`：调 `replay_dead_letter(event_id)` 把 `dead` 复位为 `pending`（`attempts=0`、清 `last_error`）；缺 `event_id` 或目标不存在 / 非 `dead` 时报错并以退出码 1 结束。
- 自动分派：watcher 的 `_poll_once()` 经 `maybe_dispatch_outbox(limit=20)` 按 `XADMIN_EVENT_OUTBOX_DISPATCH_INTERVAL_SECONDS` 节流触发；无 watcher 用 `dispatch --loop` 或定时 `xadmin_outbox dispatch`。一个事件只由集群中一个有订阅 handler 的进程领取（不广播）；无本地订阅者不领取；入箱失败计数见 `outbox_enqueue_failure_stats()`。

### `xadmin package create <name> --template ...`

`--template` 取 `fullstack` / `fullstack-runtime` / `backend` / `adapter` / `widget`（省略保持既有默认行为）。通用参数：
`--with-demo-model`、`--no-frontend`、`--path <输出根>`、`--frontend-root <根>`、`--host <版本区间>`（默认 `>=6.0,<7`）、
`--force`、`--dry-run`、`--json`；前端仓根解析优先级：`--frontend-root` > `XADMIN_CLIENT_DIR` > 同级 `xadmin-client`。
命名归一：`my-notes` / `my_notes` → 包 id `my_notes`、组件 `MyNotes`、前端目录 `my-notes`，缺省输出到 `<宿主工程>/plugins/<dir>`。
`--json` 载荷 `{ok, package_id, files, manifest, problems}`；目标目录非空且未 `--force` 报 `XADM-PKG-301`。

| 模板 | 后端产物 | 前端产物 | 清单要点 |
| --- | --- | --- | --- |
| `fullstack` | v2 骨架（`xadmin.json`（含 `modules`）/ `apps.py` / `config.py` / 迁移 / 种子 / 测试）+ `plugin.py`；`--with-demo-model` 追加示例 | 有前端仓根时生成 `src/extensions/<dir>/`；缺根仅后端并告警 | `backend.apps=(id,)`、`modules` 1 个、`seeds=("seeds",)`、`permissions=["service.register","extension.register","event.subscribe"]`、`sandbox` 声明 `{"mode":"inprocess","timeoutMs":5000,"maxConcurrency":4}` |
| `fullstack-runtime` | 独立前端源码（包根 `frontend/`）+ 运行时 `plugin.py`（默认 `subprocess`；`--trusted-inprocess` 仅声明，运行时仍须 opt-in）+ 冒烟测试；无需宿主前端仓；`--with-demo-model` 追加模型 / CRUD / 迁移 / 权限点 | 包根 `frontend/`：`xadmin.extension.json` / `entry.ts` / `style.css` / `locales/` / `README.md` | `sandbox.mode="subprocess"`、`backend.apps=()`、`frontend.mode="runtime"`、`frontend.extensions=<dir>`、`permissions=["extension.register"]`、`runtime.capabilities=["menus","extensions","frontend"]`；`--with-demo-model` 时 `backend.apps=(id,)`；与 `--no-frontend` 同用 → `XADM-PKG-001` |
| `backend` | 同 `fullstack` 后端 + `plugin.py` | 强制不生成（`frontend.extensions=""`） | 同 `fullstack` |
| `adapter` | `pyproject.toml` / `README.md` / `__init__.py` / `xadmin.json` / `apps.py` / `adapter.py`（`register_adapter()` + `register_capability`）/ 冒烟测试 | 无 | `backend.apps=(id,)`、无 `modules` / `seeds`、`permissions=["capability.register","extension.register"]`、`sandbox` 同默认声明 |
| `widget` | `pyproject.toml` / `README.md` / `__init__.py` / `xadmin.json`（无 `apps`）/ 冒烟测试 | 必须找到前端仓根：`src/extensions/<dir>/`（`index.ts` 用 `defineExtension` + `registerExtension` 贡献 `shellSlots: navbar-actions`、`Widget.vue`、`style.css`、`README.md`、`locales`） | `frontend.extensions=<dir>`、`sdk.frontend="^1"`、`permissions=["extension.register"]`、`sandbox` 同默认声明；缺前端根 / 与 `--no-frontend` 同用 → `XADM-PKG-001` |
| 省略 | 既有 v2 骨架（无 `plugin.py`） | 找到前端仓根时生成扩展页与 locales | 无 `permissions`；`sandbox` 省略（默认） |

标准模板的完整产物样例见 [`examples/plugin-templates/`](../../examples/plugin-templates/README.md)；
其余 `xadmin package` 动作：`list` / `show` / `validate` / `settings` / `adopt` / `migrate-plugin` / `check` / `why` / `install` / `contracts` / `seeds` / `build` / `verify` / `upgrade` / `remove` / `purge` / `restore` / `grant` / `revoke` / `grants`
（`package install` 支持 `--dry-run`、`--no-install`、`--skip-migrate`、`--skip-seeds`、`--no-enable`）。

### `xadmin package build` / `verify`

- `build <package_dir> --output <file> [--frontend-dir <built_ext_dir>] [--force] [--sign-key <pem>] [--json]`：生成确定性归档；`--frontend-dir` 为含 `xadmin.extension.json` 的前端产物目录（缺清单 / 非法 `XADM-PKG-401`）；`frontend/` 与 `files/` 同入 `checksums.txt` / `sbom.json` 的 `files`（`dependencies` 优先解析锁文件，漏洞扫描见环境变量）。载荷 `{ok, package_id, version, output, files, frontend, frontend_files, checksum, signature, problems}`。
- `verify <file> [--key <pubkey>] [--trusted-keys <dir>] [--json]`：按签名策略校验；覆盖 `frontend/` 哈希与未声明文件（篡改 `402`）；载荷与 `ArchiveVerifyResult` 末尾新增 `frontend_files`。

### `xadmin package adopt` / `migrate-plugin`

- `adopt <target> [--output PATH] [--force] [--id ID] [--name NAME] [--version VER] [--json]`：`target` 为 app label 或 app 目录；只读生成 v2 清单草案（静态解析 `apps.py`；缺 `apps.py`/`models.py` 记 `warnings`；校验 0 问题）。不传 `--output` 仅预览；覆盖需 `--force`；目标不存在 `301`、已有 `xadmin.json` 未 `--force` `409`；不访问 DB。载荷 `{ok, action:"adopt", target, package_id, output, written, files, manifest, warnings, problems}`。
- `migrate-plugin <path> [--output PATH] [--force] [--json]`：`path` 为 v1 旧清单文件或目录；映射 v2 字段（`apps→backend.apps` 等）。缺 `host`/`sdk`/`apps` 补默认并告警；未知顶层字段进 `diff` 标 `dropped`；原文件只读不移动。坏 JSON `101`、字段非法 `102`/`103`、缺失 `301`、输出冲突 `409`；写盘 / `--force` / `--json` 语义同 `adopt`；载荷同 `adopt`（另含 `source` / `diff`）。

### `xadmin package grant <package_id> <permissions...> [--actor] [--reason] [--json]` / `revoke` / `grants <id> [--json]`

- 管理**托管包**的显式权限授权账本（托管包 = `PackageInstallation` 有记录，经 `xadmin runtime install/upgrade` 归档安装写入）；未托管包统一返回 `XADM-PKG-301`，权限名校验失败返回 `XADM-PKG-103`。
- `grant` 拒绝通配 `*`（允许 `prefix.*`），写 `PackagePermissionGrant` 与 `grant` 事件；`revoke` 删除指定授权并写 `revoke` 事件；`grants` 只读列出显式授权（含 `granted_by` / `reason` / `created_at`）；`--json` 载荷 `{ok, action, package_id, permissions, granted[], granted_permissions[], problems}`。严格模式下未托管运行时插件按空授权 fail-closed，需先归档安装并 `grant` 所需权限。

**归档签名策略与可信公钥**：`--trusted-keys <dir>` 省略时读 `<BASE_DIR>/extensions/trusted_keys/*.pub`（`keyId` = 文件名去 `.pub`）；`--signature-policy` 省略时由 `package_signature_policy()` 解析（默认 `signed-only`；优先级与非法值规则见环境变量表）。`signed-only` 拒绝未签名归档（`XADM-PKG-403`）；带 `signature.ed25519` 须验签通过（优先 `--key`，否则可信公钥目录）。

### `xadmin package inprocess-opt-in <id>` / `inprocess-opt-out` / `inprocess-opt-ins [<id>]`

- 管理员**逐包**授权第三方 `inprocess`（支持 `--actor` / `--reason` / `--json`）：写 `PackageLifecycleEvent` 的 `inprocess_opt_in` / `inprocess_opt_in_revoked`；`--trusted-inprocess` 仅生成期声明。

### `xadmin package settings [<id>] [--json]`

只读展示包配置 Schema 与配置键命名映射诊断（不访问数据库、不改任何配置）。省略 `<id>` 列出全部声明
`backend.settingsSchema` 的包摘要；指定 `<id>` 输出该包条目表（`KEY` / 类型 / 默认值 / 密钥 / 需重启 / 模块 / 存储键）
与 `diagnostics`（`mappings` 点分新键 → `configKey` 存量别名、`new_keys`、`legacy_without_alias`、`conflicts`）。
`--json` 载荷：`{ok, package_id, package, settings_schema, diagnostics, problems}`（省略 `<id>` 时为
`{ok, count, packages, diagnostics, problems}`）；未知包 `XADM-PKG-301`、Schema/映射冲突退出码 `1`。

### `xadmin package validate <path> [--host <ver>] [--deep] [--strict] [--json]`

`--deep` 仅对**单包路径**追加深度校验，**默认即严格**（`strict = strict or deep`；`--strict` 单独使用也隐含 `--deep`）：导入边界（`XADM-PKG-501`）、种子 / 权限点对账（`502`）、前端贡献 / 词条 / 导入边界（`503`）、四向对账（`504`）；问题合并进 `problems`，载荷增加 `"deep": true`；省略路径的注册表模式跳过深度校验。
- `XADM-PKG-501`：AST 扫描包根 `.py`（跳过 `tests` / `migrations` / 构建与隐藏目录），禁止宿主业务 app 顶层与 `common.core.*` 内部路径（公共面允许 `xadmin.sdk` / `common.plugin_sdk` / `common.core.modules`）；相对导入放行；默认即递归检查函数 / 类内延迟导入；源码语法错误同码报告。
- `XADM-PKG-502`：种子目录存在、`manifest.json` / `menu.json` / `menumeta.json` 合法 JSON、`menu.json` 数组字段完整 / `name` 唯一 / 权限点 `path` 非空；模块声明的 `menus` 须在种子或平台 `loadjson/menu.json` 中存在。
- `XADM-PKG-503`：`frontend.extensions` 目录存在时须含源码文件；`locales` 下 `zh-CN.yaml ↔ en.yaml` 成对、YAML 可解析、嵌套键集合对称；后端包级 `locales/*.json` 按 zh/en 配对校验键集合对称；前端源码与 `frontend/` 构建产物禁止 `@/`（`@/sdk/` 除外）、`@build/`、宿主模块与相对越界路径。
- `XADM-PKG-504`：菜单种子 `component` / `name` ↔ 前端 `pages` ↔ 权限点 ↔ 清单 / 种子四向对账。

### `xadmin package check [--host <ver>] [--json]`

对 `discover_package_records()` 调 `validate_package_registry(records, host_version=target)`，按目标宿主版本检查已发现 / 已安装包兼容性；
载荷 `{ok, host, checked, registered, problems}`；有问题退出码 `1`。

### `xadmin package why <name> [--json]`

按 package id / app label / module id / permission / `routes` / `ws` / `tasks` / `menus` 子串 / contracts 匹配归属；
载荷 `{ok, query, count, matches:[{package, version, kind, id, detail}]}`（`kind` 取 `package` / `app` / `module` / `permission` / `contract`）；
未命中沿用 `show` / `settings` 风格 `{ok:false, query, count:0, matches:[], problems:[XADM-PKG-301]}`、退出码 `1`。

## 二、HTTP 管理端点（`/api/xadmin/plugins`）

与 `xadmin runtime` CLI 对齐；路径无尾斜杠，挂载在 `server/urls.py` 的 `^api/xadmin/` 下。走默认 DRF 权限链（`IsAuthenticated` + 菜单权限点，权限点挂在 `system/seeds/menu.json` 的 `SystemCodeGen` 页面下，`admin` 角色由 `system/seeds/grants.json` 默认授予，超管可访问；未登录 401、无权限点 403）。运行时根取进程级默认宿主（尊重 `XADMIN_PLUGIN_RUNTIME_DIR`），上传经独立临时目录落盘并随请求清理。

响应信封 `{code, detail, requestId, timestamp, data}`：成功 `code=1000`/200；失败 `code=1001`、`data` 仍为结构化载荷（`problems[]` 含问题码）；`XADM-PKG-301`→404、`XADM-PKG-409`/`407`→409、其余 400。

| 方法与路径 | 权限码 | 参数 / 行为 | 成功 `data` 要点 |
| --- | --- | --- | --- |
| `GET /api/xadmin/plugins` | `list:SystemCodeGen` | 只读扫描 | `{ok, dir, order, plugins[], problems[]}`；条目含 `error_details` / `integrity` / `observed` / `drift` |
| `GET /api/xadmin/plugins/health` | `health:SystemCodeGen` | 健康快照；有插件问题时仍 200（`ok=false`） | `{ok, degraded, root, watching, watcher, order, counts, desired, actual, drift, observed, plugins, error_details, problems, manager}` |
| `GET /api/xadmin/plugins/routes` | `routes:SystemCodeGen` | runtime 路由表只读快照（不加载插件、不改状态） | `{routes: [{pattern, methods, package_id, name, requires_auth, public, permission, metadata}]}` |
| `GET /api/xadmin/plugins/<id>` | `retrieve:SystemCodeGen` | 单插件详情；未知 404 | `{ok, id, name, version, kind, path, state, enabled, desired_enabled, available, integrity, error, error_details, degraded, manifest, plugin, manager_status, registered, service_count, extensions, capabilities, health, watcher, problems}` |
| `POST /api/xadmin/plugins/<id>/enable` | `enable:SystemCodeGen` | 校验存在与依赖 → 持久化启用意图并加载；失败回滚状态文件 | `{ok, action:"enable", id, plugin, error, problems, order, plugins}`；阻塞依赖问题 → 400 |
| `POST /api/xadmin/plugins/<id>/disable` | `disable:SystemCodeGen` | 移除启用意图并停用 / 卸载；未知 404 | 同上，`action:"disable"` |
| `POST /api/xadmin/plugins/<id>/reload` | `reload:SystemCodeGen` | 热重载（保留启用状态；未注册先同步注册）；失败由管理器回滚旧版本 | 同上，`action:"reload"`，另含 `state`、`version` |
| `POST /api/xadmin/plugins/<id>/rollback` | `rollback:SystemCodeGen` | 恢复 `.history` 最新历史版本并 `sync()`（保留启用状态）；无历史 / 同步失败 → 409，未知 → 404 | 同上，`action:"rollback"`，另含 `state`、`version` |
| `POST /api/xadmin/plugins/<id>/remove` | `remove:SystemCodeGen` | 卸载运行时插件（删目录 / 历史 / 启用意图 / 安装记录 / 制品）；body 或 query 的 `confirm` 必须与 id 精确一致，否则 409 / `XADM-PKG-407`；成功写 `remove` 审计 | `{ok, action:"remove", package_id, removed[], order, plugins, problems}` |
| `POST /api/xadmin/plugins/install` | `install:SystemCodeGen` | multipart：`file`（必填 `.xadminpkg`）、`enable`、`force`（`1/true/yes/on`）；按可信公钥与签名策略验签；已存在未 `force` → 409 | `{ok, action:"install", package_id, version, path, enabled, plugin, error, problems, order, plugins}` |
| `POST /api/xadmin/plugins/upgrade` | `upgrade:SystemCodeGen` | multipart：`file`（必填）；按可信公钥与签名策略验签；覆盖落盘并保留启用状态（版本变化热更新 / 同版本重载） | 同上，`action:"upgrade"` |

**上传 / 签名 / 审计**：上传上限默认 **20 MB**（`XADMIN_PLUGIN_UPLOAD_MAX_BYTES`），固定落盘名 `archive.xadminpkg`；缺 `file` / 空文件 → 400、超限 → 413；归档损坏 / 校验和或签名失败 → 400（`401/402/403`）；冲突或写盘失败 → 409；未知插件 → 404。HTTP 用 `trusted_keys()` 与 `package_signature_policy()`（`--key` 仅 CLI）。enable / disable / reload / rollback / remove / install / upgrade 写 `OperationLog`，失败只告警。

**runtime 扩展管理端点（`/api/xadmin/extensions-admin`）**：走默认 DRF 权限链（权限点挂 `SystemCodeGen` 页面）：

| 方法与路径 | 权限码 | 参数 / 行为 | 成功 `data` 要点 |
| --- | --- | --- | --- |
| `GET /api/xadmin/extensions-admin` | `list:ExtensionAdmin` | 列出已安装扩展 | `{ok, dir, count, extensions[], problems[]}`；条目含 `id/version/path/manifest_path/layout/trust/trusted/signed` |
| `POST /api/xadmin/extensions-admin/install` | `install:ExtensionAdmin` | multipart：`file`（zip 构建产物）、可选 `force`；复用上传上限 / 安全解包 / 验签后原子安装 | `{ok, action:"install", extension_id, version, path, trust, signed, policy, warnings, problems}` |
| `POST /api/xadmin/extensions-admin/remove` | `remove:ExtensionAdmin` | JSON `{id, version?}` | `{ok, action:"remove", extension_id, removed[], problems}`；不存在 404 |

错误码映射同插件端点。前端入口：代码生成页「扩展管理」抽屉（`ExtensionAdminPanel.vue`，`list|install|remove:ExtensionAdmin` 门控，无需新增菜单 / 路由）。

## 三、watcher 浸泡脚本

### 3.1 watcher 运行统计与抖动配置

`health()`（`watching` + `watcher`）、`status` 与 `watch_stats()` 共用快照：`interval` / `fallback_interval`（`min(max(interval,0.05)×5,30)`）/ `jitter_ratio` / `started_at` / `stopped_at` / `last_poll_at` / `last_change_at` / `polls` / `changes` / `reloads` / `syncs` / `failures` / `last_error` / `watcher_alive` / `watcher_threads` / `driver`（`watchdog`/`polling`）/ `watch_events`；`start_watcher` 清零统计，`stop_watcher()` 记 `stopped_at` 并 `join`；`watchdog>=4` 默认依赖（缺失回退轮询），可用时事件驱动。

**抖动**：每轮等待 `interval * (1 + uniform(-jitter_ratio, +jitter_ratio))`；`jitter_ratio` 参数优先，否则读 `XADMIN_PLUGIN_RUNTIME_WATCH_JITTER`（默认 `0.1`，`0` 关闭，范围 `0~1`，非法回落 / 越界 `ValueError`）。仅 `web` 角色执行 `sync()` + watcher（`worker` / `beat` / `cli` / `test` 跳过）；多进程共享根时状态文件经 `.runtime-state.lock`（`flock`）串行合并；DB 后端无文件变化时也比较控制面 `generation` 与 `applied_generation` 收敛。

### 3.2 浸泡脚本与多进程实测

`scripts/plugin_runtime_watch_soak.py`：临时目录创建最小插件（`soak_plugin`），启动 watcher 循环「原子替换 `plugin.py` → 每 5 轮切换状态文件 → 每 7 轮手动 `reload`」，校验返回值 / 状态并统计指标；导入 Django 前固定 `XADMIN_PLUGIN_RUNTIME_WATCH=0` 与 `XADMIN_PLUGIN_RUNTIME_DIR=<root>`，不触碰工作区数据并自动清理。`--workers N`（`1~16`）派生 N 个独立子进程共享根与状态文件。

参数：`--dir`（默认临时目录）、`--duration`（默认 `30.0`）、`--interval`（默认 `0.05`）、`--cycles`（默认 `0` 不限）、`--workers`（默认 `1`）、`--json`、`--tracemalloc`。
结果字段：`ok` / `root` / `duration` / `interval` / `cycles` / `reloads` / `failures` / `polls` / `changes` / `syncs` / `last_error` / `watch_stats` / `module_count` / `module_growth` / `module_peak` / `watcher_alive` / `watcher_threads` / `watcher_threads_after_stop` / `memory_peak_mb` / `elapsed` / `worker_results`（多进程另含 `worker_summary`）。`ok` 判据：`failures == 0`、`cycles > 0`、`watcher_alive=true`、`module_count == 1` 且 `module_growth == 0`、`watcher_threads_after_stop == 0`、`cleanup=true`；多进程另要求全部子进程收敛、无失败、无泄漏。

**实测**（本机）：`--duration 120 --interval 1` → `cycles=85`、`failures=0`；`--workers 3 --duration 60` → `cycles=1032`、全部 `converged=true`；`--duration 60 --interval 0.05` → `cycles=255`、`module_growth=0`。**局限**：分钟级短时，不覆盖天级驻留与子进程插件；轮询有秒级延迟；单测见 `test_plugin_runtime_soak.py`、`test_plugin_runtime_watch_metrics.py`。

## 四、环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `XADMIN_PLUGIN_RUNTIME_DIR` | `<PROJECT_DIR>/plugins_runtime` | 运行时插件根目录（`--dir` / 显式 `root` 优先） |
| `XADMIN_PLUGIN_RUNTIME_WATCH` | 未设置 / 空串 = 开启 | 启动期 `sync()` + 文件轮询开关（仅 `web` 角色执行）；`1/true/yes/on` 开启，其它非空值（常用 `0/false/no/off`）关闭；pytest 与管理命令自动跳过 |
| `XADMIN_PLUGIN_RUNTIME_WATCH_JITTER` | `0.1` | watcher 轮询间隔抖动比例（`0~1`，每轮间隔乘以 `1 ± ratio`；`0` 关闭；非法值回落默认；`start_watcher(jitter_ratio=...)` 显式参数优先） |
| `XADMIN_PLUGIN_RUNTIME_STATE_BACKEND` | `auto` | 运行时插件状态后端：`file` / `db` / `auto`（非法回落 `auto`）；`auto` 探测 DB 连接与状态表，可用选 `db` 否则 `file`；显式 `db` 不可用抛错；直接构造宿主默认仍 `file` |
| `XADMIN_PROCESS_ROLE` | 按 argv 识别 | 进程角色：`web` / `worker` / `beat` / `cli` / `test`（合法优先，非法忽略）；仅 `web` 启动 watcher，`test` / `cli` 跳过启动期审计接线；argv 识别 `celery` / `beat` / `pytest` / `xadmin` 与管理命令 |
| `XADMIN_PACKAGE_SIGNATURE_POLICY` | 按环境判定（生产 `signed-only`） | 签名策略：`signed-only` 拒绝未签名（`XADM-PKG-403`）/ `allow-unsigned` 放行；优先级 env → 同名配置 → pytest / `DEBUG` / `DEBUG_DEV` → 生产与独立脚本 `signed-only`；非法值告警忽略 |
| `XADMIN_OFFICIAL_PACKAGES` | 空 | 逗号分隔的官方包 id，作为显式 `official_ids` 追加（id 命中即 `builtin`）；默认扫描 id 仍须位于官方目录（`path_bound_ids`） |
| `XADMIN_PLUGIN_STRICT_SECURITY` | 按环境判定（生产语义开启） | 严格安全开关（真 / 假值优先；pytest / `DEBUG` / `DEBUG_DEV` 关闭；其余开启）：第三方须 `subprocess` + 实测隔离（`bwrap` / `wrapper`），`inprocess` 须逐包 `package inprocess-opt-in`，`enforce_grants` 对未托管 fail-closed |
| `XADMIN_PLUGIN_UPLOAD_MAX_BYTES` | `20971520`（20 MB） | HTTP 上传归档上限（正整数字节；非法 / 空值回退默认值） |
| `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS` | 空 | 宿主开启的敏感扩展点（逗号 / 空白分隔；env 或同名 settings）；`core.auth.policy` / `core.http.interceptor` / `core.menu.provider` 为 `host_opt_in=True`，未开启时第三方注册抛 `XADM-PKG-410` 无副作用；`builtin` / `dev_mode=True` 免开关；插件不可定义 / 覆盖标准点与保留元数据 |
| `XADMIN_PLUGIN_WORKER_ISOLATION` | `auto` | 内置 worker 隔离模式：`auto` 有可用 bwrap 才启用最小只读绑定（空根 + `--unshare-all` + 只读绑定、数据目录可写），不可用告警回退（`effective=none`）；`bwrap` 要求内置；`off`/`0`/`false`/`no` 关闭；严格模式 `effective=none` 时 doctor fail 且第三方 subprocess 被拒；一次性沙箱共用 |
| `XADMIN_PLUGIN_WORKER_WRAPPER` | 空 | worker 隔离命令前缀（bwrap / nsjail / docker run 等，`shlex.split` 后置于解释器命令之前；一次性沙箱同样复用）；**优先级最高**；空值 / 解析失败仅告警并回退 |
| `XADMIN_PLUGIN_ACTIVATION_CLAIM_TTL_SECONDS` | `120` | DB 激活申领租约 TTL（秒，正数；非法 / 非正回落 `120`）；过期 claim 可被其他进程接管；`claim_activation_state(..., ttl_seconds=0)` 可立即接管（测试） |
| `XADMIN_PLUGIN_LOCAL_VERIFY` | `strict` | 完整性复核策略：`strict` 阻断（`sync()` 停用；缺锚点 / 记录读取失败 `unavailable` 同阻断；快照通过再原子切换）/ `warn` 告警加载 / `off` 跳过；非法回落 `strict`；不一致 `XADM-PKG-402`；缓存 512，promote 重算 |
| `XADMIN_PLUGIN_ARTIFACT_SYNC_VERSION` | 未设置（开启） | 设为 `0` 关闭 DB 制品版本强收敛（仅补缺失插件）；默认本地版本与控制面不一致时 `overwrite=True` 覆盖（旧版本入 `.history`） |
| `XADMIN_PACKAGE_AUDIT` / `XADMIN_PACKAGE_AUDIT_STRICT` | 空 | 构建时漏洞扫描：前者为真值调用 `pip-audit` / `npm audit`；后者为真值时发现漏洞以 `XADM-PKG-405` 阻断构建 |
| `XADMIN_PLUGIN_DATA_DIR_ROOT` | `<module_root.parent>/.plugin-data` | worker 隔离数据目录根（`<root>/<package_id>`）；提供 `module_root` 时注入 `XADMIN_PLUGIN_DATA_DIR` / `HOME` / `TMPDIR`，创建失败仅告警 |
| `XADMIN_CLIENT_DIR` | 同级 `../xadmin-client` | 脚手架前端仓根探测（`--frontend-root` 优先） |
| `DJANGO_SETTINGS_MODULE` | `server.settings` | `xadmin` console script 独立入口的默认设置模块（同名环境变量优先） |
| `XADMIN_PLUGIN_ARTIFACT_MAX_BYTES` | `8388608`（8 MiB） | 归档写入 `PackageArtifact` 大小上限（正整数字节；env 优先，其次 settings，非法回落默认）；超限不入库，其他节点需调大或手工分发 |
| `XADMIN_EVENT_OUTBOX_ENABLED` | 按环境判定（生产语义开启） | 领域事件出箱总开关；合法真 / 假值优先；pytest（`PYTEST_CURRENT_TEST`）默认关闭；否则读同名 settings，缺省开启 |
| `XADMIN_EVENT_OUTBOX_MAX_ATTEMPTS` | `5` | 单事件最大投递尝试次数（正整数），达到后转 `dead`（死信） |
| `XADMIN_EVENT_OUTBOX_RETRY_BASE_SECONDS` | `5` | 失败退避基数秒数，退避 `base * 2^(attempts-1)`、上限 3600s（正整数） |
| `XADMIN_EVENT_OUTBOX_LEASE_SECONDS` | `300` | `processing` 租约秒数，超过未完成回收为 `pending`（正整数） |
| `XADMIN_EVENT_OUTBOX_DISPATCH_INTERVAL_SECONDS` | `1` | watcher 自动分派节流间隔秒数（非负；非法回落默认） |

启动期角色与跳过规则：`process_role()` 优先读 `XADMIN_PROCESS_ROLE`，否则按 argv 识别——pytest（`PYTEST_CURRENT_TEST` /
`pytest` 在 `sys.modules` / 程序名 `pytest`/`py.test`/`pytest*`）或 `manage.py test` → `test`；`xadmin` 与下列管理命令 →
`cli`；程序名或参数含 `celery` / `beat` → `worker` / `beat`；其余默认 `web`。仅 `web` 角色执行 `sync()` + watcher；
`DevtoolsConfig.ready()` 在非 `test` / `cli` 角色注册生命周期审计钩子（`OperationLog.module="plugin:lifecycle"`，幂等、异常只告警）。
跳过的管理命令（`sys.argv[1]` 命中）：`migrate`、`makemigrations`、`test`、`shell`、`dbshell`、
`load_init_json`、`collectstatic`、`xadmin`、`check`、`doctor`、`dumpdata`、`loaddata`、`upgrade_check`、`post_upgrade`、
`sync_menu_permissions`、`sync_field_permissions`、`generate_crud`、`seed_demo_all`。

watcher（`RuntimeWatcher`）用 `os.scandir` 比较运行时根（状态文件 + 插件文件签名，忽略缓存 / 符号链接）；`reload_changed()` 跳过 `sync()` 已重载包，仅对状态签名未变化的变更插件 `reload()`，`sync()` 异常保留旧快照供下轮重试，单个失败隔离计入 `problems`；watchdog 空闲 tick 只计 `polls` / `last_poll_at` 并分出箱、不做全树 `snapshot_root`；兜底扫描间隔 `fallback_interval`；`stop_watcher()` 退出并 `join`。统计经 `health()["watcher"]` / `status(id)["watcher"]` / `watch_stats()` 读取。
