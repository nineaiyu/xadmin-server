# Plugin Template Widget

由 `python manage.py xadmin package create plugin-template-widget --template widget` 生成的前端扩展骨架
（`xadmin-client/src/extensions/plugin-template-widget/`：`defineExtension` 贡献 + 组件 + 词条 + 样式 + README）
以及最小后端清单包（`xadmin.json`，无 Django app）。

| 模板 | 信任模型 | 启用命令 | 是否需要重启 |
| --- | --- | --- | --- |
| 省略（默认）/ `backend` | 宿主源码 Django app（`backend` 另含 `plugin.py`） | `python manage.py xadmin package install <插件目录>` | 需要重启 |
| `fullstack` | 宿主源码 Django app + runtime 插件（两者，二选一） | 路线 A：`package install`；路线 B：`package build` + `runtime install --enable` | 路线 A 需重启；路线 B 热加载 |
| `fullstack-runtime` | runtime 插件（`--with-demo-model` 时另含 Django app） | `package build` + `runtime install --enable`（带模型时再 `package install`） | 默认否；带模型需重启 |
| `adapter` | 宿主源码 Django app（`apps.py::ready()` 登记） | `python manage.py xadmin package install <插件目录>` | 需要重启 |
| `widget` | 前端扩展（bundled，随宿主前端构建；附最小清单包） | `cd xadmin-client && pnpm dev`（或 `pnpm build`） | 重新构建宿主前端 |

说明：清单 `permissions` / `sandbox` 只约束 runtime `plugin.py` 通道；宿主源码 Django app 以宿主 app 全权限运行。

## 一、上手三步

```bash
# 1. 校验清单（最小后端清单包可直接 validate / build / install）
python manage.py xadmin package validate <插件目录> --deep --json

# 2. 本地调试清单加载结果
python manage.py xadmin dev <插件目录> --once --json

# 3. 接入宿主前端（pnpm dev 或 pnpm build）
cd xadmin-client && pnpm dev
```

前端扩展目录已按约定放在 `xadmin-client/src/extensions/plugin-template-widget/`：`defineExtension` 的
`id` 与目录一致，`locales/{zh-CN,en}.yaml` 顶层键为 `pluginTemplateWidget`（zh/en 对称）。
清单中的 `permissions` / `sandbox` 只对 runtime `plugin.py` 通道生效（本模板为宿主前端 bundled 扩展，
不生成 `plugin.py`）；如后续改为运行时插件，生产严格模式需满足隔离前提（`bwrap` / `XADMIN_PLUGIN_WORKER_WRAPPER`
或管理员 `xadmin package inprocess-opt-in <id>`）并按需 `xadmin package grant` 授权。
彻底移除统一走 `python manage.py xadmin package remove <package_id> --confirm <package_id>`（保留数据，按提示重启）。
