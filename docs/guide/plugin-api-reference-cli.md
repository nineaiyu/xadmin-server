# 插件 CLI 与 HTTP 管理端点参考

> 插件运行时框架的**命令行、HTTP 管理端点、环境变量与 watcher 浸泡脚本**参考，签名 / 字段 / 问题码以代码为准。
> 后端 SDK 核心见 [plugin-api-reference.md](plugin-api-reference.md)；前端 SDK 见 [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)；
> 架构与流程见 [plugin-framework.md](../architecture/plugin-framework.md)；上手见 [plugin-quickstart.md](plugin-quickstart.md)；
> 能力边界见 [plugin-limitations-and-roadmap.md](plugin-limitations-and-roadmap.md)，专项验证与遗留待办见
> [plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md)。

## 一、CLI 参考

入口：`python manage.py xadmin ...` 或 console script `xadmin ...`（同一实现与参数解析；独立入口默认
`DJANGO_SETTINGS_MODULE=server.settings`，设置不可加载时 fail-fast）。`--json` 时 stdout 只输出单个合法 JSON，
诊断与错误写 stderr；退出码：成功 `0` / 问题码失败 `1` / 参数用法错误或未知子命令 `2`。

**独立分发**：`xadmin` console script 由工作区成员 `packages/xadmin-cli`（分发名 `xadmin-cli`，薄入口
`xadmin_cli.entrypoint:main`）唯一声明，依赖 `xadmin-devtools`（CLI 实现 `devtools.services.xadmin_cli.entrypoint`）；
`xadmin-devtools` 不再重复声明同名 script。`uv sync` 后 `.venv/bin/xadmin` 即来自 `xadmin-cli`，
可离线构建/安装：`uv build --package xadmin-cli`（wheel 只含 `xadmin_cli` 入口包与 `entry_points.txt`，不携带宿主业务 app）。

### `xadmin dev <plugin_dir> [--once] [--json] [--interval <秒>]`

- 行为：校验清单 → 独立 `PluginRuntimeManager` 注册 / 加载 / 启用 → 输出状态、扩展点贡献、服务计数、能力与健康快照；
  退出时移除插件，不残留模块缓存与线程（不写 `.runtime-state.json`、不访问数据库、不修改宿主配置）。
- 位置参数 `plugin_dir`：插件目录（含 `xadmin.json` 与可选 `plugin.py`）。
- `--once`：只跑一次并退出（成功 `0` / 失败 `1`；清单非法时 `state="invalid"`，加载 / 启用失败 `state="failed"`）。
- 非 `--once`：单线程轮询插件目录文件变化（`--interval` 默认 `0.5` 秒，最小有效值 `0.01`），变化时 `reload()` 并输出事件；
  `KeyboardInterrupt` 优雅退出（退出码 `0`）。变化快照忽略 `__pycache__` / `.git` / `node_modules` / `*.pyc` / `*.pyo` / `.DS_Store` / 符号链接。
- `--json`：单次输出单个 JSON；监听模式按行输出 JSONL（每事件一行合法 JSON），问题写 stderr。
- JSON 字段：`ok`、`plugin_dir`、`package_id`、`name`、`version`、`state`、`enabled`、`status`（`PluginStatus.to_dict()` 或 `null`）、
  `registered`（含 `routes` 计数）、`services: {"count": n}`、`extensions`（`point_id` / `contribution_id` / `version` / `priority` / `metadata`）、
  `capabilities`、`health`、`problems`；监听事件额外含 `"event": "initial" | "reload"`。
- 权限补充：runtime 插件 `PluginContext.register_route` 需清单声明 `route.register`（`KNOWN_PERMISSIONS` 新增 `ROUTE_REGISTER`，与 `extension.register` 等并列）。

### `xadmin dev init [--dir <path>] [--force] [--preset core|standard|full] [--json]`

- 生成最小开发工作区（`plugin_dir` 传 `init` 等价）；默认目录 `./xadmin-dev`，`--preset` 取 `MODULE_PRESET` 预设（默认 `core`）。
- 生成物：`config.yml`（`MODULE_PRESET`、`XADMIN_APPS: []`、`XADMIN_PLUGIN_RUNTIME_DIR: <root>/plugins_runtime`、
  `XADMIN_PLUGIN_RUNTIME_STATE_BACKEND: file`，不含密钥）、`README.md`（下一步：`package create`、`xadmin dev <dir>`、
  合并配置到宿主并用 `ops/dev_up.sh --hot` 启动）、`plugins/.gitkeep`、`plugins_runtime/.gitkeep`；不实际拉起容器。
- 目标目录非空且未 `--force` 返回 `XADM-PKG-409` 且不写任何文件；`--force` 仅覆盖上述生成文件、不删除其他文件。
- `--json` 载荷：`{ok, root, preset, files, next_steps}`（失败含 `problems`）；退出码 `0` / `1`。

### `xadmin dev up [--dir <path>] [--port 8896] [--host 0.0.0.0] [--with-demo] [--no-serve] [--dry-run] [--isolated-db] [--db-name <name>] [--container] [--container-image <image>] [--container-network <net>] [--container-name <name>] [--json]`

- 一键本地开发宿主（`plugin_dir` 传 `up` 等价）：自动补齐工作区缺失文件（已有 `config.yml` 不覆盖）→ `migrate` →
  `load_init_json` → 可选 `seed_demo_all`（`--with-demo`，演示账号 `admin/admin123`）→ 子进程启动
  `manage.py runserver <host>:<port> --noreload`（环境变量注入 `XADMIN_PLUGIN_RUNTIME_DIR=<root>/plugins_runtime`、
  `XADMIN_PROCESS_ROLE=web`）。
- `--isolated-db [--db-name <name>]`：在宿主 PostgreSQL 实例上确保独立开发库存在（缺省 `xadmin_dev_<8位sha1>`，合法库名
  `^[a-z0-9_]{1,63}$`，已存在复用；非 PostgreSQL / 建库失败返回 `XADM-PKG-409`），内存内切换默认连接执行数据库步骤（退出恢复），
  启动子进程追加 `DB_DATABASE` 与 `XADMIN_CONFIG_OVERRIDES={"DB_DATABASE": <name>}`（优先级高于 config.yml）；独立库不自动删除，
  用 `xadmin dev clean` 显式清理。
- `--container`：数据库步骤仍在宿主执行，宿主进程改在独立 Docker 容器运行（默认镜像 `xadmin-server:latest`、默认自动探测
  `xadmin-server_net` 存在则 `--network`、挂载 `<repo>:/data/xadmin-server` 与 `<root>:/data/xadmin-workspace`、注入
  `XADMIN_PLUGIN_RUNTIME_DIR=/data/xadmin-workspace/plugins_runtime`、`XADMIN_PROCESS_ROLE=web` 与独立库覆盖；
  `--dry-run` 载荷增加 `container`（`enabled/image/name/network/argv/mounts/env`）；`KeyboardInterrupt` 执行 `docker stop -t 5 <name>`；
  Docker CLI 缺失 / 启动失败 / 非零退出码返回 `XADM-PKG-409`（提示检查 `DOCKER_HOST` / 镜像 / 网络）。
- `--dry-run`：不触库 / 不启动子进程，返回计划载荷 `{ok, dry_run, root, preset, port, with_demo, isolated_db, database, db_name, steps, next_steps}`；
  `--no-serve`：只准备数据库与种子，返回 `{ok, prepared, root, demo_account?, database, next_command, steps, problems}`。
- 步骤失败返回 `XADM-PKG-409` 结构化问题并短路后续步骤；`KeyboardInterrupt` 终止子进程 / 停止容器返回 0。

### `xadmin dev clean [--dir <path>] [--db-name <name>] [--confirm <db_name>] [--dry-run] [--json]`

- 删除 `dev up --isolated-db` 创建的独立开发库（`plugin_dir` 传 `clean` 等价）；`--db-name` 省略按工作区派生
  `xadmin_dev_<8位sha1>`，仅 PostgreSQL；库不存在幂等成功。
- 非 `--dry-run` 必须 `--confirm <db_name>` 精确匹配，否则 `XADM-PKG-407`；`--dry-run` 只探测存在性
  （payload 含 `database` / `exists` / `would_drop`）；删除前终止该库连接，失败 `XADM-PKG-409`；`--json` stdout 单 JSON。

### `xadmin runtime ...`

通用参数 `--dir <root>`（省略取 `XADMIN_PLUGIN_RUNTIME_DIR`，再回落 `<PROJECT_DIR>/plugins_runtime`）、`--json`。
`clear-storage` 的 `--collection` 非法 → `XADM-PKG-409`，空 package id → `XADM-PKG-102`。
载荷中 `plugins` 条目为 `{id, version, state, enabled, desired_enabled, available, path, error, runtime_capabilities, requires_restart}`（非法清单条目 `state="invalid"`；`requires_restart` = 清单 `runtime.requiresRestart` 或 `backend.apps` 非空）。

| 子命令 | 参数 | 行为 / 载荷要点 | 退出码 |
| --- | --- | --- | --- |
| `list` | `[--dir] [--json]` | **只读**（不改状态文件、不加载插件）：`{ok, dir, order, plugins, problems}` | 0/1 |
| `status <id>` | `[--dir] [--json]` | `{ok, id, name, version, kind, description, path, state, enabled, desired_enabled, available, error, manifest, plugin, manager_status, registered, service_count, extensions, capabilities, health, watcher, problems}`；未找到 `XADM-PKG-301` | 0/1 |
| `health` | `[--dir] [--json]` | `{ok, root, watching, watcher, order, counts{total, available, enabled, errors}, plugins, problems, manager}` | 0/1 |
| `enable <id>` | `[--dir] [--json]` | 校验存在与阻塞问题 → 持久化启用意图 → `sync()`；失败回滚状态文件。载荷含 `action="enable"`、`plugin`、`plugins`、`problems` | 0/1 |
| `disable <id>` | `[--dir] [--json]` | 持久化移除启用意图并停用 / 卸载；未找到 `XADM-PKG-301` | 0/1 |
| `reload <id>` | `[--dir] [--json]` | 热重载（未注册先 `sync()`；保留启用状态）；失败由管理器回滚旧版本 | 0/1 |
| `rollback <id>` | `[--dir] [--json]` | 把 `<root>/.history/<id>/` 最新历史版本换回 `<root>/<id>` 并 `sync()` 重载（保留启用状态；同步失败尝试换回原版本）；无历史版本 `XADM-PKG-409`，未知插件 `XADM-PKG-301`；载荷含 `action="rollback"` | 0/1 |
| `install <archive.xadminpkg>` | `[--dir] [--enable] [--force] [--key <pubkey>] [--trusted-keys <dir>] [--signature-policy <signed-only\|allow-unsigned>] [--json]` | 校验归档（401/402/403）→ 安全解包 → 清单兼容校验 → 原子替换 `<root>/<package_id>/`（旧版本移入 `.history`，保留最近 2 份）；已存在且未 `--force` → `409`；`--enable` 失败回滚状态文件；`--key` 优先于可信公钥目录；载荷含 `action="install"`、`package_id`、`version`、`path`、`enabled` | 0/1 |
| `upgrade <archive.xadminpkg>` | `[--dir] [--key <pubkey>] [--trusted-keys <dir>] [--signature-policy <signed-only\|allow-unsigned>] [--json]` | 覆盖安装并保留启用状态（旧版本移入 `.history`）；版本变化由 `sync()` 触发管理器热更新，同版本重装触发热重载；`action="upgrade"` | 0/1 |
| `clear-storage <id>` | `[--collection <name>] [--dir] [--confirm <id>] [--dry-run] [--json]` | 清理 runtime 插件 JSON 存储记录（`StorageBackend.clear_package` / `count_package`，`collection` 省略 = 全部集合）；`--dry-run` 只计数；非 dry-run 需 `--confirm <id>` 否则 `XADM-PKG-407`；目录不存在也可清（卸载后清理）；成功写 `clear-storage` 审计 | 0/1 |

### `xadmin extension ...`

管理前端 runtime 扩展离线产物（`pnpm build:runtime-extension` 输出 `<out>/<id>/<version>/`），托管目录默认 `<BASE_DIR>/extensions`（`--dir` 覆盖）。
通用参数 `--json` 输出单个合法 JSON，错误行进 stderr，退出码 0/1。

| 子命令 | 参数 | 行为 / 载荷要点 | 退出码 |
| --- | --- | --- | --- |
| `list` | `[--dir] [--json]` | 扫描双布局返回已安装扩展（`id` / `version` / `path` / `layout` / `trust` / `trusted` / `signed`） | 0/1 |
| `verify <built_dir>` | `[--trusted-keys <dir>] [--signature-policy signed-only\|allow-unsigned] [--json]` | 校验清单字段 / 安全相对路径 / `files` SHA-256 / 未声明文件与符号链接 / Ed25519 签名（`signed-only` 拒未签名） | 0/1 |
| `install <built_dir>` | `[--dir] [--force] [--trusted-keys <dir>] [--signature-policy ...] [--json]` | 先 `verify` 再临时目录 + 原子复制到 `<extensions_dir>/<id>/<version>/`；同版本冲突未 `--force` → `XADM-PKG-409` | 0/1 |
| `remove <id>` | `[--version <v>] [--dir] [--json]` | 移除指定版本或该 id 全部版本；不存在 `XADM-PKG-301` | 0/1 |
| `pack <built_dir>` | `--output <zip> [--trusted-keys <dir>] [--signature-policy ...] [--json]` | 先 `verify`，通过后按 `<id>/<version>/...` 布局打 zip（临时文件 + 原子替换）；校验失败不产出文件 | 0/1 |
| `publish <built_dir>` | `--url <host_base_url> --token <bearer_token> [--force] [--trusted-keys <dir>] [--signature-policy ...] [--json]` | 本地校验并打包 → `POST <url>/api/xadmin/extensions-admin/install`（multipart + `Authorization: Bearer`）→ 解析统一响应；网络错误转 `XADM-PKG-409` | 0/1 |

**状态后端与代次**：`RuntimePluginHost(..., state_backend="file")` 直接构造默认仍为 `file`（兼容测试）；`get_runtime_host()` / `maybe_start_runtime_watch()` / `xadmin runtime` 使用 `auto`。
`resolve_state_backend` 读取 `XADMIN_PLUGIN_RUNTIME_STATE_BACKEND`（`file` / `db` / `auto`，非法值回落 `auto`）：`auto` 探测 Django 连接与状态表 `devtools_runtime_plugin_state` 是否存在，可用选 `db`，不可用回落 `file`；显式 `db` 不可用抛 `RuntimeError`。
DB 控制面（迁移 `devtools/migrations/0001_initial.py`）含 `RuntimePluginState`（`package_id` 唯一、`enabled`、`generation`，表 `devtools_runtime_plugin_state`）与单例 `RuntimePluginControl`（`pk=1`、全局 `generation`、`leader_id`、`lease_expires_at`、`state_imported`（BooleanField，默认 `False`），表 `devtools_runtime_plugin_control`）；`db_update_state` 在 `transaction.atomic()` 内以 `select_for_update()` 锁控制面行，按差异更新状态行（停用只置 `enabled=False` 不删行）并递增全局代次与受影响行代次，并发写不丢更新。
（`clear-storage` 复用 `StorageBackend.clear_package` / `count_package`，`collection` 省略表示该包全部集合；`--collection` 非法 → `XADM-PKG-409`，空 id → `XADM-PKG-102`；目录不存在也可清。）
`sync()` 载荷增加 `generation` / `state_backend` / `state_imported` / `migrated_from_file`（后两项可选），并维护 `applied_generation`；DB 后端 `reload_changed()` 在无文件变化时检测 `db_generation() != applied_generation` 并 `sync()` 收敛；DB 后端 `list` / `status` 使用 DB 期望状态。`enable` / `disable` 在 DB 后端走 `db_update_state` 原子读改写（`file` 后端保留 `state_lock`），失败回滚按后端合并本次意图。

**存量文件 → DB 迁移**：`import_file_state(root, *, force=False)` / `ensure_file_state_imported(root)` 在 DB 后端首次使用时一次性把 `.runtime-state.json` 启用意图导入状态行（`select_for_update` + 置 `state_imported=True`）；DB 已有状态行且非 `force` 只置标记不覆盖；文件缺失 / 损坏只置标记不递增代次；仅导入到非空启用列表或 `force` 覆盖时递增全局代次；返回 `{"migrated","state_imported","enabled","generation"}`。`RuntimePluginHost.sync()` 在 DB 后端先调用 `ensure_file_state_imported(root)`（已导入时单次只读快速返回）。

**批量状态查询**：`db_enabled_map()` 单次 `values_list("package_id", "enabled")` 返回全部启用映射；`RuntimePluginHost._enabled_ids_locked()`（file 读文件、db 走 `db_enabled_map` 过滤启用项）供 `_list_plugins_locked` / `status` 使用，不再逐插件查表。

**单写者租约锁**：`control_plane_lock(owner, lease_seconds=300, timeout=10.0, required=False, renew_interval=None)` 基于控制面行 `leader_id` + `lease_expires_at` 租约（仅获取 / 释放 / 续租的短事务持行锁）；`lease_seconds` 支持小数秒（下限 `0.05`）；被其他未过期持有者占用时等待重试，超时抛 `ControlPlaneBusyError`（问题码沿用 `XADM-PKG-409`）；同线程同 owner 可重入；DB 不可用默认安静降级 no-op（`required=True` 抛 `RuntimeError`）。
**后台续租**：获取成功后启动 daemon 线程 `xadmin-plugin-runtime-lease-renewer`，间隔缺省 `max(lease_seconds / 3, 0.05)` 秒（`renew_interval` 可覆盖）；每次在短事务内仅当 `leader_id == owner` 且租约未过期时刷新 `lease_expires_at`；退出时 stop + join 并仅释放仍属于自己的租约；线程关闭自己创建的 DB 连接；续租异常只告警并继续下一轮，确认失去租约（被接管 / 已过期）时线程退出。
接入点：`install_archive` / `upgrade_archive`、`package install`（非 dry-run）、`package upgrade` / `remove`（非 dry-run）、`package purge`（非 dry-run）；忙时返回 `XADM-PKG-409` 结构化结果；**dry-run 不取锁**。
**已知边界**：进程退出 / 强杀后租约到期自动失效，其他写者可接管；续租线程异常只告警，不保证无限续租；非 POSIX 无文件跨进程锁。

### `xadmin package create <name> --template ...`

`--template` 取 `fullstack` / `backend` / `adapter` / `widget`（省略保持既有默认行为）。通用参数：
`--with-demo-model`、`--no-frontend`、`--path <输出根>`、`--frontend-root <根>`、`--host <版本区间>`（默认 `>=5.1,<6`）、
`--force`、`--dry-run`、`--json`；前端仓根解析优先级：`--frontend-root` > `XADMIN_CLIENT_DIR` > 同级 `xadmin-client`。
命名归一：`my-notes` / `my_notes` → 包 id `my_notes`、组件 `MyNotes`、前端目录 `my-notes`，缺省输出到 `<宿主工程>/plugins/<dir>`。
`--json` 载荷 `{ok, package_id, files, manifest, problems}`；目标目录非空且未 `--force` 报 `XADM-PKG-301`。

| 模板 | 后端产物 | 前端产物 | 清单要点 |
| --- | --- | --- | --- |
| `fullstack` | v2 骨架（`pyproject.toml` / `README.md` / `xadmin.json` / `apps.py` / `config.py` / `modules.py` / 迁移 / 种子 / 冒烟测试）+ `plugin.py`；`--with-demo-model` 追加示例模型 / CRUD / 迁移 / 权限点 | 找到前端仓根时生成 `src/extensions/<dir>/`（`index.vue`、`utils/{api.ts,hook.tsx}`、`locales`）；缺根只生成后端并告警 | `backend.apps=(id,)`、`modules` 1 个、`seeds=("seeds",)`、`permissions=["service.register","extension.register","event.subscribe"]`、`sandbox` 声明 `{"mode":"inprocess","timeoutMs":5000,"maxConcurrency":4}` |
| `backend` | 同 `fullstack` 后端 + `plugin.py` | 强制不生成（`frontend.extensions=""`） | 同 `fullstack` |
| `adapter` | `pyproject.toml` / `README.md` / `__init__.py` / `xadmin.json` / `apps.py` / `adapter.py`（`register_adapter()` + `register_capability`）/ 冒烟测试 | 无 | `backend.apps=(id,)`、无 `modules` / `seeds`、`permissions=["capability.register","extension.register"]`、`sandbox` 同默认声明 |
| `widget` | `pyproject.toml` / `README.md` / `__init__.py` / `xadmin.json`（无 `apps`）/ 冒烟测试 | 必须找到前端仓根：`src/extensions/<dir>/`（`index.ts` 用 `defineExtension` + `registerExtension` 贡献 `shellSlots: navbar-actions`、`Widget.vue`、`style.css`、`README.md`、`locales`） | `frontend.extensions=<dir>`、`sdk.frontend="^1"`、`permissions=["extension.register"]`、`sandbox` 同默认声明；缺前端根 / 与 `--no-frontend` 同用 → `XADM-PKG-001` |
| 省略 | 既有 v2 骨架（无 `plugin.py`） | 找到前端仓根时生成扩展页与 locales | 无 `permissions`；`sandbox` 省略（默认） |

四套模板的完整产物样例见 [`examples/plugin-templates/`](../../examples/plugin-templates/README.md)；
其余 `xadmin package` 动作：`list` / `show` / `validate` / `settings` / `install` / `contracts` / `seeds` / `build` / `verify` / `upgrade` / `remove` / `purge` / `restore`
（`package build` 支持 `--output`、`--force`、`--sign-key`；`package verify` 支持 `--key`、`--trusted-keys`（缺省读可信公钥目录）并按签名策略校验；`package install` 支持 `--dry-run`、`--no-install`、`--skip-migrate`、`--skip-seeds`、`--no-enable`）。

**归档签名策略与可信公钥**：`--trusted-keys <dir>` 省略时读 `<BASE_DIR>/extensions/trusted_keys/*.pub`（`keyId` = 文件名去 `.pub`）；
`--signature-policy` 省略时由 `package_signature_policy()` 解析（`devtools/services/trust_store.py`，`DEFAULT_SIGNATURE_POLICY = "signed-only"`），
优先级：① 环境变量 `XADMIN_PACKAGE_SIGNATURE_POLICY` 合法值 → ② Django settings 同名属性合法值 → ③ pytest 环境（`PYTEST_CURRENT_TEST`）`allow-unsigned` →
④ Django `DEBUG` / `DEBUG_DEV` 为真 `allow-unsigned` → ⑤ 生产语义（两者均假）`signed-only` → ⑥ 无 Django 配置的独立脚本 `signed-only`；
非法 env / settings 值告警忽略并继续后续优先级。`policy_source()` 返回来源（`env` / `settings` / `test` / `debug` / `default`），`trust_store_summary()` 含 `policy_source`（不暴露密钥）。
`signed-only` 拒绝未签名归档（`XADM-PKG-403`）；带 `signature.ed25519` 的归档始终必须验签通过：优先 `--key`，否则逐钥尝试可信公钥目录（无可信公钥仍 `XADM-PKG-403`）。
生产部署如需安装未签名 `.xadminpkg`，必须显式配置 `XADMIN_PACKAGE_SIGNATURE_POLICY=allow-unsigned`；直接调用 `verify_archive(archive)` 未传 policy 时回退 `signed-only`。

### `xadmin package settings [<id>] [--json]`

只读展示包配置 Schema 与配置键命名映射诊断（不访问数据库、不改任何配置）。省略 `<id>` 列出全部声明
`backend.settingsSchema` 的包摘要；指定 `<id>` 输出该包条目表（`KEY` / 类型 / 默认值 / 密钥 / 需重启 / 模块 / 存储键）
与 `diagnostics`（`mappings` 点分新键 → `configKey` 存量别名、`new_keys`、`legacy_without_alias`、`conflicts`）。
`--json` 载荷：`{ok, package_id, package, settings_schema, diagnostics, problems}`（省略 `<id>` 时为
`{ok, count, packages, diagnostics, problems}`）；未知包 `XADM-PKG-301`、Schema/映射冲突退出码 `1`。

### `xadmin package validate <path> [--host <ver>] [--deep] [--json]`

`--deep` 仅对**单包路径**追加深度校验（`package_deep_check.py`）：导入边界（`XADM-PKG-501`）、种子 / 权限点对账（`XADM-PKG-502`）、前端贡献与词条（`XADM-PKG-503`），问题合并进 `problems`，载荷增加 `"deep": true`；非 `--deep` 行为不变。省略路径的注册表模式跳过深度校验（官方包会 import 宿主内部模块）。
- `XADM-PKG-501`：AST 扫描包根 `.py`（跳过 `tests` / `migrations` / `__pycache__` / `node_modules` / `dist` / `build` / 隐藏目录），模块级 import 禁止宿主 app 顶层 `system`、`identity`、`file`、`audit`、`task`、`dataset`、`approval`、`ai`、`message`、`notifications`、`mfa`、`captcha`、`settings`、`integrations`、`devtools` 与 `common.core.*` 内部路径（公共面允许 `xadmin.sdk` / `common.plugin_sdk` / `common.core.modules`）；相对导入放行；函数 / 类内延迟导入豁免；源码语法错误同码报告。
- `XADM-PKG-502`：种子目录存在、`manifest.json` / `menu.json` / `menumeta.json` 合法 JSON、`menu.json` 数组字段完整 / `name` 唯一 / 权限点 `path` 非空；模块声明的 `menus` 须在种子或平台 `loadjson/menu.json` 中存在。
- `XADM-PKG-503`：`frontend.extensions` 目录存在时须含源码文件（`.vue/.ts/.tsx/.js/.jsx`）；`locales` 下 `zh-CN.yaml ↔ en.yaml`（或 `.yml`）成对、YAML 可解析、嵌套键集合对称；纯后端包不报错。

### `xadmin package check [--host <ver>] [--json]`

对 `discover_package_records()` 调 `validate_package_registry(records, host_version=target)`，按目标宿主版本检查已发现 / 已安装包兼容性；
载荷 `{ok, host, checked, registered, problems}`；有问题退出码 `1`。

### `xadmin package why <name> [--json]`

按 package id / app label / module id / permission / `routes` / `ws` / `tasks` / `menus` 子串 / contracts 匹配归属；
载荷 `{ok, query, count, matches:[{package, version, kind, id, detail}]}`（`kind` 取 `package` / `app` / `module` / `permission` / `contract`）；
未命中沿用 `show` / `settings` 风格 `{ok:false, query, count:0, matches:[], problems:[XADM-PKG-301]}`、退出码 `1`。

## 二、HTTP 管理端点（`/api/xadmin/plugins`）

与 `xadmin runtime` CLI 对齐；路径无尾斜杠，挂载在 `server/urls.py` 的 `^api/xadmin/` 下。
**鉴权语义**：走默认 DRF 权限链（`IsAuthenticated` + 菜单权限点），权限点手工维护在 `system/seeds/menu.json` 的
`SystemCodeGen` 页面下（`<动作>:SystemCodeGen`；`api/xadmin/plugins` 不在权限点自动生成面内）；`admin` 角色在
`system/seeds/grants.json` 默认授予这些权限，超管可访问；未登录 401、无权限点 403。
运行时根取进程级默认宿主（尊重 `XADMIN_PLUGIN_RUNTIME_DIR`），上传经独立临时目录落盘并随请求清理。

响应信封 `{code, detail, requestId, timestamp, data}`：成功 `code=1000` / HTTP 200；失败 `code=1001`、`detail` 取错误 / 首条问题消息、
`data` 仍为结构化载荷（`data.problems[]` 含问题码）。HTTP 状态映射：`XADM-PKG-301` → 404、`XADM-PKG-409` → 409、其余失败 → 400。

| 方法与路径 | 权限码 | 参数 / 行为 | 成功 `data` 要点 |
| --- | --- | --- | --- |
| `GET /api/xadmin/plugins` | `list:SystemCodeGen` | 只读扫描 | `{ok, dir, order, plugins[], problems[]}`；条目含 `id/version/state/enabled/desired_enabled/available/path/error` |
| `GET /api/xadmin/plugins/health` | `health:SystemCodeGen` | 健康快照；有插件问题时仍 HTTP 200（`ok=false`） | `{ok, root, watching, watcher, order, counts{total,available,enabled,errors}, plugins, problems, manager}` |
| `GET /api/xadmin/plugins/<id>` | `retrieve:SystemCodeGen` | 单插件详情；未知插件 404（`XADM-PKG-301`） | `{ok, id, name, version, kind, description, path, state, enabled, desired_enabled, available, error, manifest, plugin, manager_status, registered, service_count, extensions, capabilities, health, watcher, problems}` |
| `POST /api/xadmin/plugins/<id>/enable` | `enable:SystemCodeGen` | 校验存在与依赖 → 持久化启用意图并加载；失败回滚状态文件 | `{ok, action:"enable", id, plugin, error, problems, order, plugins}`；阻塞依赖问题 → 400 |
| `POST /api/xadmin/plugins/<id>/disable` | `disable:SystemCodeGen` | 移除启用意图并停用 / 卸载；未知插件 404 | 同上，`action:"disable"` |
| `POST /api/xadmin/plugins/<id>/reload` | `reload:SystemCodeGen` | 热重载（保留启用状态；未注册先同步注册）；失败由管理器回滚旧版本 | 同上，`action:"reload"`，另含 `state`、`version` |
| `POST /api/xadmin/plugins/<id>/rollback` | `rollback:SystemCodeGen` | 恢复 `.history` 最新历史版本并 `sync()`（保留启用状态）；无历史 / 同步失败 → 409，未知插件 → 404 | 同上，`action:"rollback"`，另含 `state`、`version` |
| `POST /api/xadmin/plugins/install` | `install:SystemCodeGen` | `multipart/form-data`：`file`（必填 `.xadminpkg`）、`enable`、`force`（真值 `1/true/yes/on`）；按可信公钥目录与签名策略验签；已存在且未 `force` → 409 | `{ok, action:"install", package_id, version, path, enabled, plugin, error, problems, order, plugins}` |
| `POST /api/xadmin/plugins/upgrade` | `upgrade:SystemCodeGen` | `multipart/form-data`：`file`（必填）；按可信公钥目录与签名策略验签；覆盖落盘并保留启用状态（版本变化热更新 / 同版本重载） | 同上，`action:"upgrade"` |

**上传与错误码**：上传归档默认上限 **20 MB**（`20 * 1024 * 1024` 字节），可用环境变量 `XADMIN_PLUGIN_UPLOAD_MAX_BYTES`
设正整数（字节）覆盖；落盘使用固定文件名 `archive.xadminpkg`（不信任客户端文件名），按块写入并统计实际字节数。
缺 `file` / 空文件 → 400、超限 → 413，问题码均为 `XADM-PKG-001`（`data.problems=[{code:"XADM-PKG-001", message}]`）；
归档损坏 / 校验和或签名失败 → 400（`XADM-PKG-401/402/403`）；冲突或写盘失败 → 409（`XADM-PKG-409`）；未知插件 → 404（`XADM-PKG-301`）。
**签名校验（HTTP）**：传入 `trusted_keys()`（`<BASE_DIR>/extensions/trusted_keys/*.pub`）与 `package_signature_policy()`
（优先级矩阵见 §一「归档签名策略与可信公钥」；生产语义默认 `signed-only`，测试 / 开发环境 `allow-unsigned`）；
HTTP 不接受本地公钥路径，`--key` 仍仅 CLI 支持。
**审计**：enable / disable / reload / rollback / install / upgrade 结果写入 `OperationLog`（`module="plugin:lifecycle"`），审计失败只告警不阻断。

**runtime 扩展管理端点（`/api/xadmin/extensions-admin`）**：与公开只读索引 / 资产端点分离，走默认 DRF 权限链（权限点挂 `SystemCodeGen` 页面）：

| 方法与路径 | 权限码 | 参数 / 行为 | 成功 `data` 要点 |
| --- | --- | --- | --- |
| `GET /api/xadmin/extensions-admin` | `list:ExtensionAdmin` | 列出已安装扩展 | `{ok, dir, count, extensions[], problems[]}`；条目含 `id/version/path/manifest_path/layout/trust/trusted/signed` |
| `POST /api/xadmin/extensions-admin/install` | `install:ExtensionAdmin` | `multipart/form-data`：`file`（zip 构建产物）、可选 `force`；复用上传上限 / 安全解包 / 验签后原子安装 | `{ok, action:"install", extension_id, version, path, trust, signed, policy, warnings, problems}` |
| `POST /api/xadmin/extensions-admin/remove` | `remove:ExtensionAdmin` | JSON `{id, version?}` | `{ok, action:"remove", extension_id, removed[], problems}`；不存在 404（`XADM-PKG-301`） |

错误码映射同插件端点（`301`→404、`409`→409、`401/402/403`→400、上传缺失 / 超限 `001`→400/413）。
前端入口：代码生成页「扩展管理」抽屉（`ExtensionAdminPanel.vue`，`list|install|remove:ExtensionAdmin` 权限门控，无需新增菜单 / 路由）。

## 三、watcher 浸泡脚本

### 3.1 watcher 运行统计与抖动配置

`RuntimePluginHost` 的 `health()`（载荷 `watching` + `watcher`）与 `status(id)`（载荷 `watcher`）暴露同一份 JSON 友好统计快照
`watch_stats()`：`interval`、`jitter_ratio`、`started_at`、`stopped_at`、`last_poll_at`、`last_change_at`、`polls`、`changes`、
`reloads`、`syncs`、`failures`、`last_error`、`watcher_alive`、`watcher_threads`（存活 watcher 线程数，按线程名
`xadmin-plugin-runtime-watcher` 统计）。`start_watcher(interval=1.0, *, jitter_ratio=None)` 每次新启动清零统计并把
`interval` / `jitter_ratio` / `started_at` 写入快照；`reset_watch_stats()` 仅清零计数与时间戳（watcher 运行中保留
`interval` / `jitter_ratio` 并把 `started_at` 记为当前时刻）；`stop_watcher()` 记录 `stopped_at` 并 `join` 线程。
单次轮询 / 同步 / 重载 / 移除失败计入 `failures` 与 `last_error`，不影响线程存活。

**轮询抖动**：`RuntimeWatcher` 每轮等待 `interval * (1 + uniform(-jitter_ratio, +jitter_ratio))`，避免多进程同刻集中扫描同一运行时根。
`jitter_ratio` 显式参数优先，否则读环境变量 `XADMIN_PLUGIN_RUNTIME_WATCH_JITTER`（默认 `0.1`，即 ±10%；`0` 关闭；非法值回落默认；
范围 `0~1`，越界抛 `ValueError`）。多进程（gunicorn worker / 多个宿主）共享同一 root 与 `.runtime-state.json` 时各自独立 watcher，
变更最终收敛到一致状态；`--workers` 浸泡脚本覆盖该场景（见 §3.2）。

**多进程与角色门控**：仅 `web` 角色进程在启动期执行 `sync()` + 启动 watcher（`process_role()` 见 §四 `XADMIN_PROCESS_ROLE`），
`worker` / `beat` / `cli` / `test` 跳过，避免多容器重复托管；多进程共享根时状态文件读-改-写经 `<root>/.runtime-state.lock`
（POSIX `flock`）串行化并合并，不再是无锁 last-writer-wins（无 `fcntl` 平台降级无锁）。
启用 DB 状态后端时，watcher 在无文件变化时也会比较控制面 `generation` 与宿主 `applied_generation`，不一致即 `sync()` 收敛（多进程共享 DB 期望状态）；控制面写入经行锁串行化，安装 / 升级等写操作经单写者租约锁互斥（见 §一 `xadmin runtime` 下方）。

`xadmin runtime health --json` 的 `watcher` 字段样例：

```json
{
  "ok": true,
  "root": "/data/xadmin-server/plugins_runtime",
  "watching": true,
  "watcher": {
    "interval": 1.0,
    "jitter_ratio": 0.1,
    "started_at": "2026-12-17T09:00:00.000+00:00",
    "stopped_at": null,
    "last_poll_at": "2026-12-17T09:02:15.300+00:00",
    "last_change_at": "2026-12-17T09:01:42.100+00:00",
    "polls": 135,
    "changes": 2,
    "reloads": 2,
    "syncs": 4,
    "failures": 0,
    "last_error": "",
    "watcher_alive": true,
    "watcher_threads": 1
  },
  "order": ["acme_demo"],
  "counts": {"total": 1, "available": 1, "enabled": 1, "errors": 0}
}
```

### 3.2 浸泡脚本与多进程实测

`scripts/plugin_runtime_watch_soak.py`：在临时目录创建最小运行时插件（`soak_plugin`，贡献一个 `core.search.provider`），
启动 `RuntimePluginHost` watcher 并循环执行「原子替换 `plugin.py` 热更新 → 每 5 轮写状态文件停用 / 启用 → 每 7 轮手动 `reload`」，
逐轮校验扩展返回值与插件状态，统计轮次 / 重载 / 状态切换 / 失败样本 / 运行时模块数（初始 / 峰值 / 增长）/ watcher 线程数 / 线程数 / 内存峰值。
脚本在导入 Django 前固定 `XADMIN_PLUGIN_RUNTIME_WATCH=0` 与 `XADMIN_PLUGIN_RUNTIME_DIR=<root>`，**不触碰工作区数据**，
默认自动创建临时根并在结束时清理。多进程模式（`--workers N`）派生 N 个独立 Python 子进程各自运行 `RuntimePluginHost` watcher
共享同一根与状态文件，主进程只负责驱动更新 / 状态切换并在结束时写预期收敛目标、停止信号、汇总各子进程结果。

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--dir <路径>` | 自动临时目录（结束后清理） | 显式运行时根；目录已存在时仅清理本次创建内容 |
| `--duration <秒>` | `30.0` | 浸泡时长（与 `--cycles` 先到先停；可为 `0`，但不能与 `--cycles 0` 同时） |
| `--interval <秒>` | `0.05` | watcher 轮询间隔（必须 > 0） |
| `--cycles <N>` | `0` | 最大轮次；`0` 表示不限、仅受 `--duration` 约束（不能为负） |
| `--workers <N>` | `1` | 独立 watcher 子进程数（`1` 单进程；`>1` 多进程共享根，`1~16`，越界参数错误） |
| `--json` | 关 | 仅向 stdout 输出 JSON（日志写 stderr）；缺省输出单行摘要 |
| `--tracemalloc` | 关 | 附加 tracemalloc 内存峰值统计（有开销），结果增加 `tracemalloc_current_mb` / `tracemalloc_peak_mb` |

结果字段：`ok`、`root`、`duration`、`interval`、`cycles_limit`、`cleanup`、`workers`、`cycles`、`reloads`、`state_toggles`、
`manual_reloads`、`failures`、`failure_samples`、`polls`、`changes`、`syncs`、`last_error`、`watch_stats`、`module_count_initial`、
`module_count`、`module_growth`、`module_peak`、`watcher_alive`、`watcher_threads`、`watcher_threads_peak`、`thread_count`、
`watcher_threads_after_stop`、`thread_count_after_stop`、`memory_peak_mb`、`loop_elapsed`、`elapsed`、`worker_results`。
多进程模式额外汇总：`worker_results[]`（每子进程 `pid` / `converged` / `final_values` / `final_state` / 失败样本 / 模块与线程指标 /
`polls` / `changes` / `reloads` / `syncs` / `elapsed` 等）、`worker_summary`（`min_polls` / `max_polls`、`min_changes` / `max_changes`、
`min_reloads` / `max_reloads`、`min_syncs` / `max_syncs`、`max_peak_mb`、`last_errors`），顶层计数取各子进程求和 / 最差值。
`ok` 判据：`failures == 0`、`cycles > 0`、`watcher_alive=true`、`module_count == 1` 且 `module_growth == 0`、
`watcher_threads_after_stop == 0`、`cleanup=true`；多进程模式下另要求全部子进程收敛到预期版本 / 状态、无失败、无模块 / 线程泄漏；
退出码 `0` 通过 / `1` 失败。

**实测**（本机）：

- 单进程 1 秒轮询：`--duration 120 --interval 1 --json` → `ok=true`、`cycles=85`、`failures=0`、`watch_stats` 正常、清理成功。
- 多进程共享根：`--workers 3 --duration 60 --interval 0.05 --json` → `ok=true`、`workers=3`、`cycles=1032`、`failures=0`、
  3 个子进程全部 `converged=true`、`module_count=1` 且 `module_growth=0`、`watcher_threads_after_stop=0`、无泄漏。
- 单进程快速轮询：`--duration 60 --interval 0.05 --json` → `ok=true`、`cycles=255`、`reloads=255`、`state_toggles=51`、
  `manual_reloads=36`、`failures=0`、`module_count_initial=1`、`module_count=1`、`module_growth=0`、`watcher_alive=true`、
  `watcher_threads_peak=1`、`watcher_threads_after_stop=0`、`memory_peak_mb=166.53`、`elapsed=60.937`、`cleanup=true`。

**局限**：浸泡为分钟级短时，不覆盖跨天驻留（天级未验证）与子进程模式插件；watcher 为 1 秒级轮询（非 inotify），
变更生效有秒级延迟；无数据库环境下 Django 启动日志可能打印连接池告警（脚本不访问数据库，不影响结论）。
`tests/unit/devtools/test_plugin_runtime_soak.py` 另以单测覆盖 30 轮直接 `reload_changed` 的模块 / 记录 / 线程泄漏回归、
异常隔离与多进程 JSON 汇总；`test_plugin_runtime_watch_metrics.py` 覆盖统计 / 抖动 / 重置。

## 四、环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `XADMIN_PLUGIN_RUNTIME_DIR` | `<PROJECT_DIR>/plugins_runtime` | 运行时插件根目录（`--dir` / 显式 `root` 优先） |
| `XADMIN_PLUGIN_RUNTIME_WATCH` | 未设置 / 空串 = 开启 | 启动期 `sync()` + 文件轮询开关（仅 `web` 角色执行）；值为 `1/true/yes/on` 开启，其它任意非空值（常用 `0/false/no/off`）关闭；pytest 与管理命令自动跳过（清单见本节下文） |
| `XADMIN_PLUGIN_RUNTIME_WATCH_JITTER` | `0.1` | watcher 轮询间隔抖动比例（`0~1`，每轮间隔乘以 `1 ± ratio`；`0` 关闭；非法值回落默认；`start_watcher(jitter_ratio=...)` 显式参数优先） |
| `XADMIN_PLUGIN_RUNTIME_STATE_BACKEND` | `auto` | 运行时插件状态后端：`file` / `db` / `auto`（非法值回落 `auto`）；`auto` 探测 Django 连接与控制面状态表，可用选 `db` 否则回落 `file`；显式 `db` 不可用抛 `RuntimeError`；直接构造 `RuntimePluginHost` 默认仍 `file` |
| `XADMIN_PROCESS_ROLE` | 按 argv 识别 | 进程角色：`web` / `worker` / `beat` / `cli` / `test`（合法值优先，非法值忽略）；仅 `web` 启动 watcher，`test` / `cli` 跳过启动期审计接线；argv 识别 `celery` / `beat` / `pytest` / `xadmin` 与跳过清单管理命令 |
| `XADMIN_PACKAGE_SIGNATURE_POLICY` | 按环境判定（生产语义 `signed-only`） | `.xadminpkg` 签名策略：`signed-only` 拒绝未签名归档（`XADM-PKG-403`）/ `allow-unsigned` 放行未签名；优先级：环境变量 → 同名 Django 配置 → pytest / `DEBUG` / `DEBUG_DEV` 为 `allow-unsigned` → 生产语义与独立脚本 `signed-only`；非法值告警忽略；生产安装未签名包需显式 `allow-unsigned` |
| `XADMIN_OFFICIAL_PACKAGES` | 空 | 逗号分隔的官方包 id，追加到宿主默认信任解析器的 `builtin` 集合（与 `PROJECT_DIR` 下官方清单扫描结果合并） |
| `XADMIN_PLUGIN_UPLOAD_MAX_BYTES` | `20971520`（20 MB） | HTTP 上传归档上限（正整数字节；非法 / 空值回退默认值，每次请求实时读取） |
| `XADMIN_CLIENT_DIR` | 同级 `../xadmin-client` | 脚手架前端仓根探测（`--frontend-root` 优先） |
| `DJANGO_SETTINGS_MODULE` | `server.settings` | `xadmin` console script 独立入口的默认设置模块（同名环境变量优先） |

启动期角色与跳过规则：`process_role()` 优先读 `XADMIN_PROCESS_ROLE`，否则按 argv 识别——pytest（`PYTEST_CURRENT_TEST` /
`pytest` 在 `sys.modules` / 程序名 `pytest`/`py.test`/`pytest*`）或 `manage.py test` → `test`；`xadmin` 与下列管理命令 →
`cli`；程序名或参数含 `celery` / `beat` → `worker` / `beat`；其余默认 `web`。仅 `web` 角色执行 `sync()` + watcher；
`DevtoolsConfig.ready()` 在非 `test` / `cli` 角色注册生命周期审计钩子（`OperationLog.module="plugin:lifecycle"`，幂等、异常只告警）。
跳过的管理命令（`sys.argv[1]` 命中）：`migrate`、`makemigrations`、`test`、`shell`、`dbshell`、
`load_init_json`、`collectstatic`、`xadmin`、`check`、`doctor`、`dumpdata`、`loaddata`、`upgrade_check`、`post_upgrade`、
`sync_menu_permissions`、`sync_field_permissions`、`generate_crud`、`seed_demo_all`。

watcher（`RuntimeWatcher`，线程名 `xadmin-plugin-runtime-watcher`）比较运行时根快照（状态文件签名 + 各插件子目录文件签名，
忽略 `__pycache__` / `.git` / `node_modules` / `*.pyc` / `*.pyo` / `.DS_Store` / 符号链接），变化时 `sync()` 后对已注册且变更的插件调用
`reload()`、删除已移除插件；单个插件重载失败隔离记入 `problems` 不退出线程；`stop_watcher()` 以 `Event` 退出并 `join`（默认 2 秒超时）。
轮询间隔支持抖动（§3.1），运行统计经 `health()["watcher"]` / `status(id)["watcher"]` / `watch_stats()` 读取。
