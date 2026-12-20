from typing import Any

from django.conf import settings

from common.core.package.availability import is_package_enabled
from common.utils import get_logger

logger = get_logger(__name__)

# 未绑定账号用户的可观测上限：日志只列前 N 个用户名，避免全站广播时刷屏
UNBOUND_LOG_LIMIT = 10


def log_unbound_users(backend_name: Any, requirement: Any, unbound_users: Any) -> None:
    """记录「未绑定接收账号而被跳过」的用户。

    渠道可达性可观测：排查"为什么没收到"时，先看这里是否过滤掉了未绑定账号的用户。
    必须用 warning——默认 LOG_LEVEL=WARNING，debug/info 在生产日志里不可见（等于没有线索）；
    一次发送只聚合成一行，用户名按上限截断，批量通知不刷屏。
    """
    names = [user.username for user in unbound_users[:UNBOUND_LOG_LIMIT]]
    if len(unbound_users) > UNBOUND_LOG_LIMIT:
        names.append(f"...(+{len(unbound_users) - UNBOUND_LOG_LIMIT})")
    logger.warning(
        "Notification backend %s skip %s user(s) without %s: %s",
        backend_name,
        len(unbound_users),
        requirement,
        ", ".join(names),
    )


class BackendBase:
    # User 表中的字段（子类必须设置；未设置时按空名回落，取号为空即视为未绑定）
    account_field: str = ""

    # Django setting 中的字段名（子类必须设置；未设置时 is_enable 回落 False）
    is_enable_field_in_settings: str = ""
    #: 渠道投递依赖外部服务适配器包（integrations）时置 True：包被摘除则渠道恒不可用，
    #: 按既有「未配置」口径从订阅矩阵与发送链路剔除，不触碰被摘除的 SDK 客户端
    requires_integrations: bool = False

    def get_accounts(self, users: Any) -> Any:
        accounts = []
        unbound_users = []
        account_user_mapper = {}

        for user in users:
            account = getattr(user, self.account_field, None)
            if account:
                account_user_mapper[account] = user
                accounts.append(account)
            else:
                unbound_users.append(user)
        if unbound_users:
            log_unbound_users(type(self).__name__, f"{self.account_field} bound", unbound_users)
        return accounts, unbound_users, account_user_mapper

    @classmethod
    def get_account(cls, user: Any) -> Any:
        return getattr(user, cls.account_field)

    @classmethod
    def is_enable(cls) -> Any:
        if cls.requires_integrations and not is_package_enabled("integrations"):
            return False
        # 渠道开关未在 settings 暴露时按禁用处理，避免发送链路 AttributeError
        return bool(getattr(settings, cls.is_enable_field_in_settings, False))
