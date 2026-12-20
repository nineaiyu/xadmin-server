# ADR-111：官方包独立语义化版本、独立分发与升级 / 回滚链路

- 状态：**已接受**
- 日期：2026-12-20
- 关联：[ADR-104](ADR-104-package-module-architecture.md)（包 / 模块统一模型）、
  [ADR-105](ADR-105-unified-manifest-and-compatibility.md)（统一清单与兼容矩阵）、
  [ADR-107](ADR-107-distro-lock-offline-package-signing.md)（Distro 锁与离线 `.xadminpkg`）、
  [ADR-108](ADR-108-seed-declaration-and-package-data-retention.md)（包数据保留与 purge / restore）、
  [ADR-110](ADR-110-official-package-trimming.md)（官方包级摘除与镜像剥离边界）、
  [ops/official-package-release.md](../ops/official-package-release.md)、
  [ops/release-channels.md](../ops/release-channels.md)、
  [官方app独立workspace包迁出方案-2026.12.md](../plans/官方app独立workspace包迁出方案-2026.12.md)

## 一、背景

官方 app 已从 xadmin-server 根目录迁出为 uv workspace 独立分发包（`packages/xadmin-*`）：
`xadmin-demo`、`xadmin-chat`、`xadmin-dataset`、`xadmin-ai`、`xadmin-approval`、
`xadmin-auth-extras`（`mfa` + `captcha`）、`xadmin-open-platform`、`xadmin-integrations`、
`xadmin-demo-seed`，与既有 `xadmin-devtools` / `xadmin-cli` / `xadmin-io` 及内核
`xadmin-common` 同处一个工作区。物理拆包后，官方包可以脱离平台 `VERSION` 独立演进，
但也带来新的治理问题：版本事实源在哪、如何声明与宿主 / 内核的兼容、走哪条发布通道、
前端如何裁剪与分发、升级与回滚如何保证数据安全。本 ADR 沿用 ADR-104/105/107 已有模型，
补齐官方包独立版本化的决策口径，不另造第二套机制。

## 二、决策

### D1 官方包独立语义化版本（双事实源）

- 每个官方包维护独立语义化版本 `MAJOR.MINOR.PATCH`，**与平台 `server/const.py` 的
  `VERSION` 解耦**；平台版本与包版本互不绑定，包级 tag 也不复用平台 `v*` tag。
- **双事实源必须一致**：包内 `xadmin.json` 的 `version` 与所属工作区成员
  `pyproject.toml` 的静态 `project.version` 为两个事实源，二者必须逐字一致；
  `scripts/release_pypi_package.py check` 与 `tests/unit/scripts/test_official_package_release.py`
  守护该一致性。同一成员含多个 app（`xadmin-auth-extras`：`mfa` + `captcha`）时，
  各 app 的 `xadmin.json` 版本与成员 `project.version` 必须一致，统一随成员发布。
- 版本语义：破坏性变更（删除 / 重命名公开符号、接口或数据契约不兼容、清单字段语义变化）
  升 `MAJOR`；向后兼容的新能力升 `MINOR`；缺陷修复升 `PATCH`。已发布版本不可覆盖，修复走
  新补丁版本；撤回 / yank 须用户明确授权。

### D2 兼容口径

- 官方包在 `xadmin.json` 显式声明兼容面：
  - `host`：宿主平台版本区间（PEP 440，例如 `>=6.0,<7`）；
  - `sdk.backend` / `sdk.frontend`：后端 / 前端 SDK 版本区间；
  - `requires`：依赖的其他官方包版本区间（如 `demo_seed` 依赖 `demo` / `approval` / `ai` /
    `dataset` / `message` / `open_platform`）；
  - `contracts.provides[]` / `contracts.requires[]`：契约主版本；契约主版本不同即不兼容。
- 兼容性 fail-fast：`xadmin package validate` / `xadmin package check --host <ver>`、
  启动装配 `assembly.py` 与发布前 `release_pypi_package.py check` 均按上述声明校验，
  任一不满足即阻断并输出问题码（`XADM-PKG-20x`），不做“警告后继续加载”。
- **旧版兼容窗口**：破坏性变更必须升 `MAJOR`，并在旧 `MAJOR` 上保留至少一个宿主小版本的
  兼容窗口（同一宿主版本线允许同时安装新旧主版本）；新 `MAJOR` 的 `host` 下界与平台
  最低支持版本同步推进后才可移除旧 `MAJOR` 的兼容声明。`MINOR` / `PATCH` 保持与当前
  已声明宿主区间 / SDK 区间向后兼容，不要求旧包反向支持新宿主特性；降级（安装低于当前
  的版本）不绕过兼容预检与数据备份（见 D5）。

### D3 发布口径

- **官方包 wheel 走既有 PyPI 兼容索引通道**（与 `xadmin-devtools` / `xadmin-cli` /
  `xadmin-io` 同一 `publish-pypi.yml`，不新增第二套发布流水线）：专属 tag 固定映射
  `<dist>-vX.Y.Z`（如 `xadmin-ai-v1.0.0`、`xadmin-auth-extras-v1.0.0`），真实发布只在
  `dry_run=false` 且 `GITHUB_REF_TYPE=tag`、`GITHUB_REF_NAME=<prefix><version>` 时放行；
  普通分支只允许 dry-run。官方 app 包统一使用仓库 secrets
  `XADMIN_OFFICIAL_PUBLISH_URL` / `XADMIN_OFFICIAL_PUBLISH_TOKEN`（devtools / cli / io 保持
  各自 secret）；缺凭据真实发布 fail-fast。发布顺序上 `xadmin-common` 先于依赖它的官方包。
- **离线分发与 pin 校验**：`.xadminpkg`（含清单、源码、SBOM、校验和与可选 Ed25519 签名）
  与 `xadmin.lock` 继续作为离线介质与版本锁定的事实源，用于无法访问索引的部署、pin 校验
  与审计；`xadmin distro verify <lock>` 校验包集合 / 版本 / 指纹 / 模块集合。
- **前端 bundle 口径**：
  - 官方包前端目前仍为 **bundled** 形态，由宿主在构建期按 `VITE_MODULE_PRESET` /
    `VITE_MODULE_ENABLE` / `VITE_MODULE_DISABLE` / `VITE_PACKAGE_DISABLE` 裁剪（`xadmin-client`
    的 `build/modulePrune.ts` + `module-manifest-sync.mjs`，镜像构建经
    `xadmin-client/.github/workflows/build-image.yml` 的 `vite_module_*` / `vite_package_disable`
    输入透传）；不随官方包 wheel 分发独立前端产物。
  - 官方包的独立前端资产统一走 **`.xadminpkg` 的 `frontend/` 目录**（及后续 runtime 扩展
    通道）承载；不新增平行的前端包格式 / 不拆第二套前端 registry。
  - 前端独立 bundle 的信任根与签名沿用 ADR-107 的统一归档签名口径，不因官方包身份降级。

### D4 许可口径

- 官方包沿用宿主仓同一许可（见 `xadmin-server/LICENSE`，当前 MIT）；成员 `pyproject.toml`
  与 wheel 元数据随宿主许可声明，不引入独立许可或额外授权条款；离线介质与 wheel 内的
  第三方依赖许可通过各包自身元数据与 SBOM 传递。

### D5 独立升级与回滚链路

- **wheel 升级**：发布新版本 → 在目标环境安装新 wheel（`uv pip install` / `uv sync --locked`
  或重建包含新 wheel 的镜像）→ **重启 `server` / `celery-worker` / `celery-heavy`** →
  执行 `python manage.py migrate` 与必要的 `load_init_json` / 种子对账 → 验证健康检查与
  `xadmin package validate`。升级前必须备份数据库（离线安装器按既有备份脚本执行），
  迁移遵循 ADR-108 的 expand-contract 约束。
- **回滚**：优先回退到上一版本 wheel / 镜像 tag 并重启；若新版本含破坏性迁移，必须回退
  镜像/wheel 并恢复升级前数据库备份（不手工回滚已发布迁移、不删除表）。回滚完成后校验
  `xadmin package validate` 与 `xadmin distro verify`。
- **离线包链路**：第三方与离线官方资产走 `xadmin package upgrade / remove / purge / restore`
  （`purge` 显式备份 + 审计 + dry-run，`restore` 恢复快照）与安装器
  `xadmin.sh package ...`（校验归档与签名 → 解包 → 更新 `XADMIN_APPS` → 备份 DB/配置 →
  重启 → 迁移与种子；失败打印回滚指引）。`purge` / `remove` 的数据保留口径沿用 ADR-108。
- **锁校验**：部署前与回滚后运行 `xadmin distro verify <xadmin.lock>`，核对包集合、版本、
  指纹与模块集合；漂移报 `XADM-PKG-438`，锁结构非法报 `XADM-PKG-406`。

## 三、后果

- 官方包可以独立发版、独立升级 / 回滚，平台发版不再被迫携带全部官方包版本变化；
  但官方包与宿主的兼容矩阵必须由 `host` / `sdk` / `requires` / 契约主版本显式声明并接受
  fail-fast 校验。
- `xadmin.json.version` 与成员 `pyproject.toml` 的同步成为新增发版门禁；发布脚本
  `scripts/release_pypi_artifacts.py` / `release_pypi_package.py` / `release_pypi_tags.py`
  是官方包发布规格 / tag / 产物的唯一事实源。
- 前端仍需按前端构建期参数重建镜像；现有 bundled 形态与 `.xadminpkg` frontend 目录并行，
  后续 runtime 扩展（ADR-106/109）承接更细粒度的前端独立分发，不再另立格式。
- 独立许可暂不开放；若未来需要独立许可，按本 ADR 触发条件复审。

## 四、触发条件（命中后复审本 ADR）

- 官方域需要独立许可分发或与宿主许可不同的授权模式；
- 引入官方包独立前端包格式 / 前端独立 registry，或需要将官方包前端从宿主构建链完全解耦；
- 宿主 / SDK / 官方包兼容矩阵规模超出 `scripts/check_plugin_compat_matrix.py` 与 CI 可维护范围；
- 需要镜像 / Distro 级剥离或按 `xadmin.lock` 直接安装 wheel 组合的产品化需求。
