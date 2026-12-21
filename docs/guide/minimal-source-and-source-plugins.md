# 最小核心源码与源码插件安装（开发期）

> 目标：提供只含内核 + 运行底座的最小源码树；其余功能以**源码插件包**按需安装到
> `xadmin-server/plugins/<id>/` 与 `xadmin-client/src/extensions/<ext>/`，支持直接二次开发。
> 源码插件是受信开发期代码（宿主 Django app 权限，需重启后端 / 重建或 `dev` 前端），
> **不替代** `.xadminpkg` 运行时插件的签名 / 沙箱 / 热加载通道。

## 一、最小核心源码导出

在主仓 `xadmin-server/` 根执行：

```bash
python scripts/export_minimal_source.py --out ./xadmin-minimal --force --json
```

产物为 `xadmin-minimal/xadmin-server/` 与 `xadmin-minimal/xadmin-client/`：

- server：core 7 模块所在核心 root app（`identity`/`system`/`file`/`audit`/`task`/`settings`/`notifications`）、
  核心包（`common` / `devtools` / `cli` / `io` / `auth-extras`）、精简 `pyproject.toml` 与最小配置
  （默认开发配置 `DEBUG: true` / `ALLOWED_HOSTS: ["*"]`、`MODULE_PRESET: core`、
  `MODULE_ENABLE: [plugin_runtime]`、显式 `PACKAGE_DISABLE` 10 个可选官方包、`XADMIN_APPS: []`）；
  正式部署前改为 `DEBUG: false` 并配置 `ALLOWED_HOSTS` / `SECRET_KEY`；被摘出的官方包仅保留剥离前端声明的 `xadmin.json` 存根；
- client：宿主壳、核心页面 / 组件 / API / 构建与门禁脚本；剔除可选模块归属文件与 `src/extensions/`
  插件源码，并按最小服务端清单重新生成 `src/modules/manifest.json`；
- 顶层 `README-MINIMAL.md` 给出安装与初始化命令。

`ldap` / `ops_monitor` / `datamask` 已迁为官方源码插件包（`packages/xadmin-ldap` / `xadmin-ops` /
`xadmin-datamask`），模型、迁移、种子与前端全部归包：`LdapUserBinding`（`ldap_ldapuserbinding`）、
`Monitor` / `MonitorAlert`（`ops_monitor_monitor` / `ops_monitor_monitoralert`）、`DataMaskRule`
（`datamask_datamaskrule`）。核心只保留 `identity` 绑定判定 helper、`audit` 脱敏纯函数与
`common.contracts` 契约消费（摘包时显式空实现降级）；6.0 大版本不兼容旧表名/旧数据，详见
[ADR-113](../adr/ADR-113-source-plugin-model-ownership.md)。标准模块现仅 `task_center`（`task`）/
`plugin_runtime`（`devtools`）等留在核心源码；`demo` 仍不迁。

## 二、源码插件包规范

```text
<plugin-root>/
  pyproject.toml                 # [project].name + xadmin.packages entry point
  <package_id>/xadmin.json       # schemaVersion 2 清单（id / version / kind / modules / seeds / frontend）
  <package_id>/...               # Django app 源码、migrations、seeds、tests
  frontend/                      # 可选：bundled 源码前端（安装到 client/src/extensions/<ext>/）
```

- `xadmin package create <name> --template fullstack` 生成上述自包含布局（前端直接落包根 `frontend/`，
  不再要求 `--frontend-root`）；`widget` 仍直接写宿主前端仓，`fullstack-runtime` 保持独立 runtime 前端产物形态。
- 第三方插件安装到 `server/plugins/<package_id>/`；官方包（`kind="official"` 且存在 `pyproject.toml`
  project name，如 `xadmin-market`）还原到 `server/packages/<dist-name>/`，由官方清单自动装配（不写 `XADMIN_APPS`）。
- 前端目标目录由 `xadmin.json` 的 `frontend.extensions`（缺省 `package_id`）决定。

## 三、`xadmin plugin` 安装器

```bash
# 安装（目录 / .zip / .tar.gz / .tgz / .tar / git URL）
python manage.py xadmin plugin install <target> \
  --server-dir ../xadmin-server --client-dir ../xadmin-client \
  [--ref <branch|tag|commit>] [--dry-run] [--force] \
  [--skip-migrate] [--skip-seeds] [--no-enable] [--restart] [--json]

python manage.py xadmin plugin list [--server-dir PATH] [--json]
python manage.py xadmin plugin remove <id> --confirm <id> \
  [--server-dir PATH] [--client-dir PATH] [--dry-run] [--force] [--json]
```

执行流程：

1. 来源解析：目录校验 `xadmin.json`/`pyproject.toml`；压缩包按 `archive_safety` 限额与路径安全解包
   （拒绝 `..`/绝对路径/符号链接/超限）；git 仓库 `git clone --depth 1`（可 `--ref`，不支持 ref 时回退 fetch）。
2. 清单校验：`load_package_manifest` + `validate_package_manifest`（宿主版本取目标 server `server/const.py`）。
3. 文件落位（staging 复制 + 旧目录备份 + 原子替换）：
   - 后端：第三方 → `<server>/plugins/<id>/`；官方包 → `<server>/packages/<dist>/`（可覆盖仅含
     `xadmin.json` 的最小核心存根；工作区存在且不在台账中需 `--force`）；
   - 前端：包根 `frontend/` → `<client>/src/extensions/<ext>/`。
4. 配置：文本级更新 `config.yml`（保留注释并 YAML 复验）：`MODULE_ENABLE` 启用插件模块、
   `MODULE_DISABLE` 移除；官方包从 `PACKAGE_DISABLE` 移除（`PACKAGE_PROFILE` 仍摘除该包时报错提示改用显式列表）。
5. 后端落库：在目标 server 目录执行 `manage.py xadmin package install <dest> --json`（第三方包正常写
   `XADMIN_APPS` 并可首次子进程续跑；官方包自动带 `--no-enable`），完成 editable 安装 / migrate /
   `load_init_json` + 权限缺口扫描 / `doctor --plugin`；失败回滚已复制的目录与配置。
6. 台账：`<server>/plugins/.xadmin-plugins.json` 记录 id / version / kind / source / 后端与前端相对路径 /
   apps / modules / 文件 sha256；重复安装时检测本地修改（需 `--force`）。
7. 重启：默认只输出重启提示；`--restart` 执行 `XADMIN_PLUGIN_RESTART_CMD` 或默认
   `docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy`。
   前端开发栈 `cd xadmin-client && pnpm dev` 会直接加载 `src/extensions/<ext>/`。

`remove` 校验 `--confirm <id>`，将后端/前端目录移入 `<server>/plugins/.xadmin-backups/` 备份区，
移除 `XADMIN_APPS` / `MODULE_ENABLE` 项；官方包写回仅含 `xadmin.json` 的存根并加入 `PACKAGE_DISABLE`；
数据库表与数据保留。

## 四、官方插件源码归档

全仓开发时官方功能前端主副本位于 `xadmin-client/src/extensions/<ext>/`。已迁移前端的官方功能
（`plugin_market` pilot + `ai`/`approval`/`message`/`dataset`/`open_platform`/`ldap`/`ops_monitor`/`datamask`）：

| 官方包 | app / 扩展目录 | 前端归属 |
|---|---|---|
| `packages/xadmin-market`（pilot） | `plugin_market` / `src/extensions/plugin_market/` | 插件市场页面与 API |
| `packages/xadmin-ai` | `ai` / `src/extensions/ai/` | AI 控制台、知识库、MCP |
| `packages/xadmin-approval` | `approval` / `src/extensions/approval/` | 审批与审批流页面 |
| `packages/xadmin-chat` | `message` / `src/extensions/message/` | 聊天室 |
| `packages/xadmin-dataset` | `dataset` / `src/extensions/dataset/` | 数据分析、仪表盘、动态表单 |
| `packages/xadmin-open-platform` | `open_platform` / `src/extensions/open_platform/` | 开放平台、订阅/投递/Webhook、OAuth 授权页 |
| `packages/xadmin-ldap` | `ldap` / `src/extensions/ldap/` | LDAP/AD 目录设置页与同步状态 |
| `packages/xadmin-ops` | `ops_monitor` / `src/extensions/ops_monitor/` | 运维监控面板（模块 id 仍为 `ops`） |
| `packages/xadmin-datamask` | `datamask` / `src/extensions/datamask/` | 数据脱敏规则管理页 |

- 扩展目录布局：页面保持迁移前 `views/` 相对路径（如 `integration/ai/**`、`approval/**`、
  `chat/**`、`analysis/**`、`dashboard/**`、`form/**`、`integration/{api-app,subscription,delivery,webhook}/**`、
  `oauth/{authorize.vue,routes.ts}`），API 保留原 `src/api/` 相对路径（如 `api/ai/knowledge.ts`、
  `api/approval/approvalRule.ts`、`api/chat/index.ts`、`api/dataset/datasets.ts`、`api/task/webhook.ts`），
  词条在 `locales/`；菜单种子 `component` 写 `extensions/<ext>/<inner>`，与 URL 比较时忽略
  `extensions/<ext>/` 前缀。
- `integrations` 包无前端扩展；`demo` 与其余标准模块（`plugin_runtime`/`task_center`）暂不迁移，
  仍留宿主 `src/views/` 与 `src/modules/`。
- 归档脚本适用于所有官方源码插件包：`xadmin.json` 的 `frontend.extensions` 决定从
  `xadmin-client/src/extensions/<ext>/` 拷贝到归档 `frontend/`（如 `packages/xadmin-chat` → `message`、
  `packages/xadmin-dataset` → `dataset`），直接替换 `--package packages/xadmin-<dist>` 即可。

构建可分发源码插件归档：

```bash
python scripts/build_plugin_source.py \
  --package packages/xadmin-market \
  --output /tmp/xadmin-market-src.zip \
  --client-dir ../xadmin-client --force --json
```

归档根含 `pyproject.toml`、`plugin_market/`、`frontend/`（`src/extensions/<ext>/` 拷贝），并写
`<output>.sha256` 旁路文件；输出 `.tar.gz`/`.tgz` 时生成确定性 tar.gz。最小核心用户执行
`xadmin plugin install /tmp/xadmin-market-src.zip --server-dir . --client-dir ../xadmin-client` 即可安装。

批量构建全部 10 个可选官方源码插件包（`PACKAGE_PROFILES["minimal"]` + `PACKAGE_SPECS` 派生）：

```bash
python scripts/build_official_plugin_sources.py \
  --output-dir /tmp/xadmin-official-plugin-sources \
  --client-dir ../xadmin-client --format zip --force --json
```

输出目录布局：`index.json` 汇总 10 个包的 `package_id` / `version` / `dist` / `app` / `frontend` /
`sha256` / `path` 与构建信息（无时间戳，可重复）；每包归档与 `.sha256` 位于
`<dist>/<dist>-src.zip`（或 `.tar.gz`）；`integrations` 无前端扩展正常出包；非空输出目录需 `--force`，
失败先写 staging 不污染旧输出。CI 可手动触发
`xadmin-server/.github/workflows/build-official-plugin-sources.yml` 下载同一批归档 artifact（不创建 Release / tag）。

## 五、安装闭环验证

在已按说明配置隔离数据库 / Redis 并完成 `uv sync --all-groups` 的最小核心目录上，用
`export_minimal_source.py` 导出 + `build_official_plugin_sources.py` 出包后，可重复执行：

```bash
uv run python scripts/verify_minimal_source_install.py \
  --minimal-dir /tmp/xadmin-minimal \
  --archives-dir /tmp/xadmin-official-plugin-sources --json
```

脚本按依赖闭包依次真实安装全部可选官方包并校验后端 / 前端落位、`config.yml` 启用项与安装台账，
再对 `--remove-package`（默认 `ldap`）执行 remove → 清单存根 / 配置 / 前端 / 台账校验 → reinstall；
真实环境还覆盖目录、zip/tar.gz、本地 git（含 `file://`）来源与本地修改冲突检测（`--force` 覆盖）。
首次安装官方包时，子进程先将落位目录前置到 `PYTHONPATH`，避免官方包尚未 editable 安装即进入
`INSTALLED_APPS` 导致 Django 启动导入失败；有 `migrations/0001_initial.py` 的包（如 `ldap` /
`ops_monitor` / `datamask`）在 `xadmin package install` 中执行 migrate 建表，无自有迁移的包按
`migrations` 目录自动跳过 migrate。

所有已迁移的官方 bundled 源码扩展目录带 `xadmin-client/src/extensions/<ext>/.xadmin-source-plugin.json`
标记（含 `schemaVersion` / `package_id` / `kind: "official"` / `hostImports: true`），允许
`xadmin-client` 的扩展边界门禁与 server `package_locale_check` 放行宿主 `@/` 内部导入（编译期受信源码）；
第三方源码插件仍遵循 `@xadmin-io/sdk` 边界。
