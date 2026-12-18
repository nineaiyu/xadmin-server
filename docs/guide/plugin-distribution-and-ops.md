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
  同一归档并纳入校验和与 SBOM。
- **校验**：`xadmin package verify <归档> [--key <公钥>] [--trusted-keys <目录>] [--json]` 校验条目路径安全、
  校验和、SBOM、清单兼容与 Ed25519 签名，输出 `checksums_ok` / `frontend_files` 等字段。
- **归档读取限额（`XADM-PKG-401`，验签前即拒）**：条目 ≤4096、单条目解压 ≤32 MiB、累计解压 ≤128 MiB、压缩包 ≤128 MiB、
  压缩比 ≤200（超过 1 MiB 的条目）、按 64 KiB 分块流式读取；越界 / 路径穿越 / 绝对路径 / 符号链接 / 重复条目等一律拒绝。
- **前端产物**：`xadmin-ext <source-dir> --out <out-dir> [--version x.y.z] [--minify] [--sign-key <pem>]
  [--key-id <id>] [--json]`（`@xadmin-io/cli`，位于 `xadmin-client/packages/xadmin-cli/`）；宿主仓内兼容入口
  `pnpm --dir ../xadmin-client build:runtime-extension -- <src> --out <out>`。
- **安装时校验锚点**：归档安装 / 升级记录 `PackageInstallation.artifact_sha256` 并保存 `PackageArtifact`；
  本地完整性以该摘要与已验签归档为信任根，`.xadminpkg-checksums` 仅作参考副本，加载前在私有快照完成复核
  （见 [plugin-security-and-trust.md](../architecture/plugin-security-and-trust.md) §四）。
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
- **HTTP 管理端点**（`/api/xadmin/plugins`，无尾斜杠，DRF 默认鉴权 + 菜单权限点，权限码挂在 `SystemCodeGen` 页面下）。停用 `devtools` 模块时 `/api/xadmin/plugins/*`、`/api/xadmin-ext/*`、`/api/xadmin/extensions-admin/*` 全部 404、watcher 不启动（`devtools.routes` 声明）；模型 / 迁移 / 种子保留：

  | 方法与路径 | 权限码 | 说明 |
  | --- | --- | --- |
  | `GET /api/xadmin/plugins` | `list:SystemCodeGen` | 只读列表（条目 + 依赖顺序 + 问题，含 `integrity`） |
  | `GET /api/xadmin/plugins/health` | `health:SystemCodeGen` | 健康快照（有插件问题时仍 200，由 `ok` 反映） |
  | `GET /api/xadmin/plugins/routes` | `routes:SystemCodeGen` | 进程内 runtime 路由表只读快照 |
  | `GET /api/xadmin/plugins/<id>` | `retrieve:SystemCodeGen` | 单插件详情；未知插件 404 |
  | `POST /api/xadmin/plugins/<id>/enable` | `enable:SystemCodeGen` | 校验依赖后持久化并加载 |
  | `POST /api/xadmin/plugins/<id>/disable` | `disable:SystemCodeGen` | 移除启用意图并停用 / 卸载 |
  | `POST /api/xadmin/plugins/<id>/reload` | `reload:SystemCodeGen` | 热重载（保留启用状态，失败回滚） |
  | `POST /api/xadmin/plugins/<id>/rollback` | `rollback:SystemCodeGen` | 恢复 `.history` 最近版本 |
  | `POST /api/xadmin/plugins/<id>/remove` | `remove:SystemCodeGen` | 卸载：body 或 query 的 `confirm` 必须与 id 精确一致（否则 409 / `XADM-PKG-407`） |
  | `POST /api/xadmin/plugins/install` | `install:SystemCodeGen` | `multipart` 上传 `file`（`.xadminpkg`，默认上限 20 MB），可选 `enable` / `force` |
  | `POST /api/xadmin/plugins/upgrade` | `upgrade:SystemCodeGen` | `multipart` 上传 `file`，覆盖落盘并保留启用状态 |

  健康快照 `GET /api/xadmin/plugins/health` 含 `ok`、`counts`、`desired{enabled,generation}`、`actual{active,generation}`、`drift[]`、`observed{applied_generation,desired_generation,generation_in_sync,effective_backend,worker_isolation,inprocess_opt_in[]}`、`plugins[]`、`problems[]`、`manager`。插件条目含 `enabled` / `active` / `desired_enabled` / `observed`（`active`、`generation{applied,desired,in_sync}`、`sandbox_mode`、`effective_backend`、`worker_isolation`、`inprocess_opt_in`、`last_error`）/ `drift`；`drift` 说明 desired 与实际激活的差异及原因，无 manager 状态时 `active=false`（`pending`）。

  响应信封 `{code, detail, requestId, timestamp, data}`：成功 `code=1000` / HTTP 200；失败 `code=1001`、
  `data.problems[]` 带问题码，HTTP 状态 `XADM-PKG-301` → 404、`XADM-PKG-409` / `XADM-PKG-407` → 409、其余 400。
  签名归档的 `--key` 校验仅 CLI 支持（HTTP 使用宿主可信公钥与签名策略）。
- **多节点**：归档安装 / 升级写 `PackageArtifact`；DB 控制面 `sync()` 对已启用 `runtime_archive` 记录：
  本地缺失拉取（`overwrite=False`）、本地版本与控制面不一致强收敛（`overwrite=True`，旧版本入 `.history`，
  `XADMIN_PLUGIN_ARTIFACT_SYNC_VERSION=0` 可关闭）；缺制品 `XADM-PKG-404`、摘要不一致 `402`、落位失败 `409`。
  制品上限默认 8 MiB（`XADMIN_PLUGIN_ARTIFACT_MAX_BYTES`），超限或 DB 写入失败时需配置
  `XADMIN_PLUGIN_ARTIFACT_DIR` 目录回退。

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
  `worker` / `beat` / `cli` / `test` 跳过。watcher 默认 1 秒轮询 + ±10% 抖动
  （`XADMIN_PLUGIN_RUNTIME_WATCH_JITTER`），`watchdog` 已声明为默认运行依赖（`watchdog>=4`，进入 `uv.lock` /
  `requirements.txt`；已有基础镜像需按 workflow 重建后生效），可用时事件驱动（`driver="watchdog"`），
  否则回退轮询（`driver="polling"`）；`XADMIN_PLUGIN_RUNTIME_WATCH=0` 关闭。
- **代次收敛**：DB 控制面下启停 / 授权变更推进全局 `generation`，各进程 `sync()` 按代次收敛并热重载受影响包；
  `on_activate` 经 `claim_activation` 同代次单写，不重复执行。
- **出箱运维**：`xadmin_outbox list [--status ...] [--limit 50] [--json]`、
  `dispatch [--limit 100] [--json]`、`dispatch --loop [--interval 5] [--limit 100] [--json]`、
  `dead-letters [--limit 100] [--json]`、`replay <event_id> [--json]`；事务内 `on_commit` 入箱，
  入箱失败计数经 `outbox_enqueue_failure_stats()` 暴露（不阻断业务）。无 watcher 的部署用
  `dispatch --loop` 或定时任务补充分派；watcher 存在时经 `maybe_dispatch_outbox()` 节流自动分派。
  `dispatch --loop` 收到 SIGTERM 会跑完当前轮再退出并释放本 owner 的 `processing` 行（`attempts` 保留、epoch 递增）；
  出箱按 epoch / owner fencing，晚到的 worker 不能覆盖已 `delivered` / `dead` 的行。
- **健康输出**：`xadmin runtime health --json` 含 `plugins[]`（含 `integrity`）、`watcher` 统计、`manager` 健康；
  `xadmin runtime status <id> --json` 含 `integrity` / `extensions` / `registered` / `watcher`。

## 六、工具链与门禁现状

| 能力 | 现状 | 本地命令 / 位置 |
| --- | --- | --- |
| 统一 CLI | `xadmin`（`xadmin-cli` 分发名，`packages/xadmin-cli/`）；文件类命令零宿主可用 | `uv run python manage.py xadmin ...` / `xadmin ...` |
| 脚手架 | `package create --template fullstack\|fullstack-runtime\|backend\|adapter\|widget`、`adopt`、`migrate-plugin`、`generate_crud --plugin` | 模板默认 `sandbox.mode="subprocess"`；`XADMIN_PACKAGE_TRUSTED_INPROCESS=1` 生成 inprocess |
| 前端工具 | `@xadmin-io/cli`（`xadmin-ext`）已独立；宿主 `pnpm build:runtime-extension` 兼容转发 | `xadmin-client/packages/xadmin-cli/` |
| 前端 SDK | `@xadmin-io/sdk` 自包含 `dist-bundle` + 自包含类型；发布脚本 `pnpm publish:sdk`（默认 dry-run） | `xadmin-client/packages/xadmin-sdk/` |
| 兼容矩阵 | `scripts/check_plugin_compat_matrix.py`（官方包 / 示例 / 模板清单与前端扩展清单；`--json`；`--host-versions 6.0.0` 多宿主静态矩阵）；`scripts/run_plugin_host_matrix.py`（容器安装级矩阵：安装 / 授权 / 启用 / health / verify / 不兼容拒绝） | 单宿主线接入 `lint.yml`；多宿主静态矩阵 `plugin-compat-matrix.yml`（夜间 + 手动，见 [ci-gates.md](../ci-gates.md)） |
| watch 预算门禁 | `scripts/check_plugin_watch_budget.py --json`（fake watchdog 验证事件驱动 / 轮询回退统计字段与短基准；`--soak-seconds N`） | 已接入 `lint.yml` |
| 指标聚合 | `devtools/services/plugin_metrics.py`：`collect_plugin_metrics()` / `render_prometheus()`；`xadmin runtime metrics --format prometheus|json [--json]` 已接入 | `xadmin runtime metrics --help` |
| 发布流水线 | `xadmin-client/.github/workflows/publish-sdk.yml`（`@xadmin-io/sdk`）、`publish-cli.yml`（`@xadmin-io/cli`）、`xadmin-server/.github/workflows/publish-xadmin-cli.yml`（`xadmin-cli`） | 均为 `workflow_dispatch`、`dry_run` 默认 `true`；已公网发布并确认 npm `@xadmin-io/sdk@1.0.1` / `@xadmin-io/cli@1.0.2`、PyPI `xadmin-io` / `xadmin-cli` / `xadmin-devtools` / `xadmin-common` |
| 规模 / 浸泡 | `scripts/plugin_runtime_scale_bench.py`、`scripts/plugin_runtime_traffic_soak.py`、`scripts/plugin_runtime_watch_soak*.py` | 见 [plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md) |
| 前端构建期裁剪 | `xadmin-client/build/modulePrune.ts` + `scripts/module-manifest-sync.mjs` | 已实现并有单测 |

## 七、分发项现状与剩余边界（如实边界）

- **公网发布**：npm `@xadmin-io/sdk@1.0.1` / `@xadmin-io/cli@1.0.2` 与 PyPI `xadmin-io` / `xadmin-cli` /
  `xadmin-devtools` / `xadmin-common` 均已发布并干净安装验证；`xadmin-client` 的 `NPM_TOKEN` secret 已配置，
  `xadmin-server` 的 PyPI 发布 secrets（`XADMIN_CLI_PUBLISH_URL` / `XADMIN_CLI_PUBLISH_TOKEN`、`KERNEL_PUBLISH_URL` /
  `KERNEL_PUBLISH_TOKEN`）待配置（当前本机 `uv auth` 凭据发布，见 §七之二）。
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
  wrapper 同参数 + `/bin/true`，5s 超时、按路径缓存），探测失败时 `status` 报 `effective=none`、`auto/bwrap`
  告警回退无隔离、strict findings fail 并拒绝第三方 subprocess；不要把 `--privileged` 作为默认部署建议。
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

## 八、参考

- 安全与信任：[plugin-security-and-trust.md](../architecture/plugin-security-and-trust.md)
- 生命周期与托管流程：[plugin-runtime-lifecycle.md](../architecture/plugin-runtime-lifecycle.md)
- CLI 与 HTTP 端点参考：[plugin-api-reference-cli.md](plugin-api-reference-cli.md)
- 已知限制与边界：[plugin-limitations-and-roadmap.md](plugin-limitations-and-roadmap.md)
- 专项验证与复跑命令：[plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md)
