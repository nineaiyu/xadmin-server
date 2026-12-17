# 插件三步接入指南（第三方开发者 · 零宿主改码）

> 面向**不改宿主源码**的第三方开发者：用 3 步把插件跑起来——**脚手架 → 本地调试 → 安装 / 托管启用**。
> 本文是「最短闭环」；完整 CRUD / 审批 / AI 模板与发布流程见 [plugin-15min.md](plugin-15min.md)，
> 机制与边界见 [plugin-development.md](plugin-development.md)，
> 架构设计见 [plugin-framework.md](../architecture/plugin-framework.md)，
> 全量 API 见 [plugin-api-reference.md](plugin-api-reference.md) 与 [plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md)，
> CLI / HTTP 管理端点与环境变量见 [plugin-api-reference-cli.md](plugin-api-reference-cli.md)，前端 SDK 见
> [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)。

## 零、前置条件（约 1 分钟）

| 项 | 要求 | 自检 |
| --- | --- | --- |
| 宿主版本 | 5.1.1（事实源 `server/const.py` 的 `VERSION`）；清单 `host` 默认 `>=5.1,<6` | `uv run python manage.py xadmin package validate <插件目录> --json` |
| Python / uv | Python 3.14 + `uv` | `uv --version` |
| Node / pnpm（仅前端产物） | Node ≥ 26、pnpm ≥ 11 | `node -v && pnpm -v` |
| 前端仓 | 与后端同工作区（同级 `xadmin-client`），否则 `--frontend-root` 或 `XADMIN_CLIENT_DIR` | `ls ../xadmin-client/package.json` |

以下命令默认在 `xadmin-server/` 目录执行；用 `uv run python manage.py xadmin ...` 或已安装的 `xadmin ...`
console script（由独立分发包 `xadmin-cli` 唯一声明，实现与 `manage.py xadmin` 同源）。`xadmin package create` 把 `my-notes` / `my_notes` 归一为：
包 id `my_notes`、组件名 `MyNotes`、前端目录 `my-notes`，缺省输出到 `plugins/my-notes`。

## 一、三步主路径

### 第 1 步：生成骨架

```bash
# 完整插件（后端 CRUD 示例 + 运行时入口 plugin.py + 前端扩展页 + 种子/测试）
uv run python manage.py xadmin package create my-notes --template fullstack --with-demo-model

# 先看将生成哪些文件（不落盘）
uv run python manage.py xadmin package create my-notes --template fullstack --with-demo-model --dry-run
```

产物（`fullstack` + `--with-demo-model` + 找到前端仓根）：

```text
plugins/my-notes/                     # 分发包根（pyproject.toml 在此）
├── pyproject.toml                    # [project.entry-points."xadmin.packages"] my_notes = "my_notes:package_manifest"
├── README.md
└── my_notes/                         # 包目录（xadmin.json 与 apps.py / plugin.py 同级）
    ├── xadmin.json                   # v2 清单：id / version / host / sdk / permissions / sandbox / modules / backend / frontend / seeds
    ├── plugin.py                     # 运行时入口：register(ctx) / on_load / on_enable / on_disable / on_unload
    ├── apps.py  config.py  modules.py
    ├── models.py  serializers.py  views.py  urls.py
    ├── migrations/0001_initial.py
    ├── seeds/{manifest,menu,menumeta}.json
    └── tests/test_plugin_smoke.py
../xadmin-client/src/extensions/my-notes/   # 前端扩展页：index.vue / utils/{api.ts,hook.tsx} / locales/{zh-CN,en}.yaml
```

**分支模板**（只需其它形态时替换 `--template`，差异见 §二）：

```bash
uv run python manage.py xadmin package create my-notes --template backend   # 仅后端 + plugin.py（强制无前端）
uv run python manage.py xadmin package create my-notes --template adapter   # 能力适配器（无路由 / 模型）
uv run python manage.py xadmin package create my-notes --template widget    # 前端 defineExtension 扩展（需前端仓根）
```

> 四套模板的完整生成产物样例见 [`examples/plugin-templates/`](../../examples/plugin-templates/README.md)（可直接对照或复制）。

### 第 2 步：本地验证（不装库、不重启）

```bash
# 清单校验（可选，dev 也会先校验）
uv run python manage.py xadmin package validate plugins/my-notes --json

# 校验 → 独立运行时管理器加载并启用 → 输出状态 / 扩展点贡献 / 服务 / 能力 / health，然后退出清理
uv run python manage.py xadmin dev plugins/my-notes --once --json

# 持续监听：修改插件文件后自动热重载（默认 0.5 秒轮询；--json 按行输出 JSONL 事件）
uv run python manage.py xadmin dev plugins/my-notes --json
uv run python manage.py xadmin dev plugins/my-notes --interval 1
```

`xadmin dev` 使用**独立的** `PluginRuntimeManager`，不写 `.runtime-state.json`、不访问数据库、不修改宿主配置；
退出时移除插件并清理模块缓存与线程。`--once` 成功退出码 `0` / 失败 `1`；监听模式 `Ctrl-C` 优雅退出（`0`）。

一次成功的 `--once --json` 关键字段：

```json
{
  "ok": true,
  "package_id": "my_notes",
  "state": "enabled",
  "enabled": true,
  "registered": {"services": 1, "extensions": 1, "events": 0, "capabilities": 0, "extension_points": 0, "lifecycle_hooks": 0},
  "services": {"count": 1},
  "extensions": [{"point_id": "core.search.provider", "contribution_id": "my_notes.search", "priority": 0}],
  "capabilities": [],
  "health": {"counts": {"total": 1, "by_state": {"enabled": 1, "...": 0}}},
  "problems": []
}
```

### 第 3 步：安装或托管启用 + 验收

插件有两条落位路线，按需要选一条（可同时使用）：

**路线 A：装进 Django 应用（完整插件 / CRUD / 菜单 / 权限点 / 迁移）**

```bash
# ① 预演（只打印计划：不写 config / 不装包 / 不迁移 / 不写库）
uv run python manage.py xadmin package install plugins/my-notes --dry-run

# ② 正式执行：校验 → 可编辑安装 → 写 XADMIN_APPS → migrate → load_init_json + 权限缺口扫描 → doctor
uv run python manage.py xadmin package install plugins/my-notes

# ③ 让装配期配置生效（路由 / 模块声明 / 种子 / 周期任务在启动期读取）
docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy
```

**路线 B：运行时托管（`plugin.py` 生命周期 / 扩展点 / 服务 / 热更新，免迁移与种子）**

运行时根目录约定：`<root>/<package_id>/xadmin.json` **直接位于插件子目录下**（与 `package create`
的分发包根不同，需拷贝内层包目录或使用离线包安装）。根目录缺省为 `XADMIN_PLUGIN_RUNTIME_DIR`，
再回落 `<PROJECT_DIR>/plugins_runtime`。

```bash
# 方式 1：目录托管
mkdir -p plugins_runtime
cp -R plugins/my-notes/my_notes plugins_runtime/my_notes
uv run python manage.py xadmin runtime list --json
uv run python manage.py xadmin runtime enable my_notes --json
uv run python manage.py xadmin runtime status my_notes --json
uv run python manage.py xadmin runtime health --json

# 方式 2：离线包（.xadminpkg）
uv run python manage.py xadmin package build plugins/my-notes --output /tmp/my_notes-0.1.0.xadminpkg
uv run python manage.py xadmin runtime install /tmp/my_notes-0.1.0.xadminpkg --enable --json
```

说明：`xadmin runtime <动作>` 在**当前 CLI 进程**内完成发现 / 校验 / 加载或热更新，并把启用意图持久化到
`<root>/.runtime-state.json`。**长驻服务进程默认启用**启动期 `sync()` + 文件轮询（`XADMIN_PLUGIN_RUNTIME_WATCH`
缺省开启，显式设 `0/false/no/off` 可关闭；pytest / `migrate` / `test` / `xadmin` / `load_init_json` 等命令自动跳过），
因此服务运行中执行 `xadmin runtime enable/disable/reload/install/upgrade` 或修改 `plugins_runtime` 文件后自动热生效；也可由宿主显式调用 `get_runtime_host().sync()`。

**验收命令清单**：

```bash
uv run python manage.py xadmin package validate plugins/my-notes --json   # 清单 0 问题
uv run python manage.py xadmin dev plugins/my-notes --once --json         # 状态 enabled、problems 为空
uv run python manage.py xadmin runtime list --json                        # 插件出现、顺序正确
uv run python manage.py xadmin runtime status my_notes --json             # state / extensions / service_count
uv run python manage.py xadmin runtime health --json                      # ok=true、无 errors
uv run python manage.py xadmin package list --json                        # 路线 A：registered=true
uv run python manage.py doctor --plugin my_notes                          # 路线 A：插件自检
uv run python manage.py sync_menu_permissions --dry-run                   # 路线 A：期望「缺口 0 条」
uv run pytest plugins/my-notes/tests -q                                   # 骨架自带冒烟
```

## 二、模板选择矩阵

| 模板 | 产出 | 清单默认声明 | 需要前端仓根 | 推荐场景 |
| --- | --- | --- | --- | --- |
| `fullstack` | 后端 v2 骨架 + `plugin.py` + 种子 + 冒烟测试；找到前端仓根时生成 `src/extensions/<dir>/`；`--with-demo-model` 追加示例模型 / CRUD / 迁移 / 权限点 | `permissions=["service.register","extension.register","event.subscribe"]`；`sandbox` 默认声明；`modules` 1 个、`seeds=("seeds",)` | 可选（缺失时只生成后端并告警） | 完整插件（后端 CRUD + 前端页 + 运行时入口） |
| `backend` | 同 `fullstack` 后端 + `plugin.py` | 同上（`frontend.extensions=""`） | 强制不生成（忽略前端根） | 纯后端 API / 运行时扩展 |
| `adapter` | `pyproject.toml` / `README.md` / `xadmin.json` / `apps.py` / `adapter.py` / 冒烟测试（`adapter.py` 提供 `adapter_handle()` 与 `register_adapter()`，`apps.py::ready()` 装配登记能力） | `backend.apps=(id,)`、无 `modules` / `seeds`；`permissions=["capability.register","extension.register"]`；`sandbox` 默认声明 | 不需要 | 轻量能力适配（无路由 / 模型） |
| `widget` | 后端最小清单包（无 apps）+ `src/extensions/<dir>/`：`index.ts`（`defineExtension` + `registerExtension` 贡献 `shellSlots: navbar-actions`）、`Widget.vue`、`style.css`、`locales`、`README.md` | `frontend.extensions=<dir>`、`sdk.frontend="^1"`、`permissions=["extension.register"]`、`sandbox` 默认声明 | **必须**（`--no-frontend` 或缺前端根直接报 `XADM-PKG-001`） | 只加前端扩展贡献（顶栏动作等） |
| 省略 `--template` | 既有 v2 骨架（无 `plugin.py`） | 无 `permissions`；`sandbox` 省略（默认） | 可选 | 兼容既有 15 分钟主路径 |

通用参数：`--with-demo-model`、`--no-frontend`、`--path <输出根>`、`--frontend-root <根>`、`--host <版本区间>`、
`--force`（覆盖非空目标目录中的同名文件）、`--dry-run`、`--json`。

## 三、最小权限与沙箱声明

`xadmin.json` 的 `permissions` 声明插件**最小权限**；第三方包（`kind="third-party"`）只获得清单声明 +
宿主 `trusted_permissions`，未声明的受控调用会抛 `XADM-PKG-410`。官方包（`kind="official"`）隐式拥有 `*`。

```json
{
  "schemaVersion": 2,
  "id": "my_notes",
  "version": "0.1.0",
  "kind": "third-party",
  "permissions": [
    "service.register",
    "extension.register",
    "event.subscribe"
  ],
  "sandbox": {
    "mode": "inprocess",
    "timeoutMs": 5000,
    "maxConcurrency": 4,
    "circuitBreakerThreshold": 5,
    "resetMs": 30000
  }
}
```

| 权限名 | 对应受控 API（`PluginContext`） | 何时需要 |
| --- | --- | --- |
| `service.register` | `provide_service` | 注册插件本地服务 |
| `extension.register` | `register_extension` / `define_extension_point` / `register_lifecycle_hook` | 贡献或定义扩展点、注册生命周期钩子 |
| `event.subscribe` | `on_event` | 订阅领域事件（如 `core.plugin.lifecycle`） |
| `event.publish` | `emit_event` | 广播领域事件 |
| `capability.register` | `provide_capability` | 登记单提供方能力（adapter 模板默认声明） |
| `sandbox.spawn` | `execute_remote` | 在子进程沙箱执行外部目标 |
| `settings.read` / `settings.write` | 读取 / 写入宿主设置（按能力约定校验） | 使用宿主配置键时 |
| `data.read` / `data.write` | 读写数据能力 | 访问宿主数据面时 |
| `network.outbound` | 发起外部网络请求 | 调用外部 API 时 |
| `filesystem.read` / `filesystem.write` | 读写文件 | 访问文件面时 |
| `lifecycle.manage` | 生命周期管理能力 | 显式参与生命周期操作 |

也支持通配：`*`（全部权限）或 `prefix.*`（如 `event.*`）。权限名必须小写点分至少两段，重复声明是错误
（`XADM-PKG-103`）。

**沙箱字段**：`mode`（`inprocess` 默认 / `subprocess`）、`timeoutMs`（默认 `5000`）、`maxConcurrency`（默认 `4`）、
`circuitBreakerThreshold`（默认 `5`）、`resetMs`（默认 `30000`）、`memoryMb`（默认 `0` = 不设）、
`cpuSeconds`（默认 `0` = 不设）。前三项正整数，后两项非负整数；未知字段 / 类型错误报 `XADM-PKG-102`。

- `inprocess`：由独立线程池执行，超时后立即返回但**不能强杀线程**；适合绝大多数可信插件。
- `subprocess`：真子进程 + JSON 协议，超时直接 `kill` 并回收，可选 POSIX 资源限制；此时运行时管理器不在
  进程内导入 `plugin.py`，需通过 `PluginContext.execute_remote` 或 `SubprocessSandbox` 显式调用目标函数。
- 熔断 / 超时 / 并发满 / 异常都返回 `SandboxResult` 而不是向宿主抛异常；提供 `fallback` 时降级为
  `ok=true, degraded=true, value=fallback`。

最小 `plugin.py` 示例（可用 `--template backend` 直接生成同构骨架）：

```python
from typing import Any

VALUE = "v1"


def greet(name: str = "world") -> str:
    return f"{VALUE}: {name}"


def search(query: str, context: Any = None) -> list[dict[str, Any]]:
    return [{"title": "My Notes", "value": f"{VALUE}:{query}"}]


def register(ctx: Any) -> None:
    """启用时装配（权限作用域内执行；卸载/禁用时自动逆序撤销）。"""
    ctx.provide_service("my_notes.greeter", lambda: greet, lifetime="singleton", replace=True)
    ctx.register_extension("core.search.provider", "my_notes.search", search, priority=0, replace=True)


def on_load(ctx: Any) -> None: ...
def on_enable(ctx: Any) -> None: ...
def on_disable(ctx: Any) -> None: ...
def on_unload(ctx: Any) -> None: ...
```

## 四、热加载 / 热更新 / 热卸载

| 场景 | 操作 | 生效方式 |
| --- | --- | --- |
| 本地开发 | `xadmin dev <插件目录>`（缺省监听）或 `--interval <秒>` | 文件变化（忽略 `__pycache__` / `.git` / `node_modules` / `*.pyc`）触发管理器 `reload()`，输出 `reload` 事件 |
| 托管重载 | `xadmin runtime reload <id> --json` | 重新读取磁盘清单与 `plugin.py`；失败回滚旧版本；保留启用状态 |
| 托管启停 | `xadmin runtime enable <id>` / `disable <id>` | 写状态文件并同步；失败回滚状态文件 |
| 托管自动监听 | 默认开启（`XADMIN_PLUGIN_RUNTIME_WATCH=0` 可关闭） | 启动时 `sync()` + 后台轮询（默认 1 秒）；文件变化重载、状态文件变化对账 |
| 离线包升级 | 改代码 / 提升 `version` → `package build --output ... --force` → `xadmin runtime upgrade <包> --json` | 覆盖落盘并保留启用状态；版本变化触发热更新、同版本重装触发热重载 |
| 热卸载 | `xadmin runtime disable <id>`；或删除插件目录后 `sync` | 清理注册（扩展点 / 事件 / 能力 / 服务）并卸载模块；无残留 |
| 前端 runtime 扩展 | `await reloadRuntimeExtension(id, options?)` / `unloadRuntimeExtension(id)` | 新版本完整成功后才替换旧版本；失败保留旧版本；同 id 串行执行 |

## 五、打包上传与版本升级

```bash
# 构建确定性 .xadminpkg（可选 Ed25519 签名：--sign-key <私钥文件>）
uv run python manage.py xadmin package build plugins/my-notes \
  --output /tmp/my_notes-0.1.0.xadminpkg --force

# 校验归档完整性与签名（--key <Ed25519 公钥文件>）
uv run python manage.py xadmin package verify /tmp/my_notes-0.1.0.xadminpkg --key /path/to/pubkey

# 安装（目标已存在需 --force）并启用 / 升级（保留启用状态）
uv run python manage.py xadmin runtime install /tmp/my_notes-0.1.0.xadminpkg --enable --json
uv run python manage.py xadmin runtime upgrade /tmp/my_notes-0.2.0.xadminpkg --json
```

版本升级纪律：

1. **版本号对齐**：`xadmin.json` 的 `version` ↔ `pyproject.toml` 的 `version`（`package install --dry-run` 回显）；
   不兼容旧宿主时改 `host` 区间，不兼容旧 SDK 时改 `sdk.backend` 区间。
2. **不改 package id**：`runtime upgrade` / 管理器 `update` 均拒绝更改 package id。
3. **迁移**（路线 A 有模型时）：`makemigrations <id>` 生成新迁移，不修改已发布迁移；依赖写到宿主已发布迁移。
4. **回滚**：热更新 / 归档安装失败不触碰旧版本或旧目录（原子替换 + 旧目录备份）；`runtime disable` 保留数据与目录。

## 六、失败排查与错误码

先跑 `xadmin dev <插件目录> --once`（验证清单与生命周期）或 `xadmin runtime health --json`（验证托管状态）。

| 现象 / 退出码 | 可能原因 | 处理 |
| --- | --- | --- |
| `dev` 退出码 1，`state="invalid"`，`problems` 含 `XADM-PKG-101/102/103` | 清单缺失 / 坏 JSON / 字段或权限 / sandbox 声明非法 | 按问题码修正 `xadmin.json` 后重跑 `xadmin package validate <目录> --json` |
| `state="failed"`，错误含 `XADM-PKG-409` 或 `PluginLoadError` | `plugin.py` 导入失败、回调抛错 / 超时 / 熔断，或回调缺权限抛 `XADM-PKG-410` | 查看 stderr / `problems`；补 `permissions` 声明；检查回调逻辑与沙箱超时 |
| `runtime enable` 报 `XADM-PKG-301` | 插件 id 不在运行时根目录（或目录下无直接 `xadmin.json` / 清单非法） | 确认 `<root>/<package_id>/xadmin.json` 与 `xadmin runtime list --json` |
| `runtime` 报 `XADM-PKG-203/206/207` | `requires` 依赖缺失 / host 或 SDK 区间不匹配 / 依赖成环 | 补齐依赖插件、修正 `host` / `sdk.backend`、打破环 |
| `runtime install` 报 `XADM-PKG-409` | 目标已存在且未 `--force`，或状态文件 / 替换失败 | 升级用 `runtime upgrade`；重装加 `--force` |
| `runtime install/upgrade` 报 `XADM-PKG-401/402/403` | 归档损坏 / 校验和或 sbom 不一致 / 签名或密钥失败 | 重建归档；核对 `--key` 公钥与签名私钥 |
| `xadmin dev` 后插件未在长驻服务生效 | 服务进程显式关闭了 watcher（`XADMIN_PLUGIN_RUNTIME_WATCH=0`），或服务与 CLI 指向不同 `XADMIN_PLUGIN_RUNTIME_DIR` | 取消禁用并确认根目录一致，或由宿主调用 `get_runtime_host().sync()` |
| 修改 `plugins_runtime` 文件后服务未重载 | 显式关闭 `XADMIN_PLUGIN_RUNTIME_WATCH=0`，或改动在忽略目录（`__pycache__` 等） | 开启 watcher 或手动 `runtime reload <id>` |
| 路线 A：菜单不出现 / 接口 404 | 未重启进程或 `XADMIN_APPS` 未写入 | `xadmin package list --json` 看 `registered`；重启服务进程 |
| 路线 A：非超管 403 | 权限点未入库 | `sync_menu_permissions --update-seed` → `load_init_json` → `--dry-run` 缺口 0 |
| `widget` 模板报 `XADM-PKG-001` | 缺前端仓根或与 `--no-frontend` 同用 | 传 `--frontend-root` 或放到同级 `xadmin-client`；去掉 `--no-frontend` |

**问题码速查**：`001` 参数/写盘/未知子命令；`101` 清单缺失或坏 JSON；`102` 类型/必填/未知字段；
`103` 身份/版本区间/权限名/sandbox 枚举非法；`201`/`202` 包 id 或模块/app 重复；`203`/`204`/`205` 依赖问题；
`206`/`207` 兼容区间不满足 / 依赖成环；`301` 目标不存在；`401`/`402`/`403` 归档 / 校验和 / 签名失败；
`409` 操作失败 / 目标冲突；`410` 插件越权（缺权限）。

## 七、与既有文档的分工

| 文档 | 定位 | 什么时候看 |
| --- | --- | --- |
| **本文** `plugin-quickstart.md` | 三步接入指南：模板创建 → 本地调试 → 安装/托管启用、权限沙箱、热更新与排障 | 第一次接入 / 新插件起手 |
| [plugin-15min.md](plugin-15min.md) | **15 分钟全流程**：装包落库、`generate_crud --plugin`、前端页、审批终态回写、AI 受限动作、仓外插件安装与回滚 | 需要完整 CRUD / 业务模板 / 上架 |
| [plugin-development.md](plugin-development.md) | **机制与边界**：契约注入、应用级扩展点、模块声明与六层裁剪、发行预设、种子决策树 | 要理解「为什么这么设计」 |
| [plugin-limitations-and-roadmap.md](plugin-limitations-and-roadmap.md) | **已知限制、验证边界与遗留待办**：能力边界、专项实机验证结论、待决策项与复跑命令 | 评估限制 / 查未验证面与待办 |
| [plugin-framework.md](../architecture/plugin-framework.md) | **架构设计**：内核五层、关键流程、安全边界、兼容策略 | 二次开发框架 / 排障定位层 |
| [plugin-api-reference.md](plugin-api-reference.md) / [plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md) / [plugin-api-reference-cli.md](plugin-api-reference-cli.md) / [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md) | **API 与命令参考**（四篇）：后端 SDK 签名、沙箱 / 权限 / 清单 / 问题码；生命周期、隔离导入、持久 worker 与全文件快照；CLI（含独立 `xadmin-cli`）、HTTP 管理端点、环境变量 / watcher 指标与浸泡脚本；前端 `@xadmin/sdk`、取消语义、词条与动态扩展点 | 查参数 / 查签名 / 查错误码 |
| [recipes.md](recipes.md) / [secondary-dev-quickref.md](secondary-dev-quickref.md) | 逐条任务处方 / 场景到权威入口索引 | 做具体改造时 |
