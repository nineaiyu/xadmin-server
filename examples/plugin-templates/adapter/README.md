# Plugin Template Adapter

由 `python manage.py xadmin package create plugin-template-adapter --template adapter` 生成的宿主源码适配器骨架：
v2 统一包清单（`xadmin.json`）+ 扩展点定义与贡献示例 `adapter.py`（自定义扩展点）+
`apps.py::ready()` 装配登记；不含路由与模型产物，不生成 `plugin.py`。

| 模板 | 信任模型 | 启用命令 | 是否需要重启 |
| --- | --- | --- | --- |
| 省略（默认）/ `backend` | 宿主源码 Django app（`backend` 另含 `plugin.py`） | `python manage.py xadmin package install <插件目录>` | 需要重启 |
| `fullstack` | 宿主源码 Django app + runtime 插件（两者，二选一） | 路线 A：`package install`；路线 B：`package build` + `runtime install --enable` | 路线 A 需重启；路线 B 热加载 |
| `fullstack-runtime` | runtime 插件（`--with-demo-model` 时另含 Django app） | `package build` + `runtime install --enable`（带模型时再 `package install`） | 默认否；带模型需重启 |
| `adapter` | 宿主源码 Django app（`apps.py::ready()` 登记） | `python manage.py xadmin package install <插件目录>` | 需要重启 |
| `widget` | 前端扩展（bundled，随宿主前端构建；附最小清单包） | `cd xadmin-client && pnpm dev`（或 `pnpm build`） | 重新构建宿主前端 |

说明：清单 `permissions` / `sandbox` 只约束 runtime `plugin.py` 通道；宿主源码 Django app 以宿主 app 全权限运行。

## 一、安装与启用（宿主源码 Django app）

```bash
# 1. 清单校验（宿主工程 xadmin-server 目录内）
python manage.py xadmin package validate <插件目录> --deep --json

# 2. 本地调试：按 v2 清单加载并观测（无 plugin.py 时为声明式插件）
python manage.py xadmin dev <插件目录> --once --json

# 3. 安装 / 启用
python manage.py xadmin package install <插件目录> --dry-run
python manage.py xadmin package install <插件目录>
# 结束后按输出提示重启进程（装配期读取 XADMIN_APPS / ready() 登记随之生效）
```

## 二、约定

- 本模板只走宿主源码 Django app 通道（`apps.py::ready()` 定义扩展点并登记贡献，宿主全权限），
  清单不声明 `permissions` / `sandbox`（这两项只对 runtime `plugin.py` 通道生效）；
  若后续增加 `plugin.py` 走运行时，再按需补清单 `permissions` 与 `sandbox`。
- `adapter.py` 的 `register_adapter()` 幂等定义示例扩展点 `<包名>.adapter` 并登记贡献 `<包名>.adapter`；
  需要更多扩展点时直接用 `ctx.register_extension` / `hub.register` 向标准或自定义扩展点贡献，权限作用域内 runtime 通道可用。
- 彻底移除统一走 `python manage.py xadmin package remove <package_id> --confirm <package_id>`（保留数据，按提示重启）。
