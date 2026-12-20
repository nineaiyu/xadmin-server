# 官方 app 独立 workspace 包迁出方案（2026-12）

> 分支：`xadmin-server` / `xadmin-client` 均为 `feature/plugin_architecture_20261216`。
> 承接：[架构插件化评估与演进路线-2026.12.md](架构插件化评估与演进路线-2026.12.md) §5/§10 Phase 2
> 的「官方包拆出」残余，以及 [插件化Phase3-第三批-技术设计-2026.12.md](插件化Phase3-第三批-技术设计-2026.12.md) §1 的跨发版边界项。
> 本方案先以 `devtools`、`demo` 两个官方 app 试点，验证完整链路后再按序推进其余官方域。

## 1. 目标与不变量

**目标**：把官方 app 从 server 仓库根目录迁出为 **uv workspace 独立分发包**（各含 `pyproject.toml` 与源码
子目录），保持 `INSTALLED_APPS` / 导入名 / `app_label` / 表名 / 迁移链 / URL 前缀 / 权限码 / 任务名 /
菜单组件名 **完全不变**，运行时行为零回归。

**不变量**

1. Django 应用导入名保持 `demo` / `devtools`（包目录名 = 导入名，分发名 `xadmin-demo` / `xadmin-devtools`）；
2. 不修改任何模型、迁移、种子、权限点、URL、周期任务；
3. 继续复用既有 `xadmin.json` 清单、模块注册表、种子发现与 CLI，不新增第二套机制；
4. 可回滚：迁移本身仅文件位置 + 打包/路径适配；回滚即移回目录并还原 pyproject/Docker/门禁适配。

## 2. 目标布局（试点：devtools / demo）

```text
xadmin-server/
├── pyproject.toml                    # 根项目：依赖 + workspace sources + mypy files
├── packages/
│   ├── xadmin-common/                # 框架内核（既有）
│   ├── xadmin-devtools/
│   │   ├── pyproject.toml            # name=xadmin-devtools, package devtools
│   │   └── devtools/...              # 原根目录 devtools 整体迁入
│   └── xadmin-demo/
│       ├── pyproject.toml            # name=xadmin-demo, package demo
│       └── demo/...                  # 原根目录 demo 整体迁入
```

- 成员 `pyproject.toml`：`name`/`version`（与各自 `xadmin.json` 的 `1.0.0` 对齐）、`requires-python >=3.14`、
  `dependencies` 声明本 app 直接导入的第三方包（`xadmin-devtools`: `xadmin-common` + `pyyaml`/`cryptography`/
  `django`/`djangorestframework`/`packaging` 中实际直接使用的；`xadmin-demo`: `xadmin-common` + `django`/
  `djangorestframework`/`django-filter`/`pilkit`/`celery` 中实际直接使用的）、hatchling 构建配置
  `packages = ["devtools"]` / `["demo"]`；版本静态声明（与内核动态版本区分）。
- 根 `pyproject.toml`：`project.dependencies` 增加 `xadmin-devtools`、`xadmin-demo`；
  `[tool.uv.sources]` 增加 `xadmin-devtools`/`xadmin-demo = { workspace = true, editable = true }`；
  `[tool.mypy] files` 中 `"demo"`/`"devtools"` 替换为 `"packages/xadmin-demo/demo"` /
  `"packages/xadmin-devtools/devtools"`；`[tool.pytest.ini_options] pythonpath` 补充工作区源码路径作为兜底。
- `uv.lock` 重锁（members 以 editable 本地源登记）；`requirements*.txt` 按仓库约定用 `uv export` 重新导出
  （工作区成员不计入产物，新增成员若引入新的第三方直依赖如 `pyyaml` 会体现在导出中并同步测试守护）。

## 3. 运行期导入与部署

- **本地/CI**：`uv sync --locked` / `uv sync --all-groups` 按根依赖 editable 安装三个 workspace 成员，
  `import demo` / `import devtools` 保持不变；mypy 按 `files` 路径扫描。
- **容器**：`Dockerfile`、`Dockerfile-base`、`Dockerfile-dev` 的 `ENV PYTHONPATH` 与 `entrypoint.sh` 的
  `export PYTHONPATH` 追加 `/data/xadmin-server/packages/xadmin-demo`、`/data/xadmin-server/packages/xadmin-devtools`；
  开发 compose 绑定挂载源码时重启容器即生效（entrypoint 同源兜底）。
- **分发**：成员 wheel 仅含自身包目录（`devtools` / `demo` 源码、seeds、xadmin.json 等数据文件）；
  `[tool.uv.workspace].members = ["packages/*"]` 不变。

## 4. 清单/注册表/种子发现适配

- `common/core/package/assembly.py::official_manifest_files(project_dir)` 递归扫描两种位置：
  `project_dir/*/xadmin.json`（根目录内置 app）与 `project_dir/packages/*/*/xadmin.json`（workspace 成员 app），
  稳定排序；`load_official_packages` / `discover_package_records` 官方补全 / 模块注册表回落扫描自动生效。
- 模块注册表主来源为已安装 app 的 `AppConfig.path/xadmin.json`，迁移后路径跟随 `AppConfig.path` 自动指向包内，
  无需改模块逻辑；`catalog` 兼容回退（当前批次不删）。
- 种子发现走 `AppConfig.path`，自动定位包内 `seeds/`；`xadmin package seeds` 的展示 `path` 相对
  `settings.BASE_DIR` 自然变为 `packages/xadmin-demo/demo/seeds`（结构/问题码不变）。
- `tests/unit/common/test_package_official.py` 等对 `REPO_ROOT / <app>` 的路径断言改为按 `package.root` 解析。

## 5. 门禁与脚本适配

- 应用发现统一兼容根目录与 `packages/*/*/apps.py`：
  - `scripts/check_cross_app_imports.py`：`discover_apps()` 同时扫描工作区；扫描循环按「app label → 相对目录」
    映射遍历（不再用 `REPO_ROOT.iterdir()` 的顶层目录名）；`ALLOWLIST` 键按新相对路径登记（`demo/models.py` →
    `packages/xadmin-demo/demo/models.py`）；测试 `tests/unit/scripts/test_gate_scripts.py` 保持迷你仓库单仓场景可用。
  - `scripts/check_package_dependencies.py`：`discover_apps` 返回 app label，但扫描按目录路径解析（兼容根与
    `packages/*/*`）；基线为空不受影响。
  - `scripts/check_file_length.py` / `check_function_length.py` / `check_broad_exceptions.py` / `check_cache_keys.py` /
    `check_task_acks.py`：`SCAN_DIRS` 中 `demo`/`devtools` 替换为 `packages/xadmin-demo/demo` /
    `packages/xadmin-devtools/devtools`；`check_task_acks._module_path` 对工作区路径剥离 `packages/xadmin-<name>/`
    得到导入名（通用映射，不只 common）。
  - `scripts/check_doc_paths.py`：对 `demo/...`、`devtools/...` 旧文档引用提供路径别名解析到新包路径
    （历史文档/ADR 400+ 引用无需批量改写）；`check_tutorial_mirror.py` 的 demo 服务端路径校验同样按别名解析。
  - `tests/unit/test_dependency_manifest.py`：`WORKSPACE_MEMBERS` 更新为三个成员；工作区骨架守护区分
    内核（动态版本、wheel 仅 `common`）与官方 app 成员（固定版本、wheel 含 `demo`/`devtools`）；其余断言保持。
- 文档/教程中的命令与 `manage.py` 路径不变（导入名/命令不变），仅路径引用通过别名门禁兼容。

## 6. 迁移步骤与验收

1. 移动目录（`mv demo packages/xadmin-demo/demo`、`mv devtools packages/xadmin-devtools/devtools`，保留全部文件）；
2. 新增成员 `pyproject.toml`，更新根 `pyproject.toml`、mypy `files`、uv sources/依赖；
3. 更新 Docker/entrypoint `PYTHONPATH`；
4. 更新官方清单扫描（assembly/registry）与门禁脚本/别名解析及相关测试；
5. `uv lock` + `uv sync --all-groups`，按需重新导出 `requirements*.txt`；
6. 验证：全量 `uv run pytest -n 4 -q`、ruff format/check、mypy、全部门禁脚本、`load_init_json --check`、
   `xadmin package validate/seeds/contracts`、`xadmin module list`、容器重启后健康检查与 CLI；
7. 验收：表/迁移/权限/URL/任务无变化；`demo`/`devtools` 从独立包加载运行；Docker 运行路径不破坏；
   既有文档路径门禁与测试全绿。

## 7. 后续波次（本批之外）

按同一模式依次迁出 `message/chat`、`dataset`、`ai`、`approval`、`auth-extras/open-platform`；
每批保持 `app_label` / 表 / 迁移 / URL / 权限码 / 任务名不变，独立清单 + 测试；全部完成后进入
Phase 4 清理（删除 `catalog.py` 兼容镜像、硬编码目录与 legacy 适配器）。

## 8. 执行状态（2026-12-20，WP5）

剩余根目录官方 app 已全部迁出为 uv workspace 独立分发包：

- `integrations/` → `packages/xadmin-integrations/integrations/`（分发名 `xadmin-integrations`）；
- `demo_seed/` → `packages/xadmin-demo-seed/demo_seed/`（分发名 `xadmin-demo-seed`）。

成员 `pyproject.toml` 静态版本与 `xadmin.json` 对齐（`1.0.0`），`xadmin-common` 依赖统一带
`>=0.3.0,<1` 区间；根 `pyproject.toml` / `pytest.ini` / `uv.lock` / `requirements*.txt`、
容器与安装器 `PYTHONPATH`、门禁/测试路径与文档别名已同步（历史文档路径经别名解析，
不改写）。独立版本化与发布 / 升级 / 回滚口径见
[ADR-111](../adr/ADR-111-official-package-independent-versioning.md) 与
[ops/official-package-release.md](../ops/official-package-release.md)；此时根目录仅剩内核/宿主
app（`audit` / `file` / `identity` / `notifications` / `settings` / `system` / `task`）。
