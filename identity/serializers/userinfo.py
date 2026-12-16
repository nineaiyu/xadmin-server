#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : userinfo
# author : ly_13
# date : 8/10/2024
import secrets
from typing import Any

from django.conf import settings
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from common.base.crypto import AESCipherV2
from common.core.serializers import BaseModelSerializer
from common.utils import get_logger
from identity import models as identity_models
from identity.models import UserInfo
from identity.serializers.user import (
    PASSWORD_DECRYPT_FAILED_CODE,
    PASSWORD_DECRYPT_FAILED_MESSAGE,
    ensure_local_password_changeable,
)
from settings.contracts import (
    check_history_password,
    check_leak_password,
    check_password_rules,
    record_password_hash,
)

logger = get_logger(__name__)

#: 改密口令加密挑战缓存键前缀（password-challenge 端点下发，TTL 内改密请求复用）
PASSWORD_CHALLENGE_CACHE_PREFIX = "identity_pwd_challenge_"
#: 挑战有效期（秒）：覆盖「打开改密弹窗 → 提交」的常规窗口
PASSWORD_CHALLENGE_TTL = 300


def issue_password_challenge(user: Any) -> str:
    """生成并缓存本人改密口令加密挑战（v4 密钥材料，每次调用轮换旧值）。"""
    from django.core.cache import cache

    challenge = secrets.token_urlsafe(32)
    cache.set(f"{PASSWORD_CHALLENGE_CACHE_PREFIX}{user.pk}", challenge, PASSWORD_CHALLENGE_TTL)
    return challenge


def load_password_challenge(user: Any) -> str:
    """读取本人当前挑战（无 / 过期 / 缓存不可用返回空串；TTL 内多次提交共用）。"""
    from django.core.cache import cache

    try:
        return str(cache.get(f"{PASSWORD_CHALLENGE_CACHE_PREFIX}{user.pk}") or "")
    except Exception:  # noqa: BLE001 缓存不可用按无挑战处理（v4 拒绝，不降级）
        return ""


def decrypt_submitted_password(
    user: Any, ciphertext: Any, field: str = "password", log_prefix: str = "password"
) -> Any:
    """按密文/明文开关解密提交口令（改密与口令核验共用）。

    密文模式按前缀双协议自适应：
    - ``v4:`` 以服务端下发的会话级随机挑战为密钥（改密链路新协议：密钥不可
      预测、按 TTL 轮换）；挑战缺失 / 过期按解密失败拒绝，**不回退** username
      密钥（防降级：挑战密文不得被可预测密钥解）；
    - 其余（``v2:`` / Salted__ 旧格式）以 username 为密钥——存量客户端兼容期
      的既有协议，密钥可预测、实际保护依赖 TLS。

    ``SECURITY_USER_PASSWORD_ENCRYPTED_ENABLED`` 关闭时（导入 / E2E 等场景）
    解密失败视为「提交值本身是明文」，按明文核验。
    """
    if settings.SECURITY_USER_PASSWORD_ENCRYPTED_ENABLED:
        try:
            if str(ciphertext or "").startswith("v4:"):
                challenge = load_password_challenge(user)
                if not challenge:
                    raise ValueError("password challenge missing or expired")
                plain = AESCipherV2(challenge).decrypt(ciphertext)
            else:
                plain = AESCipherV2(user.username).decrypt(ciphertext)
        except Exception as e:  # noqa: BLE001 解密失败统一拒绝（密钥/挑战/格式异常均视为不可信输入）
            logger.warning(f"{log_prefix} {field} decrypt failed:{e}. rejected")
            raise ValidationError(PASSWORD_DECRYPT_FAILED_MESSAGE, code=PASSWORD_DECRYPT_FAILED_CODE) from e
        if not plain:
            # 解密结果为空 = 密文认证失败（密钥不符/数据被篡改），同解密异常口径拒绝
            raise ValidationError(PASSWORD_DECRYPT_FAILED_MESSAGE, code=PASSWORD_DECRYPT_FAILED_CODE)
        return plain
    try:
        # decrypt 对认证失败/格式非法可能返回空串而不抛异常：空结果同样按明文回退，
        # 否则导入/E2E 明文提交会以空密码参与后续规则校验被误拒
        if str(ciphertext or "").startswith("v4:"):
            challenge = load_password_challenge(user)
            plain = AESCipherV2(challenge).decrypt(ciphertext) if challenge else ""
        else:
            plain = AESCipherV2(user.username).decrypt(ciphertext)
    except Exception as e:  # noqa: BLE001 明文模式回退：任何解密失败都按提交明文处理
        logger.warning(f"{log_prefix} {field} decrypt failed:{e}. fallback to submitted plaintext")
        plain = ""
    return plain or ciphertext


class UserInfoSerializer(BaseModelSerializer):
    def validate_username(self, value: Any) -> Any:
        """username 在 DB 层全局唯一（含软删行）：与 UserSerializer 同口径显式查重。"""
        from django.utils.translation import gettext_lazy as _

        from identity.models import UserInfo

        exists = UserInfo.all_objects.filter(username=value).exclude(pk=getattr(self.instance, "pk", None)).exists()
        if exists:
            raise serializers.ValidationError(_("This username is already taken"))
        return value

    class Meta:
        model = UserInfo
        write_fields = ["username", "nickname", "gender"]
        fields = write_fields + [
            "email",
            "last_login",
            "pk",
            "phone",
            "avatar",
            "roles",
            "posts",
            "date_joined",
            "dept",
            # 超管标记随本人信息下发：实例评论删除等前端显隐（作者 ∪ 超管）消费
            "is_superuser",
        ]
        read_only_fields = list(set([x.name for x in identity_models.UserInfo._meta.fields]) - set(write_fields))

    dept = serializers.CharField(source="dept.name", read_only=True)
    roles = serializers.SerializerMethodField()
    # 岗位为人员维度标识（不参与权限判定）：仅展示启用岗位，个人中心只读回显
    posts = serializers.SerializerMethodField()

    @extend_schema_field(serializers.ListField)
    def get_roles(self, obj: Any) -> Any:
        return list(obj.roles.values_list("name", flat=True))

    @extend_schema_field(serializers.ListField)
    def get_posts(self, obj: Any) -> Any:
        return list(
            obj.posts.filter(is_active=True, deleted_at__isnull=True)
            .order_by("rank", "name")
            .values_list("name", flat=True)
        )


class ChangePasswordSerializer(serializers.Serializer):
    """改密载荷：字段少而语义特殊，改动前先读本说明。

    字段面只有 ``old_password`` + ``sure_password``：后者即**新密码**——前端表单的
    「新密码 / 确认密码」两栏在提交层只发一栏（确认栏仅用于本地一致性比对），
    后端字段名沿用了表单里的「确认」语义；改名会同时触碰两端契约，保持现状并以
    本说明消歧。
    """

    # 密码下限不在字段上硬编码：与改密链路其他序列化器同口径，唯一由
    # check_password_rules 按长度/复杂度开关判定（旧密码仅做核验，不设策略下限）
    old_password = serializers.CharField(max_length=128, required=True, write_only=True, label=_("Old password"))
    # 契约命名遗留：本字段语义是**新密码**（非二次确认值），help_text 同步标注防二开误用；
    # 改名会同时触碰前后端契约与已发布客户端，保持现状（见类 docstring 消歧说明）
    sure_password = serializers.CharField(
        max_length=128,
        required=True,
        write_only=True,
        label=_("Confirm password"),
        help_text=_("Legacy contract name: this field carries the NEW password itself (not a repeat/confirm value)"),
    )

    def _decrypt_password(self, instance: Any, ciphertext: Any, field: Any) -> Any:
        """解密提交口令（口径见 `decrypt_submitted_password`，日志前缀保持改密语义）"""
        return decrypt_submitted_password(instance, ciphertext, field=field, log_prefix="change password")

    def update(self, instance: Any, validated_data: Any) -> Any:
        ensure_local_password_changeable(instance)
        old_password = self._decrypt_password(instance, validated_data.get("old_password"), "old_password")
        sure_password = self._decrypt_password(instance, validated_data.get("sure_password"), "sure_password")
        if not instance.check_password(old_password):
            raise serializers.ValidationError(_("Old password verification failed"))
        if not check_password_rules(sure_password, instance.is_superuser):
            raise serializers.ValidationError(_("Password does not match security rules"))
        if check_leak_password(sure_password):
            raise serializers.ValidationError(_("Password has been leaked, please change to another one"))
        if check_history_password(instance, sure_password):
            raise serializers.ValidationError(
                _("Password cannot reuse the recent %(count)s passwords")
                % {"count": settings.SECURITY_PASSWORD_HISTORY_COUNT}
            )

        instance.set_password(sure_password)
        instance.modifier = self.context.get("request").user
        instance.save(update_fields=["password", "modifier"])
        record_password_hash(instance, instance.password)
        from identity.utils.session import revoke_user_credentials

        revoke_user_credentials(instance.pk, operator=instance.modifier)
        return instance


class VerifyPasswordSerializer(serializers.Serializer):
    """当前登录用户口令核验（锁屏解锁等场景）。

    只做校验：不签发任何凭证、不改动用户状态、不写二次确认状态缓存——与
    「敏感操作二次确认」（MFA confirm）刻意区分，避免解锁动作把用户的
    `UserConfirmStateCache` 顺带续期。
    """

    password = serializers.CharField(max_length=128, required=True, write_only=True, label=_("Login password"))

    def validate_password(self, value: Any) -> Any:
        """解密口径与改密链路一致（密文模式失败即拒，明文模式回退提交原文）"""
        return decrypt_submitted_password(self.instance, value, field="password", log_prefix="verify password")
