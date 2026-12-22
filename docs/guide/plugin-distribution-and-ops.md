# 插件分发、工具链与运维

> 面向**第三方开发者与平台管理员**：从零宿主开发、打包签名、离线介质、安装升级回滚卸载、
> 出箱运维与工具链现状。安全与信任细节见
> [plugin-security-and-trust.md](../architecture/plugin-security-and-trust.md)，机制细节见
> [plugin-framework.md](../architecture/plugin-framework.md) 与
> [plugin-runtime-lifecycle.md](../architecture/plugin-runtime-lifecycle.md)。

## 一、零宿主与最小运行时

- **文件类命令零宿主可用**：`xadmin`（`xadmin-cli`）在未显式设置 `DJANGO_SETTINGS_MODULE` 且无法发现
  `server.settings` 时自动回退 `xadmin_cli.minimal_settings`（仅 contrib + devtools，sqlite 内存装配，不读宿主
  `config.yml`）：`package create/validate/build/verify`、`dev init`、`dev <dir> --once` 等可直接在任意目录执行。
- **`xadmin dev up` 最小运行时**：工作区没有宿主 `manage.py` 时，自动改用 Docker 最小运行时：
  - 镜像解析顺序：`--runtime-image <image>` > 环境变量 `XADMIN_RUNTIME_IMAGE` > `nineaiyu/xadmin-server:<VERSION>`；
  - 数据库步骤（独立库创建 / `migrate` / `load_init_json` / `seed_demo_all`）与 `runserver` 均经
    `docker exec` 在常驻容器内执行；
  - `--host-repo <path>` 可显式指定宿主仓库（含 `manage.py`），沿用本地子进程路径；
  - Docker 不可用 / 镜像拉取失败返回结构化问题（`XADM-PKG-409`）与修复指引（安装并启动 Docker / OrbStack、
    `docker pull`、或改用 `--host-repo`）。
- **宿主内执行**：已有宿主仓库时命令默认在 `xadmin-server/` 执行：本地用 `uv run python manage.py xadmin ...`
  （或等价的 `xadmin ...`），容器内用 `python manage.py xadmin ...`，参数一致。

## 二、打包、签名与校验

- **统一归档 `.xadminpkg`**：`xadmin package build <目录> --output <归档> [--force] [--sign-key <Ed25519 私钥>]
  [--frontend-dir <构建产物目录>]`；确定性条目顺序与 mtime，包含包文件、`xadmin.json`、`checksums.txt`、
  `sbom.json` 与可选 `signature.ed25519`；`--frontend-dir` 把 `xadmin-ext` 产物按 `frontend/<相对路径>` 打入
  同一归档并纳入校验和与 SBOM。统一归档签名：外层 `--sign-key` 保证归档完整性，内层 `xadmin.extension.json` 必须
  单独签名（`xadmin-ext --sign-key`，公钥放 `<extensions_dir>/trusted_keys/`）作为前端索引信任根；打包 / 安装 /
  托管同按 `XADMIN_PACKAGE_SIGNATURE_POLICY`，`signed-only` 下缺一不可（内层未签 / 未受信 `XADM-PKG-403`，不落位一半）；
  `allow-unsigned` 下未签放行但告警且生产不进索引。
- **校验**：`xadmin package verify <归档> [--key <公钥>] [--trusted-keys <目录>] [--json]` 校验条目路径安全、
  校验和、SBOM、清单兼容与 Ed25519 签名，输出 `checksums_ok` / `frontend_files` 等字段。
- **归档读取限额（`XADM-PKG-401`，验签前即拒）**：条目 ≤4096、单条目解压 ≤32 MiB、累计解压 ≤128 MiB、压缩包 ≤128 MiB、
  压缩比 ≤200（超过 1 MiB 的条目）、按 64 KiB 分块流式读取；越界 / 路径穿越 / 绝对路径 / 符号链接 / 重复条目等一律拒绝。
- **前端产物**：`xadmin-ext <source-dir> --out <out-dir> [--version x.y.z] [--minify] [--sign-key <pem>]
  [--key-id <id>] [--json]`（`@xadmin-io/cli`，位于 `xadmin-client/packages/xadmin-cli/`）；宿主仓内兼容入口
  `pnpm --dir ../xadmin-client build:runtime-extension -- <src> --out <out>`。
- **安装时校验锚点**：归档安装 / 升级记录 `PackageInstallation.artifact_sha256` 并保存 `PackageArtifact`；
  本地完整性以该摘要与已验签归档为信任根（归档读取复用有界流式 `read_zip_bounded`），`.xadminpkg-checksums` 仅作参考副本，加载前在私有快照完成复核；
  复核结果进程内有界缓存 512（键含目录指纹，`promote` / `verify` 强制重算）；`strict` 下控制面安装记录读取失败返回 `unavailable`（blocking）并停用插件，不冒充「未托管」（见 [plugin-security-and-trust.md](../architecture/plugin-security-and-trust.md) §四）。
- **深度校验与漏洞扫描**：`xadmin package validate <路径> --deep [--strict] [--json]`（`--deep` 默认严格；
  问题码 `501/502/503/504`）；`XADMIN_PACKAGE_AUDIT=1` 时构建调用 `pip-audit` / `npm audit`，
  `XADMIN_PACKAGE_AUDIT_STRICT=1` 以 `XADM-PKG-405` 阻断；SBOM 优先解析锁文件。

## 三、安装、升级、回滚、卸载与授权

- **CLI**：
  - `xadmin runtime install <归档.xadminpkg> [--enable] [--force] [--key <公钥>] [--trusted-keys <目录>]
    [--signature-policy signed-only|allow-unsigned] [--dir <root>] [--json]`；
  - `xadmin runtime upgrade <归档.xadminpkg> [--key ...] [--trusted-keys ...] [--signature-policy ...] [--dir] [--json]`
    （保留启用状态；版本变化热更新、同版本重装热重载）；
  - `xadmin runtime rollback <id> [--dir] [--json]`（换回 `.history` 最近版本并同步；无历史 `XADM-PKG-409`）；
  - `xadmin runtime remove <id> --confirm <id> [--dir] [--json]`（删除本地目录 / 历史 / 启用意图 / 安装记录 / 制品）；
  - `xadmin runtime clear-storage <id> [--collection <name>] [--confirm <id>] [--dry-run] [--dir] [--json]`；
  - `xadmin runtime verify <id> [--dir] [--json]`；`xadmin runtime routes [--json]`（路由表只读快照）；
  - `xadmin package grant|revoke|grants <id> [<permissions...>] [--actor ...] [--reason ...] [--json]`。
- **HTTP 管理端点**（`/api/xadmin/plugins`，无尾斜杠，DRF 默认鉴权 + 菜单权限点，权限码挂在 `SystemPlugin` 页面下）。停用 `plugin_runtime` 模块（standard 级，`devtools/xadmin.json` 声明）时 `/api/xadmin/plugins/*`、`/api/xadmin/extensions-admin/*`、`/api/xadmin/extensions/*`、`/api/xadmin-ext/*` 全部 404、watcher 不启动；存在已装 / 已启用 runtime 插件时启动期输出 warning；模型 / 迁移 / 种子保留（停用 `devtools` 关闭代码生成页、插件管理页 `SystemPlugin` 与 `/api/system/codegen`）：

  | 方法与路径 | 权限码 | 说明 |
  | --- | --- | --- |
  | `GET /api/xadmin/plugins` | `list:SystemPlugin` | 只读列表（条目 + 依赖顺序 + 问题，含 `integrity`） |
  | `GET /api/xadmin/plugins/health` | `health:SystemPlugin` | 健康快照（有插件问题时仍 200，由 `ok` 反映） |
  | `GET /api/xadmin/plugins/routes` | `routes:SystemPlugin` | 进程内 runtime 路由表只读快照 |
  | `GET /api/xadmin/plugins/<id>` | `retrieve:SystemPlugin` | 单插件详情；未知插件 404 |
  | `POST /api/xadmin/plugins/<id>/enable` | `enable:SystemPlugin` | 校验依赖后持久化并加载 |
  | `POST /api/xadmin/plugins/<id>/disable` | `disable:SystemPlugin` | 移除启用意图并停用 / 卸载 |
  | `POST /api/xadmin/plugins/<id>/reload` | `reload:SystemPlugin` | 热重载（保留启用状态，失败回滚） |
  | `POST /api/xadmin/plugins/<id>/rollback` | `rollback:SystemPlugin` | 恢复 `.history` 最近版本 |
  | `POST /api/xadmin/plugins/<id>/remove` | `remove:SystemPlugin` | 卸载：body 或 query 的 `confirm` 必须与 id 精确一致（否则 409 / `XADM-PKG-407`） |
  | `POST /api/xadmin/plugins/install` | `install:SystemPlugin` | `multipart` 上传 `file`（`.xadminpkg`，默认上限 20 MB），可选 `enable` / `force` |
  | `POST /api/xadmin/plugins/upgrade` | `upgrade:SystemPlugin` | `multipart` 上传 `file`，覆盖落盘并保留启用状态 |
  | `GET /api/xadmin/plugins/<id>/grants` | `listGrants:SystemPlugin` | 查看包授权账本（已授权 / 可用权限与严格模式说明；复用既有 grant 服务） |
  | `PUT /api/xadmin/plugins/<id>/grants` | `updateGrants:SystemPlugin` | 整体设置授权（审计 + `bump_permission_generation()` 推进代次；严格模式空授权 fail-closed） |

  健康快照 `GET /api/xadmin/plugins/health` 含 `ok`、`counts`、`desired{enabled,generation}`、`actual{active,generation}`、`drift[]`、`observed{applied_generation,desired_generation,generation_in_sync,effective_backend,worker_isolation,inprocess_opt_in[]}`、`plugins[]`、`problems[]`、`manager`。插件条目含 `enabled` / `active` / `desired_enabled` / `observed`（`active`、`generation{applied,desired,in_sync}`、`sandbox_mode`、`effective_backend`、`worker_isolation`、`inprocess_opt_in`、`last_error`）/ `drift`；`drift` 说明 desired 与实际激活的差异及原因，无 manager 状态时 `active=false`（`pending`）。

  响应信封 `{code, detail, requestId, timestamp, data}`：成功 `code=1000` / HTTP 200；失败 `code=1001`、
  `data.problems[]` 带问题码，HTTP 状态 `XADM-PKG-301` → 404、`XADM-PKG-409` / `XADM-PKG-407` → 409、其余 400。
  签名归档的 `--key` 校验仅 CLI 支持（HTTP 使用宿主可信公钥与签名策略）。管理动作审计记录操作者（HTTP `request.user`、
  CLI `--actor` / `XADMIN_CLI_ACTOR` 缺省 `cli`），`/api/xadmin/extensions-admin` 同样写插件审计；受统一包锚定的前端目录拒绝独立覆盖 / 删除（`XADM-PKG-428`）。
- **多节点**：归档安装 / 升级写 `PackageArtifact`；DB 控制面 `sync()` 对已启用 `runtime_archive` 记录：
  本地缺失拉取（`overwrite=False`）、本地版本与控制面不一致强收敛（`overwrite=True`，旧版本入 `.history`，
  `XADMIN_PLUGIN_ARTIFACT_SYNC_VERSION=0` 可关闭）；缺制品 `XADM-PKG-404`、摘要不一致 `402`、落位失败 `409`。
  制品上限默认 20 MiB（`XADMIN_PLUGIN_ARTIFACT_MAX_BYTES`，与上传上限一致），超限或 DB 写入失败时可配置
  `XADMIN_PLUGIN_ARTIFACT_DIR` 目录回退；仍失败则安装失败 `XADM-PKG-427`（提示调大上限或配置目录），不再记录无锚点的安装。
  次级节点只校验控制面制品字节 SHA-256 与控制面 `artifact_sha256` 一致，不复验外层 Ed25519（签名在首个安装 / 升级节点校验，控制面库为信任根）；前端内层清单仍按全局签名策略单独校验。

## 四、离线介质（Distro）

- `xadmin distro plan|build|verify`：生成 / 校验 `xadmin.lock`（包集合、版本、哈希、模块组合与预设）；
  问题码 `XADM-PKG-405`（distro 依赖问题）/ `406`（锁文件非法）。
- `xadmin distro export <lock> --output <tar.gz> [--artifacts <dir>] [--force] [--json]`：校验锁后产出
  确定性离线介质（固定条目顺序 / mtime / 属主），含 `xadmin.lock`、官方包清单快照
  `packages/<id>/xadmin.json`、可选 `.xadminpkg`（落 `artifacts/...`）与 `bundle-manifest.json`
  （逐文件 sha256 与大小）；目标已存在需 `--force`。
- `xadmin distro inspect <tar.gz> [--json]`：只读检视离线介质，校验清单结构、逐文件摘要与大小、
  多余 / 缺失文件与锁结构。
- 说明：`distro export` / `inspect` 已接入 `xadmin distro` 子命令（`xadmin distro export --help` / `inspect --help`），
  单测见 `tests/unit/devtools/test_xadmin_distro_bundle.py`。

## 五、运行时托管、watcher 与出箱运维

- **角色矩阵**：仅 `web` 角色（`XADMIN_PROCESS_ROLE=web` 或进程识别为 web）执行 `sync()` + watcher；
  `worker` / `beat` / `cli` / `test` 跳过（celery worker / beat 不加载 runtime 插件，因此 runtime 插件不能贡献异步任务 / 周期调度，需 Django app 形态）。watcher 默认 1 秒轮询 + ±10% 抖动
  （`XADMIN_PLUGIN_RUNTIME_WATCH_JITTER`；快照用 `os.scandir`，版本变化只做一次热切换，`sync()` 已重载包跳过重载，`sync()` 异常保留旧快照供下轮重试），`watchdog` 已声明为默认运行依赖（`watchdog>=4`，进入 `uv.lock` /
  `requirements.txt`；已有基础镜像需按 workflow 重建后生效），可用时事件驱动（`driver="watchdog"`，空闲 tick 只计 `polls` / `last_poll_at` 并分出箱、不做全树快照；兜底扫描间隔 `fallback_interval = min(max(interval, 0.05) × 5, 30)`），
  否则回退轮询（`driver="polling"`）；`XADMIN_PLUGIN_RUNTIME_WATCH=0` 关闭。
- **代次收敛**：DB 控制面下启停推进激活 `generation`、授权变更推进包级 `permission_generation`，各进程 `sync()` 按代次收敛并热重载受影响包；
  `on_activate` 经 `claim_activation_state(owner=...)` 租约申领 + `commit_activation` 提交（迁移 `0008` 新增 claim 三字段；TTL 默认 120s，`XADMIN_PLUGIN_ACTIVATION_CLAIM_TTL_SECONDS` 可覆盖，过期 claim 可接管；失败含 `BaseException` 回滚 claim 并下轮重试，前两次立即、第 3 次失败后 2s 起退避至 30s；无回调缓存不写事件；回调成功但 commit 失败为 at-least-once），不重复执行；权限代次读取失败本轮跳过授权对账、保持已应用代次并展示上次值；权限代次变化重载失败立即 fail-closed（`disable` 失败仍 `unload`，停用失败兜底清空运行上下文权限并标 `revoked`），载荷 `permission_reload_failed` 记录失败包，下次 sync 重试；watcher 版本变化只触发一次热切换。
- **出箱运维**：`xadmin_outbox list [--status ...] [--limit 50] [--json]`、
  `dispatch [--limit 100] [--json]`、`dispatch --loop [--interval 5] [--limit 100] [--json]`、
  `dead-letters [--limit 100] [--json]`、`replay <event_id> [--json]`；事务内 `on_commit` 入箱，
  入箱失败计数经 `outbox_enqueue_failure_stats()` 暴露（不阻断业务）。无 watcher 的部署用
  `dispatch --loop` 或定时任务补充分派；watcher 存在时经 `maybe_dispatch_outbox()` 节流自动分派。
  `dispatch --loop` 收到 SIGTERM 会跑完当前轮再退出并释放本 owner 的 `processing` 行（`attempts` 保留、epoch 递增）；
  出箱按 epoch / owner fencing，晚到的 worker 不能覆盖已 `delivered` / `dead` 的行。
- **健康输出**：`xadmin runtime health --json` 含 `degraded` 三项（`permission_ledger {active,message,since,failures,last_success_at}` / `integrity {active,mode:strict|warn|off|unknown,unavailable,mismatch,message}` / `worker_isolation {active,configured,effective,available,message}`；`health.ok` 不因 degraded 改变）、`plugins[]`（含 `integrity` / `error_details` / `observed` / `drift`）、`watcher` 统计（含 `fallback_interval`）、`manager` 健康；`health` 顶层 `error_details` 汇总项另带 `package` 字段；
  `xadmin runtime status <id> --json` 含 `integrity` / `error_details` / `degraded`（含未知包分支）/ `extensions` / `registered` / `watcher`（`list` 条目不含 `degraded`）。

## 六、工具链与门禁现状

| 能力 | 现状 | 本地命令 / 位置 |
| --- | --- | --- |
| 统一 CLI | `xadmin`（`xadmin-cli` 分发名，`packages/xadmin-cli/`）；文件类命令零宿主可用 | `uv run python manage.py xadmin ...` / `xadmin ...` |
| 脚手架 | `package create --template fullstack\|fullstack-runtime\|backend\|adapter\|widget`、`adopt`、`generate_crud --plugin` | 模板默认 `sandbox.mode="subprocess"`；`XADMIN_PACKAGE_TRUSTED_INPROCESS=1` 生成 inprocess |
| 前端工具 | `@xadmin-io/cli`（`xadmin-ext`）已独立；宿主 `pnpm build:runtime-extension` 兼容转发 | `xadmin-client/packages/xadmin-cli/` |
| 前端 SDK | `@xadmin-io/sdk` 默认入口与 `./bundle` 别名均为自包含 `dist-bundle` + 自包含类型（`dist/` 为宿主内旧产物）；发布脚本 `pnpm publish:sdk`（默认 dry-run） | `xadmin-client/packages/xadmin-sdk/` |
| 兼容矩阵 | `scripts/check_plugin_compat_matrix.py`（官方包 / 示例 / 模板清单与前端扩展清单；`--json`；`--host-versions 6.0.0` 多宿主静态矩阵）；`scripts/run_plugin_host_matrix.py`（容器安装级矩阵：安装 / 授权 / 启用 / health / verify / 不兼容拒绝） | 单宿主线接入 `lint.yml`；多宿主静态矩阵 `plugin-compat-matrix.yml`（夜间 + 手动，见 [ci-gates.md](../ci-gates.md)） |
| watch 预算门禁 | `scripts/check_plugin_watch_budget.py --json`（fake watchdog 验证事件驱动 / 轮询回退统计字段与短基准；`--soak-seconds N`） | 已接入 `lint.yml` |
| 指标聚合 | `devtools/services/plugin_metrics.py`：`collect_plugin_metrics()` / `render_prometheus()`；`xadmin runtime metrics --format prometheus|json [--json]`（当前进程视角）与宿主 `GET /api/common/api/metrics` 采集器（多 worker 进程本地计数带 `instance` 标签，`XADMIN_INSTANCE` 或 `pid:<pid>`） | `xadmin runtime metrics --help` |
| 发布流水线 | `xadmin-client/.github/workflows/publish-sdk.yml`（`@xadmin-io/sdk`）、`publish-cli.yml`（`@xadmin-io/cli`）、`xadmin-server/.github/workflows/publish-xadmin-cli.yml`（`xadmin-cli`） | 均为 `workflow_dispatch`、`dry_run` 默认 `true`；已公网发布并确认 npm `@xadmin-io/sdk@1.0.1` / `@xadmin-io/cli@1.0.2`、PyPI `xadmin-io` / `xadmin-cli` / `xadmin-devtools` / `xadmin-common` |
| 规模 / 浸泡 | `scripts/plugin_runtime_scale_bench.py`、`scripts/plugin_runtime_traffic_soak.py`、`scripts/plugin_runtime_watch_soak*.py` | 见 [plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md) |
| 前端构建期裁剪 | `xadmin-client/build/modulePrune.ts` + `scripts/module-manifest-sync.mjs` | 已实现并有单测 |

## 七、分发项现状与剩余边界（如实边界）

- **公网发布**：npm `@xadmin-io/sdk@1.0.1` / `@xadmin-io/cli@1.0.2` 与 PyPI `xadmin-io` / `xadmin-cli` /
  `xadmin-devtools` / `xadmin-common` 均已发布并干净安装验证；`xadmin-client` 的 `NPM_TOKEN` secret 已配置。
  `xadmin-server` 的 PyPI 发布 secrets 共 5 组待配置：
  - 内核：`KERNEL_PUBLISH_URL` / `KERNEL_PUBLISH_TOKEN`
  - Devtools：`XADMIN_DEVTOOLS_PUBLISH_URL` / `XADMIN_DEVTOOLS_PUBLISH_TOKEN`
  - CLI：`XADMIN_CLI_PUBLISH_URL` / `XADMIN_CLI_PUBLISH_TOKEN`
  - IO：`XADMIN_IO_PUBLISH_URL` / `XADMIN_IO_PUBLISH_TOKEN`
  - 官方 app 13 包：`XADMIN_OFFICIAL_PUBLISH_URL` / `XADMIN_OFFICIAL_PUBLISH_TOKEN`

  官方 app 13 包（`xadmin-demo` / `xadmin-chat` / `xadmin-dataset` / `xadmin-ai` / `xadmin-approval` /
  `xadmin-auth-extras` / `xadmin-open-platform` / `xadmin-integrations` / `xadmin-demo-seed` /
  `xadmin-market` / `xadmin-ldap` / `xadmin-ops` / `xadmin-datamask`）与 3 个
  工具包的本地 `check` / `build` dry-run 已就绪；真实上传仍需配置上述 GitHub secrets 并以各包专属
  tag 触发授权，当前 PyPI 四包为本机 `uv auth` 凭据发布（首次经 CI 发布即该路径首次验证，见 §七之二）。
- **已发布镜像的插件框架能力**：本机实测阿里云 `xadmin-server:5.1.0` / `5.1.1` 镜像构建于 2026-12-12，早于插件
  运行时框架合入，镜像内无 `xadmin` 命令与插件内核；`run_plugin_host_matrix.py` 对两镜像给出 `host_unsupported`。
  安装级多宿主矩阵需待包含插件框架的新版本镜像发布后复跑（脚本已就绪）。
- **watch 性能预算**：`check_plugin_watch_budget.py` 已接入 CI（事件驱动 / 轮询回退与短基准）；`watchdog>=4` 已声明为
  默认依赖（`uv.lock` / `requirements.txt`），现有基础镜像 tag 需重建后才携带；100 插件 / 1000 文件长时 CPU 预算
  仍以浸泡脚本与实测记录为准。
- **wheel / 依赖闭包**：`.xadminpkg` 仍是源码 + 前端 + 校验和 + SBOM 形态，不包含 wheel 或依赖闭包；
  installed 形态的包安装仍依赖宿主环境。

## 七之二、本机边界收口实测（2026-12-18）

- **bwrap 真实隔离**：`scripts/verify_worker_bwrap_linux.sh` 在 OrbStack `--privileged` 容器内运行最新工作区代码，
  7/7 PASS（可读 `module_root`、可写数据目录、写 `module_root` 被拒、宿主/工作区秘密文件不可读、断网、`auto/off/wrapper`
  选择、真实 `PersistentPluginWorker` 启动与 ping）；实测修复了 venv 解释器符号链接被重复嵌套只读绑定导致
  `bwrap: Can't mount on symlink destination` 的缺陷（`_append_ro_bind` 跳过已被父目录覆盖的路径）。
  2026-12-18 另以当前工作区真实构建 `xadmin-server:verify`（linux/arm64，1.65 GB，约 50s，`--build-arg
  APT_MIRROR=http://mirrors.huaweicloud.com` 仅构建期加速）：默认非特权容器（镜像默认 seccomp、`uid=1001`）内
  `bubblewrap 0.12.0` 报 `No permissions to create a new namespace`；`--security-opt seccomp=unconfined` 仍于
  `--proc /proc` 处 `Operation not permitted`；仅 `--privileged` 7/7 PASS。worker 隔离现已先执行真实探测（与
  wrapper 同参数 + `/bin/true`，5s 超时、按路径缓存；`XADMIN_PLUGIN_WORKER_WRAPPER` 亦实测可执行，失败回退并记
  `probed=false` / 原因），探测失败时 `status` 报 `effective=none`、`auto/bwrap`
  告警回退无隔离、strict findings fail 并拒绝第三方 subprocess；不要把 `--privileged` 作为默认部署建议。
- **非特权容器内的最小权限组合（2026-12-20 OrbStack 实测）**：`xadmin-server:verify`（`bubblewrap 0.12.0`、镜像
  `USER 1001`、Debian 13、OrbStack 内核 `7.2.12-orbstack`、Docker 29.8.2）下：
  - 默认 seccomp 挡 user namespace（`No permissions to create a new namespace`）；
  - 仅 `seccomp=unconfined` 仍于 proc 挂载失败（`Can't mount proc on /proc: Operation not permitted`；`unshare` 侧
    `mount: /proc: fsmount() failed: VFS: Mount too revealing.`，因 Docker 默认 masked/readonly 子挂载）；
  - **`--security-opt seccomp=unconfined --security-opt systempaths=unconfined`（无 `--privileged`、无 `cap_add`）在
    `uid=1001` 下即可成功**；`apparmor=unconfined` 在无 AppArmor 的宿主上非必需；`SYS_ADMIN` 单独或配合
    `seccomp=unconfined` 并不能解决 proc 挂载问题；
  - 验证命令：
    ```bash
    docker run --rm --security-opt seccomp=unconfined --security-opt systempaths=unconfined \
      --entrypoint /usr/bin/bwrap xadmin-server:<ver> \
      --ro-bind / / --dev /dev --proc /proc --unshare-all --die-with-parent /bin/true
    ```
  - 安装器可选开关：`./xadmin.sh config plugin-isolation 1`（`PLUGIN_ISOLATION=1`，默认 `0` 不改变默认部署）为
    `server` / `celery` 追加同等 compose `security_opt`，`./xadmin.sh restart` 生效；目标机仍需允许非特权 user
    namespace（Ubuntu 24.04 核查 `kernel.apparmor_restrict_unprivileged_userns`）。
  - 同轮修复：`packages/xadmin-common/common/core/plugin/lifecycle_worker_env.py::_bwrap_wrapper` 原先只只读绑定
    `lifecycle_worker_server.py` 单文件，bwrap 空根下同目录支撑模块（`host_import_boundary.py` /
    `lifecycle_worker_host.py`）不可见，导致 `verify_worker_bwrap_linux.py` 的 `g_real_persistent_worker` 在任意
    权限下均报 `ModuleNotFoundError`（`--privileged` 与最小权限同为 6/7）；现将 worker 脚本同目录支撑模块一并
    只读绑定并加守护用例。修复后上述最小组合 `uid=1001` 实跑 `verify_worker_bwrap_linux.py` **7/7 PASS**
    （2026-12-20，`total=7 pass=7 fail=0`）。
- **部署前提（严格模式第三方 subprocess）**：官方镜像默认部署（默认 seccomp、`uid=1001`、compose 无特权 / `cap_add`）
  下 `bwrap` 探测失败使 `effective=none` 属**已记录事实**，严格模式会禁止第三方 `subprocess` 插件加载，
  `doctor --plugin <id>` 会列出「插件隔离前提」阻断项。按环境已知事实满足前提（不要把 `--privileged`
  或关闭 `XADMIN_PLUGIN_STRICT_SECURITY` 当默认方案——仅作最后手段且不推荐）：
  1. **允许非特权 user namespace**：宿主机 / 容器放开 userns（Ubuntu 24.04 检查 / 调整
     `kernel.apparmor_restrict_unprivileged_userns`、`kernel.unprivileged_userns_clone`，必要时核对
     `user.max_user_namespaces`），修改后复测 `bwrap` / `verify_worker_bwrap_linux.py`；
  2. **容器可选隔离档（2026-12-20 实测）**：安装器 `./xadmin.sh config plugin-isolation 1`
     （`PLUGIN_ISOLATION=1`，默认 0）给 `server` / `celery` 追加
     `security_opt: seccomp=unconfined, systempaths=unconfined`（无特权、无额外 capability），
     目标机仍需允许非特权 userns；
  3. **配置实测生效的隔离 wrapper**：`XADMIN_PLUGIN_WORKER_WRAPPER`（可执行路径 + 参数前缀；启动前跑一次
     `/bin/true` 实测，失败回退并记录 `probed=false` / 原因，严格模式不认作有效隔离）；
  4. **管理员逐包 inprocess 授权**：`xadmin package inprocess-opt-in <id>`（进程内无 OS 隔离，隔离更弱，不推荐作为默认）。
  处理后可运行 `python manage.py doctor --plugin <id>` 复检。
- **Ubuntu 24.04 真机 AppArmor/userns 复测与隔离档补充（2026-12-20，ubuntu 100.104.141.107）**：
  宿主 `kernel.apparmor_restrict_unprivileged_userns=1`、`kernel.unprivileged_userns_clone=1`、
  `user.max_user_namespaces=63640`，Docker 29.1.3 / 内核 6.8.0-151-generic；实测矩阵：
  - 宿主非 root `bwrap --unshare-all`：失败（`loopback: Failed RTM_NEWADDR: Operation not permitted` /
    `uid_map: Operation not permitted`）；宿主 root 成功；为 `/usr/bin/bwrap` 增加 AppArmor `userns,` profile 后
    宿主非 root 成功（宿主级可选方案，容器内不适用）。
  - 容器 `uid=1001` 默认安全选项：`No permissions to create new namespace`；
    `seccomp=unconfined + systempaths=unconfined`（`PLUGIN_ISOLATION=1`）：`Failed to make / slave: Permission denied`
    （Ubuntu 24.04 Docker 默认 AppArmor 拒绝挂载传播）；再追加 `apparmor=unconfined` 且宿主机
    `kernel.apparmor_restrict_unprivileged_userns=1` 时仍失败（`loopback: Failed RTM_NEWADDR`）。
  - 临时将宿主机 `kernel.apparmor_restrict_unprivileged_userns=0` 后，
    `seccomp=unconfined + systempaths=unconfined + apparmor=unconfined`（无 `--privileged`、无 cap_add）在
    `uid=1001` 下成功；`--privileged --user 0` 成功，`--privileged --user 1001` 仍失败。
  - 结论：Ubuntu 24.04 目标机需同时满足「宿主机允许非特权 userns（`kernel.apparmor_restrict_unprivileged_userns=0`
    或等价 AppArmor bwrap profile）」与「容器安全选项」——无 AppArmor 限制的宿主用 `PLUGIN_ISOLATION=1`，
    Ubuntu 24.04 用新增的 `PLUGIN_ISOLATION=2`（`seccomp=unconfined + systempaths=unconfined + apparmor=unconfined`，
    仍不使用 `--privileged` / `cap_add`）。
  - **不预置隔离 wrapper**：`XADMIN_PLUGIN_WORKER_WRAPPER` 仍由外部提供（nsjail / 容器等宿主特定隔离技术，
    且需外部权限配置）；内置 bwrap 探测失败时按既有口径回退/严格模式拒绝，不以特权 wrapper 或关闭严格模式作为默认。
- **分发包本地 dry-run 构建（2026-12-21）**：`python scripts/release_kernel.py check/build`（`xadmin-common`）与
  `python scripts/release_pypi_package.py check/build --package <p>` 逐包实跑 12 个独立分发（`xadmin-devtools` /
  `xadmin-cli` / `xadmin-io` 与官方 9 包，均为 1.0.0），版本事实源、tag 映射与 wheel / sdist 产物校验全部通过；
  产物落在 `/tmp/xadmin-pypi-dryrun-*`（未触发 SBOM / attestation 与真实上传）。真实上传仍待 5 组 GitHub
  secrets 配置与专属 tag 授权；CI 真发布路径由首次 `dry_run=false` 专属 tag 发布验证。
- **`dev up` 最小运行时**：用阿里云 `xadmin-server:5.1.1` 镜像在无宿主 `manage.py` 目录实跑 `dev init → dev up --isolated-db`，
  `database/migrate/load_init_json/runserver` 全 ok，`GET /api/common/api/health` 返回 HTTP 200
  （`status=true, db_status=true, redis_status=true`）；SIGINT/SIGTERM 均退出码 0 并清理容器与端口；`--no-serve` 正常退出。
  实测修复：`--no-serve` 不再发布端口、容器立即退出诊断与清理、SIGTERM 转中断清理、`DB_*`/`REDIS_*` 环境透传。
- **本地仓库真实发布**：临时 Verdaccio 真实发布当时的 `@xadmin-io/sdk@1.0.0`（7 files / 1.32 MB）与 `@xadmin-io/cli@1.0.0`（历史本地实测，非公网当前版本）
  （5 files / 10 KB）并干净安装验证 `xadmin-ext --help` 与入口加载；临时 `pypiserver` 真实 `uv publish`
  `xadmin-common` / `xadmin-devtools` / `xadmin-cli` 并仅从本地索引安装 `xadmin-cli==1.0.0`，在无宿主目录
  `xadmin --help` / `package create` / `package validate` 通过。
- **严格模式启用顺序**：实测 `runtime install --enable` 先于 `package grant` 会因空授权 `XADM-PKG-410` 失败；
  标准顺序为 `runtime install <pkg>` → `package grant <id> <permissions...>` → `runtime enable <id>`。
- **watchdog 声明**：`watchdog>=4` 已加入根 `[project].dependencies` 并同步 `uv.lock` / `requirements.txt`；
  `HOME=/Users/isummer uv lock --check` 通过；`Dockerfile-base` 经 `requirements.txt` 安装，重建基础镜像即自动携带。

## 七之三、远程 Linux 实机验证（2026-12-19）

完整记录见 [plugin-verification-remote.md](plugin-verification-remote.md)，结论摘要：

- **跨主机多节点**：Tailscale 内网两台 Ubuntu 24.04 节点（ubuntu 172.16.33.151 / test 172.16.33.152）
  共享独立 PG17 + Redis 8.10.4；两节点交叉安装不同归档后 `sync()` 收敛同一 generation、双方均从
  `PackageArtifact` 拉取对端制品并启用、`PackageInstallation.path` 保持原安装节点、`on_activate`
  每包仅安装节点执行一次（本地标记验证）；A 升级版本后 B 强收敛至新版本且不重复激活；
  `control_plane_lock` 跨主机争用忙拒（1.530s）→ 强杀持有进程后 2.302s 接管（epoch 递增）；
  watcher 驱动出箱 5/5 自动投递；两节点并发出箱 200 条事件无重复无遗漏（110/90）。
- **干净 Linux 安装/升级与签名包**：ubuntu 上由当前源码构建 amd64 server/web 镜像并生成
  `scripts/images/*.zst`（545 MB）；`./xadmin.sh install < /dev/null` 离线加载成功，全容器 healthy、
  `/api/common/api/health` 全 true；`/web/health/` 返回单 `Content-Type: application/json` 与完整安全头；
  Ed25519 签名包 `verify`（正确公钥通过 / 错误公钥与未签名 `XADM-PKG-403`）、`package install --key`
  → `package remove` → `purge`（备份 + 审计）→ `post_upgrade` + 健康检查；生产默认 `signed-only`
   拒绝未签名、显式 `allow-unsigned` 与 `--key` 均通过；`upgrade v6.0.0` 与
   `UPGRADE_UNATTENDED=1 ./xadmin.sh upgrade v6.0.0 < /dev/null` 均 `EXIT=0`、数据保留、回滚指引含本次备份路径
  （主确认在显式无人值守开关下跳过，默认仍为 `n`）。
- **bwrap / userns 前提**：`--privileged --user 0` 容器内 `verify_worker_bwrap_linux.py` **7/7 PASS**；
  Ubuntu 24.04 宿主机 `kernel.apparmor_restrict_unprivileged_userns=1` 使非特权 `uid=1001` 的 bwrap /
  `unshare -Ur` 被拒（`loopback RTM_NEWADDR` / `uid_map EPERM`），默认非特权容器探测失败并降级
  `effective=none`（严格模式拒第三方 subprocess）。目标机需允许非特权 userns 或用 `XADMIN_PLUGIN_WORKER_WRAPPER`
  / 容器隔离；不要把 `--privileged` 作为默认部署建议。**2026-12-20 补充**：非特权容器最小权限组合
  `seccomp=unconfined + systempaths=unconfined`（无特权/无 cap_add）已实测 `uid=1001` 7/7 PASS，
  安装器提供 `./xadmin.sh config plugin-isolation 1` 可选开关（见 §七之二）。
- **watcher / 多 worker / SDK**：3 进程共享根 60s 浸泡（`ok=true`、0 失败、无模块增长）与 15 分钟
  `--tracemalloc` 长时浸泡见远程页；gunicorn ASGI 3 worker（无 `--reload`）下插件路由 3 个 worker
  全部由 `v1` 热更新为 `v2` 且 pid 不变；`@xadmin-io/sdk@1.0.1` / `@xadmin-io/cli@1.0.2` npm 干净
  安装、Vite 构建与 TS 类型检查（消费者补 CSS 声明）通过。

## 八、插件市场（xadmin-market）

- **定位与归属**：面向管理员的自托管插件市场（目录发现 / 多源 / 在线安装升级 / 更新检测 / 评价审核），决策见 [ADR-112](../adr/ADR-112-self-hosted-plugin-market-and-source-protocol.md)，方案与分期见 [插件市场方案-2026.12.md](../plans/插件市场方案-2026.12.md)。交付为**独立官方包** `xadmin-market`（包 id / app `plugin_market`，`backend.assembly: optional`，包内模块 `plugin_market` 随 `full` 预设默认开启，专属分发 tag `xadmin-market-v`），走 Django app（installed）通道而非 runtime `.xadminpkg` 插件、不放进 `devtools`；`PACKAGE_DISABLE=plugin_market` 可整体摘除，模块停用后市场 API 全部 404、周期刷新跳过（表数据保留）。前端为新菜单页 `PluginMarket`（系统管理目录下，`/system/plugin-market/index`），与现有插件管理页 `SystemPlugin`（已安装 / 扩展管理 / 本机上传）互链；官方内置包只读展示并跳转模块管理，**不纳入在线安装**。**不做公共交易市场 / 在线支付 / 账号体系**。
- **源类型与索引协议**：`builtin`（官方已装包只读投影，不落表）/ `index`（官方内置静态索引一条 `is_system=true` 只读不可删，默认地址 `https://docs.dvcloud.xin/plugins/xadmin-plugin-index.json` 含官方示例 runtime 插件，可被 `XADMIN_PLUGIN_MARKET_OFFICIAL_INDEX_URL` 覆盖 + 自定义 URL 索引）/ `github`（仅解析 Release 的 `.xadminpkg` 资产，`draft` 跳过、`prerelease` 默认跳过；摘要必填，来自 asset `digest` / 同名 `.sha256` 旁路资产 / 源配置 `pinned_sha256`，三者皆无则标记不可安装；**不认源码分支或任意仓库直装**）/ 本机上传保留既有 `/api/xadmin/plugins/install` 与 `/api/xadmin/plugins/upgrade`。静态索引 `xadmin-plugin-index.json`（`schemaVersion: 1`）含 `source{id,name}` / `generatedAt` / `plugins[]`（`id` / `name` / `summary` / `description` / `categories` / `tags` / `author` / `license` / `homepage` / `repository` / `icon` / `latest` / `versions[]`），版本含 `version` / `host` / `sdk{backend}` / `publishedAt` / `size` / `sha256` / `signature{algorithm,keyId,value}` / `downloadUrl` / `permissions` / `changelog` / `deprecated`；**索引是不可信元数据**，仅做展示与候选，安装后以归档内 `xadmin.json` 为准并强制比对清单 `id` / `version`。
- **HTTP 端点概览**（`/api/xadmin/plugin-market/`，无尾斜杠，挂新菜单页 `PluginMarket`，参与模块裁剪前缀 `^/api/xadmin/plugin-market`）：

  | 方法与路径 | 权限码 | 说明 |
  | --- | --- | --- |
  | `GET /api/xadmin/plugin-market/catalog` | `catalog:PluginMarket` | 聚合目录：`q` / `source_id` / `category` / `origin`（runtime / builtin / all）/ `installed` / `updatable` / `sort` / 分页；返回 `items` / `total` / `sources` / `refreshing` |
  | `GET /api/xadmin/plugin-market/plugins/<package_id>` | `retrieve:PluginMarket` | 详情：多源合并、版本与权限清单、兼容性、安装态（`installed_version` / `enabled` / `updatable` / `granted_permissions`）、评价汇总与源问题 |
  | `GET /api/xadmin/plugin-market/updates` | `updates:PluginMarket` | 已装运行时插件 × 目录最新兼容版本的可更新列表（含变更说明与 `source_id`） |
  | `POST /api/xadmin/plugin-market/install` / `.../upgrade` | `install:PluginMarket` / `upgrade:PluginMarket` | body `{source_id, package_id, version?, enable?, force?}`：服务端下载 → 校验 → 经契约调用宿主安装 / 升级 |
  | `GET` / `POST /api/xadmin/plugin-market/sources`；`PATCH` / `DELETE .../sources/<pk>` | `list` / `create` / `update` / `remove:PluginMarketSource` | 源列表与增改删（官方源仅可切 `enabled`，不可改 URL / 类型 / 删除，删除 409 `XADM-PKG-445`） |
  | `POST /api/xadmin/plugin-market/sources/<pk>/refresh` / `.../test` | `refresh` / `test:PluginMarketSource` | 立即刷新单源（失败保留旧快照写 `last_error`）/ 仅探测解析不落库 |
  | `POST /api/xadmin/plugin-market/plugins/<package_id>/reviews` | `review:PluginMarket` | 本人评价 upsert（`{rating: 1~5, content: ≤2000}`，每用户每插件一条） |
  | `GET /api/xadmin/plugin-market/reviews`；`PATCH .../reviews/<pk>` | `list` / `moderate:PluginMarketReview` | 管理端评价列表 / 审核（`{status: "published" / "hidden"}`） |

  以上共 14 个权限点；授权衔接端点 `GET/PUT /api/xadmin/plugins/<id>/grants`（`listGrants:SystemPlugin` / `updateGrants:SystemPlugin`，复用既有 grant 服务与严格模式 fail-closed）。周期任务 `refresh_plugin_market_sources_job`（默认 6h，`XADMIN_PLUGIN_MARKET_REFRESH_SECONDS=0` 关闭自动刷新）。
- **信任边界与防护**：信任链不变——下载后强制 `sha256` 与索引一致、包内清单 `id` / `version` 一致（`XADM-PKG-443`）、Ed25519 验签（沿用 `trust_store` 与 `XADMIN_PACKAGE_SIGNATURE_POLICY`，生产默认 `signed-only`，未签名仅显式 `allow-unsigned`）、`PackagePermissionGrant` / `PermissionPolicy` 授权（严格模式空授权 fail-closed，空授权 `XADM-PKG-410`）与沙箱，经 `devtools.contracts` 契约缝调用 `RuntimePluginHost`，不绕过既有安装 / 审计链路。SSRF：源 URL 仅 `http(s)`、禁 userinfo；默认拒绝回环 / 私网 / 链路本地 / 元数据地址（需源级 `allow_private_network=true` 显式开启），解析与每次重定向重新校验，下载 URL 主机限源主机 / `allowed_hosts` / 类型白名单（GitHub 固定资产主机，逐跳校验）。上限：索引 ≤2 MiB（`XADMIN_PLUGIN_MARKET_INDEX_MAX_BYTES`）、归档 ≤`XADMIN_PLUGIN_UPLOAD_MAX_BYTES`（默认 20 MiB）、连接 / 读取超时与并发上限，归档内部限制沿用 `verify_archive`；源 Token 走敏感配置加密 / 环境变量引用，API 只回「已配置 / 掩码」，日志不打印 Token 与查询串；所有外发请求由后端代理（不扩张前端 CSP `connect-src`）。
- **评价与审核**：本地表存储，`pending`（先审后发开启时）/ `published` / `hidden` 三态；默认发布即展示、管理员可隐藏，`XADMIN_PLUGIN_MARKET_REVIEW_PREMODERATE=1` 先审后发（默认关闭，写入 `pending`，审核通过转 `published`）；纯文本渲染（不 v-html、不支持 HTML / Markdown）、长度与评分校验、评价提交按用户限流（30/min）。
- **问题码**（`XADM-PKG-440~446`）：`440` 源不可达 / 超时 / HTTP 错误 / 限流；`441` 索引格式非法 / 字段越界 / 超上限；`442` 条目或版本不存在 / 宿主或 SDK 不兼容；`443` 下载 sha256 或包内清单 `id`/`version` 与索引不一致；`444` 下载被拒（超限 / 主机不在白名单 / 非法重定向 / 私网拦截）；`445` 源配置非法 / 重名 / 官方源不可改删；`446` 评价非法（评分越界 / 内容超长 / 无权限）；既有 `401` / `402` / `403` / `406` / `409` / `410` / `427` / `428` 原样透传。
- **自建 PyPI / npm 仓库不在 xadmin 内**：不做成 xadmin 模块或插件、不做管理面，保持独立基础设施（托管优先，`ops/registry/` 自建栈仅内网 / air-gapped 备选），见 [self-hosted-registry.md](../ops/self-hosted-registry.md) §十二。
- **第三方上架与安装闭环**：`xadmin market index build --dir <dist> --output xadmin-plugin-index.json [--source-id/--source-name/--base-url/--generated-at] [--force]` 从目录内 `.xadminpkg` 生成索引（同 id 多版本聚合、PEP 440 取 latest、写入 sha256/size 与签名信封），`xadmin market index verify <index.json>` 做协议自检；管理员在插件市场配置索引 / GitHub Releases 源或本机上传后安装授权，详见 [plugin-market-publishing.md](plugin-market-publishing.md)。

## 九、参考

- 安全与信任：[plugin-security-and-trust.md](../architecture/plugin-security-and-trust.md)
- 生命周期与托管流程：[plugin-runtime-lifecycle.md](../architecture/plugin-runtime-lifecycle.md)
- 插件市场决策：[ADR-112](../adr/ADR-112-self-hosted-plugin-market-and-source-protocol.md)
- CLI 与 HTTP 端点参考：[plugin-api-reference-cli.md](plugin-api-reference-cli.md)
- 已知限制与边界：[plugin-limitations-and-roadmap.md](plugin-limitations-and-roadmap.md)
- 专项验证与复跑命令：[plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md)
- 官方 app 包发布与回滚：[official-package-release.md](../ops/official-package-release.md)
