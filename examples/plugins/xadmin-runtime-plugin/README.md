# xadmin 运行时插件示例（xadmin-runtime-plugin）

一个最小可运行的**运行时插件**（进程内托管）：单目录 `xadmin.json` + `plugin.py`，
演示服务注册、标准扩展点贡献、领域事件订阅与热重载。

| 能力 | 落点 |
| --- | --- |
| 运行时入口 | `plugin.py`：`register(ctx)` + `on_load` / `on_enable` / `on_disable` / `on_unload` |
| 服务注册 | `xadmin_runtime_plugin.greeter`（返回问候语）与 `xadmin_runtime_plugin.ping` |
| 标准扩展点贡献 | `core.search.provider` → `xadmin_runtime_plugin.search` |
| 事件订阅 | `core.plugin.lifecycle`（领域事件） |
| 可热更新演示值 | `plugin.py` 的 `GREETING`（修改后 `reload` 立即生效） |

## 三步上手

```bash
# 1. 清单校验（宿主工程 xadmin-server 目录内）
python manage.py xadmin package validate examples/plugins/xadmin-runtime-plugin --json

# 2. 本地调试：校验 → 独立 PluginRuntimeManager 加载 → 输出状态 / 扩展点 / 服务 / health
python manage.py xadmin dev examples/plugins/xadmin-runtime-plugin --once --json
python manage.py xadmin dev examples/plugins/xadmin-runtime-plugin --json   # 监听变化自动热重载（JSONL）

# 3. 托管启用（运行时根目录默认 plugins_runtime，可用 --dir 或 XADMIN_PLUGIN_RUNTIME_DIR 指定）
mkdir -p /tmp/xadmin-runtime && cp -R examples/plugins/xadmin-runtime-plugin /tmp/xadmin-runtime/
python manage.py xadmin runtime enable xadmin_runtime_plugin --dir /tmp/xadmin-runtime --json
python manage.py xadmin runtime status xadmin_runtime_plugin --dir /tmp/xadmin-runtime --json
python manage.py xadmin runtime disable xadmin_runtime_plugin --dir /tmp/xadmin-runtime --json
```

离线包分发：`xadmin package build examples/plugins/xadmin-runtime-plugin --output /tmp/xadmin_runtime_plugin.xadminpkg`
后可用 `xadmin runtime install /tmp/xadmin_runtime_plugin.xadminpkg --dir /tmp/xadmin-runtime --enable --json`，
`xadmin runtime upgrade ...` 保留启用状态并触发热重载。

## 约定

- 清单声明最小权限 `service.register` / `extension.register` / `event.subscribe` 与默认沙箱声明
  （inprocess / 5000ms / 4 并发）；缺失权限时插件内受控注册面会抛 `XADM-PKG-410`。
- 启动期自动热加载默认开启（显式设置 `XADMIN_PLUGIN_RUNTIME_WATCH=0/false/no/off` 可关闭）：
  Django 应用就绪时 `DevtoolsConfig.ready()` 会 `sync()` 并启动文件轮询，服务运行中执行
  `xadmin runtime enable/disable/reload/install/upgrade` 或修改 `plugins_runtime` 文件后自动热生效
  （pytest / migrate / test / xadmin / load_init_json 等命令自动跳过）。
- 插件内只依赖 `common.plugin_sdk` 稳定面（或 `xadmin.sdk` 门面），不依赖宿主内部实现路径。
