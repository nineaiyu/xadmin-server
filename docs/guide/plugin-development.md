# 二开插件实战：契约注入 / 模块声明 / 发行预设

> 面向**不改宿主源码**的二次开发：把能力做成分发包装进来即用，随包携带路由、WS 通道、周期任务、自有表与模块声明。可运行样本：[`examples/plugins/xadmin-demo-plugin`](../../examples/plugins/xadmin-demo-plugin/README.md)（含守卫测试）。
> 分工：[15 分钟插件](plugin-15min.md) 是照着敲的主路径（三步），先走通再回看本文；[二开速查](secondary-dev-quickref.md) 是场景 → 权威入口索引；[模块化与功能裁剪](../architecture/模块化与功能裁剪.md) 讲内核侧机制；本文只讲插件作者要做什么、边界与验证。

## 一、三条接入通道（先看全貌）

| 通道 | 载体 | 装配时机 | 典型用途 |
| --- | --- | --- | --- |
| 契约注入 · entry point | `pyproject.toml` 的 `[project.entry-points."xadmin.contracts"]` | `common.ready()`（全部 app ready 之后、URLConf 之前） | 装包即生效的通用覆盖；宿主零接线 |
| 契约注入 · `AppConfig.ready()` | 插件 `apps.py` | 该 app ready 时（早于 `common.ready()`） | 需要在注入前读宿主配置 / 精确控制时序 |
| 应用级扩展点 | `config.py`/`routing.py`/`tasks.py`/`xadmin.json` 的 `modules`/`migrations/` | 随 app 装配链 | 路由、WS 通道、周期任务、模块声明（`modules.py` 仅兼容）、自有表 |

两条注入路径**按契约二选一**：双路径注入会被 `register_contract` 以 `ValueError: contract ... already has an injected provider` 在启动期拒绝。

## 二、快速开始（以示例插件为模板）

推荐用 `xadmin package create` 生成 v2 骨架、`xadmin package install` 一步落库（见 [plugin-15min.md](plugin-15min.md)）；复制示例插件同样适用：

```bash
# 1. 复制骨架
cp -r examples/plugins/xadmin-demo-plugin /path/to/my-plugin

# 2. 一步安装：可编辑安装 + 写 XADMIN_APPS + 迁移 + 种子 + doctor 自检（幂等；首次安装若 app 尚未进入当前进程
#    INSTALLED_APPS 会自动子进程续跑，输出 pending-restart 时重启进程后重跑同一条命令）
python manage.py xadmin package install /path/to/my-plugin
# 预演：加 --dry-run；手工分步：uv pip install -e <插件根> → XADMIN_APPS 追加 <app> → migrate → load_init_json

# 3. 重启进程（路由 / 模块声明 / WS 通道装配期解析后生效）
docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy

# 4. 新增 action 后回写权限点种子并复灌（未入库 = 非超管恒 403）
python manage.py sync_menu_permissions --update-seed
python manage.py load_init_json
```

包清单发现覆盖已安装 app 的 `xadmin.json` 与 `[project.entry-points."xadmin.packages"]` 提供方（按真实路径去重；坏入口点告警跳过）。`xadmin package list` 列出可发现包及注册状态（`--json` 机器可读）。

### 标准模板与 3 步上手路径（`xadmin package create --template`）

脚手架按 `--template` 生成 `fullstack`/`fullstack-runtime`/`backend`/`adapter`/`widget`（省略为既有 v2 默认骨架，不含 `plugin.py` 与 `permissions`/`sandbox` 声明）；产物、默认权限与 `sandbox` 声明、3 步上手与验收见 [plugin-quickstart.md](plugin-quickstart.md) 与 [CLI 与 HTTP 管理端点参考](plugin-api-reference-cli.md)。信任模型对照（模板 → 信任模型 → 启用命令 → 是否重启）见 `xadmin package create --help` 与各模板 README 首段：清单 `permissions`/`sandbox` 只约束 runtime `plugin.py`，宿主源码 Django app 以全权限运行。要点：`fullstack`/`backend` 带 `plugin.py`（`fullstack` 有前端页，`backend` 无前端），`fullstack-runtime` 在包根生成独立 `frontend/` + 运行时后端（**不需宿主前端仓**，`xadmin-ext` 构建 → `package build --frontend-dir` → `runtime install/grant/enable`），`adapter` 提供 `adapter.py`（`register_adapter()` + `register_capability`，宿主源码 Django app，不声明 `permissions`/`sandbox`），`widget` 仅前端扩展且**必须提供前端仓根**。存量 Django app / v1 清单用 `xadmin package adopt <app|目录>`/`xadmin package migrate-plugin <v1 清单|目录>` 生成 v2 草案；移除用 `xadmin package remove <id> --confirm <id>`（不依赖插件可导入，保留数据）。

### 统一 CLI 独立入口（`xadmin`）

`uv sync` 后 `xadmin` 是可执行 console script：由独立工作区成员 `packages/xadmin-cli`（`xadmin_cli.entrypoint:main`）**唯一声明**并依赖 `xadmin-devtools`（CLI 实现 `devtools.services.xadmin_cli.entrypoint`）；`xadmin-devtools` 不再声明同名 script。可离线构建：`uv build`（wheel 只含 `xadmin_cli` 入口包与 `entry_points.txt`）。与 `python manage.py xadmin ...` **共用同一命令实现与参数解析**：

- 子命令一致：`xadmin package ...`/`xadmin module ...`/`xadmin distro ...`/`xadmin runtime ...`/`xadmin dev ...`；
- 默认 `DJANGO_SETTINGS_MODULE=server.settings`（可环境变量覆盖），设置不可加载 fail-fast；
- `--json` 时 stdout 只输出单个合法 JSON，诊断与错误写 stderr，退出码一致（成功 0 / 问题码非 0 / 参数错误 2）；容器或未安装环境继续用 `python manage.py xadmin ...`。

包装完必须能回答三个问题，否则不算接完：**契约有没有生效**（§三）、**路由/通道/任务有没有接线**
（§四）、**模块开关能不能一起管住它们**（§五）。§六 给了逐条验证命令。

## 二点五、种子该放哪：决策树

种子双轨（静态 `<app>/seeds/` 与运行期命令播种）并存时先确定「新模块种子放哪」；按下面的决策树走（自上而下，命中即停）：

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

判定口诀：**装完就该有的 → 静态种子；管理员可选开启的 → 命令播种**；两轨均经 `load_init_json --check`（0 error）与权限点缺口扫描。

## 二点六、代码生成：CLI 与 GUI 同源

`generate_crud`（CLI）与「系统管理 → 代码生成」（GUI 页）**不是两套实现**：GUI 适配层 `devtools/services/codegen/gui.py` 直接实例化 CLI 命令类（`from devtools.management.commands._generate_crud import Command`），预览 / 下载产物与 CLI 落盘走同一引擎与模板——GUI 是 CLI 的参数化视图。改动只改 `_generate_crud/`（唯一事实源）。

## 二点七、开发者 SDK（`xadmin.sdk` / `xadmin.testing` / `@xadmin-io/sdk`）

### 后端稳定命名空间 `xadmin.sdk`

- 位置：`packages/xadmin-common/xadmin/sdk/__init__.py`（随 `xadmin-common` wheel 分发，带 `py.typed` PEP 561）；是 `common.plugin_sdk` 的命名空间门面：导出名与 `common.plugin_sdk` 同名对象**同一引用**（`is` 成立）、按需解析（`import` 不加载 Django 模型与业务域符号）。
- 旧路径 `common.plugin_sdk` 仍可用；新代码建议用 `xadmin.sdk`：

```python
from xadmin.sdk import BaseModelSet, BaseModelSerializer, DbAuditModel, capability
```

### 二开测试辅助 `xadmin.testing`

`packages/xadmin-common/xadmin/testing/__init__.py` 提供零数据库依赖的断言助手（复用
`common.core.package` 的清单 / 注册表校验）：

```python
from xadmin.testing import assert_package_manifest, assert_package_registry

assert_package_manifest("my_notes/xadmin.json", host_version="6.0.0", sdk_backend_version="1")
assert_package_registry(["my_notes/xadmin.json"], host_version="6.0.0", sdk_backend_version="1")
```

| 助手 | 行为 |
| --- | --- |
| `assert_package_manifest(target, host_version="", sdk_backend_version="")` | 加载并校验单个清单；失败抛带问题码（`XADM-PKG-xxx`）的 `AssertionError`，成功返回 `PackageManifest` |
| `build_test_registry(manifests, source="test", registered=True)` | 把清单列表组装成 `PackageRecord` 注册表（不校验、不触库） |
| `assert_package_registry(entries, host_version="", sdk_backend_version="")` | 组装并校验注册表（重复 id / 依赖缺失 / 模块环 / 契约冲突），通过返回记录列表 |

版本参数留空时跳过对应区间比对（与内核 `validate_package_manifest` 同口径），不隐式读取宿主 settings。

### 前端 `@xadmin-io/sdk`（兼容别名 `@/sdk/plugin`）

- `@xadmin-io/sdk` 与旧别名 `@/sdk/plugin` 在 Vite / Vitest / TS 中指向同一门面 `xadmin-client/src/sdk/plugin/index.ts`（同一模块实例）；边界门禁 `check-extension-boundary.mjs` 同时接受两者，禁止穿透宿主内部路径；新页面推荐 `@xadmin-io/sdk`。
- 独立分发包 `xadmin-client/packages/xadmin-sdk/`：`pnpm build:sdk` 产出 `dist/`（宿主耦合模块与 `vue` 等外置），`pnpm check:sdk` 同步门禁；`pnpm build:sdk:bundle` 自包含构建输出 `dist-bundle/` 的 `index.js` + `style.css` + 自包含 `index.d.ts`（`build-sdk-types.mjs` 生成校验；`pnpm verify:sdk:package` 校验发布包内容；实际 npm 发布仍需 registry 凭据与包名归属确认）；`dist/`/`dist-bundle/` 不入库，约定见 [前端 SDK API 参考](plugin-api-reference-frontend.md) 与 `xadmin-client/src/extensions/README.md`。
- 第三方 runtime 扩展用独立工具包 `@xadmin-io/cli`（`xadmin-client/packages/xadmin-cli/`，bin `xadmin-ext`，导出 `.`/`./extension`/`./manifest`）的 `xadmin-ext <source-dir> --out <out-dir> [--version x.y.z] [--minify] [--sign-key <pem>] [--key-id <id>] [--json]` 构建（输出 `entry.js` + `style.css` + `locales/*.json`、重写清单与 SHA-256，可 Ed25519 签名；共享运行时 7 项外置，其它裸模块含 `@/`、`@build/` 报错；仓内 `pnpm build:runtime-extension`）。统一归档 `xadmin.extension.json` 须按宿主策略单独签名（`signed-only` 下外层签名不能替代内层签名，缺一 `XADM-PKG-403`）；安装目录与托管前端目录只读（数据走 `ctx.storage`/`xadmin_host.storage_set`，`__pycache__`/`*.pyc` 例外忽略；统一包前端独立覆盖 / 移除被拒 `XADM-PKG-428`）。

### 插件运行时框架（DI / 扩展点 / 沙箱 / 权限 / 生命周期 / 热更新 / 运行时托管）

`xadmin.sdk`/`common.plugin_sdk` 提供生产级运行时框架稳定面；全量签名见 [plugin-api-reference.md §一](plugin-api-reference.md)、字段 / 问题码见 [plugin-api-reference.md](plugin-api-reference.md)（另见 [DI / 沙箱 / 权限 / 依赖](plugin-api-reference-sandbox.md) / [生命周期与上下文](plugin-api-reference-lifecycle.md) / [CLI 与 HTTP](plugin-api-reference-cli.md) / [前端 SDK](plugin-api-reference-frontend.md)），分层架构与流程见 [plugin-framework.md](../architecture/plugin-framework.md) 与 [plugin-runtime-lifecycle.md](../architecture/plugin-runtime-lifecycle.md)，能力边界见 [plugin-limitations-and-roadmap.md](plugin-limitations-and-roadmap.md)。

- **入口与隔离导入**：`plugin.py` 查找序 显式 `module` → `<root>/plugin.py` → `<root>/<package-id>/plugin.py` → `<root>/<backend.apps[0]>/plugin.py`（均无则声明式）；可选导出 `register(ctx)`/`on_load`/`on_enable`/`on_disable`/`on_unload`/`on_activate(ctx)`/`on_deactivate(ctx)`/`handle_hook(event, payload)`；`on_activate`/`on_deactivate` 为托管宿主旁路回调（失败隔离不改状态；`claim_activation_state` 单写），`register`/`on_enable`/`on_disable` 进程本地幂等快速。入口私有命名空间 `compile + exec`（不写 `.pyc`、不改全局 `sys.path`/`sys.meta_path`、同名顶层模块隔离），`importlib.import_module` 仍走宿主导入。
- **路由 / 菜单 / 存储 / i18n**：`ctx.register_route(pattern, handler, methods=...)`（`route.register`；须以 `^/api/xadmin-ext/<package_id>/` 开头否则 `RuntimeRouteError`；匿名须 `runtime.publicRoutes`）、`ctx.register_menu({...})`/`ctx.register_menu_provider(provider)`（`extension.register`）、`ctx.translate(key)`、`ctx.storage`（`package_id` 隔离，`cleanup()` / 卸载不清数据，显式 `clear` 或 `xadmin runtime clear-storage`）；`runtime.seeds` 在加载 / 启用 / 热更新回调前幂等灌入；`subprocess` 经 `xadmin_host.register_menu`/`register_route` 注册。词条在包根 `locales/<lang>.json`（仅 JSON，不支持 YAML / `.po`，独立于宿主 gettext）。**严格模式**：`XADMIN_PLUGIN_STRICT_SECURITY` 默认开启（pytest / `DEBUG`/`DEBUG_DEV` 关闭），未托管插件按空授权 fail-closed，需 `xadmin package grant <id> <permissions...>`；第三方须 `subprocess` + 实测隔离（`bwrap`/`wrapper`）；`inprocess` 须 `xadmin package inprocess-opt-in <id>`。**敏感扩展点**：`core.auth.policy`/`core.http.interceptor`/`core.menu.provider` 声明 `metadata.security.host_opt_in=True`，第三方注册须宿主开启 `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS`（`builtin`/`dev_mode=True` 免开关），否则 `XADM-PKG-410`；`define_extension_point` 不可定义 / 覆盖标准点或带 `execution`/`security`/`host_owned` 元数据的宿主保留点（`XADM-PKG-411`/`XADM-PKG-412`，`reason` `host_point_protected`/`reserved_metadata`）。
- **标准点（9 个全部 `stable`）**：`core.lifecycle.hook`、`core.search.provider`、`core.menu.provider`、`core.approval.biz_renderer`、`core.http.interceptor`（request / response）、`core.auth.policy`（任一 `False`/`"deny"` 即拒含超管）、`core.data.export_formatter`（xlsx/csv 不变）、`core.ai.action`（`action_specs` 实时叠加，key 冲突 fail-fast）、`core.notification.channel`（`ChannelSpec` 合并 + `PluginBackend` 动态解析）；`remove_point(...)` 清点声明 / 别名 / 适配器；`ExtensionHub`/`get_extension_hub()` 统一调用 / 注册与能力查询；契约见 [plugin-api-reference.md §三](plugin-api-reference.md)。
- **快照 / subprocess / 托管 / watcher**：热重载先暂存旧版快照（单文件 2 MB / 1000 个 / 总 16 MB），失败物化快照回滚（`subprocess` 启动旧快照 worker）。`sandbox.mode="subprocess"` 仅 AST 预检、永不导入宿主，只调 `on_load`/`on_enable`/`on_disable`/`on_unload`/`on_activate`/`on_deactivate`/`handle_hook`、不调 `register(ctx)`、无 `PluginContext`，可返回 `extensions`/`capabilities`/`events` 代理；持久 worker 复用状态、超时 POSIX 进程组 `SIGKILL`；最小环境 + `_HostImportBlocker` + 隔离数据目录（`XADMIN_PLUGIN_DATA_DIR_ROOT`/`.plugin-data/<package_id>`）；`XADMIN_PLUGIN_WORKER_ISOLATION` 默认 `auto`（bwrap 只读绑定 + 断网），`XADMIN_PLUGIN_WORKER_WRAPPER` 优先；`memoryMb`/`cpuSeconds` 为 0 默认 256 MB / 300 秒。托管：`root` > `XADMIN_PLUGIN_RUNTIME_DIR` > `<PROJECT_DIR>/plugins_runtime`；状态后端 `file`/`db`/`auto`（`control_plane_lock`，忙 `XADM-PKG-409`）；仅 `web` 角色 `sync()` + 轮询（1 秒 ±10%，`XADMIN_PLUGIN_RUNTIME_WATCH=0/false/no/off` 关闭）；完整性复核 strict 失败 `unavailable` 阻断；权限撤销重载失败 fail-closed；生命周期 / 启停 / 重载 / 安装写 `OperationLog`；归档验签 `trust_store` + `XADMIN_PACKAGE_SIGNATURE_POLICY`（生产 `signed-only`），`--frontend-dir` 随 `runtime install/upgrade` 联动安装（失败回滚后端）；浸泡脚本 `python scripts/plugin_runtime_watch_soak.py`。
- **前端 runtime 扩展**：`reloadRuntimeExtension` 失败保留旧版、同 id 串行；卸载 / 重置 / 外部 `options.signal` 取消返回 `{ok:false, code:"XADM-EXT-009", cancelled:true}` 且无副作用；词条默认单阶段 5000ms 超时，失败保留旧词条。`pages` 键匹配 `^[a-z0-9][a-z0-9_./:-]*$` 且不含 `..`，值为组件或异步 loader；动态路由未命中静态页挂载动态宿主组件，热重载切新页、卸载回退。宿主接入默认开启（`VITE_RUNTIME_EXTENSIONS` 仅 `"0"`/`"false"` 关闭），`hostVersion` 取 `__XADMIN_HOST_VERSION__`；索引失败按 `retryDelaysMs`（默认 `[1000,2000,4000]`）有界重试，`getRuntimeExtensionsInitState()`/`retryRuntimeExtensionsInit()` 暴露诊断与手动重试；全量见 [前端 SDK API 参考](plugin-api-reference-frontend.md)。

**客观限制**：完整边界见 [plugin-limitations-and-roadmap.md §一](plugin-limitations-and-roadmap.md)，验证结论与待办见 [plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md)。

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

- **签名与内核默认一致**：覆盖是换实现不是换接口，调用点不改；
- **越少越好**：覆盖 `SystemConfig`/`Menu` / 数据权限类契约改变全局语义，确有必要才做；
- **窄面优先**：应用级扩展点或配置项可达成的效果，不走契约覆盖。

### 3.5 第三方包间契约运行期绑定（`PluginContext`）

清单 `contracts.provides`/`contracts.requires` 是静态声明；inprocess 运行时插件通过 `PluginContext` 完成实际绑定：

```python
# 提供方包 acme_a：xadmin.json -> contracts.provides: [{"name":"acme.widget","version":"1"}]
def register(ctx):
    ctx.provide_contract("acme.widget", make_widget)  # 单提供方；随 cleanup/disable 自动撤销


# 消费方包 acme_b：xadmin.json -> contracts.requires: [{"name":"acme.widget","version":"1"}]
def register(ctx):
    widget = ctx.require_contract("acme.widget")  # 动态解析；提供方禁用后失效、重新启用恢复
```

- 约定：`provide_contract(name, provider, *, version=None)` 要求名称已在本包清单 `provides` 声明（否则 `ContractRuntimeError` `code="XADM-PKG-214"`）；核心契约名（`common.contracts.__all__`）由宿主层 1 独占，运行期提供拒绝（`XADM-PKG-211`）；重复提供 fail-fast（`XADM-PKG-215`）。
- `require_contract(name, major=None)` 对核心契约名取宿主层 1 提供方，其余取内核级 `ContractRuntimeRegistry` 中已启用插件提供方；缺失或主版本不匹配抛 `ContractRuntimeError`（`code="XADM-PKG-205"`，消息含契约名 / 要求主版本 / 有无提供方）。`major` 省略时取清单 `contracts.requires` 声明主版本。
- **启用期复核**：`PluginRuntimeManager.enable()` 在 `register(ctx)` 前校验清单 `contracts.requires` 每项主版本（宿主核心契约或已启用提供方），不满足拒绝启用并置 `failed`（`PluginLoadError.code="XADM-PKG-205"`）。提供方与消费方启用顺序由包 `requires` / 运维启停顺序控制；官方包 `kind=official` 提供核心契约视为宿主层 1 覆盖。
- 宿主服务 DI（`ctx.resolve_service`）：首批可解析服务 token 为 `HOST_EVENT_PUBLISHER_TOKEN`（`event.publish`）、`HOST_SETTINGS_READER_TOKEN`（`settings.read`，按本包 `settingsSchema` 读取）、`HOST_REQUEST_SERVICE_TOKEN`（`data.read`）；见 [DI / 沙箱 API §四](plugin-api-reference-sandbox.md)。

## 四、应用级扩展点（不改宿主工程文件）

| 文件 | 契约 | 宿主消费点 |
| --- | --- | --- |
| `config.py::URLPATTERNS` | 路由前缀声明 | `server/urls.py` → `common/core/url_inventory.py::auto_register_app_url`（同时并入 `PERMISSION_SHOW_PREFIX`/`PERMISSION_DATA_AUTH_APPS`） |
| `routing.py::urlpatterns` | WS 通道 | `server/asgi.py` → `collect_app_ws_urls`（按 INSTALLED_APPS 收集） |
| `tasks.py` | 周期任务声明 | `{app}.tasks` 被 celery autodiscover；`@register_as_period_task(module=...)` 声明归属模块 |
| `xadmin.json` 的 `modules`（legacy `modules.py::MODULES` 兼容） | 功能模块声明 | `common/core/modules/registry.py::discovered_modules` |
| `ai_declarations.py::AI_ACTIONS` | AI 动作声明（白名单，随应用安装自动发现） | `ai/services/actions/ai_registry.py::action_specs`（工具目录 / MCP / function calling 同源） |
| `migrations/` | 自有数据面 | `manage.py migrate <app>`（与宿主迁移链解耦） |

三条实现要点：

1. **路由前缀 = 模块拦截面**：`modules` 未写 `routes` 时按 `URLPATTERNS` 静态前缀推导（官方与第三方同路径）；显式声明优先，不一致告警。
2. **WS 通道必须显式声明 `ws_routes`**：WS 准入是「声明即拦截」fail-closed，不声明就没有裁剪层。
3. **消费者自行鉴权**：内核 ASGI 栈注入 `scope["user"]`，准入判断在消费者一侧——用 SDK 基类 `common.plugin_sdk.AsyncJsonWebsocket`（等价 `xadmin.sdk.AsyncJsonWebsocket`）的 `reject(4401)`（先 `accept()` 再按业务码 `close()`；直接 `close()` 会被 ASGI 降级，浏览器只能拿到 1006）。

### 4.1 AI 动作声明（让插件能力进入 AI 工具目录）

`ai_declarations.py` 与 `config.py` 同处于应用根，声明**只做数据**（不查库、不 import 业务模型），执行复用业务接口：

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

发现器遍历已安装应用合并声明，key 全局唯一（重复启动失败）；文件不存在跳过。新增写动作前先确认审批口径（`requires_approval`）与字段权限。

### 4.2 5 分钟四类扩展

四类扩展均有样板：照「复制 → 改 3 处 → 验证」做，细节见链接

#### ① 自定义 action + 权限点

| 步骤 | 做什么 |
| --- | --- |
| 复制 | `demo/views.py::push`（`@action` + 审计写入最小样板） |
| 改 3 处 | ① 方法名与 `url_path` 改业务语义；② docstring 首行 ≤24 字名词短语（菜单标题）；③ `<app>/seeds/menu.json` 登记权限点（`name`/`path`/`method`），`<app>/seeds/menumeta.json` 补标题 |
| 验证 | `sync_menu_permissions --update-seed` 后 `--dry-run`（缺口 0 条）；`uv run pytest tests/integration/demo/test_book_viewset.py -q` |

未入库权限点 = 非超管恒 403。

#### ② 自定义 `input_type` 渲染器

| 步骤 | 做什么 |
| --- | --- |
| 复制 | `xadmin-client/src/components/RePlusPage/src/utils/renderers-detail.tsx` 同类渲染器 |
| 改 3 处 | ① 用 `registerSearchRenderer`/`registerFormRenderer`/`registerDetailRenderer` 在模块顶层注册（放 `src/extensions/` 作构建期扩展）；② 在 `renderers-pairing.spec.ts` 分类清单登记新 type（四通道配对守护）；③ 后端字段类在 `common/drf/metadata.py::get_field_type` 加 isinstance 分支，契约变更后 `pnpm sync:contract` |
| 验证 | `pnpm test:run -- src/components/RePlusPage/src/utils/__tests__/renderers-pairing.spec.ts` + `pnpm typecheck`；细节见 [recipes R10](recipes.md) |

#### ③ 通知渠道（宿主级扩展）

| 步骤 | 做什么 |
| --- | --- |
| 复制 | `notifications/backends/email.py` → `notifications/backends/<name>.py`，模块级保留 `backend = YourBackend` |
| 改 3 处 | ① `notifications/backends/specs.py::CHANNEL_SPECS` 增 `ChannelSpec`；② `notifications/notifications.py::Message` 补 `get_<name>_msg`；③ `notifications/backends/__init__.py::BACKEND` 枚举加值（**宿主级扩展，目前仍需改枚举**） |
| 验证 | `uv run pytest tests/unit/notifications/test_channel_specs.py tests/unit/notifications/test_backend_loading.py -q` |

#### ⑤ 匿名写接口挂人机校验（`require_human`）

匿名可达且有副作用的接口必须过人机校验：

```python
from identity.utils.auth.captcha import require_human


class YourAnonymousAPIView(GenericAPIView):
    def post(self, request, *args, **kwargs):
        # scene 取 captcha.const 已登记场景；action 必须在该 scene 的动作表内
        require_human(request, "login", "your.action", need=True)
        ...
```

- 业务请求不携带 `action`：消费点用服务端常量（`captcha.const`）声明；新场景 / 动作先扩 `CAPTCHA_SCENES`/`CAPTCHA_SCENE_ACTIONS`，再在 `<app>/declarations.py` 登记权限点归属；
- 门禁：`python scripts/check_captcha_coverage.py` 扫描全部匿名写端点；例外在脚本 `EXEMPTIONS` 写明理由（并在 `docs/ci-gates.md` 登记）。

#### ④ 审批 biz sync（终态回写业务单）

| 步骤 | 做什么 |
| --- | --- |
| 复制 | `demo/services.py::sync_book_instance` → `<app>/services.py` |
| 改 3 处 | ① `<app>/config.py::APPROVAL_BIZ_SYNCERS` 增 `{"<biz_type>": "<app>.services.sync_xxx"}`；② 提交端 `create_instance(..., biz_type=..., biz_id=...)` 绑定；③ 回写函数按 APPROVED / REJECTED / CANCELLED 幂等映射状态，只写状态字段、不动 `modifier` |
| 验证 | `uv run pytest tests/integration/demo/test_book_flow.py -q`；或前端走「提交 → 审批 → 状态回写」 |

跨 app 调用引擎一律函数内惰性导入（跨 app import 门禁）。

### 4.3 配置 Schema（settings.schema.json）

插件用宿主 `SystemConfig`/`SysConfig` 配置键时，可在清单 `backend.settingsSchema` 声明包根 `settings.schema.json`（`version: 1`，`entries` 描述 `key`/`type`/`default`/`enum`/`secret`/`requiresRestart`/`env`/`module`/`configKey`），`xadmin package validate` 安装 / 升级前校验声明项与种子 `config_keys`（或内核 settings 契约）一致；`xadmin package show <id> --json` 与 `xadmin package settings [<id>] [--json]` 透出 Schema 摘要与键映射诊断。运行期 `common.core.package.get_package_setting(schema, key)`（或 `system.contracts.read_package_setting`）读 typed 值、`system.contracts.save_package_setting` 按 Schema 校验写入，复用 `SysConfig` 缓存与敏感键加密 / 掩码；存量键不重命名、不迁移，新增键按 `<package>.<module>.<key>` 命名（`configKey` 可别名存量键）。8 个声明 `config_keys` 的官方包已全量覆盖（68 键），约束见 [内核包文档 §五](../architecture/kernel-package.md)。

## 五、功能模块声明与发行预设

```json
// my_plugin/xadmin.json（节选；generate_module / generate_crud --with-module 默认写入或合并）
{
  "modules": [
    {
      "id": "my_plugin",
      "name": "我的插件",
      "level": "optional",
      "menus": ["MyPlugin"],
      "routes": ["^/api/my-plugin/"],
      "ws": ["^/ws/my-plugin/"],
      "depends": ["chat"]
    }
  ]
}
```
`menus` 为菜单根 name（含后代与权限点）；`routes` 未写按 `config.py::URLPATTERNS` 推导；`ws` 显式声明否则无 WS 裁剪层；`depends` 未开启时启动期 fail-fast。`{app}/modules.py::MODULES` 仅兼容读取（首次发现告警一次 DEPRECATION），新声明写 `xadmin.json`。

### 5.1 发行预设语义

| 预设 | 包含等级 | 效果 |
| --- | --- | --- |
| `core` | `core` | 仅内核模块（`core` 级不可关闭，写入 `MODULE_DISABLE` 会报错） |
| `standard` | `core` + `standard` | 常规发行版 |
| `full` | `core` + `standard` + `optional` | 全功能版（**插件通常声明 `optional`**） |

`MODULE_ENABLE`/`MODULE_DISABLE` 在预设之上做显式覆盖；`config.yml` 片段可由 `xadmin module list --config` 生成，模块清单用 `xadmin module list` 核对。

### 5.2 停用即六层裁剪（声明齐全时自动生效）

| 层 | 生效点 | 插件作者要做的事 |
| --- | --- | --- |
| ① 请求路由 | `ModuleGateMiddleware` → 404 + `{"code":1001,"module":"<id>"}` | 声明 `routes`（或让前缀可由 `URLPATTERNS` 推导） |
| ② WS 通道 | `ModuleTrimWebsocketMiddleware` → close 4404 | 声明 `ws_routes` |
| ③ 菜单 / 权限点 | `compute_hidden_menu_pks`（菜单子树 + 权限点前缀） | 声明 `menus`（权限点按前端登记的前缀自动覆盖） |
| ④ 周期任务 | 注册链路跳过停用模块任务并清理历史条目 | `@register_as_period_task(module="<id>")` |
| ⑤ 种子导入 | `ModuleSeedFilter` 按模块过滤 | 种子数据挂到该模块的菜单/权限点下 |
| ⑥ 缓存失效 | `invalidate_trimmed_caches` | 无需额外动作（首次解析自动清理） |

语义红线：**停用只隐藏与拦截，不删业务数据**；配置重启进程后生效（模块组合启动期解析）。

## 六、验证与自检

```bash
# ① 契约注入（__module__ 即证据）
python -c "import django;django.setup();import common.contracts as c;print(c.get_active_superuser_queryset.__module__)"
# ② 模块声明 / 等级 / 依赖
python manage.py xadmin module list
# ③ 路由接上（前缀 + 视图类）
python -c "import django;django.setup();from django.urls import resolve;print(resolve('/api/my-plugin/note').func.cls.__name__)"
# ④ 六层裁剪：config.yml 写 MODULE_DISABLE: [my_plugin] 并重启
curl -i http://127.0.0.1:8896/api/my-plugin/note    # 路由层 404 + module 标识
python manage.py doctor                             # 启动自检（含权限点缺口扫描）
# ⑤ 运行时插件：清单 / 深度校验 / 本地调试 / 托管健康
python manage.py xadmin package validate <插件目录> --json
python manage.py xadmin package validate <插件目录> --deep --json   # 深度校验（默认严格：导入 / 种子 / 前端 / 四向）
python manage.py xadmin dev <插件目录>
python manage.py xadmin runtime health --json
```

仓库侧守护：`tests/integration/plugins/test_plugin_demo.py`（三通道装配 + 预设语义 + 六层拦截）与 `scripts/check_doc_paths.py`（路径可达）；安装级验证见示例 README。

## 七、常见坑

| 现象 | 根因 | 处置 |
| --- | --- | --- |
| 启动即 `ValueError: contract ... already has an injected provider` | 同一契约被 entry point 与 `ready()` 双路径注入 | 按契约二选一 |
| 契约覆盖「没生效」 | `from common.contracts import xxx` import 期已绑定默认实现 | 注入早于该 import（两条装配点天然满足），或属性访问式消费 |
| 停用模块后接口仍可访问 | `xadmin.json` 的 `modules`（或 `modules.py`）未声明，或 `routes` 前缀漂移（有告警） | 补声明 / 让前缀由 `URLPATTERNS` 推导 |
| WS 通道停用后仍可连 | 未声明 `ws_routes` | 补声明并重启 |
| 模型报 `isn't in an application in INSTALLED_APPS` | 插件没进 `XADMIN_APPS`（只装包不注册）或漏 `apps.py` | 补 `XADMIN_APPS` 并重启 |
| 迁移报依赖缺失 | 迁移引用宿主 app 中间状态迁移 | 依赖写到宿主**已发布**迁移，或改用抽象基类字段 |
| 周期任务停用后仍在跑 | 装饰器漏写 `module=` | 补 `module="<id>"` 并重启 beat |
| 子进程模式插件回调里调 `register` 无效 / 缺少 `PluginContext` | `subprocess` 不调用 `register` 且不提供 `PluginContext` | 改用 `inprocess`，或由 `on_load`/`on_enable` 返回 `{"extensions":[...],"capabilities":[...],"events":[...]}` 声明式代理（JSON 可序列化）；运行期可 `import xadmin_host` 调 `emit_event`/`register_extension`/`provide_capability`/`register_menu`/`register_route`/`get_config`（受清单权限校验） |
| 插件路由注册报 `RuntimeRouteError` / 请求 401 或 403 | 未用保留前缀 `^/api/xadmin-ext/<package_id>/`；未登录 401；无 `metadata.permission`（403，超管放行）；匿名未在清单 `runtime.publicRoutes` 声明 | 改用保留前缀；带登录态 / 令牌；补权限点或清单声明 |
| 生产环境插件报 `XADM-PKG-410` 或加载被 `execution_denial` 拒绝 | 严格模式：未托管包按空授权 fail-closed；第三方须 subprocess + 实测隔离，`inprocess` 须管理员 `package inprocess-opt-in` | `runtime install` 归档托管并 `package grant <id> <permissions...>` 后再 `runtime enable`（`grant`/`revoke` 热重载收敛）；不受信代码用 `subprocess` 或宿主显式信任；仅调试设 `XADMIN_PLUGIN_STRICT_SECURITY=0` |
| 官方包非超管仍 403 | 清单 `kind="official"` 不授予 `*`，需宿主判 `builtin`（仅 `OFFICIAL_PACKAGE_IDS` 白名单，目录布局不算） | 补清单 `permissions`，或配 `XADMIN_OFFICIAL_PACKAGES` / 纳入官方白名单 |
| 热更新失败后旧版报缺 helper / 资源读取失败 | 旧快照未捕获或磁盘 helper / 资源被删 / 改坏 | 依赖全文件快照回滚；持续失败查 `last_error` 与快照临时目录 |
| 前端 runtime 扩展加载返回 `XADM-EXT-009` | 加载 / 重载期间触发卸载、`resetRuntimeExtensions` 或外部 `options.signal` 中止 | 预期取消，不写状态；新代次重新发起加载 |
| runtime 路由未命中 / 方法不匹配 / 403 | `pattern` 为 `re.match` 语义未写 `^...$`、`methods` 不符、插件为 `subprocess`，或未声明 `route.register` | 补全正则 / 方法并声明 `route.register`；路由仅 `inprocess` 可用 |
| 动态菜单撤销后仍可见 / runtime 路由响应缺安全头 | 旧缓存键不含扩展点修订号、路由中间件排在安全 / 日志中间件之内 | 已修复：`/api/system/routes` 缓存键含扩展点注册表修订号；`RuntimePluginRouteMiddleware` 位于 `ApiLoggingMiddleware` 后、`EndMiddleware` 前 |

## 八、前端页面配套（`xadmin-client/src/extensions/`）

插件后端接口就绪后，前端页落在宿主 `src/extensions/<module>/`（已被动态路由 glob 覆盖，**无需改路由文件**，不污染 `src/views/`）。活样本 `src/extensions/demo-plugin/` + 插件种子，最小三件——

1. 页面组件 `extensions/<module>/index.vue`：`defineOptions({ name })` 是路由匹配键，须与菜单种子 `name`、权限点 `<动作>:<组件名>` 后缀一致；列表页用 `RePlusPage`，列 / 表单 / 按钮来自 `search-columns`/`search-fields` 元数据。
2. 插件种子 `xadmin_demo_plugin/seeds/menu.json`：页面菜单（`menu_type=1`、`component="extensions/<module>/index"`）+ 权限点（`menu_type=2`）；写入 `XADMIN_APPS` 后 `load_init_json` 自动收集，未装插件不残留菜单。
3. 断链守护：`pnpm check:menu-components` 校验插件种子引用的页面文件存在（含 `examples/plugins/*/*/seeds/`）。

runtime 扩展（免宿主构建）用独立工具包 `@xadmin-io/cli` 的 `xadmin-ext <source-dir> --out <out-dir> [--version x.y.z] [--minify] [--sign-key <pem>] [--key-id <id>] [--json]`（宿主 `pnpm build:runtime-extension` 兼容转发）构建（输出 `xadmin.extension.json`/`entry.js`/`style.css`/`locales/*.json`，可 Ed25519 签名），再经 `xadmin extension verify <built-dir>`/`install <built-dir>` 校验并托管到 `<BASE_DIR>/extensions/`（`list`/`remove` 管理；`xadmin extension pack` 打 zip 供 `publish` 上传；`pages` 支持热重载与卸载回退），或经 `xadmin package build --frontend-dir <built-dir>` 打入统一归档（内层清单同样须签名，`runtime install/upgrade` 安装）；最终落 `<extensions_dir>/<id>/<version>/`。工作区用 `xadmin dev init`/`dev up`（默认不隔离库会告警，`--isolated-db`/`--container`）/ `dev clean`；`xadmin dev` 默认 `--policy dev`，交付前用 `--policy strict` 自检（差异见 `strict_warnings`）。`xadmin distro` 仅锁与离线介质生产端（`plan/build/verify/export/inspect`；输出已存在 `421`、锁漂移 `438`、`export` 只打包锁内制品），无 apply / install 消费端，锁与运行期模块覆盖不对账。`@xadmin-io/sdk` 独立包提供 `pnpm build:sdk:bundle`（`dist-bundle/` 的 `index.js` + `style.css` + 自包含 `index.d.ts`）、`pnpm verify:sdk:package` 与 `pnpm publish:sdk`（默认 dry-run；`--publish` 需 `NPM_TOKEN`/`NODE_AUTH_TOKEN` 与 registry / 包名归属确认；`--registry` 须为 `http://`/`https://` 完整 URL、尾斜杠自动补齐，非法解析阶段报错退出码 2 并输出单个 JSON；离线端到端见 `sdkPublishE2e.spec.ts`）。接线见 `xadmin-client/src/extensions/README.md` 与 `xadmin-client/packages/xadmin-sdk/README.md`。

## 九、参考

- 契约面与白名单：`packages/xadmin-common/common/contracts.py`
- 模块声明 / 解析 / 裁剪：`packages/xadmin-common/common/core/modules/`
- 装配链：`server/settings/apps.py`、`common/apps.py`、`server/urls.py`、`server/asgi.py`
- 可运行样本与守卫测试：`examples/plugins/xadmin-demo-plugin`、`examples/plugins/xadmin-runtime-plugin`、
  `examples/plugin-templates/`（标准模板样例）、`tests/integration/plugins/test_plugin_demo.py`
- 相关文档：[插件三步接入指南](plugin-quickstart.md)、[插件运行时框架架构](../architecture/plugin-framework.md)、
  [插件 API 参考](plugin-api-reference.md)、[CLI 与 HTTP 管理端点参考](plugin-api-reference-cli.md)、
  [前端 SDK API 参考](plugin-api-reference-frontend.md)、[15 分钟插件](plugin-15min.md)、[二开速查](secondary-dev-quickref.md)、
  [模块化与功能裁剪](../architecture/模块化与功能裁剪.md)、[内核发包与宿主接线](../architecture/kernel-package.md)
