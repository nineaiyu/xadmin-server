# 官方包发布、升级与回滚（官方 app 独立分发包）

> 口径来源：[ADR-111](../adr/ADR-111-official-package-independent-versioning.md)（独立版本化与
> 升级 / 回滚）、[ADR-105](../adr/ADR-105-unified-manifest-and-compatibility.md)（清单兼容）、
> [ADR-107](../adr/ADR-107-distro-lock-offline-package-signing.md)（Distro 锁与离线包）。
> 发布通道唯一矩阵见 [release-channels.md](release-channels.md)；内核包发布见
> [kernel-release.md](kernel-release.md)。

## 一、覆盖范围与版本事实源

官方 app 均为 uv workspace 成员（`xadmin-server/packages/xadmin-*`），导入名 / `app_label` /
表 / 迁移 / URL / 权限码 / 任务名保持不变。每个包有**两个必须一致的版本事实源**：

- 成员 `pyproject.toml` 的静态 `project.version`；
- 包内 `<app>/xadmin.json` 的 `version`（多 app 成员如 `xadmin-auth-extras` 的各 app 均须一致）。

| 分发名 | 成员目录 | 导入包（app_label） | 版本事实源 | 专属 tag 前缀 |
|---|---|---|---|---|
| `xadmin-demo` | `packages/xadmin-demo` | `demo` | `demo/xadmin.json` | `xadmin-demo-v` |
| `xadmin-chat` | `packages/xadmin-chat` | `message` | `message/xadmin.json` | `xadmin-chat-v` |
| `xadmin-dataset` | `packages/xadmin-dataset` | `dataset` | `dataset/xadmin.json` | `xadmin-dataset-v` |
| `xadmin-ai` | `packages/xadmin-ai` | `ai` | `ai/xadmin.json` | `xadmin-ai-v` |
| `xadmin-approval` | `packages/xadmin-approval` | `approval` | `approval/xadmin.json` | `xadmin-approval-v` |
| `xadmin-auth-extras` | `packages/xadmin-auth-extras` | `mfa` + `captcha` | `mfa/xadmin.json`（与 `captcha/xadmin.json` 一致） | `xadmin-auth-extras-v` |
| `xadmin-open-platform` | `packages/xadmin-open-platform` | `open_platform` | `open_platform/xadmin.json` | `xadmin-open-platform-v` |
| `xadmin-integrations` | `packages/xadmin-integrations` | `integrations` | `integrations/xadmin.json` | `xadmin-integrations-v` |
| `xadmin-demo-seed` | `packages/xadmin-demo-seed` | `demo_seed` | `demo_seed/xadmin.json` | `xadmin-demo-seed-v` |
| `xadmin-market` | `packages/xadmin-market` | `plugin_market` | `plugin_market/xadmin.json` | `xadmin-market-v` |
| `xadmin-ldap` | `packages/xadmin-ldap` | `ldap` | `ldap/xadmin.json` | `xadmin-ldap-v` |
| `xadmin-ops` | `packages/xadmin-ops` | `ops_monitor` | `ops_monitor/xadmin.json` | `xadmin-ops-v` |
| `xadmin-datamask` | `packages/xadmin-datamask` | `datamask` | `datamask/xadmin.json` | `xadmin-datamask-v` |

所有官方 app 包声明 `xadmin-common>=0.3.0,<1`（与 `xadmin-devtools` 同口径），实际解析版本由
`uv.lock` 决定；`xadmin.json` 同时声明 `host` / `sdk` / `requires` / 契约主版本兼容面。包版本与平台
`server/const.py` 的 `VERSION` 互不绑定，包级 tag 绝不复用平台 `v*` tag。

## 二、官方包 wheel 发布（PyPI 兼容索引）

统一脚本：`scripts/release_pypi_artifacts.py`（`PACKAGE_SPECS` 与 required members / wheel
packages / 内部依赖区间）、`scripts/release_pypi_tags.py`（`TAG_PREFIXES`）、
`scripts/release_pypi_package.py`（`check` / `meta` / `check-tag` / `check-config` / `build` /
`publish`，默认 dry-run）。

命名双轨：`package.id` 是稳定包身份 / Django `app_label`，分发名是 PyPI / wheel 发布身份，两者
可不一致（如分发 `xadmin-chat` 内含 `message`、`xadmin-auth-extras` 内含 `mfa` + `captcha`）。
映射唯一事实源是 `release_pypi_artifacts.py::PACKAGE_SPECS` 与
`release_pypi_tags.py::TAG_PREFIXES`，不要按 `xadmin-<id>` 反推。

### 1. 本地 dry-run 校验与构建

```bash
cd xadmin-server
python scripts/release_pypi_package.py check --package xadmin-ai
python scripts/release_pypi_package.py meta --package xadmin-ai
python scripts/release_pypi_package.py check-tag --package xadmin-ai --version 1.0.0
python scripts/release_pypi_package.py build --package xadmin-ai --out-dir /tmp/xadmin-ai-dist
python scripts/release_pypi_package.py publish --package xadmin-ai --out-dir /tmp/xadmin-ai-dist --dry-run
# 多导入包成员（mfa + captcha）同样验证 wheel packages 与产物内容
python scripts/release_pypi_package.py build --package xadmin-auth-extras --out-dir /tmp/xadmin-auth-extras-dist
```

`check-tag` 要求 `GITHUB_REF_TYPE=tag` 且 `GITHUB_REF_NAME=<prefix><version>`（例如
`xadmin-ai-v1.0.0`）；平台 `v1.0.0`、裸版本、其他包 tag 均被拒绝。`publish` 不加 `--upload`
只做干跑，不读凭据、不上传；构建后自动校验 wheel/sdist 的文件名版本、METADATA、锁定依赖、
必需成员与是否混入非本包内容。

### 2. 真实上传（仅在用户明确授权后）

- 触发入口：`xadmin-server/.github/workflows/publish-pypi.yml`，`workflow_dispatch` 选择
  `package`（上述 13 个官方包与 devtools / cli / io），`dry_run=false`，**workflow ref 必须是对应
  专属 tag**。不要用平台 `v*` tag，也不要为同一包重复触发多条 workflow。
- 凭据：官方 app 包读取仓库 secrets `XADMIN_OFFICIAL_PUBLISH_URL` /
  `XADMIN_OFFICIAL_PUBLISH_TOKEN`（workflow 映射到脚本统一环境变量
  `XADMIN_PYPI_PUBLISH_URL` / `UV_PUBLISH_TOKEN`）；devtools / cli / io 仍使用各自
  `XADMIN_DEVTOOLS_*` / `XADMIN_CLI_*` / `XADMIN_IO_*` secrets。缺凭据真实发布 fail-fast，
  dry-run 不需要凭据。
- 发布顺序：`xadmin-common` 先于依赖它的官方包；同一 index 可安装后再推进后续包。
  每个包发布前已由 `check` 校验版本双事实源与依赖区间，产物生成 CycloneDX SBOM 与 GitHub
  构建溯源（attestation），真实发布后由 `verify-publish` 在全新临时 venv 从同一索引安装并
  校验版本 / 入口，再创建 `prerelease` 的 `<dist>-v<version>` Release（不进入 `releases/latest`）。
  `XADMIN_PYPI_PUBLISH_URL` 可指向公网或自建 PyPI 兼容索引（Basic Auth 源用
  `UV_PUBLISH_USERNAME` + `UV_PUBLISH_PASSWORD`，可选 `XADMIN_PYPI_CHECK_URL`）；
  自建仓库口径见 [self-hosted-registry.md](self-hosted-registry.md)。

### 3. 兼容与问题码

- `xadmin package validate` / `xadmin package check --host <ver>` 校验 `xadmin.json` 的
  `host` / `sdk` / `requires` / 契约主版本；不满足即 fail-fast（`XADM-PKG-20x`）。
- 破坏性变更必须升 `MAJOR`，并保留旧 `MAJOR` 至少一个宿主小版本的兼容窗口；`MINOR` /
  `PATCH` 向后兼容。

## 二之二、镜像 / Distro 级硬剥离（可选）

运行期 `PACKAGE_DISABLE` 只保证被摘包不进 `INSTALLED_APPS`，源码仍在镜像盘上。需要在镜像中
彻底移除被摘包源码时，生产镜像构建支持三个参数（由 `scripts/strip_disabled_packages.py` 在
stage-build 执行）：

- `--build-arg PACKAGE_DISABLE=open_platform,integrations`（逗号分隔；仅 `optional` 官方包可摘）；
- `--build-arg PACKAGE_PROFILE=standard`（`full`/`standard`/`minimal`，单一事实源
  `common/core/package/profiles.py`）；
- `--build-arg PACKAGE_LOCK=xadmin.lock`（读取锁内 `packageDisable`；`xadmin distro plan/build`
  支持 `--package-disable` 写入该字段，`xadmin distro verify` 对包集合/版本/指纹/模块集合对账）。

剥离后每个被摘包只保留 `xadmin.json` 清单（模块注册表仍需声明以隐藏遗留菜单/权限点），
成员 `pyproject.toml` 在该成员全部 app 被摘除时一并移除；`entrypoint.sh` 按实际仍含源码的
工作区成员动态重建 `PYTHONPATH`（被剥离成员不加入）。校验脚本：
`bash scripts/verify_package_trim_image.sh --disable open_platform`（构建 → 硬剥离断言 →
临时 PG/Redis 起服务 → check/migrate/load_init_json → 健康/登录/菜单/模块/404 → 重启复验 →
清理；`--no-build` 复用已有镜像）。

## 三、前端 bundle 构建与裁剪

官方包前端当前仍为 **bundled**，随宿主 `xadmin-client` 构建，不随 wheel 分发：

- 构建期环境变量（`xadmin-client/build/modulePrune.ts` + `scripts/module-manifest-sync.mjs`）：
  `VITE_MODULE_PRESET`（`core` / `standard` / `full`，默认 `full`）、`VITE_MODULE_ENABLE`、
  `VITE_MODULE_DISABLE`、`VITE_PACKAGE_DISABLE`（官方包 id，逗号分隔，归属模块并入停用集合；
  无模块包仅告警）。
- 镜像构建入口：`xadmin-client/.github/workflows/build-image.yml` 的 `workflow_dispatch`
  输入 `vite_module_preset` / `vite_module_enable` / `vite_module_disable` /
  `vite_package_disable`（透传到同名 `VITE_*` 环境变量）；也可本地直接
  `VITE_PACKAGE_DISABLE=open_platform pnpm build`（在 `xadmin-client/` 下）。
- 后端 `PACKAGE_DISABLE` 与前端 `VITE_PACKAGE_DISABLE` **需同组配置并重建前端镜像**，否则
  前端保留死代码且模块签名对账会提示不一致。
- 官方包独立前端资产以 **`.xadminpkg` 的 `frontend/` 目录**（或后续 runtime 扩展）为通道；
  不新增平行前端包格式。签名与信任根沿用 ADR-107 的统一归档签名策略。

### 4. 官方源码插件归档批量构建

开发期源码插件（`xadmin plugin install`）的官方归档统一由
`scripts/build_official_plugin_sources.py` 批量构建（单包仍可用 `scripts/build_plugin_source.py`）：

```bash
cd xadmin-server
python scripts/build_official_plugin_sources.py \
  --output-dir /tmp/xadmin-official-plugin-sources \
  --client-dir ../xadmin-client --format zip --force --json
```

- 可选包集合唯一来源：`common/core/package/availability.py::PACKAGE_PROFILES["minimal"]`
  （10 个 `backend.assembly="optional"` 官方包 id）与 `scripts/release_pypi_artifacts.py::PACKAGE_SPECS`
  （分发名 / 成员目录），不另存硬编码清单；缺清单 / 缺发布规格 / 清单校验失败均清晰报错。
- 输出布局：`<output-dir>/index.json` + `<output-dir>/<dist>/<dist>-src.<zip|tar.gz>` 与同名
  `.sha256` 旁路文件；`index.json` 记录每个包的 `package_id` / `version` / `dist` / `app` /
  `frontend`（`included` / `extensions` / `source`）/ `sha256` / `path` / `sha256_file` / `format` /
  构建信息（`file_count` / `archive_bytes` / `host_version` / `sdk_version`），无时间戳，可重复。
- 归档沿用 `build_plugin_source.py` 的确定性 zip/tar.gz 约定；`integrations` 声明无前端扩展，
  正常输出 `frontend.included=false`；声明了 `frontend.extensions` 但 client 对应目录缺失即 fail-fast。
- 输出目录非空需 `--force`，拒绝仓库根 / 其父目录 / 文件路径；先写临时 staging，全部成功后再替换，
  任一包失败不留下半成品并保留原输出目录。
- CI / 手动构建入口：`xadmin-server/.github/workflows/build-official-plugin-sources.yml`
  （`workflow_dispatch`，可选 `format=zip/tar.gz`，仅上传 Actions artifact；不创建 Release / tag）。

## 四、升级与回滚

### 1. wheel 升级（在线 / 镜像部署）

1. **备份**：升级前备份数据库与媒体目录（离线安装器使用既有备份脚本；否则按部署手册执行）。
2. **安装**：更新依赖锁定 / 镜像中的 wheel（`uv sync --locked`、`uv pip install` 或重建带新
   wheel 的镜像），确认 `xadmin-common` 与包版本满足清单 `requires` 与 `host` 区间。
3. **重启**：重启 `server`、`celery-worker`、`celery-heavy`（代码与配置均不热加载）。
4. **迁移与种子**：执行 `python manage.py migrate`；如包有新种子 / 菜单权限点，按仓库约定
   执行 `python manage.py load_init_json`（或相应 `seed_*` 命令）并复核。
5. **验证**：`GET /api/common/api/health`、`python manage.py xadmin package validate`、
   `python manage.py xadmin package list --json`；涉及多节点 / 离线组合时执行
   `python manage.py xadmin distro verify <xadmin.lock>`。

### 2. 回滚

1. 优先回退到上一版本 wheel / 镜像 tag 并重启服务（保持配置与数据目录）。
2. 若新版本包含破坏性迁移：回退镜像/wheel 后**恢复升级前数据库备份**；不手工回滚已发布
   迁移、不删除表。恢复后重启并执行健康检查与 `xadmin package validate`。
3. 离线安装器与包生命周期沿用既有链路：`xadmin package upgrade / remove / purge / restore`
   与 `xadmin.sh package ...`（校验归档与签名 → 解包 → 更新 `XADMIN_APPS` → 备份 DB/配置 →
   重启 → 迁移与种子；失败打印回滚指引）。`purge` 为显式备份 + 审计 + dry-run，`restore`
   按快照恢复，`remove` / 停用保留数据（ADR-108）。
4. 回滚后复跑 `xadmin distro verify <xadmin.lock>`，核对包集合 / 版本 / 指纹 / 模块集合；
   漂移 `XADM-PKG-438`、锁结构非法 `XADM-PKG-406`。

### 3. 兼容窗口与降级注意

- 兼容预检不通过即阻断升级（`host` / `sdk` / `requires` / 契约主版本）；确有显式覆盖需求须
  先备份并记录审计。
- 破坏性 `MAJOR` 升级保留旧 `MAJOR` 兼容窗口；同一宿主版本线可同时安装新旧主版本。
- 升级 / 回滚后不要跳过迁移与种子对账；数据保留口径见 ADR-108。

## 五、许可

- 官方包沿用宿主仓库同一许可（`xadmin-server/LICENSE`，MIT）；成员 `pyproject.toml` 与 wheel
  元数据随宿主许可声明，不引入独立许可；第三方依赖许可随其自身元数据与 SBOM 传递。
- 需要独立许可分发时按 ADR-111 §四触发条件复审。

## 六、验证与文档门禁

```bash
cd xadmin-server
uv lock --check
python scripts/release_pypi_package.py check --package xadmin-ai
python scripts/release_pypi_package.py check --package xadmin-auth-extras
python scripts/build_official_plugin_sources.py --output-dir /tmp/xadmin-official-plugin-sources --client-dir ../xadmin-client --force --json
uv run pytest tests/unit/scripts/test_release_pypi_package.py tests/unit/scripts/test_official_package_release.py tests/unit/scripts/test_build_official_plugin_sources.py -q
python scripts/verify_pypi_publish.py --package xadmin-ai --version <version> --index-url <index>
python scripts/check_release_channels.py
```

相关文档与门禁：`docs/ops/release-channels.md`（通道矩阵）、`docs/ci-gates.md`（门禁索引）、
`tests/unit/scripts/test_release_pypi_package.py`、`tests/unit/scripts/test_official_package_release.py`、
`tests/unit/scripts/test_build_official_plugin_sources.py`。
