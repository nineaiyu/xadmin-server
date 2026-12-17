# 插件框架已知限制、验证边界与遗留待办

> 本文是插件框架**边界与遗留项**的权威收口页：把散落在机制文档里的客观限制、专项实机验证的
> 覆盖边界与待决策项集中登记，便于检索与排期；不重复实现细节。
> 机制与上手入口：[plugin-development.md](plugin-development.md)（§二点七 运行时框架与客观限制）、
> [plugin-quickstart.md](plugin-quickstart.md)、[plugin-framework.md](../architecture/plugin-framework.md)（§四 安全边界与已知限制）；
> 全量签名 / 字段 / 问题码：[plugin-api-reference.md](plugin-api-reference.md)、
> [plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md)、
> [plugin-api-reference-cli.md](plugin-api-reference-cli.md)、
> [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)；
> 决策依据：[ADR-109 插件运行时框架](../adr/ADR-109-plugin-runtime-framework.md)。
>
> 口径：只写**当前真实实现与已登记结论**；已修复项不再列为遗留。专项验证的原始一次性证据为临时文件
> （不入库），结论以本文第二节为准。

## 一、能力边界与已知限制

### 1.1 进程内沙箱：超时不能强杀线程

- `inprocess` 模式由独立线程池执行回调，`timeoutMs` 到期后立即返回超时结果（`SandboxResult`），
  但 **Python 线程无法被强制终止**：超时任务会在后台继续运行，直至自然结束才释放并发名额
  （`maxConcurrency` 闸门按任务真正结束归还）。需要硬超时或资源隔离时使用 `subprocess` 模式。
- 资源限制（`memoryMb` → `RLIMIT_AS`、`cpuSeconds` → `RLIMIT_CPU`）为 **best-effort 且仅 POSIX**：
  设置失败或非 POSIX 平台安静跳过，0 表示不设。
- `inprocess` 模块在 load 阶段由宿主导入，模块顶层副作用在宿主进程执行；沙箱只包回调与受控注册面，
  不受信代码应使用 `subprocess`。设计取舍见 [ADR-109](../adr/ADR-109-plugin-runtime-framework.md) §三。

### 1.2 subprocess 插件：持久 worker 契约与边界

- **进程边界**：插件源码永不导入宿主进程（仅 AST 预检）；入口只调用 `on_load` / `on_enable` /
  `on_disable` / `on_unload` / `handle_hook`，**不调用 `register(ctx)`、不提供宿主 `PluginContext` 注册面**
  （不能注册扩展点 / 服务 / 能力 / 事件）。需要注册能力用 `inprocess`；需要外部函数执行可经
  `PluginContext.execute_remote`（需 `sandbox.spawn`）。
- **状态生命周期**：同一启用周期复用持久 worker 进程与模块对象，跨回调模块级状态保留；`disable` / `unload`
  关闭 worker，再次 `enable` 启动新 worker（新 `pid` / `generation`，模块状态重置，`restarts = generation - 1`）；
  `reload` / `update` 装配新 worker，失败回滚到旧快照 worker。
- **资源与超时**：每次 RPC 受 `timeoutMs` 硬超时约束，POSIX 下按进程组 `SIGKILL`（非 POSIX 仅
  `proc.kill()`，孙进程不保证回收且 `rlimit` 跳过）；`RLIMIT_CPU` 在 worker `load` 时施加、按 **worker 进程累计**
  （不随单次回调重置）。
- **标准输出协议**：worker 把 Python 层 `sys.stdout` 重定向到 stderr，但插件代码**直接写 fd 1**
  （如 `os.write(1, ...)` 或自行重开 stdout）会污染 JSON lines 协议，导致输出非法 JSON / 响应 id 失配；
  宿主会中止并清理该 worker，回调转为失败结果。
- **无回调入口不派生进程**：入口未声明任何子进程回调时沿用不派生 worker 的语义（不启动子进程，
  `PluginStatus.worker` 保持空）。

### 1.3 全文件快照：采集范围与上限

- 热重载 / 热更新前固化旧版本插件根的**全部常规文件**：`.py` 以 `str` 保存，资源（清单 / 配置 / 模板 /
  词条 JSON 等）以 `bytes` 保存；**仅采集常规文件**，跳过 `__pycache__` / `node_modules` / 隐藏项 /
  符号链接 / `.pyc` / `.pyo` 与 `xadmin_plugin_snapshot_*`。
- 上限：单文件 **2 MiB**、总大小 **16 MiB**、最多 **1000 个文件**；超限文件被跳过（不报错）。
- 辅助模块与资源取自**上次成功装载的副本**；快照范围之外的大型二进制、外部依赖或运行时生成物不在回滚
  保障内（应放在插件根之外或保持可重建）。

### 1.4 隔离导入：动态导入残余边界

- 隔离导入通过自定义 `__import__` 拦截 **Python 层 `import` / `from ... import`**：绝对导入优先在
  插件根 / 入口目录解析为私有副本，相对导入在同一私有命名空间解析；不修改全局 `sys.path` / `sys.meta_path`，
  不写 `.pyc`，同名顶层模块不与宿主或其他插件共享 `sys.modules`。
- **残余边界**：插件内显式 `importlib.import_module(...)` 等动态导入仍走宿主标准导入，可能无法解析
  插件辅助模块，或命中宿主同名模块。插件类 / 辅助模块内的导入也需遵循同一私有命名空间规则
  （不要依赖动态导入绕过隔离）。
- 卸载 / 重载 / 失败按前缀清理私有模块；经动态导入命中的宿主模块或宿主侧缓存不在该清理面内。

### 1.5 watcher 与多进程状态文件

- **轮询驱动**：watcher 为后台 daemon 线程，默认 **1 秒**轮询并带 **±10% jitter**
  （`XADMIN_PLUGIN_RUNTIME_WATCH_JITTER`，`0` 关闭；非 inotify），变更生效存在秒级延迟。
- **多进程共享根**：`.runtime-state.json` 用临时文件 + `fsync` + `os.replace` 原子写，语义为
  **last-writer-wins**，**无跨进程互斥锁**；并发启用 / 禁用可能以最后一次写入为准，各进程 watcher
  通过后续轮询收敛到一致状态。未知 id 保留、损坏回退空启用列表。
- **已验证范围**：单进程 1 秒轮询 120 秒、3 进程共享根 60 秒（`cycles=1032`、0 失败、全部收敛、
  无模块 / 线程泄漏）；**未验证**：天级连续驻留、真实业务流量下主进程（watcher 与业务同进程）、
  超大规模插件数量。复跑命令见 §三。

### 1.6 前端 runtime 扩展：取消与词条边界

- **动态 `import()` 不可中断**：浏览器对动态 `import()` 的 Promise 无中止能力；取消采用**竞速丢弃结果**
  （永不 resolve 的 `loadModule` 取消后立即结束且不堵塞后续队列，被放弃任务的 rejection 被吸收）。
- **样式 `<link>` 不可 abort**：只有校验和 / 清单 / 词条等 `fetch` 请求经 `AbortController` +
  `AbortSignal` 中止；注入的 `<link rel="stylesheet">` 本身无法中断加载，取消 / 卸载时按代次丢弃并移除标记样式。
- **无 `AbortController` 环境**：取消作用域降级为空操作，退回**按代次丢弃结果**（不中止在途请求）。
- **词条同步**：默认**单阶段 5000ms 超时**（`DEFAULT_RUNTIME_EXTENSION_LOCALE_TIMEOUT_MS`，可用
  `options.timeoutMs` 覆盖）；任一语言失败 / 超时 / 冲突只告警并保留旧词条。
- **提交后的词条阶段失败**：重载时扩展本体（注册 / 样式 / 已加载表）提交成功后才同步词条；若词条阶段
  取消或超时，**新版本保持加载、旧词条保留**（不因词条阶段失败回滚扩展本体），重载调用返回取消结果。

### 1.7 配置 Schema：覆盖范围与命名约束

- **仅后端覆盖**：8 个声明 `config_keys` 的官方包已提供 `settings.schema.json`（合计 68 键），配套
  `xadmin package validate` / `show` / `settings [<id>] [--json]` 校验与只读诊断，以及
  `system.contracts.read_package_setting` / `save_package_setting` 读写服务；**前端按 Schema 自动渲染设置
  表单尚未实现**（仍由既有设置页 / 通用配置页承载）。其余 10 个未声明 `config_keys` 的官方包不提供 Schema，
  配置继续走既有 `Setting` / `SysConfig` 机制（详见 [kernel-package.md](../architecture/kernel-package.md) §五）。
- **存量键不重命名 / 不迁移**：存量扁平配置键（如 `FILE_UPLOAD_SIZE`）不重命名、不迁移数据库行，Schema
  直接映射原键；新增配置键按 `<package>.<module>.<key>` 点分命名，落到存量存储键时用 `configKey` 别名映射。
- **敏感键登记**：新点分敏感键需登记进 `SENSITIVE_SETTING_KEYS`（与 `secret` / 存储加密链路一致）才走
  敏感键加密 / 掩码链路；敏感键注册表有全量守护测试。
- **`requiresRestart` 当前全部为 `false`**：所有键均经 `SysConfig` 缓存与存储委托指纹动态生效。

### 1.8 独立分发：`xadmin-cli` 与 `@xadmin/sdk`

- **`xadmin-cli`**：独立 wheel 已可构建安装（`uv build --package xadmin-cli`），提供 `xadmin` console script
  （`xadmin_cli.entrypoint:main`）与 `python -m xadmin_cli` 等价入口；实现仍在 `xadmin-devtools`。
  容器镜像的 `PYTHONPATH` 已包含 `packages/xadmin-cli`（`Dockerfile` ENV 与 `entrypoint.sh` 同口径）：
  **已发布容器镜像需重建后，裸 `docker exec` 才带新的 ENV**；开发容器经源码挂载 + entrypoint 启动时
  重启容器即可生效（不必重建镜像）。
- **`@xadmin/sdk`**：独立包已可构建（`pnpm build:sdk` 产出 `packages/xadmin-sdk/dist/index.js` + `.d.ts`），
  但 `dist/index.js` 中宿主耦合模块（`RePlusPage` / `DataTable` / `addDialog` 等）以 `@/...` 外置，
  依赖宿主 import map；`.d.ts` 为宿主门面桥接声明。若发布到公共 registry 需进一步做自包含打包
  （内置或改写宿主耦合导入），当前 `@xadmin/sdk` 仍是**构建产物包，未发布 npm**。

### 1.9 进程级状态与卸载清理边界

- 多进程共享根的状态文件为 last-writer-wins（§1.5）；持久 worker 的模块状态是**单 worker 进程级**的，
  不跨进程共享（§1.2）。
- 导入私有模块在卸载 / 重载 / 失败时按前缀清理（§1.4）；私有命名空间之外（`importlib` 动态导入、宿主缓存）
  不自动回收。快照临时目录在成功切换 / 卸载时清理，重复失败不泄漏。

## 二、专项实机验证结果与覆盖边界

验证批次：2026-12-17，隔离环境（临时容器 / 临时网络 / 临时库与临时目录），未触碰开发栈、既有备份与
远端既有业务容器。结论按项登记如下。

### 2.1 签名 `.xadminpkg` 验签与安装 — PASS（含策略观察项）

- **已验证**：真实 Ed25519 密钥矩阵（raw 32B 与 PEM 两种格式）生成 / 签名 / 验签；`package build --sign-key`
  产出确定性归档；`package verify --key` 与安装器 `9_package.sh verify --key` 一致；错钥、缺钥、文件篡改、
  `signature.ed25519` 篡改、`checksums.txt` 篡改均按 `XADM-PKG-403` / `XADM-PKG-402` 拒绝；
  `xadmin runtime install/upgrade --key` 的安装 / 升级 / 拒绝链路通过，失败时已装版本保持不变。
- **观察项（当前实现策略，非缺陷，需产品决策）**：
  - CLI 仅支持单次 `--key <公钥>`，**无 `--trusted-keys` 选项**（传入会以参数错误退出 2）；可信公钥目录策略
    （`extensions/trusted_keys/*.pub`、signed-only / 开发模式）存在于运行时扩展**清单**验签，**未接入**
    `.xadminpkg` 归档通道。
  - **未签名归档默认放行**（`signature=none`）；即使传了 `--key` 也不拒绝未签名包（`--key` 仅在归档含
    `signature.ed25519` 时触发验签）。是否在 `.xadminpkg` 通道引入强制签名开关见 §三。

### 2.2 `restore_db` 恢复演练 — PASS

- **两条真实闭环**：① 测试栈隔离库上 `ops/db_backup.sh`（纯 SQL gzip + `.sha256`）→ 破坏库 →
  `ops/db_restore.sh` 恢复；② 临时容器 + 临时网络上安装器 `scripts/5_db_backup.sh`（custom 格式 `PGDMP`）
  → 破坏库 → `scripts/6_db_restore.sh` 恢复。
- **校验一致**：逐表行数、关键行（含中文 / JSONB / 特殊字符）、`django_migrations`、索引与序列
  （恢复后 `nextval` 连续）均与备份前一致；sha256 自校验通过。
- 覆盖边界：验证为隔离库 / 临时容器演练，未在真实生产数据规模与并发写入下演练（恢复脚本会先停服务）。

### 2.3 HTTPS 与发布 web 镜像配置差距 — PASS（发现已发布镜像滞后）

- **已验证**：自签证书 + 真实 nginx / 发布版 `xadmin-web` 镜像（高端口映射）：HTTPS 200、
  HTTP→HTTPS 307、TLS 1.2 / 1.3 可用（TLS 1.1 拒绝）、安全头（CSP / `X-Content-Type-Options` /
  `Referrer-Policy`）在 API 与首页下发、证书缺失时 fail-closed 拒绝启动。
- **发现（已发布镜像差距）**：已发布 `xadmin-web:5.1.1` 镜像内 `default.conf` 滞后于仓库 HEAD——
  `/web/health/` 与 `/robots.txt` 使用 location 级 `add_header Content-Type`，导致 nginx `add_header`
  继承被截断：`/web/health/` 缺失安全头且 `Content-Type` 重复 / octet-stream；仓库 HEAD 已改用
  `default_type` 修复（挂载仓库 `default.conf` 验证通过）。需随**下一个 web 镜像发布**带上该修复。
- 其他口径：重定向依赖 `SERVER_NAME`（模板 `return 307 https://$server_name...`；`config ssl` 向导会要求
  填写，建议保持必填）；HSTS 默认未下发，仅在 Django 侧 `SECURITY_HTTPS_ENABLED=true` 时启用。

### 2.4 跨版本升级（5.1.0 → 5.1.1）— 本机隔离 PASS；远端 LIVE BLOCKED

- **本机隔离容器 PASS**：真实 5.1.0 / 5.1.1 server 与 web 镜像 + 真实 PG / Redis，完整跑通
  `install (5.1.0)` → 写探针数据 → `upgrade 5.1.1`：preflight（磁盘 ≥5 GiB / 容器健康 / 备份目录可写）、
  DB 备份（PGDMP）与配置备份、`upgrade_check`（`inplace-none`）、`upgrade_ledger --apply`（consistent）、
  `migrate`（无待应用）、`post_upgrade`（种子 / 权限 / 字段白名单 / 词条等全部完成）、健康检查、
  探针数据与密码保留、回滚指引路径有效；旧镜像按默认保留供回滚；升级前备份可 `pg_restore` 到临时库复核。
- **远端 LIVE BLOCKED**：远端测试机根分区仅约 3.53 GiB 可用，不足以同时容纳两套镜像 + 数据库 / 备份，
  且需保证宿主上既有业务容器零影响；本轮仅做只读盘点、未做任何变更。下一步见 §三（≥5 GiB Linux 干净机复跑）。
- **观察项**：`verify_app_health` 在 5.1.0 启动后，容器已 healthy 但 `/api/common/api/health` 的
  `celery_status` 需数秒才转 `true`（短暂波动，非阻断）；建议项见 §三。

### 2.5 本轮未复测项与覆盖空白

- 历史缺陷记录中的「`package remove` 后再 `purge` / `upgrade_check` 出现未知游离记录」项**本轮未复测**
  （相关墓碑登记与 `purge` / `upgrade_check` 衔接代码已在仓库，示例插件种子陈旧字段问题已确认修复）。
- watcher 天级驻留、真实业务流量、超大规模插件数未验证（§1.5）。
- 签名通道的强制签名 / 可信公钥目录策略未实现（§2.1）。
- 配置 Schema 前端自动渲染表单、`@xadmin/sdk` 自包含发布未实现（§1.7 / §1.8）。

## 三、待决策项与后续任务清单

优先级：**P0** 发版前必须；**P1** 近期应完成；**P2** 按需排期。负责人均为**待定**（由主控 / 产品指派）。

| # | 事项 | 类型 | 优先级 | 负责人 | 验收口径 |
| --- | --- | --- | --- | --- | --- |
| 1 | `.xadminpkg` 是否引入强制签名 / 可信公钥目录（`--trusted-keys` 或配置开关，与 `extensions/trusted_keys` 的 signed-only 策略对齐） | 产品 / 安全决策 | P1 | 待定 | 明确「未签名包在什么模式放行 / 拒绝」并落实现与守护测试；文档 §2.1 / CLI 参考同步；拒绝行为给 `XADM-PKG-403` |
| 2 | 下一个 web 镜像发布包含仓库 HEAD 的 `default.conf` 修复 | 发布项 | P0 | 待定 | 新镜像 `/web/health/` 返回 `content-type: application/json` 且带完整安全头（无重复 Content-Type）；HTTPS 实测复验 |
| 3 | ≥5 GiB 磁盘的 Linux 干净机复跑无隔离补丁的 `install` / `upgrade` 端到端，并覆盖 `9_package.sh` 签名包安装链路与历史缺陷修复（`package remove` → `purge` / `upgrade_check`） | 发版门禁 | P0 | 待定 | 干净 Linux 机器按文档 `/dev/null` 非交互完成安装与升级，全容器 healthy、health 全 true、数据保留、回滚指引可用；签名包 verify 矩阵与 remove→purge/upgrade_check 闭环通过 |
| 4 | 配置 Schema 前端按 Schema 自动渲染设置表单 | 功能后续 | P2 | 待定 | 声明 `settingsSchema` 的包在设置页按 Schema 渲染条目（类型 / 默认值 / 枚举 / 密钥），读写走 `read_package_setting` / `save_package_setting`，与 CLI 诊断一致 |
| 5 | `@xadmin/sdk` 公共 registry 自包含打包与发布 | 分发后续 | P2 | 待定 | `dist/index.js` 不依赖宿主 `@/...` import map（或明确 bundled peer 契约），`.d.ts` 可独立类型检查；发布前评估体积与许可 |
| 6 | watcher 天级驻留 / 真实业务流量 / 大规模插件数观察 | 验证项 | P2 | 待定 | 长时浸泡无模块 / 线程 / 内存泄漏，多进程收敛无失败；产出观察记录并回写本文 §1.5 / §2.5 |
| 7 | `verify_app_health` 增加对 `/api/common/api/health` 的有限重试校验（覆盖 `celery_status` 启动短波动） | 可选增强 | P2 | 待定 | 升级后健康校验在有限重试内通过，超时仍失败并保留回滚指引；不引入长时间阻塞 |

### 复跑命令（与当前代码一致）

```bash
# watcher 浸泡（默认 1 秒轮询单进程 120 秒）
python scripts/plugin_runtime_watch_soak.py --duration 120 --interval 1 --json

# 多进程共享根收敛（3 个 watcher 子进程）
python scripts/plugin_runtime_watch_soak.py --workers 3 --duration 60 --interval 0.05 --json

# 天级观察示例（长时；--interval 1 接近默认 watcher 间隔，--tracemalloc 可看内存峰值）
python scripts/plugin_runtime_watch_soak.py --duration 86400 --interval 1 --tracemalloc --json

# 签名 .xadminpkg 构建 / 验签（模板参数以 xadmin package --help 为准）
python manage.py xadmin package build <插件目录> --output /tmp/demo.xadminpkg --sign-key <私钥文件>
python manage.py xadmin package verify /tmp/demo.xadminpkg --key <公钥文件> --json
```

安装器侧复跑（在 `xadmin-installer` 仓，干净 Linux 机器上执行）：

```bash
bash scripts/9_package.sh verify <归档.xadminpkg> --key <Ed25519 公钥>
bash ./xadmin.sh install
bash ./xadmin.sh upgrade vX.Y.Z
```

## 四、相关文档与维护约定

- 机制与边界原文：[plugin-development.md](plugin-development.md)（§二点七「客观限制」表）、
  [plugin-framework.md](../architecture/plugin-framework.md)（§四「安全边界与已知限制」）。
- 参考页：[plugin-api-reference.md](plugin-api-reference.md)、
  [plugin-api-reference-lifecycle.md](plugin-api-reference-lifecycle.md)（隔离导入 / 持久 worker / 快照）、
  [plugin-api-reference-cli.md](plugin-api-reference-cli.md)（watcher 浸泡脚本与参数）、
  [plugin-api-reference-frontend.md](plugin-api-reference-frontend.md)（取消语义 / 词条超时）。
- 内核包与配置 Schema：[kernel-package.md](../architecture/kernel-package.md) §五。
- 决策记录：[ADR-109](../adr/ADR-109-plugin-runtime-framework.md)（触发条件含跨进程共享状态、强制终止
  线程原生沙箱、公网插件市场 / 远程签名信任升级）。
- 维护约定：边界行为或实现变化时同步更新本页与上列文档；专项验证复跑后更新 §二 的结论与日期，
  已关闭的待办从 §三 移除（不保留过期条目）。
