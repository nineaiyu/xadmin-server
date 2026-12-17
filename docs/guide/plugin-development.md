# 二开插件实战：契约注入 / 模块声明 / 发行预设

> 面向**不改宿主源码**的二次开发：把能力做成分发包装进来即用，随包携带路由、WS 通道、
> 周期任务、自有表与模块声明。可运行样本：
> [`examples/plugins/xadmin-demo-plugin`](../../examples/plugins/xadmin-demo-plugin/README.md)（本仓库内，含守卫测试）。
>
> 与相关文档的分工：
> [15 分钟插件](plugin-15min.md) 是**照着敲的主路径**（`xadmin package create` →
> `xadmin package install` → `generate_crud --plugin` → 前端页 → 自检发布，含错误目录表），先走通再回来看本文；
> [二开速查](secondary-dev-quickref.md) 是场景 → 权威入口的索引页；
> [模块化与功能裁剪](../architecture/模块化与功能裁剪.md) 讲内核侧机制；
> 本文只讲「插件作者要做什么、边界在哪、怎么验证」。

## 一、三条接入通道（先看全貌）

| 通道 | 载体 | 装配时机 | 典型用途 |
| --- | --- | --- | --- |
| 契约注入 · entry point | `pyproject.toml` 的 `[project.entry-points."xadmin.contracts"]` | `common.ready()`（全部 app ready 之后、URLConf 之前） | 装包即生效的通用覆盖；宿主零接线 |
| 契约注入 · `AppConfig.ready()` | 插件 `apps.py` | 该 app ready 时（早于 `common.ready()`） | 需要在注入前读宿主配置 / 精确控制时序 |
| 应用级扩展点 | `config.py` / `routing.py` / `tasks.py` / `modules.py` / `migrations/` | 随 app 装配链 | 路由、WS 通道、周期任务、模块声明、自有表 |

两条注入路径**按契约二选一**：同一契约双路径注入会被 `register_contract` 以
`ValueError: contract ... already has an injected provider` 在启动期拒绝（防二开包互踩）。

## 二、快速开始（以示例插件为模板）

推荐用 `xadmin package create` 生成 v2 骨架、`xadmin package install` 一步落库（见
[plugin-15min.md](plugin-15min.md)）；复制示例插件时同样适用：

```bash
# 1. 复制骨架（或按本文章节自建）
cp -r examples/plugins/xadmin-demo-plugin /path/to/my-plugin

# 2. 一步安装：可编辑安装 + 写 XADMIN_APPS + 迁移 + 种子 + doctor 自检（幂等）
python manage.py xadmin package install /path/to/my-plugin
# 预演：加 --dry-run 只打印计划；手工分步：uv pip install -e <插件根> →
# config.yml 的 XADMIN_APPS 追加 <app> → migrate <app> → load_init_json

# 3. 重启进程（路由 / 模块声明 / WS 通道在装配期解析后生效）
docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy

# 4. 新增 action 后回写权限点种子并复灌（未入库的权限点 = 非超管恒 403）
python manage.py sync_menu_permissions --update-seed
python manage.py load_init_json
```

包清单发现同时覆盖已安装 app 的 `xadmin.json` 与 `[project.entry-points."xadmin.packages"]`
清单提供方（按真实路径去重；坏入口点告警跳过）。`python manage.py xadmin package list`
可列出可发现包及其注册状态（加 `--json` 输出机器可读结果）。

### 标准模板与 3 步上手路径（`xadmin package create --template`）

脚手架按 `--template` 生成不同形态（取值 `fullstack` / `backend` / `adapter` / `widget`；省略时为既有 v2 默认骨架，不含 `plugin.py` 与 `permissions` / `sandbox` 声明）：

| 模板 | 产物要点 | 适用场景 |
| --- | --- | --- |
| `fullstack` | 后端 v2 骨架（`apps.py` / `config.py` / `modules.py` / 迁移 / `seeds/` / 冒烟测试）+ `plugin.py`；找到前端仓根时生成 `src/extensions/<dir>/`；`--with-demo-model` 追加示例模型 CRUD 与权限点 | 后端 CRUD + 前端页完整插件 |
| `backend` | 同 `fullstack` 后端 + `plugin.py`，强制不生成前端 | 纯后端 API / 运行时扩展 |
| `adapter` | 分发包骨架 + `adapter.py`（`register_adapter()` + `register_capability` 示例，无路由 / 模型 / 种子） | 能力适配器 / SPI 贡献 |
| `widget` | 最小后端清单包（无 Django app）+ 前端 `defineExtension` 扩展（`shellSlots: navbar-actions`、`Widget.vue`、`style.css`、`locales`） | 只加前端扩展；**必须提供前端仓根**（缺根或与 `--no-frontend` 同用报 `XADM-PKG-001`） |

四套模板的完整生成产物样例随仓维护在 [`examples/plugin-templates/`](../../examples/plugin-templates/README.md)（`fullstack/`、`backend/`、`adapter/`、`widget/`，含前端源码镜像），可直接对照或复制改名；模板默认声明最小权限（`fullstack`/`backend`：`service.register`、`extension.register`、`event.subscribe`；`adapter`：`capability.register`、`extension.register`；`widget`：`extension.register`）与默认 `sandbox`（`{"mode":"inprocess","timeoutMs":5000,"maxConcurrency":4}`），与 `xadmin package create` 产物同源。

**3 步上手路径**（完整命令、JSON 字段、模板矩阵与验收清单见 [plugin-quickstart.md](plugin-quickstart.md)）：

1. 生成：`xadmin package create my-notes --template fullstack --with-demo-model`（先加 `--dry-run` 只看产物清单）；
2. 本地验证：`xadmin package validate <插件目录>` → `xadmin dev <插件目录>`（独立运行时管理器完成校验 / 加载 / 启用并输出状态、扩展贡献、服务与 health；监听模式参数见 [CLI 与 HTTP 管理端点参考](plugin-api-reference-cli.md)）；
3. 落位：`xadmin package install <插件目录>`（Django app：写 `XADMIN_APPS`、可编辑安装、迁移、种子、doctor）或 `xadmin runtime install <包.xadminpkg> --enable` / 目录托管后 `xadmin runtime enable <id>`（运行时托管，免迁移与种子）。改后端后按 §六 重启进程。

### 统一 CLI 独立入口（`xadmin`）

`uv sync` 后 `xadmin` 是可执行 console script：由独立工作区成员 `packages/xadmin-cli`（分发名 `xadmin-cli`，
薄入口 `xadmin_cli.entrypoint:main`）**唯一声明**并依赖 `xadmin-devtools`（CLI 实现
`packages/xadmin-devtools/devtools/services/xadmin_cli/entrypoint.py`）；`xadmin-devtools` 不再声明同名 script。
可离线构建：在 `packages/xadmin-cli` 下执行 `uv build`（wheel 只含 `xadmin_cli` 入口包与 `entry_points.txt`）。
与 `python manage.py xadmin ...` **共用同一命令实现与参数解析**：

- 子命令一致：`xadmin package ...` / `xadmin module ...` / `xadmin distro ...` / `xadmin runtime ...` / `xadmin dev ...`；
- 默认 `DJANGO_SETTINGS_MODULE=server.settings`（可用同名环境变量覆盖），设置不可加载时 fail-fast；
- `--json` 时 stdout 只输出单个合法 JSON，诊断与错误写 stderr，退出码与管理命令一致
  （成功 0 / 问题码非 0 / 参数用法错误 2）；
- 容器或未安装环境继续用 `python manage.py xadmin ...`（等价）。

示例：`xadmin package validate path/to/xadmin.json --json`、`xadmin module list --json`、
`xadmin distro plan --preset core --json`。

包装完必须能回答三个问题，否则不算接完：**契约有没有生效**（§三）、**路由/通道/任务有没有接线**
（§四）、**模块开关能不能一起管住它们**（§五）。§六 给了逐条验证命令。

## 二点五、种子该放哪：决策树

种子双轨（静态 `<app>/seeds/` 与运行期命令播种）并存带来的第一个问题就是「我的新模块种子放哪」。
按下面的决策树走（判断顺序自上而下，命中即停）：

```text
你的数据是产品功能的一部分（菜单 / 权限点 / 字段树 / 应用配置 / 字典）？
├─ 是 → 静态种子：<app>/seeds/ 三件套（manifest.json + menu.json + menumeta.json）
│        · 内置业务 app 与二开插件同口径（demo 插件即活样本）
│        · `sync_menu_permissions --update-seed` 会按归属回写，改完 `--dry-run` 验证缺口 0
│        · 平台级目录 / 跨域页面才落 loadjson/（平台共享层）
└─ 否（演示 / 可选样例 / 开箱体验数据）？
    └─ 运行期命令播种：写 seed_<名称> management command
         · demo app 的 seed_demo_book 是活样本（菜单与权限点由命令播种，随模块可裁剪）
         · 命令需幂等（唯一名 + 存在即跳过），生产默认不执行
```

判定口诀：**装完系统就该有的 → 静态种子；管理员可选开启的 → 命令播种**。
两轨都经 `load_init_json --check`（0 error）与权限点缺口扫描把关。

## 二点六、代码生成：CLI 与 GUI 同源

`generate_crud`（CLI）与「系统管理 → 代码生成」（GUI 页）**不是两套实现**：
GUI 适配层 `devtools/services/codegen/gui.py` 直接实例化 CLI 命令类
（`from devtools.management.commands._generate_crud import Command`），
预览 / 下载产物与 CLI 落盘走同一引擎与同一套模板——GUI 是 CLI 的参数化视图，
不存在「双入口产物漂移」的面。改动生成逻辑只改 `_generate_crud/`（唯一事实源）。

## 二点七、开发者 SDK（`xadmin.sdk` / `xadmin.testing` / `@xadmin/sdk`）

### 后端稳定命名空间 `xadmin.sdk`

- 位置：`packages/xadmin-common/xadmin/sdk/__init__.py`（随 `xadmin-common` wheel 分发，带
  `packages/xadmin-common/xadmin/py.typed` PEP 561 标记）；是 `common.plugin_sdk` 的命名空间门面：导出名与
  `common.plugin_sdk` 同名对象**同一引用**（`is` 成立）、按需解析（仅 `import` 不加载 Django 模型与业务域符号）。
- 旧路径 `common.plugin_sdk` 仍可用；新插件代码建议统一从 `xadmin.sdk` 导入：

```python
from xadmin.sdk import BaseModelSet, BaseModelSerializer, DbAuditModel, capability
```

### 二开测试辅助 `xadmin.testing`

`packages/xadmin-common/xadmin/testing/__init__.py` 提供零数据库依赖的断言助手（复用
`common.core.package` 的清单 / 注册表校验）：

```python
from pathlib import Path
from xadmin.testing import assert_package_manifest, assert_package_registry

ROOT = Path(__file__).parents[1] / "xadmin.json"


def test_manifest():
    assert assert_package_manifest(ROOT, host_version="5.1.1", sdk_backend_version="1").id == "my-notes"


def test_registry():
    assert_package_registry([ROOT], host_version="5.1.1", sdk_backend_version="1")
```

| 助手 | 行为 |
| --- | --- |
| `assert_package_manifest(target, host_version="", sdk_backend_version="")` | 加载并校验单个清单；失败抛带问题码（`XADM-PKG-xxx`）的 `AssertionError`，成功返回 `PackageManifest` |
| `build_test_registry(manifests, source="test", registered=True)` | 把清单列表组装成 `PackageRecord` 注册表（不校验、不触库） |
| `assert_package_registry(entries, host_version="", sdk_backend_version="")` | 组装并校验注册表（重复 id / 依赖缺失 / 模块环 / 契约冲突），通过返回记录列表 |

版本参数留空时跳过对应区间比对（与内核 `validate_package_manifest` 同口径），不隐式读取宿主 settings。

### 前端 `@xadmin/sdk`（兼容别名 `@/sdk/plugin`）

- 公开说明符 `@xadmin/sdk` 与旧别名 `@/sdk/plugin` 在 Vite / Vitest / TypeScript 中均指向
  同一门面文件 `xadmin-client/src/sdk/plugin/index.ts`（`xadmin-client/build/utils.ts` 的
  `alias` 与 `xadmin-client/tsconfig.json` 的 `paths`），是同一模块实例、导出对象引用一致；
- 扩展边界门禁 `xadmin-client/scripts/check-extension-boundary.mjs` 同时接受 `@xadmin/sdk`
  与 `@/sdk/plugin`，其余导入仍禁止穿透宿主内部路径；
- 新插件前端页面推荐从 `@xadmin/sdk` 导入（`RePlusPage` / `BaseApi` / `defineExtension` /
  `loadRuntimeExtension` 等），既有页面继续使用 `@/sdk/plugin` 无需改动。
- 独立分发包在 `xadmin-client/packages/xadmin-sdk/`（`@xadmin/sdk`，ESM + `.d.ts`）：`pnpm build:sdk`
  从宿主门面导出面生成入口并构建 `dist/`（宿主耦合模块与 `vue` 等运行时外置），`pnpm check:sdk` 做同步门禁；
  产物 `dist/` 不入库，导出清单见 [前端 SDK API 参考](plugin-api-reference-frontend.md)。
- 约定与边界细节见 `xadmin-client/src/extensions/README.md`。

### 插件运行时框架（DI / 扩展点 / 沙箱 / 权限 / 生命周期 / 热更新 / 运行时托管）

`xadmin.sdk` / `common.plugin_sdk` 提供生产级插件运行时框架稳定面；全量签名 / 字段 / 问题码见
[plugin-api-reference.md](plugin-api-reference.md) 与 [生命周期与上下文 API](plugin-api-reference-lifecycle.md)，
CLI / HTTP / 浸泡脚本见 [plugin-api-reference-cli.md](plugin-api-reference-cli.md)，前端 SDK 见 [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)，
分层架构与流程见 [plugin-framework.md](../architecture/plugin-framework.md)。

| 能力层 | 代表导出 / 入口 |
| --- | --- |
| 依赖注入 | `ServiceContainer`、`ServiceScope`、`ServiceLifetime`、`ServiceDescriptor`、`get_container` |
| 扩展点与标准目录 | `get_extension_registry`、`ExtensionPointRegistry`（含 `remove_point`）、`ExtensionPointSpec` / `ExtensionContribution`、`STANDARD_EXTENSION_POINTS` 与 9 个标准点常量 |
| 沙箱隔离与熔断降级 | `SandboxPolicy`、`SandboxResult`、`CircuitBreaker`、`InProcessSandbox`、`SubprocessSandbox`、`SandboxManager`、`get_sandbox_manager` |
| 权限管控 | 14 个权限常量、`PluginSecurityContext`、`PermissionPolicy`、`security_scope`、`require_permission`、`permission_guard`、审计回调 |
| 生命周期与热更新 | `PluginRuntimeManager`、`PluginContext`、`PluginState`、`PluginStatus`（含 `mode` / `callbacks` / `worker`）、`get_plugin_manager`、生命周期异常族、`resolve_plugin_order` |
| 托管与管理面（`devtools`） | `RuntimePluginHost`、`XADMIN_PLUGIN_RUNTIME_DIR` / `XADMIN_PLUGIN_RUNTIME_WATCH` / `XADMIN_PLUGIN_RUNTIME_WATCH_JITTER`、`watcher` 统计、`/api/xadmin/plugins`、`xadmin dev` / `xadmin runtime` |

**插件作者契约与隔离导入**：`plugin.py` 查找序为 显式 `module` → `<root>/plugin.py` → `<root>/<package-id>/plugin.py` → `<root>/<backend.apps[0]>/plugin.py`
（均无则声明式插件）；可选导出 `register(ctx)` / `on_load(ctx)` / `on_enable(ctx)` / `on_disable(ctx)` / `on_unload(ctx)` /
`handle_hook(event, payload)`，`inprocess` 回调经权限作用域 + 沙箱执行，禁用 / 卸载逆序撤销注册。
入口模块以唯一 generation 名 `_xadmin_runtime_plugin_<safe_id>_<generation>` 由 `PluginImportContext` 在**私有命名空间** `compile + exec`
为独立 package（不写 `.pyc`）：自定义 `__import__` 优先解析插件根 / 入口目录的绝对导入，相对导入在同一私有命名空间解析；
**不改全局 `sys.path` / `sys.meta_path`**，插件同名顶层模块不与宿主或其他插件共享 `sys.modules`，卸载 / 重载 / 失败按前缀清理。
**残余边界**：插件内显式 `importlib.import_module(...)` 仍走宿主标准导入。
`PluginStatus.callbacks`：`inprocess` 取模块可调用导出，`subprocess` 取 AST 顶层定义（含 `register` 但子进程不调用），
worker 的 `worker["callbacks"]` 不含 `register`；装载 / 热切换 / 回滚后刷新，卸载 / 失败清空。

**全文件快照回滚**：热重载 / 热更新先暂存新版本（校验 / 导入在旧版本运行时完成），切换前固化旧版本插件根**全部常规文件**
（`.py` 为 `str`、清单 / 配置 / 模板 / 词条 JSON 等资源为 `bytes`；跳过符号链接 / `__pycache__` / `node_modules` / 隐藏项 /
`xadmin_plugin_snapshot_*` / `.pyc` / `.pyo`；上限单文件 2 MB / 1000 个 / 总 16 MB）。切换失败清理新产物并把快照物化到
`tempfile.mkdtemp(prefix="xadmin_plugin_snapshot_")` 重建全新 generation 模块（`subprocess` 启动快照目录 worker，`cwd` / `__file__` /
上下文 `path` 指向快照根），**helper 或资源被改坏 / 删除也按旧内容恢复**；快照不可用或回滚再失败才置 `failed`，成功切换 / 卸载清理。

**`sandbox.mode="subprocess"` 契约（持久 worker）**：源码永不导入宿主（仅 AST 预检）；仅 `on_load` / `on_enable` / `on_disable` /
`on_unload` / `handle_hook`，**不调用 `register(ctx)`**、无 `PluginContext` 注册面（需注册能力用 `inprocess`）。同启用周期复用持久 worker
进程与模块对象（跨回调模块级状态保留）：`load` 启动并 `on_load`，`enable` 复用并 `on_enable`，`disable` / `unload` 关闭 worker
（再次 `enable` 启动新 worker：新 `pid` / `generation`、模块状态重置，`restarts = generation - 1`），`reload` / `update` 启动新 worker、
失败回滚到旧快照 worker。每次 RPC 受 `timeoutMs` 硬超时：POSIX 按进程组 `SIGKILL`（非 POSIX 仅 `proc.kill()`），超时 / 崩溃 /
非法输出 / 协议不匹配转失败并置 `failed` 或回滚；`on_*` 收只读 JSON 上下文、`handle_hook(event, payload)` 收载荷，返回值需可 JSON 序列化；
POSIX 资源限制 best-effort。状态 `mode="subprocess"`、`module_name=""`、`module_path` 指向入口 / 快照入口，
`PluginStatus.worker = {mode:"persistent", active, alive, pid, generation, restarts, exit_code, callbacks}`（默认 `{}`，`describe()` / `health()` 实时覆盖）。

**扩展点 `remove_point` 与标准点**：`remove_point(point_id, *, remove_contributions=False, allow_standard=False) -> bool` 移除点声明并清理别名 / 适配器；
未定义返回 `False`，非法 id 抛 `ExtensionPointError`；标准点默认拒绝（`standard_point`），有贡献未传 `remove_contributions=True` 拒绝
（`point_has_contributions`）；在途 `call` 用快照不受影响。`PluginContext.define_extension_point` 清理新建点时
`remove_contributions=True, allow_standard=True`，覆盖既有定义则恢复原定义。标准点 9 个：`core.lifecycle.hook`、`core.auth.policy`、
`core.search.provider`、`core.data.export_formatter`、`core.notification.channel`、`core.ai.action`、`core.approval.biz_renderer`、
`core.menu.provider`、`core.http.interceptor`。

**运行时托管、watcher 与 HTTP**：根目录 = 显式 `root` / `xadmin runtime --dir` > `XADMIN_PLUGIN_RUNTIME_DIR` > `<PROJECT_DIR>/plugins_runtime`；
启用意图存 `<root>/.runtime-state.json`（原子写、损坏回退空、未知 id 保留）；`sync()` 按拓扑序对账；归档安装失败不破坏旧目录。
watcher 默认开启（`DevtoolsConfig.ready()` 执行 `sync()` + 后台 daemon 轮询，默认 1 秒）：`XADMIN_PLUGIN_RUNTIME_WATCH=0/false/no/off` 关闭，
pytest 与 `migrate` / `test` / `xadmin` / `load_init_json` 等管理命令自动跳过，`atexit` 停止线程、异常不阻断启动；轮询忽略
`__pycache__` / `.git` / `node_modules` / `*.pyc` / `.DS_Store` / 符号链接，变化时同步并重载变更插件、移除已删插件。
`start_watcher(interval, jitter_ratio=None)` 缺省读 `XADMIN_PLUGIN_RUNTIME_WATCH_JITTER`（默认 `0.1`，每轮 ±10%；`0` 关闭）错开多进程扫描；
`reset_watch_stats()` 清零统计；`health()` / `status()` 的 `watcher` 统计字段与 HTTP `/api/xadmin/plugins` 8 端点（权限码 `SystemCodeGen`、
默认 DRF 鉴权、20 MB 上传上限、`--key` 验签仅 CLI）全量说明见 [CLI 与 HTTP 管理端点参考](plugin-api-reference-cli.md)。

**watcher 浸泡脚本**：`python scripts/plugin_runtime_watch_soak.py`（参数见 [CLI 参考 §三](plugin-api-reference-cli.md#三watcher-浸泡脚本)）循环
「原子替换 `plugin.py` 热更新 → 每 5 轮状态文件停启用 → 每 7 轮手动 reload」，校验扩展值 / 状态 / 模块数 / watcher 线程 / 内存；
脚本 `workers` 参数（1~16）派生 N 个独立 watcher 子进程共享同一根并汇总收敛结果 / 最差指标；退出码 0=全绿。
**实测**：单进程 1 秒轮询 120 秒 `cycles=85`；3 进程共享根 60 秒 `cycles=1032`、0 失败（其余见 CLI 参考 §三）。
**局限**：未覆盖天级驻留与子进程插件；轮询非 inotify（验证与待办见下方链接页）。

**前端 runtime 扩展摘要**：`reloadRuntimeExtension(id, options?)` 取索引最高版本或 `options.manifest`，失败保留旧版本，同 id 串行；
`unloadRuntimeExtension` / `resetRuntimeExtensions` 递增代次，使在途 / 排队操作返回 `{ok:false, code:"XADM-EXT-009", cancelled:true}` 且无副作用；
外部 `options.signal` 中止同样返回取消且不提交状态、保留旧版本与旧词条。请求经 AbortController 链接信号，`raceWithCancellation`
吸收被放弃任务的 rejection；**永不 resolve 的 `loadModule` 取消后立即结束且不堵塞后续队列**。词条同步默认单阶段 5000ms 超时
（`options.timeoutMs` 可覆盖），失败 / 超时 / 冲突保留旧词条，取消时中止在途请求且不写入。全量导出与签名见
[前端 SDK API 参考](plugin-api-reference-frontend.md)；宿主接入默认关闭（`VITE_RUNTIME_EXTENSIONS=1` 时拉取索引加载）。

**客观限制**（专项验证与遗留待办见 [plugin-limitations-and-roadmap.md](plugin-limitations-and-roadmap.md)）：

| 边界 / 限制 | 说明与处置 |
| --- | --- |
| 进程内超时不能强杀线程 | 超时立即返回但无法终止线程，并发名额在任务真正结束时归还；需硬超时选 `subprocess` |
| 子进程持久 worker 边界 | 只经 JSON RPC 交互：不调 `register(ctx)`、无 `PluginContext` 注册面，返回值需可序列化；进程组 SIGKILL 与 `rlimit` 仅 POSIX 生效（非 POSIX 退化单进程 kill） |
| 宿主导入窗口 | `inprocess` 模块在 load 阶段由宿主导入，模块顶层副作用在宿主进程执行（沙箱只包回调与受控注册面）；不受信代码用 `subprocess` |
| 快照 / 上传 / 前端边界 | 快照含插件根全部常规文件（单文件 2 MB / 1000 个 / 总 16 MB 上限；跳过隐藏 / 缓存 / 符号链接 / 超限）；HTTP 上传 20 MB、验签仅 CLI；前端仅结构校验 `signature` |
| watcher / 多进程边界 | 每进程独立 watcher、1 秒轮询（非 inotify）+ ±10% 抖动；多进程共享根各自收敛（3 进程 60 秒 0 失败）；天级 / 生产长稳未验证 |

## 三、契约注入（`register_contract`）

### 3.1 白名单与解析序

契约面唯一入口是 `packages/xadmin-common/common/contracts.py`：`_CONTRACT_PROVIDERS`
是「契约名 → (提供方模块, 原因)」的**声明式白名单**，解析序为

```
注入覆盖（register_contract / entry point） → 白名单默认提供方 → 未声明名 AttributeError
```

三条硬约束：

- **白名单外名字不可注入**：新能力要先进 `_CONTRACT_PROVIDERS` 声明（连同
  `scripts/check_cross_app_imports.py` 的 `CONTRACT_SEAMS` 同步），注入不会扩大缝面；
- **重复注册 fail-fast**：替换实现须先 `unregister_contract` 显式表达意图；
- **解析时机**：`contracts.xxx` 属性访问**调用期**解析（注册后即时生效）；
  `from common.contracts import xxx` 在**消费方模块 import 期**绑定——注入必须早于该 import。
  两条装配点（entry point / `ready()`）都在 `common.ready()` 之前，满足这一边界。

### 3.2 entry point 路径（推荐：宿主零接线）

```toml
# pyproject.toml
[project.entry-points."xadmin.contracts"]
get_active_superuser_queryset = "my_plugin.providers:get_active_superuser_queryset"
```

条目名 = 契约名（须在白名单内），条目值 = 提供方对象 `pkg.mod:attr`。
`common/apps.py::ready()` 调 `load_contract_entry_points()` 逐个 `register_contract`；
加载失败或名字白名单外一律启动期报错（不静默降级）。

### 3.3 `AppConfig.ready()` 路径（需要时序或条件判断时）

```python
class MyPluginConfig(AppConfig):
    name = "my_plugin"

    def ready(self) -> None:
        from common.contracts import register_contract

        from my_plugin.providers import guarded_models

        register_contract("guarded_models", guarded_models)
```

`ready()` 早于 `common.ready()`，因此**先于** entry point 装配；两者写同一注册表，
只是装配点不同。

### 3.4 提供方实现的写法与边界

```python
def get_active_superuser_queryset():
    # 取默认实现：直接 import 提供方模块，不要经 common.contracts（会解析到自己 → 递归）
    from identity.services import get_active_superuser_queryset as default_provider

    queryset = default_provider()
    allowlist = list(getattr(settings, "MY_PLUGIN_ALERT_ALLOWLIST", []) or [])
    return queryset.filter(username__in=allowlist) if allowlist else queryset
```

- **签名与内核默认一致**：覆盖是「换实现」不是「换接口」——消费方的调用点不会改；
- **越少越好**：覆盖 `SystemConfig` / `Menu` / 数据权限类契约会改变全局语义，只在确有需要时做；
- **窄面优先**：能通过应用级扩展点或配置项达成的效果，不要走契约覆盖（覆盖是全局开关）。

## 四、应用级扩展点（不改宿主工程文件）

| 文件 | 契约 | 宿主消费点 |
| --- | --- | --- |
| `config.py::URLPATTERNS` | 路由前缀声明 | `server/urls.py` → `common/core/url_inventory.py::auto_register_app_url`（同时并入 `PERMISSION_SHOW_PREFIX` / `PERMISSION_DATA_AUTH_APPS`） |
| `routing.py::urlpatterns` | WS 通道 | `server/asgi.py` → `collect_app_ws_urls`（按 INSTALLED_APPS 收集） |
| `tasks.py` | 周期任务声明 | `{app}.tasks` 被 celery autodiscover；`@register_as_period_task(module=...)` 声明归属模块 |
| `modules.py::MODULES` | 功能模块声明 | `common/core/modules/registry.py::discovered_modules` |
| `ai_declarations.py::AI_ACTIONS` | AI 动作声明（白名单，随应用安装自动发现） | `ai/services/actions/ai_registry.py::action_specs`（工具目录 / MCP / function calling 同源） |
| `migrations/` | 自有数据面 | `manage.py migrate <app>`（与宿主迁移链解耦） |

三条实现要点：

1. **路由前缀 = 模块拦截面**：`modules.py` 未写 `routes` 时按 `URLPATTERNS` 静态前缀
   推导（单一事实源）；写了则显式声明优先，且两者不一致会告警（声明与真实路由漂移）。
2. **WS 通道必须显式声明 `ws_routes`**：WS 准入是「声明即拦截」的 fail-closed 语义，
   不按 `routing.py` 推导——不声明就没有裁剪层，通道会在模块停用后仍可连接。
3. **消费者自行鉴权**：内核 ASGI 栈注入 `scope["user"]`，准入判断在消费者一侧
   （未登录 `close(4401)`，与内核既有口径一致）。

### 4.1 AI 动作声明（让插件能力进入 AI 工具目录）

`ai_declarations.py` 与 `config.py` 同处于应用根，声明**只做数据**（不查库、不 import
业务模型），执行一律复用业务接口：

```python
# my_plugin/ai_declarations.py
from ai.services.actions.ai_api_actions import api_action

AI_ACTIONS = {
    "myplugin.item.list": api_action(
        key="myplugin.item.list",
        label="查询条目",  # 支持 gettext_lazy
        description="列出插件的条目（关键字过滤）",
        method="GET",
        path="/api/my-plugin/items",
        params={"search": {"type": "string", "in": "query", "description": "关键字"}},
        modules=("my_plugin",),  # 可选：随功能模块裁剪
    ),
}
```

发现器遍历已安装应用并合并声明，key 全局唯一（重复直接启动失败）；声明文件不存在
即跳过，不影响内核。新增写动作前先确认审批口径（`requires_approval`）与字段权限。

### 4.2 5 分钟四类扩展

四类扩展都有可直接复制的样板：照「复制 → 改 3 处 → 验证」做完即可，机制细节沿链接回看。

#### ① 自定义 action + 权限点

| 步骤 | 做什么 |
| --- | --- |
| 复制 | `demo/views.py::push`（`@action` 方法 + 审计写入的最小样板） |
| 改 3 处 | ① 方法名与 `url_path` 改成业务语义；② docstring 首行写成 ≤24 字名词短语（会被取作菜单标题，见 `scripts/check_menu_titles.py`）；③ 在 `<app>/seeds/menu.json` 登记权限点（`name: push:BookPush`、`path: api/demo/book/{pk}/push$`、`method: POST`），并在 `<app>/seeds/menumeta.json` 补标题 |
| 验证 | `python manage.py sync_menu_permissions --update-seed` 后 `python manage.py sync_menu_permissions --dry-run`（缺口 0 条）；再跑 `uv run pytest tests/integration/demo/test_book_viewset.py -q` |

未入库的权限点 = 非超管恒 403，登记这一步不能省。

#### ② 自定义 `input_type` 渲染器

| 步骤 | 做什么 |
| --- | --- |
| 复制 | `xadmin-client/src/components/RePlusPage/src/utils/renderers-detail.tsx` 中同类渲染器（按搜索 / 表单 / 详情通道选） |
| 改 3 处 | ① 用 `registerSearchRenderer` / `registerFormRenderer` / `registerDetailRenderer` 在模块顶层注册（放在 `xadmin-client/src/extensions/` 作为构建期扩展）；② 在 `xadmin-client/src/components/RePlusPage/src/utils/__tests__/renderers-pairing.spec.ts` 的分类清单登记新 type（四通道配对守护，未登记即失败）；③ 后端若引入新字段类，在 `packages/xadmin-common/common/drf/metadata.py::get_field_type` 加 isinstance 分支，契约变更后跑 `pnpm sync:contract` |
| 验证 | `pnpm test:run -- src/components/RePlusPage/src/utils/__tests__/renderers-pairing.spec.ts` + `pnpm typecheck`；四通道细节见 [recipes R10](recipes.md) |

#### ③ 通知渠道（宿主级扩展）

| 步骤 | 做什么 |
| --- | --- |
| 复制 | `notifications/backends/email.py` → `notifications/backends/<name>.py`，模块级保留 `backend = YourBackend` |
| 改 3 处 | ① `notifications/backends/specs.py::CHANNEL_SPECS` 增一条 `ChannelSpec`（`code` / `module` / `renderer` / `html`）；② 在 `notifications/notifications.py::Message` 补 `get_<name>_msg` 渲染方法（`get_email_msg` / `get_text_msg` 二选一）；③ 在 `notifications/backends/__init__.py::BACKEND` 枚举加值——**这是宿主级扩展，目前仍需改枚举**，否则渠道无法被订阅与选择 |
| 验证 | `uv run pytest tests/unit/notifications/test_channel_specs.py tests/unit/notifications/test_backend_loading.py -q`（缺 spec 或 client 会被守护拦下） |

#### ⑤ 匿名写接口挂人机校验（`require_human`）

匿名可达且有副作用的接口必须过人机校验，统一入口：

```python
from identity.utils.auth.captcha import require_human


class YourAnonymousAPIView(GenericAPIView):
    def post(self, request, *args, **kwargs):
        # scene 取 captcha.const 的已登记场景；action 必须在该 scene 的动作表内
        require_human(request, "login", "your.action", need=True)
        ...
```

- 业务请求不携带 `action`：消费点用服务端常量（`captcha.const`）声明；
- 新场景/动作先扩 `CAPTCHA_SCENES` / `CAPTCHA_SCENE_ACTIONS`，再在
  `<app>/declarations.py` 登记权限点归属；
- 门禁：`python scripts/check_captcha_coverage.py` 会扫描全部匿名写端点；确有上游
  人机校验等例外时，在脚本 `EXEMPTIONS` 写明理由（并在 `docs/ci-gates.md` 登记变更）。

#### ④ 审批 biz sync（终态回写业务单）

| 步骤 | 做什么 |
| --- | --- |
| 复制 | `demo/services.py::sync_book_instance` → `<app>/services.py` |
| 改 3 处 | ① `<app>/config.py::APPROVAL_BIZ_SYNCERS` 增 `{"<biz_type>": "<app>.services.sync_xxx"}`（注册表按声明收集，零核心文件改动）；② 提交端 `create_instance(..., biz_type=..., biz_id=...)` 绑定业务单；③ 回写函数按 APPROVED / REJECTED / CANCELLED 幂等映射业务状态，只写状态字段、不动 `modifier` |
| 验证 | `uv run pytest tests/integration/demo/test_book_flow.py -q`；或前端走一遍「提交 → 审批通过 → 业务状态回写」 |

跨 app 调用引擎一律函数内惰性导入（跨 app import 门禁），样板已按此组织。

### 4.3 配置 Schema（settings.schema.json）

插件使用宿主 `SystemConfig` / `SysConfig` 配置键时，可在清单 `backend.settingsSchema` 声明
包根下的 `settings.schema.json`（`version: 1`，`entries` 描述 `key` / `type` / `default` /
`enum` / `secret` / `requiresRestart` / `env` / `module` / `configKey`），用 `xadmin package validate` 在
安装/升级前校验声明项与种子 `config_keys`（或内核 settings 契约）一致；`xadmin package show <id> --json` 与
`xadmin package settings [<id>] [--json]` 透出只读 Schema 摘要与键映射诊断（`mappings` / `new_keys` /
`legacy_without_alias` / `conflicts`）。运行期用 `common.core.package.get_package_setting(schema, key)`（或
`system.contracts.read_package_setting`）读取 typed 值、`system.contracts.save_package_setting` 按 Schema 校验写入，
均复用既有 `SysConfig` 缓存与敏感键加密/掩码链路；存量键不重命名、不迁移，新增键按 `<package>.<module>.<key>` 命名
（`configKey` 可别名到存量键）。8 个声明 `config_keys` 的官方包已全量覆盖（合计 68 键），完整字段约束与清单
见 [内核包文档 §五](../architecture/kernel-package.md)。

## 五、功能模块声明与发行预设

```python
# my_plugin/modules.py
from common.core.modules import OPTIONAL, ModuleSpec

MODULES = (
    ModuleSpec(
        "my_plugin",
        "我的插件",
        OPTIONAL,
        menus=("MyPlugin",),  # 菜单根 name（含全部后代与权限点）
        routes=(r"^/api/my-plugin/",),  # 未写则按 config.py::URLPATTERNS 推导
        ws_routes=(r"^/ws/my-plugin/",),  # 显式声明，否则无 WS 裁剪层
        depends=("chat",),  # 依赖模块：未开启时启动期 fail-fast
    ),
)
```

### 5.1 发行预设语义

| 预设 | 包含等级 | 效果 |
| --- | --- | --- |
| `core` | `core` | 仅内核模块（`core` 级不可关闭，写入 `MODULE_DISABLE` 会报错） |
| `standard` | `core` + `standard` | 常规发行版 |
| `full` | `core` + `standard` + `optional` | 全功能版（**插件通常声明 `optional`**） |

`MODULE_ENABLE` / `MODULE_DISABLE` 在预设之上做显式覆盖；
`config.yml` 片段可由 `python manage.py xadmin module list --config` 生成，模块清单用
`python manage.py xadmin module list` 核对。

### 5.2 停用即六层裁剪（声明齐全时自动生效）

| 层 | 生效点 | 插件作者要做的事 |
| --- | --- | --- |
| ① 请求路由 | `ModuleGateMiddleware` → 404 + `{"code":1001,"module":"<id>"}` | 声明 `routes`（或让前缀可由 `URLPATTERNS` 推导） |
| ② WS 通道 | `ModuleTrimWebsocketMiddleware` → close 4404 | 声明 `ws_routes` |
| ③ 菜单 / 权限点 | `compute_hidden_menu_pks`（菜单子树 + 权限点前缀） | 声明 `menus`（权限点按前端登记的前缀自动覆盖） |
| ④ 周期任务 | 注册链路跳过停用模块任务并清理历史条目 | `@register_as_period_task(module="<id>")` |
| ⑤ 种子导入 | `ModuleSeedFilter` 按模块过滤 | 种子数据挂到该模块的菜单/权限点下 |
| ⑥ 缓存失效 | `invalidate_trimmed_caches` | 无需额外动作（首次解析自动清理） |

语义红线：**停用只隐藏与拦截，不删业务数据**。重启进程后配置生效（模块组合在启动期解析）。

## 六、验证与自检

```bash
# ① 契约注入是否生效（`__module__` 即证据）
python -c "import django;django.setup();import common.contracts as c;print(c.get_active_superuser_queryset.__module__)"

# ② 模块声明是否进清单（等级 / 依赖 / 是否启用）
python manage.py xadmin module list

# ③ 路由是否接上（前缀 + 视图类）
python -c "import django;django.setup();from django.urls import resolve;print(resolve('/api/my-plugin/note').func.cls.__name__)"

# ④ 六层裁剪：config.yml 写入 MODULE_DISABLE: [my_plugin] 并重启，然后
curl -i http://127.0.0.1:8896/api/my-plugin/note    # 路由层 404 + module 标识
python manage.py doctor                             # 启动自检（含权限点缺口扫描）

# ⑤ 运行时插件：清单校验 / 本地调试 / 托管健康（运行时根默认 plugins_runtime）
python manage.py xadmin package validate <插件目录> --json
python manage.py xadmin dev <插件目录>
python manage.py xadmin runtime health --json
```

仓库侧守护：插件进 `examples/` 后由
`tests/integration/plugins/test_plugin_demo.py`（三通道装配 + 预设语义 + 六层拦截）
与 `scripts/check_doc_paths.py`（文档路径可达）覆盖；示例插件的安装级验证步骤见其 README。

## 七、常见坑

| 现象 | 根因 | 处置 |
| --- | --- | --- |
| 启动即 `ValueError: contract ... already has an injected provider` | 同一契约被 entry point 与 `ready()` 双路径注入 | 按契约二选一 |
| 契约覆盖「没生效」 | `from common.contracts import xxx` 在消费方 import 期已绑定默认实现 | 让注入早于该 import（两条装配点天然满足），或改用属性访问式消费点 |
| 停用模块后接口仍可访问 | `modules.py` 未声明，或 `routes` 前缀与实际路由漂移（有告警） | 补声明 / 让前缀由 `URLPATTERNS` 推导 |
| WS 通道停用后仍可连 | 未声明 `ws_routes` | 补声明并重启 |
| 模型报 `isn't in an application in INSTALLED_APPS` | 插件没进 `XADMIN_APPS`（只装包不注册），或漏了 `apps.py` | 补 `XADMIN_APPS` 并重启 |
| 迁移报依赖缺失 | 插件迁移引用了宿主 app 的中间状态迁移 | 依赖写到宿主**已发布**的迁移上，或改用抽象基类字段 |
| 周期任务停用后仍在跑 | 装饰器漏写 `module=` | 补 `module="<id>"` 并重启 beat |
| 子进程模式插件回调里调 `register` 无效 / 缺少 `PluginContext` | `sandbox.mode="subprocess"` 不调用 `register` 且不提供宿主注册面 | 改用 `inprocess`，或把回调收敛为 JSON 上下文 + 返回值 |
| 热更新失败后旧版本报缺 helper / 资源读取失败 | 旧快照未捕获或磁盘 helper / 资源被删 / 改坏 | 依赖管理器全文件快照回滚；持续失败检查 `last_error` 与快照临时目录 |
| 前端 runtime 扩展加载返回 `XADM-EXT-009` | 加载 / 重载期间触发了卸载、`resetRuntimeExtensions`（代次取消）或外部 `options.signal` 中止 | 属于预期取消，不写任何状态；按需在新代次重新发起加载 |

## 八、前端页面配套（`xadmin-client/src/extensions/`）

插件的后端接口就绪后，前端页面落在宿主前端仓的 `src/extensions/<module>/`
（不污染 `src/views/`；该目录已被动态路由 glob 覆盖，**无需改前端路由文件**）。
活样本：`src/extensions/demo-plugin/` + 本插件种子，最小三件——

1. 页面组件 `extensions/<module>/index.vue`：`defineOptions({ name })` 是路由
   匹配键，必须与菜单种子的 `name`、权限点 `<动作>:<组件名>` 后缀一致；
   列表页用 `RePlusPage`，列 / 表单 / 按钮可全部来自插件后端的
   `search-columns` / `search-fields` 元数据（后端加字段 → 前端免改）。
2. 插件种子 `xadmin_demo_plugin/seeds/menu.json`：页面菜单（`menu_type=1`、
   `component="extensions/<module>/index"`）+ 权限点（`menu_type=2`）；宿主把
   插件写进 `XADMIN_APPS` 后 `load_init_json` 自动收集，未装插件则不残留菜单。
3. 断链守护：`xadmin-client` 的 `pnpm check:menu-components` 会校验插件种子
   引用的页面文件真实存在（含 `examples/plugins/*/*/seeds/`）——插件改组件名
   / 移页面而种子未同步，CI 直接拦截。

接线细节与约定见 `xadmin-client/src/extensions/README.md`。

## 九、参考

- 契约面与白名单：`packages/xadmin-common/common/contracts.py`
- 模块声明 / 解析 / 裁剪：`packages/xadmin-common/common/core/modules/`
- 装配链：`server/settings/apps.py`、`common/apps.py`、`server/urls.py`、`server/asgi.py`
- 可运行样本与守卫测试：`examples/plugins/xadmin-demo-plugin`、`examples/plugins/xadmin-runtime-plugin`、
  `examples/plugin-templates/`（四套标准模板样例）、`tests/integration/plugins/test_plugin_demo.py`
- 相关文档：[插件三步接入指南](plugin-quickstart.md)、[插件运行时框架架构](../architecture/plugin-framework.md)、
  [插件 API 参考](plugin-api-reference.md)、[CLI 与 HTTP 管理端点参考](plugin-api-reference-cli.md)、
  [前端 SDK API 参考](plugin-api-reference-frontend.md)、[15 分钟插件](plugin-15min.md)、[二开速查](secondary-dev-quickref.md)、
  [模块化与功能裁剪](../architecture/模块化与功能裁剪.md)、[内核发包与宿主接线](../architecture/kernel-package.md)
