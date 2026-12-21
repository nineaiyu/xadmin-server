# xadmin 插件标准模板（脚手架产物样例）

本目录是由宿主内置脚手架 `xadmin package create --template <type>` 生成的**四套标准插件模板**，
与生成器保持同源，可直接复制改名使用，也可作为二次开发时的结构参考。

> 正式开发新插件时建议直接用命令生成，参数与产物和这里完全一致，避免手工拷贝遗漏清单字段。
> 四套样例由 `tests/unit/devtools/test_xadmin_package_examples.py` 与生成器 `package_artifacts()`
> 逐文件比对守护（改生成器必须用 `python manage.py xadmin package create ... --path ... --force` 重新生成）。

## 一、模板矩阵

| 模板目录 | 对应命令 | 信任模型 | 启用命令 | 是否需要重启 | 后端产物 | 前端产物 |
| --- | --- | --- | --- | --- | --- | --- |
| [`fullstack/`](./fullstack) | `xadmin package create my-plugin --template fullstack --with-demo-model` | 宿主源码 Django app + runtime 插件（两者，二选一） | 路线 A：`xadmin plugin install <插件目录> --server-dir . --client-dir ../xadmin-client`（或 `package install`）；路线 B：`package build` + `runtime install --enable` | A 需重启；B 热加载 | `xadmin.json`（含 `modules` 声明）、`apps.py`/`config.py`、`plugin.py` 运行时入口、示例 CRUD（models/serializers/views/urls/migration）、`seeds/`、冒烟测试 | 包根 `frontend/`：`index.vue` + `utils/api.ts` + `utils/hook.tsx` + `locales/`（安装后复制到客户端 `src/extensions/<dir>/`） |
| [`backend/`](./backend) | `xadmin package create my-plugin --template backend` | 宿主源码 Django app（另含 `plugin.py` 运行时入口） | `python manage.py xadmin package install <插件目录>` | 需要重启 | `xadmin.json`（含 `modules` 声明）、`plugin.py`、`apps.py`/`config.py`、空模型源码骨架、`seeds/`、冒烟测试 | 无 |
| [`adapter/`](./adapter) | `xadmin package create my-plugin --template adapter` | 宿主源码 Django app（`apps.py::ready()` 登记，不走运行时） | `python manage.py xadmin package install <插件目录>` | 需要重启 | `xadmin.json`、`adapter.py`（自定义扩展点定义与贡献示例）、`apps.py`、冒烟测试 | 无 |
| [`widget/`](./widget) | `xadmin package create my-plugin --template widget` | 前端扩展（bundled，随宿主前端构建；附最小清单包） | `cd xadmin-client && pnpm dev`（或 `pnpm build`） | 重新构建宿主前端 | 最小清单包（无 Django app，用于 validate / build / install） | `src/extensions/<dir>/index.ts` + `Widget.vue` + `style.css` + `locales/` + README |

`permissions` / `sandbox` 只约束 runtime `plugin.py` 通道；宿主源码 Django app 以宿主 app 全权限运行。
`fullstack-runtime` 模板（不依赖宿主前端仓）的完整说明见 `python manage.py xadmin package create <name> --help`
与 `docs/guide/plugin-quickstart.md`。

### 目录结构约定

- 每个模板的后端分发包根目录即模板目录（含 `pyproject.toml`、`README.md` 与包目录 `plugin_template_*/*`）。
- `fullstack` 的前端源码直接位于包根 `frontend/`（`index.vue` / `utils/` / `locales/`），随源码插件包分发；
  执行 `python manage.py xadmin plugin install <插件目录> --server-dir . --client-dir ../xadmin-client`
  后复制到宿主客户端 `xadmin-client/src/extensions/<dir>/`。
- `widget` 为宿主前端 bundled 扩展模板，仍需要前端仓根（见下方说明）。
- `fullstack-runtime` 的独立前端源码在包根 `frontend/`（`xadmin.extension.json` / `entry.ts` / `style.css` /
  `locales/`），由 `xadmin-ext` 构建后随 `.xadminpkg` 安装。

## 二、用内置脚手架重新生成

在 `xadmin-server` 目录执行（推荐用 `--dry-run --json` 先行查看产物）：

```bash
# 1) 全栈（后端 CRUD + 包内前端源码；--with-demo-model 带示例模型与菜单/权限种子）
python manage.py xadmin package create my-notes --template fullstack --with-demo-model \
  --path plugins/my-notes --json

# 2) 仅后端运行时入口
python manage.py xadmin package create my-notes --template backend --path plugins/my-notes --json

# 3) 能力适配器
python manage.py xadmin package create my-notes --template adapter --path plugins/my-notes --json

# 4) 前端扩展组件（需前端仓根；缺前端根会明确报错）
python manage.py xadmin package create my-notes --template widget \
  --frontend-root ../xadmin-client --path plugins/my-notes --json
```

常用参数：`--with-demo-model` 生成示例模型 CRUD 与 5 个标准动作权限点；`--no-frontend` 关闭前端页；
`--host` 写宿主版本区间（省略时按当前宿主版本推导为 `>=主.次,<下一主版本`）；`--force` 覆盖同名文件；`--dry-run` 仅打印产物清单。
`--trusted-inprocess`（等价环境变量 `XADMIN_PACKAGE_TRUSTED_INPROCESS=1`）生成 inprocess 契约模板（默认 subprocess）。

## 三、生成后自检与接入

```bash
# 1) 清单校验（0 problems 后再继续）
python manage.py xadmin package validate <插件目录> --json

# 2) 本地调试：校验 → 加载 → 启用 → 输出状态 / 扩展点 / 服务 / health
python manage.py xadmin dev <插件目录> --once --json

# 3) 安装 / 托管启用
python manage.py xadmin package install <插件目录>          # Django app 型插件（写 XADMIN_APPS、迁移、种子）
python manage.py xadmin runtime install <archive.xadminpkg> --enable   # 运行时插件（热加载，无需重启主进程）
# 或先打包再分发：
python manage.py xadmin package build <插件目录> --output my-plugin.xadminpkg --json
```

## 四、模板默认约定

- 清单使用 schemaVersion 2，`permissions` 按最小权限声明：
  `backend`/`fullstack` 默认（subprocess）为 `extension.register` / `event.subscribe`
  （`--trusted-inprocess` 额外含 `service.register`）；`widget` / `fullstack-runtime` 为 `extension.register`；
  `adapter` 只走宿主源码 Django app 通道，不声明 `permissions` / `sandbox`。
- `sandbox` 默认 `{"mode": "subprocess", "timeoutMs": 5000, "maxConcurrency": 4}`（安全默认）；
  生产严格模式下第三方 subprocess 需宿主实测生效的 OS 隔离（`bwrap` / `XADMIN_PLUGIN_WORKER_WRAPPER`），
  或管理员逐包 `xadmin package inprocess-opt-in <id>`；仅 `--trusted-inprocess` 生成 `inprocess` 版本。
- 宿主源码 Django app 以宿主 app 全权限运行，`permissions` / `sandbox` 只约束 runtime `plugin.py` 通道。
- 运行时入口 `plugin.py`（subprocess 版）经 `import xadmin_host` 调受控宿主 API；
  inprocess 版提供 `register(ctx)` 与 `on_load/on_enable/on_disable/on_unload` 回调。
- 权限点是数据：新增 action 后同步 `seeds/menu.json` 与 `seeds/menumeta.json`，并执行
  `python manage.py sync_menu_permissions --dry-run` 确认缺口为 0。
- 彻底移除统一走 `python manage.py xadmin package remove <package_id> --confirm <package_id>`（保留数据）。

更多说明见：
[plugin-quickstart.md](../../docs/guide/plugin-quickstart.md) ·
[plugin-api-reference.md](../../docs/guide/plugin-api-reference.md) ·
[plugin-framework.md](../../docs/architecture/plugin-framework.md)。
