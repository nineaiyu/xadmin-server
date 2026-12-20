#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""应用与中间件装配（自 server/settings/base.py 平移；本体见本模块）。

base.py 经 build_installed_apps / build_middleware 调用后再导出同名 settings，
消费面（django 启动 / tests/settings_*.py 的 star-import）保持不变。
"""

import logging
import os

from django.core.exceptions import ImproperlyConfigured

from common.core.package.assembly import (
    AUTO_DAPHNE_ENV,
    AUTO_DEMO_SEED_ENV,
    assemble_installed_apps,
    load_official_packages,
)
from common.core.package.manifest import PackageManifestError
from common.core.package.models import PackageManifest

from ..const import CONFIG, PROJECT_DIR

logger = logging.getLogger(__name__)

#: 隐式装配环境开关的关闭值（缺省 / 未设置 = 按 DEBUG/DEBUG_DEV 默认开启）
_FALSY_SWITCH_VALUES = frozenset({"0", "false", "no", "off"})


def auto_assembly_enabled(name: str) -> bool:
    """读取 DEBUG 隐式装配开关（默认开启；显式 0/false/no/off 关闭）。"""

    return os.environ.get(name, "").strip().lower() not in _FALSY_SWITCH_VALUES


def _official_packages() -> tuple[PackageManifest, ...]:
    """扫描 ``PROJECT_DIR`` 一级子目录官方包清单；缺失 / 非法 / AppConfig 缺失 fail-fast。"""

    try:
        return load_official_packages(PROJECT_DIR)
    except PackageManifestError as exc:
        raise ImproperlyConfigured(f"官方包清单不可用（{exc.code}）：{exc}") from exc


def build_installed_apps(xadmin_apps: list[str], disabled_packages: list[str] | None = None) -> list[str]:
    """INSTALLED_APPS 装配（由 ``PROJECT_DIR/*/xadmin.json`` 官方清单驱动）。

    官方装配语义见 ``common/core/package/assembly.py``：
    contrib 固定段 → 官方 core 包（按清单 ``order``）→ 业务 app（拆分后各自独立）→
    三方库 → ``XADMIN_APPS``（官方 label 替换为清单 ``appConfigs``，第三方原样）→
    条件注册的 demo-seed 段 → common（必须最后，django ready）；随后两条条件装配：

    - django.contrib.postgres 无条件注册：PostgreSQL 专有索引（GinIndex / pg_trgm）
      静态存在于模型 Meta，该 app 必须参与模型检查（postgres.E005），否则
      ``check --database`` 失败会卡死服务启动（2026-09-18 部署事故根因）。
      非 PG 后端下 app 仅注册检查与 lookups、不产生任何 DDL（建索引迁移 0010 有
      vendor 守卫）；若条件化，显式使用 mysql/sqlite3 的部署会踩同样的 E005。
    - daphne 仅在 DEBUG/DEBUG_DEV 下插入（websocket 支持）。

    ``disabled_packages`` 即 ``PACKAGE_DISABLE``：摘除 ``backend.assembly=optional`` 的官方包，
    缺省 / 空名单时装配结果与不传完全一致。名单非法（未知包 / 非 optional / 被已装配包依赖）
    时 ``ImproperlyConfigured`` 原样抛出——settings 导入期 fail-fast，不降级启动。
    """
    # 演示种子命令（seed_demo_* 家族）条件注册：XADMIN_APPS 含 demo（"demo" 与
    # "demo.apps.DemoConfig" 两种写法按点号首段判定）或 DEBUG/DEBUG_DEV 时，把
    # 清单 assembly="demo-seed" 的 appConfigs 插入 common 之前；生产其余场景不注册。
    auto_demo_seed = auto_assembly_enabled(AUTO_DEMO_SEED_ENV)
    assembly = assemble_installed_apps(
        _official_packages(),
        xadmin_apps,
        debug=CONFIG.DEBUG,
        debug_dev=CONFIG.DEBUG_DEV,
        auto_demo_seed=auto_demo_seed,
        disabled_packages=disabled_packages,
    )
    if assembly.demo_seed_source == "debug":
        logger.info(
            "DEBUG/DEBUG_DEV 触发 demo-seed 隐式装配（package=%s；设置 %s=0 可关闭）",
            "demo_seed",
            AUTO_DEMO_SEED_ENV,
        )
    if assembly.disabled_package_ids:
        logger.info(
            "PACKAGE_DISABLE 摘除官方包：%s（不进 INSTALLED_APPS，其模块按停用处理）",
            "、".join(assembly.disabled_package_ids),
        )
    apps = [
        "django.contrib.admin",
        "django.contrib.auth",
        "django.contrib.contenttypes",
        "django.contrib.sessions",
        "django.contrib.messages",
        "django.contrib.staticfiles",
        *assembly.core_app_configs,  # 官方 core 包段（顺序取自各包 xadmin.json 的 assembly/order）
        "rest_framework_simplejwt",
        "rest_framework_simplejwt.token_blacklist",
        "corsheaders",
        "rest_framework",
        "django_filters",
        "django_celery_results",
        "django_celery_beat",
        "imagekit",
        "drf_spectacular",
        "drf_spectacular_sidecar",
        *assembly.xadmin_app_configs,
        *assembly.demo_seed_app_configs,  # 演示种子命令条件注册（在 common 之前）
        "common.apps.CommonConfig",  # 这个放到最后, django ready
    ]
    apps.append("django.contrib.postgres")
    if (CONFIG.DEBUG or CONFIG.DEBUG_DEV) and auto_assembly_enabled(AUTO_DAPHNE_ENV):
        logger.info("DEBUG/DEBUG_DEV 插入 daphne 以支持 websocket（设置 %s=0 可关闭）", AUTO_DAPHNE_ENV)
        apps.insert(0, "daphne")  # 支持websocket
    return apps


def build_middleware() -> list[str]:
    """MIDDLEWARE 装配（顺序即语义，注释随行）。"""
    return [
        "server.middleware.StartMiddleware",
        "server.middleware.RequestMiddleware",
        # 功能模块裁剪：停用模块的请求直接 404（无停用模块时零开销）
        "server.middleware.ModuleGateMiddleware",
        "django.middleware.security.SecurityMiddleware",
        "django.contrib.sessions.middleware.SessionMiddleware",
        "corsheaders.middleware.CorsMiddleware",
        "django.middleware.common.CommonMiddleware",
        "django.middleware.locale.LocaleMiddleware",
        # /admin/ 站点已启用且依赖 Session+CSRF，必须恢复该中间件；
        # DRF API 视图自带 csrf_exempt，Bearer 接口不受影响
        "django.middleware.csrf.CsrfViewMiddleware",
        "django.contrib.auth.middleware.AuthenticationMiddleware",
        # runtime 插件 HTTP 拦截器：位于认证之后、runtime 路由之前（request 阶段可读
        # request.user，响应阶段覆盖普通视图与 runtime 路由；无贡献时零开销旁路）
        "server.middleware.RuntimePluginHttpInterceptorMiddleware",
        "django.contrib.messages.middleware.MessageMiddleware",
        "django.middleware.clickjacking.XFrameOptionsMiddleware",
        "server.middleware.RefererCheckMiddleware",
        "server.middleware.SQLCountMiddleware",
        # CSP：CSPModeMiddleware 必须排在 csp 中间件之前——响应阶段自内向外执行，
        # 它需要在 django-csp 生成策略头之后按系统配置改写/移除（disabled/report-only/enforce）
        "common.core.middleware.CSPModeMiddleware",
        "csp.middleware.CSPMiddleware",
        "common.core.middleware.ApiLoggingMiddleware",
        # runtime 插件声明式路由：进程内路由表命中即分发（位于认证 / 会话 / 消息 / CSP /
        # API 日志之后、EndMiddleware 之前：request.user 可用，命中响应会经过外层中间件的
        # 响应阶段，如 CSP 安全头、X-Frame-Options、操作日志；无路由时零开销旁路，未命中 /
        # 方法不匹配继续走原链路）
        "server.middleware.RuntimePluginRouteMiddleware",
        "server.middleware.EndMiddleware",
    ]
