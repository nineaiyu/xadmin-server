# AGENTS.md — xadmin-server（后端）

> 继承 [工作区根](../AGENTS.md)；优先级：用户当前指令 > 本文件 > 工作区根。
> 施工前先读 [ai-dev-playbook.md](docs/ai-dev-playbook.md) 的通用开工协议与对应章节，
> 按任务从 [.agents/skills/README.md](.agents/skills/README.md) 加载 `xadmin-*` skill。
> 本文件只留后端导航、红线与发布事实卡；命令全表、门禁清单和长步骤在链接文档。

## 一、导航

| 需要 | 去哪 |
|---|---|
| 文档地图 / 架构 / 二开 / 运维 | [docs/README.md](docs/README.md) |
| 按任务施工（步骤、样例、完成判据） | [ai-dev-playbook.md](docs/ai-dev-playbook.md) |
| 全部门禁与 CI 归属 | [ci-gates.md](docs/ci-gates.md) |
| 排障 / 静默失效 / 假失败 | [dev-pitfalls.md](docs/dev-pitfalls.md) |
| 扩展处方 / 组件与扩展点 | [recipes.md](docs/guide/recipes.md) · [component-handbook.md](docs/architecture/component-handbook.md) |
| 权限 / 菜单 / 字段权限 | [permission.md](docs/architecture/permission.md) · [menu-maintenance.md](docs/guide/menu-maintenance.md) |
| 升级 / 存量库 / 内核包 | [upgrade-stock.md](docs/ops/upgrade-stock.md) · [kernel-package.md](docs/architecture/kernel-package.md) |

**仓库地图（只列定位）**：`server/` 是工程装配与 `const.py` 的 `VERSION`；顶层仅 7 个 app：
`audit/` `file/` `identity/` `notifications/` `settings/` `system/` `task/`，
另有 `extensions/`（扩展资产）与 `loadjson/`（平台种子）；官方 app 已全部迁入 `packages/xadmin-*`
（`xadmin-ai/ai`、`xadmin-approval/approval`、`xadmin-auth-extras/{mfa,captcha}`、`xadmin-chat/message`、
`xadmin-dataset/dataset`、`xadmin-demo/demo`、`xadmin-demo-seed/demo_seed`、`xadmin-devtools/devtools`、
`xadmin-integrations/integrations`、`xadmin-open-platform/open_platform`、`xadmin-market/plugin_market`）；
`packages/xadmin-common/` 是内核包（导入名 `common`），`xadmin-cli` / `xadmin-io` 为分发包；
`<app>/seeds/` 是应用种子；`ops/` `scripts/` `tests/` `locale/` `docs/` 分别是运维、门禁、测试、译文与文档。
完整目录职责见 `docs/architecture/handbook-backend.md`。

## 二、后端红线

1. **元数据 / 序列化器**：有 `table_fields` 或 `filterset_class` 的 ViewSet 必须同时混入
   `SearchFieldsAction` + `SearchColumnsAction`（否则列元数据缺失，出现有数据但空单元格）；
   业务模型用 `BaseModelSerializer`，`upload` 关联写路径空值 None 安全，字典驱动字段要测写入，
   列表查询默认 `select_related` / `prefetch_related`。
2. **权限点是数据**：新增 action / 视图要同步**所属应用**的 `seeds/menu.json` 与
   `seeds/menumeta.json`（平台级目录 / 跨域页面才落 `loadjson/`），并跑
   `sync_menu_permissions --update-seed` / `--dry-run`（缺口 0）。同一 `(path, method)` 只允许一个
   权限码；共享端点用 `@shared_permissions` 声明，由 `tests/unit/common/test_core_permission.py`
   守护。新增 app 还要进 `config.yml` 的 `XADMIN_APPS`，否则 seeds 被静默忽略。
3. **契约 / 错误码 / i18n**：接口或元数据形状先改 `docs/schema/*.json`，再改代码，最后前端
   `pnpm sync:contract`；新错误码先登记 `docs/exception-handling.md`，业务失败用 `ApiResponse`
   的 `code != 1000` + `detail`；新增 `_()` 文案补 `locale/zh/LC_MESSAGES/django.po`。
4. **模型与迁移**：用 `DbAuditModel` / `DbUuidModel`，回收站用软删，`Meta.ordering` 影响默认序；
   初始 `0001_initial` 是基线，不改已发布迁移，结构变化就 `makemigrations`。6.0.0 不兼容旧表名 /
   旧数据（[ADR-113](docs/adr/ADR-113-source-plugin-model-ownership.md)）：4.x / 5.x 存量库统一按
   [upgrade-stock.md](docs/ops/upgrade-stock.md)「备份 → 清库重建 → 按需回灌」，全新空库直接
   `migrate` → `post_upgrade`。改种子后先 `load_init_json --check`，再复灌并重启。
5. **docstring / 缓存 / 裁剪 / 行数**：视图类与 `@action` 的 docstring 首行 = 菜单显示名
   （精炼名词短语、≤24 字、不带句号）；缓存键用单文件前缀并登记
   （`scripts/check_cache_keys.py --strict`）；新模块入口在 `ModuleSpec` 声明（含 `ws_routes`）；
   单文件 ≤500 行、单函数 ≤100 有效代码行，超限按域拆分、不加豁免。

## 三、验证与收工

- **常用命令**：依赖 `uv sync --all-groups`；起栈 `bash ops/dev_up.sh --with-demo --hot`；
  测试栈 `docker compose -f compose.test.yml up -d`；全量 `uv run pytest -n auto`；
  完整命令与迁移 / 种子 / 同步命令见 [playbook](docs/ai-dev-playbook.md) 与 [docs 索引](docs/README.md)。
- **改运行时代码必须重启**：`docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy`
  （改 celery 任务 / 配置加 `xadmin-celery-beat`）；`dev_up.sh --hot` 只让 web 热加载，
  celery / beat / 配置变更仍须 restart。不要只凭单测报「已完成」。
- **测试**：pytest 依赖真 PG / 真 Redis；同一测试栈**只跑一轮**（advisory lock 串行化，第二轮会退出），
  默认 8 worker、上限 15（每 worker 独占 Redis 逻辑库）；`transaction=True` 的 DDL 不随回滚清理；
  **文案断言写双语**（本地未编译 `.mo` 会回退英文）；新行为加守护用例、修缺陷先写复现用例。
- **门禁**：提交前跑全量清单与 CI 归属以 [ci-gates.md](docs/ci-gates.md) 为准；最低线是
  `uv run ruff format --check . && uv run ruff check . && uv run mypy`、`manage.py load_init_json --check`。
  代码类红线另见本文件 §二、迁移与种子；工作区跨仓事实跑
  `python scripts/workspace_health.py --tier fast`。无证据不说通过，未验证项要写明。

## 四、发布通道事实卡

- **平台通道**：`vX.Y.Z` tag 触发 `build-image.yml`，推送 `nineaiyu/xadmin-server`，并把
  `sbom-server.cdx.json` 与 `openapi.json` 挂 GitHub Release；版本以 `server/const.py` 的 `VERSION`
  为准，客户端同版本，**不得用平台 `v*` tag 发 PyPI/npm 包**。
- **PyPI 通道**（独立版本包）：`xadmin-common`（`common-vX.Y.Z` → `publish-kernel.yml`）；`xadmin-devtools`、
  `xadmin-cli`、`xadmin-io` 与官方 app 包（`<dist>-vX.Y.Z` → `publish-pypi.yml`；`publish-xadmin-cli.yml`
  是 CLI 薄包装）。真实发布须专属 tag 且 `dry_run=false`，默认只校验 / 构建；口径见 [official-package-release](docs/ops/official-package-release.md)。
- **唯一矩阵**：[release-channels](docs/ops/release-channels.md)。平台 → `xadmin-release`；PyPI →
  `xadmin-pypi-release`。只有用户明确要求发版且 secrets 已配置时才真实发布，不自行造版本 / tag。
