# 15 分钟插件：脚手架 → 落库 → 前端页 → 上线

> 面向**不改宿主源码**的第三方开发者：15 分钟内把能跑、能授权、能点开的插件装进 xadmin。本文只给**照着敲的主路径**（主路径 + 模板 + 错误目录），机制细节不重复。
>
> 分工：[plugin-development.md](plugin-development.md) 讲设计；[plugin-quickstart.md](plugin-quickstart.md) 是三步接入（模板 → 调试 → 安装）；[plugin-framework.md](../architecture/plugin-framework.md) 是运行时架构；[plugin-api-reference.md](plugin-api-reference.md) / [plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md) 是后端 API（符号 / 清单 / 问题码 / 生命周期 / worker / 快照），CLI / HTTP 见 [plugin-api-reference-cli.md](plugin-api-reference-cli.md)，前端见 [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)；[secondary-dev-quickref.md](secondary-dev-quickref.md) 是场景索引；[recipes.md](recipes.md) 是任务处方。
>
> **统一 CLI**：包管理用 `python manage.py xadmin package create` / `xadmin package install` / `xadmin package list` / `xadmin package validate`，模块管理用 `python manage.py xadmin module list` / `show` / `clear-override`；清单统一 v2 `xadmin.json`（schemaVersion 2）。`uv sync` 后可用等价 console script `xadmin ...`（独立分发包 `xadmin-cli` 唯一声明，默认 `DJANGO_SETTINGS_MODULE=server.settings`，`--json` stdout 仅单个合法 JSON，退出码与 `manage.py xadmin` 一致）；容器内仍用 `python manage.py xadmin ...`。
>
> **运行时框架新增入口**（与既有主路径并行，原命令仍有效）：`xadmin package create <name> --template fullstack|fullstack-runtime|backend|adapter|widget`（`fullstack-runtime` 默认 `sandbox.mode="subprocess"`；`--trusted-inprocess` 或 `XADMIN_PACKAGE_TRUSTED_INPROCESS=1` 生成 inprocess 版）；`xadmin dev [--policy dev|strict] <插件目录>` 校验清单并用独立管理器加载调试（`--json` 输出状态 / 扩展点 / 健康快照与 `policy` / `strict_warnings`，不写配置不碰库；默认 `dev`，交付前 `--policy strict` 自检）；`xadmin dev init/up/clean` 生成工作区 / 启宿主（未带 `--isolated-db` 会告警改写当前库）/ 清独立库；`xadmin runtime list|status|health|verify|enable|disable|reload|rollback|install|upgrade|remove` 目录托管与 `.xadminpkg` 管理（详 [plugin-quickstart.md](plugin-quickstart.md) 与 [plugin-api-reference-cli.md](plugin-api-reference-cli.md) §一）。
> 清单可选声明 `permissions` 与 `sandbox`；`plugin.py` 可选导出 `register` / `on_load` / `on_enable` / `on_disable` / `on_unload` / `on_activate` / `on_deactivate` / `handle_hook`（`on_activate` / `on_deactivate` 由托管宿主执行，放全局一次性副作用）。
> 运行时路由用宿主保留前缀 `^/api/xadmin-ext/<package_id>/`，默认登录 + 权限点（`metadata.permission`），匿名路由须清单 `runtime.publicRoutes` 声明；`XADMIN_RUNTIME_ROUTE_AUTH=0` 仅 `DEBUG` / `XADMIN_DEV_MODE` 生效。
> 生产严格模式默认开启（`XADMIN_PLUGIN_STRICT_SECURITY` 可覆盖；pytest / `DEBUG` 关闭）：非 builtin 运行时插件须经 `xadmin runtime install` 托管并 `xadmin package grant <id> <permissions...>` 授权后再 `runtime enable`（`grant`/`revoke` 后热重载收敛），否则按空授权 fail-closed；`unverified` 且非 `subprocess` / 非 dev 插件在 `load()` 被拒。文件类 `xadmin` 命令零宿主可用（回退 `minimal_settings`），`dev up` 无宿主 `manage.py` 走 Docker 最小运行时。

## 一、适用对象与前置条件

适合：要给 xadmin 加自维护能力且**不 fork 宿主**的团队（独立发包 / 迁移 / 种子，可裁剪、可卸载）。

| 依赖 | 要求 | 自检命令 |
| --- | --- | --- |
| 宿主版本 | 6.0.0（事实源 `server/const.py` 的 `VERSION`）；`xadmin.json` 的 `host` 默认 `>=6.0,<7` | `python manage.py xadmin package install <dir> --dry-run`（输出回显「宿主：6.0.0」） |
| Python / 依赖 | Python 3.14 + `uv`（唯一依赖入口） | `uv --version` |
| Node / pnpm | Node ≥ 26、pnpm ≥ 11（前端仓 `engines` 硬约束） | `node -v && pnpm -v` |
| Docker | Docker Desktop 或 docker compose v2（开发栈 nginx :8896） | `docker compose version` |
| 前端仓 | `fullstack` 前端源码随包根 `frontend/`（安装时复制到 `xadmin-client/src/extensions/`）；`widget` 需与后端同工作区或设 `XADMIN_CLIENT_DIR` / `--frontend-root` | `ls ../xadmin-client/package.json` |

**不需要**：改宿主 `server/urls.py`、在 `src/views/` 建页面、改宿主 `loadjson/`；不注册契约也能跑。

记住四个身份（`xadmin package create` 一次归一，之后引用须一致）：

| 身份 | 形态 | 出现在哪 |
| --- | --- | --- |
| 插件 id / 包名 | `my_notes`（`^[a-z][a-z0-9_]*$`，Django app label） | `xadmin.json` 的 `id` / `backend.apps`、`XADMIN_APPS`、`manage.py migrate <id>` |
| 组件名 | `MyNotes` | 前端 `defineOptions({ name })`、菜单种子 `name`、权限点后缀（`list:MyNotes`） |
| 前端目录 | `my-notes` | `src/extensions/` 下的 `my-notes/`、菜单种子 `component` |
| 清单 | `xadmin.json`（schemaVersion 2） | 与 `apps.py` 同级（插件包目录内） |

## 二、5 步主路径

### 第 0 步：起开发栈（约 2 分钟，首次含镜像构建）

```bash
cd xadmin-server
bash ops/dev_up.sh --hot
```

`--hot` 让 **web 容器**（gunicorn/UvicornWorker）改后端 Python 自动重载；celery / beat 与配置变更仍需 restart（见 §四）。骨架就绪后可用 `--plugin <插件根>` 把「装包 + 落库 + 重启 celery」并进本步（见第 2 步末尾）；`--plugin-dry-run` 只打印命令，不碰容器、不写配置。

### 第 1 步：`xadmin package create` 生成骨架（约 30 秒）

```bash
python manage.py xadmin package create my-notes --with-demo-model
```

| 常用参数 | 作用 |
| --- | --- |
| `--template <名称>` | 可选 `fullstack` / `fullstack-runtime` / `backend` / `adapter` / `widget`（缺省默认骨架）；`fullstack` 前端源码随包根 `frontend/`（无需前端仓根，安装时复制到客户端）；`widget` 在宿主前端仓 `src/extensions/` 生成页面，**需要前端仓根**；`fullstack-runtime` 在包根生成独立 `frontend/` 源码 + 运行时后端，**不需要前端仓**，配合 `xadmin-ext` + `package build --frontend-dir` + `runtime install` → `package grant` → `runtime enable` 走免状态宿主路线 |
| `--with-demo-model` | 生成 `PluginNote` 示例模型 + 全套 CRUD + `0001_initial` 迁移 + 5 个标准动作权限点（首次推荐，跑通后改成自己的模型） |
| `--no-frontend` | 只生成后端包（无前端仓 / 后端先行）；与 `fullstack-runtime` 同用报 `XADM-PKG-001` |
| `--path` | 后端包输出根（默认 `<宿主工程>/plugins/<前端目录>`） |
| `--frontend-root` | 前端仓根（仅 `widget` 使用：`--frontend-root` > `XADMIN_CLIENT_DIR` > 同级 `xadmin-client`） |
| `--host` | 写进 `xadmin.json` 的宿主区间（默认按当前宿主推导 `>=主.次,<下一主版本`，不可用回落 `>=6.0,<7`） |
| `--trusted-inprocess` | 生成 inprocess 契约模板（默认 subprocess；等价 `XADMIN_PACKAGE_TRUSTED_INPROCESS=1`）；仅声明，严格模式仍须管理员逐包 `xadmin package inprocess-opt-in <id>` |
| `--dry-run` / `--force` | 只打印文件清单 / 覆盖同名文件 |

模板的信任模型（宿主源码 Django app / runtime 插件 / 两者）、启用命令与是否需重启见 `xadmin package create --help` 与生成的 `README.md` 首段对照表；清单 `permissions` / `sandbox` 只约束 runtime `plugin.py` 通道。

**存量 app / v1 清单接入**：已有 Django app 可 `xadmin package adopt <app_label|目录> [--output <xadmin.json>] [--force] [--id/--name/--version]` 生成 v2 清单草案（默认只预览，不访问 DB）；旧 v1 清单用 `xadmin package migrate-plugin <清单|目录> [--output ...] [--force]` 映射 v2（缺失 `host`/`sdk`/`apps` 补默认并告警、未知字段记 `diff: dropped`、原文件只读），再用 `xadmin package validate <输出> --deep` 校验。

**`fullstack-runtime` 独立前端产物链**：

```bash
# ① 生成骨架（包根 frontend/ 含 xadmin.extension.json / entry.ts / style.css / locales）
python manage.py xadmin package create my-notes --template fullstack-runtime --with-demo-model
# ② 独立构建前端 runtime 扩展（@xadmin-io/cli 的 xadmin-ext；宿主仓内可用 pnpm build:runtime-extension）
xadmin-ext plugins/my-notes/frontend --out dist-ext --version 0.1.0
# ③ 打入统一 .xadminpkg（frontend/ 入校验和与 sbom；signed-only 下内层先 --sign-key，外层也需 --sign-key）
python manage.py xadmin package build plugins/my-notes/my_notes \
  --frontend-dir dist-ext/my-notes/0.1.0 --output my_notes-0.1.0.xadminpkg --force --json
# 安装目录只读：运行期数据走 ctx.storage，勿在包目录落文件；__pycache__/pyc 扫描忽略
# ④ 校验 / 安装 / 授权 / 启用（含前端扩展装到 <extensions_dir>/my-notes/0.1.0/；严格模式必须 grant 后再 enable）
python manage.py xadmin package verify my_notes-0.1.0.xadminpkg --json
python manage.py xadmin runtime install my_notes-0.1.0.xadminpkg --json
python manage.py xadmin package grant my_notes extension.register --json
python manage.py xadmin runtime enable my_notes --json
```

`--with-demo-model` 时清单 `backend.apps=(id,)`（带模型 / 迁移，按第 2 步路线 A 落库）；否则 `backend.apps=()`（纯 runtime 热加载，`requiresRestart=false`），无需 `migrate`。`fullstack-runtime` 默认 `sandbox.mode="subprocess"`；确需进程内 `ctx` 用 `--trusted-inprocess`（等价 `XADMIN_PACKAGE_TRUSTED_INPROCESS=1`）生成 `inprocess` 版。

产物 22 个文件（默认路径 `--with-demo-model` + 前端页；`--no-frontend` 17 个；`--template fullstack` 23 个），布局节选：

```text
plugins/my-notes/                 # ① 分发包根（有 pyproject.toml）
├── pyproject.toml                # [project.entry-points."xadmin.packages"] my_notes = "my_notes:package_manifest"
├── README.md
└── my_notes/                     # ② 插件包目录（xadmin.json 与 apps.py 同级）
    ├── xadmin.json               # v2 清单：schemaVersion / id / name / version / kind / host / sdk / backend / frontend / contracts / modules / seeds
    ├── apps.py  config.py
    ├── models.py  serializers.py  views.py  urls.py
    ├── migrations/0001_initial.py
    ├── seeds/{manifest,menu,menumeta}.json   # 静态种子
    └── tests/test_plugin_smoke.py            # 冒烟（不依赖数据库）
```

前端三件同时写到 `src/extensions/my-notes/`（`index.vue` + `utils/api.ts` + `utils/hook.tsx`）；`XADMIN_APPS` 出现插件 app 后 `load_init_json` 才收集该种子，未装插件不残留菜单。

### 第 2 步：装包 + `xadmin package install` 落库（约 2 分钟）

```bash
# ① 先预演（不写 config / 不装包 / 不迁移 / 不写库）
python manage.py xadmin package install plugins/my-notes --dry-run

# ② 正式执行（自动可编辑安装 + 注册 + 迁移 + 种子 + doctor）
python manage.py xadmin package install plugins/my-notes
```

**目录布局**：`xadmin.json` 在**插件包目录**（与 `apps.py` 同级，`doctor --plugin` / `generate_crud --plugin` 按此找清单），`pyproject.toml` 在**分发包根**。`xadmin package install <插件根>` 自动向下找到唯一一层 `*/xadmin.json` 并用含 `pyproject.toml` 的工程根做可编辑安装；也可直接传包目录或已安装 app label。

`xadmin package install` 是一条**幂等**的六步收口（每步失败都打印下一步该敲的命令，不吞异常）：

| 步骤 | 动作 | 跳过开关 |
| --- | --- | --- |
| 校验 | 读 `xadmin.json`（schemaVersion 2）并按宿主 / SDK 版本校验（id / backend.apps / version / host / sdk / contracts / frontend.extensions） | — |
| 安装 | `uv pip install -e <插件根>`（无 uv 退回 pip） | `--no-install` |
| 注册 | 把 `apps` 幂等写入 `config.yml` 的 `XADMIN_APPS` | `--no-enable` |
| 迁移 | 逐个 `migrate <app>` | `--skip-migrate` |
| 种子 | `load_init_json` + `sync_menu_permissions --dry-run` 报缺口 | `--skip-seeds` |
| 自检 | `doctor --plugin <id>` | — |

其它常用开关：`--dry-run`（只打印计划）、`--json`（机器可读，stdout 只有 JSON）。
命令末尾打印**重启命令**、**回滚指引**与两类提示：
- 可编辑安装的插件不在 `uv.lock` 内，标准 `uv sync` 会卸载它（`XADMIN_APPS` 仍保留）；同步依赖用 `uv sync --all-groups --inexact`（或 `uv sync --inexact`）保留插件；`doctor --plugin <id>` 对无法导入的 app 给出 `xadmin package install <目录>` / `uv pip install -e <目录>` / `xadmin package remove <id> --confirm` 恢复路径；
- 第三方模块默认 `optional`，`core` / `standard` 预设下默认关闭；存在默认关闭模块时收尾列出模块 id、级别与 `xadmin module enable <id>`（`--json` 字段 `modules_notice` / `disabled_modules`），`full` 预设无提示。

**首次安装重跑 / pending-restart**：`XADMIN_APPS` 启动期装配进 `INSTALLED_APPS`，首次安装写入 `config.yml` 后当前进程看不到新 app，命令自动**子进程重跑**（继续 `migrate` / `load_init_json` / `doctor`；带 `XADMIN_PACKAGE_INSTALL_RERUN=1` 防递归，`--json` 透传输出，stdout 单 JSON）。子进程不可用或守卫态仍缺 app 时三步标 `pending-restart` 并提示重启后重跑，`--json` 返回 `ok: false` + `pending_restart: true` + 步骤状态且退出码非 0。

装完可用 `python manage.py xadmin package list` 查看所有可发现包（已安装 app 的 `xadmin.json` + `xadmin.packages` 入口点）、是否已注册进 `XADMIN_APPS`、前端扩展与清单路径；`--json` 输出机器可读清单。

**一键路径**（等价，适合日常重建环境）：`dev_up.sh` 支持把上面两步并进起栈流程——

```bash
bash ops/dev_up.sh --plugin-dry-run --plugin plugins/my-notes   # 先看它要执行什么（不碰容器/不写配置）
bash ops/dev_up.sh --hot --plugin plugins/my-notes              # 起栈 + 4 个容器各装一次可编辑 + 落库 + 重启 celery
```

入参是**插件根**（兼容 `<根>/xadmin.json` 与 `<根>/<包>/xadmin.json`），支持仓内 / 仓外（仓外生成临时 compose override 读写 bind mount 到 `/data/xadmin-plugins/`，退出自动清理，步骤见第七节）；可重复 `--plugin`。脚本先容器内可编辑安装，再跑 `xadmin package install <入参> --no-install`；自动定位清单与 `pyproject.toml`。

### 第 3 步：`generate_crud --plugin` 生成自有模型的 CRUD（约 2 分钟）

`--with-demo-model` 的示例模型只是跑通链路；换成自己的模型时，**先写模型、再让生成器生成四件套**：

```python
# my_notes/models.py（追加；审计字段与软删除能力与宿主同源）
class MyNote(DbAuditModel):
    """我的便签"""

    title = models.CharField(verbose_name="标题", max_length=100)

    class Meta:
        verbose_name = "我的便签"
        verbose_name_plural = verbose_name
```

```bash
python manage.py generate_crud my_notes.MyNote --plugin my_notes
# --plugin-path 只定位清单；模型须先 install + 重启注册（见下方“前置”）
```

- **前置**：目标模型须已在 `INSTALLED_APPS`（插件已进 `XADMIN_APPS`），否则报 `未找到模型 my_notes.MyNote（模型需已注册在 INSTALLED_APPS）`——先完成第 2 步。
- **落点**（插件模式与宿主模式的差别）：后端四件套写进**插件包目录**；前端页写进 `src/extensions/<插件>/<模型>/`（不写 `src/views/`）；菜单种子写进插件 `seeds/`（按主键合并，重复生成不重复菜单）。
- `--plugin` 与 `--register-app` 互斥（插件 app 由清单登记）。
- 生成后按需补权限点并复灌种子：

```bash
python manage.py migrate my_notes
python manage.py load_init_json
python manage.py sync_menu_permissions --dry-run     # 期望「缺口 0 条」
```

逐参数与产物默认值见 `python manage.py generate_crud --help`；字段 / 按钮 / 弹层改法见 [recipes.md](recipes.md) R1–R12。

### 第 4 步：前端页（只用 `@xadmin-io/sdk` / `@/sdk/plugin` 稳定面）

`fullstack-runtime` 前端源码在包根 `frontend/`，经 `xadmin-ext frontend --out dist-ext` 构建后由 `package build --frontend-dir` 打入统一归档；以下为路线 A（`fullstack` / `widget`）在宿主前端仓落页写法（`src/extensions/<插件>/`，动态路由 glob 覆盖，**不用改路由文件**）。
**优先从 `@xadmin-io/sdk` 导入**（别名 `@/sdk/plugin` 同一门面 / 模块实例）——提供不随重构移动的名字（`RePlusPage` / `DataTable` / `addDialog` / `addDrawer` / `BaseApi` / 契约类型）；直接引用组件内部路径属危险面。

```ts
// src/extensions/<前端目录>/utils/api.ts
import { BaseApi } from "@xadmin-io/sdk";

export const noteApi = new BaseApi("/api/my_notes/note");
```

```tsx
// src/extensions/<前端目录>/utils/hook.tsx
import { defineListPage } from "@xadmin-io/sdk";

import { noteApi } from "./api";

// 最小形态：不传 columns / formOptions / buttons —— 列与表单字段全部来自后端元数据
export function useMyNotes() {
  return defineListPage({ api: noteApi, localeName: "myNotes" });
}
```

```vue
<!-- src/extensions/<前端目录>/index.vue -->
<script lang="ts" setup>
import { RePlusPage } from "@xadmin-io/sdk";

import { useMyNotes } from "./utils/hook";

// 组件名 = 菜单种子 name = 权限点后缀，改名即断路由（pnpm check:menu-components 会拦）
defineOptions({ name: "MyNotes" });

const { api, auth, tableRef } = useMyNotes();
</script>

<template>
  <RePlusPage
    ref="tableRef"
    :api="api"
    :auth="auth"
    :selection="Boolean(auth.batchDestroy)"
    locale-name="myNotes"
  />
</template>
```

需要弹层 / 只读表格时继续用同一入口：`addDialog` / `addDrawer`（命令式弹层）、`DataTable`（只读或弹窗内表格）；选型与红线见 [recipes.md](recipes.md) R12 与前端仓 `AGENTS.md`。

### 第 5 步：测试 / 自检 / 重启（约 2 分钟）

```bash
uv run pytest plugins/my-notes/my_notes/tests -q   # 骨架自带冒烟（清单 / 种子 / 结构）
python manage.py xadmin package list                      # 列出可发现插件与注册状态（--json 机器可读）
python manage.py doctor --plugin my_notes         # 插件自检（检查项见本节下文）
python manage.py sync_menu_permissions --dry-run  # 期望「缺口 0 条」

docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy
```

`doctor --plugin <id>` 是插件的**唯一诊断入口**，逐项覆盖：清单可解析 / 字段合法 / host 兼容 / app 可导入 / 已进 `XADMIN_APPS` / 迁移已应用 / 种子就位 / 前端扩展目录存在 / 契约与 entry point 一致（严重度：清单 / 注册 / 迁移 / 可导入为失败项；种子 / 前端 / 契约为告警项）。

到此应见菜单「My Notes」→ 列表页 → 非超管按权限点被拦。

## 三、三个可复制模板

### 模板 A：CRUD 插件（后端四件套 + 元数据驱动页面）

就是 §二 的 1 → 3 → 4 步。最小可复制链路：

```bash
python manage.py xadmin package create my-notes --with-demo-model
python manage.py xadmin package install plugins/my-notes
# 先按第 3 步在 my_notes/models.py 里加自己的模型，再让生成器补四件套：
python manage.py generate_crud my_notes.MyNote --plugin my_notes
```

要点：`BaseModelSet` 已含增删改查 + `search-fields` / `search-columns` 元数据端点；`serializers.py` 的 `Meta.table_fields` 决定前端列，`filterset_class` 的 `Meta.fields` 决定搜索项——**后端加字段，前端免改页面**。加字段 / 动作 / 搜索项照 [recipes.md](recipes.md) R1 / R2 / R4 改。

### 模板 B：审批终态回写业务单

审批引擎不认识业务字段：提交时用 `biz_type` / `biz_id` 绑定业务单，终态由**注册表**按声明回写。
注册点在插件自己的 `config.py`（零核心文件改动），**没有** `add_approval_biz_sync` 这类函数式 API：

```python
# my_notes/config.py（片段）
# 审批终态回写业务同步器（biz_type → 同步器导入路径），由 approval 侧注册表按声明收集
APPROVAL_BIZ_SYNCERS = {
    "my_note": "my_notes.services.sync_note_instance",
}
```

```python
# my_notes/services.py（片段；假设模型有 status 字段）
def sync_note_instance(instance, status: str, reason: str = "") -> None:
    """审批终态回写：幂等，只推进业务状态，不覆盖 modifier。"""

    from approval.models.approval import ApprovalInstance

    if getattr(instance, "biz_type", "") != "my_note" or not instance.biz_id:
        return
    mapping = {
        str(ApprovalInstance.Status.APPROVED): "approved",
        str(ApprovalInstance.Status.REJECTED): "rejected",
        str(ApprovalInstance.Status.CANCELLED): "draft",
    }
    target = mapping.get(str(status))
    if target is None:
        return
    MyNote.objects.filter(pk=instance.biz_id).update(status=target)
```

提交端绑定：`create_instance(..., biz_type="my_note", biz_id=str(obj.pk))`。
三条约定：① 回写函数须**幂等**；② 只写状态字段，**不要**把 `modifier` 改成申请人（会抹掉审批期间的真实编辑痕迹）；③ 跨 app 调用一律函数内惰性导入（跨 app import 门禁）。
活样本：`examples/plugins/xadmin-demo-plugin/xadmin_demo_plugin/config.py` 与 `demo/services.py`；三步流程与验证见 [recipes.md](recipes.md) R17。

### 模板 C：AI 受限动作（AI 助手可执行）

AI 助手只产出**动作草稿**，用户确认后以**本人身份**执行。新增动作 = 在能力所属插件加一个声明文件，**不改 ai 应用**；声明 API 是 `api_action(...)` 构造的 `AI_ACTIONS` 字典（自动发现，无装饰器写法）：

```python
# my_notes/ai_declarations.py
from django.utils.translation import gettext_lazy as _

from ai.services.actions.ai_api_actions import requires_approval_high_risk, api_action

AI_ACTIONS = {
    "mynote.note.list": api_action(
        key="mynote.note.list",
        label=_("查询我的便签"),
        description=_("按标题关键字列出便签（最新在前）"),
        method="GET",
        path="/api/my_notes/note",
        params={"title": {"type": "string", "required": False, "in": "query", "description": "标题关键字"}},
        modules=("my_notes",),  # 可选：随功能模块裁剪，停用即从目录移除
    ),
    "mynote.note.create": api_action(
        key="mynote.note.create",
        label=_("新建便签"),
        description=_("为当前用户创建一条便签"),
        method="POST",
        path="/api/my_notes/note",
        params={"title": {"type": "string", "required": True, "in": "body", "description": "标题"}},
        requires_approval=requires_approval_high_risk,  # 写动作走 412 审批（超管豁免）
        modules=("my_notes",),
    ),
}
```

四条硬约束（声明随插件安装自动发现，key 全局唯一，重复即启动失败）：

- **key 与 `spec.key` 一致**（复制粘贴改名漏改会被注册表 fail-fast 拦下）；
- **执行复用业务接口**：权限链 / 序列化校验 / 事务 / 审计与浏览器同一条代码路径；
- **权限双门**：AI 执行端点权限 × 该 path 业务权限点，缺一不可；
- **灰度**：`AI_ACTION_ENABLED` 默认关，打开后动作才进 prompt 目录。

验证：`python manage.py ai_tool_audit`（声明 path 必须可解析）→ AI 助手发起动作 → 草稿卡片 → 确认执行。完整口径与守护测试见 [recipes.md](recipes.md) R23。

## 四、本地开发循环

前端改页面、后端改代码的热更新路径不同：

```bash
# 前端（:8848，代理 /api /media /api-docs /ws → :8896）
cd xadmin-client && pnpm dev

# 后端（`--hot` 下 web 容器自动重载）
bash ops/dev_up.sh --hot

# 起栈时顺带把插件装上 / 重装（--plugin 可重复；加 --plugin-dry-run 只看命令）
bash ops/dev_up.sh --hot --plugin plugins/my-notes
```

| 改动面 | 生效方式 | 需要重启 celery 吗 |
| --- | --- | --- |
| 插件前端页（`src/extensions/<插件>/`） | `pnpm dev` HMR，秒级 | 否 |
| 插件 `views.py` / `serializers.py` / `urls.py` | `--hot` 下 web 自动重载 | 否（接口不跑 worker） |
| `config.py`（`URLPATTERNS` / `APPROVAL_BIZ_SYNCERS`）、`xadmin.json` 的 `modules`、`apps.py` | 装配期解析，**全部进程重启** | **是**（worker ×2；周期任务加 beat） |
| `ai_declarations.py` | 声明注册表有进程级缓存，重启生效 | **是** |
| `tasks.py`（周期 / 异步任务） | — | **是**（beat + worker） |
| `models.py` / `migrations/` | `python manage.py migrate <id>` | 建议重启 worker（进程内模型 / 迁移状态） |
| `seeds/*.json` | `python manage.py load_init_json` 复灌（改完先 `--check` 0 error） | 否 |
| `config.yml`（含 `XADMIN_APPS`、`MODULE_*`） | 启动期读取 | **是** |

重启命令（监督进程约 5 秒回收，长任务加 `-t N`）：

```bash
docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy
docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy xadmin-celery-beat   # 含周期任务 / 声明缓存
```

口诀：**改装配期读一次的东西（config / models / modules / 声明）重启全部进程；改每请求重新走的（视图 / 序列化器 / 前端）不重启**。

## 五、错误目录（现象 → 原因 → 修复）

先跑 `python manage.py doctor --plugin <id>` 定位，再对表：

| 现象 | 原因 | 修复 |
| --- | --- | --- |
| `目录下没有 xadmin.json：<dir>` | target 目录无清单，也无唯一一层 `*/xadmin.json` | 传插件根（推荐）或包目录；确认 `xadmin package create` 产物完整 |
| `does not appear to be a Python project, as neither pyproject.toml nor setup.py are present` | 手工 `uv pip install -e <包目录>`（`pyproject.toml` 在插件根） | 直接跑 `python manage.py xadmin package install <插件根>`，自动选工程根安装 |
| dev_up.sh：`插件路径不存在或不是插件根` | `--plugin` 指向不存在的路径或普通文件 | 传插件根目录或 `xadmin.json`；用 `python manage.py xadmin package create <name>` 生成 |
| dev_up.sh：`插件目录缺少 xadmin.json` | 入参目录无清单（清单须与 `apps.py` 同级） | 用 `xadmin package create` 重新生成，或把 `--plugin` 指向含清单目录 |
| `包清单校验未通过（N 条，问题码：XADM-PKG-xxx）` / `XADM-PKG-102` / `XADM-PKG-103` | 清单字段形态不对（缺 schemaVersion / id 形态 / 版本非法等） | 按问题码与提示改 `xadmin.json` 后重跑（`--dry-run` 先预演） |
| `host 约束 >=6.0,<7 不包含当前版本 6.0.0`（`XADM-PKG-206`） | 宿主区间与运行宿主版本不符 | 改 `xadmin.json` 的 `host`，或换宿主版本（`--host` 可改生成值） |
| `XADM-PKG-106` / `contracts.provides` 契约名非法 | 契约名格式非法，或提供方与声明不一致 | 按 `^[A-Za-z][A-Za-z0-9_.-]*$` 修正，与 entry point / `ready()` 注入对齐（[plugin-development.md](plugin-development.md) §三） |
| `frontend.extensions` 报「不允许包含 '..'」/「必须是相对路径」 | 前端扩展指向 `src/extensions/` 之外 | 改成 `"my-notes"` 之类相对目录名 |
| doctor：`未写入 settings.XADMIN_APPS：<app>（路由 / WS / 周期任务 / 种子会被静默忽略）` | 只 `pip install` 未登记注册 | `config.yml` 的 `XADMIN_APPS` 追加 `<app>`（`xadmin package install` 自动写）并重启 |
| doctor：`app 无法导入：<app>` | 包未装好 / `backend.apps` 与包名不一致 | `uv pip install -e <插件根>`；核对 `xadmin.json` 的 `backend.apps` |
| doctor：`迁移未应用：<app>（插件自有表不存在，接口会 500）` | 忘了建表 | `python manage.py migrate <app>` |
| doctor：`插件未提供 seeds/ 目录` / `seeds/ 缺少 manifest.json` | 静态种子三件套缺失 | 补 `seeds/manifest.json` + `menu.json` + `menumeta.json`，再 `load_init_json` |
| 接口 403（非超管），超管正常 | 权限点未入库（**新增 action 只写代码不算完**） | `python manage.py sync_menu_permissions --update-seed` → `python manage.py load_init_json` → `sync_menu_permissions --dry-run` 确认缺口 0 |
| `未找到模型 my_notes.MyNote（模型需已注册在 INSTALLED_APPS）` | `generate_crud` 时插件未进 `XADMIN_APPS` / 进程未读到新配置 | 先 `xadmin package install` + 重启；`--plugin-path` 不解析未注册模型 |
| 页面白屏 / 菜单无反应（前端断链） | `defineOptions({ name })`、菜单种子 `component`、权限点后缀不一致 | `pnpm check:menu-components` 定位；统一到 `extensions/my-notes/index` 这一套 |
| 菜单出现但列表空、单元格空白 | ViewSet 未混入 `SearchFieldsAction` / `SearchColumnsAction` 或序列化器缺 `table_fields` | 按 [plugin-development.md](plugin-development.md) 与元数据协议补声明 |
| 停用模块后接口 / WS 仍可用 | `xadmin.json` 的 `modules` 未声明 `routes` / `ws_routes`（WS 声明即拦截） | 补声明后重启进程（见 [模块化与功能裁剪](../architecture/模块化与功能裁剪.md)） |
| 启动即 `ValueError: contract ... already has an injected provider` | 同一契约被 entry point 与 `AppConfig.ready()` 双路径注入 | 按契约二选一 |

## 六、发布清单

插件是独立分发包，发版只看五项：

1. **版本号三处对齐**：`xadmin.json` 的 `version` ↔ `pyproject.toml` 的 `version`（同步复核 `--host` 区间）；不兼容宿主用 `host` 表达上限，不在正文写「仅支持 X」。装完 `python manage.py xadmin package install <dir> --dry-run` 首行回显 `插件 id + 版本`。
2. **迁移**：`python manage.py makemigrations <id>` 生成新迁移（**已发布迁移不改**）→ `python manage.py migrate <id>`；迁移依赖写宿主**已发布**迁移。
3. **种子**：`python manage.py sync_menu_permissions --update-seed` → `load_init_json --check`（0 error）→ `load_init_json` 复灌 → `sync_menu_permissions --dry-run`（缺口 0 条）。**未入库权限点 = 非超管恒 403**，不能省。
4. **前端页**：`pnpm check:menu-components`（种子 ↔ 页面不断链）+ `pnpm typecheck`；词条 zh/en 对称（`pnpm check:i18n`）。独立前端（`fullstack-runtime` / runtime 扩展）另跑 `xadmin-ext frontend --out dist-ext` → `xadmin package build --frontend-dir <built>` → `xadmin package verify` → `runtime install` → `package grant` → `runtime enable`。
5. **自检与回滚**：
   ```bash
   python manage.py doctor --plugin <id>     # 插件自检
   uv run pytest plugins/my-notes/my_notes/tests -q
   ```
   回滚 = 从 `config.yml` 的 `XADMIN_APPS` 移除该 app 并重启（路由 / WS / 周期任务 / 种子一并下线，**插件表与数据默认保留**）；清库用 `python manage.py migrate <id> zero`（不可逆，先备份）。彻底移除走 `python manage.py xadmin package remove <id> --confirm <id>`（移除配置并写墓碑保留数据，按输出重启；app 不可导入时从配置 / 墓碑 / 插件目录定位）；前端页按需清理。

## 七、仓外插件真实安装验证步骤

> 目标：验证「后端插件包放在宿主仓库之外（如 `$HOME/xadmin-ext-notes`）也能真实安装、落库、出菜单、可回滚」。命令均在宿主 `xadmin-server` 执行；示例插件名 `ext-notes`（包名 `ext_notes` / 组件 `ExtNotes` / 前端目录 `ext-notes`），可替换为任意名字。

### 1. 前置检查

- Docker Desktop（macOS）须把 `$HOME` 纳入文件共享（默认已含；`/tmp` 实际为 `/private/tmp`，挂载源以脚本 `pwd -P` 解析为准）。
- `fullstack` 前端源码在插件包根 `frontend/`，推荐 `xadmin plugin install <插件目录> --server-dir . --client-dir ../xadmin-client` 一并复制到宿主 `xadmin-client/src/extensions/<前端目录>/`；`widget` 直接落宿主前端仓；暂不需要前端页可给 `xadmin package create` 加 `--no-frontend`。
- 插件目录不得是 `xadmin-server` 的仓库子目录（否则按仓内插件处理）。

### 2. 生成仓外插件骨架

```bash
PLUGIN_DIR="$HOME/xadmin-ext-notes"
uv run python manage.py xadmin package create ext-notes --with-demo-model --path "$PLUGIN_DIR"
ls "$PLUGIN_DIR"                                  # pyproject.toml / README.md / ext_notes/
ls ../xadmin-client/src/extensions/ext-notes      # index.vue / utils/{api.ts,hook.tsx}
```

### 3. 预演挂载计划（不碰容器 / 不写配置）

```bash
bash ops/dev_up.sh --plugin-dry-run --plugin "$PLUGIN_DIR" --backend-only
```

期望输出包含（关键行）：

```text
[dev-up] 仓外插件挂载计划（临时 compose override，读写 bind mount）:
  /Users/<you>/xadmin-ext-notes → /data/xadmin-plugins/1-ext_notes（读写，服务: server celery-worker celery-heavy celery-beat）
[dev-up] 等价启动命令:
  docker compose -f docker-compose.yml -f /tmp/xadmin-dev-up-plugins.XXXXXX up -d
  容器路径: /data/xadmin-plugins/1-ext_notes
```

### 4. 真实安装

```bash
# 起栈（若已起则复用/按需重建）+ 4 容器可编辑安装 + xadmin package install 落库 + 重启 celery
bash ops/dev_up.sh --plugin "$PLUGIN_DIR" --backend-only --hot

# 让 config.yml 的 XADMIN_APPS 生效（--hot 只自动重载 .py，配置变更需重启进程）
docker restart xadmin-server
```

要把前端 dev server 一起拉起：第一条去掉 `--backend-only`（脚本末 `exec pnpm dev`，另一终端执行 `docker restart xadmin-server`），或装完后另开终端 `cd ../xadmin-client && pnpm dev`。

关键输出含 `docker compose -f docker-compose.yml -f ... up -d`、4 容器 `可编辑安装`、`[xadmin package install] ext_notes 0.1.0` / `宿主：6.0.0` / `done`、`[dev-up] 已重启 xadmin-celery-worker xadmin-celery-heavy xadmin-celery-beat`；`dev_up.sh` 退出后临时 override 自动清理。

### 5. 逐项验收（容器内）

```bash
# ① 挂载可见
docker inspect xadmin-server --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{"\n"}}{{end}}' \
  | grep xadmin-plugins          # 期望 /Users/<you>/xadmin-ext-notes -> /data/xadmin-plugins/1-ext_notes

# ② 包可导入且路径来自挂载
docker exec xadmin-server python -c "import ext_notes; print(ext_notes.__file__)"  # 期望 /data/xadmin-plugins/1-ext_notes/ext_notes/__init__.py

# ③ 清单发现 + 注册状态
docker exec xadmin-server python manage.py xadmin package list
docker exec xadmin-server python manage.py xadmin package list --json

# ④ 插件自检（清单 / host / app 可导入 / 已注册 / 迁移 / 种子 / 前端 / 契约）
docker exec xadmin-server python manage.py doctor --plugin ext_notes

# ⑤ 迁移已应用 + 权限点无缺口
docker exec xadmin-server python manage.py showmigrations ext_notes      # 期望 [X] 0001_initial
docker exec xadmin-server python manage.py sync_menu_permissions --dry-run   # 期望「缺口 0 条」

# ⑥ 模块声明进入清单（optional，full 预设默认开启）
docker exec xadmin-server python manage.py xadmin module list | grep ext_notes
```

### 6. 功能验收（接口 / 菜单 / 页面）

```bash
# 未登录访问应被拒（401，非 500/404）
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8896/api/ext_notes/note
```

浏览器打开 `http://127.0.0.1:8848`，用超管或已授权账号登录：

1. 侧栏出现「Ext Notes」菜单，点开是元数据驱动列表（列含标题 / 启用 / 创建人 / 创建时间）；
2. 新建记录并保存，列表出现该行且刷新仍在；
3. 编辑 / 删除（或批量删除）正常，权限点 `list/create/retrieve/update/destroy:ExtNotes` 生效；
4. 非超管未授权时看不到菜单 / 接口 403（授权后可见）。

可选模块裁剪验证：`config.yml` 加 `MODULE_DISABLE: [ext_notes]` 并重启 4 个进程后，`/api/ext_notes/note` 返回 404（`{"code":1001,"module":"ext_notes"}`）、菜单隐藏；移除后恢复。

### 7. 回滚与清理（按顺序）

先在宿主 `xadmin-server` 根摘除注册（等价手工改 `config.yml` 的 `XADMIN_APPS`，保留数据）：

```bash
python manage.py xadmin package remove ext_notes --confirm ext_notes
```

再清理容器内可编辑安装与挂载：

```bash
# ① 重启 4 个进程使配置生效
docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy xadmin-celery-beat

# ② 4 个容器卸载分发包（分发包名 = pyproject 的 name，即 ext-notes）
for c in xadmin-server xadmin-celery-worker xadmin-celery-heavy xadmin-celery-beat; do
  docker exec "$c" /data/py3/bin/python -m pip uninstall -y ext-notes
done

# ③ 恢复不带仓外挂载的 compose 配置（不带 -f 的 up 重建 4 个应用容器）
docker compose up -d
docker inspect xadmin-server --format '{{range .Mounts}}{{.Destination}}{{"\n"}}{{end}}' \
  | grep xadmin-plugins || echo "仓外挂载已移除"

# ④ 前端扩展页按仓库删除规范移到工作区回收站（示例）
mv ../xadmin-client/src/extensions/ext-notes ../_delete/ext-notes-$(date +%Y%m%d)
```

- 插件自有表与已入库菜单 / 权限点默认保留（同原回滚口径）；彻底清理先在「菜单管理」删除 `ExtNotes` 菜单（含子权限点），确需清表再 `docker exec xadmin-server python manage.py migrate ext_notes zero`（不可逆，先备份）。
- 临时插件目录 `$PLUGIN_DIR` 确认无需保留后自行删除。
- 验收清理完成：`xadmin package list` 不再列出该插件、`doctor --plugin ext_notes` 报未找到清单、服务健康。

### 8. 排障速查

| 现象 | 原因 / 处理 |
| --- | --- |
| dry-run 没打印 mount 计划 / 仍报「必须在仓库内」 | 脚本过旧或路径实际在仓库内；确认在 `xadmin-server` 用最新 `ops/dev_up.sh`，用 `pwd -P` 核对 $PLUGIN_DIR |
| 容器内看不到挂载 / 空目录 | Docker Desktop 未共享该目录（换到 `$HOME` 下）；或 `docker compose up -d` 被不带 `-f` 重建过（重跑 `dev_up.sh --plugin`） |
| `xadmin package install` 的「安装」步骤失败 | 容器网络 / uv 下载失败：容器内先 `uv pip install -e <容器路径>` 排查，或设 `XADMIN_PLUGIN_INSTALL_CMD` 覆盖安装命令后重跑 |
| 菜单不出现 / 接口 404 | 未重启 `xadmin-server`（`XADMIN_APPS` 启动期配置）；核对 `xadmin package list --json` 的 `registered=true`、`doctor --plugin ext_notes` 与 `load_init_json` |
| 非超管 403 / 看不到菜单 | 权限点未授权：`sync_menu_permissions --dry-run` 确认缺口 0，再到角色管理授权对应菜单 / 动作（超管默认全量） |
| 前端页白屏或点击无反应 | 检查 `src/extensions/ext-notes/index.vue` 的 `defineOptions({ name: "ExtNotes" })` 与菜单种子 `name` 一致；跑 `pnpm check:menu-components` |
| 多插件时容器路径变了 | 仓外挂载目标含序号（`/data/xadmin-plugins/<序号>-<id>`），调整 `--plugin` 顺序后重跑 `dev_up.sh` 重建可编辑安装 |

## 八、参考

- 机制与边界：[plugin-development.md](plugin-development.md)；场景索引：[secondary-dev-quickref.md](secondary-dev-quickref.md)；任务处方：[recipes.md](recipes.md)
- 可运行样本：`examples/plugins/xadmin-demo-plugin`（含 `xadmin.json`、守卫测试，可直接 `python manage.py xadmin package install examples/plugins/xadmin-demo-plugin --dry-run` 预演）与前端 `src/extensions/demo-plugin`（统一 `common.plugin_sdk` / `@/sdk/plugin` 稳定面）
- 清单校验 / 发现 / 启动期自检：`packages/xadmin-common/common/core/package/manifest.py` 与 `packages/xadmin-common/common/core/package/startup.py`（消费已安装 app 的 `xadmin.json` 与 `[project.entry-points."xadmin.packages"]` 清单提供方，按真实路径去重、坏入口点告警跳过；`xadmin package list` 据此列出）；插件自检条目：`system/utils/platform/plugin_doctor.py`
