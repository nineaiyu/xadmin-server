---
name: xadmin-pypi-release
description: xadmin Python 分发包（xadmin-common、xadmin-devtools、xadmin-cli、xadmin-io 与官方 app 包 xadmin-demo/chat/dataset/ai/approval/auth-extras/open-platform/integrations/demo-seed）发布到 PyPI 兼容 index 时使用：独立版本事实源、专属 tag、依赖发布顺序、dry-run 构建验包、SBOM/溯源、真实上传、干净 venv 复核与回退。Use when 用户明确要求发布、补发、核验或回退任一 PyPI 包。**边界：平台 vX.Y.Z 镜像发版交 xadmin-release；npm 交 xadmin-npm-release；安装器交 xadmin-installer-release；真实部署/升级交 xadmin-deploy；本 skill 不改代码实现、不擅自发版。**
---

# xadmin PyPI 分发包发布

> 本 skill 管理 Python 分发包（既有四包 + 官方 app 工作区成员包）的独立版本线与发布证据，不参与平台 `vX.Y.Z` 镜像发版。
> 发布前先读矩阵；版本、tag、依赖与工作流名以当前文件和矩阵为准，不凭历史版本号猜测。

## 一、范围与边界

- 适用：`xadmin-common`、`xadmin-devtools`、`xadmin-cli`、`xadmin-io` 与官方 app 包（`xadmin-demo` / `xadmin-chat` / `xadmin-dataset` / `xadmin-ai` / `xadmin-approval` / `xadmin-auth-extras` / `xadmin-open-platform` / `xadmin-integrations` / `xadmin-demo-seed`）的版本确认、tag 门禁、构建与验包、dry-run、真实上传、发布后干净环境安装与回退。
- 不适用：平台 server/client/web/docs 镜像与 Release → `xadmin-release`；npm 两包 → `xadmin-npm-release`；installer 资产 → `xadmin-installer-release`；真实主机部署/升级 → `xadmin-deploy`。
- 未获用户明确「发布 / 发版 / 打 tag」指令时，只做只读核验与 dry-run；不创建/推 tag，不上传，不改索引。
- 不在本 skill 内修改业务源码；版本同步、依赖范围或构建脚本的缺陷先回 `xadmin-backend-dev` 修复并补测试。

## 二、规则链与权威入口

1. 工作区根 `AGENTS.md`（§六 提交纪律、§七 安全禁区、§十二 skill 路由）。
2. `xadmin-server/AGENTS.md`（§二 常用命令、§七 提交纪律）；该仓「发布通道事实卡」。
3. `xadmin-server/docs/ops/release-channels.md`（唯一发布矩阵：版本源、tag、workflow、顺序、凭据入口）。
4. `xadmin-server/docs/ops/kernel-release.md`（common 的版本、changelog、SBOM/溯源与宿主升级边界）与 `xadmin-server/docs/ops/official-package-release.md`（官方 app 包版本、wheel 发布、前端裁剪与升级/回滚）。
5. `xadmin-server/packages/xadmin-{common,devtools,cli,io}/pyproject.toml` 与包版本源；`xadmin-server/.github/workflows/publish-kernel.yml`、`publish-pypi.yml`、`publish-xadmin-cli.yml`。
6. `xadmin-server/scripts/release_kernel.py`、`release_pypi_package.py`、`release_pypi_artifacts.py`、`release_pypi_tags.py` 及对应 `tests/unit/scripts/test_*pypi*.py`。

## 三、四个包的版本与 tag（互不相同）

| 包 | 版本来源（当前事实） | 专属 tag |
|---|---|---|
| `xadmin-common` | `packages/xadmin-common/common/__init__.py` 的 `__version__`（动态版本） | `common-vX.Y.Z` |
| `xadmin-devtools` | `packages/xadmin-devtools/devtools/xadmin.json` 的 `version`，须与 `pyproject.toml` 静态 `project.version` 相等 | `xadmin-devtools-vX.Y.Z` |
| `xadmin-cli` | `packages/xadmin-cli/xadmin_cli/__init__.py` 的 `__version__`，须与 `pyproject.toml` 相等 | `xadmin-cli-vX.Y.Z` |
| `xadmin-io` | `packages/xadmin-io/xadmin_io/__init__.py` 的 `__version__`，须与 `pyproject.toml` 相等 | `xadmin-io-vX.Y.Z` |
| 官方 app 包（`xadmin-demo` / `xadmin-chat` / `xadmin-dataset` / `xadmin-ai` / `xadmin-approval` / `xadmin-auth-extras` / `xadmin-open-platform` / `xadmin-integrations` / `xadmin-demo-seed`） | `packages/<dist>/<app>/xadmin.json` 的 `version`，须与成员 `pyproject.toml` 静态 `project.version` 相等 | `<dist>-vX.Y.Z` |

- `X.Y.Z` 从各包事实源读取，**不等于平台 `VERSION`**；四个包独立演进，不要求同版本、不随平台 `vX.Y.Z` 自动发布。
- `common-v*` 是既有 common 通道；其它包严禁使用平台 `v*` 或裸版本作为发布 tag。tag 必须打在默认分支（server 为 `dev`）且指向含本次版本与修复的提交。
- 发布 workflow 为 `workflow_dispatch` 刻意触发（非 push tag 自动上传）：真实发布必须选定**专属 tag 作为 ref** 且 `dry_run=false`；真实发布时 tag 门禁会检查 `GITHUB_REF_TYPE=tag`、`GITHUB_REF_NAME=<prefix><version>`，分支只能 dry-run。
- 依赖约束（当前）：devtools → common（`>=0.3.0,<1`）；cli → devtools（`>=1.0.0,<2`）；io → cli（`>=1.0.0,<2`）；官方 app 包 → common（`>=0.3.0,<1`）。升级依赖区间时同时改 `pyproject.toml`、发布脚本的 `PACKAGE_SPECS` 与测试，不能只改一处。

## 四、发布顺序（依赖先发布）

**common → devtools → cli → io**；官方 app 包在 common 就绪后按清单 `requires` 拓扑独立发布（如 `xadmin-demo-seed` 依赖 demo/approval/ai/dataset/message/open_platform）。每个包都要完成「真实上传 + 干净安装核验」再进入下游；不得先发依赖未就绪的下游。各包独立发布，不要求同一窗口一次做成；可按用户授权分批。

## 五、真实发布前必做

1. 明确授权：用户说清包与版本；核对本仓默认分支、目标 commit 与工作区归属，不卷无关脏改动。
2. 对每个待发包运行只读/构建校验（在 `xadmin-server` 根）：
   ```bash
   python scripts/release_pypi_package.py check --package <xadmin-devtools|xadmin-cli|xadmin-io>
   python scripts/release_pypi_package.py meta --package <包名>
   python scripts/release_pypi_package.py build --package <包名> --out-dir /tmp/xadmin-dist-<包名>
   python scripts/release_pypi_package.py publish --package <包名> --out-dir /tmp/xadmin-dist-<包名>   # 默认 dry-run
   ```
   common 用 `python scripts/release_kernel.py check` 与 `build --out-dir /tmp/kernel-dist`；其 changelog 顶部必须与当前版本匹配，破坏性变更显式标注。
3. 验包至少核对：wheel/sdist 文件名与版本、`METADATA` 的 Name/Version/Runtime 依赖、`Requires-Python`、wheel 包目录与 console entry point（cli 的 `xadmin`）、依赖区间与本表一致；不把 `dist/`、`build/`、SBOM 或 tarball 提交进仓。
4. 先走 workflow 的 dry-run（默认 `dry_run=true`，可在任意分支演练），确认版本校验、build/验包、SBOM、构建溯源的完整流程；真实上传只走 workflow，不本地 `twine upload` 绕过门禁。
5. 凭据/索引：目标为配置的 **PyPI 兼容 index**（公网 pypi.org 或团队私有源），不要假设只有公网。`publish-kernel.yml` 用 common 的 `KERNEL_PUBLISH_URL` / `KERNEL_PUBLISH_TOKEN` secrets（脚本内映射为 `XADMIN_COMMON_PUBLISH_URL` / `UV_PUBLISH_TOKEN`）；`publish-pypi.yml` 对 devtools / cli / io 使用 `XADMIN_DEVTOOLS_*` / `XADMIN_CLI_*` / `XADMIN_IO_*` 的 `_PUBLISH_URL` 与 `_PUBLISH_TOKEN`，官方 app 包统一使用 `XADMIN_OFFICIAL_PUBLISH_URL` / `XADMIN_OFFICIAL_PUBLISH_TOKEN`。缺失凭据 fail-fast，不减弱校验、不写死凭据。
6. workflow 选择与触发（以矩阵与 `gh workflow list` 为准）：
   - common：`publish-kernel.yml`，对 `common-vX.Y.Z` 的 ref 触发，`dry_run=false`；它会创建 `common-v*` GitHub prerelease 并附 SBOM（dry-run 不创建）。
   - devtools / cli / io 与官方 app 包：`publish-pypi.yml` 选 `package` 与 `dry_run`，对相应专属 tag ref 触发；`publish-xadmin-cli.yml` 是 cli 的薄包装，固定 `package=xadmin-cli`，同样校验专属 tag。不要为同一包同时触发两条路径。
7. 真实发布前确认前序依赖版本在该 index 上**可被解析安装**（不是仅本地 workspace 可导入），否则先发上游包。

## 六、发布后核验（必须留证据）

- 对每个包在**离开工作区、无仓库可编辑安装**的全新 venv 中，用目标 index 精确安装发布版本（不设本地路径依赖）：
  ```bash
  tmp=$(mktemp -d) && python -m venv "$tmp/venv" && "$tmp/venv/bin/pip" install --no-cache-dir \
    --index-url "$XADMIN_PYPI_INDEX_URL" "<分发名>==<版本>"
  "$tmp/venv/bin/python" -c "import <import名>; print(getattr(<import名>, '__version__', 'import ok'))"
  ```
  cli 另跑 `"$tmp/venv/bin/xadmin" --help`；common 可再做宿主导入烟测，但宿主升级与 pin/迁移验证交 `xadmin-deploy`。`XADMIN_PYPI_INDEX_URL` 从发布环境读取，不写入仓库/日志。
- 核验 index 元数据：版本实际存在、文件列表（wheel + sdist）、`requires_dist`、`Requires-Python`、SBOM/attestation 与 workflow run；不要用管理后台的「构建完成」代替安装验证。
- 依赖链验证：安装下游包会解析到刚发布的上游精确/兼容版本（记录 `pip freeze` 证据）；确保没有从 editable workspace 泄漏。
- 记录：包名/版本、tag 与 commit、workflow run URL、dry-run 与真实发布结果、index 文件与 install 输出、未验证项。
- 不在本 skill 里宣称「已发布」除非看到 index 版本与干净安装证据；只有 CI 绿不是发布完成。

## 七、回退与异常

- PyPI 版本不可覆盖/重传：发现问题不要尝试改同版本；按新补丁版本修复（必要时在 index 支持时 yank/deprecate，并取得用户授权）。版本号在代码中提升并重跑门禁。
- tag 打错/指向错 commit：不要移动/强推已发布 tag；停止并报告，确认后按新版本打正确 tag。
- workflow 失败：检查是否把 tag 作为 ref、tag 是否等于 `<prefix><version>`、HEAD 是否含 tag、版本源与 pyproject 是否一致、依赖区间、凭据/索引与 SBOM 步骤。不要通过 `--upload` 本地绕过。
- 缺依赖：按顺序补发上游包并用目标 index 验证；不要临时改依赖成品绕过门禁。
- 回滚已发布包：优先发布修复补丁；若需撤回 dist-tag/yank，先说明影响并取得用户明确同意；平台镜像回滚与真实升级回滚交 `xadmin-deploy`。
- 找不到凭据/权限、tag 规则不满足、验包失败 → 停止并输出具体失败步骤。

## 八、红线

- 不混用平台 `v*` 与包专属 tag；不发布到未经确认的 index；不将 token 写进仓库、命令历史或输出。
- 不跳过 dry-run/验包/SBOM/溯源，不用本地 `twine upload` 绕开 workflow；不忽略 fail-fast 凭据检查。
- 不覆盖已发布版本，不移动已推 tag，不 `--force` 默认分支，不 `--amend`；不删除未被用户确认的资源。
- 不把 workspace 可导入等同于干净安装通过；不把单测通过当发布成功。
- 不提交构建/测试产物；不改无关代码；不取消用户授权前提。

## 九、停止条件与交付

- 版本不一致、依赖未按顺序发布、tag 不符、验包/凭据/索引失败、干净安装失败、未获授权 → 停止。
- 交付至少包含：包与版本、tag→commit、workflow 结果、index 证据、干净 venv 安装输出、SBOM/溯源状态、未验证项与下一步（如依赖下游包）。

## 十、跨 skill 路由

- common 的宿主升级/pin/迁移真实执行 → `xadmin-deploy`；平台发布 → `xadmin-release`；npm → `xadmin-npm-release`；installer → `xadmin-installer-release`。
- 版本/打包/依赖实现问题 → `xadmin-backend-dev`；发布后运行时故障先 `xadmin-troubleshoot`。
- 本 skill 不接管五仓 `vX.Y.Z` tag 的创建与镜像推送。
