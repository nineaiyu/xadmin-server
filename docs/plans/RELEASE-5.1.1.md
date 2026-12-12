# xadmin 5.1.1 发布清单（发版台账）

> 状态行：准备中——版本号与台账已就绪，等待 GitHub Actions 全绿后按序打 tag（server → client →
> web → docs → installer）。本版为 5.1.0 之后的**补丁版本**，无表结构变更（未新增迁移），
> 但**菜单 / 授权种子有变更**，升级后需 `post_upgrade` 复灌。
> 上游背景：5.1.0 发布后累积的菜单权限种子修复、大屏导出与嵌页兼容改动先在 main 验证，
> 以补丁版本收口交付。

## 一、发布结论

**可发布（前提：CI 全绿 + 目标机安装 / 升级实测）**。本版主体是**菜单与授权种子修复**、
**大屏快照导出增强**与**同源 iframe 嵌页兼容**；前后端均无数据库迁移，
`migrate` 预期无待应用，存量 5.x 库直接升级，不涉及清库 / 回灌。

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
| 后端单测 / 静态 | GitHub Actions `Unit Tests` / `Lint Code`（main） | ⏳ 等待 CI 完成 |
| 前端单测 / 类型 / Lint | GitHub Actions `Lint Code`（含 vitest / typecheck / eslint / `check:*`） | ⏳ 等待 CI 完成 |
| 前端 E2E | GitHub Actions `E2E`（matrix 分片 + smoke / visual） | ⏳ 等待 CI 完成 |
| 目标机干净安装 | 安装器 `./xadmin.sh install && start` | ⏳ 待执行（发版前必做） |
| 目标机升级 | `./xadmin.sh upgrade v5.1.1`（自 5.1.0 库） | ⏳ 待执行（含 `post_upgrade` 种子复灌与备份证据） |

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

> 只有用户明确指示时才打 tag。顺序即正确性：web 依赖 client 镜像，installer 的镜像同步依赖
> server / web 已产出。tag 事件偶发不触发时用 `gh workflow run "Build and Push Image" --ref v5.1.1`
> 补跑；同步失败用 `gh workflow run sync-image-mirror.yml -R nineaiyu/xadmin-installer -f version=5.1.1`
> （rerun 走 tag 上的旧工作流，不适用）。

## 五、发布后验证（待回填）

| 项 | 证据 |
|----|------|
| 阿里云镜像 | `xadmin-server:5.1.1` / `xadmin-web:5.1.1` / `xadmin-docs:5.1.1` 双平台同步结果 |
| 安装包 | 包内 `static.env` 为 `export VERSION=5.1.1`；`md5` 与 Release `.md5` 一致 |
| Release 资产 | server：`openapi.json` / SBOM / `quick_start.sh`；client / docs / installer：tar.gz + `.md5` |
| 目标机干净安装 | 容器 healthy、`/web/health/` 200、`/api/common/api/health` 四项 true、菜单与权限点完整 |
| 目标机升级 | `CURRENT_VERSION=5.1.1`、`migrate: No migrations to apply`、`post_upgrade 完成`、升级前备份路径、升级后菜单无缺失 / 无 403 |

## 六、已知边界与遗留

- **菜单结构变化**：按域三级分组后，演示角色与默认角色按新祖先链重新授权；老库升级务必确认
  `post_upgrade` 已执行（安装器内置），否则可能出现菜单入口缺失或页内 403。
- **补丁版本包含少量功能增强**（大屏快照封面 / 页面截图导出、AI 工具目录入口调整），
  与「纯修复」语义不完全一致，需在 Release 说明中写明。
- 目标机 CPU / 资源类现象仍按 5.1.0 台账口径处置（宿主层问题与应用容器无关）。
- 安装器 `static.env` 仓库内仍为 `dev`（约定），由 release tarball 打包时按 tag 注入。
