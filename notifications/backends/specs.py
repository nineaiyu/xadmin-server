#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""通知渠道注册表：渠道元数据的唯一声明处。

新增渠道 = 在 ``CHANNEL_SPECS`` 加一条 + 在 ``backends/<module>.py`` 暴露模块级
``backend``；客户端加载、渲染方法注册、HTML 净化名单均由此派生，不再分别维护。

渠道 spec 统一登记进内核能力注册表（``notifications.channel.<code>``）：
内置渠道为内置能力，运行期 ``register_channel_spec`` 登记为运行期扩展能力。
"""

from dataclasses import dataclass

from common.core.capability import (
    get_capability_record,
    list_capabilities,
    register_builtin_capability,
    register_capability,
    reset_capabilities,
)


@dataclass(frozen=True)
class ChannelSpec:
    """单个通知渠道的静态元数据。

    ``code`` 对应 ``BACKEND`` 枚举值；``module`` 为 ``notifications/backends/`` 下的
    模块名；``renderer`` 是 ``Message`` 上的正文渲染方法名；``html`` 标记正文按
    HTML 处理（渲染收口做白名单净化）；``account_field`` / ``enable_setting`` 用于
    与渠道客户端类声明做一致性校验；``user_selectable`` 标记个人订阅页能否勾选——
    站点级渠道（webhook 等，管理员统一配置端点）只在系统订阅页管理，个人自选会把
    自己的通知转发到管理员端点，属越权外发面。
    """

    code: str
    module: str
    renderer: str
    html: bool = False
    account_field: str = ""
    enable_setting: str = ""
    user_selectable: bool = True


CHANNEL_SPECS = (
    ChannelSpec(
        code="email",
        module="email",
        renderer="get_email_msg",
        html=True,
        account_field="email",
        enable_setting="EMAIL_ENABLED",
    ),
    ChannelSpec(
        code="site_msg",
        module="site_msg",
        renderer="get_site_msg_msg",
        html=True,
        account_field="id",
    ),
    ChannelSpec(
        code="sms",
        module="sms",
        renderer="get_sms_msg",
        account_field="phone",
        enable_setting="SMS_ENABLED",
    ),
    # IM 渠道收件账号来自 UserOAuthBinding，不在 User 表上，account_field 留空
    ChannelSpec(
        code="dingtalk",
        module="dingtalk",
        renderer="get_text_msg",
        enable_setting="DINGTALK_ENABLED",
    ),
    ChannelSpec(
        code="wecom",
        module="wecom",
        renderer="get_text_msg",
        enable_setting="WECOM_ENABLED",
    ),
    ChannelSpec(
        code="feishu",
        module="feishu",
        renderer="get_text_msg",
        enable_setting="FEISHU_ENABLED",
    ),
    # 站点级转发渠道：无逐用户绑定（消息与目标用户整体出站），account_field 留空；
    # 端点与密钥由管理员统一配置，个人订阅页不得勾选（避免个人通知被转发到站点端点）
    ChannelSpec(
        code="webhook",
        module="webhook",
        renderer="get_text_msg",
        enable_setting="WEBHOOK_ENABLED",
        user_selectable=False,
    ),
)

#: 渠道 spec 在统一能力注册表中的命名前缀
CHANNEL_CAPABILITY_PREFIX = "notifications.channel."


def channel_capability_name(code: str) -> str:
    """渠道 code 对应的能力名（``notifications.channel.<code>``）。"""
    return f"{CHANNEL_CAPABILITY_PREFIX}{code}"


#: 内置渠道登记为内核内置能力（reset_capabilities 保留；运行期扩展为覆盖/新增）
for _spec in CHANNEL_SPECS:
    register_builtin_capability(
        channel_capability_name(_spec.code),
        _spec,
        version="1",
        package="notifications",
        metadata={"kind": "notification.channel", "code": _spec.code},
    )


def all_channel_specs() -> tuple[ChannelSpec, ...]:
    """内置 + 运行期登记的全部渠道 spec（消费侧统一入口，勿直接遍历 CHANNEL_SPECS）。"""
    records = list_capabilities(prefix=CHANNEL_CAPABILITY_PREFIX)
    return tuple(record.provider for record in records.values() if isinstance(record.provider, ChannelSpec))


def register_channel_spec(spec: "ChannelSpec") -> "ChannelSpec":
    """登记渠道 spec（二开渠道扩展点）：与内置/既有扩展 code 冲突 fail-fast。

    约束：``code`` 必须已存在于 :class:`BACKEND` 枚举（渠道枚举是序列化契约，
    运行期不扩枚举）；渲染方法接线由 ``notifications.registry.register_channel``
    一并完成，本函数只管 spec 清单（订阅页渠道列表 / 净化与 HTML 名单等消费面）。
    """
    from notifications.backends import BACKEND  # 延迟导入：枚举定义在包 __init__（避免循环）

    if spec.code not in BACKEND.values:
        raise ValueError(f"channel spec code {spec.code!r} not in BACKEND enum")
    name = channel_capability_name(spec.code)
    if get_capability_record(name) is not None:
        raise ValueError(f"channel spec code {spec.code!r} already declared")
    register_capability(
        name,
        spec,
        version="1",
        package="notifications",
        metadata={"kind": "notification.channel", "code": spec.code},
    )
    return spec


def reset_channel_specs() -> None:
    """丢弃运行期登记的渠道 spec（测试隔离用；内置清单与内置能力不受影响）。"""
    reset_capabilities(prefix=CHANNEL_CAPABILITY_PREFIX)


SPEC_BY_CODE = {spec.code: spec for spec in CHANNEL_SPECS}

__all__ = [
    "CHANNEL_CAPABILITY_PREFIX",
    "CHANNEL_SPECS",
    "SPEC_BY_CODE",
    "ChannelSpec",
    "all_channel_specs",
    "channel_capability_name",
    "register_channel_spec",
    "reset_channel_specs",
]
