# xadmin 5.1.1 发布清单（发版台账）

> 状态行：2026-12-12 五仓 `v5.1.1` tag 已推送，镜像 / 安装包 / Release 资产全部产出，
> 阿里云镜像双平台同步成功；GitHub Actions 的 push 门禁与 tag 构建全部 success
> （基座镜像 workflow 一次 QEMU 抖动已登记 §六）。
> 本版为 5.1.0 之后的**补丁版本**，无表结构变更（未新增迁移），但**菜单 / 授权种子有变更**，
> 升级后需 `post_upgrade` 复灌。目标机干净安装 / 升级实测已于 2026-12-14 在 Linux 目标机完成
> （见 §三 / §五）。
> 上游背景：5.1.0 发布后累积的菜单权限种子修复、大屏导出与嵌页兼容改动先在 main 验证，
> 以补丁版本收口交付。

## 一、发布结论

**已发布（2026-12-12）**。本版主体是**菜单与授权种子修复**、**大屏快照导出增强**与
**同源 iframe 嵌页兼容**；前后端均无数据库迁移，`migrate` 无待应用，存量 5.x 库直接升级，
不涉及清库 / 回灌。本机已用 `xadmin-server:5.1.1` 镜像在全新库完成迁移与健康检查；
目标机干净安装 / 5.1.0 → 5.1.1 / 4.2.5 legacy 升级已于 2026-12-14 补测完成（见 §三 / §五）。

## 二、改动清单

| 仓库 | 分支 | 内容 |
|------|------|------|
| `xadmin-server` | main | 菜单按域三级分组并补齐角色授权祖先链；补全种子默认角色与审计员只读审计面授权、清理空目录授权（修复管理员缺页 / 页内 403 / 演示角色错页）；同源 iframe 放开 `X-Frame-Options`；大屏自定义 HTML 窗格支持快照封面图；AI 存量会话归组补齐；容器入口原样转发管理命令参数；重新生成中英词条并新增词条同步门禁；大屏主题归一化拆出独立模块 |
| `xadmin-client` | main | 菜单分组全量适配与视觉基线重录；同源 iframe 不再施加沙箱；大屏快照长图补全内容并新增页面截图导出；空目录不再按路径猜页面组件；AI 工具目录入口收进指令执行面板头部；Vue 3.5.47（过渡收尾渲染崩溃修复）；容器基础镜像更新；E2E 分片跑批 / 时序加固 / 隔离清单校验顺序修正 |
| `xadmin-installer` | main | 无代码改动（随 tag 产出 5.1.1 安装包资产） |
| `xadmin-web` | main | 无独立改动（随 client 镜像产出 5.1.1） |
| `xadmin-docs` | main | `guide/demo.md` 的 `VERSION=v5.1.1`（构建时注入版本，仓库内同步为当前发布版本） |

版本号同步面（共 10 处）：`server/const.py`、`server/README.md`、`docs/ops/deployment.md`、
`docs/schema/openapi.json`、client `package.json`、`public/platform-config.json`、
`contract/openapi.json`、client `README.md`、工作区根 `README.md`、`xadmin-docs/guide/demo.md`；
另更新 `CHANGELOG.md`（归档 5.1.0 并新增 5.1.1 条目）。
安装器 `static.env` 保持 `dev`，由 release tarball 按 tag 注入。

## 三、验证状态（发布前）

| 面 | 命令 / 方式 | 结果 |
|----|-------------|------|
| 版本同步 | `pnpm check:version` | ✅ 前后端 / 平台配置 / 文档站版本均为 5.1.1 |
| 契约镜像 | `pnpm check:contract` | ✅ 服务端 `docs/schema/openapi.json` 与前端 `contract/openapi.json` 一致 |
| 文档门禁 | `check_doc_facts` / `check_doc_index` / `check_doc_paths` / `check_doc_size` / `check_ledger_ids` | ✅ 通过（版本事实 2 处已同步，大屏台账已登记索引） |
| 工作区一致性 | `python3 xadmin-server/scripts/workspace_health.py --tier fast` | ✅ 35 pass / 0 fail / 0 missing（1 项 fast 档按设计降级跳过重门禁） |
| 种子校验 | `python manage.py load_init_json --check` | ✅ 0 error / 2 warning（跨应用混合归属页 `UserInfo`、1 个未声明字典编码，均为既有白名单口径） |
| 契约类型 | `pnpm check:openapi-types` | ✅ 生成类型与 `contract/openapi.json` 一致 |
| 后端单测 / 静态 | GitHub Actions `Unit Tests` / `Lint Code`（main `85aec46b`） | ✅ 均 success |
| 前端单测 / 类型 / Lint | GitHub Actions `Lint Code`（main `84485e30f`，含 vitest / typecheck / eslint / `check:*`） | ✅ success（契约校验改为检出服务端 main 后通过） |
| 前端 E2E | GitHub Actions `E2E Tests`（main `84485e30f`，matrix 分片 + smoke / visual） | ✅ success |
| 目标机干净安装 | 安装器 `./xadmin.sh install && start` | ✅ 已完成（2026-12-14，远端 CentOS 7.9）：`CURRENT_VERSION=5.1.1`，容器全部 healthy，health 全 true |
| 目标机升级 | `./xadmin.sh upgrade v5.1.1`（自 5.1.0 库） | ✅ 已完成（2026-12-14，远端）：备份 → 升级 → `post_upgrade`，health 全 true；另复跑 4.2.5 legacy 原地升级（PG16→17 + legacy_align，`upgrade_check=up-to-date`） |

## 四、发布步骤（tag 顺序）

0. **前置**：CI 全绿；本台账 `§三` 回填；`git -C <repo> status --short` 确认待发布提交已推送。
1. `v5.1.1`（`xadmin-server`）：版本门禁（tag ↔ `const.py` ↔ client `package.json`）→ 依赖审计 +
   SBOM → OpenAPI 导出 → Trivy 扫描 → 多架构构建推送 → Release 资产。
2. `v5.1.1`（`xadmin-client`）：单测 + 静态门禁 → 依赖审计 + SBOM → Trivy → 多架构构建推送。
3. `v5.1.1`（`xadmin-web`）：等待 client 镜像后产出（workflow 内置有界等待）。
4. `v5.1.1`（`xadmin-docs`）：多架构构建推送。
5. `v5.1.1`（`xadmin-installer`）：生成 `xadmin-installer-v5.1.1.tar.gz` + `.md5`，
   `sync-image-mirror` 同步阿里云（server / web 必需、docs 可选）。
6. 打 tag 命令（各仓默认分支）：

```bash
git tag v5.1.1 && git push origin v5.1.1
```

实际 tag 指向：server `85aec46b` / client `84485e30f` / web `c3f3397` / docs `a879dc1` /
installer `9510129`。

> 只有用户明确指示时才打 tag。顺序即正确性：web 依赖 client 镜像，installer 的镜像同步依赖
> server / web 已产出。tag 事件偶发不触发时用 `gh workflow run "Build and Push Image" --ref v5.1.1`
> 补跑；同步失败用 `gh workflow run sync-image-mirror.yml -R nineaiyu/xadmin-installer -f version=5.1.1`
> （rerun 走 tag 上的旧工作流，不适用）。

## 五、发布后验证（已回填）

| 项 | 证据 |
|----|------|
| 阿里云镜像 | `xadmin-server:5.1.1` / `xadmin-web:5.1.1` / `xadmin-docs:5.1.1` 均同步成功，`imagetools inspect` 显示 `linux/amd64` + `linux/arm64` 双平台（server index digest `sha256:cc231aa…`）；client 镜像按设计不入阿里云，web 构建成功（`FROM client:5.1.1`）即证明其可用 |
| 安装包 | `xadmin-installer-v5.1.1.tar.gz` 内 `static.env` 为 `export VERSION=5.1.1`；`md5 -q` = `4090fbe0f576ef0978542611c2513b72`，与 Release 的 `.md5` 一致 |
| Release 资产 | server：`openapi.json`（3.99 MB）/ `sbom-server.cdx.json` / `quick_start.sh`；client：tar.gz（6.98 MB）+ `.md5` + SBOM；docs：tar.gz（4.48 MB）+ `.md5`；installer：tar.gz（142 KB）+ `.md5`；web 仅镜像 |
| 本机镜像冒烟 | 从阿里云拉取 `xadmin-server:5.1.1`（arm64，digest 与索引一致）挂载临时配置，在全新库执行 `migrate` → `OK`；`/api/common/api/health` 返回 `status/db/redis/storage = true`，`celery = false`（未起 worker，属预期） |
| 目标机干净安装 | ✅ 已完成（2026-12-14）：远端 CentOS 7.9 执行 `./xadmin.sh install && ./xadmin.sh start`，`CURRENT_VERSION=5.1.1`，server/web/celery/PG/Redis 全部 healthy，health 全 true |
| 目标机升级 | ✅ 已完成（2026-12-14）：远端 5.1.0 → 5.1.1（`./xadmin.sh upgrade v5.1.1`，含 DB/配置备份与 `post_upgrade`）health 全 true；另以 4.2.5 旧库复跑 `INPLACE_ALIGN=1 ./xadmin.sh upgrade v5.1.1`，PG16→17、`legacy_align`、`upgrade_check=up-to-date` |

> 目标机实测环境：192.168.0.111（CentOS 7.9 / 6C / 7G / Docker 27.2.0）。细节与 k6 首轮见
> 工作区巡检报告 §17.5（临时文档，不随仓库提交）。

## 六、已知边界与遗留

- **菜单结构变化**：按域三级分组后，演示角色与默认角色按新祖先链重新授权；老库升级务必确认
  `post_upgrade` 已执行（安装器内置），否则可能出现菜单入口缺失或页内 403。
- **补丁版本包含少量功能增强**（大屏快照封面 / 页面截图导出、AI 工具目录入口调整），
  与「纯修复」语义不完全一致，需在 Release 说明中写明。
- **基座镜像 workflow 有一次红灯**：client `Build and Push Base Image` 在 `29cf7841` 失败
  （多架构构建中 `pnpm install --frozen-lockfile` 以 SIGILL / exit 132 退出）；同一 Dockerfile 与
  lockfile 当日此前 9 次均成功，版本号变更不改变依赖解析，判定为 QEMU 模拟抖动。
  `Dockerfile` 仍固定上一成功基座 `20261212_102926`，本次 tag 构建全部成功，发布不受影响；
  如需清理红灯可手动重跑该 workflow。
- **目标机实测已收口（2026-12-14）**：Linux 目标机完成 5.1.1 干净安装、5.1.0 → 5.1.1 升级、
  4.2.5 legacy 原地升级（PG16→17 + `legacy_align` + `upgrade_check=up-to-date`），证据见 §三 / §五。
- 安装器 `static.env` 仓库内仍为 `dev`（约定），由 release tarball 打包时按 tag 注入。

## 七、发布链路两处热修（2026-12-12）

1. **xadmin-docs `docs-build.yml`**：跨仓检出 `xadmin-server`（两处）与 `xadmin-client` 的
   `ref` 由 `dev` 改为 `main`。根因：`dev` 分支停在 5.1.0，首次 Docs Build 因 `demo.md`
   的 `VERSION=v5.1.1` 与服务端 `dev` 的 `VERSION=5.1.0` 事实不一致而红。
2. **xadmin-client `lint-code.yml`**：`XADMIN_SERVER_REF` 由 `dev` 改为 `main`。根因同上——
   契约镜像（客户端 `openapi.json` 5.1.1）与服务端 `dev` 契约源（5.1.0）不一致，
   `Metadata contract mirror is in sync` 步骤红。
3. 两处修复后 push 触发的门禁转绿（基座镜像 workflow 例外见 §六）；tag 构建
   （server / client / web / docs / installer）与阿里云同步全部 success。`dev` 与 `main`
   已于 2026-12-13 对齐（server `f82b0838` / client `8ec0513fe`），DEV-TASKS #16 收口；
   此后的质量治理提交留在 `dev`，随下一补丁发布再合 `main`。

## 八、制品与供应链核验（2026-12-13）

按 `docs/ops/kernel-release.md` §六「消费者如何验证」对 v5.1.1 做一次真实发布物核验，
同时确认四仓 Release 资产、版本注入与镜像索引摘要。

**1. Release 资产与哈希对账**

| 仓库 | 资产 | 结果 |
|---|---|---|
| xadmin-server | `openapi.json` / `quick_start.sh` / `sbom-server.cdx.json` | 齐全 |
| xadmin-client | `xadmin-client-v5.1.1.tar.gz` + `.md5` + `sbom-client.cdx.json` | MD5 `0c30e293…fb795` 一致 |
| xadmin-installer | `xadmin-installer-v5.1.1.tar.gz` + `.md5` | MD5 `4090fbe0…13b72` 一致 |
| xadmin-docs | `xadmin-docs-v5.1.1.tar.gz` + `.md5` | MD5 `ec22fe1a…4a315` 一致 |

**2. 版本注入**：client 包内 `version.json` = `5.1.1`；installer `static.env` 的
`VERSION=5.1.1`（release tarball 已按 tag 注入）；docs 站 `guide/demo.html` 版本事实 = `v5.1.1`。

**3. 镜像索引摘要（Docker Hub，多架构）**

- `nineaiyu/xadmin-server:5.1.1` → index `sha256:0643fa9b…63b2`（amd64 `27f6b7ab…8a41` / arm64 `6bb1e023…3861`）
- `nineaiyu/xadmin-client:5.1.1` → index `sha256:def652ae…e037`（amd64 `1d0d8df6…a46b` / arm64 `cb23b679…af79`）

**4. SBOM 核验**

- client：CycloneDX 1.7 / 927 组件，关键版本与本仓一致（vue 3.5.47、element-plus 2.14.9、
  pinia 4.0.3、vue-router 5.6.1、typescript 6.0.3、vite 8.3.5）。
- server：**发现缺陷**——随版发布的 `sbom-server.cdx.json` 只有 28 个组件且全部为
  pip-audit 工具链自身依赖，不含 Django / Celery / DRF / psycopg。根因：`build-image.yml`
  的 `pip-audit` 漏传 `-r requirements.txt`，审计面落在 CI runner 环境。已修复为
  `pip-audit -r requirements.txt -f cyclonedx-json`，并补守护测试（`test_kernel_release.py`）；
  本地按修复后命令重生成：144 个组件，含 Django 6.0.11 / celery 5.6.3 / psycopg 3.3.10 /
  djangorestframework 3.18.3，`No known vulnerabilities found`。

**5. 构建溯源（attestation）**

公开 API 可查到两个镜像索引摘要的 attestation（`/repos/<repo>/attestations/sha256:<digest>`
均返回记录）。本机 `gh` 未登录（`GH_TOKEN` 缺失），`gh attestation verify` 未执行；
2026-12-14 复核仍未登录，待登录后按 `docs/ops/kernel-release.md` §六 补跑并回填：

```shell
gh attestation verify oci://docker.io/nineaiyu/xadmin-server@sha256:0643fa9b... -R nineaiyu/xadmin-server
gh attestation verify oci://docker.io/nineaiyu/xadmin-client@sha256:def652ae... -R nineaiyu/xadmin-client
```

**6. 内核包 Release**：`common-v*` Release 尚未触发（近 10 个 Release 无该 tag），
内核 wheel / sdist 的 SBOM 与溯源核验留待内核包发布时按同节流程执行。

**处置**：server SBOM 的生成修复随下一个发布窗口生效；本版 SBOM 不代表服务端运行时依赖，
安全审计应以镜像内 `requirements.txt` 或修复后重新生成的 SBOM 为准。
