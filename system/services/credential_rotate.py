#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""凭据轮换动作服务（系统配置键 / 模型密钥字段的再生成与轮换，自 credential 拆分，行为不变）。

归位为 system 服务层：本模块承担落库、审计与配置缓存失效等业务副作用。
"""

import secrets
from typing import Any

from django.db import transaction
from django.utils.translation import gettext_lazy as _

from common.core.auth.credentials import (
    SENSITIVE_SETTING_KEYS,
    decrypt_setting_value,
    encrypt_setting_value,
    encryption_status,
)
from common.utils import get_logger
from system.services.credential import (
    MODEL_CREDENTIAL_FIELDS,
    NOT_CONFIGURED_DETAIL,
    NOT_ROTATABLE_DETAIL,
    ROTATABLE_SYSTEM_CONFIG_KEYS,
    write_credential_audit,
)

logger = get_logger(__name__)


def regenerate_system_config(key: str, user: Any = None) -> dict[str, Any]:
    """原地轮换系统自生成的 SystemConfig 键：重新生成随机值并加密落库。

    外部签发的注册键（OAuth/S3）拒绝原地轮换，返回更换入口提示，避免造假值打挂集成。
    返回 ``{ok, action, detail}``。
    """
    from common.core.config import SysConfig
    from system.models import SystemConfig

    key = str(key or "").strip()
    if key not in ROTATABLE_SYSTEM_CONFIG_KEYS:
        return {"ok": False, "action": "skip", "detail": str(NOT_ROTATABLE_DETAIL)}
    # 停用行不参与：运行时只读 is_active=True 的配置（回退默认值），给它换新密钥既不生效，
    # 又会在审计里记成一次成功轮换、把总览的「上次轮换时间」凭空刷新
    row = SystemConfig.objects.filter(key=key, is_active=True).first()
    if row is None or encryption_status(key, row.value) == "empty":
        return {"ok": False, "action": "skip", "detail": str(NOT_CONFIGURED_DETAIL)}
    row.value = encrypt_setting_value(key, secrets.token_urlsafe(32))
    row.save(update_fields=["value", "updated_time"])
    SysConfig.invalid_config_cache(key=key)
    detail = {"key": key, "scope": "system_config", "action": "rotate", "ok": True}
    write_credential_audit(detail, user=user)
    return {"ok": True, "action": "rotate", "detail": ""}


def issue_system_config_secret(key: str, user: Any = None) -> dict[str, Any]:
    """首次生成或更换系统自生成的 SystemConfig 密钥，明文仅本次返回。

    与 :func:`regenerate_system_config` 的差别只在「行不存在时允许创建」：
    设置页首次启用 SCIM 等能力时需要立即拿到可用密钥，而不是先手工造行。
    """
    from common.core.config import SysConfig
    from system.models import SystemConfig

    key = str(key or "").strip()
    if key not in ROTATABLE_SYSTEM_CONFIG_KEYS:
        return {"ok": False, "action": "skip", "detail": str(NOT_ROTATABLE_DETAIL)}
    raw = secrets.token_urlsafe(32)
    cipher = encrypt_setting_value(key, raw)
    # 用 get_or_create 而不是「先查后建」：两个设置页请求并发首次启用同一密钥时，
    # 后到的一侧会撞 key 唯一约束变成 500；get_or_create 命中已有行即复用
    # 已存在的停用行一并激活：运行期只读 is_active=True 的配置（否则回退默认值），
    # 只换值不激活会返回「明文可用」而实际仍按未配置处理
    row, created = SystemConfig.objects.get_or_create(
        key=key, defaults={"value": cipher, "creator": user, "is_active": True}
    )
    if not created:
        row.value = cipher
        row.is_active = True
        row.save(update_fields=["value", "is_active", "updated_time"])
    SysConfig.invalid_config_cache(key=key)
    detail = {"key": key, "scope": "system_config", "action": "issue", "ok": True}
    write_credential_audit(detail, user=user)
    return {"ok": True, "action": "issue", "detail": "", "value": raw}


def rotate_model_field(name: str, user: Any = None) -> dict[str, Any]:
    """原地轮换白名单内的模型字段级凭据：逐行重新生成随机值并加密落库。

    只接受 :data:`MODEL_CREDENTIAL_FIELDS` 中的键且 ``rotatable=True``，杜绝任意
    模型字段注入；Webhook / 回调密钥变更会影响对端验签，调用方（视图）负责二次确认。
    返回 ``{ok, action, detail, count}``。
    """
    from django.apps import apps

    from common.base.crypto import signer

    name = str(name or "").strip()
    meta = MODEL_CREDENTIAL_FIELDS.get(name)
    if meta is None or not meta.get("rotatable"):
        return {"ok": False, "action": "skip", "detail": str(NOT_ROTATABLE_DETAIL)}
    try:
        model = apps.get_model(meta["app_label"], meta["model"])
    except Exception:  # noqa: BLE001 模型缺失（模块裁剪）不处理
        logger.warning("rotate model credential skipped, model missing. name:%s", name)
        return {"ok": False, "action": "skip", "detail": str(NOT_CONFIGURED_DETAIL)}
    field = meta["field"]
    queryset = model.objects.exclude(**{field: ""}).exclude(**{f"{field}__isnull": True})
    count = 0
    # 整批一个事务：中途失败（加密服务不可用 / 单行约束异常）时不能留下
    # 「一部分行已换新密钥、一部分还是旧密钥」的半轮换状态——对端验签会全量失败
    with transaction.atomic():
        for row in queryset:
            setattr(row, field, signer.encrypt(_model_secret_plaintext(name)).decode("utf-8"))
            row.save(update_fields=[field, "updated_time"])
            count += 1
    if count == 0:
        # 没有任何已配置的行：不写审计——记成 action=rotate 会让总览的
        # 「上次轮换时间」凭空刷新（重加密之外唯一被当作轮换的只有这里），
        # 与同模块其它 skip 分支一样只返回结果
        return {"ok": True, "action": "skip", "detail": str(NOT_CONFIGURED_DETAIL)}
    detail = {"key": name, "scope": "model_field", "action": "rotate", "ok": True, "count": count}
    write_credential_audit(detail, user=user)
    return {"ok": True, "action": "rotate", "detail": "", "count": count}


def _model_secret_plaintext(name: str) -> str:
    """生成模型字段级凭据的新明文（回调密钥沿用 ``apc_`` 前缀，与创建路径同口径）。"""
    raw = secrets.token_urlsafe(32)
    if name == "ApiApplication.callback_secret_encrypted":
        return f"apc_{raw}"
    return raw


def rotate_system_config(key: str, user: Any = None) -> dict[str, Any]:
    """重加密（或首次加密）单个 SystemConfig 敏感键；返回 ``{ok, action, detail}``。"""
    from common.core.config import SysConfig
    from system.models import SystemConfig

    key = str(key or "").strip()
    if key not in SENSITIVE_SETTING_KEYS:
        return {"ok": False, "action": "skip", "detail": str(_("Not a registered sensitive key: {}").format(key))}
    row = SystemConfig.objects.filter(key=key).first()
    if row is None:
        return {"ok": False, "action": "skip", "detail": str(NOT_CONFIGURED_DETAIL)}
    status = encryption_status(key, row.value)
    if status == "empty":
        return {"ok": True, "action": "skip", "detail": str(NOT_CONFIGURED_DETAIL)}
    action = "encrypt" if status == "plaintext" else "rotate"
    plain = decrypt_setting_value(key, row.value)
    row.value = encrypt_setting_value(key, plain)
    row.save(update_fields=["value", "updated_time"])
    SysConfig.invalid_config_cache(key=key)
    detail = {"key": key, "scope": "system_config", "action": action, "ok": True}
    write_credential_audit(detail, user=user)
    return {"ok": True, "action": action, "detail": ""}


def rotate_setting(name: str, user: Any = None) -> dict[str, Any]:
    """重加密/首次加密单个 Setting 敏感项；返回 ``{ok, action, detail}``。

    两种输入形态（值一律不变，仅加密态收敛）：

    - ``encrypted=True``：解密后重加密（轮换 salt/nonce），``action=rotate``；
    - **明文行（``encrypted=False``）**：把库内 JSON 文本原样加密并置 encrypted=True，
      ``action=encrypt``——``plaintext_setting_names()`` 检出的存量明文由此可修复
      （``rotate_credential`` 命令口径与 SystemConfig 侧一致）；
    - 值已是 v3 密文但标记为明文（标记漂移）：只校正 encrypted 标记，不重复加密。
    """
    from common.base.crypto import signer
    from common.core.auth.credentials import is_cipher_str
    from settings.models import Setting

    name = str(name or "").strip()
    row = Setting.objects.filter(name=name).first()
    if row is None or not row.value:
        return {"ok": False, "action": "skip", "detail": str(NOT_CONFIGURED_DETAIL)}
    try:
        if not row.encrypted and is_cipher_str(row.value):
            # 标记漂移：值已是密文，重复加密会让 cleared_value 解出内层密文
            row.encrypted = True
            row.save(update_fields=["encrypted", "updated_time"])
            action = "fix_flag"
        elif row.encrypted:
            plain = signer.decrypt(row.value)
            row.value = signer.encrypt(plain).decode("utf-8")
            row.save(update_fields=["value", "updated_time"])
            action = "rotate"
        else:
            row.value = signer.encrypt(row.value.encode("utf-8")).decode("utf-8")
            row.encrypted = True
            row.save(update_fields=["value", "encrypted", "updated_time"])
            action = "encrypt"
    except Exception as exc:  # noqa: BLE001 解密失败（密钥轮换/损坏）按失败返回
        logger.warning("rotate setting credential failed. name:%s", name, exc_info=True)
        detail = {"key": name, "scope": "setting", "action": "rotate", "ok": False, "error": str(exc)[:200]}
        write_credential_audit(detail, user=user)
        return {"ok": False, "action": "rotate", "detail": str(_("Credential re-encryption failed"))}
    detail = {"key": name, "scope": "setting", "action": action, "ok": True}
    write_credential_audit(detail, user=user)
    return {"ok": True, "action": action, "detail": ""}
