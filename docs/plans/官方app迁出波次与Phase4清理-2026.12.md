# 官方 app 迁出波次与 Phase 4 清理（2026-12）

> 分支：`xadmin-server` / `xadmin-client` 均为 `feature/plugin_architecture_20261216`。
> 承接：[官方app独立workspace包迁出方案-2026.12.md](官方app独立workspace包迁出方案-2026.12.md) §7 与
> [架构插件化评估与演进路线-2026.12.md](架构插件化评估与演进路线-2026.12.md) §5 / §10 Phase 2·Phase 4。
> 目标：按试点（`devtools`/`demo`）同一模式继续迁出剩余官方域，完成镜像/安装器联动与
> Phase 4 旧机制清理；不变量不变（导入名 / `app_label` / 表名 / 迁移链 / URL / 权限码 / 任务名零变化）。

## 1. 范围与不变量

1. **导入名保持 app 目录名**（`message` / `dataset` / `ai` / `approval` / `mfa` / `captcha`），
   分发名按目标包蓝图：`xadmin-chat`、`xadmin-dataset`、`xadmin-ai`、`xadmin-approval`、
   `xadmin-auth-extras`（`mfa` + `captcha` 两个包目录同一工作区成员）；
2. 不改模型、迁移、种子内容、权限点、URL、周期任务、`xadmin.json` 的 `id`；
3. 继续复用既有 `xadmin.json`、模块注册表、种子发现与 `xadmin` 统一 CLI，不新增第二套机制；
4. 回滚口径：目录移回 + 配置/门禁适配还原即可；本批不做数据迁移。

## 2. 波次一：官方域迁出（子代理 T46）

目标布局：

```text
xadmin-server/packages/
├── xadmin-chat/        pyproject.toml + message/        （原 message，模块 chat）
├── xadmin-dataset/     pyproject.toml + dataset/
├── xadmin-ai/          pyproject.toml + ai/
├── xadmin-approval/    pyproject.toml + approval/
└── xadmin-auth-extras/ pyproject.toml + mfa/ + captcha/
```

- 成员 `pyproject.toml`：`name` 与目录一致、`version = "1.0.0"`（与各 `xadmin.json` 对齐）、
  `requires-python >=3.14`、hatchling `packages = ["<app>"]`（auth-extras 为 `["mfa", "captcha"]`）、
  只声明本 app 直接 import 的第三方依赖 + `xadmin-common`；根 `pyproject.toml` 增加工作区依赖与
  editable sources，mypy `files` 与 `pytest.ini` 的 `pythonpath` 同步包内路径。
- `uv.lock` 重锁（`uv lock --default-index https://mirrors.huaweicloud.com/repository/pypi/simple` 兜底源），
  `requirements*.txt` 按需用 `uv export` 复核（工作区成员仍剔除；依赖集合应零变化）。
- `Dockerfile` / `Dockerfile-base` / `Dockerfile-dev` / `entrypoint.sh` 的 `PYTHONPATH` 追加新成员目录。
- 门禁脚本：`check_file_length` / `check_function_length` / `check_broad_exceptions` / `check_cache_keys` /
  `check_task_acks` 的扫描目录切到包内路径；`check_cross_app_imports` / `check_package_dependencies` 的
  工作区 app 发现自动生效（核对 allowlist 无旧根路径键）；`check_captcha_assets` / `check_captcha_legacy` /
  `generate_captcha_backgrounds` 的 `captcha/` 路径切到 `packages/xadmin-auth-extras/captcha/`；
  `check_doc_paths` / `check_tutorial_mirror` 为被迁出 app 提供旧路径别名解析（历史文档不改写）。
- 测试路径适配（`test_dependency_manifest.WORKSPACE_MEMBERS` / `EXPECTED_WHEEL_PACKAGES`、
  `test_package_official`、`test_seed_manifest_coverage`、`test_i18n_po`、`test_rendering`、
  `test_analysis_tasks_partition` 等硬编码路径断言）；保持 `xadmin package validate`（17 包 0 问题）、
  `seeds`（17/17 0 问题）、`module list`（23 模块）与真实容器运行不变。

**open-platform 评估结论（本批不物理迁出）**

- 蓝图目标包 `xadmin-open-platform` 对应能力分散在既有 app 内部：`identity`（`open_platform` 模块：
  API 应用 / OAuth 授权码 / PAT 服务与视图、`identity/urls.py` 路由、`identity/models` 模型与迁移）、
  `task`（`webhook` 模块）、`identity`/`settings`/`system`/`audit` 的配置与凭据面，**不存在独立 app 目录**；
- 物理迁出必然移动模型/视图文件并改变跨 app 导入面与迁移归属，违反本批「app_label / 表 / 迁移 / 导入名
  不变」与跨 app 依赖归零约束；按方案的「按模块抽取，权限点/路由保持不变」口径需单独立项：
  先补开放平台契约/SPI（`open_platform`、`webhook`、`oauth_server`）并沉淀模块归属，再评估模型归属迁移。
- 本批仅保持现状（清单中 `identity.owner` 的 `open_platform` 与 `task.owner` 的 `webhook` 模块声明），
  后续由独立设计承接。

## 3. 波次二：镜像重建与安装器联动（子代理 T47）

- **镜像重建**：重建开发镜像（`Dockerfile-dev` → `xadmin-server` 镜像），重启开发栈 4 容器验证健康，
  裸 `docker exec xadmin-server`（不手工注入 `PYTHONPATH`）可导入全部工作区包与 17 个 app；
  核对生产 `Dockerfile` / `Dockerfile-base` 的 `PYTHONPATH` 与源码布局一致（若基础镜像可构建则构建验证）。
- **安装器联动**（`xadmin-installer`，保留仓内既有未提交改动，只做增量）：
  - **profile 选择**：`config-example.txt` 增加 `MODULE_PRESET`（core / standard / full，默认 full）说明；
    `./xadmin.sh config profile [core|standard|full]` 读写 `config.txt` 的 `MODULE_PRESET`（服务端经
    env 回退读取，重启生效）；`usage` / `README` 同步。
  - **离线包与 Distro 联动**：新增 `scripts/9_package.sh` 与 `xadmin.sh package` 子命令入口：
    `package verify <file.xadminpkg> [--key <pub>]`（在服务端镜像内执行 `xadmin package verify`）、
    `package distro <plan|build|verify>`（委托 `xadmin distro`）、`package list`、`package install/upgrade`
    （校验归档 → 解包到持久化目录 `${VOLUME_DIR}/server/plugins/<id>` → 写入 `XADMIN_APPS` →
    重建/重启服务 → 迁移与种子；upgrade 先备份 DB 与配置，失败打印回滚指引）、`package remove`
    （移除目录与注册项，保留数据并提示 `xadmin package purge` 显式清理）。
  - `compose/server.yml` / `compose/celery.yml` / `compose/init-db.yml` 挂载插件目录并补充
    `PYTHONPATH`（含工作区包路径 + `/data/xadmin-server/plugins`）；脚本遵循 `set -u` 约定与
    bash 4.2 兼容；本地跑 `bash -n`、`shellcheck -S warning`、compose config 校验与既有 guard 用例。
  - 目标机为 Linux：本地仅做语法/静态/编排校验与可本地复现的容器化 `verify` 冒烟；真实 `install/upgrade`
    端到端留待 Linux 干净机发版门禁（明确登记未验证边界）。

## 4. 波次三：Phase 4 旧机制清理

按破坏性批次分两步（均为服务端代码/测试/文档；不提交）：

### 4.1 T48：内核旧机制清理

- 删除 `common/core/modules/catalog.py` 手写 `ModuleSpec` 清单：模块注册表全部由官方清单
  （`xadmin.json` 的 `modules`）+ 已安装第三方 app 声明派生；移除 `registry.py` 的 catalog 回落与排序基线；
  `xadmin module` 的 `source` 判定改由清单来源（official / app）派生；相关测试同步。
- 删除 `common/core/package/builtin.py` 硬编码 17 app 目录：`INSTALLED_APPS` 装配与测试从官方清单派生
  （`load_official_packages` / `official_manifest_files`）；移除 `package/__init__.py` 旧导出。
- 删除 `common/core/package/legacy.py` legacy 适配器（内置 app 投影、v1 `plugin.json` 投影）与
  `common/core/plugin_manifest.py`（v1 清单解析）；`host_version()` 等宿主版本辅助迁到统一包模块；
  `package/registry.py` 只保留 v2 清单发现（已安装 app、entry point、官方包补全）；
  `compat.py` 的 v1 适配（`v2_to_plugin_manifest` / `locate_plugin_manifest`）随旧消费者清理，保留
  v2 清单定位能力。
- 删除 `xadmin package adopt` / `migrate-plugin`（依赖 legacy/v1 适配）及对应测试与文档表述；
  `xadmin package list/show/validate/seeds/contracts/build/verify/upgrade/remove/purge/restore`、
  `xadmin distro`、`xadmin module` 保持。

### 4.2 T49：旧命令、示例与文档收尾

- 删除旧命令别名：`devtools/management/commands/plugin_create.py`、`plugin_install.py`、`plugin_list.py`、
  `system/management/commands/modules.py`；`xadmin package install` 逻辑下沉到
  `devtools/services/xadmin_cli/` 服务模块（不再委托旧命令）；`modules` 的恢复通道能力
  （`--clear-override`）与只读视图在 `xadmin module` 侧保留等价入口，测试与文档切到新命令；
  `system/management/commands/module.py`（硬裁剪计划）不是旧别名，保留。
- 清理 v1 脚手架/模板残留（仅 v2 `package create` 使用的 `plugins` 服务保留）；示例插件
  `examples/plugins/xadmin-demo-plugin` 迁移为 `xadmin.json` v2 清单，联调测试与 `plugin_doctor`
  改为只消费 v2 清单（`doctor --plugin` 行为保持）。
- 文档：`docs/guide/plugin-development.md`、`docs/guide/plugin-15min.md`、`docs/guide/recipes.md`、
  `docs/architecture/*`、`ops/dev_up.sh` 等处旧 `plugin.json` / `manage.py plugin_*` / `manage.py modules`
  命令切到新模型；新增残留守护脚本（`scripts/check_legacy_mechanisms.py`，登记 `docs/ci-gates.md` 与
  门禁测试），确认仓内源码/模板/测试无旧机制残留（历史 `docs/plans/`、`docs/adr/` 不扫描）。

## 5. 子任务拆解与验收

| 子任务 | 边界与交付 | 依赖 | 验收 |
| --- | --- | --- | --- |
| **T46 官方域迁出** | 迁出 `message/dataset/ai/approval/mfa/captcha` 为 5 个工作区成员；共享配置/门禁/测试适配；open-platform 评估结论 | 试点已完成 | 定向 pytest + `xadmin package validate/seeds`、`module list`、`makemigrations --check` 不变；ruff/mypy/门禁通过 |
| **T47 镜像与安装器** | 重建开发镜像并验证；安装器 profile/离线包与回滚联动（增量改动，保留既有未提交改动） | T46（镜像需最终布局） | 容器健康、裸 exec 导入；`bash -n`/`shellcheck`/compose config/guard 全通过；Linux 未验证边界登记 |
| **T48 Phase 4 内核清理** | `catalog.py`/`builtin.py`/`legacy.py`/`plugin_manifest.py` v1 适配移除与测试适配 | T46 | 后端全量 pytest、ruff/mypy、门禁通过；CLI 冒烟与容器运行正常 |
| **T49 Phase 4 命令/示例收尾** | 旧 `plugin_*`/`modules` 命令与 shim 删除、示例 v2 清单、文档切换、残留守护 | T48 | 同上 + 新残留门禁通过；`doctor --plugin` 正常 |
| **T50 主控集成验证** | 全量 pytest/ruff/mypy/门禁/CLI/迁移/种子/容器/跨仓健康与巡检报告记录 | T46~T49、T47 | 证据归档报告 §46；未完成或跨边界项明确登记 |

## 6. 风险与取舍

| 风险 | 处置 |
| --- | --- |
| 工作区多包移动导致路径引用散落 | 以门禁脚本 + 全量 pytest + `xadmin package validate/seeds` 暴露；历史文档用别名解析而非批量改写 |
| `uv lock` 访问官方源卡住 | 用 `uv lock --default-index https://mirrors.huaweicloud.com/repository/pypi/simple`，完成后 `uv lock --check` 复核 |
| Phase 4 删除破坏性大 | 先内核后可执行面两步；测试文件删除走 `_delete` 回收站；全量 pytest/CLI/容器兜底 |
| 安装器无法在 macOS 端到端 | 只做增量脚本 + 静态/编排/guard 验证；真实 Linux 安装/升级标注未验证边界，不改他人未提交改动 |
| `modules` 旧命令含恢复通道能力 | 先在 `xadmin module` 保留等价能力（如清除后台覆盖），再删除别名 |

## 7. 后续验证收尾（2026-12-16 第二批）

承接 §46.7 残余，不提交、不改已发布迁移/权限/URL/表名：

| 子任务 | 范围与交付 | 验收 |
| --- | --- | --- |
| **T52 本地质量基线** | 全量双浏览器 E2E matrix（fresh 重置独立库）、visual、a11y（页级/交互/深层及暗色硬门禁）、perf 基线比对；按 `e2e/README.md` 分诊，若为本批改动回归则最小修复并补测 | 各模式结论与证据；无未登记失败；不擅自 `visual:update`/`perf:update` |
| **T53 ubuntu-test Linux 验证** | 在 `ubuntu-test` 干净机（Ubuntu 24.04 + Docker，仅 3.4G 可用磁盘）上验证安装器端到端：生产镜像安装、容器健康与裸 exec 导入、`config profile` 预设切换、`.xadminpkg` 离线包 `verify/install/upgrade/remove`、主程序 `upgrade` 与备份/回滚指引、清理全部测试数据后恢复机器原状 | 安装/升级/包生命周期证据；清理后容器/镜像/网络/卷/目录无残留且磁盘恢复；不改动机器上既有 hive 服务数据 |
| **T54 open-platform 抽取设计** | 针对蓝图目标包 `xadmin-open-platform`（`open_platform` / `webhook` / `oauth_server`）产出可执行抽取设计：现状文件/符号清单与耦合面、契约/SPI 导出清单、清单/种子/路由/权限归属、模型与迁移不变量边界、分阶段步骤与测试验收；登记 `docs/plans/README.md` | 文档门禁通过；明确第一阶段可安全实施的范围与不可迁模型边界 |

## 8.5 WP5 执行结果（2026-12-20：剩余官方 app 迁出与独立版本化）

- **迁出完成**：`integrations/` → `packages/xadmin-integrations/integrations/`（`xadmin-integrations`）；
  `demo_seed/` → `packages/xadmin-demo-seed/demo_seed/`（`xadmin-demo-seed`）；导入名 / `app_label` /
  表 / 迁移 / URL / 权限码 / 任务名 / 种子不变。
- **工作区与运行**：新增两成员 `pyproject.toml`（静态版本 `1.0.0` 对齐 `xadmin.json`、hatchling 只收 app 目录、
  `xadmin-common>=0.3.0,<1`）；根 `pyproject.toml`（dependencies / uv.sources / mypy files）、`pytest.ini`
  pythonpath、`Dockerfile*` / `entrypoint.sh` / `xadmin-installer/compose/*.yml` 的 `PYTHONPATH` 同步；
  各官方 app 成员 `xadmin-common` 依赖统一加 `>=0.3.0,<1` 区间。
- **门禁与测试**：`check_file_length` / `check_function_length` / `check_broad_exceptions` / `check_cache_keys` /
  `check_task_acks` 扫描面、`check_cross_app_imports` ALLOWLIST 键、`check_doc_paths` / `check_tutorial_mirror`
  别名解析、`test_dependency_manifest` 成员清单同步。
- **独立版本化与发布链路**：新增 [ADR-111](../adr/ADR-111-official-package-independent-versioning.md) 与
  [ops/official-package-release.md](../ops/official-package-release.md)；`release_pypi_artifacts.py` /
  `release_pypi_tags.py` / `publish-pypi.yml` 扩展官方 app 包（`<dist>-vX.Y.Z`、`XADMIN_OFFICIAL_PUBLISH_*`、
  多导入包 `xadmin-auth-extras` 校验），并补单测；`docs/ops/release-channels.md` 矩阵登记全部官方包通道。
- **验证**：`uv lock --check` / `uv run pytest` 定向用例 / 门禁脚本 / `xadmin package validate` /
  `xadmin package list --json` / 发布脚本 check-build dry-run（详见 WP5 汇报与后续主控全量验证）。

## 8. 执行结果（2026-12-16 收尾）

- **T52 质量基线**：已执行并登记巡检报告 §47.3——双浏览器 matrix 905 passed（1 个 webkit dashboard 组合用例隔离复跑通过、
  2 个 flaky 重试通过、68 skipped）、visual 26/26、a11y 五档全 PASS、perf 通过（welcome 首次 LCP 环境抖动重试通过），
  未修改快照/基线。
- **T53 Linux 验证**：在 `ubuntu-test` 干净机完成安装/预设切换/离线包/升级与清理（现场恢复基线、hive 服务零影响）；
  发现 2 个真实缺陷并已修复（示例插件种子 `deleted_at`、remove 墓碑与 `upgrade_check`/`purge` 衔接，安装器
  `9_package.sh` 同步），缺陷修复后未再上远端复跑完整链路（见巡检报告 §47.4 边界）。
- **T54 设计落地**：阶段 0+1（契约门面、`packages/xadmin-open-platform` 建包、开放平台与 Webhook 代码/路由/任务迁入）
  与阶段 2（ownership 前缀修正、种子与模块声明归属迁出）已完成并通过全量测试/门禁；阶段 3（shim 清理、契约提供方切换、
  可选 `oauth_server` 拆分）按设计后置。
