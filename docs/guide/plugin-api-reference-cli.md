# 插件 CLI 与 HTTP 管理端点参考

> 插件运行时框架的**命令行、HTTP 管理端点、环境变量与 watcher 浸泡脚本**参考，签名 / 字段 / 问题码以代码为准。
> 后端 SDK 核心见 [plugin-api-reference.md](plugin-api-reference.md)；前端 SDK 见 [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)；
> 架构与流程见 [plugin-framework.md](../architecture/plugin-framework.md)；上手见 [plugin-quickstart.md](plugin-quickstart.md)；
> 能力边界、专项验证与遗留待办见 [plugin-limitations-and-roadmap.md](plugin-limitations-and-roadmap.md)。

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
  `registered`、`services: {"count": n}`、`extensions`（`point_id` / `contribution_id` / `version` / `priority` / `metadata`）、
  `capabilities`、`health`、`problems`；监听事件额外含 `"event": "initial" | "reload"`。

### `xadmin runtime ...`

通用参数 `--dir <root>`（省略取 `XADMIN_PLUGIN_RUNTIME_DIR`，再回落 `<PROJECT_DIR>/plugins_runtime`）、`--json`。
载荷中 `plugins` 条目为 `{id, version, state, enabled, desired_enabled, available, path, error}`（非法清单条目 `state="invalid"`）。

| 子命令 | 参数 | 行为 / 载荷要点 | 退出码 |
| --- | --- | --- | --- |
| `list` | `[--dir] [--json]` | **只读**（不改状态文件、不加载插件）：`{ok, dir, order, plugins, problems}` | 0/1 |
| `status <id>` | `[--dir] [--json]` | `{ok, id, name, version, kind, description, path, state, enabled, desired_enabled, available, error, manifest, plugin, manager_status, registered, service_count, extensions, capabilities, health, watcher, problems}`；未找到 `XADM-PKG-301` | 0/1 |
| `health` | `[--dir] [--json]` | `{ok, root, watching, watcher, order, counts{total, available, enabled, errors}, plugins, problems, manager}` | 0/1 |
| `enable <id>` | `[--dir] [--json]` | 校验存在与阻塞问题 → 持久化启用意图 → `sync()`；失败回滚状态文件。载荷含 `action="enable"`、`plugin`、`plugins`、`problems` | 0/1 |
| `disable <id>` | `[--dir] [--json]` | 持久化移除启用意图并停用 / 卸载；未找到 `XADM-PKG-301` | 0/1 |
| `reload <id>` | `[--dir] [--json]` | 热重载（未注册先 `sync()`；保留启用状态）；失败由管理器回滚旧版本 | 0/1 |
| `install <archive.xadminpkg>` | `[--dir] [--enable] [--force] [--key <pubkey>] [--json]` | 校验归档（401/402/403）→ 安全解包 → 清单兼容校验 → 原子替换 `<root>/<package_id>/`；已存在且未 `--force` → `409`；`--enable` 失败回滚状态文件；载荷含 `action="install"`、`package_id`、`version`、`path`、`enabled` | 0/1 |
| `upgrade <archive.xadminpkg>` | `[--dir] [--key <pubkey>] [--json]` | 覆盖安装并保留启用状态；版本变化由 `sync()` 触发管理器热更新，同版本重装触发热重载；`action="upgrade"` | 0/1 |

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
（`package build` 支持 `--output`、`--force`、`--sign-key`；`package verify` 支持 `--key`；`package install` 支持 `--dry-run`、`--no-install`、`--skip-migrate`、`--skip-seeds`、`--no-enable`）。

### `xadmin package settings [<id>] [--json]`

只读展示包配置 Schema 与配置键命名映射诊断（不访问数据库、不改任何配置）。省略 `<id>` 列出全部声明
`backend.settingsSchema` 的包摘要；指定 `<id>` 输出该包条目表（`KEY` / 类型 / 默认值 / 密钥 / 需重启 / 模块 / 存储键）
与 `diagnostics`（`mappings` 点分新键 → `configKey` 存量别名、`new_keys`、`legacy_without_alias`、`conflicts`）。
`--json` 载荷：`{ok, package_id, package, settings_schema, diagnostics, problems}`（省略 `<id>` 时为
`{ok, count, packages, diagnostics, problems}`）；未知包 `XADM-PKG-301`、Schema/映射冲突退出码 `1`。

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
| `POST /api/xadmin/plugins/install` | `install:SystemCodeGen` | `multipart/form-data`：`file`（必填 `.xadminpkg`）、`enable`、`force`（真值 `1/true/yes/on`）；已存在且未 `force` → 409 | `{ok, action:"install", package_id, version, path, enabled, plugin, error, problems, order, plugins}` |
| `POST /api/xadmin/plugins/upgrade` | `upgrade:SystemCodeGen` | `multipart/form-data`：`file`（必填）；覆盖落盘并保留启用状态（版本变化热更新 / 同版本重载） | 同上，`action:"upgrade"` |

**上传与错误码**：上传归档默认上限 **20 MB**（`20 * 1024 * 1024` 字节），可用环境变量 `XADMIN_PLUGIN_UPLOAD_MAX_BYTES`
设正整数（字节）覆盖；落盘使用固定文件名 `archive.xadminpkg`（不信任客户端文件名），按块写入并统计实际字节数。
缺 `file` / 空文件 → 400、超限 → 413，问题码均为 `XADM-PKG-001`（`data.problems=[{code:"XADM-PKG-001", message}]`）；
归档损坏 / 校验和或签名失败 → 400（`XADM-PKG-401/402/403`）；冲突或写盘失败 → 409（`XADM-PKG-409`）；未知插件 → 404（`XADM-PKG-301`）。
签名归档的 `--key` 公钥校验仅 CLI 支持（HTTP 不接受本地公钥路径）。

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
| `XADMIN_PLUGIN_RUNTIME_WATCH` | 未设置 / 空串 = 开启 | 启动期 `sync()` + 文件轮询开关；值为 `1/true/yes/on` 开启，其它任意非空值（常用 `0/false/no/off`）关闭；pytest 与管理命令自动跳过（清单见本节下文） |
| `XADMIN_PLUGIN_RUNTIME_WATCH_JITTER` | `0.1` | watcher 轮询间隔抖动比例（`0~1`，每轮间隔乘以 `1 ± ratio`；`0` 关闭；非法值回落默认；`start_watcher(jitter_ratio=...)` 显式参数优先） |
| `XADMIN_PLUGIN_UPLOAD_MAX_BYTES` | `20971520`（20 MB） | HTTP 上传归档上限（正整数字节；非法 / 空值回退默认值，每次请求实时读取） |
| `XADMIN_CLIENT_DIR` | 同级 `../xadmin-client` | 脚手架前端仓根探测（`--frontend-root` 优先） |
| `DJANGO_SETTINGS_MODULE` | `server.settings` | `xadmin` console script 独立入口的默认设置模块（同名环境变量优先） |

启动期跳过 watcher 的 pytest 判定：环境变量 `PYTEST_CURRENT_TEST` 存在或 `pytest` 已在 `sys.modules`，或 `sys.argv[0]` 为
`pytest` / `py.test` / `pytest*`。跳过的管理命令（`sys.argv[1]` 命中）：`migrate`、`makemigrations`、`test`、`shell`、`dbshell`、
`load_init_json`、`collectstatic`、`xadmin`、`check`、`doctor`、`dumpdata`、`loaddata`、`upgrade_check`、`post_upgrade`、
`sync_menu_permissions`、`sync_field_permissions`、`generate_crud`、`seed_demo_all`。

watcher（`RuntimeWatcher`，线程名 `xadmin-plugin-runtime-watcher`）比较运行时根快照（状态文件签名 + 各插件子目录文件签名，
忽略 `__pycache__` / `.git` / `node_modules` / `*.pyc` / `*.pyo` / `.DS_Store` / 符号链接），变化时 `sync()` 后对已注册且变更的插件调用
`reload()`、删除已移除插件；单个插件重载失败隔离记入 `problems` 不退出线程；`stop_watcher()` 以 `Event` 退出并 `join`（默认 2 秒超时）。
轮询间隔支持抖动（§3.1），运行统计经 `health()["watcher"]` / `status(id)["watcher"]` / `watch_stats()` 读取。
