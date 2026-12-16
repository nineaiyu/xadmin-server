# 开放平台官方包（xadmin-open-platform）抽取技术设计（2026-12）

> 分支：`xadmin-server` / `xadmin-client` 均为 `feature/plugin_architecture_20261216`。
> 承接：[官方app迁出波次与Phase4清理-2026.12.md](官方app迁出波次与Phase4清理-2026.12.md) §2 的 open-platform 评估结论与
> [架构插件化评估与演进路线-2026.12.md](架构插件化评估与演进路线-2026.12.md) §5 目标包蓝图（`xadmin-open-platform` 承载 `open_platform`/`webhook`/`oauth_server`）。
> 本文只写设计，不改业务代码、测试、种子、清单与迁移。

## 1. 结论与不变量

1. **无独立 app**：开放平台能力在 `identity`（`open_platform` 模块：API 应用/OAuth 授权码/换发端点/管理视图/模型与迁移）
   与 `task`（`webhook` 模块），配置/凭据/审计面散在 `identity`/`settings`/`system`/`audit`/内核 `common`。
2. **模型不可迁**：`identity` 的 `ApiApplication`/`ApiApplicationGrant`/`OAuthRefreshToken`/`PersonalAccessToken`
   与 `task` 的 `WebhookSubscription`/`WebhookDelivery` 的 `app_label`/表/外键/迁移链冻结（§6）。
3. **目标形态**：新增工作区成员 `packages/xadmin-open-platform/`，承载无模型 Django app `open_platform`（清单 `id=open_platform`），代码归属迁入，模型经契约消费。
4. **种子迁出前置缺口**：归属前缀强制补尾斜杠，`api/identity/api-applications$` 无法被 `api/identity/api-applications` 命中，不修会致 2 条权限点回落、页面归属漂移（§5.2）。
5. **`oauth_server` 首批不新增模块**（23→24 与裁剪/测试连锁，§5.5）。
6. **阶段**：0=契约+测试（最小安全范围，零运行期变化）；1=建包+app+代码/路由/任务迁移；2=种子与模块声明迁出（含前缀前置修正）；3=清理 shim/文档/可选 `oauth_server`/契约提供方切换。

不变量：`app_label`/`db_table`/迁移链/URL/权限码/Menu 主键/任务名 `system.webhook_tasks.deliver_webhook`/模块 `id`·`level`·`depends`·`menus`·`routes` 零变化；复用既有 `xadmin.json`/模块注册表/种子发现/`sync_menu_permissions`/`xadmin` CLI，不增平行机制。

## 2. 现状盘点（代码实证）

### 2.1 清单与模块

- `identity/xadmin.json`：`contracts.provides` 14 条（`:14-74`，与 `common/contracts.py` 中提供方 `identity.services` 的名字严格对应，`test_package_official.py:147-154`）；模块 `core_open_credential`（`:103-117`，PAT）、`open_platform`（`:140-161`，optional，depends `core_auth/core_log/core_open_credential/core_rbac`，menus `["IntegrationApiApp"]`，routes `["^/api/identity/api-applications","^/api/identity/open/"]`，`owner:"identity"`）；`backend` apps `["identity"]`/appConfigs `["identity.apps.IdentityConfig"]`/assembly `core`/order `10`（`:182-199`）；`seeds ["seeds"]`。
- `task/xadmin.json`：`contracts.provides` `emit_webhook_event`（`:14-20`）；模块 `webhook`（`:55-75`，optional，depends `core_config/core_notify/core_rbac`，menus `["WebhookSubscription","WebhookDelivery"]`，routes `["^/api/task/webhooks/"]`，`owner:"task"`）；`task_center`（`:25-53`）。
- 官方清单现状 17 个 official 包、23 个模块（`packages/xadmin-chat/message/xadmin.json`：目录 `xadmin-chat`、app/清单 id=`message`）。

### 2.2 identity 侧开放平台文件与符号

| 文件:行号 | 符号（职责） | 目标 |
| --- | --- | --- |
| `identity/views/open/open.py:56,100,108` | `ApiApplicationTokenAPIView`、`ApiApplicationFilter`、`ApiApplicationViewSet`（换发 + 应用管理 actions） | 新包 |
| `identity/views/open/open_oauth.py:42-69,72,99,133,171` | `oauth_error`、`_oauth_response`、`write_oauth_audit`、`OpenOAuth{Authorize,Approve,Token,Revoke}APIView`（写 `OperationLog(module="OAuth")`） | 新包 |
| `identity/urls.py:51-57,172,175-183` | view import、`router.register("api-applications", basename="api_application")`、`open/token`、`open/oauth/*` | 注册委托新包，path/name 不变 |
| `identity/serializers/token.py:62,178,248` | `PersonalAccessTokenSerializer`（留）、`ApiApplicationSerializer`、`ApiApplicationGrantSerializer` | 后两者新包 |
| `identity/services/open_platform.py:28-33,36,43,49,72,130` | 常量 + 5 个服务函数（完整符号见 §4.1） | 新包 |
| `identity/services/open_oauth.py:39-44,60,80,88,109,131,176,195,208,218,233,269,284,299,333,368` | 常量 + OAuth 协议引擎 15 个函数（完整符号见 §4.1） | 新包 |
| `identity/services/token_issue.py:26-30,33,44,54,79,94` | 3 个前缀常量 + `new_token_secret`、`application_token_expires_at`、`issue_access_token`、`revoke_application_tokens`、`issue_application_token`（§4.1） | 新包 |
| `identity/services/__init__.py:41-44,67,89-92,237-276` | 模型再导出（PAT/ApiApplication/ApiApplicationGrant/OAuthRefreshToken）、`publish_api_quota_warning`、5 个 api_grant 委托 | 保留并委托 |
| `identity/utils/api_grant.py:63,80,85,110,135,144,167,183,198,213,246,260`；`api_grant_catalog.py:40,52,87,109,172,235`；`api_grant_scope.py:29,42,59` | 四级授权（`application_of_request`、`enforce_application_grant`、`apply_grant_row_scope`、`apply_grant_fields`、`resolve_request_menu_pk`、`grant_options_for_user` 等） | 阶段 0~1 留 identity（导出契约） |
| `identity/utils/pat_scope.py:41,69,96,102,112,121,154` | `scope_entry`、`scope_display_value`、`scope_display_path`、`scope_options_for_user` 等 | 暂留 identity（导出契约） |
| `identity/views/user/authorized_app.py:31,40,120,138,153,175`；`serializers/authorized_app.py:8` | `authorized_rows`、`revoke_application_authorizations`、`AuthorizedApplicationViewSet`、`MyAuthorizedApplicationViewSet`、`AuthorizedApplicationSerializer` | 建议随 OAuth 迁（或后置） |
| `identity/ai_declarations.py:266-276` / `:277-285` | `api_app.list`（`modules=("open_platform",)`）/ `pat.list`（`modules=("core_open_credential",)`） | 前者迁新包，后者留 |
| `identity/models/token.py:18,59,107,145` | `PersonalAccessToken`、`ApiApplication`、`ApiApplicationGrant`、`OAuthRefreshToken` | **留 identity** |

另：`identity/notifications.py:181` `ApiQuotaWarningMessage`（内核 `authentication.py:124-140` 触发）阶段 0~1 留 identity；
`identity/declarations.py` 的 `parent_menu_map["api/identity/authorized-applications"]` 随视图迁新包（全局合并）。

模型/迁移事实（无显式 `Meta.db_table`，默认 `identity_*`/`task_*`）：
`ApiApplication`（`identity/migrations/0001_initial.py:96`）、`ApiApplicationGrant`（`:135`）、
`OAuthRefreshToken`（`:254`）、`PersonalAccessToken`（`:287`）；`WebhookSubscription`
（`task/migrations/0001_initial.py:164`）、`WebhookDelivery`（`:487`）。迁移链 `identity` 0001~0005
与 `task` 0001 冻结。

### 2.3 task 侧 Webhook 文件与符号

| 文件:行号 | 符号 | 目标 |
| --- | --- | --- |
| `task/models/webhook.py:11,32` | `WebhookSubscription`、`WebhookDelivery` | **留 task** |
| `task/serializers/webhook.py:18,71` | `WebhookSubscriptionSerializer`、`WebhookDeliverySerializer` | 新包 |
| `task/views/webhook.py:44,52,58,101` | `SubscriptionFilter`、`DeliveryFilter`、`WebhookSubscriptionViewSet`（CRUD+events/rotate-secret/test）、`WebhookDeliveryViewSet`（只读+retry，`:128` 延迟 import） | 新包 |
| `task/services/webhook/__init__.py:9-46`；`events.py:16,191,212,219,237` | 服务面；`EVENT_CATALOG`（含 `api_quota.warning`）、`get_event_label`、`event_catalog_payload`、`validate_events` | 新包 |
| `task/services/webhook/delivery.py:33-35,38,45,59,80,85,93,100,111,122,154` | 重试常量、URL/签名/加密/投递/发射（`emit_webhook_event` 等，完整符号见 §4.1） | 新包 |
| `task/webhook_tasks.py:102-103,197,245` | `deliver_webhook`（显式 `name="system.webhook_tasks.deliver_webhook"`）、`dispatch_deliver_webhook`、`sweep_expired_webhook_retries`（周期任务 `module="webhook"`） | 新包（任务名不变） |
| `task/urls.py:42-44` | `router.register("webhooks/subscriptions"/"webhooks/deliveries")` | 注册委托新包，path/basename 不变 |
| `task/services/__init__.py:38-39,44-52,70-99` | 契约惰性导出（模型、`emit_webhook_event`、`deliver_webhook`、`EVENT_CATALOG`、签名/加密/URL 工具） | 保留并改指新实现 |
| `task/utils/webhook.py` | 兼容 shim（指向 `task.services.webhook`） | 更新转发或阶段 3 清理 |
| `task/ai_declarations.py:99-123` | `webhook.list`、`webhook.deliveries`（`modules=("task_center","webhook")`） | 迁新包 |
| `task/notifications.py:17` | `WebhookFailedMessage` | 留 task/阶段 3 评估 |

### 2.4 跨域配置、凭据与审计面

- 内核契约：`packages/xadmin-common/common/contracts.py:43,58,60,62-66`（`PersonalAccessToken`、`emit_webhook_event`、`publish_api_quota_warning`、5 个 api_grant 委托，经 `identity.services`/`task.services`）。
- 内核消费：`common/core/auth/authentication.py:21,79,145,353,388,420-426`（配额/应用限流/PAT 认证/`apps.get_model("identity","PersonalAccessToken")`/`api_application`）；`common/core/permission.py:26,322`、`permission_pat.py:55`、`throttle.py:126,303,355`（`OAuthClientThrottle`/PAT 限流）、`oplog_recorder.py:13,214-223`、`filter.py:27,292`、`serializers.py:19,146`、`modelset/metadata.py:22,60`。
- 配置：`server/settings/libs.py:43`；`server/conf/defaults.py:120`+`server/settings/base.py:36`（`WEBHOOK_ALLOW_LOOPBACK`）；`PAT_RATE_LIMIT`/`OUTBOUND_ALLOWED_HOSTS` 见 `settings_defaults_product.py:82,134`、`server/settings/setting.py:409-410`、`common/core/config/conf_security.py:150-171`、`common/settings_contract_entries.py:400`、`common/utils/outbound.py:368-393`。
- `system`：`system/services/credential.py:68-86`（两个 model 凭据的 app_label `task`/`identity`）；`credential_rotate.py:131`；`system/tasks/__init__.py:45-46`（import `task.webhook_tasks` 注册 beat）、`:155`（PAT 清理）；`migrate_api_prefixes.py:51,66,103`。
- `audit`/`demo_seed`/脚本/文档：`audit/notifications_alert.py:89-91`（`emit_webhook_event("security.sensitive_operation")`）；`identity/services/open_platform.py:141` 用 `audit.contracts.OperationLog`；`demo_seed/management/commands/seed_demo_content.py:40,44,370`（在 `ALLOWLIST`）；`scripts/open_platform_demo.py`、`check_captcha_coverage.py:40-42`；文档 `docs/open-platform/{README,events}.md`、`docs/architecture/open-platform-console.md`、`模块化与功能裁剪.md:57,64`、`permission.md:24,70-71`、`oauth-login.md`、`scim.md`、`ADR-022/030/039/045/085`、`docs/schema/openapi.json`。

### 2.5 易混边界（不属于 xadmin-open-platform）

- **第三方登录 OAuth（客户端）**：`identity/utils/oauth.py`、`oauth_flow.py`、`oauth_profile.py`、`oidc.py`、`identity/views/auth/oauth.py:166-340`、`identity/models/oauth.py:13` `UserOAuthBinding`、`settings/views/oauth.py:30`、`identity/contracts.py:82-89,95` → **留 identity**（`core_auth` 登录链路，与开放平台授权服务器角色相反）。
- **SCIM**：`identity/scim/`、模块 `scim`、`settings/views/scim.py` → 留 identity（设置页只是前端聚合入口）。
- **PAT**：`identity/models/token.py:18`、`identity/views/user/token.py:66`、模块 `core_open_credential` → 留 identity。
- **应用级授权 enforcement**：`identity/utils/api_grant*.py`、`pat_scope.py` → 阶段 0~1 留 identity（§4.5）。
- **凭据治理/审计/出站 SSRF**：`system/services/credential*.py`、`audit`、`common/utils/outbound.py` → 留原处。

### 2.6 测试与文档引用面（含 monkeypatch 目标）

25 个测试文件命中相关符号；关键耦合：

- `tests/integration/system/test_api_application.py:164,176,184`：`identity.services.open_platform` 与 `monkeypatch.setattr("identity.services.open_platform.hmac.compare_digest", spy)`。
- `tests/integration/system/test_oauth_authorize.py:172,249,259,270`：`identity.services.open_oauth.consume_authorize_code` patch。
- `tests/unit/identity/test_oauth_invariants.py:32-33`：`identity.services.open_oauth` 五函数 + 两模型。
- 其余开放平台：`test_api_grant.py:14,340`、`test_authorized_app.py:6`、`test_credential_revocation.py:7-8`、`test_pat.py:674-686`（`identity.views.open.open.ApiApplicationViewSet`）、`test_core_permission.py:180-182`、`test_seed_demo_commands.py:30,35,146-163`、`test_migrate_api_prefixes.py:13`、`test_ai_action.py:948-965`、`test_ai_mcp_scope.py:13`、`test_password_change_revocation.py:12`。
- Webhook：`test_webhook_contract.py:11,51-76,153`（`task.services.webhook.delivery.connection`）；`test_webhook_delivery_dispatch.py:15,58,76,123,124,140,280-325`（`task.webhook_tasks._post`/`deliver_webhook`/`dispatch_deliver_webhook`/`sweep_expired_webhook_retries`）；`test_webhook_api.py:20-24,247`（`task.models.webhook.WebhookSubscription.objects`）；`test_api_quota.py:15-16`；`test_credential_api.py:62,148-210`；`test_credential_rotate_service.py:19-46`；`test_approval_flow.py:1208`（`task.services.emit_webhook_event`）。`test_api_application`/`test_oauth_authorize` 的 patch 目标见上。
- 模块/包/种子守卫：`test_module_seed.py:66,78,129,175`；`test_modules.py:293,299-338,474-484`；`test_xadmin_module_cli.py:256`；`test_package_official.py:29,90-154,168-202`（17 包/23 模块/`apps==(id,)`/`_class_name`/core 顺序/`provides`）；`test_seed_manifest_coverage.py:50-56`；`test_module_dependencies.py:46-54`；`test_app_contracts_reexport.py:14-28,59-107`；`test_dependency_manifest.py:49-57`。

## 3. 目标包布局与清单设计

### 3.1 目录布局

```text
packages/xadmin-open-platform/
├── pyproject.toml                 # name=xadmin-open-platform; hatchling packages=["open_platform"]
└── open_platform/                 # 导入名=app label=清单 id；无模型 app
    ├── __init__.py  apps.py       # class OpenPlatformConfig(AppConfig): name="open_platform"
    ├── xadmin.json  contracts.py  declarations.py  ai_declarations.py  urls.py
    ├── views/{open.py,open_oauth.py,authorized_app.py}  serializers/{open.py,authorized_app.py}
    ├── services/{open_platform.py,open_oauth.py,token_issue.py}
    ├── webhook/{events.py,delivery.py}  webhook_tasks.py
    └── seeds/                     # 阶段 2：manifest.json + menu/menumeta/fieldpermission/grants
```

- **只装一个 Django app**：`test_package_official.py:102-103,115` 要求 `backend.apps==(package.id,)`；不拆第二 app，webhook 代码放新包 `webhook/` 子包与 `webhook_tasks.py`。
- **无模型 app 可行**：无 `models.py`/`migrations/`，Django 不生成迁移，`makemigrations --check --dry-run` 零变化；`assembly="core"` 由清单展开。不能完全不建 app：`official_module_specs`（`common/core/modules/registry.py:121-153`）、AI 声明发现（`ai/services/actions/ai_registry.py:65-80`）、权限声明发现（`common/core/declarations.py:69-91`）都按已安装 app 扫描。
- `pyproject.toml` 对齐 `packages/xadmin-chat/pyproject.toml`：`requires-python >=3.14`，`dependencies = ["xadmin-common","django>=6.0,<7","djangorestframework>=3.18,<4","drf-spectacular>=0.30,<1","celery>=5.6,<6"]`，sdist include `open_platform`。

### 3.2 `open_platform/xadmin.json`

阶段 1（代码迁移，种子/模块暂留原 app）：

```json
{
  "schemaVersion": 2, "id": "open_platform", "name": "开放平台", "version": "1.0.0",
  "kind": "official", "description": "开放平台（API 应用 / OAuth 授权码 / 出站 Webhook）",
  "host": ">=5.1,<6", "sdk": { "backend": ">=1,<2", "frontend": "^1" }, "requires": [],
  "contracts": { "provides": [], "requires": [] }, "modules": [],
  "backend": { "apps": ["open_platform"], "appConfigs": ["open_platform.apps.OpenPlatformConfig"],
               "assembly": "core", "order": 45 },
  "frontend": {}, "seeds": [], "data": { "retention": "keep-on-disable", "purge": "explicit" }
}
```

阶段 2：`modules` 放入从 `identity`/`task` 迁来的 `open_platform`、`webhook` 声明（字段照抄，`owner` 改 `open_platform`）；`seeds` 改 `["seeds"]`（`test_package_official.py:142-145`）。`contracts.provides` 保持 `[]` 合规：`test_package_official.py:147-154` 要求 `provides` 精确等于 `common/contracts._CONTRACT_PROVIDERS` 中提供方前缀归属该包的名字，而应用级 `*.contracts` 导出远多于白名单（如 `identity.contracts` ~50 个、清单只列 14 个）。`requires` 留空避免包级依赖环。类名必须 `OpenPlatformConfig`（`_class_name("open_platform")`，`test_package_official.py:32-37,115`）。`order=45` 位于 task(40) 与 system(50) 之间，无模型不影响迁移顺序。

### 3.3 工作区与运行期接入清单（阶段 1 必改）

| 面 | 位置 | 改动 |
| --- | --- | --- |
| 根依赖/测试/类型 | `pyproject.toml:38-47,156,266-274`、`pytest.ini:8` | `dependencies` 与 `[tool.uv.sources]` 加 `xadmin-open-platform` + `uv lock`；`pythonpath` 与 mypy `files` 追加 `packages/xadmin-open-platform(/open_platform)` |
| 镜像路径 | `Dockerfile:18`、`Dockerfile-base:37`、`Dockerfile-dev:63`、`entrypoint.sh:6` | `PYTHONPATH` 追加 `/data/xadmin-server/packages/xadmin-open-platform`（安装器 compose 同步复核，T47） |
| 门禁扫描 | `check_file_length.py:37-48`、`check_function_length.py:37-48`、`check_broad_exceptions.py:35-46`、`check_cache_keys.py:35-45`、`check_task_acks.py:33-43` | `SCAN_DIRS` 追加 `packages/xadmin-open-platform/open_platform`（跨 app/包依赖门禁按 `apps.py` 自动发现） |
| 测试期望 | `test_dependency_manifest.py:49-57`、`test_package_official.py:29,90-140`、`test_seed_manifest_coverage.py:50-56`、`test_app_contracts_reexport.py:14-28,59-75` | 包 17→18、core 15→16（order 45）、`NO_MODULE_APPS` 加 `open_platform`（阶段 1 无模块）、`CONTRACT_APPS`/期望导出；模块数 23 不变；`uv export` 复核 `requirements*.txt` |

## 4. 契约 / SPI 方案

### 4.1 `open_platform.contracts`（新包提供，PEP 562 惰性、对象 `is` 恒等）

- 开放平台：`CLIENT_SECRET_PREFIX`、`CALLBACK_TIMEOUT_SECONDS`、`CALLBACK_PROBE_TOTAL_BUDGET_SECONDS`、
  `ABSENT_APPLICATION_SECRET_HASH`、`build_client_credentials`、`build_callback_secret`、
  `verify_application_credentials`、`send_test_callback`、`application_usage_stats`。
- OAuth 服务端：`AUTH_CODE_TTL_SECONDS`、`REFRESH_TOKEN_TTL_SECONDS`、`CODE_CACHE_KEY`、`PKCE_METHODS`、
  `OAUTH_REFRESH_PREFIX`、`issue_authorize_code`、`consume_authorize_code`、`peek_authorize_code`、
  `verify_pkce`、`resolve_requested_scopes`、`narrow_scopes`、`issue_oauth_access_token`、`application_token_expiry`、
  `issue_oauth_refresh_token`、`validate_authorize_request`、`token_payload`、`exchange_authorization_code`、
  `rotate_refresh_token`、`revoke_granted_token`。
- 凭证签发：`PAT_TOKEN_PREFIX`、`APP_TOKEN_PREFIX`、`OAUTH_ACCESS_PREFIX`、`new_token_secret`、
  `application_token_expires_at`、`issue_access_token`、`revoke_application_tokens`、`issue_application_token`。
- Webhook（1b 迁入后）：`EVENT_CATALOG`、`MAX_ATTEMPTS`、`RETRY_BASE_SECONDS`、`RETRY_MAX_SECONDS`、`build_payload`、
  `decrypt_secret`、`dispatch_deliveries`、`emit_webhook_event`、`encrypt_secret`、`event_catalog_payload`、
  `get_event_label`、`loopback_allowed`、`outbound_allowed_hosts`、`send_test_delivery`、`sign_payload`、
  `validate_events`、`validate_url`（按需加 `SWEEP_BATCH_LIMIT`/`dispatch_deliver_webhook`）。

### 4.2 `identity.contracts` 补充导出

`identity/contracts.py:18-100` 惰性表补：模型 `PersonalAccessToken`、`ApiApplication`、`ApiApplicationGrant`、`OAuthRefreshToken`（`identity.models.token`）；授权/scope 工具 `grant_options_for_user`、`validate_grant_payload`、`action_of_code`、`scope_options_for_user`、`scope_display_value`、`scope_entry`（`identity.utils.api_grant*`/`pat_scope`）。`__all__`/`_LAZY_EXPORTS`/`TYPE_CHECKING` 三处同步；不改 `common/contracts.py`。

### 4.3 `task.contracts` 补充导出

`task/contracts.py:13-72` 已有 `WebhookSubscription`/`WebhookDelivery`/`emit_webhook_event`/`EVENT_CATALOG`/`decrypt_secret`/`encrypt_secret`/`sign_payload`/`outbound_allowed_hosts`/`loopback_allowed`/`validate_url`；补 `MAX_ATTEMPTS`、`RETRY_BASE_SECONDS`、`RETRY_MAX_SECONDS`、`build_payload`、`dispatch_deliveries`、`send_test_delivery`、`event_catalog_payload`、`get_event_label`、`validate_events`、`deliver_webhook`；`task/services/__init__.py` 惰性映射同步（保持 `is` 恒等）。

### 4.4 依赖方向与门禁影响

```text
open_platform ──> identity.contracts（模型/授权工具）
              ──> task.contracts（webhook 模型/签名/加密） ──> audit.contracts / common.*
common.contracts（提供方路径阶段 0~1 不动）──> identity.services / task.services（提供方内部委托新契约）
```

- 禁止：新包顶层 import `identity.models/serializers/views/utils/services` 或 `task.*` 非 contracts 模块；`identity`/`task` 模块级 import `open_platform.services/utils/sdk/views`（两门禁拦截）。`open_platform.urls` 不在禁词表，路由可委托注册。
- 阶段 0~1 不改 `common.contracts._CONTRACT_PROVIDERS`/`CONTRACT_SEAMS`，两份 `xadmin.json` 的 `provides` 与 `test_package_official` 不受影响。
- 若阶段 1 把 `api_grant`/`publish_api_quota_warning` **实现**迁新包并由 `identity.services` 委托，会形成 `identity → open_platform.contracts` 与 `open_platform → identity.contracts` 包级双向边（`requires` 校验与惰性导入脆弱）；故阶段 1 实现留 identity、依赖单向 `open_platform → identity/task.contracts`，阶段 3 再评估契约提供方路径切换。

### 4.5 为什么 `api_grant` / `pat_scope` 首批不迁

它们挂在内核通用链（`common/core/permission.py:322`、`filter.py:292`、`serializers.py:146`、`modelset/metadata.py:60`），依赖 `system.contracts.Menu` 与权限树；`pat_scope` 同时服务 PAT 与 API 应用。阶段 1 新包视图经 `identity.contracts` 新增导出调用即可。

## 5. 种子与模块归属拆分方案

### 5.1 归属机制

发现：`discover.py:42-50` 按 `INSTALLED_APPS` 读 `<app_config.path>/seeds/manifest.json`（`paths.py:35-54`）。归属：最长前缀匹配（`ownership_prefix.py:32-66`）；页面菜单取子权限点众数 ≥80%（`:98-136`）否则平台层；目录菜单平台层；`menumeta` 跟随菜单（`ownership.py:143-151`）；`fieldpermission` 跟随 `menu`（`:153-156`）；字段树按根名 `app.model`（`ownership_claims.py:69-93`）；`grants.json` 为 `{角色→菜单名}` 并集（`grants.py:8-15,91-101`）。写回：`sync_menu_permissions --update-seed` 按 `row_owners` 回写（`sync_menu_permissions.py:348-446`）。

### 5.2 必须前置的前缀匹配缺口

`ownership_prefix.py:23-29` 的 `_normalize_prefix` 去首尾斜杠后**强制补 `/`**，`_normalize_path` 只 `lstrip("/")` 与 `rstrip("$")`；`_owner_by_prefix` 用 `startswith`。声明前缀 `api/identity/api-applications` 归一为 `api/identity/api-applications/`，无法命中 `api/identity/api-applications$`（归一为无斜杠）→ `list/create:IntegrationApiApp` 回落 `identity`（长前缀 `api/identity/`），页面众数 9:2 且 `sync_menu_permissions --update-seed` 写回 `identity/seeds/menu.json` 造成跨层分叉。（`task` 侧 `api/task/webhooks/` 以 `/` 结尾，`.../subscriptions$` 可命中，无此缺口。）

前置修正（阶段 2 独立提交，带测试）：前缀归一为裸前缀 `prefix.strip().strip("/")`，匹配
`normalized == prefix or normalized.startswith(prefix + "/")`；现有目录前缀语义等价，
`test_seed_ownership.py:215-225` 重复前缀判定保持；补“精确端点命中/非边界不误命中”用例。
不接受内核修正时的退化方案：只迁无菜单的 `api/identity/open/`，`IntegrationApiApp` 种子留 identity（仅备选）。

### 5.3 种子行清单与搬迁

| 来源 | 类别 | 行数/主键 | 去向 |
| --- | --- | --- | --- |
| identity | `system.menu` | 12：页面 `IntegrationApiApp`（`580f45ff-...`）+ 11 权限点（`list/retrieve/create/partialUpdate/destroy/regenerateSecret/testCallback/batchDestroy/listGrants/updateGrants/stats:IntegrationApiApp`） | `open_platform/seeds/menu.json` |
| identity | `system.menumeta` | 12（对应 meta，含 `ba104e0e-...`） | `open_platform/seeds/menumeta.json` |
| identity | `system.fieldpermission` | 2（`menu` 指向 `retrieve:IntegrationApiApp` `153ec9eb-...`） | `open_platform/seeds/fieldpermission.json` |
| identity | `grants.json` | admin 的 12 条 `IntegrationApiApp`/`*:IntegrationApiApp` 名称 | `open_platform/seeds/grants.json` |
| identity | `system.modellabelfield` | `identity.apiapplication`/`identity.apiapplicationgrant` 字段树 | **留 identity**（根名 `identity.*`） |
| task | `system.menu` | 14：页面 `WebhookSubscription`（`21205d75-...`）、`WebhookDelivery`（`a7556f4a-...`）+ 12 权限点（订阅 list/create/retrieve/partialUpdate/destroy/batchDestroy/events/test/rotateSecret；投递 list/retrieve/retry） | `open_platform/seeds/menu.json` |
| task | `system.menumeta` | 14（`4e36afbd-...`/`daaf4fa0-...` 等） | `open_platform/seeds/menumeta.json` |
| task | `system.fieldpermission` | 4（指向订阅权限点 `a93ab0c5-...` 等） | `open_platform/seeds/fieldpermission.json` |
| task | `grants.json` | admin 的 14 条 Webhook 菜单/权限名 | `open_platform/seeds/grants.json` |
| task | `system.modellabelfield` | `task.webhooksubscription`/`task.webhookdelivery` | **留 task** |

### 5.4 新包 `seeds/manifest.json` 与对账

```json
{
  "version": 1, "app": "open_platform",
  "depends": ["system", "identity", "task"],
  "url_prefixes": ["api/identity/api-applications", "api/identity/open/", "api/task/webhooks/"],
  "config_keys": [], "dict_codes": [],
  "files": [
    { "name": "menumeta.json", "model": "system.menumeta", "kind": "contract", "order": 10 },
    { "name": "menu.json", "model": "system.menu", "kind": "contract", "order": 20 },
    { "name": "fieldpermission.json", "model": "system.fieldpermission", "kind": "contract", "order": 50 }
  ],
  "grants": "grants.json"
}
```

- 行 JSON 原样搬运（不改 `pk`/`name`/`path`/`method`/`parent`/`meta`）；`identity`/`task` 的 `seeds/manifest.json` 文件声明不动（其它行仍在旧文件），仅删对应行；新包无 `modellabelfield.json`。`depends` 含 `system/identity/task` 保证父菜单（`loadjson/` 目录）、角色与字段引用可解析。
- 对账验收：`load_init_json --check`（0 error）→ `load_init_json` 幂等 → `sync_menu_permissions --dry-run` 缺口 0 → `--update-seed` diff 为空；`test_seed_grants`（`EXPECTED_ROLE_MENUS` 各角色菜单数不变、admin 覆盖所有页面/权限点）、`test_seed_ownership*`、`test_seed_manifest_coverage`、`test_seed_layer_writeback`、`test_module_seed`、`test_modules` 全绿（裁剪按菜单 name/route 正则，不依赖层文件位置）。
- `AuthorizedApplication` 2 条权限点（`api/identity/authorized-applications*`）建议留 `identity/seeds`，避免牵动 `SettingOpenPlatform` 页面归属与 `settings/seeds` 授权。

### 5.5 模块声明归属与 `oauth_server`

- `open_platform`（原 `identity/xadmin.json:140-161`）与 `webhook`（原 `task/xadmin.json:55-75`）声明阶段 2
  移入 `open_platform/xadmin.json`：`id/name/level/depends/menus/permissions/routes/ws/note` 逐字段保持；
  `owner` 仅展示元数据（`ModuleSpec` 见 `common/core/modules/specs.py:42-54`；`test_module_dependencies.py:46-53`
  只断言非空）——建议改 `open_platform` 反映归属，若要求字面不变可保留旧值（无运行期/门禁影响）。
  模块总数仍 23；`order=45` 会使两模块排到 `task_center` 后、system 模块前（`test_package_official.py:158-168`
  按清单排序推导，不需写死顺序；要最小化顺序变化可 order=41 或阶段 3 再搬声明）。
- `oauth_server` 模块**首批不新增**：现 `open_platform` 的 routes 已含 `^/api/identity/open/`（覆盖 `open/oauth/*`）；新增模块需改 23→24 的多处断言与模块文档表，且裁剪语义要抉择（收窄 `open_platform` 正则并让 `oauth_server` 依赖它会使停用前置模块保留依赖方启动 fail-fast；保留宽正则再叠加 `oauth_server: ["^/api/identity/open/oauth/"]` 即方案 A，可单停 OAuth 端点且旧停用语义不变）。建议列为阶段 3 可选增量单独立项。

## 6. 模型与迁移不变量边界、`oauth_server` / `webhook` 拆出

| 模型（文件:行 / 迁移行） | 必须留下的原因 |
| --- | --- |
| `identity.PersonalAccessToken`（`identity/models/token.py:18`，`0001_initial.py:287`） | 内核 `authentication.py:388`、`permission_pat.py:55`、`throttle.py:355` 用 `apps.get_model("identity","PersonalAccessToken")`；`oplog_recorder.py:214-223` `isinstance`；FK→`ApiApplication` |
| `identity.ApiApplication`（`:59`，`0001:96`） | 被 PAT/`OAuthRefreshToken`/`ApiApplicationGrant` 外键引用；`credential.py:76-86` 按 `app_label identity` 轮换 |
| `identity.ApiApplicationGrant`（`:107`，`0001:135`） | 同上外键；四级授权挂内核通用权限/过滤/序列化链 |
| `identity.OAuthRefreshToken`（`:145`，`0001:254`） | FK `ApiApplication`/`UserInfo`/`PersonalAccessToken`；`migrate_api_prefixes.py:103` 扫描 |
| `task.WebhookSubscription`/`WebhookDelivery`（`task/models/webhook.py:11,32`，`task/migrations/0001_initial.py:164,487`） | FK 同 app；`credential.py:68-75` 按 `app_label task` 轮换；`demo_seed` 与多域契约消费 |

迁移模型会牵动 `CreateModel` 归属/迁移搬移与依赖重写、`django_content_type`、自然键（`task.webhooksubscription` 等模型标签在 `modellabelfield.json`/字段权限/数据权限）、存量库升级与 `load_init_json` 冲突；加 `Meta.db_table`/`app_label` 亦属跨 app 迁移状态重构 → **禁止迁移**。新包只经契约取模型类，不建 proxy model/影子表/repository；跨模型事务（OAuth 换发、Webhook 交付）保留服务层 `transaction.atomic` 与行锁；`makemigrations --check --dry-run` 必须 `No changes detected`。

`oauth_server` / `webhook` 边界：

- OAuth **服务端**（`services/open_oauth.py`、`views/open/open_oauth.py`、`OAuthRefreshToken`、`authorized_app` 视图）归开放平台包；第三方登录 OAuth **客户端**（§2.5）留 `identity`。
- `webhook` 代码（视图/序列化器/服务/任务/事件目录/`api_quota.warning`）迁新包，模型留 `task`；任务显式名与周期任务 `module="webhook"` 不变；`system/tasks/__init__.py:45-46` 改 import 新包 `webhook_tasks` 以完成 beat 注册；内核 `common/core/auth/authentication.py:140` 仍经 `common.contracts.emit_webhook_event` 发射（提供方路径阶段 0~1 仍 `task.services`）。

## 7. 分阶段实施步骤、验收与回滚

### 7.1 阶段 0：契约落地与双跑测试（最小安全范围）

- 改动：`identity/contracts.py` 增补 §4.2；`task/contracts.py` 增补 §4.3；`test_app_contracts_reexport.py`
  补期望导出与恒等断言（本阶段不改 `common.contracts`）；无其它源码/配置/清单/种子变化。
- 验收：上述契约、开放平台、OAuth、Webhook 定向 pytest（§2.6 对应文件）全绿；`check_cross_app_imports.py`、`check_package_dependencies.py`、`ruff format --check . && ruff check . && mypy` 通过；`makemigrations --check --dry-run`、`load_init_json --check` 零变化。
- 回滚：还原两契约文件与测试。

### 7.2 阶段 1：新建包与代码归属迁移（先 1a 开放平台，再 1b Webhook）

1. 建 `packages/xadmin-open-platform`（§3.1/3.2 阶段 1 清单）+ 按 §3.3 改齐依赖/锁/测试/类型/镜像/门禁期望；建 `open_platform.contracts` 惰性导出。
2. 1a：移 `identity/services/{open_platform,open_oauth,token_issue}.py`、`ApiApplication*Serializer`、`identity/views/open/*`（建议连同 `views/user/authorized_app.py`、`serializers/authorized_app.py`）到新包；旧 `identity.services.*` 保留薄委托 shim（只 import `open_platform.contracts`）；旧 view 路径不保留跨包 shim，改 `seed_demo_content.py:370` 与测试 import。
3. `identity/urls.py` 删开放平台 view import/注册，改调 `open_platform.urls.register_identity(router)`/`open_urlpatterns()`，保持 path、`basename="api_application"`、`namespace="identity"`；`identity/ai_declarations.py` 的 `api_app.list` 迁新包（`pat.list` 留）；`parent_menu_map` 条目随视图迁（全局合并）。
4. 1b：移 `task/services/webhook/*`、`task/views/webhook.py`、`task/serializers/webhook.py`、`task/webhook_tasks.py` 到新包；`task/urls.py` 改调 `open_platform.urls.register_task(router)`；`task/services/__init__.py` 惰性映射改新实现（`task.utils.webhook` shim 更新转发）；`system/tasks/__init__.py:45-46` 改 import `open_platform.webhook_tasks`；`task/ai_declarations.py:99-123` 迁新包。
5. 测试适配：按 §2.6 更新 patch 目标（`open_platform.services.open_platform.hmac.compare_digest`、`open_platform.services.open_oauth.consume_authorize_code`、`open_platform.webhook_tasks._post`/`deliver_webhook`/`dispatch_deliver_webhook`、`open_platform.services.webhook.delivery.connection`、`identity.views.open.open` 改新路径；模型 patch 因模型留 task 不变）。
- 验收：定向 pytest + 模块/包/种子/契约守卫全绿；`manage.py check`、`makemigrations --check --dry-run`（No changes）、`xadmin package validate`（18 包 0 问题）、`xadmin module list`（23 模块不变）、`load_init_json --check`（0 error）；OpenAPI operationId/tags 若变化先改 `docs/schema/openapi.json` 再同步前端；重建镜像后容器冒烟（API 应用/换发/OAuth 同意页/Webhook 订阅与重试）。
- 回滚：目录移回原 app + 还原配置/测试/锁文件；无迁移/种子/数据变更，重启容器。

### 7.3 阶段 2：种子与模块声明归属迁出

1. 前置提交：按 §5.2 修正 `ownership_prefix.py` 并补单测；先跑 `test_seed_ownership*`、`load_init_json --check`、
   归属报告确认现有归属无意外变化。
2. 新建 `open_platform/seeds/`（§5.4 manifest + §5.3 行）；从 `identity/seeds`、`task/seeds` 的
   `menu.json`/`menumeta.json`/`fieldpermission.json` 删对应行；两处 `grants.json` 删对应角色菜单名并并入新包。
3. 移 `open_platform`/`webhook` 模块声明到 `open_platform/xadmin.json`，`seeds` 改 `["seeds"]`；从旧清单删除；`owner` 按 §5.5。
4. 验收：`load_init_json --check` 0 error → `load_init_json` 幂等 → `sync_menu_permissions --dry-run` 缺口 0 →
   `--update-seed` diff 为空；`test_seed_grants`/`test_seed_ownership*`/`test_seed_manifest_coverage`/
   `test_module_seed`/`test_modules`/`test_seed_layer_writeback` 通过；复灌后 API 应用页/Webhook 页/模块停用 404 冒烟。
5. 回滚：还原种子/清单文件并重新 `load_init_json`（无结构变更）；前缀算法独立提交可单独回退并撤回搬迁。

### 7.4 阶段 3：清理 shim、文档与可选拆分

- 清理/标记 deprecated 旧 `identity.services.{open_platform,open_oauth,token_issue}` 与 `task/services/webhook` 旧结构（先确认二开 import 面切到 contracts）。
- 可选内核契约提供方切到 `open_platform.contracts`（`apply_grant_*`/`publish_api_quota_warning` 等）：同步 `common/contracts.py`、`CONTRACT_SEAMS`、两份清单 `provides` 与契约测试，解除双向依赖。
- 更新 `docs/open-platform/README.md`、`docs/architecture/open-platform-console.md`、`模块化与功能裁剪.md`、`permission.md`（若迁 api_grant）、`docs/schema/openapi.json` 并登记 `docs/README.md`；`oauth_server` 按 §5.5 方案 A 单独立项。

### 7.5 第一阶段最小安全范围与不可安全迁移边界

- **可安全实施（阶段 0）**：仅 `identity.contracts`/`task.contracts` 增补导出 + 测试；不改模型、迁移、种子、URL、模块声明、`common.contracts`、运行期 import 路径与清单；任何发布窗口可合入。
- **必须后置/禁止**：① 模型与迁移（`identity/models/token.py`、`task/models/webhook.py`、全部 `migrations/`）；② 表名/`app_label`/内容类型/字段树自然键；③ URL/反向名/basename/namespace；④ 权限码/Menu 主键/`grants.json` 语义（未完成 §5.2 修正前不得拆种子）；⑤ 模块 `id/depends/routes/menus` 变化与新增 `oauth_server`；⑥ 第三方登录 OAuth、SCIM、PAT 模型与 `core_open_credential`；⑦ `api_grant`/`pat_scope`/`publish_api_quota_warning` 实现迁出；⑧ Webhook 任务名/周期任务路由变更；⑨ 未同步 `uv.lock`/`pytest.ini`/Dockerfile*/`entrypoint.sh`/安装器 compose 就切 `PYTHONPATH`。

## 8. 风险清单与应对

| 风险 | 触发点 | 应对 |
| --- | --- | --- |
| 循环导入 | `common.contracts`→`identity.services`→`open_platform.contracts`→`identity.contracts`→模型；实现双迁回环 | `contracts.py` 顶层零业务 import；服务函数内惰性取模型；阶段 1 `api_grant` 留 identity、依赖单向；空进程导入顺序测试 |
| 测试 patch 路径失效 | `identity.services.open_platform.hmac.compare_digest`、`identity.services.open_oauth.consume_authorize_code`、`task.webhook_tasks._post/deliver_webhook/dispatch_deliver_webhook`、`task.services.webhook.delivery.connection`、`identity.views.open.open.ApiApplicationViewSet`、`task.services.emit_webhook_event`、`task.models.webhook.WebhookSubscription.objects` | 函数名 patch 指向实现模块（shim 属性 patch 不可靠）；模型 patch 不改；按 §2.6 逐项验收 |
| 权限/菜单归属漂移 | §5.2 前缀缺口；`--update-seed` 回写旧层；页面众数落平台层 | 阶段 2 前置裸前缀+精确匹配修正并补单测；`row_owners`/`--dry-run` 缺口 0；`--update-seed` diff 为空 |
| 模块裁剪回归 | 声明搬迁/新增、routes 重叠/依赖变化、预设 core/standard/full | 阶段 2 只搬声明不改字段；模块/裁剪/CLI 用例全绿；`oauth_server` 单独评审 |
| AI 动作声明 | 声明留原 app 或两处重复致 `ImproperlyConfigured`；`doctor` 报警 | 按 key 拆 `open_platform/ai_declarations.py` 并删旧；键名/path/`modules` 不变；跑 `test_ai_action`/`doctor` |
| 跨包门禁 | `views/models/serializers` 顶层 import 或任意层 services/utils 依赖；`test_app_contracts_reexport.py:82-107` | 只经 `*.contracts`；旧 shim 走 contracts；路由用 `open_platform.urls`；禁止 `importlib` 绕过 |
| 运行期/镜像/安装器 | workspace 未 lock/editable、`PYTHONPATH` 漏、`entrypoint.sh` 未加、安装器 compose 未挂、导出漂移 | §3.3 一次改齐并 `test_dependency_manifest` 守护；重建镜像后裸 `docker exec` 验证 `import open_platform`；安装器侧复核 |
| OpenAPI/前端契约 | 视图迁模块致 operationId/tags/schema 名变化 | 保持 path/basename、类名、docstring 首行与 `@extend_schema`；diff `docs/schema/openapi.json`，变化先改 schema 再前端 `sync:contract`+`check:contract` |
| 凭据治理/任务注册 | 误改 `credential.py` app_label；`system/tasks/__init__.py:45-46` import 未更新；任务名/路由变化 | 模型与 app_label 不动；保留显式任务名与 `module="webhook"`；改 import 并容器验证 beat 与分发测试 |
| 文档/门禁数字 | 17→18 包、23 模块断言、裁剪/权限文档、`events.md` | 阶段 1/2 同步测试与文档；登记 `plans/README.md`；按 §9 跑门禁 |
| 范围膨胀 | 把第三方 OAuth/SCIM/PAT 当开放平台迁出 | 以 §2.5 边界为准；阶段 0 评审冻结范围 |

## 9. 实施前核对与门禁

- 实施前复核 `git -C xadmin-server status --short`（不覆盖他人改动）与基线：`xadmin package validate`（17 包）、
  `xadmin module list`（23 模块）、`load_init_json --check`、`makemigrations --check --dry-run`。
- 阶段 0：`check_cross_app_imports.py`、`check_package_dependencies.py`、`ruff`、`mypy`、§7.1 定向 pytest。
- 阶段 1/2 追加：`uv run pytest -n auto`、`check_file_length.py`、`check_function_length.py`、`check_broad_exceptions.py`、`check_cache_keys.py --strict`、`check_task_acks.py`、`check_menu_titles.py`、`check_i18n_catalog.py`、`check_ledger_ids.py`、§7.2/7.3 迁移/种子/模块/包校验与容器冒烟。
- 本次文档门禁：`check_doc_index.py`、`check_doc_paths.py`、`check_doc_size.py`、`check_doc_facts.py`、`check_docs_site_nav.py`。
