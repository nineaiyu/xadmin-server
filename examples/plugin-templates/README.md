# xadmin 插件标准模板（脚手架产物样例）

本目录是由宿主内置脚手架 `xadmin package create --template <type>` 生成的**四套标准插件模板**，
与生成器保持同源，可直接复制改名使用，也可作为二次开发时的结构参考。

> 正式开发新插件时建议直接用命令生成，参数与产物和这里完全一致，避免手工拷贝遗漏清单字段。

## 一、模板矩阵

| 模板目录 | 对应命令 | 适用场景 | 后端产物 | 前端产物 |
| --- | --- | --- | --- | --- |
| [`fullstack/`](./fullstack) | `xadmin package create my-plugin --template fullstack --with-demo-model` | 需要「后端 CRUD + 前端页面」的完整插件（本样例带示例模型 `PluginNote`） | `xadmin.json`（含 `modules` 声明）、`apps.py`/`config.py`、`plugin.py` 运行时入口、示例 CRUD（models/serializers/views/urls/migration）、`seeds/`、冒烟测试 | `src/extensions/<dir>/index.vue` + `utils/api.ts` + `utils/hook.tsx` + `locales/` |
| [`backend/`](./backend) | `xadmin package create my-plugin --template backend` | 仅后端 / 纯运行时插件（最小权限与沙箱声明、`plugin.py` 生命周期回调） | `xadmin.json`（含 `modules` 声明）、`plugin.py`、`apps.py`/`config.py`、空模型源码骨架、`seeds/`、冒烟测试 | 无 |
| [`adapter/`](./adapter) | `xadmin package create my-plugin --template adapter` | 能力适配器 / SPI 贡献（无路由与模型） | `xadmin.json`、`adapter.py`（`register_capability` 示例）、`apps.py`、冒烟测试 | 无 |
| [`widget/`](./widget) | `xadmin package create my-plugin --template widget` | 轻量前端扩展（`defineExtension` 贡献） | 最小清单包（无 Django app，用于 validate / build / install） | `src/extensions/<dir>/index.ts` + `Widget.vue` + `style.css` + `locales/` + README |

### 目录结构约定

- 每个模板的后端分发包根目录即模板目录（含 `pyproject.toml`、`README.md` 与包目录 `plugin_template_*/*`）。
- 含前端的模板（`fullstack` / `widget`）额外附带一份前端源码镜像，位于：
  `frontend/xadmin-client/src/extensions/<dir>/`。
  真实接入时把该目录复制到宿主客户端 `xadmin-client/src/extensions/<dir>/`（或在生成时直接把
  `--frontend-root ../xadmin-client` 指向真实前端仓），或在模板目录直接执行 `pnpm dev` 预览前先完成复制。

## 二、用内置脚手架重新生成

在 `xadmin-server` 目录执行（推荐用 `--dry-run --json` 先行查看产物）：

```bash
# 1) 全栈（后端 CRUD + 前端扩展页；--with-demo-model 带示例模型与菜单/权限种子）
python manage.py xadmin package create my-notes --template fullstack --with-demo-model \
  --frontend-root ../xadmin-client --path plugins/my-notes --json

# 2) 仅后端运行时入口
python manage.py xadmin package create my-notes --template backend --path plugins/my-notes --json

# 3) 能力适配器
python manage.py xadmin package create my-notes --template adapter --path plugins/my-notes --json

# 4) 前端扩展组件（需前端仓根；缺前端根会明确报错）
python manage.py xadmin package create my-notes --template widget \
  --frontend-root ../xadmin-client --path plugins/my-notes --json
```

常用参数：`--with-demo-model` 生成示例模型 CRUD 与 5 个标准动作权限点；`--no-frontend` 关闭前端页；
`--host` 写宿主版本区间（默认 `>=6.0,<7`）；`--force` 覆盖同名文件；`--dry-run` 仅打印产物清单。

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

- 清单使用 schemaVersion 2，`permissions` 按最小权限声明
  （`fullstack`/`backend`：`service.register` / `extension.register` / `event.subscribe`；
  `adapter`：`capability.register` / `extension.register`；`widget`：`extension.register`），
  `sandbox` 默认 `{"mode": "inprocess", "timeoutMs": 5000, "maxConcurrency": 4}`。
- 运行时入口 `plugin.py` 提供 `register(ctx)` 与 `on_load/on_enable/on_disable/on_unload` 回调；
  需要硬隔离/可强杀超时的插件可在清单把 `sandbox.mode` 改为 `subprocess`（子进程模式仅支持回调，
  不能使用 `register(ctx)` 注册宿主扩展点）。
- 权限点是数据：新增 action 后同步 `seeds/menu.json` 与 `seeds/menumeta.json`，并执行
  `python manage.py sync_menu_permissions --dry-run` 确认缺口为 0。

更多说明见：
[plugin-quickstart.md](../../docs/guide/plugin-quickstart.md) ·
[plugin-api-reference.md](../../docs/guide/plugin-api-reference.md) ·
[plugin-framework.md](../../docs/architecture/plugin-framework.md)。
