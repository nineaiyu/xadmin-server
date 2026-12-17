"""通知消息注册表：消息类型注册表与后端渲染方法注册（自 notifications.py 拆分，行为不变）。

注册表是进程级单例（list / dict / 函数），``notifications.notifications`` 直接再导出
同一对象，因此既有消费方（订阅视图、post_migrate 信号、二开插件）看到的注册表、
写入顺序与导入面均不变。
"""

from typing import Any

from notifications.backends import BACKEND, all_channel_specs
from notifications.backends.specs import PLUGIN_CHANNEL_CODE_RE

# 消息类型显式注册表（替代元类隐式收集）。
# 消息子类用 @register_message 装饰后进入对应注册表；
# 结构与历史版本一致：{message_type, message_type_label, category, category_label}
SYSTEM_MESSAGE_REGISTRY: list[dict[str, Any]] = []
USER_MESSAGE_REGISTRY: list[dict[str, Any]] = []
# 兼容别名：既有消费方（notifications/views/notifications.py）沿用旧名
system_msgs = SYSTEM_MESSAGE_REGISTRY
user_msgs = USER_MESSAGE_REGISTRY

# 后端消息渲染方法注册表（新增后端不再修改 Message 基类）。
# key: BACKEND 成员（内置渠道）或合法渠道 code 字符串（插件 / 运行期自定义渠道）；
# value: Message 实例上的渲染方法名；未注册的后端回退 get_common_msg
BACKEND_MSG_RENDERERS: dict[Any, str] = {}


# 正文按 HTML 渲染的渠道（站内信前端 v-html 展示、邮件 html_message 投递）：
# 渲染收口处对正文做白名单净化。存量缺口：公告路径在 serializer 入库前已净化，
# 但通知链路（含 DB 模板覆盖渲染）从未净化——模板文本与变量值（如审批标题等
# 用户可控数据）都可能携带 <script>/on* 注入 payload，落库 MessageContent 后即成
# 存储型 XSS。SMS/IM 渠道正文是纯文本（get_text_msg 已用 html2text 剥离标签），
# 不做 HTML 净化（净化反而会把纯文本当片段转义）。
def html_message_backends() -> frozenset[str]:
    """支持 HTML 正文的渠道 code 集合（内置 + 运行期登记 + 插件，随注册动态更新）。"""
    return frozenset(spec.code for spec in all_channel_specs() if spec.html)


def _backend_key(backend: Any) -> Any:
    """渠道标识归一：内置枚举值转 BACKEND 成员；合法插件 / 自定义渠道 code 保留字符串。

    非法输入（非字符串、空串、不符合渠道 code 规则）仍抛 ``ValueError``。
    """
    try:
        return BACKEND(backend)
    except (TypeError, ValueError):
        pass
    if isinstance(backend, str) and PLUGIN_CHANNEL_CODE_RE.match(backend):
        return str(backend)
    raise ValueError(f"invalid notification backend: {backend!r}")


def register_backend_msg(backend: Any, method_name: str) -> str:
    """注册后端消息渲染方法（方法可挂在 Message 或任意消息子类上）。

    内置渠道以 ``BACKEND`` 成员为 key；插件 / 自定义渠道以合法 code 字符串为 key
    （``PluginBackend`` 是 ``str`` 子类，按值查找一致）。
    """
    BACKEND_MSG_RENDERERS[_backend_key(backend)] = method_name
    return method_name
