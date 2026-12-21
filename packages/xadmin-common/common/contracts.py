#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""common（框架层）→ 业务 app 的唯一显式契约出口。

方向规则：common 内禁止直接 import 业务 app 的 services / models，业务能力统一经本模块消费。
契约接口 =「声明式白名单 + Protocol 消费面」，全部写在框架层（common）一侧：
1. ``_CONTRACT_PROVIDERS``：契约名 → (提供方模块, 原因)。清单即接口声明——名字之外的能力对
   common 不可达（``__getattr__`` 直接 AttributeError）；
2. ``__all__`` 由白名单派生（单一事实源，不漂移）；
3. ``SystemConfigContract`` / ``MenuContract``：两处属性访问式消费面（凭据巡检 / 模块裁剪）的
   Protocol——「common 需要业务 app 提供什么」以接口形式显式落档，供守护测试与二开提供方对照实现。

解析机制与 ``system.services`` 的惰性导出同构（PEP 562 ``__getattr__`` + 模块 globals 缓存）：
from-import 用法与拆分前完全一致，解析发生在消费方 import 期（或调用期，对属性访问式消费点），
模型加载时机不前移不后移；解析异常不在此吞掉，迁移期降级语义仍由调用方既有 except 分支承担。

解析序 = 注入覆盖 → 提供方包被摘除则空实现 → 白名单默认 → 未声明名 AttributeError。官方包可经
``PACKAGE_DISABLE`` 摘除——只是不装配，代码仍在盘上、模块仍可 import；契约缝若照旧导入提供方模块，
被摘包代码就会在内核消费点照常执行（「摘了还在跑」），或在模型未注册时拖垮启动。故按提供方根包判定
（名单读取口唯一：``common/core/package/availability.py``），命中即解析为显式空实现。边界：
- 空实现在 ``_PACKAGE_DISABLED_PROVIDERS`` **逐名显式登记**（形态与安全依据见各条注释），提供方根包
  不是内核包的契约名必须登记（守护用例锁定完整性）；表外名字兜底为「访问即抛
  ``PackageDisabledError``」的占位对象，不静默；
- 注入覆盖先于摘除判定：二开显式注入的提供方不受摘除影响；空实现与默认值一样缓存进模块 globals，
  register / unregister / invalidate 对它的清理语义不变；
- 依赖校验同口径（``core/package/contracts.py`` 的 ``resolve_contracts``）：被摘包不参与提供，
  其核心契约只余空实现，不满足任何 ``contracts.requires``。

门禁（``scripts/check_cross_app_imports.py``）保证：common 内除本模块外出现任何业务 app 模块级 import 即违例；本模块缝在 CONTRACT_SEAMS 登记（双向漂移校验）。

注入制：二开生态经 ``register_contract`` 在 ``AppConfig.ready()`` 注册实现，或经 entry points（group
见 ``ENTRY_POINT_GROUP``）由 ``common/apps.py`` 装配。白名单外名字不可注入（缝面不因注入扩大），
重复注册 fail-fast。from-import 消费点在消费方模块 import 期绑定对象——注入须先于其 import；
属性访问式消费点（credentials / gate）调用期解析，注册后即时生效。
"""

from collections.abc import Callable, Iterator, Mapping
from types import MappingProxyType
from typing import Any, Protocol

#: 契约名 → (提供方模块, 原因)。新增契约：此处登记 + 门禁 CONTRACT_SEAMS
#: 同步 + tests/unit/common/test_contracts.py 往返守护自动覆盖。
_CONTRACT_PROVIDERS: dict[str, tuple[str, str]] = {
    # --- identity.services：身份域契约（用户/角色/部门/PAT/应用凭证） ---
    "UserInfo": ("identity.services", "用户模型（数据权限主体与行级过滤）"),
    "DeptInfo": ("identity.services", "部门模型（数据权限主体与行级过滤）"),
    "UserRole": ("identity.services", "角色模型（生成器种子关联）"),
    "PersonalAccessToken": ("identity.services", "PAT 模型（审计日志的类型判定）"),
    # --- system.services：platform 域契约（跨 app 关联 / isinstance / Meta.model 场景） ---
    "SystemConfig": ("system.services", "运行期配置模型（config 缓存基座 + 凭据巡检）"),
    "UserPersonalConfig": ("system.services", "用户个人配置模型（config 缓存基座）"),
    "OperationLog": ("audit.services", "审计日志模型（操作日志记录 / 中间件审计）"),
    "Menu": ("system.services", "菜单模型（模块裁剪 / 字段权限 / 生成器种子关联）"),
    "FieldPermission": ("system.services", "字段权限模型（权限层消费）"),
    "DataPermission": ("system.services", "数据权限模型（行级过滤规则加载）"),
    "ModelLabelField": ("system.services", "模型字段注册模型（数据权限常量 / 生成器）"),
    "ModeTypeAbstract": ("system.services", "数据权限模式常量（数据权限编译器）"),
    # --- system.services：运维监控域契约（心跳采集 / 告警通知 / 保留期清理） ---
    "Monitor": ("system.services", "服务器心跳模型（common 采集线程写心跳历史）"),
    "MonitorAlert": ("system.services", "资源告警模型（阈值检查的状态跃迁流水）"),
    "MonitorSerializer": ("system.services", "心跳序列化器（采集线程写库前的校验面）"),
    # --- system.services：契约委托函数（services 侧已惰性委托，import 零模型加载） ---
    "emit_webhook_event": ("open_platform.contracts", "出站 Webhook 事件投递（告警发布共用，实现归属开放平台包）"),
    "get_active_superuser_queryset": ("identity.services", "告警收件人解析（在用超管 queryset）"),
    "publish_api_quota_warning": ("open_platform.contracts", "API 配额告警（提供方归属开放平台包）"),
    "maybe_alert_sensitive_operation": ("audit.services", "敏感操作告警分流（审计中间件）"),
    "apply_grant_fields": ("open_platform.contracts", "应用凭证字段授权（提供方归属开放平台包）"),
    "apply_grant_row_scope": ("open_platform.contracts", "应用凭证行级授权（提供方归属开放平台包）"),
    "application_of_request": ("identity.services", "请求关联的应用凭证解析"),
    "enforce_application_grant": ("identity.services", "应用凭证权限点校验"),
    "resolve_request_menu_pk": ("identity.services", "按请求路径解析应用凭证菜单"),
    "apply_mask": ("audit.services", "字段掩码：单值脱敏（序列化器应用）"),
    "get_mask_rules": ("audit.services", "字段掩码：规则加载"),
    "record_original_channel_access": ("audit.services", "字段掩码：原文通道访问审计"),
    "ensure_impact_confirmed": ("audit.services", "删除影响面确认校验（modelset 基座）"),
    "impact_for_many": ("audit.services", "批量影响面预览（modelset 基座）"),
    "guarded_models": ("audit.services", "影响面保护模型清单（modelset 基座）"),
    "sync_model_field": ("system.services", "模型字段权限树同步（生成器回填）"),
    "scan_permission_gaps": ("system.services", "权限点缺口扫描（启动自检）"),
    # --- notifications.services：消息渠道生产面（common 是渠道的通用生产者） ---
    "BACKEND": ("notifications.services", "消息渠道后端常量（渠道注册表键）"),
    "SystemMessage": ("notifications.services", "系统消息实体（运维/备份/任务失败告警载体）"),
    "SystemMsgSubscription": ("notifications.services", "系统消息订阅实体（告警订阅装配）"),
    "UserMessage": ("notifications.services", "用户站内信实体（渠道投递）"),
    "register_message": ("notifications.services", "消息渠道注册（渠道生产者登记）"),
    # --- 其它业务 app 契约 ---
    "process_approval": ("approval.contracts", "审批流拦截入口（通用装饰器消费）"),
    "API_ACTION_SPECS": ("ai.contracts", "AI 动作声明注册表（OpenAPI 元数据派生）"),
    "Setting": ("settings.services", "Setting 模型（启动自检迁移就绪探测）"),
    "LoginBlockUtil": ("settings.services", "文档站登录账号锁定（与主登录链路同计数）"),
    "LoginIpBlockUtil": ("settings.services", "文档站登录 IP 锁定（与主登录链路同计数）"),
    "evaluate_login_policy_for_request": ("identity.services", "文档站登录复用主登录访问策略"),
    "is_login_mfa_required": ("identity.services", "文档站登录复用主登录 MFA 判定"),
    "get_login_mfa_methods": ("identity.services", "文档站登录复用主登录 MFA 方式探测"),
    # --- file.services：文件域契约（框架层回收站基座的物理清除审计） ---
    "record_file_purge_audit": ("file.services", "回收站物理清除前记录文件 DELETE 审计"),
    # --- integrations.contracts：外部服务适配器 SPI（AI / 短信 / IM 供应商 SDK 同源再导出） ---
    "AiSdkError": ("integrations.contracts", "AI 调用异常（ai 域经契约消费适配器 SDK）"),
    "ChatCompletionsClient": ("integrations.contracts", "AI 对话客户端（ai 域经契约消费适配器 SDK）"),
    "AsyncChatCompletionsClient": ("integrations.contracts", "AI 异步对话客户端（ai 域经契约消费适配器 SDK）"),
    "EmbeddingClient": ("integrations.contracts", "AI 向量化客户端（ai 域经契约消费适配器 SDK）"),
    "CodeError": ("integrations.contracts", "短信验证码异常基类（mfa 域经契约消费适配器 SDK）"),
    "CodeExpired": ("integrations.contracts", "短信验证码过期异常（mfa 域经契约消费适配器 SDK）"),
    "CodeSendOverRate": ("integrations.contracts", "验证码发送超频异常（mfa 域经契约消费适配器 SDK）"),
    "SMS": ("integrations.contracts", "短信发送客户端（notifications 渠道经契约消费适配器 SDK）"),
    "SMS_BACKENDS": ("integrations.contracts", "短信供应商枚举（设置页序列化与视图经契约消费）"),
    "load_sms_provider": ("integrations.contracts", "短信供应商实现模块加载入口（设置页连通性测试）"),
    "ImSdkError": ("integrations.contracts", "企业 IM 调用异常（notifications/settings 经契约消费适配器 SDK）"),
    "DingTalkClient": ("integrations.contracts", "钉钉 IM 客户端（设置页测试与通知渠道经契约消费）"),
    "FeishuClient": ("integrations.contracts", "飞书 IM 客户端（设置页测试与通知渠道经契约消费）"),
    "WeComClient": ("integrations.contracts", "企业微信 IM 客户端（设置页测试与通知渠道经契约消费）"),
}

__all__ = tuple(_CONTRACT_PROVIDERS)

#: entry points group：外置分发包声明契约提供方的装配通道。
#: 条目名 = 契约名（须在白名单声明），条目值 = 提供方对象（``pkg.mod:attr``）。
ENTRY_POINT_GROUP = "xadmin.contracts"

# 二开注入最小示例（复制到插件 apps.py；契约名必须已在上方白名单声明）：
#
#   # my_plugin/apps.py
#   from django.apps import AppConfig
#   from common.contracts import MenuContract, register_contract
#
#   class MyMenu:                        # 实现 MenuContract 的窄面
#       objects = MyMenuManager()        # .values_list("pk", "parent_id", "menu_type", "name", "path")
#       MenuChoices = MyMenuChoices      # 至少提供 PERMISSION 常量
#
#   class MyPluginConfig(AppConfig):
#       name = "my_plugin"
#
#       def ready(self) -> None:
#           register_contract("Menu", MyMenu)
#
# 等价 entry point（宿主零接线，pyproject.toml）：
#   [project.entry-points."xadmin.contracts"]
#   Menu = "my_plugin.providers:MyMenu"

#: 已注入的提供方覆盖（契约名 → 实现对象）：AppConfig.ready() 或 entry-point
#: 装配写入；解析序优先于白名单默认。白名单外名字被 register 拒绝，注册表
#: 本身不扩大缝面。
_CONTRACT_OVERRIDES: dict[str, Any] = {}


def register_contract(name: str, provider: Any) -> None:
    """注册契约提供方覆盖（二开注入制）。

    - 仅白名单声明过的契约名可注入：缝面不因注入扩大，新能力须先在
      ``_CONTRACT_PROVIDERS`` 声明（连同门禁 CONTRACT_SEAMS 同步）；
    - 须在启动装配期（AppConfig.ready / entry-point 装配）调用；重复注册
      fail-fast，替换须先 unregister 显式表达意图（防二开包静默互踩）；
    - 注册即时生效：清除该名字的默认解析缓存。属性访问式消费点调用期解析、
      即时可见；from-import 消费点在消费方模块 import 期绑定——注册先于其
      import 才生效（common.ready() 为框架层最晚 ready 的统一装配点）。
    """
    if name not in _CONTRACT_PROVIDERS:
        raise ValueError(
            f"契约名 {name!r} 未在 _CONTRACT_PROVIDERS 白名单声明（contract name is not declared in whitelist）"
            "（契约面外不可注入——先在白名单声明并同步 CONTRACT_SEAMS）"
        )
    if name in _CONTRACT_OVERRIDES:
        raise ValueError(
            f"contract {name!r} already has an injected provider（重复注册；替换请先 unregister_contract）"
        )
    _CONTRACT_OVERRIDES[name] = provider
    globals().pop(name, None)  # 覆盖随时生效：清除可能已缓存的默认解析值


def unregister_contract(name: str) -> None:
    """撤销注入、回落白名单默认提供方（二开自测 / 测试清理；幂等）。"""
    if name not in _CONTRACT_PROVIDERS:
        raise ValueError(f"contract name {name!r} is not declared in _CONTRACT_PROVIDERS（契约面外无注册态）")
    _CONTRACT_OVERRIDES.pop(name, None)
    globals().pop(name, None)


def injected_contracts() -> dict[str, Any]:
    """当前生效的契约注入覆盖快照（契约名 → 提供方对象；诊断 / 自检用，副本不可改注册表）。"""
    return dict(_CONTRACT_OVERRIDES)


def invalidate_contract(name: str) -> None:
    """清除白名单默认解析缓存（提供方运行期重建后调用；注入覆盖不受影响）。

    惰性解析会把首次取值缓存为模块属性（见 ``__getattr__``）；提供方自身的
    缓存若被重建（如 AI 动作注册表 ``reset_action_specs_cache``），契约门面
    必须同步失效，否则同一契约会解析出两个不同对象（并行测试顺序下暴露）。
    """
    if name not in _CONTRACT_PROVIDERS:
        raise ValueError(f"contract name {name!r} is not declared in _CONTRACT_PROVIDERS（契约面外无缓存）")
    globals().pop(name, None)


def load_contract_entry_points() -> list[str]:
    """装配外置分发包经 entry points 声明的契约提供方。

    由 ``common/apps.py ready()`` 调用（全部 app ready 之后、URLConf 之前；
    migrate/doctor 等修复命令早退路径不装配）。加载失败 / 白名单外名字一律
    抛错（启动期 fail-fast，不静默降级）；同名重复声明由重复注册校验拦截。
    """
    from importlib.metadata import entry_points

    loaded = []
    for ep in entry_points(group=ENTRY_POINT_GROUP):
        register_contract(ep.name, ep.load())
        loaded.append(ep.name)
    return loaded


class MenuChoicesContract(Protocol):
    """模块裁剪消费的菜单类型常量面（只读 PERMISSION 一项）。"""

    PERMISSION: str


class MenuContract(Protocol):
    """模块裁剪消费的 Menu 面（``common/core/modules/gate.py``）。

    裁剪需要：全量菜单树的 ``(pk, parent_id, menu_type, name, path)`` 行 +
    权限点类型常量。二开提供方实现本协议即可替换模块裁剪的数据源。
    """

    objects: Any  # .values_list("pk", "parent_id", "menu_type", "name", "path")
    MenuChoices: type[MenuChoicesContract]


class SystemConfigContract(Protocol):
    """凭据巡检消费的 SystemConfig 面（``common/core/credentials.py``）。

    巡检需要：按键批取 ``(key, value)`` 行（明文判定 / 加密状态统计）。
    """

    objects: Any  # .filter(key__in=...) → .values_list("key", "value")


class PackageDisabledError(RuntimeError):
    """被摘除包的能力被真实调用（提供方包在 ``PACKAGE_DISABLE`` 中，空实现无法直通）。

    仅「实例化 / 调用即抛」的客户端替身与表外兜底占位对象会抛出，消息含契约名与被摘包
    id；它不是任何被替换异常契约的子类，消费方既有的 ``except`` 分支吞不掉它。
    """


class _ContractAbsentError(Exception):
    """被摘包异常契约的替身：内核任何路径都不抛出它，消费方的 ``except`` 恒不命中。

    仅用于异常类由被摘包定义的契约名；内核自己定义、仅经被摘包再导出的异常不能用（内核
    照常抛出，替身会让既有 ``except`` 失配）。
    """


class _PackageDisabledClient:
    """被摘包的客户端 / 工厂契约替身：实例化或调用即抛，不触碰被摘包代码。"""

    _disabled_package: str

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise PackageDisabledError(_disabled_message(type(self).__name__, self._disabled_package))


class _UnregisteredEmptyImplementation:
    """空实现表未登记时的兜底占位：取属性 / 调用 / 求布尔即抛，其余运算按类型报 TypeError。

    守护用例保证提供方根包不是内核包的契约名都已登记；走到这里说明有包被摘除却没有
    定义空实现——必须显式失败，不能静默成 None。
    """

    def __init__(self, contract: str, package: str) -> None:
        self._contract = contract
        self._package = package

    def _fail(self) -> PackageDisabledError:
        return PackageDisabledError(
            _disabled_message(self._contract, self._package)
            + "，且未在 common/contracts.py 的 _PACKAGE_DISABLED_PROVIDERS 登记空实现"
        )

    def __getattr__(self, name: str) -> Any:
        raise self._fail()

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        raise self._fail()

    def __bool__(self) -> bool:
        raise self._fail()


class _NoSmsBackends:
    """短信供应商枚举的空实现：与真实 ``BACKENDS``（Django ``TextChoices``）同读面、零成员。

    消费面（settings 的短信序列化器与视图）只读 ``choices``，序列化器另以 ``BACKENDS.ALIBABA``
    作字段缺省值：供应商为空 → 后端列表为空、任何 category 都报未知供应商，「供应商不可用」类逻辑自然降级。
    """

    @property
    def choices(self) -> list[tuple[str, str]]:
        return []

    @property
    def values(self) -> list[str]:
        return []

    def __contains__(self, item: object) -> bool:
        return False

    def __iter__(self) -> Iterator[str]:
        return iter(())

    def __len__(self) -> int:
        return 0

    def __getattr__(self, name: str) -> Any:
        # 枚举成员恒为大写标识符：成员访问 = 该供应商不可用，返回 None 而不抛——抛
        # AttributeError 会在 URLConf 装配期（序列化器模块 import）拖垮启动；其余未知
        # 属性照常 AttributeError，不掩盖拼写错误
        if name.isupper():
            return None
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")


def _disabled_message(contract: str, package: str) -> str:
    return (
        f"契约 {contract} 的提供方包 {package} 已被 PACKAGE_DISABLE 摘除，能力不可用"
        "（contract provider package is disabled）"
    )


def _webhook_event_noop(name: str, package: str) -> Callable[..., None]:
    """出站 Webhook 投递的空实现：no-op 返回 None，debug 日志带被摘包名。

    真实实现「全程吞异常」且返回值无人消费（调用点均丢弃）：丢弃事件等价于「没有任何
    订阅」，唯一的变化是事件不再投递——这正是摘除开放平台包的语义。
    """
    from common.utils import get_logger

    logger = get_logger(__name__)

    def emit_webhook_event(event: str, data: dict[str, Any]) -> None:
        logger.debug("webhook event %s dropped: contract provider package %s is disabled", event, package)

    return emit_webhook_event


def _approval_passthrough(name: str, package: str) -> Callable[..., None]:
    """审批流拦截入口的空实现：恒返回 None（= 放行），被包装的视图 / 函数原样执行。

    安全含义：摘除 approval 包 = 不再有审批拦截，``APPROVAL_REQUIRED_PATHS`` 不再生效
    ——命中清单的敏感操作直接执行，不建审批单、不校验一次性令牌。摘除审批引擎是
    部署方的显式决定，要求审批的环境不得摘除该包。
    """

    def process_approval(view: Any, request: Any) -> None:
        return None

    return process_approval


def _empty_action_specs(name: str, package: str) -> Mapping[str, Any]:
    """AI 动作声明注册表的空实现：空映射（不是空元组）——唯一消费方
    ``common/swagger/ai_meta.py`` 以 ``API_ACTION_SPECS.values()`` 迭代（类型面
    ``Mapping[str, Any]``）；空元组没有 ``.values()``，而 OpenAPI 生成对每个 operation 都会调用它。
    """
    return MappingProxyType({})


def _kernel_verify_code_exception(name: str, package: str) -> type[Exception]:
    """验证码异常的空实现 = 内核定义本体（类型同一，不是替身）。

    三个验证码异常定义在 ``common/utils/verify_code.py``（校验与限流是内核编排），
    integrations 只做同源再导出：摘除后内核照常抛出，而 mfa 的邮件 / 短信后端正是靠
    ``except`` 它们把异常转成「验证码错误」的业务回执——换成永不匹配的替身，不依赖
    integrations 的邮件验证码链路会把内核异常漏成未处理错误。
    """
    from importlib import import_module

    exception_class: type[Exception] = getattr(import_module("common.utils.verify_code"), name)
    return exception_class


def _disabled_client(name: str, package: str) -> type[Any]:
    """生成以契约名命名的客户端 / 工厂替身类（日志与回显能直接定位契约名）。"""
    return type(
        name,
        (_PackageDisabledClient,),
        {
            "__module__": __name__,
            "__doc__": f"契约 {name} 的空实现：提供方包 {package} 已被摘除，实例化或调用即抛 PackageDisabledError。",
            "_disabled_package": package,
        },
    )


def _constant(value: Any) -> Callable[[str, str], Any]:
    """空实现与被摘包 id 无关时用的常量构造器（保持表的构造器签名统一）。"""
    return lambda name, package: value


def _identity_service_contract(name: str, package: str) -> Any:
    """应用授权/配额告警的摘包回落：与 enforce_application_grant 同侧，仍走身份域实现（不触碰被摘包）。"""
    from importlib import import_module

    return getattr(import_module("identity.services"), name)


#: 提供方根包被摘除时的空实现表：契约名 → 构造器（入参为契约名与被摘包 id）。提供方根包
#: 不是内核包的契约名必须在此逐名登记并注明该形态为何安全（守护用例见 test_contract_package_disabled）。
_PACKAGE_DISABLED_PROVIDERS: dict[str, Callable[[str, str], Any]] = {
    "emit_webhook_event": _webhook_event_noop,  # 投递全程吞异常、返回值无人消费：丢弃 = 没有订阅
    "publish_api_quota_warning": _identity_service_contract,  # 配额告警实现与认证链同侧：摘包不丢告警
    "apply_grant_fields": _identity_service_contract,  # 与 enforce_application_grant 同侧：摘包仍保留字段收敛
    "apply_grant_row_scope": _identity_service_contract,  # 同上（行级收敛保持 fail-closed）
    "process_approval": _approval_passthrough,  # ApprovalRequired 以「返回 None = 放行」为协议：直通即无审批
    "API_ACTION_SPECS": _empty_action_specs,  # 消费方调 .values()：空映射 → OpenAPI 零 x-ai-action 且不抛
    "AiSdkError": _constant(_ContractAbsentError),  # 异常只在 integrations SDK 内抛出：替身内核永不抛
    "ImSdkError": _constant(_ContractAbsentError),  # 同上（企业 IM SDK 异常）
    "CodeError": _kernel_verify_code_exception,  # 定义在内核 verify_code：类型同一，mfa 的 except 仍匹配
    "CodeExpired": _kernel_verify_code_exception,  # 同上（过期分支）
    "CodeSendOverRate": _kernel_verify_code_exception,  # 同上（发送限流分支）
    "ChatCompletionsClient": _disabled_client,  # 无实现可直通：实例化即抛 PackageDisabledError
    "AsyncChatCompletionsClient": _disabled_client,  # 同上（异步对话）
    "EmbeddingClient": _disabled_client,  # 同上（向量化）
    "SMS": _disabled_client,  # 同上（短信客户端）
    "load_sms_provider": _disabled_client,  # 同上（供应商模块加载入口，调用即抛）
    "DingTalkClient": _disabled_client,  # 同上（钉钉），不被 except ImSdkError 吞掉
    "FeishuClient": _disabled_client,  # 同上（飞书）
    "WeComClient": _disabled_client,  # 同上（企业微信）
    "SMS_BACKENDS": _constant(_NoSmsBackends()),  # 真实形态是 TextChoices：零成员同读面，不可用逻辑自然降级
}


def _disabled_package_of(module: str) -> str | None:
    """提供方模块的根包是否被摘除（名单读取口唯一：``core/package/availability``）；Django
    未配置（独立运行的门禁脚本、插件自测）时没有装配可言，按无摘除处理（同 ``trust._project_dir``）。
    """
    from django.core.exceptions import ImproperlyConfigured

    from common.core.package.availability import disabled_package_of_module

    try:
        return disabled_package_of_module(module)
    except ImproperlyConfigured:
        return None


def disabled_provider_package(name: str) -> str | None:
    """契约当前是否只能解析为空实现：是则返回被摘的提供方包 id，否则返回 ``None``。

    与 ``__getattr__`` 同一判定——已有注入覆盖的契约不受摘除影响；依赖校验据此把
    「requires 指向被摘包提供的核心契约」报告为依赖未满足。
    """
    if name in _CONTRACT_OVERRIDES:
        return None
    provider = _CONTRACT_PROVIDERS.get(name)
    return None if provider is None else _disabled_package_of(provider[0])


def _build_default(name: str) -> Any:
    """构造白名单默认提供方（不读写缓存）：提供方包被摘除 → 空实现，否则导入提供方模块。"""
    provider = _CONTRACT_PROVIDERS[name]
    package = _disabled_package_of(provider[0])
    if package is not None:
        factory = _PACKAGE_DISABLED_PROVIDERS.get(name, _UnregisteredEmptyImplementation)
        return factory(name, package)
    from importlib import import_module

    return getattr(import_module(provider[0]), name)


def default_contract_provider(name: str) -> Any:
    """返回契约白名单声明的默认提供方（不经注入覆盖）。

    供插件覆盖某契约时复用内核默认实现，避免经 ``common.contracts`` 解析到自身形成递归；
    提供方包被摘除时与 ``__getattr__`` 同样返回空实现；未声明名字抛 ``AttributeError``。
    """
    if name not in _CONTRACT_PROVIDERS:
        raise AttributeError(
            f"module {__name__!r} has no contract {name!r} "
            f"(框架层契约面未声明该名字——业务能力须经 common/contracts.py 声明后消费)"
        )
    return _build_default(name)


def __getattr__(name: str) -> Any:
    """PEP 562 惰性解析：注入覆盖 → 提供方包被摘除则空实现 → 白名单默认 → 未声明名 AttributeError。

    默认值（真实实现或空实现）按白名单解析并缓存（与 ``system.services.__getattr__``
    同构）；注入覆盖查注册表返回、不写 globals 缓存；解析失败（迁移期模型不可用 /
    未声明名字）原样抛出，不在此降级——降级口径归调用方。
    """
    if name in _CONTRACT_OVERRIDES:
        return _CONTRACT_OVERRIDES[name]
    if name not in _CONTRACT_PROVIDERS:
        raise AttributeError(
            f"module {__name__!r} has no attribute {name!r} "
            f"(框架层契约面未声明该名字——业务能力须经 common/contracts.py 声明后消费)"
        )
    value = _build_default(name)
    globals()[name] = value  # 首次访问后缓存为模块属性
    return value
