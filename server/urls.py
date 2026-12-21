"""
URL configuration for server project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.conf import settings
from django.contrib import admin
from django.urls import include, re_path
from django.views.static import serve as static_serve

from common.celery.flower import CeleryFlowerAPIView
from common.core.package.availability import is_package_enabled
from common.core.url_inventory import auto_register_app_url
from common.swagger.views import ApiLogin, ApiLogout, JsonApi, Redoc, SwaggerUI
from common.utils.media import media_serve
from devtools.views.extensions import runtime_extension_asset, runtime_extension_index
from devtools.views.extensions_admin import urlpatterns as extension_admin_urlpatterns
from devtools.views.plugin_runtime import urlpatterns as plugin_runtime_urlpatterns

swagger_apis = [
    re_path("^api-docs/schema/", JsonApi.as_view(), name="schema"),
    re_path("^api-docs/swagger/$", SwaggerUI.as_view(url_name="schema"), name="swagger-ui"),
    re_path("^api-docs/redoc/$", Redoc.as_view(url_name="schema"), name="schema-redoc"),
    # 文档站登录/登出：ApiLogin（POST 校验并建立 session，GET 提示或跳转文档）、
    # ApiLogout（GET 清 session 并回登录页）。缺这两条路由时 ApiLogout 的
    # redirect("/api-docs/login/") 会打到 404，文档站登录闭环不成立
    re_path("^api-docs/login/$", ApiLogin.as_view(), name="api-login"),
    re_path("^api-docs/logout/$", ApiLogout.as_view(), name="api-logout"),
]

urlpatterns = [
    re_path("^api/common/", include("common.urls", namespace="common")),
    re_path("^api/system/", include("system.urls", namespace="system")),
    # 身份与访问域（identity app）：URL 前缀与 app 对齐
    re_path("^api/identity/", include("identity.urls", namespace="identity")),
    # 文件域（file app）：URL 前缀与 app 对齐
    re_path("^api/file/", include("file.urls", namespace="file")),
    # 审计域（audit app）：操作/登录日志、脱敏规则、个人登录日志
    re_path("^api/audit/", include("audit.urls", namespace="audit")),
    # 任务域（task app）：导入导出下载中心、定时任务、任务中心、出站 Webhook
    re_path("^api/task/", include("task.urls", namespace="task")),
    # SCIM 2.0 用户目录同步：独立 Bearer Token 鉴权，不走 JWT/菜单权限链
    re_path("^api/scim/v2/", include("identity.scim.urls", namespace="scim")),
    re_path("^api/settings/", include("settings.urls", namespace="settings")),
    re_path("^api/notifications/", include("notifications.urls", namespace="notifications")),
    # runtime 扩展托管管理端点（DRF ViewSet + 菜单权限点；权限点手工维护在
    # system/seeds/menu.json 的 SystemPlugin 页面下，需置于公开扩展资产路由之前）
    re_path("^api/xadmin/", include(extension_admin_urlpatterns), name="xadmin-extensions-admin"),
    # 前端 runtime 扩展索引（公开只读元数据；资产托管与签名校验随扩展包分发后续批次）
    re_path("^api/xadmin/extensions/index\\.json$", runtime_extension_index, name="xadmin-extensions-index"),
    # 前端 runtime 扩展资产（仅清单声明文件，GET/HEAD，版本化 URL 不可变缓存）
    re_path(
        r"^api/xadmin/extensions/(?P<extension_id>[a-z][a-z0-9_-]*)/"
        r"(?P<version>\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)/(?P<path>.+)$",
        runtime_extension_asset,
        name="xadmin-extensions-asset",
    ),
    # 运行时插件托管管理端点（DRF ViewSet + 菜单权限点；权限点手工维护在
    # devtools/seeds/menu.json，路由不在 PERMISSION_SHOW_PREFIX 的自动生成面内）
    re_path("^api/xadmin/", include(plugin_runtime_urlpatterns), name="xadmin-plugins"),
    re_path("^api/flower/(?P<path>.*)$", CeleryFlowerAPIView.as_view(), name="flower-view"),
    # media路径配置 开发环境可以启动下面配置，正式环境需要让nginx读取资源，无需进行转发
    re_path("^media/(?P<path>.*)$", media_serve, {"document_root": settings.MEDIA_ROOT}),
]

# 可摘官方包（backend.assembly=optional）的域路由：被 PACKAGE_DISABLE 摘除时不挂载
# （守卫写成字面量包 id，scripts/check_package_boundaries.py 据此豁免内核边界规则）
if is_package_enabled("approval"):
    urlpatterns.append(re_path("^api/approval/", include("approval.urls", namespace="approval")))  # 审批流域
if is_package_enabled("ai"):
    urlpatterns.append(re_path("^api/ai/", include("ai.urls", namespace="ai")))  # AI 平台域
if is_package_enabled("dataset"):
    urlpatterns.append(re_path("^api/dataset/", include("dataset.urls", namespace="dataset")))  # 数据分析与动态表单域
if is_package_enabled("message"):
    urlpatterns.append(re_path("^api/chat/", include("message.urls", namespace="chat")))  # 聊天室
if is_package_enabled("mfa"):
    urlpatterns.append(re_path("^api/mfa/", include("mfa.urls", namespace="mfa")))
if is_package_enabled("plugin_market"):
    urlpatterns.append(re_path("^api/xadmin/", include("plugin_market.urls", namespace="plugin_market")))  # 插件市场

# 静态文件兜底仅开发环境启用：django.views.static.serve 官方标注仅供开发（无缓存头、
# 无清单校验，且每个请求都走 Python）。生产由 nginx 直接托管构建产物（xadmin-web），
# 若部署方确需应用层兜底，应在反向代理层显式配置而不是依赖此路由。
if settings.DEBUG:
    urlpatterns.append(re_path("^api/static/(?P<path>.*)$", static_serve, {"document_root": settings.STATIC_ROOT}))

urlpatterns = swagger_apis + urlpatterns
auto_register_app_url(urlpatterns)

# Django admin 默认不挂载：其登录只认 session，绕过验证码/锁定/访问策略/MFA。
# 需要数据排查时显式开启（ENABLE_DJANGO_ADMIN=true）并限制反向代理来源。
if getattr(settings, "ENABLE_DJANGO_ADMIN", False):
    urlpatterns.insert(0, re_path("^admin/", admin.site.urls))
