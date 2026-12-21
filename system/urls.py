#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : server
# filename : urls
# author : ly_13
# date : 6/6/2023
from django.urls import URLPattern, path, re_path
from rest_framework.routers import SimpleRouter

from common.core.package.availability import is_package_enabled
from common.core.routers import NoDetailRouter
from system.views.admin.codegen import SystemCodeGenViewSet
from system.views.admin.codegen_plan import CodegenPlanViewSet
from system.views.admin.config import SystemConfigViewSet, UserPersonalConfigViewSet
from system.views.admin.credential import CredentialViewSet
from system.views.admin.dict import DataDictViewSet
from system.views.admin.menu import MenuViewSet
from system.views.admin.modelfield import ModelLabelFieldViewSet
from system.views.admin.permission import DataPermissionViewSet
from system.views.admin.saved_view import SavedListViewSet
from system.views.platform.dashboard import DashboardViewSet
from system.views.platform.modules import SystemModuleViewSet
from system.views.platform.tag import TagViewSet
from system.views.search.global_search import GlobalSearchAPIView
from system.views.search.menu import SearchMenuViewSet
from system.views.user.configs import ConfigsViewSet
from system.views.user.routes import UserRoutesAPIView

app_name = "system"

router = SimpleRouter(False)
no_detail_router = NoDetailRouter(False)

no_auth_url: list[URLPattern] = []

auth_url: list[URLPattern] = []

router_url = [
    re_path("^routes$", UserRoutesAPIView.as_view(), name="user_routes"),
]

# 系统设置相关路由
router.register("menu", MenuViewSet, basename="menu")
router.register("permission", DataPermissionViewSet, basename="permission")
router.register("field", ModelLabelFieldViewSet, basename="model_label_field")
router.register("dict", DataDictViewSet, basename="data_dict")
# 列表「我的视图」
router.register("saved-views", SavedListViewSet, basename="saved_view")
# 代码生成器 GUI（只读引擎适配：模型清单/字段计划/预览/下载）
router.register("codegen", SystemCodeGenViewSet, basename="system-codegen")
# 代码生成方案：个人级保存（服务端存储，取值域「本人 + 共享」）
router.register("codegen-plans", CodegenPlanViewSet, basename="codegen_plan")

# 配置相关
router.register("config/system", SystemConfigViewSet, basename="sysconfig")
# 凭据与密钥：只读聚合 + 重加密轮换
router.register("credentials", CredentialViewSet, basename="credential")
# 功能模块清单（只读）：模块等级/依赖/启停状态与裁剪配置片段
router.register("modules", SystemModuleViewSet, basename="module")
# AI 助手：配置（Setting 体系）与问答
# AI 知识库文档管理：上传/预览/启停/删除 + 仓库文档重建
# AI 配置档案：多套凭据/采样参数，激活唯一（无激活档案回落 Setting 通路）
router.register("config/user", UserPersonalConfigViewSet, basename="userconfig")

# 面板信息
router.register("dashboard", DashboardViewSet, basename="dashboard")
# 运维监控（ops_monitor 包负责路由注册；被 PACKAGE_DISABLE 摘除时不挂载，path/basename 不变）
if is_package_enabled("ops_monitor"):
    from ops_monitor.urls import register_system

    register_system(router)

# 仅数据搜索
router.register("search/menu", SearchMenuViewSet, basename="SearchMenu")

# 个人配置（ConfigsViewSet）
router.register("configs", ConfigsViewSet, basename="configs")
# 通用标签中心：标签 CRUD + 打标 / 批量打标
router.register("tags", TagViewSet, basename="tag")

# identity / file / audit / task 四域路由已按 app 边界迁出（server/urls.py 独立前缀
# ^api/identity/ ^api/file ^api/audit/ ^api/task/）——本文件只保留 system 内核域
# （菜单/权限/字典/字段/配置/凭据/标签/代码生成/全局搜索；运维监控由 ops_monitor 包条件注册）。
urlpatterns = no_auth_url + auth_url + router_url + router.urls + no_detail_router.urls
# 全局搜索：独立 GET 接口，权限码 retrieve:SystemGlobalSearch（种子登记）
urlpatterns += [path("global-search", GlobalSearchAPIView.as_view())]
