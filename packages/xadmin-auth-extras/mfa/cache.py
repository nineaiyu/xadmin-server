#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : cache
import hashlib
import time
from typing import Any

from django.conf import settings
from django.core.cache import cache

from mfa.const import CONFIRM_TYPE_LEVEL, CONFIRM_TYPE_TTL_SETTING


def _cache_prefix(name: str, default: str) -> str:
    prefix: str = settings.CACHE_KEY_TEMPLATE.get(name, default)
    return prefix


class UserConfirmStateCache:
    """敏感操作二次确认状态缓存

    项目使用 JWT 认证（无 session），验证通过后的确认状态存入 Redis：
    {'level': 确认级别, 'type': 确认类型, 'method': 验证方式, 'time': 确认时间}
    有效期按确认类型对应的 settings TTL 计算，高级别确认可满足低级别要求。
    """

    def __init__(self, user: Any) -> None:
        self.user = user
        self.cache_key = f"{_cache_prefix('mfa_confirm_state_key', 'mfa_confirm_state')}_{user.pk}"

    def get(self) -> Any:
        return cache.get(self.cache_key)

    def set(self, confirm_type: str, method: str) -> None:
        cache.set(
            self.cache_key,
            {
                "level": CONFIRM_TYPE_LEVEL[confirm_type],
                "type": confirm_type,
                "method": method,
                "time": time.time(),
            },
            int(getattr(settings, CONFIRM_TYPE_TTL_SETTING[confirm_type])),
        )

    def clear(self) -> None:
        cache.delete(self.cache_key)

    def is_valid_for(self, confirm_type: str) -> bool:
        """当前确认状态是否满足指定验证类型（级别足够且未过有效期）

        TTL 双重判定是有意的保守语义：Redis 键 TTL 是硬上界（写入时按当时配置
        计算），time.time 二次判定按**当前**配置收紧——配置调小立即生效、调大
        只对新确认生效（旧状态最多活到写入时的 Redis TTL）。缓存结构缺键
        （旧版本数据 / 损坏）按不满足处理，不抛 KeyError。
        """
        state = self.get()
        # 非 dict 的缓存值（旧版本 / 外部误写）按不满足处理：与 views._state_expire_at
        # 的 isinstance 防御同口径，避免 .get 抛 AttributeError 变成 500
        if not isinstance(state, dict):
            return False
        if state.get("level", 0) < CONFIRM_TYPE_LEVEL[confirm_type]:
            return False
        state_type = state.get("type")
        if state_type not in CONFIRM_TYPE_TTL_SETTING:
            return False
        ttl = int(getattr(settings, CONFIRM_TYPE_TTL_SETTING[state_type]))
        return bool(time.time() - state.get("time", 0) <= ttl)


class OtpBindCache:
    """OTP 绑定候选密钥缓存（二次验证通过前不入库，防止未验证的密钥污染账号）"""

    TIMEOUT = 10 * 60

    def __init__(self, user: Any) -> None:
        self.user = user
        self.cache_key = f"{_cache_prefix('mfa_otp_bind_key', 'mfa_otp_bind')}_{user.pk}"

    def get_secret(self) -> Any:
        return cache.get(self.cache_key)

    def set_secret(self, secret: str) -> None:
        cache.set(self.cache_key, secret, self.TIMEOUT)

    def clear(self) -> None:
        cache.delete(self.cache_key)


class UsedOtpCodeCache:
    """OTP 防重放缓存：同一动态码在有效窗口内只允许使用一次"""

    #: TOTP 周期（秒）与占位有效期下限（默认窗口下的取值）
    OTP_PERIOD = 30
    MIN_TIMEOUT = 90

    def __init__(self, user: Any, code: Any) -> None:
        code_md5 = hashlib.md5(str(code).encode()).hexdigest()
        self.cache_key = f"{_cache_prefix('mfa_otp_used_key', 'mfa_otp_used')}_{user.pk}_{code_md5}"
        self.timeout = self._resolve_timeout()

    @classmethod
    def _resolve_timeout(cls) -> int:
        """占位有效期须覆盖动态码的真实可接受区间。

        TOTP 校验按 ``±SECURITY_MFA_OTP_VALID_WINDOW`` 个周期放行，同一码最坏可在
        ``(2 * window + 1) * OTP_PERIOD`` 秒内被接受；固定 90 秒只在默认窗口（1）下
        成立，窗口调大后占位先过期，同一码可在剩余有效期内被二次消费。
        """
        window = int(getattr(settings, "SECURITY_MFA_OTP_VALID_WINDOW", 1) or 0)
        return max(cls.MIN_TIMEOUT, (2 * window + 1) * cls.OTP_PERIOD)

    def exists(self) -> bool:
        return bool(cache.get(self.cache_key))

    def mark(self) -> None:
        cache.set(self.cache_key, True, self.timeout)

    def acquire(self) -> bool:
        """原子占位（add）：返回 False 表示该码已被使用；验码失败须 release。"""
        return bool(cache.add(self.cache_key, True, self.timeout))

    def release(self) -> None:
        cache.delete(self.cache_key)
