# -*- coding: utf-8 -*-
"""内核 settings 契约的条目定义与条目表（声明数据）。

从 ``settings_contract.py`` 拆出的声明部分：``REQUIRED`` 哨兵、``KernelSetting``
条目类型与 ``KERNEL_SETTINGS`` 条目表，让「条目数据」与「读取实现」各自规模可控。
读取口径不变——内核源码一律经 ``settings_contract`` 的 ``kernel_setting`` /
``kernel_required_setting`` 访问配置，不直接使用本模块。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class _Required:
    """``REQUIRED`` 哨兵：内核没有可靠缺省，宿主必须提供。"""

    _instance: _Required | None = None

    def __new__(cls) -> _Required:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "REQUIRED"

    def __bool__(self) -> bool:  # 防 `if entry.default:` 误判
        raise TypeError("REQUIRED 是哨兵，不支持真值判断；请显式比较 entry.default is REQUIRED")


REQUIRED = _Required()


@dataclass(frozen=True)
class KernelSetting:
    """单个内核 settings 键的契约条目（键名即清单字典的 key，不重复存储）。"""

    kind: str
    purpose: str
    default: Any = REQUIRED
    consumers: tuple[str, ...] = field(default_factory=tuple)
    framework: bool = False


# 清单表内用短别名：单键单行，键级 diff 一目了然（行长不受 E501 约束）
KS = KernelSetting

KERNEL_SETTINGS: dict[str, KernelSetting] = {
    # ---------------------------------------------------------------
    # 一、身份与加密材料
    # ---------------------------------------------------------------
    "SECRET_KEY": KS(
        "str",
        "Django 密钥；内核用于字段级加密派生材料与签名（base/crypto.py::get_signer、fields/char.py）",
        consumers=("base/crypto.py", "fields/char.py", "utils/media_signing.py"),
        framework=True,
    ),
    "FIELD_ENCRYPTION_KEY": KS(
        "str",
        "字段级加密主密钥（AESCipherV3 根材料；空 = 回落到 SECRET_KEY 派生并告警）",
        default="",
        consumers=("base/crypto.py",),
    ),
    "FIELD_ENCRYPTION_LEGACY_KEYS": KS(
        "list[str]",
        "字段级加密历史密钥（轮换期解密旧密文）",
        default=(),
        consumers=("base/crypto.py",),
    ),
    "SECURITY_AES_V1_DECRYPT_ENABLED": KS(
        "bool",
        "是否允许解密 AES v1（Salted__）旧格式请求体；关闭即 fail-closed",
        default=True,
        consumers=("base/crypto.py",),
    ),
    "AUTH_USER_MODEL": KS(
        "str", "用户模型标签（内核模型基类/权限组件解析用户模型用）", consumers=("core/models.py",), framework=True
    ),
    "ALLOWED_HOSTS": KS(
        "list[str]",
        "允许主机（CSP 上报的站内域名判定；Django 安全基建）",
        default=None,
        consumers=("api/csp.py", "swagger/views.py"),
        framework=True,
    ),
    "SECURITY_LOGIN_LIMIT_TIME": KS(
        "int", "登录锁定提示中的锁定时长（分钟，文案展示用）", default=30, consumers=("swagger/views.py",)
    ),
    "SECURITY_LOGIN_ACCESS_ENABLED": KS(
        "bool",
        "全局登录开关（文档站登录与主登录共用；关闭后所有登录入口拒绝签发）",
        default=True,
        consumers=("swagger/views.py",),
    ),
    "CSRF_TRUSTED_ORIGINS": KS("list[str]", "可信源", consumers=("core/auth/authentication.py",), framework=True),
    "CSRF_REQUIRE_ORIGIN": KS("bool", "写请求双缺失拒绝", default=False, consumers=("core/auth/authentication.py",)),
    # ---------------------------------------------------------------
    # 二、验证码
    # ---------------------------------------------------------------
    "VERIFY_CODE_TTL": KS("int", "验证码有效期（秒）", default=300, consumers=("utils/verify_code.py",)),
    "VERIFY_CODE_LIMIT": KS(
        "int", "验证码单目标发送次数上限（限流窗口内）", default=60, consumers=("utils/verify_code.py",)
    ),
    "VERIFY_CODE_LENGTH": KS("int", "验证码位数", default=6, consumers=("utils/verify_code.py",)),
    "VERIFY_CODE_UPPER_CASE": KS(
        "bool", "验证码字符集是否含大写字母", default=False, consumers=("utils/verify_code.py",)
    ),
    "VERIFY_CODE_LOWER_CASE": KS(
        "bool", "验证码字符集是否含小写字母", default=False, consumers=("utils/verify_code.py",)
    ),
    "VERIFY_CODE_DIGIT_CASE": KS("bool", "验证码字符集是否含数字", default=True, consumers=("utils/verify_code.py",)),
    # ---------------------------------------------------------------
    # 三、三层权限（接口 / 数据 / 字段）
    # ---------------------------------------------------------------
    "PERMISSION_WHITE_URL": KS(
        "dict[str, list[str]]",
        "免鉴权 URL 白名单（path 正则 → 方法清单；缺省空表 = 无免鉴权端点，fail-closed）",
        default={},
        consumers=("core/permission.py", "core/url_inventory.py"),
    ),
    "PERMISSION_SHOW_PREFIX": KS(
        "list[str]",
        "需要展示按钮级权限码的 URL 前缀正则（路由收集时附带 auths；缺省空表 = 不附带）",
        default=[],
        consumers=("core/url_inventory.py",),
    ),
    "PERMISSION_DATA_ENABLED": KS(
        "bool", "数据权限总开关（关闭即所有查询不做行级裁剪）", consumers=("core/filter.py",)
    ),
    "PERMISSION_DATA_AUTH_APPS": KS(
        "list[str]",
        "纳入数据权限编译的 app 白名单（其余 app 不注册模型维度；缺省空表 = 不注册）",
        default=[],
        consumers=("core/url_inventory.py",),
    ),
    "PERMISSION_FIELD_ENABLED": KS(
        "bool",
        "字段权限总开关（序列化时按角色×菜单裁剪字段）",
        consumers=("core/controlled_lookup.py", "core/fields_related.py", "core/permission.py", "core/serializers.py"),
    ),
    # ---------------------------------------------------------------
    # 四、路径、存储与上传
    # ---------------------------------------------------------------
    "BASE_DIR": KS(
        "str", "工程根目录（进程管理命令定位项目/静态资源用）", consumers=("management/commands/services/hands.py",)
    ),
    "PROJECT_DIR": KS(
        "str",
        "工程根目录（启动自检读取版本/配置）",
        consumers=(
            "startup.py",
            "core/package/registry.py",
            "core/package/removed.py",
            "core/package/trust.py",
            "core/modules/registry.py",
        ),
    ),
    "VERSION": KS(
        "str",
        "平台版本号（包清单 host 兼容性校验；空 = 跳过版本区间比对并告警）",
        default="",
        consumers=("core/package/manifest_fields.py",),
    ),
    "DATA_DIR": KS(
        "str",
        "运行期数据目录（IP 归属地库等运行期文件）",
        consumers=("management/commands/services/hands.py", "utils/ip/geoip/utils.py", "utils/ip/ipip/utils.py"),
    ),
    "MEDIA_ROOT": KS(
        "str",
        "上传文件根目录（本地存储后端与文件链路）",
        consumers=("storage/backend.py", "storage/utils.py"),
        framework=True,
    ),
    "MEDIA_URL": KS(
        "str",
        "媒体 URL 前缀（存储后端拼接访问地址）",
        consumers=("storage/backend.py", "utils/media_signing.py"),
        framework=True,
    ),
    "MEDIA_X_ACCEL_PREFIX": KS(
        "str",
        "nginx X-Accel-Redirect 内网前缀（空 = 由 Django 直接回文件流）",
        default="",
        consumers=("utils/media.py",),
    ),
    "MEDIA_SIGNED_URL_REQUIRED": KS(
        "bool",
        "敏感媒体命名空间（导出 / 附件 / 对象存储缓存）是否要求短时效签名 URL（默认开启，关闭回落登录态）",
        default=True,
        consumers=("utils/media_signing.py",),
    ),
    "MEDIA_SIGNED_URL_TTL": KS("int", "签名 URL 有效期（秒）", default=3600, consumers=("utils/media_signing.py",)),
    "MEDIA_SIGNED_URL_BIND_USER": KS(
        "bool", "敏感媒体签名 URL 是否绑定用户（他人链接不可用）", default=True, consumers=("utils/media_signing.py",)
    ),
    "MEDIA_MODEL_IMAGE_VISIBILITY": KS(
        "str",
        "模型图片（ProcessedImageField 产物）可见性：public=对全部登录用户公开（默认，契约见 utils/media.py）；restricted=按记录数据权限收敛（无行/不可见一律按不存在拒绝）",
        default="public",
        consumers=("utils/media.py",),
    ),
    "FILE_UPLOAD_SIZE": KS(
        "int", "单文件上传大小上限（字节）", default=10 * 1024 * 1024, consumers=("core/modelset/upload.py",)
    ),
    "EXPORT_MAX_LIMIT": KS(
        "int",
        "同步导出最大行数（超过引导异步导出）",
        default=20000,
        consumers=("drf/renders/base.py", "core/modelset/import_export/streaming.py"),
    ),
    # ---------------------------------------------------------------
    # 五、缓存与令牌
    # ---------------------------------------------------------------
    "CACHE_KEY_TEMPLATE": KS(
        "dict[str, str]",
        "缓存键模板表（token 黑名单 / 待办状态等跨组件共享键名）",
        consumers=("cache/channel.py", "cache/storage.py", "core/filter.py", "core/ws/presence.py"),
    ),
    "SIMPLE_JWT": KS(
        "dict[str, Any]",
        "simplejwt 配置（内核按 ACCESS/REFRESH 生命周期管理黑名单缓存 TTL）",
        consumers=("cache/storage.py",),
    ),
    "REST_FRAMEWORK": KS(
        "dict[str, Any]", "DRF 配置（内核读取认证/渲染等全局项）", consumers=("drf/renders/base.py", "utils/request.py")
    ),
    # ---------------------------------------------------------------
    # 六、异步任务（celery）
    # ---------------------------------------------------------------
    "CELERY_BROKER_URL": KS("str", "celery broker 地址（指标端点脱敏展示用）", default="", consumers=("metrics.py",)),
    "CELERY_TASK_ALWAYS_EAGER": KS(
        "bool",
        "任务是否同步执行（异步导出/导入在 eager 环境直接落结果）",
        default=False,
        consumers=("core/modelset/import_export/export_actions.py", "core/modelset/import_export/import_actions.py"),
    ),
    "CELERY_LOG_DIR": KS("str", "任务日志目录（任务日志文件落盘根）", consumers=("celery/utils.py",)),
    "CELERY_HEAVY_POOL": KS(
        "str",
        "重任务队列执行池类型（进程管理命令拉起 worker 用；默认 prefork：CPU 密集任务绕开 GIL）",
        default="prefork",
        consumers=("management/commands/services/services/celery_heavy.py",),
    ),
    "CELERY_HEAVY_CONCURRENCY": KS(
        "int",
        "重任务队列并发度（进程管理命令拉起 worker 用）",
        default=4,
        consumers=("management/commands/services/services/celery_heavy.py",),
    ),
    "CELERY_FLOWER_HOST": KS(
        "str",
        "Flower 监听地址（进程管理命令拉起 Flower 用）",
        default="127.0.0.1",
        consumers=("celery/flower.py",),
    ),
    "CELERY_FLOWER_PORT": KS("int", "Flower 监听端口", default=5566, consumers=("celery/flower.py",)),
    "CELERY_FLOWER_AUTH": KS(
        "str", "Flower Basic Auth（user:pass，空 = 不启用）", default="", consumers=("celery/flower.py",)
    ),
    # ---------------------------------------------------------------
    # 七、通知与监控
    # ---------------------------------------------------------------
    "EMAIL_HOST_USER": KS("str", "发件账号（系统邮件通知发件人兜底）", consumers=("tasks.py",), framework=True),
    "EMAIL_FROM": KS(
        "str", "发件显示名（系统邮件通知；空 = 回落 EMAIL_HOST_USER）", default="", consumers=("tasks.py",)
    ),
    "EMAIL_SUBJECT_PREFIX": KS("str", "系统邮件主题前缀", consumers=("tasks.py",), framework=True),
    "SECURITY_MONITOR_CPU_PERCENT_MAX": KS(
        "float", "CPU 使用率告警阈值（%）", default=80, consumers=("notifications.py",)
    ),
    "SECURITY_MONITOR_MEMORY_USED_MAX": KS(
        "float", "内存使用率告警阈值（%）", default=85, consumers=("notifications.py",)
    ),
    "SECURITY_MONITOR_DISK_USED_MAX": KS(
        "float", "磁盘使用率告警阈值（%）", default=80, consumers=("notifications.py",)
    ),
    "SECURITY_MONITOR_CPU_LOAD_MAX": KS(
        "float", "CPU 负载告警阈值（load1）", default=5, consumers=("notifications.py",)
    ),
    "METRICS_ENABLED": KS(
        "bool",
        "Prometheus 指标端点开关（默认转正开启；关闭即 404 / no-op）",
        default=True,
        consumers=("api/metrics.py",),
    ),
    "METRICS_TOKEN": KS("str", "指标端点令牌（空 = 端点拒访）", default="", consumers=("api/metrics.py",)),
    "HEALTH_CHECK_SKIP_CELERY": KS(
        "bool",
        "健康检查是否跳过 celery 探针（测试/离线环境用）",
        default=False,
        consumers=("utils/health.py",),
    ),
    # ---------------------------------------------------------------
    # 八、模块裁剪
    # ---------------------------------------------------------------
    "MODULE_PRESET": KS(
        "str",
        "模块发行预设（core / standard / full；与 core/modules/registry.py 的 DEFAULT_PRESET 同值）",
        default="full",
        consumers=("core/modules/registry.py",),
    ),
    "MODULE_ENABLE": KS(
        "list[str] | tuple[str, ...]",
        "显式启用模块清单（预设之外的加白）",
        default=(),
        consumers=("core/modules/registry.py",),
    ),
    "MODULE_DISABLE": KS(
        "list[str] | tuple[str, ...]",
        "显式停用模块清单（预设之内的裁剪）",
        default=(),
        consumers=("core/modules/registry.py",),
    ),
    "PACKAGE_PROFILE": KS(
        "str",
        "包级 profile 快捷档（full / standard / minimal；空 = 不启用、等价 full；展开后与 PACKAGE_DISABLE 取并集）",
        default="",
        consumers=("core/package/availability.py",),
    ),
    "PACKAGE_DISABLE": KS(
        "list[str] | tuple[str, ...]",
        "包级摘除清单：摘除 backend.assembly=optional 的官方包（不进 INSTALLED_APPS，其模块全部按停用处理并级联依赖方）；"
        "缺省空 = 全部装配；显式名单与 PACKAGE_PROFILE 展开结果取并集（读取口唯一：core/package/availability.py）",
        default=(),
        consumers=("core/package/availability.py",),
    ),
    # ---------------------------------------------------------------
    # 九、路由与工程装配
    # ---------------------------------------------------------------
    "ROOT_URLCONF": KS("str", "根 URLConf（路由收集/OpenAPI 生成用）", consumers=("core/url_inventory.py",)),
    "ROUTE_IGNORE_URL": KS(
        "list[str]",
        "路由收集忽略表（正则，不纳入权限点/路由树；缺省空表 = 不忽略）",
        default=[],
        consumers=("core/url_inventory.py",),
    ),
    "XADMIN_APPS": KS(
        "list[str]",
        "二开 app 注册表（路由/WS/周期任务自动发现；缺省空表 = 不自动发现）",
        default=[],
        consumers=("core/url_inventory.py",),
    ),
    "XADMIN_DISABLED_EXTENSION_POINTS": KS(
        "str | list[str]",
        "扩展点应急旁路禁用清单（逗号/空白分隔字符串或列表；缺省空 = 不禁用）",
        default=(),
        consumers=("core/plugin/hub.py",),
    ),
    "XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS": KS(
        "str | list[str]",
        "宿主显式开启的敏感扩展点清单（逗号/空白分隔字符串或列表；缺省空 = 全部拒绝）",
        default=(),
        consumers=("core/plugin/point_security.py",),
    ),
    "DB_PREFIX": KS(
        "str",
        "物理表前缀（多环境共库时的表空间隔离；空 = 不加前缀）",
        default="",
        consumers=("core/db/prefix.py",),
    ),
    # ---------------------------------------------------------------
    # 十、运行模式与操作日志
    # ---------------------------------------------------------------
    "DEBUG": KS(
        "bool",
        "调试模式（媒体文件直出、开发态分支）",
        default=False,
        consumers=(
            "base/decorators.py",
            "core/plugin/loose_policy_warning.py",
            "management/commands/services/services/flower.py",
            "utils/media.py",
        ),
        framework=True,
    ),
    "DEBUG_DEV": KS(
        "bool",
        "开发态增强开关（额外诊断输出/演示能力）",
        default=False,
        consumers=(
            "base/decorators.py",
            "core/plugin/loose_policy_warning.py",
            "core/response/exception.py",
            "signal_handlers.py",
        ),
    ),
    "API_LOG_ENABLE": KS(
        "bool",
        "操作日志开关（中间件写 OperationLog）",
        default=None,
        consumers=("core/middleware.py",),
    ),
    "API_LOG_METHODS": KS(
        "set[str] | list[str]",
        "纳入操作日志的 HTTP 方法",
        default=None,
        consumers=("core/middleware.py",),
    ),
    "API_LOG_IGNORE": KS(
        "dict[str, list[str]]",
        "操作日志忽略表（model label / path → 方法清单）",
        default=None,
        consumers=("core/middleware.py",),
    ),
    "API_MODEL_MAP": KS(
        "dict[str, str]",
        "操作日志模块名映射（path → 展示名，缺省空表 = 回落模型 label）",
        default={},
        consumers=("core/middleware.py",),
    ),
    "ATOMIC_REQUESTS_SKIP_READ_ACTIONS": KS(
        "bool",
        "纯读请求（GET/HEAD）免 ATOMIC_REQUESTS 事务",
        default=True,
        consumers=("core/atomic_read.py",),
    ),
    "RECYCLE_BIN_RETENTION_DAYS": KS(
        "int",
        "回收站保留天数（清理任务与回收站列表倒计时）",
        default=30,
        consumers=("core/modelset/recycle.py", "tasks.py"),
    ),
    # ---------------------------------------------------------------
    # 十一、请求上下文与审计
    # ---------------------------------------------------------------
    "TRUSTED_PROXY_IPS": KS(
        "list[str]",
        "可信反向代理地址（单个 IP 或 CIDR；空 = 不信任转发头）",
        default=[],
        consumers=("utils/request.py",),
    ),
    "AUDIT_DIFF_MODELS": KS(
        "list[str]",
        "字段级审计 diff 白名单（模型 _meta.label；空 = 关闭 diff 记录）",
        default=[],
        consumers=("core/config/conf_security.py",),
    ),
    "WEBHOOK_ALLOW_LOOPBACK": KS(
        "bool",
        "出站请求是否放行环回地址（127.0.0.1 / ::1 / localhost；False = 环回与私网一并拒绝）",
        default=False,
        consumers=("utils/outbound.py",),
    ),
    # ---------------------------------------------------------------
    # 十二、本地化与协议
    # ---------------------------------------------------------------
    "LANGUAGE_CODE": KS(
        "str",
        "语言码（IP 归属地本地化、时间格式）",
        consumers=("utils/ip/geoip/utils.py", "utils/ip/utils.py"),
        framework=True,
    ),
    "DEFAULT_CHARSET": KS(
        "str", "默认字符集（axios 表单解析回退编码）", consumers=("drf/parsers/axios_form_data.py",), framework=True
    ),
}
