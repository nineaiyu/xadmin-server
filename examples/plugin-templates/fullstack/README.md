# Plugin Template Fullstack

由 `python manage.py xadmin package create plugin-template-fullstack --template fullstack` 生成的 xadmin 插件骨架：
v2 统一包清单（`xadmin.json`）+ 运行时入口 `plugin.py`（`register` / `on_load` / `on_enable` /
`on_disable` / `on_unload`）+ 最小模块 / 种子 / 测试。

## 一、上手三步

```bash
# 1. 清单校验（宿主工程 xadmin-server 目录内）
python manage.py xadmin package validate <插件目录> --json

# 2. 本地调试：校验 → 独立 PluginRuntimeManager 加载 → 输出状态 / 扩展点 / 服务 / health
python manage.py xadmin dev <插件目录> --once --json

# 3. 托管启用：运行时根目录下启用（或先安装 .xadminpkg）
python manage.py xadmin runtime enable plugin_template_fullstack --dir <运行时根目录>
```

托管形态：把插件目录放到运行时根目录（默认 `<PROJECT_DIR>/plugins_runtime` 或
`XADMIN_PLUGIN_RUNTIME_DIR`），再执行 `xadmin runtime list` / `enable plugin_template_fullstack`；
`xadmin package install <插件目录>` 可完成可编辑安装、写 `XADMIN_APPS`、迁移与种子装载。

## 二、约定与边界

- 清单 `permissions` 声明最小权限（`service.register` / `extension.register` / `event.subscribe`），
  `sandbox` 声明默认执行策略（inprocess / 5000ms / 4 并发）；插件内受控注册面会自动校验权限。
- 插件从 `common.plugin_sdk`（或 `xadmin.sdk`）导入稳定面，不依赖宿主内部实现路径。
- 权限点是数据：新增 action 后同步 `seeds/menu.json` / `seeds/menumeta.json`，再跑
  `python manage.py sync_menu_permissions --dry-run` 确认「缺口 0 条」。
- 停用 / 卸载默认保留数据；静默移除目录由运行时宿主在下次同步时从管理器移除。
