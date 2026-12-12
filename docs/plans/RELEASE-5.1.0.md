# xadmin 5.1.0 发布清单（发版台账）

> 状态行：2026-12-12 五仓 `v5.1.0` tag 已推送，镜像 / 安装包 / Release 资产全部产出，
> 阿里云镜像仓同步成功；**发布过程中修复两处发布链路阻塞**（server 扫描配置缺验证码票据密钥、
> docs 镜像内 bash 专属参数展开），server 与 docs 删旧 tag 重打，client / web / installer 沿用最初 tag。
> 目标机（CentOS 7 / VMware）完成「5.1.0 干净安装」与「5.0.2 → 5.1.0 升级」两条实测。
> 上游背景：5.0.2 的热修按 `isSecureContext` 判定 Secure Cookie，实测仍有 WebKit（Linux）场景
> 因 `http://localhost` 被当成安全上下文而丢 Cookie，本版改为「仅 https 才下发 Secure」。

## 一、发布结论

**可以发布**。本版主体是 5.0.2 之后的**依赖与容器基础镜像升级**、**E2E 治理（matrix 分片 +
登录会话复用）**与**认证 / 人机验证链路的稳定性修复**。**无表结构变更**：升级实测中
`migrate` 输出 `No migrations to apply`。

## 二、改动清单

| 仓库 | 分支 | 内容 |
|------|------|------|
| `xadmin-server` | main | 依赖补丁升级；容器基础镜像升级（Python 3.14 线）；验证码来源白名单覆盖并行分片前端端口（`tests/settings_e2e.py`）；发布扫描 CI 配置补 `CAPTCHA_TICKET_SECRET` / `CAPTCHA_TICKET_AUDIENCE`（热修，见 §四） |
| `xadmin-client` | main | 依赖升级（14 包）；E2E 改 4 分片 matrix + 会话复用（进程级凭据缓存、API 取号、身份切换校验）；**认证 Cookie 的 `Secure` 改为「安全上下文 + https」才下发**（修复 WebKit 下登录 200 但会话 Cookie 不落地）；登录后应用壳兜底（会话已建立但 SPA 路由挂起时硬跳一次）；验证码滑块拖拽 / 点选图加固；顶部进度条采样改 `MutationObserver` + 内联 opacity；分栏重置改为点击重置按钮元素；隔离清单恢复执行，仅保留 1 条 webkit 阶梯用例 |
| `xadmin-installer` | main | 无代码改动（随 tag 产出 5.1.0 安装包资产） |
| `xadmin-web` | main | 无独立改动（随 client 镜像产出 5.1.0） |
| `xadmin-docs` | main | 镜像内版本归一化改用 POSIX 参数展开 `${VERSION#v}`（热修，见 §四）；`guide/demo.md` 的 `VERSION=v5.1.0` 由构建注入 |

## 三、验证状态（发布前）

| 面 | 命令 / 方式 | 结果 |
|----|-------------|------|
| 前端 E2E 全量 | `pnpm test:e2e:parallel`（4 分片 matrix，main 推送） | ✅ smoke / auth-cookie-mode / visual / 4 分片全部 success（run 48802750253） |
| 前端 Lint | `Lint Code`（eslint / prettier / stylelint / 全部门禁 / 覆盖率） | ✅ success（run 48802750277） |
| 前端单测（改动面） | `pnpm vitest run src/utils/auth.spec.ts` | ✅ 18 用例通过（含新增 Secure 口径 3 例） |
| 前端类型 | `pnpm typecheck` | ✅ 通过 |
| 后端单测 / Lint | `Unit Tests` / `Lint Code`（main） | ✅ success |
| 工作区一致性 | `python3 xadmin-server/scripts/workspace_health.py --tier fast` | ✅ 0 fail / 0 missing |
| 版本同步 | `pnpm check:version` | ✅ 前后端与平台配置均为 5.1.0 |
| 隔离清单 | `node scripts/check-quarantine.mjs` | ✅ 1 条（webkit「失败阶梯」，到期 2027-03-31） |

## 四、发布步骤（tag 顺序）与两处热修

1. `v5.1.0`（`xadmin-server`）：版本门禁（tag ↔ `const.py` ↔ client `package.json`）→ 依赖审计 +
   SBOM → OpenAPI 导出 → Trivy 扫描 → 多架构构建推送 → Release 资产。
2. `v5.1.0`（`xadmin-client`）：单测 + 静态门禁 → 依赖审计 + SBOM → Trivy → 多架构构建推送。
3. `v5.1.0`（`xadmin-web`）：等待 client 镜像后产出（workflow 内置 40 分钟有界等待）。
4. `v5.1.0`（`xadmin-docs`）：多架构构建推送。
5. `v5.1.0`（`xadmin-installer`）：生成 `xadmin-installer-v5.1.0.tar.gz`（包内 `VERSION=5.1.0`）
   + `.md5`；`sync-image-mirror` 同步阿里云（server / web 必需、docs 可选）。

**热修 1（server）**：首次构建在 `security-scan` 的「Prepare CI database」失败——
最小 `config.yml` 缺 `CAPTCHA_TICKET_SECRET`，`DEBUG=false` 下 `captcha.E002` 直接拒启。
修复：在 workflow 生成的配置中补 `CAPTCHA_TICKET_SECRET` 与 `CAPTCHA_TICKET_AUDIENCE`
（本地以测试栈 PG 复现 `migrate` 与 `spectacular` 均 exit 0）→ 合并 main → 删除旧 tag 重打。
**热修 2（docs）**：镜像构建在 `RUN sed ... ${VERSION/v/} ...` 处报 `Bad substitution`——
bash 专属参数展开在 Dockerfile 的 `/bin/sh`（dash）不可用。修复：改 POSIX `${VERSION#v}`
（`sh` 下带/不带 v 均验证通过）→ 推送 main → 删除旧 tag 重打。

> 两个热修只改发布链路文件（workflow / Dockerfile），应用代码与最初 tag 一致；因此
> server / docs 的 tag 指向新提交，client / web / installer 保持原提交。

## 五、发布后验证

| 项 | 证据 |
|----|------|
| 阿里云镜像 | `xadmin-server:5.1.0` / `xadmin-web:5.1.0` / `xadmin-docs:5.1.0` 均同步成功，日志逐项打印 `linux/amd64 linux/arm64` 双平台；client 镜像按设计不入阿里云（仅作 web 构建底座） |
| 安装包 | 包内 `static.env` 为 `export VERSION=5.1.0`；`md5 -q` 与 Release 的 `.md5` 一致（`eb5dc988…`） |
| Release 资产 | server：`openapi.json` / `sbom-server.cdx.json` / `quick_start.sh`；client / docs / installer：各自 tar.gz + `.md5`、SBOM；web：仅镜像 |
| 目标机干净安装 | CentOS 7（VMware，6 vCPU）：5 容器 healthy；`/web/health/` 200；`/api/common/api/health` 的 db/redis/celery/storage 全 `true`；`capabilities` / 临时令牌 / 验证码 challenge 正常；配置自动补齐 `SECRET_KEY` / `CAPTCHA_TICKET_SECRET` / `ALLOWED_HOSTS`；浏览器访问登录页完整渲染 |
| 目标机升级 | 先安装 5.0.2，再在 5.1.0 安装器目录执行 `./xadmin.sh upgrade v5.1.0`：`CURRENT_VERSION=5.1.0`；`migrate: No migrations to apply`；`post_upgrade 完成`；升级前自动备份 `/data/xadmin/db_backup/xadmin-5.0.2-2026-12-12_17:33:39.dump`（992K）与 `config-5.0.2-…conf`；升级后容器全部 healthy、health 全 `true`、server 日志无 error；`identity_userinfo` 1 行与 `django_migrations` 92 条保持；回滚指引正常打印（含真实备份路径） |

## 六、已知边界与遗留

- **隔离清单仍有 1 条**：`captcha-risk` 的「失败阶梯」在 webkit 下受环境时序影响，登记至
  2027-03-31；其余验证码用例已恢复执行并在 Linux webkit 全绿。
- **验证码开启下的登录验收口径**：浏览器自动化无法完成人机验证，登录链路以「能力清单 +
  临时令牌 + 验证码 challenge + 登录页真实渲染」为验收证据（与 5.0.2 同口径），未做真实账号密码
  的浏览器闭环登录。
- **目标机 CPU 卡死为宿主机层面**：清理旧栈期间整机失联，重启后查 `/var/log/messages` 无 OOM /
  hung task / soft lockup，判定为 VMware 宿主机资源争抢叠加镜像拉取 IO；非应用容器失控
  （重启后安装与升级全程负载峰值约 3.8，容器稳定 healthy）。
- **非交互升级会清理旧镜像**：本次无人值守升级用 `yes` 确认，连带清理了 5.0.2 镜像；真实交互
  升级该项默认为 `n`，会保留旧镜像供离线回滚。
- 安装器 `static.env` 仓库内仍为 `dev`（约定），由 release tarball 打包时按 tag 注入。
