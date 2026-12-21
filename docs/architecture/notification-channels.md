# 通知渠道体系（notifications）

> 通知发送的渠道抽象：新增一个渠道只需「一个模块文件 + 一行渲染注册」，无需改动发送管线。
> 本文对应 `notifications/backends/` 与 `notifications/notifications.py`，配置项见 `server/conf/`（默认值）与 `server/settings/setting.py`（映射）。

## 一、渠道模型（三件套）

| 组成 | 位置 | 职责 |
|------|------|------|
| `BACKEND` 枚举 | `notifications/backends/__init__.py` | 渠道清单（email / site_msg / sms / dingtalk / wecom / feishu，ADR-019）；`client` 按名取渠道实现；`filter_enable_backends` 过滤可用渠道 |
| 渠道实现模块 | `notifications/backends/<name>.py` | 暴露模块级 `backend = XxxBackend`（`BackendBase` 子类）；约定式自动加载，**加载失败只告警跳过，不阻断启动** |
| 渲染方法注册 | `notifications/notifications.py` 的 `register_backend_msg` | 声明该渠道消费哪份消息文案（`get_email_msg` / `get_sms_msg` …）；未注册的渠道回退 `get_common_msg` |

## 二、新增一个渠道（示例：企业微信机器人）

```python
# notifications/backends/wecom.py
from .base import BackendBase


class Wecom(BackendBase):
    account_field = "wecom_id"  # User 上对应的接收账号字段
    is_enable_field_in_settings = "WECOM_ENABLED"  # 渠道总开关（settings 名）

    def send_msg(self, users, message, subject="", **kwargs):
        accounts, unbound, __ = self.get_accounts(users)  # 未绑定账号的用户自动跳过
        if not accounts:
            return
        ...  # 调用渠道 SDK


backend = Wecom  # 约定：模块级 backend 变量
```

再补三处登记：

1. `notifications/backends/__init__.py` 的 `BACKEND` 枚举加一行 `WECOM = "wecom", _("WeCom")`；
2. `server/conf/defaults.py` 加默认值（如 `"WECOM_ENABLED": False`）、`server/settings/setting.py` 暴露到 Django settings；
3. 消息文案特殊时，在 `notifications/notifications.py` 加 `register_backend_msg(BACKEND.WECOM, "get_wecom_msg")`
   （渠道文案无特殊要求可不注册，自动回退 `get_common_msg`）。

## 三、渠道可达性（两层过滤）

| 层 | 判定 | 失效行为 |
|----|------|----------|
| 渠道级 `is_enable` | `BackendBase` 读 `settings.<is_enable_field_in_settings>`；开关缺失按禁用兜底 | 渠道不进入发送映射（`get_backend_msg_mapper` / `filter_enable_backends` 均跳过） |
| 用户级 `get_accounts` | 按 `account_field` 把接收人拆成「已绑定 / 未绑定」 | 未绑定用户跳过并发 warning 日志（含用户名，排查"为什么没收到"先看这里） |

存量订阅数据里的已下线渠道（如 dingtalk）：`BACKEND(...)` 抛 `ValueError` 的取值会**告警跳过**，不会打断发布链路。

## 四、短信通知模板（SMS 渠道）

短信服务商只接受预审批模板，正文以「通知模板 + 单变量」发送：

| 配置项 | 默认 | 说明 |
|--------|------|------|
| `SMS_ENABLED` | `False` | 渠道总开关 |
| `SMS_NOTIFY_SIGN_NAME` | `""` | 通知短信签名；与模板 code 任一为空则渠道自动降级为不可用 |
| `SMS_NOTIFY_TEMPLATE_CODE` | `""` | 通知短信模板（模板需含单变量，变量名见下一项） |
| `SMS_NOTIFY_TEMPLATE_PARAM_KEY` | `content` | 模板变量名（正文填入该变量） |
| `SMS_BACKEND` | `alibaba` | 短信服务商（`integrations/sdk/sms/`，验证码与通知共用） |

降级语义：开关开启但模板未配置 → `SMS.is_enable()` 返回 `False`，发送链路静默跳过短信渠道，不影响邮件/站内信。

## 五、企业 IM 渠道（钉钉 / 企业微信 / 飞书，ADR-019）

三渠道收件账号**不落用户字段**：来自用户经对应 flavor provider 扫码登录留下的
`UserOAuthBinding`（provider key 自由命名，按 flavor 归集）。钉钉发送前按
`user/getbyunionid` 换 userid（缓存）；从未经该 IM 登录的用户不可达该渠道
（warning 日志口径，含用户名）。凭据与开关走 Setting（category=notify_im，secret 值级加密），
管理页在「通知渠道」按渠道拆为邮件 / 钉钉 / 企业微信 / 飞书 / Webhook 页签（后端按
`?channel=` 收敛字段，非密文凭据必填、密文不回显故可选；测试按钮只测本渠道，
未启用/未测通按失败反馈）；`is_enable` = 开关 AND 凭据齐全（SMS 同款降级语义），
token/userid 缓存按凭据摘要隔离（改密换 key）。SDK 收口 `integrations/sdk/im/`，与
`integrations/sdk/sms` 对称。

## 六、排错指引

- **没收到邮件/短信**：确认订阅 `receive_backends` 含该渠道 → 渠道级开关 → 用户级 `account_field` 是否绑定（warning 日志 `skip N user(s) without ...`）；
- **订阅页渠道列表**：`/api/notifications/` 的 backends 接口只下发 `is_enable` 为真的渠道（`notifications/views/notifications.py`）;
- **发送异常不外抛**：`Message.send_msg` 对单渠道异常打印堆栈并继续其他渠道（`NotImplementedError` 直接跳过）。

## 七、运行期扩展边界（插件渠道）

`register_channel` / `register_channel_spec` 支持内置 `BACKEND` 枚举 code 与符合
`PLUGIN_CHANNEL_CODE_RE`（`^[a-z][a-z0-9_]*$`）的非枚举自定义 code（不扩 `BACKEND` 枚举，冲突 /
重复 fail-fast，非法 code 抛 `ValueError`）；自定义渠道以宿主托管贡献（`xadmin.host.notifications.channel.runtime.<code>`）登记到标准扩展点 `core.notification.channel`，
`resolve_backend` / `all_backend_codes` / `html_message_backends` / 报表渠道清单均纳入。
**运行期 provider**：`register_channel(spec, provider=...)` 或 `register_channel_provider(code, provider)`
（仅非内置且已登记渠道，重复 / 非法 fail-fast；`reset_channel_specs()` 同步清理）提供
`provider(notice, context=None)` 投递实现，`notice={"users", "message_type", "msg", "code"}`、
`context={"code", "message_type", "contribution_id": "runtime"}`；投递解析顺序为
`core.notification.channel` 扩展点贡献优先 → 运行期 provider → 均无时告警跳过（不抛 500）；
provider 异常由调用方（`Message.send_msg` / 报表 `_deliver_im`）按单渠道隔离记录，不影响其他渠道。
运行期注册表为进程级内存态（多进程 / 重启需各自重新注册）；内置全新渠道随宿主提交的路径不变
（`BACKEND` 枚举 + `CHANNEL_SPECS` + 客户端加载）。
**报表渠道元数据**：`GET /api/dataset/reports/choices` 的 `choices_dict` 含 `notify_channels`、
`im_notify_channels`（内置 IM 三渠道 + 非内置 `user_selectable=True` 且非 `email` 渠道）与
`notify_channel_labels`（内置取 `BACKEND.label`，插件 / 运行期取 `ChannelSpec.label`，缺失回退 code）；
前端报表表单 / 投递计划弹窗优先用内置 i18n 文案，其次消费服务端 label，未知 code 原样回显；
出站配置页（`SettingChannel`）仍只覆盖内置渠道。

守护：`tests/unit/common/test_registry_primitives.py::TestNotificationChannelRegistration` 与
`tests/unit/notifications/test_runtime_channel_registration.py` 覆盖「自定义 code 成功 / 非法 code / 重复冲突 /
缺渲染方法 fail-fast / provider 投递与异常隔离 / 消费面与报表渠道联动」。
