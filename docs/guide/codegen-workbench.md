# 代码生成器工作台（管理页 GUI + CLI）

> 入口：管理页「系统管理 → 开发工具 → 代码生成」（`/system/codegen/index`）。与 CLI `generate_crud`
> 共用同一引擎（`_build_context → _collect_artifacts`），GUI 负责**只读预览与打包下载**，不落盘、不写库；
> 落盘与入库由 CLI / 开发者执行。全流程见 [first-module-30min.md](first-module-30min.md)。

## 一、角色与权限

| 角色 | 能做什么 | 入口 |
| --- | --- | --- |
| 开发者（管理员角色） | 选模型 → 调字段 → 预览 → 下载 zip → 解压落盘；保存 / 共享 / 导入生成方案；AI 起草字段 | 管理页 GUI + CLI |
| 只读体验（演示模式） | 查看模型与字段计划、实时预览、下载 zip；不含保存方案与 AI 起草 | 管理页 GUI（只读） |
| 超管 | 全部权限 |

页面与权限点（`system/seeds/` 维护，`动作:SystemCodeGen` / `动作:CodegenPlan`）：

- 页面：`SystemCodeGen`
- 接口：`models:SystemCodeGen`（模型清单）、`modelFields:SystemCodeGen`（字段计划）、
  `preview:SystemCodeGen`（预览，POST 只读渲染）、`download:SystemCodeGen`（zip 下载）、
  `aiDraft:SystemCodeGen`（AI 草案）
- 方案：`list` / `create` / `partialUpdate` / `destroy:CodegenPlan`

最小只读组合（演示角色即此口径）：页面 + `models` + `modelFields` + `preview` + `download` + `list:CodegenPlan`。

## 二、管理页操作路径

1. **选模型**：下拉列出仓库内应用（含 `packages/xadmin-*` 包内应用）的普通模型；选后自动带出
   `component` / `url_prefix` / `frontend_dir` 默认值与字段计划。
2. **字段配置**：逐字段控制启用 / 显示名 / 表格列 / 搜索 / 必填 / 只读 / 关联 `input_type` /
   数据字典绑定 / 专用字段类；支持拖拽排序，顺序即生成字段序。
3. **生成选项**：导入导出、标签、pytest 骨架、模块声明、AI 声明、前端三件、跳过菜单种子；
   可指定菜单上级、标题、图标与默认排序。
4. **预览 / 下载**：实时预览（600ms 防抖）按仓库分组展示文件与内容；下载 zip 路径即仓库相对路径
   （`xadmin-server/...`、`xadmin-client/...`），并附 `NEXT_STEPS.md`。
5. **批量模式**：一次选最多 20 个模型，共享表单选项并导出单个 zip；字段级覆盖只属于单模型；
   冲突同路径文件保留首个并附合并提示。
6. **生成方案**：服务端保存（个人 + 可共享给同页用户只读应用），同名保存覆盖；支持重命名、
   共享切换、删除、导出 / 导入 JSON。
7. **AI 字段草案**：先选模型 → 点「AI 起草」→ 输入页面描述 → 查看摘要 / 告警 → 逐项采纳草案。
   需 AI 包启用、`AI_CODEGEN_DRAFT_ENABLED=1`（AI 设置页开启）且有配额（`feature=codegen`）；
   AI 产物过人审，不直写代码。

## 三、插件模式（自动识别）

以下两类模型自动按**插件布局**生成（CLI 未显式 `--output` 时同样自动生效）：

- 清单 `kind=third-party` 的插件应用；
- 清单声明了 `frontend.extensions` 的官方 / 源码插件包应用（如 `plugin_market`、`ai`、`approval`）。

插件模式下：

- 后端四件套 / 种子写进**插件包目录**（如 `xadmin-server/packages/xadmin-market/plugin_market/` 或
  `xadmin-server/plugins/<id>/<app>/`）；
- 前端页面写进 `xadmin-client/src/extensions/<frontend>/<model>/`，菜单 `component` 自动带
  `extensions/` 前缀，`NEXT_STEPS.md` 给出插件装配与 `pnpm check:menu-components` 提示；
- 管理页选中插件模型时显示「插件模式：<id>」提示与前端扩展目录；
- 插件应用无需 `--register-app`（与插件模式互斥）；显式传 `--output` 视为隔离输出，保持宿主布局。

## 四、默认路径修正（6.0 包内应用）

未显式 `--output` 时，后端产物落点取 Django 实际应用目录（如 `demo.Book` →
`xadmin-server/packages/xadmin-demo/demo/`），不再假设 `<项目根>/<app_label>/`；显式 `--output <dir>`
仍按 `<dir>/<app_label>/` 输出（隔离生成与测试夹具）。下划线 app label 的默认组件名自动转
CamelCase（`plugin_market` + `PluginMarketSource` → `PluginMarketPluginMarketSource`）。

## 五、下载 zip 后怎么落地

1. 把 zip 解压到工作区根（保证 `xadmin-server/...` 与 `xadmin-client/...` 相对路径正确）；
2. 已有 `views.py` / `serializers.py` / `urls.py` 等共享文件按生成块（`# --- xadmin:generated:...`）合并；
3. 按 `NEXT_STEPS.md` 在 `xadmin-server/` 执行：`loaddata` 种子（`menumeta` 先于 `menu`）→
   `sync_model_field`（如需）→ 角色授权 → 重启进程 → `python manage.py doctor`；
4. 新 app 需先在 `config.yml` 的 `XADMIN_APPS` 注册（或重跑命令加 `--register-app`）；
5. 需要一条龙时直接用 CLI：`python manage.py generate_crud <app>.<Model> --bootstrap --grant-to admin --force`
   （GUI 保持只读，不提供写仓库 / 写库）。

## 六、CLI 对照

```bash
python manage.py generate_crud demo.Book --dry-run            # 预览（不落盘）
python manage.py generate_crud demo.Book                      # 落盘（包内应用落实际 app 目录）
python manage.py generate_crud plugin_market.PluginMarketSource   # 自动插件布局
python manage.py generate_crud <app>.<Model> --register-app   # 写入 XADMIN_APPS（非插件）
python manage.py generate_crud <app>.<Model> --bootstrap --grant-to admin --force
python manage.py generate_crud <app>.<Model> --verify --strict
```

GUI 表单可表达的开关与 CLI 旗标同源；`--register-app` / `--bootstrap` / `--grant-to` / `--verify` /
`--force` 属落盘与入库动作，仅 CLI 提供。

## 七、边界与排错

| 现象 | 处理 |
| --- | --- |
| 模型下拉没有新模型 | 确认 app 已注册并重启进程（`XADMIN_APPS` / 自动发现） |
| 生成路径不对 | 包内应用默认落实际 app 目录；插件模型自动插件布局；显式 `--output` 走宿主隔离布局 |
| 组件名不合法 | 默认组件为 CamelCase（下划线 app 自动去除）；自定义组件须以字母开头且仅字母数字 |
| 找不到前端仓库 | GUI 使用内部占位根稳定产出前端文件；CLI 用 `--frontend-root` / `XADMIN_CLIENT_DIR` / `--skip-frontend` |
| 非超管 403 | 角色未勾选对应 `*:SystemCodeGen` / `*:CodegenPlan` 权限点，或字段权限白名单缺列 |
| AI 起草灰显 / 报错 | 未授予 `aiDraft:SystemCodeGen`、AI 包未启用、`AI_CODEGEN_DRAFT_ENABLED` 未开或无配额 |
| 生成后接口 404 / 403 | 新 app 未注册或未重启；菜单种子未 `loaddata`；角色未授权；先跑 `doctor` |
