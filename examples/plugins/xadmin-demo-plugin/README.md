# xadmin 二开插件示例（xadmin-demo-plugin）

宿主仓内 **bundled 前端** 插件示例：后端是宿主源码 Django app，配套前端页面在宿主前端仓
`xadmin-client/src/extensions/demo-plugin/`（清单 `frontend.mode="bundled"`），因此**不**是可独立分发的
插件包骨架；演示 xadmin 二开的全部接入通道，并作为
[`docs/guide/plugin-development.md`](../../../docs/guide/plugin-development.md) 教程的可运行样本。
需要自带独立前端源码、可独立分发的样例请用 `xadmin package create <name> --template fullstack-runtime`
（见 [plugin-quickstart.md](../../../docs/guide/plugin-quickstart.md) 与 `examples/plugin-templates/`）。

| 通道 | 载体 | 本插件用它做什么 |
| --- | --- | --- |
| 契约注入 · entry point | `pyproject.toml` 的 `[project.entry-points."xadmin.contracts"]` | 覆盖 `get_active_superuser_queryset`（告警收件人白名单） |
| 契约注入 · `AppConfig.ready()` | `xadmin_demo_plugin/apps.py` | 覆盖 `guarded_models`（插件模型纳入删除影响面守卫） |
| 路由自动注入 | `xadmin_demo_plugin/config.py::URLPATTERNS` | `/api/plugin-demo/` → 便签 CRUD |
| 功能模块声明 | `xadmin_demo_plugin/xadmin.json` 的 `modules` 字段 | 模块 id `demo_plugin`（`optional`，参与发行预设与六层裁剪） |
| WebSocket 通道 | `xadmin_demo_plugin/routing.py` + `consumers.py` | `ws/plugin-demo/` 就绪回执（模块停用即 4404） |
| 周期任务 | `xadmin_demo_plugin/tasks.py` | 每日 04:30 统计（模块停用不注册） |
| 自有数据面 | `models.py` + `migrations/` | 插件表 `PluginNote`（宿主只跑本插件迁移） |
| 插件身份清单 | `xadmin.json` | schemaVersion 2：`id` / `version` / `host` / `backend.apps` / `frontend.extensions` / `contracts.provides` / `modules` |

后端与前端页面统一从稳定 SDK 导入（`common.plugin_sdk` / `@/sdk/plugin`），不依赖宿主内部实现路径。

## 安装与启用

在宿主工程 `xadmin-server` 目录内执行一条幂等命令（可编辑安装 → 写 `XADMIN_APPS` →
迁移 → 灌种子 → `doctor --plugin` 自检）：

```bash
python manage.py xadmin package install ./examples/plugins/xadmin-demo-plugin --dry-run   # 先预演
python manage.py xadmin package install ./examples/plugins/xadmin-demo-plugin
```

结束按输出提示重启进程（装配与模块组合在启动期解析；celery worker/beat 同重启）。
也可手工分步：

```bash
uv pip install -e ./examples/plugins/xadmin-demo-plugin   # 或 pip install <插件目录>
# config.yml 的 XADMIN_APPS 追加 xadmin_demo_plugin（路由 / 模块声明 / WS 通道随之生效）
python manage.py migrate xadmin_demo_plugin
python manage.py load_init_json
```

菜单与权限点：随包分发静态种子（`xadmin_demo_plugin/seeds/`，页面菜单 + 标准动作权限点），
宿主把它写进 `XADMIN_APPS` 后 `python manage.py load_init_json` 自动收集（未装插件则不收集，
菜单不残留）；后续新增 action 照宿主流程 `sync_menu_permissions --update-seed` 回写。
**配套前端页面**在宿主前端仓 `xadmin-client/src/extensions/demo-plugin/`
（最小 RePlusPage 形态，约定见该目录上级 `src/extensions/README.md`；菜单种子的
`component="extensions/demo-plugin/index"` 与组件 `defineOptions({ name: "PluginNote" })`
对齐，断链由 `pnpm check:menu-components` 守护）。
模块清单可随时用 `python manage.py xadmin module list` 核对 `demo_plugin` 的等级与开关状态。

## 验证清单（装完即可对照执行）

```bash
# ① 契约注入生效：告警收件人被收敛到插件白名单（空配置 = 与内核默认一致；在宿主 xadmin-server 根执行）
python manage.py shell -c "import common.contracts as contracts; print(contracts.get_active_superuser_queryset.__module__)"
# 或显式指定设置模块：
# DJANGO_SETTINGS_MODULE=server.settings python - <<'PY'
# import django; django.setup()
# import common.contracts as contracts
# print(contracts.get_active_superuser_queryset.__module__)  # → xadmin_demo_plugin.providers
# PY

# ② 模块声明进入清单（发行预设语义：optional 仅 full 预设默认开启）
python manage.py xadmin module list | grep demo_plugin

# ③ 六层裁剪：停用模块后逐层验证
#    config.yml 写入 MODULE_DISABLE: [demo_plugin] 并重启，然后：
curl -i http://127.0.0.1:8896/api/plugin-demo/note     # ④ 路由层：404 + {"code":1001,"module":"demo_plugin"}
#    ⑤ WS 层：ws/plugin-demo/ 被拒（close 4404）
#    ⑥ 菜单/权限点：PluginNote 菜单子树与该前缀权限点对非超管不可见
#    ⑦ 周期任务：python manage.py xadmin module list 中该任务不再注册
#    ⑧ 种子导入 / 缓存：见 docs/guide/plugin-development.md §六
```

## 注意事项

- **同一契约不可双路径注入**：`register_contract` 对重复注册 fail-fast
  （`ValueError: contract ... already has an injected provider`）。本插件按契约拆分了两条路径；
  复制本样例时请二选一。
- **契约名必须在白名单内**：新增契约要先在 `packages/xadmin-common/common/contracts.py`
  的 `_CONTRACT_PROVIDERS` 声明（连同步 `scripts/check_cross_app_imports.py` 的 `CONTRACT_SEAMS`），
  白名单外名字注入会被启动期拒绝。
- **注入时序**：entry point 与 `AppConfig.ready()` 都在 `common.ready()` 之前完成装配；
  `from common.contracts import xxx` 形态在消费方 import 期绑定，属性访问式消费点
  （`contracts.xxx(...)`）调用期解析、注册后即时生效。
- **停用 ≠ 卸载**：模块停用只做「隐藏 + 拦截」（请求 404 / WS 4404 / 菜单隐藏 / 任务不注册），
  不删插件数据；彻底移除统一走 `python manage.py xadmin package remove xadmin_demo_plugin --confirm xadmin_demo_plugin`。

## 卸载与回滚

```bash
# 从 XADMIN_APPS 移除注册并写墓碑（保留插件表与数据），按输出提示重启进程
python manage.py xadmin package remove xadmin_demo_plugin --confirm xadmin_demo_plugin
# 数据面按需保留：插件表与迁移记录不动，回滚后重新 package install 即可继续用；
# 确认清理数据：python manage.py xadmin package purge xadmin_demo_plugin --backup <备份目录> --confirm xadmin_demo_plugin
```


## 内核契约三连改 checklist（给内核维护者）

在 `packages/xadmin-common/common/contracts.py` 新增一条 common → 业务契约时，三处必须同步改
（漏任何一处都会被对应门禁拦下）：

1. **白名单登记**：`contracts.py` 的 `_CONTRACT_PROVIDERS` 增加契约名与默认提供方说明；
2. **门禁登记**：`scripts/check_cross_app_imports.py` 的 `CONTRACT_SEAMS` 增加对应缝名；
3. **守护测试**：契约消费方测试（`tests/unit/common/test_contracts.py`）补注入面用例。

二开插件侧只需照 `providers.py` 的形态 `register_contract` 注册实现——白名单外的
契约名注入会被拒绝（缝面不扩散是刻意保守）。
