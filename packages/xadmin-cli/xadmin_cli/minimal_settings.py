#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin`` CLI 零宿主运行的最小 Django 设置。

仅当用户未显式设置 ``DJANGO_SETTINGS_MODULE`` 且当前工作目录无法发现宿主
``server.settings`` 时，由 ``xadmin_cli.entrypoint`` 自动回退到本模块。这里只提供
文件类 CLI 所需的最小 Django 应用装配（仅 contrib 与 ``devtools``，用于发现
``xadmin`` 管理命令与文件读写，不依赖宿主官方业务 app）与 settings 键：不读取宿主 ``config.yml``、
不连接数据库（sqlite 内存库仅满足装配检查），也不提供任何真实凭据。
"""

from __future__ import annotations

import os
from datetime import timedelta

#: 无法导入宿主 ``server.const`` 时的回落值（来源：xadmin-server/server/const.py 的 VERSION，
#: 宿主版本升级时与事实源同步维护；可导入宿主时 ``_resolve_version`` 优先取事实源。）
DEFAULT_HOST_VERSION = "6.0.0"


def _resolve_version() -> str:
    """解析宿主版本：环境变量 ``XADMIN_HOST_VERSION`` > 宿主 ``server.const`` > 默认值。"""

    env_value = os.environ.get("XADMIN_HOST_VERSION", "").strip()
    if env_value:
        return env_value
    try:
        from server.const import VERSION
    except ImportError:
        return DEFAULT_HOST_VERSION
    return str(VERSION or DEFAULT_HOST_VERSION)


# 仅本地占位，不是真实生产密钥
SECRET_KEY = "xadmin-cli-standalone-minimal"
DEBUG = False
ALLOWED_HOSTS = ["*"]

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "devtools",
]

# sqlite 内存库只为满足 Django 装配检查，文件类命令不访问数据库
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

PROJECT_DIR = os.getcwd()
BASE_DIR = os.getcwd()
DATA_DIR = os.path.join(PROJECT_DIR, "data")
MEDIA_ROOT = os.path.join(DATA_DIR, "upload")
MEDIA_URL = "/media/"
CELERY_LOG_DIR = os.path.join(DATA_DIR, "logs", "task")
DEFAULT_CHARSET = "utf-8"
CSRF_TRUSTED_ORIGINS: list[str] = []
EMAIL_HOST_USER = ""
EMAIL_SUBJECT_PREFIX = "[xadmin-cli] "
AUTH_USER_MODEL = "auth.User"
PERMISSION_DATA_ENABLED = True
PERMISSION_FIELD_ENABLED = True
# 文件类命令不消费 URL 路由与认证配置；用本模块作空 URLConf，避免依赖宿主 server.urls
ROOT_URLCONF = __name__
urlpatterns: list = []
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": [],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DATETIME_FORMAT": "%Y-%m-%d %H:%M:%S",
}
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=5),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=1),
}
CACHE_KEY_TEMPLATE: dict[str, str] = {}

# 部分内核模块 import 期会构造 Redis 连接池（不实际建连）；文件类命令不读写缓存
CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": "redis://127.0.0.1:6379/0",
    }
}
LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

VERSION = _resolve_version()
XADMIN_APPS: list[str] = []
MODULE_PRESET = "full"
# 独立文件类 CLI（build / verify / install）默认放行未签名归档，带签名归档仍必须验签通过
XADMIN_PACKAGE_SIGNATURE_POLICY = "allow-unsigned"
