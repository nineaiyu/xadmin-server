# 部署与运维手册 · 配置速查表（config-reference）

> 本文为《部署与运维手册》子页（§9 配置速查表）。
> 概览（本地开发与排查）见 [deployment.md](deployment.md)；容器部署见 [deployment-docker.md](deployment-docker.md)。

## 9. 配置速查表

> 覆盖「启动必须知道」的进程级配置项。默认值以 `config_example.yml`（未创建 `config.yml` 时的兜底配置）
> 为准，与 `server/conf/defaults.py` 的代码兜底一致；两处不一致的项在下表单独标注。

**取值优先级**：`config.yml` / `config.py` 的值 > **同名环境变量** > 代码兜底默认值。
配置文件里写了空值（如 `SECRET_KEY:`）等同未赋值，环境变量仍可生效。
环境变量按兜底默认值的类型自动转换（bool / 数字 / 列表与字典用 JSON 串）。
容器形态下 compose 未声明 `environment` 透传，需在 compose override 的 `environment` 段
或 `docker compose exec -e KEY=value` 显式传入。

### 9.1 启动与安全

| 配置键 | 环境变量 | 默认值 | 必填 | 说明 |
|---|---|---|---|---|
| `SECRET_KEY` | 同名 | 空 → 自动生成并持久化 `data/.secret_key` | 生产必填 | 同时用于 JWT 签名与字段级加密；多实例必须一致，丢失会导致登录态失效与已加密数据不可解 |
| `SECRET_KEY_AUTO_GENERATE` | 同名 | `false` | 否 | 显式 `true` 强制自动生成；回落 `config_example.yml` 或 `DEBUG=true` 时自动生效 |
| `DEBUG` | 同名 | `false` | 否 | 开发开启；开启后 Host 校验放行、WebSocket 走 daphne |
| `DEBUG_DEV` | 同名 | `false` | 否 | 输出 SQL 日志 |
| （隐式装配开关） | `XADMIN_AUTO_DEMO_SEED` / `XADMIN_AUTO_DAPHNE` | 开启 | 否 | `DEBUG`/`DEBUG_DEV` 触发 demo-seed 装配 / 插入 daphne；显式 `0`/`false`/`no`/`off` 关闭（`XADMIN_APPS` 显式含 `demo` 不受影响） |
| `ENABLE_DJANGO_ADMIN` | 同名 | `false` | 否 | 是否挂载 Django admin（`/admin/`）。默认关闭：该入口只认 session，绕过验证码/登录锁定/登录访问策略/MFA；需要数据排查时显式开启并限制来源 |
| `ALLOWED_HOSTS` | 同名（JSON 数组） | `[]` | 生产必填 | DEBUG 下默认放行所有 Host |
| `TRUSTED_PROXY_IPS` | 同名（JSON 数组） | `[]` | HTTP 反代场景必填 | 仅代理会注入 `X-Forwarded-For` 时可配；纯 TCP 代理勿配 |
| `SECURITY_HTTPS_ENABLED` | 同名 | `false` | 否 | 开启后强制 Secure Cookie + HSTS |
| `SECURITY_HTTPS_REDIRECT_ENABLED` | 同名 | `false` | 否 | 要求代理传递 `X-Forwarded-Proto` |
| `CORS_ALLOW_ALL_ORIGINS` / `CORS_ALLOWED_ORIGINS` | 同名 | `false` / `[]` | 跨域部署必填 | 同源（nginx 反代）部署无需配置 |
| `CSRF_TRUSTED_ORIGINS` / `CSRF_REQUIRE_ORIGIN` | 同名 | `[]` / `false` | 否 | Cookie 认证（X-Token 回退）写请求的服务端 CSRF 兜底：`Origin`（或 `Referer` 源）须命中同源或 `CSRF_TRUSTED_ORIGINS` 白名单；两者都缺失时按 `CSRF_REQUIRE_ORIGIN` 决定（默认放行，保持 CLI/脚本兼容）。Bearer / PAT 头认证不受影响 |
| `AUTH_COOKIE_HTTPONLY` | 同名 | `false` | 否 | 登录态 token 的服务端 HttpOnly Cookie 承载（双模式开关）：`false` = 现状（token 在响应体、前端写 JS Cookie）；`true` = 登录/刷新/模拟换签下发 `HttpOnly; SameSite=Lax; Secure(HTTPS)` 的 X-Token / X-Refresh-Token 并从响应体剥离明文（`X-Auth-Mode` 标记 + capabilities 的 `auth_transport` 字段供前端判定）。Bearer/PAT 双读兼容；**分阶段上线顺序与回滚见 [ADR-101](../adr/ADR-101-auth-cookie-dual-mode.md) §三**（系统配置页可热更，免重启） |
| `MEDIA_SIGNED_URL_REQUIRED` / `MEDIA_SIGNED_URL_TTL` / `MEDIA_SIGNED_URL_BIND_USER` | 同名 | `true` / `3600` / `true` | 否 | 敏感媒体命名空间（导出 / 附件 / 对象存储缓存）的签名 URL：开关（关闭回落登录态）/ 有效期（秒）/ 是否绑定签发用户（关闭回落仅「路径+过期」旧口径，他人可复用链接，仅供确有共享需求的部署放宽） |
| `LANGUAGE_CODE` / `TIME_ZONE` | 同名 | `zh-hans` / `Asia/Shanghai` | 否 | |
| `MEDIA_X_ACCEL_PREFIX` | 同名 | 空 | 否 | 受鉴权媒体的 nginx 内部重定向前缀；生产推荐 `/_protected_media`（需 nginx 声明同名前缀的 `internal` location，见 [§3.2](#32-受鉴权媒体与出站请求2026-09-27)） |
| `MEDIA_MODEL_IMAGE_VISIBILITY` | 同名 | `public` | 否 | 模型图片（头像类 `ProcessedImageField` 的原图与缩略图）可见性：`public` = 站内公开契约（默认，[storage.md §5.1](storage.md#51-媒体访问契约登录态可见不按记录级数据权限过滤)）；`restricted` = 按记录数据权限收敛（无行/不可见一律 404，原图与缩略图一并收敛；跨部门头像渲染与「先传后存」表单预览会随之变化——产品确认需要收敛时一行切换） |

### 9.2 数据库

| 配置键 | 环境变量 | 默认值 | 必填 | 说明 |
|---|---|---|---|---|
| `DB_ENGINE` | 同名 | `postgresql` | 否 | 取值 `sqlite3` / `mysql` / `oracle` / `postgresql` / `vastbase` |
| `DB_HOST` | 同名 | `postgresql`（compose 服务名） | 否 | **非 Docker 本地开发改 `127.0.0.1`** |
| `DB_PORT` | 同名 | `5432` | 否 | |
| `DB_USER` / `DB_DATABASE` | 同名 | `server` / `xadmin` | 否 | |
| `DB_PASSWORD` | 同名 | 空（compose 强制注入，见 `.env.example`） | 生产必填 | 生产必须改为随机值，`config.yml` 与 compose `.env` 同步 |
| `DB_POOL` | 同名 | `true` | 否 | 仅 `DB_ENGINE=postgresql` 生效（psycopg3 服务端连接池） |
| `DB_POOL_MIN_SIZE` / `DB_POOL_MAX_SIZE` | 同名 | `2` / `8` | 否 | 容量核算：`GUNICORN_MAX_WORKER × MAX_SIZE + celery 子进程数 × MAX_SIZE` 应小于 PG `max_connections` |

本地非 Docker 的三种连法（SQLite / 本机 PG / 本机 MySQL）见 `config_example.yml` 数据库段的注释块。

### 9.3 Redis

| 配置键 | 环境变量 | 默认值 | 必填 | 说明 |
|---|---|---|---|---|
| `REDIS_HOST` | 同名 | `redis`（compose 服务名） | 否 | 非 Docker 本地开发改 `127.0.0.1` |
| `REDIS_PORT` | 同名 | `6379` | 否 | |
| `REDIS_PASSWORD` | 同名 | 空（compose 强制注入，见 `.env.example`） | 生产必填 | |
| `DEFAULT_CACHE_ID` / `CHANNEL_LAYERS_CACHE_ID` / `CELERY_BROKER_CACHE_ID` | 同名 | `1` / `2` / `3` | 否 | 缓存 / WebSocket / broker 三库分离 |

### 9.4 服务与任务

| 配置键 | 环境变量 | 默认值 | 必填 | 说明 |
|---|---|---|---|---|
| `HTTP_BIND_HOST` / `HTTP_LISTEN_PORT` | 同名 | `0.0.0.0` / `8896` | 否 | |
| `GUNICORN_MAX_WORKER` | 同名 | `4` | 否 | API worker 数；容量规划与实测数据见 §3.3 |
| `CELERY_WORKER_COUNT` | 同名 | `4` | 否 | 默认队列 worker 并发（模板与代码兜底已对齐） |
| `CELERY_HEAVY_POOL` / `CELERY_HEAVY_CONCURRENCY` | 同名 | `prefork` / `4` | 否 | heavy 队列（导入/导出/批量）worker；默认多进程（CPU 密集绕开 GIL），可改 `threads` |
| `CELERY_FLOWER_HOST` / `CELERY_FLOWER_PORT` | 同名 | `127.0.0.1` / `5566` | 否 | |
| `CELERY_FLOWER_AUTH` | 同名 | 空 | 非本机访问必填 | 未配置时 Flower 仅允许绑定 `127.0.0.1`，绑其他地址拒绝启动 |

### 9.5 模块裁剪与应用登记

| 配置键 | 环境变量 | 默认值 | 必填 | 说明 |
|---|---|---|---|---|
| `MODULE_PRESET` | 同名 | `full` | 否 | `core` / `standard` / `full`，详见[模块化与功能裁剪](../architecture/模块化与功能裁剪.md) |
| `MODULE_ENABLE` / `MODULE_DISABLE` | 同名（JSON 数组） | `[]` | 否 | 在预设基础上增删模块 |
| `PACKAGE_PROFILE` | 同名 | 空（等价 `full`） | 否 | 包级 profile 快捷档：`full` / `standard` / `minimal`，启动期展开为 `PACKAGE_DISABLE` 并与显式 `PACKAGE_DISABLE` 取并集（见下） |
| `PACKAGE_DISABLE` | 同名（JSON 数组） | `[]` | 否 | 包级摘除（硬裁剪）：列出的官方包不进 `INSTALLED_APPS`（表与数据保留），其模块恒停用——路由 / WS / 菜单 / 权限点一并隐藏，依赖它的非内核模块级联停用；仅 `backend.assembly=optional` 的官方包可摘除，约束见下 |
| `XADMIN_APPS` | 同名（JSON 数组） | `["demo"]` | 否 | 新业务 app 必须登记（参与 migrate 与路由注入）；**代码兜底值为 `[]`**（模板为开发友好开启 demo） |

`PACKAGE_PROFILE` 补充说明：

- **映射（单一事实源 `packages/xadmin-common/common/core/package/profiles.py`）**：
  - `full`（默认 / 留空）：不禁用任何官方包；
  - `standard`：禁用 `open_platform`、`integrations`（保留 `message` / `dataset` / `ai` / `approval`）；
  - `minimal`：禁用全部 10 个可摘包 `open_platform`、`integrations`、`message`、`dataset`、`ai`、`approval`、`plugin_market`、`ldap`、`ops_monitor`、`datamask`
    （`dataset` 依赖 `approval`，同摘合法）。
- **合并与生效**：settings 导入期把 profile 展开为禁用清单，与显式 `PACKAGE_DISABLE` 取并集（profile 在前、显式追加、去重保序）；
  `PACKAGE_PROFILE` 留空时行为与未配置该键完全一致；未知 profile 在 settings 导入期抛 `ImproperlyConfigured` 拒绝启动。
- **前端与校验**：`python manage.py xadmin package profile list|show <name>` 输出禁用包清单、`PACKAGE_DISABLE` 与
  `VITE_PACKAGE_DISABLE`（前端构建期参数，需同组重建）；`validate_package_profile` 复用装配期校验，检查禁用项均为合法
  `optional` 官方包且无已装配核心段包 `requires` 命中。`demo`（`XADMIN_APPS`）依赖 `approval`，`demo_seed` 条件装配依赖全部
  可摘包，使用 `standard` / `minimal` 时需确保 `XADMIN_APPS` 不含 `demo` 且关闭隐式 demo-seed（生产默认关闭）。
- **安装器**：`./xadmin.sh config package-profile [full|standard|minimal]` 写入 `config.txt` 的 `PACKAGE_PROFILE`（重启生效），
  并打印对应的 `PACKAGE_DISABLE` / `VITE_PACKAGE_DISABLE` 与前端重建命令。

`PACKAGE_DISABLE` 补充说明：

- **取值来源**：`XADMIN_CONFIG_OVERRIDES`（最高）> `config.yml` > 同名环境变量（JSON 数组，或逗号分隔串）> 默认 `[]`（= 全部装配）。
- **启动期 fail-fast**（settings 导入期抛 `ImproperlyConfigured`，拒绝启动）：
  1. 名单里只能是已知官方包，否则报「含未知官方包」；
  2. 只能摘 `backend.assembly=optional` 的官方包，否则报「不可摘除包」，错误信息末尾列出当前可摘除的包（没有则显示「无」）；
  3. 被已装配包的清单 `requires` 依赖时报「被已装配包依赖」，需一并从 `XADMIN_APPS` 摘除依赖方（或关闭 demo-seed 条件装配），或保留被依赖的包；
  4. 同一个包不得同时出现在 `XADMIN_APPS`（二者互斥）。
- **生效方式**：改后需重启进程；前端需按同组模块重新构建（前端构建期按模块清单裁剪视图与路由）。被摘包的模块不得再经 `MODULE_ENABLE` 或模块管理页显式启用。
- **现状**：可摘除（`optional`）官方包为 `ai`、`approval`、`dataset`、`integrations`、`message`、`open_platform`、`plugin_market`；
  `approval` 被 `dataset` 的 `requires` 依赖，须与 `dataset` 一起摘除；其余为 `core` 常驻 / `xadmin-apps` / `demo-seed` 装配（`captcha` / `mfa` 为内核身份内置，不开放摘除）。

### 9.6 可观测与调试

| 配置键 | 环境变量 | 默认值 | 必填 | 说明 |
|---|---|---|---|---|
| `LOG_LEVEL` / `LOG_FORMAT` / `LOG_BACKUP_COUNT` | 同名 | `WARNING` / `text` / `30` | 否 | 日志级别 / `text` 或 `json` / 按天滚动保留天数（0 = 不清理） |
| `SENTRY_DSN` | 同名 | 空 | 否 | 空 = 完全不初始化 |
| `SENTRY_ENVIRONMENT` / `SENTRY_TRACES_SAMPLE_RATE` | 同名 | `production` / `0.0` | 否 | |
| `METRICS_ENABLED` / `METRICS_TOKEN` | 同名 | `true` / 空 | 否 | 默认开启（ADR-082 转正）；抓取仍需配置 token（`Authorization: Bearer <token>`），未配置时端点 403 |
| `BASIC_AUTH_ENABLED` | 同名 | `false` | 否 | base64 明文凭证，仅本地调试开启 |
| `SILK_ENABLED` | 同名 | `false` | 否 | 仅 `DEBUG` / `DEBUG_DEV` 生效，需装 `requirements-dev.txt` |

### 9.7 初始化专用（非 Django 配置）

| 名称 | 来源 | 默认值 | 说明 |
|---|---|---|---|
| `XADMIN_ADMIN_PASSWORD` | 环境变量（`init_data.py` 专用） | 随机生成 | 优先级：命令行 `--admin-password` > 该环境变量 > 随机生成（仅打印一次） |

### 9.8 生效方式：重启 vs 热更新

| 类别 | 覆盖范围 | 生效方式 |
|---|---|---|
| **进程级配置** | 本表 §9.1–§9.6 全部键 | 进程启动期读取 → 改后**重启**（`python manage.py restart` 或 `docker compose up -d`） |
| **运行期参数** | `SysConfig` 属性键：`FILE_UPLOAD_SIZE` / `PICTURE_UPLOAD_SIZE` / `PAT_RATE_LIMIT` / `CSP_MODE` / `CSP_REPORT_URI` / `OAUTH_PROVIDERS` / `SCIM_*` / `AUDIT_DIFF_MODELS` / `OUTBOUND_ALLOWED_HOSTS` / 审批相关 / 文件预览与保留期 / 导入导出保留期 / `CHAT_HISTORY_DAYS` / `BACKUP_ALERT_TOKEN` / `OPS_ALERT_TOKEN` 等 | 管理页「系统管理 → 系统配置」修改后**即时生效**（保存即失效缓存）。这些键的默认值单源回读 `config.yml`（即上表值可作为初值），有 DB 行时以行值为准 |
| **用户级配置** | `WEB_SITE_CONFIG` / `PUSH_MESSAGE_NOTICE` / `PUSH_CHAT_MESSAGE` | 用户可在「账户设置」页覆盖个人值，即时生效 |

> 完整运行期参数清单与语义见各层 `systemconfig` 种子（应用层 `<app>/seeds/systemconfig.json` +
> 平台层 `loadjson/systemconfig.json`，种子初值）与
> [packages/xadmin-common/common/README.md](../../packages/xadmin-common/common/README.md)；用户级覆盖的读取链路见
> [architecture/cache.md](../architecture/cache.md)。

### 9.9 审批流行为开关（系统配置页）

审批域的运行期行为开关：取值优先级同 §9.8 运行期参数——系统配置页 DB 行 > `config.yml` /
同名环境变量（可作初值）> conf 默认值表（默认 `false`）；管理页修改后即时生效（保存即失效缓存）。

| 配置键 | 默认值 | 说明 |
|---|---|---|
| `APPROVAL_RETURN_RESET_COUNT` | `false` | 退回重审是否清零**比例会签**计数。`false`：退回重开后目标节点的历史任务行继续混入新一轮达标线计算（既有行为，重审达标线可能失真）；`true`：退回时把实例既有任务行标记为历史轮次，结算与节点进度只统计本轮任务行（重审 = 重新投票，首轮已投者需再投）。只影响 RATIO 节点（或签/会签语义与轮次无关），种子见 `approval/seeds/systemconfig.json` |
