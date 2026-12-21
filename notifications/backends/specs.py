#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""通知渠道注册表：渠道元数据的唯一声明处。

新增渠道 = 在 ``CHANNEL_SPECS`` 加一条 + 在 ``backends/<module>.py`` 暴露模块级
``backend``；客户端加载、渲染方法注册、HTML 净化名单均由此派生，不再分别维护。

渠道元数据统一由标准扩展点 ``core.notification.channel`` 承载：内置渠道、运行期
``register_channel_spec`` / ``register_channel_provider`` 登记以宿主托管贡献
（``xadmin.host.notifications.channel.<origin>.<code>``）写入，插件渠道直接贡献标准点，
由 ``all_channel_specs()`` 实时合并消费。
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from common.core.plugin.extension_points import get_extension_registry
from common.core.plugin.host_contributions import (
    HOST_ORIGIN_BUILTIN,
    HOST_ORIGIN_RUNTIME,
    host_contribution_id,
    host_contribution_origin,
    host_contributions,
    is_host_contribution,
)
from common.core.plugin.spi_conflicts import (
    POLICY_CAPABILITY_FIRST,
    POLICY_STRICT,
    SOURCE_EXTENSION,
    SpiCandidate,
    resolve_spi_conflict,
)
from common.core.plugin.standard_points import (
    NOTIFICATION_CHANNEL_POINT,
    register_standard_point_builtin_installer,
)
from common.utils import get_logger

logger = get_logger(__name__)

#: 插件渠道 code 合法形态（小写字母开头，仅小写字母 / 数字 / 下划线）
PLUGIN_CHANNEL_CODE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
#: 插件渠道缺省渲染方法 / 渲染方法缺失时的回退方法
PLUGIN_CHANNEL_DEFAULT_RENDERER = "get_text_msg"
PLUGIN_CHANNEL_FALLBACK_RENDERER = "get_common_msg"
#: 宿主托管渠道贡献的领域标识（贡献 id 中间段）
HOST_CHANNEL_DOMAIN = "notifications.channel"
#: 宿主托管渠道贡献的 metadata.kind
HOST_CHANNEL_KIND = "notification.channel"


@dataclass(frozen=True)
class ChannelSpec:
    """单个通知渠道的静态元数据。

    ``code`` 内置渠道对应 ``BACKEND`` 枚举值；插件渠道为扩展点声明的 code；运行期自定义
    渠道为符合 ``PLUGIN_CHANNEL_CODE_RE`` 的非枚举 code；``module`` 为
    ``notifications/backends/`` 下的模块名（插件 / 运行期自定义渠道可留空串）；``renderer``
    是 ``Message`` 上的正文渲染方法名；``html`` 标记正文按 HTML 处理（渲染收口做白名单净化）；
    ``account_field`` / ``enable_setting`` 用于与渠道客户端类声明做一致性校验；
    ``user_selectable`` 标记个人订阅页能否勾选——站点级渠道（webhook 等，管理员统一
    配置端点）只在系统订阅页管理，个人自选会把通知转发到管理员端点，属越权外发面；
    ``label`` 为展示名（插件渠道由扩展点声明，内置渠道留空沿用 ``BACKEND.label``）；
    ``plugin`` 标记该 spec 是否由插件扩展点贡献（运行期 ``register_channel_spec`` 登记的自定义
    渠道为 False）。
    """

    code: str
    module: str
    renderer: str
    html: bool = False
    account_field: str = ""
    enable_setting: str = ""
    user_selectable: bool = True
    label: str = ""
    plugin: bool = False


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


def _noop_channel_provider(notice: Any = None, context: Any = None) -> None:
    """宿主渠道规格贡献的可调用占位提供方（规格条目本身不由扩展点投递）。"""
    return None


def _host_spec_metadata(spec: ChannelSpec, origin: str) -> dict[str, Any]:
    """宿主托管渠道规格贡献的 JSON 友好 metadata（消费侧据此还原 ChannelSpec）。"""
    return {
        "kind": HOST_CHANNEL_KIND,
        "origin": origin,
        "code": spec.code,
        "module": spec.module,
        "renderer": spec.renderer,
        "html": bool(spec.html),
        "account_field": spec.account_field,
        "enable_setting": spec.enable_setting,
        "user_selectable": bool(spec.user_selectable),
        "label": spec.label,
        "plugin": bool(spec.plugin),
    }


def _host_spec_from_contribution(contribution: Any) -> ChannelSpec:
    meta = contribution.metadata or {}
    return ChannelSpec(
        code=str(meta.get("code") or ""),
        module=str(meta.get("module") or ""),
        renderer=str(meta.get("renderer") or PLUGIN_CHANNEL_DEFAULT_RENDERER),
        html=bool(meta.get("html", False)),
        account_field=str(meta.get("account_field") or ""),
        enable_setting=str(meta.get("enable_setting") or ""),
        user_selectable=bool(meta.get("user_selectable", True)),
        label=str(meta.get("label") or ""),
        plugin=bool(meta.get("plugin", False)),
    )


def _host_channel_entries(origin: str | None = None) -> list[tuple[str, Any]]:
    """宿主托管渠道贡献（内置 / 运行期规格与 provider 贡献，按注册顺序）。"""
    origins = (origin,) if origin is not None else None
    return [
        (item_origin, contribution)
        for item_origin, contribution in host_contributions(
            get_extension_registry().list_contributions(NOTIFICATION_CHANNEL_POINT), origins
        )
        if (contribution.metadata or {}).get("kind") == HOST_CHANNEL_KIND
    ]


def _host_channel_spec_for(code: str, origin: str | None = None) -> Any | None:
    """按 code 取宿主托管渠道规格贡献（未登记返回 None）。"""
    for _item_origin, contribution in _host_channel_entries(origin):
        if str((contribution.metadata or {}).get("code") or "") == code:
            return contribution
    return None


def _host_channel_specs() -> list[ChannelSpec]:
    """宿主托管渠道规格（内置在前、运行期自定义在后，按贡献注册顺序）。"""
    return [_host_spec_from_contribution(contribution) for _origin, contribution in _host_channel_entries()]


#: 内置渠道登记为标准点内置贡献（reset_extension_points 保留）
def _install_builtin_channel_specs() -> None:
    registry = get_extension_registry()
    for spec in CHANNEL_SPECS:
        registry.register(
            NOTIFICATION_CHANNEL_POINT,
            host_contribution_id(HOST_CHANNEL_DOMAIN, HOST_ORIGIN_BUILTIN, spec.code),
            _noop_channel_provider,
            package="notifications",
            metadata=_host_spec_metadata(spec, HOST_ORIGIN_BUILTIN),
            replace=True,
        )


_install_builtin_channel_specs()
register_standard_point_builtin_installer(_install_builtin_channel_specs)


def _renderer_exists(renderer: str) -> bool:
    """渲染方法是否存在于 ``Message``（惰性导入避免与通知模块成环）。"""
    from notifications.notifications import Message

    return hasattr(Message, renderer)


def _build_plugin_channel_spec(contribution: Any) -> ChannelSpec | None:
    """把 ``core.notification.channel`` 贡献转换为 ChannelSpec（非法 / 冲突返回 None 并告警）。"""
    meta = contribution.metadata or {}
    code = meta.get("code")
    if not isinstance(code, str) or not PLUGIN_CHANNEL_CODE_RE.match(code):
        logger.warning(
            "plugin notification channel %s declares invalid code %r, skip it",
            contribution.contribution_id,
            code,
        )
        return None
    if _host_channel_spec_for(code) is not None:
        logger.warning(
            "plugin notification channel code %r conflicts with existing channel (cid=%s), skip it",
            code,
            contribution.contribution_id,
        )
        return None
    renderer = meta.get("renderer") or PLUGIN_CHANNEL_DEFAULT_RENDERER
    if not isinstance(renderer, str) or not _renderer_exists(renderer):
        logger.warning(
            "plugin notification channel %s declares missing renderer %r, fallback to %s",
            code,
            renderer,
            PLUGIN_CHANNEL_FALLBACK_RENDERER,
        )
        renderer = PLUGIN_CHANNEL_FALLBACK_RENDERER
    label = meta.get("label")
    user_selectable = meta.get("user_selectable")
    return ChannelSpec(
        code=code,
        module="",
        renderer=renderer,
        html=bool(meta.get("html", False)),
        account_field=str(meta.get("account_field") or ""),
        enable_setting=str(meta.get("enable_setting") or ""),
        user_selectable=True if user_selectable is None else bool(user_selectable),
        label=str(label) if label else code,
        plugin=True,
    )


def _plugin_channel_entries() -> tuple[tuple[ChannelSpec, Any], ...]:
    """实时读取扩展点贡献并规整为 ``(spec, contribution)`` 列表（按优先级降序，去重）。"""
    try:
        contributions = get_extension_registry().list_contributions(NOTIFICATION_CHANNEL_POINT)
    except Exception:  # noqa: BLE001 扩展点不可用时按无插件渠道处理，不影响内置渠道
        logger.warning("notification channel extension point unavailable, ignored", exc_info=True)
        return ()
    entries: list[tuple[ChannelSpec, Any]] = []
    accepted: list[SpiCandidate] = []
    for contribution in contributions:
        if is_host_contribution(contribution):
            continue  # 宿主托管规格（内置 / 运行期），不是插件贡献
        spec = _build_plugin_channel_spec(contribution)
        if spec is None:
            continue
        candidate = SpiCandidate(
            key=spec.code,
            source=SOURCE_EXTENSION,
            priority=int(contribution.priority or 0),
            package=contribution.package,
            contribution_id=contribution.contribution_id,
        )
        decision = resolve_spi_conflict(candidate, accepted, policy=POLICY_CAPABILITY_FIRST)
        if not decision.accepted:
            logger.warning(
                "duplicate plugin notification channel code %r (cid=%s), skip it",
                spec.code,
                contribution.contribution_id,
            )
            continue
        accepted.append(candidate)
        entries.append((spec, contribution))
    return tuple(entries)


def plugin_channel_contributions() -> tuple[ChannelSpec, ...]:
    """扩展点 ``core.notification.channel`` 贡献的插件渠道 spec（实时读取，卸载即生效）。"""
    return tuple(spec for spec, _contribution in _plugin_channel_entries())


def plugin_channel_contribution(code: str) -> Any | None:
    """按渠道 code 取当前生效的扩展点贡献（未登记 / 已卸载返回 None）。"""
    target = str(code or "")
    for spec, contribution in _plugin_channel_entries():
        if spec.code == target:
            return contribution
    return None


def all_channel_specs() -> tuple[ChannelSpec, ...]:
    """内置 + 运行期登记 + 扩展点贡献的全部渠道 spec（消费侧统一入口，勿直接遍历 CHANNEL_SPECS）。"""
    specs = _host_channel_specs()
    existing = [SpiCandidate(key=spec.code, source="host", package="notifications") for spec in specs]
    extras: list[ChannelSpec] = []
    for spec in plugin_channel_contributions():
        decision = resolve_spi_conflict(
            SpiCandidate(key=spec.code, source=SOURCE_EXTENSION, package="plugin"),
            existing,
            policy=POLICY_CAPABILITY_FIRST,
        )
        if not decision.accepted:
            logger.warning("plugin notification channel code %r conflicts with registered channel, skip it", spec.code)
            continue
        existing.append(SpiCandidate(key=spec.code, source=SOURCE_EXTENSION, package="plugin"))
        extras.append(spec)
    if not extras:
        return tuple(specs)
    return tuple(specs + extras)


def channel_spec_by_code(code: str) -> ChannelSpec | None:
    """按渠道 code 取渠道 spec（内置 + 运行期 + 插件）；未登记返回 None。"""
    target = str(code or "")
    for spec in all_channel_specs():
        if spec.code == target:
            return spec
    return None


def register_channel_spec(spec: "ChannelSpec") -> "ChannelSpec":
    """登记渠道 spec（二开渠道扩展点）：与内置/已登记/插件渠道 code 冲突 fail-fast。

    内置枚举渠道的 ``code`` 保持原有语义（必须已存在于 :class:`BACKEND` 枚举，渠道枚举是
    序列化契约，运行期不扩枚举）；非枚举 ``code`` 为运行期自定义渠道，必须匹配
    ``PLUGIN_CHANNEL_CODE_RE``（小写字母开头，仅小写字母 / 数字 / 下划线），非法 code
    抛 ``ValueError``。渲染方法接线由 ``notifications.registry.register_channel`` 一并
    完成，本函数只管 spec 清单（订阅页渠道列表 / 净化与 HTML 名单等消费面）。
    """
    from notifications.backends import BACKEND  # 延迟导入：枚举定义在包 __init__（避免循环）

    code = getattr(spec, "code", None)
    if not isinstance(code, str):
        raise ValueError(f"channel spec code {code!r} is invalid (must be a string)")
    if code not in BACKEND.values and not PLUGIN_CHANNEL_CODE_RE.match(code):
        raise ValueError(f"channel spec code {code!r} is invalid (must match {PLUGIN_CHANNEL_CODE_RE.pattern})")
    existing: list[SpiCandidate] = []
    if _host_channel_spec_for(code) is not None:
        existing.append(SpiCandidate(key=code, source="host", package="notifications"))
    contribution = plugin_channel_contribution(code)
    if contribution is not None:
        existing.append(
            SpiCandidate(
                key=code,
                source=SOURCE_EXTENSION,
                priority=int(getattr(contribution, "priority", 0) or 0),
                package=getattr(contribution, "package", ""),
                contribution_id=getattr(contribution, "contribution_id", ""),
            )
        )
    decision = resolve_spi_conflict(
        SpiCandidate(key=code, source="host", package="notifications"),
        existing,
        policy=POLICY_STRICT,
    )
    if not decision.accepted:
        raise ValueError(f"channel spec code {code!r} already declared")
    registry = get_extension_registry()
    registry.register(
        NOTIFICATION_CHANNEL_POINT,
        host_contribution_id(HOST_CHANNEL_DOMAIN, HOST_ORIGIN_RUNTIME, code),
        _noop_channel_provider,
        package="notifications",
        metadata=_host_spec_metadata(spec, HOST_ORIGIN_RUNTIME),
    )
    return spec


def register_channel_provider(code: str, provider: Callable[..., Any]) -> Callable[..., Any]:
    """登记运行期渠道投递 provider（与 ``register_channel(spec, provider=...)`` 配套）。

    仅接受已登记的非内置渠道：内置渠道由各自客户端投递、插件渠道由扩展点投递；``code``
    非法 / 未登记 / 内置，provider 不可调用，或同一渠道重复登记 provider 均 fail-fast。
    """
    if not isinstance(code, str) or not PLUGIN_CHANNEL_CODE_RE.match(code):
        raise ValueError(
            f"runtime channel provider code {code!r} is invalid (must match {PLUGIN_CHANNEL_CODE_RE.pattern})"
        )
    if code in SPEC_BY_CODE:
        raise ValueError(f"channel {code!r} is builtin and does not accept a runtime provider")
    host_contribution = _host_channel_spec_for(code, origin=HOST_ORIGIN_RUNTIME)
    if host_contribution is None:
        plugin_contribution = plugin_channel_contribution(code)
        if plugin_contribution is not None:
            decision = resolve_spi_conflict(
                SpiCandidate(key=code, source="host"),
                [
                    SpiCandidate(
                        key=code,
                        source=SOURCE_EXTENSION,
                        priority=int(getattr(plugin_contribution, "priority", 0) or 0),
                        contribution_id=getattr(plugin_contribution, "contribution_id", ""),
                    )
                ],
                policy=POLICY_STRICT,
            )
            if not decision.accepted:
                raise ValueError(
                    f"channel {code!r} is contributed by plugin extension point, runtime provider is not supported"
                )
        raise ValueError(f"channel {code!r} is not registered (register its spec first)")
    if not callable(provider):
        raise ValueError(f"channel provider for {code!r} must be callable, got {provider!r}")
    if bool((host_contribution.metadata or {}).get("has_provider")):
        raise ValueError(f"runtime provider for channel {code!r} already declared")
    metadata = {**(host_contribution.metadata or {}), "has_provider": True}
    registry = get_extension_registry()
    registry.register(
        NOTIFICATION_CHANNEL_POINT,
        host_contribution.contribution_id,
        provider,
        package="notifications",
        metadata=metadata,
        replace=True,
    )
    return provider


def channel_provider(code: str) -> Callable[..., Any] | None:
    """按渠道 code 取运行期登记的投递 provider（未登记返回 None）。"""
    contribution = _host_channel_spec_for(str(code or ""), origin=HOST_ORIGIN_RUNTIME)
    if contribution is None or not bool((contribution.metadata or {}).get("has_provider")):
        return None
    provider = contribution.provider
    return provider if callable(provider) else None


def reset_channel_specs() -> None:
    """丢弃运行期登记的渠道 spec、投递 provider 与渲染映射（测试隔离用；内置清单与插件贡献不受影响）。"""
    registry = get_extension_registry()
    for contribution in list(registry.list_contributions(NOTIFICATION_CHANNEL_POINT)):
        if host_contribution_origin(contribution) == HOST_ORIGIN_RUNTIME:
            registry.unregister(NOTIFICATION_CHANNEL_POINT, contribution.contribution_id)
    from notifications.message_registry import BACKEND_MSG_RENDERERS

    for key in [item for item in BACKEND_MSG_RENDERERS if str(item) not in SPEC_BY_CODE]:
        BACKEND_MSG_RENDERERS.pop(key, None)


SPEC_BY_CODE = {spec.code: spec for spec in CHANNEL_SPECS}

__all__ = [
    "CHANNEL_SPECS",
    "HOST_CHANNEL_DOMAIN",
    "PLUGIN_CHANNEL_CODE_RE",
    "PLUGIN_CHANNEL_DEFAULT_RENDERER",
    "PLUGIN_CHANNEL_FALLBACK_RENDERER",
    "SPEC_BY_CODE",
    "ChannelSpec",
    "all_channel_specs",
    "channel_provider",
    "channel_spec_by_code",
    "plugin_channel_contribution",
    "plugin_channel_contributions",
    "register_channel_provider",
    "register_channel_spec",
    "reset_channel_specs",
]
