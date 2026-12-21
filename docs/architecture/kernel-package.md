# 框架内核独立分发包（xadmin-common）

> **定位**：`common`（框架内核，可复用层）以 uv 工作区成员形态发布为**独立分发包**
> `xadmin-common`；宿主引用后导入名仍是 `common`。本文回答"包在哪、怎么用、宿主必须提供
> 什么、边界在哪"。包内文档见 `packages/xadmin-common/common/README.md`（内核目录地图）。

## 一、发行形态与工作区布局

```
xadmin-server/                      # uv 工作区根 + 服务端本体（package = false）
├── pyproject.toml                  # [tool.uv.workspace] members = ["packages/*"]
│                                   # dependencies 含 xadmin-common（sources: workspace + editable）
├── packages/
│   ├── xadmin-common/
│   │   ├── pyproject.toml          # 分发元数据（hatchling；wheel 收 common 与 xadmin 两个导入包）
│   │   ├── README.md               # 分发视角说明（安装 / 接线 / 边界）
│   │   ├── common/                 # 框架内核源码（导入包名 = common）
│   │   └── xadmin/                 # 开发者命名空间（xadmin.sdk / xadmin.testing + py.typed）
│   ├── xadmin-{demo,devtools,chat,dataset,ai,approval,auth-extras,open-platform,integrations,demo-seed}/
│   │                               # 官方 app 工作区成员（导入名 = app 目录名，独立分发包）
│   └── xadmin-{cli,io}/            # 独立分发包（CLI 入口 / 元包）
└── （仍留守仓库根的内核/宿主 app：system / identity / file / audit / task / settings / notifications）
```

| 动作 | 命令 |
|---|---|
| 本地开发（工作区内消费） | `uv sync --all-groups`（成员以 **editable** 安装，改 `common/` 源码即时生效） |
| 构建分发包 | `uv build --package xadmin-common`（wheel + sdist → `dist/`）；官方 app 包同理 `uv build --package xadmin-<dist>` |
| 导出依赖产物 | `uv export … --no-emit-workspace …`（工作区成员为路径依赖，pip 产物剔除） |
| 宿主安装 | `uv add xadmin-common`（或 `pip install xadmin-common`，可选 `[storage]` extra） |

**依赖与版本**：分发名 `xadmin-common` 的 packaging 版本独立演进——**当前 0.3.0**（首版
0.1.0），单一事实源是 `packages/xadmin-common/common/__init__.py` 的 `__version__`
（成员 `pyproject.toml` 经 `[tool.hatch.version]` 取值，变更记于包内 `CHANGELOG.md`）；
平台版本仍是 `server/const.py` 的 `VERSION`。内核第三方依赖声明在成员 `pyproject.toml`
（范围约束，工作区内实际锁定版本由 `uv.lock` 决定）。版本一致性由
`scripts/release_kernel.py check` 与 `tests/unit/test_kernel_release.py` 守护；三方依赖一致性
（pyproject ↔ 产物 ↔ uv.lock）与工作区骨架由 `tests/unit/test_dependency_manifest.py` 守护。
**发布渠道（私有源接入 / 发版流程 / 宿主升级）见 [ops/kernel-release.md](../ops/kernel-release.md)**；
官方 app 分发包的独立版本、wheel 发布、前端裁剪与升级 / 回滚见
[ops/official-package-release.md](../ops/official-package-release.md) 与
[ADR-111](../adr/ADR-111-official-package-independent-versioning.md)。

## 二、边界与消费面

- 内核**禁止** import 业务 app 与 `server`（工程层）：`scripts/check_cross_app_imports.py`
  扫描 `packages/xadmin-common/common/` 强制；
- 内核消费宿主业务能力的唯一出口是 `common/contracts.py`（声明式契约面 + 注入制：宿主
  `AppConfig.ready()` 注册或 `xadmin.contracts` entry point 装配）；
- 宿主侧接线：`INSTALLED_APPS` 加 `"common"`；按 §三 提供 settings；需要菜单/系统配置等
  业务契约时注册提供方；
- 内核变更影响全部宿主：提交前跑全量 pytest（而非只跑改动面）；行数/缓存键/跨 app 门禁的
  扫描路径已同步到 `packages/xadmin-common/common/`。
- 插件运行时框架（DI 容器 / 扩展点与标准目录 / 沙箱 / 权限 / 生命周期）位于
  `packages/xadmin-common/common/core/plugin/`，分层与流程见 [plugin-framework.md](plugin-framework.md)。

## 三、内核 settings 契约

内核读取的每个 Django settings 键都在 `packages/xadmin-common/common/settings_contract.py`
登记（**单一事实源**），且**内核源码一律经契约访问器读取**——`kernel_setting("KEY")`
（有缺省的键：缺失回落契约缺省值）与 `kernel_required_setting("KEY")`（必给键：缺失报
`ImproperlyConfigured` 并带用途提示）。本表由 `tests/unit/common/test_settings_contract.py`
与该模块锁步（键 / 类型 / 缺省三列逐一对照，双向防漂移）。

- **缺省列 = 必给**：内核没有可靠的兜底语义，宿主必须提供；缺失即 fail-fast（不静默降级）。
  其中 `framework=True` 的键是 Django 内置键（`django.conf.global_settings` 恒有值），
  常规工程装配天然具备。
- **缺省列为具体值**：宿主可省略；省略时内核按该值工作（**零配置可用**），显式配置即覆盖。
- **类型**列是文档/评审口径，不作为运行期校验。
- **读取形态唯一**：内核禁止裸读 `settings.KEY` / `getattr(settings, ...)`（含别名），
  也禁止再 import `django.conf.settings`（唯一例外是契约模块自身的读取实现）；
  新增读取必须登记契约面并走访问器——守护测试拦「裸读 / 未登记读取 / 失效登记 /
  访问器形态与缺省状态错配」四类漂移。
- **缺省值收敛策略**：新增缺省须同时满足「正确可用（缺省下不静默产出错误结果）/
  不静默削弱安全能力 / 与宿主出厂口径一致」三条（见契约模块 docstring；三层权限的
  数据与字段两个总开关没有安全缺省，故保持必给）。

### 宿主最小对接面

必给键中除去 Django 内置键后的部分，是二开 / 新宿主真正必须提供的配置（其余键都有内核
缺省，省略即可运行）：

- `ROOT_URLCONF`：根路由表由宿主装配，内核无从猜测（路由收集与 OpenAPI 生成依赖它）；
- `BASE_DIR`：工程根目录（进程管理命令定位项目与静态资源）；
- `PROJECT_DIR`：工程根目录（启动自检读取版本与配置）；
- `DATA_DIR`：运行期数据目录（IP 归属地库等运行期文件落盘根）；
- `CELERY_LOG_DIR`：任务日志目录（任务日志文件落盘根）；
- `CACHE_KEY_TEMPLATE`：缓存键模板表（内核各缓存组件共享键名，缺省会让键名不可控）；
- `SIMPLE_JWT`：simplejwt 配置（内核据此推导令牌失效缓存的 TTL）；
- `REST_FRAMEWORK`：DRF 配置（内核读取认证类与时间格式等全局项）；
- `PERMISSION_DATA_ENABLED`：数据权限总开关（没有安全缺省：关 = 静默放弃行级裁剪，
  开 = 宿主未接权限体系时会话查询全空，两种默认都不可接受，故 fail-fast 要求显式决策）；
- `PERMISSION_FIELD_ENABLED`：字段权限总开关（同上：字段权限 fail-closed 裁空与静默放开
  都不适合作为缺省）。

Django 内置键中的身份、媒体与本地化配置（密钥、用户模型、媒体根与 URL、邮件发件人、
语言与字符集等）同列必给，但由 Django 或常规工程装配提供，不算内核新增对接面。

| 键 | 类型 | 缺省 | 用途 | 消费（内核模块，相对 `common/`） |
|---|---|---|---|---|
| `SECRET_KEY` | str | 必给 | Django 密钥；内核用于字段级加密派生材料与签名（base/crypto.py::get_signer、fields/char.py） | `base/crypto.py`、`fields/char.py` |
| `FIELD_ENCRYPTION_KEY` | str | '' | 字段级加密主密钥（AESCipherV3 根材料；空 = 回落到 SECRET_KEY 派生并告警） | `base/crypto.py` |
| `FIELD_ENCRYPTION_LEGACY_KEYS` | list[str] | () | 字段级加密历史密钥（轮换期解密旧密文） | `base/crypto.py` |
| `SECURITY_AES_V1_DECRYPT_ENABLED` | bool | True | 是否允许解密 AES v1（Salted__）旧格式请求体；关闭即 fail-closed | `base/crypto.py` |
| `AUTH_USER_MODEL` | str | 必给 | 用户模型标签（内核模型基类/权限组件解析用户模型用） | `core/models.py` |
| `ALLOWED_HOSTS` | list[str] | None | 允许主机（CSP 上报的站内域名判定；Django 安全基建） | `api/csp.py`、`swagger/views.py` |
| `SECURITY_LOGIN_LIMIT_TIME` | int | 30 | 登录锁定提示中的锁定时长（分钟，文案展示用） | `swagger/views.py` |
| `SECURITY_LOGIN_ACCESS_ENABLED` | bool | True | 全局登录开关（文档站登录与主登录共用；关闭后所有登录入口拒绝签发） | `swagger/views.py` |
| `VERIFY_CODE_TTL` | int | 300 | 验证码有效期（秒） | `utils/verify_code.py` |
| `VERIFY_CODE_LIMIT` | int | 60 | 验证码单目标发送次数上限（限流窗口内） | `utils/verify_code.py` |
| `VERIFY_CODE_LENGTH` | int | 6 | 验证码位数 | `utils/verify_code.py` |
| `VERIFY_CODE_UPPER_CASE` | bool | False | 验证码字符集是否含大写字母 | `utils/verify_code.py` |
| `VERIFY_CODE_LOWER_CASE` | bool | False | 验证码字符集是否含小写字母 | `utils/verify_code.py` |
| `VERIFY_CODE_DIGIT_CASE` | bool | True | 验证码字符集是否含数字 | `utils/verify_code.py` |
| `PERMISSION_WHITE_URL` | dict[str, list[str]] | {} | 免鉴权 URL 白名单（path 正则 → 方法清单；缺省空表 = 无免鉴权端点，fail-closed） | `core/permission.py`、`core/url_inventory.py` |
| `PERMISSION_SHOW_PREFIX` | list[str] | [] | 需要展示按钮级权限码的 URL 前缀正则（路由收集时附带 auths；缺省空表 = 不附带） | `core/url_inventory.py` |
| `PERMISSION_DATA_ENABLED` | bool | 必给 | 数据权限总开关（关闭即所有查询不做行级裁剪） | `core/filter.py` |
| `PERMISSION_DATA_AUTH_APPS` | list[str] | [] | 纳入数据权限编译的 app 白名单（其余 app 不注册模型维度；缺省空表 = 不注册） | `core/url_inventory.py` |
| `PERMISSION_FIELD_ENABLED` | bool | 必给 | 字段权限总开关（序列化时按角色×菜单裁剪字段） | `core/controlled_lookup.py`、`core/fields_related.py`、`core/permission.py`、`core/serializers.py` |
| `BASE_DIR` | str | 必给 | 工程根目录（进程管理命令定位项目/静态资源用） | `management/commands/services/hands.py` |
| `PROJECT_DIR` | str | 必给 | 工程根目录（启动自检读取版本/配置） | `startup.py`, `core/package/registry.py`, `core/package/removed.py`, `core/package/trust.py`, `core/modules/registry.py` |
| `VERSION` | str | '' | 平台版本号（包清单 host 兼容性校验；空 = 跳过版本区间比对并告警） | `core/package/manifest.py` |
| `DATA_DIR` | str | 必给 | 运行期数据目录（IP 归属地库等运行期文件） | `management/commands/services/hands.py`、`utils/ip/geoip/utils.py`、`utils/ip/ipip/utils.py` |
| `MEDIA_ROOT` | str | 必给 | 上传文件根目录（本地存储后端与文件链路） | `storage/backend.py`、`storage/utils.py` |
| `MEDIA_URL` | str | 必给 | 媒体 URL 前缀（存储后端拼接访问地址） | `storage/backend.py`、`utils/media_signing.py` |
| `MEDIA_X_ACCEL_PREFIX` | str | '' | nginx X-Accel-Redirect 内网前缀（空 = 由 Django 直接回文件流） | `utils/media.py` |
| `MEDIA_SIGNED_URL_REQUIRED` | bool | True | 敏感媒体命名空间（导出 / 附件 / 对象存储缓存）是否要求短时效签名 URL（默认开启，关闭回落登录态） | `utils/media_signing.py` |
| `MEDIA_SIGNED_URL_TTL` | int | 3600 | 敏感媒体签名 URL 有效期（秒） | `utils/media_signing.py` |
| `MEDIA_SIGNED_URL_BIND_USER` | bool | True | 敏感媒体签名 URL 是否绑定用户（签名含签发对象标识，他人持链接不可用；关闭回落仅路径+过期的旧签名口径） | `utils/media_signing.py` |
| `MEDIA_MODEL_IMAGE_VISIBILITY` | str | 'public' | 模型图片（ProcessedImageField 产物，原图与缩略图同形态路径）可见性：public=对全部登录用户公开（默认，契约见 `utils/media.py`）；restricted=按记录数据权限收敛（无行/不可见一律按不存在拒绝） | `utils/media.py` |
| `CSRF_TRUSTED_ORIGINS` | list[str] | 必给 | Cookie 认证写请求的可信源（同 Django CSRF 口径，带 scheme；Cookie JWT 兜底校验消费） | `core/auth/authentication.py` |
| `CSRF_REQUIRE_ORIGIN` | bool | False | Cookie 认证写请求在 Origin/Referer 双缺失时是否拒绝（默认放行保持 CLI/脚本兼容） | `core/auth/authentication.py` |
| `FILE_UPLOAD_SIZE` | int | 10485760 | 单文件上传大小上限（字节） | `core/modelset/upload.py` |
| `EXPORT_MAX_LIMIT` | int | 20000 | 同步导出最大行数（超过引导异步导出） | `drf/renders/base.py` |
| `CACHE_KEY_TEMPLATE` | dict[str, str] | 必给 | 缓存键模板表（token 黑名单 / 待办状态等跨组件共享键名） | `cache/channel.py`、`cache/storage.py`、`core/ws/presence.py` |
| `SIMPLE_JWT` | dict[str, Any] | 必给 | simplejwt 配置（内核按 ACCESS/REFRESH 生命周期管理黑名单缓存 TTL） | `cache/storage.py` |
| `REST_FRAMEWORK` | dict[str, Any] | 必给 | DRF 配置（内核读取认证/渲染等全局项） | `drf/renders/base.py`、`utils/request.py` |
| `CELERY_BROKER_URL` | str | '' | celery broker 地址（指标端点脱敏展示用） | `metrics.py` |
| `CELERY_TASK_ALWAYS_EAGER` | bool | False | 任务是否同步执行（异步导出/导入在 eager 环境直接落结果） | `core/modelset/import_export/export_actions.py`、`core/modelset/import_export/import_actions.py` |
| `CELERY_LOG_DIR` | str | 必给 | 任务日志目录（任务日志文件落盘根） | `celery/utils.py` |
| `CELERY_HEAVY_POOL` | str | 'prefork' | 重任务队列执行池类型（进程管理命令拉起 worker 用；CPU 密集任务默认多进程绕开 GIL，可改 'threads'） | `management/commands/services/services/celery_heavy.py` |
| `CELERY_HEAVY_CONCURRENCY` | int | 4 | 重任务队列并发度（进程管理命令拉起 worker 用） | `management/commands/services/services/celery_heavy.py` |
| `CELERY_FLOWER_HOST` | str | '127.0.0.1' | Flower 监听地址（进程管理命令拉起 Flower 用） | `celery/flower.py` |
| `CELERY_FLOWER_PORT` | int | 5566 | Flower 监听端口 | `celery/flower.py` |
| `CELERY_FLOWER_AUTH` | str | '' | Flower Basic Auth（user:pass，空 = 不启用） | `celery/flower.py` |
| `EMAIL_HOST_USER` | str | 必给 | 发件账号（系统邮件通知发件人兜底） | `tasks.py` |
| `EMAIL_FROM` | str | '' | 发件显示名（系统邮件通知；空 = 回落 EMAIL_HOST_USER） | `tasks.py` |
| `EMAIL_SUBJECT_PREFIX` | str | 必给 | 系统邮件主题前缀 | `tasks.py` |
| `SECURITY_MONITOR_CPU_PERCENT_MAX` | float | 80 | CPU 使用率告警阈值（%） | `notifications.py` |
| `SECURITY_MONITOR_MEMORY_USED_MAX` | float | 85 | 内存使用率告警阈值（%） | `notifications.py` |
| `SECURITY_MONITOR_DISK_USED_MAX` | float | 80 | 磁盘使用率告警阈值（%） | `notifications.py` |
| `SECURITY_MONITOR_CPU_LOAD_MAX` | float | 5 | CPU 负载告警阈值（load1） | `notifications.py` |
| `METRICS_ENABLED` | bool | True | Prometheus 指标端点开关（默认开启，端点仍需 token；关闭即 404 / no-op） | `api/metrics.py` |
| `METRICS_TOKEN` | str | '' | 指标端点令牌（空 = 端点拒访） | `api/metrics.py` |
| `HEALTH_CHECK_SKIP_CELERY` | bool | False | 健康检查是否跳过 celery 探针（测试/离线环境用） | `utils/health.py` |
| `MODULE_PRESET` | str | 'full' | 模块发行预设（core / standard / full；与 core/modules/registry.py 的 DEFAULT_PRESET 同值） | `core/modules/registry.py` |
| `MODULE_ENABLE` | list[str] \| tuple[str, ...] | () | 显式启用模块清单（预设之外的加白） | `core/modules/registry.py` |
| `MODULE_DISABLE` | list[str] \| tuple[str, ...] | () | 显式停用模块清单（预设之内的裁剪） | `core/modules/registry.py` |
| `PACKAGE_PROFILE` | str | '' | 包级 profile 快捷档（full / standard / minimal；空 = 不启用、等价 full；展开后与 PACKAGE_DISABLE 取并集） | `core/package/availability.py` |
| `PACKAGE_DISABLE` | list[str] \| tuple[str, ...] | () | 包级摘除清单：摘除 backend.assembly=optional 的官方包（不进 INSTALLED_APPS，其模块全部按停用处理并级联依赖方）；缺省空 = 全部装配；显式名单与 PACKAGE_PROFILE 展开结果取并集（读取口唯一：core/package/availability.py） | `core/package/availability.py` |
| `ROOT_URLCONF` | str | 必给 | 根 URLConf（路由收集/OpenAPI 生成用） | `core/url_inventory.py` |
| `ROUTE_IGNORE_URL` | list[str] | [] | 路由收集忽略表（正则，不纳入权限点/路由树；缺省空表 = 不忽略） | `core/url_inventory.py` |
| `XADMIN_APPS` | list[str] | [] | 二开 app 注册表（路由/WS/周期任务自动发现；缺省空表 = 不自动发现） | `core/url_inventory.py` |
| `XADMIN_DISABLED_EXTENSION_POINTS` | str \| list[str] | () | 扩展点应急旁路禁用清单（逗号/空白分隔字符串或列表；缺省空 = 不禁用） | `core/plugin/hub.py` |
| `XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS` | str \| list[str] | () | 宿主显式开启的敏感扩展点清单（逗号/空白分隔字符串或列表；缺省空 = 全部拒绝） | `core/plugin/point_security.py` |
| `DB_PREFIX` | str | '' | 物理表前缀（多环境共库时的表空间隔离；空 = 不加前缀） | `core/db/prefix.py` |
| `DEBUG` | bool | False | 调试模式（媒体文件直出、开发态分支） | `base/decorators.py`、`management/commands/services/services/flower.py`、`utils/media.py` |
| `DEBUG_DEV` | bool | False | 开发态增强开关（额外诊断输出/演示能力） | `base/decorators.py`、`core/exception.py`、`signal_handlers.py` |
| `API_LOG_ENABLE` | bool | None | 操作日志开关（中间件写 OperationLog） | `core/middleware.py` |
| `API_LOG_METHODS` | set[str] \| list[str] | None | 纳入操作日志的 HTTP 方法 | `core/middleware.py` |
| `API_LOG_IGNORE` | dict[str, list[str]] | None | 操作日志忽略表（model label / path → 方法清单） | `core/middleware.py` |
| `API_MODEL_MAP` | dict[str, str] | {} | 操作日志模块名映射（path → 展示名，缺省空表 = 回落模型 label） | `core/middleware.py` |
| `ATOMIC_REQUESTS_SKIP_READ_ACTIONS` | bool | True | 纯读请求（GET/HEAD）免 ATOMIC_REQUESTS 事务 | `core/atomic_read.py` |
| `RECYCLE_BIN_RETENTION_DAYS` | int | 30 | 回收站保留天数（清理任务与回收站列表倒计时） | `core/modelset/recycle.py`、`tasks.py` |
| `TRUSTED_PROXY_IPS` | list[str] | [] | 可信反向代理地址（单个 IP 或 CIDR；空 = 不信任转发头） | `utils/request.py` |
| `AUDIT_DIFF_MODELS` | list[str] | [] | 字段级审计 diff 白名单（模型 _meta.label；空 = 关闭 diff 记录） | `core/config/conf_security.py` |
| `WEBHOOK_ALLOW_LOOPBACK` | bool | False | 出站请求是否放行环回地址（127.0.0.1 / ::1 / localhost；False = 环回与私网一并拒绝） | `utils/outbound.py` |
| `LANGUAGE_CODE` | str | 必给 | 语言码（IP 归属地本地化、时间格式） | `utils/ip/geoip/utils.py`、`utils/ip/utils.py` |
| `DEFAULT_CHARSET` | str | 必给 | 默认字符集（axios 表单解析回退编码） | `drf/parsers/axios_form_data.py` |

**读取约定**：内核代码里没有裸读点，`grep` 契约键名即可定位全部消费方（守护测试按
``kernel_setting`` / ``kernel_required_setting`` 调用点推导，与契约表的「消费」列锁步）。

**边界**：宿主把某个键配成 `None` 或空值属于显式配置（内核原样返回，不回落缺省）；
缺省值只在键**完全不存在**时生效。

## 四、宿主对接与升级注记

- **Django 内置键**（契约表 `framework=True` 的 10 项：`SECRET_KEY` / `AUTH_USER_MODEL` /
  `ALLOWED_HOSTS` / `MEDIA_ROOT` / `MEDIA_URL` / `EMAIL_HOST_USER` / `EMAIL_SUBJECT_PREFIX` /
  `DEBUG` / `LANGUAGE_CODE` / `DEFAULT_CHARSET`）由 Django 或宿主 settings 装配提供
  （`django.conf.global_settings` 恒有值），标记由守护测试与 `global_settings` 双向自证；
  契约表把它们与「内核自定义键」一并列出，便于二开项目对照自查。
  注意 `BASE_DIR` / `ROOT_URLCONF` / `API_MODEL_MAP` 等是**约定俗成但非 Django 内置**的键，
  属内核必给/缺省面，不享受 `global_settings` 兜底。
- **旧部署升级**（源码目录由 `common/` 迁至 `packages/xadmin-common/common/`）：
  - 容器：`entrypoint.sh` 已注入 `PYTHONPATH=/data/xadmin-server/packages/xadmin-common`，
    镜像 ENV 同口径（`Dockerfile-base` / `Dockerfile-dev` / `Dockerfile`）——**bind mount
    部署重启容器即生效；镜像部署需重建镜像**；
  - 本地：`uv sync --all-groups` 后由 editable 安装提供 `common` 包（不再依赖仓库根同名目录）；
  - 文档/门禁/测试对内核路径的引用已同步（`ruff.toml` / `.coveragerc` / `scripts/check_*`）；
  - 完整的升级步骤见 [ops/deployment.md](../ops/deployment.md) §6.1「2026-10-08（框架内核独立分发包）升级注意」。

## 五、包配置 Schema（settings.schema.json）

包可在 `xadmin.json` 的 `backend.settingsSchema` 声明安全相对路径（如
`"settings.schema.json"`），由包根下的 `settings.schema.json` 描述该包使用的配置键。
**Schema 只做声明与校验，不另建配置存储**：条目通过 `key` 直接映射既有 `SystemConfig` /
`SysConfig` 缓存、加密与掩码链路；存量配置键保持原名、不迁移。

解析与校验实现位于 `packages/xadmin-common/common/core/package/settings_schema.py`，
公开 API 经 `common.core.package` 导出。Schema 形状（`version` 固定为 `1`）：

```json
{
  "version": 1,
  "entries": [
    {
      "key": "FILE_UPLOAD_SIZE",
      "type": "integer",
      "title": "文件上传大小限制",
      "description": "单文件上传大小上限（字节）",
      "default": 10485760,
      "enum": [10485760, 20971520],
      "secret": false,
      "requiresRestart": false,
      "env": "FILE_UPLOAD_SIZE",
      "module": "core_file"
    }
  ]
}
```

字段约束：

- 顶层只允许 `version` / `entries`，`entries` 为非空数组；条目只允许 `key` / `type` /
  `title` / `description` / `default` / `enum` / `secret` / `requiresRestart` / `env` /
  `module` / `configKey`，未知字段、重复 `key`、重复存储键映射一律拒绝（`XADM-PKG-102`）。
- `key` 支持存量键（`^[A-Z][A-Z0-9_]*$`）或新增键的点分形式
  `<package>.<module>.<key>`；`type` 取 `string` / `integer` / `number` / `boolean` /
  `array` / `object`。
- `configKey`（可选）仅用于点分新键：声明其对应的存量扁平存储键（必须匹配存量键形态且已在
  `seeds/manifest.json` 的 `config_keys` 或内核 settings 契约登记）；存量条目本身即存储键，
  不得用 `configKey` 指向其他键。运行期读写始终落在存储键（`entry.storage_key`），Schema
  检索同时接受 `key` 与 `configKey`（别名兼容）。
- `default` 必须匹配 `type`（布尔不算整数，`number` 拒绝 `NaN` / `Infinity`）；
  `enum` 必须是非空且无重复的同类值数组，存在 `default` 时须落在 `enum` 内。
- `secret` 表示敏感配置（运行期掩码）；`requiresRestart` 表示变更是否需重启进程；
  `env` 为同名环境变量名（`^[A-Z][A-Z0-9_]*$`，配置键未在库中保存时回退读取该环境变量并按
  Schema 类型收敛，已保存值优先）；
  `module` 必须是清单 `modules` 中已声明的模块 id（未声明模块的包留空）。

清单校验接入 `validate_package_manifest` / `validate_package_registry`（启动期官方包加载、
`xadmin package validate`、`xadmin package list` 同源）：声明了 `backend.settingsSchema` 时校验
路径安全（`XADM-PKG-105`）、文件存在且为合法 JSON（`XADM-PKG-101`）、Schema 结构合法
（`XADM-PKG-102`）、存储键必须出现在包 `seeds/manifest.json` 的 `config_keys` 或内核
settings 契约中、条目 `module` 必须在清单模块内（后两者 `XADM-PKG-102`）。
`xadmin package show <id> --json` 与 `xadmin package settings <id> --json` 均透出只读
`settings_schema` 摘要（含 `path` / `version` / `count` / `entries`；无声明为 `null`）。

运行期读写（复用既有缓存与凭据链路）：

```python
from common.core.package import get_package_setting, load_package_settings_schema
from system.contracts import read_package_setting, save_package_setting

schema = load_package_settings_schema(manifest)
limit = get_package_setting(schema, "FILE_UPLOAD_SIZE", strict=False)  # 类型/枚举收敛，坏值回落默认
masked = get_package_setting(schema, "FILE_S3_SECRET_KEY", mask_secret=True)  # 敏感键出口掩码
save_package_setting(schema, "FILE_STORAGE_BACKEND", "s3")  # 按 Schema 校验后写 SystemConfig
```

- `get_package_setting` 默认经 `SysConfig` 缓存链读取（优先用 `get_data` 区分「库中未保存」与已保存值，
  享受既有缓存与 DB 行覆盖、敏感字段解密链路），入参可写 Schema `key` 或存量 `configKey` 别名；
  键未在库中保存且条目声明了 `env` 时回退读取同名环境变量（按 Schema 类型收敛），已保存值优先；
  值不符合类型/枚举时默认告警并回落 Schema 默认值，`strict=True` 抛 `SettingValueError`；
  `mask_secret=True` 时 `secret` 条目返回掩码（命中 `SENSITIVE_SETTING_KEYS` 的存储键走既有
  `mask_sensitive_config_value`，其余用同一 `MASK` 占位）。
- `validate_setting_value(entry, value)` / `mask_setting_value(entry, value)` 供调用方单独
  做值校验与掩码；`package_settings_schema_summary(manifest)` 返回只读元数据摘要；
  `list_package_settings_schemas()` 列出全部声明 Schema 的包摘要（供后台按 Schema 渲染/CLI）；
  `find_package_settings_schema(package_id)` 按包 id 加载完整 Schema（未知 / 未声明返回 `None`）；
  `diagnose_setting_key_mappings()` 只读诊断点分新键与存量键的映射冲突 / 未建别名存量键。
- `system.contracts.save_package_setting` / `read_package_setting` 是配置写入与读取服务入口：
  写前按 Schema 类型与枚举收敛，再走 `save_system_config_value`（`SystemConfigSerializer`
  校验 / 敏感键加密 / `SysConfig` 缓存失效同源），不新建第二套存储；未声明 Schema 的键拒绝。
- 后台消费：系统配置页「插件配置」抽屉经 `GET /api/system/config/system/package-schemas`（`shared_list_action`，
  返回包摘要 + 条目元数据 + 当前值，secret 出口掩码；发现与 Schema 解析元数据进程内短 TTL + 根目录
  mtime 指纹缓存，当前值每次实时读取）与 `POST /api/system/config/system/package-settings`
  （`parent_fallback_action`，请求 `{package_id, key, value}`，按 Schema 校验保存并返回掩码值及
  `restart_required` 标记；未知包 / 键或校验失败 `code=1001`）渲染与保存；保存后若 `restart_required`
  为真前端提示「需重启生效」；未新增独立菜单，写接口按 `parent_fallback_action` 口径（显式授权或父级 create 权限）。

**Schema 表达力与别名**：条目支持 `items`（`array` 元素类型）、`properties`（`object` 属性类型映射）与
`minimum`/`maximum`（integer/number）、`minLength`/`maxLength`/`pattern`（string），解析期校验声明与默认值、
运行期保存/读取同口径校验；存量扁平键用 `dottedKey` 声明规范点分名（任一名读写同一存储键，写一处）。

**官方包全量覆盖**：9 个声明了 `config_keys` 的官方包均已提供 `settings.schema.json`（**合计 68 键**），并在
`xadmin.json` 的 `backend.settingsSchema` 声明——`file`（22 键，`core_file`）、`identity`
（11 键，`core_auth` / `core_open_credential` / `scim`）、`approval`（10 键，`approval` /
`approval_flow`）、`system`（5 键，`core_config` / `search`）、`ops_monitor`（4 键，`ops`）、
`task`（7 键，`task_center`）、`audit`（4 键，`core_log`）、`message`（3 键，`chat`）、
`settings`（2 键，包未声明模块故 `module` 留空）。默认值与 `Config.defaults`（`WEB_SITE_CONFIG` 取
`settings/seeds/systemconfig.json` 种子默认对象）一致，`secret` 与 `SENSITIVE_SETTING_KEYS`
严格一致，所有键均经 `SysConfig` 缓存 / 存储委托指纹动态生效故 `requiresRestart: false`，
`env` 为同名环境变量兜底（`WEB_SITE_CONFIG` 无 `SysConfig` property，不设 `env`）。
其余 13 个官方包（`ai` / `captcha` / `datamask` / `dataset` / `demo` / `demo_seed` / `devtools` /
`integrations` / `ldap` / `mfa` / `notifications` / `open_platform` / `plugin_market`）在
`seeds/manifest.json` 未声明 `config_keys`，不提供 Schema；其配置仍走既有 `Setting` / `SysConfig`
机制（豁免清单见守护测试 `tests/unit/common/test_package_settings_schema_official.py`）。

**键命名与存量兼容**：存量配置键（如 `FILE_UPLOAD_SIZE`）不重命名、不迁移数据库行，Schema
直接以原键映射；新增配置键按 `<package>.<module>.<key>` 点分命名，落地到既有存储键时用
`configKey` 声明别名（无 `configKey` 的点分键视为新存储键）。`xadmin package settings
[<id>] [--json]` 只读输出各包 Schema 条目与键映射诊断：`mappings`（点分键 → `configKey`，官方 68 键已全量声明 `dottedKey`）、
`new_keys`、`legacy_without_alias`（尚未建立点分别名的存量键，现为空）、`conflicts`
（同一存储键被重复映射 / 别名未登记 / Schema 加载失败）。诊断不修改任何配置或数据库行。
守护测试见 `tests/unit/common/test_package_settings_schema.py` 与
`tests/unit/common/test_package_settings_schema_official.py`。

## 六、前端贡献声明与前端模块清单单源

官方包 `xadmin.json` 同时是前端贡献的唯一事实源，前端 `xadmin-client/src/modules/manifest.json`
退化为由后端清单派生的构建期产物（不再手工双份维护）：

- **包级 `frontend`**：`package` 可选（npm 包名声明，当前无消费方，官方包均省略）、
  `mode`（`bundled`）、`i18n`（兼容单命名空间第三方包，官方多模块包留空）、`contributions`
  与 `extensions`。已迁移源码插件的官方包（`ai` / `approval` / `message` / `dataset` /
  `open_platform` / `plugin_market` / `ldap` / `ops_monitor` / `datamask`）声明 `extensions=<ext>`，
  前端主副本位于 `xadmin-client/src/extensions/<ext>/`，菜单种子 `component` 使用
  `extensions/<ext>/<inner>` 且由深检/对账强制与声明一致；其余官方包 `extensions` 为空。
  剩余宿主模块归属仅 `demo` / `devtools` / `task_center`（`i18n` 命名空间 7 个）。`ldap` /
  `ops_monitor` / `datamask` 的模型、迁移与种子也已全部归源码插件包；核心只保留
  `identity` 绑定判定 helper、`audit` 脱敏纯函数与契约消费面（ADR-113）。
- **模块级 `modules[].labelKey` / `impactTables`**（可选）：模块名词条键缺省 `modules.<id>.label`；影响面表名特征缺省回退内置清单。
- **模块级 `modules[].frontend`**（可选，缺省为空）：`views` / `api` 为相对宿主 `src/views` /
  `src/api` 的归属 glob 数组，`i18n` 为该模块独占的顶层词条命名空间数组（对应
  `src/modules/<id>/locales/*.yaml`）。字段解析/校验在 `common/core/package/frontend.py`：
  非法 glob 报 `XADM-PKG-105`，非法或重复命名空间报 `XADM-PKG-103`；序列化仅在非空时输出
  `frontend` 键，未声明时保持旧清单往返兼容。已迁移源码插件的官方模块不再声明 `frontend`，
  仅剩宿主内建/标准模块保留该声明供前端构建期裁剪。
- **派生方式**：`xadmin-client` 执行 `pnpm sync:module-manifest`（内部调用
  `scripts/check-module-manifest.mjs --write`）读取服务端官方清单，生成
  `src/modules/manifest.json`（`modules` 按 id 排序，`ownership.views/api/i18n` 取各模块
  `frontend` 声明）。`pnpm check:module-manifest` 跨仓核对模块 `id`/`level`/`depends`、
  `ownership` 归属、包级 `frontend` 字段与包名唯一性；单仓检出缺少 `xadmin-server` 时打印
  `[skip]`。
- **CLI 透出**：`xadmin package show <id> --json` 的模块 DTO 含只读 `frontend` / `labelKey` 字段，人类输出
  增加前端包名与加载模式行；`xadmin package validate --json` 校验全部官方包（0 问题）。
- 守护测试：后端 `tests/unit/common/test_package_manifest.py` / `test_package_official.py`
  （含与前端清单的跨仓一致性断言，缺兄弟仓跳过），前端 `build/moduleManifestGate.spec.ts`。
- 说明：前端模块清单单源覆盖模块声明与剩余宿主页面/API/词条归属；已迁移源码插件的官方功能
  由包级 `frontend.extensions` 描述并对账到 `src/extensions/<ext>/`，宿主共享菜单、路由与
  权限点仍以后端菜单种子为真源，二者边界不变。后端深检 `XADM-PKG-504` 会校验声明了
  `frontend.extensions` 的包，其页面菜单 `component` 必须落在 `extensions/<ext>/` 下且命中
  对应扩展文件（迁移说明见 [minimal-source-and-source-plugins.md](../guide/minimal-source-and-source-plugins.md)）。
