#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""验证码风险策略设置序列化器（自 settings/serializers/security_captcha.py 平移）。

对外的既有导入面（settings.serializers.security_captcha）经该模块再导出保持不变。
"""

from typing import Any

from django.conf import settings
from django.db.models import TextChoices
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from settings.serializers.contract import SettingSaveContractMixin, effective_value


class SecurityCaptchaRiskSerializer(SettingSaveContractMixin, serializers.Serializer):
    """风险策略：模式 / 阈值 / 算力 / 阶梯 / 告警 / 保留期。"""

    class RiskModeChoices(TextChoices):
        OFF = "off", _("Off (freeze current behavior)")
        SHADOW = "shadow", _("Shadow (score and log only)")
        ENFORCE = "enforce", _("Enforce (apply decisions)")

    CAPTCHA_RISK_MODE = serializers.ChoiceField(
        choices=RiskModeChoices.choices,
        required=False,
        default=RiskModeChoices.SHADOW,
        label=_("Risk mode"),
        help_text=_(
            "off = risk layer disabled; shadow = score and log only; "
            "enforce = apply decisions (requires trusted proxy/client IP configuration)"
        ),
    )
    CAPTCHA_RISK_T_ALLOW = serializers.IntegerField(
        required=False,
        default=20,
        min_value=0,
        max_value=100,
        label=_("Allow threshold"),
        help_text=_("Score below this value: no puzzle, ticket issued directly (allow); default 20"),
    )
    CAPTCHA_RISK_T_LIGHT = serializers.IntegerField(
        required=False,
        default=40,
        min_value=0,
        max_value=100,
        label=_("Light threshold"),
        help_text=_("Score at or above this value: one click + PoW (light); default 40; must be greater than allow"),
    )
    CAPTCHA_RISK_T_HARD = serializers.IntegerField(
        required=False,
        default=70,
        min_value=0,
        max_value=100,
        label=_("Hard threshold"),
        help_text=_("Score at or above this value: hard puzzle / word order with tighter tolerance; default 70"),
    )
    CAPTCHA_RISK_T_DENY = serializers.IntegerField(
        required=False,
        default=90,
        min_value=0,
        max_value=100,
        label=_("Deny threshold"),
        help_text=_("Score at or above this value: reject with the same response as a wrong answer; default 90"),
    )
    CAPTCHA_RISK_TRUST_PRIVATE_NETWORKS = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Trust private networks"),
        help_text=_(
            "Treat RFC1918 and loopback addresses as trusted (no puzzle in enforce mode); "
            "only effective when TRUSTED_PROXY_IPS is configured"
        ),
    )
    CAPTCHA_RISK_DATACENTER_CIDRS = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        label=_("Datacenter CIDRs"),
        max_length=4096,
        help_text=_("Comma-separated CIDRs for datacenter/cloud ranges; a hit adds 20 points; empty disables"),
    )
    CAPTCHA_RISK_PROXY_CIDRS = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        label=_("Proxy CIDRs"),
        max_length=4096,
        help_text=_("Comma-separated CIDRs for known proxy/TOR exits; a hit adds 30 points; empty disables"),
    )
    CAPTCHA_POW_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Enable PoW"),
        help_text=_("Issue a PoW challenge for allow/light decisions; disabling it weakens the cost axis"),
    )
    CAPTCHA_POW_BITS_ALLOW = serializers.IntegerField(
        required=False,
        default=16,
        min_value=1,
        max_value=24,
        label=_("PoW bits (allow)"),
        help_text=_("Silent PoW difficulty for low-risk allow decisions; default 16"),
    )
    CAPTCHA_STRICT_BINDING = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Strict ticket binding"),
        help_text=_("Require matching sid cookie and X-Captcha-Fp fingerprint when consuming a ticket"),
    )
    CAPTCHA_TICKET_AUDIENCE = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        max_length=255,
        label=_("Ticket audience"),
        help_text=_("Deployment identifier bound into tickets; empty = site URL / first allowed host"),
    )
    CAPTCHA_POW_BITS_LIGHT = serializers.IntegerField(
        required=False,
        default=18,
        min_value=1,
        max_value=20,
        label=_("PoW bits (light)"),
        help_text=_("Leading-zero bits for light PoW; 18 means tens of thousands of hashes; higher is slower"),
    )
    CAPTCHA_POW_BITS_HARD = serializers.IntegerField(
        required=False,
        default=20,
        min_value=1,
        max_value=20,
        label=_("PoW bits (hard)"),
        help_text=_("Leading-zero bits for hard PoW; default 20; capped by the bits cap"),
    )
    CAPTCHA_POW_BITS_MAX = serializers.IntegerField(
        required=False,
        default=20,
        min_value=1,
        max_value=24,
        label=_("PoW bits cap"),
        help_text=_("Server-side hard cap (max 24); prevents turning the server into a hash amplifier"),
    )
    CAPTCHA_POW_IP_BUDGET = serializers.IntegerField(
        required=False,
        default=600,
        min_value=0,
        max_value=100000,
        label=_("PoW budget per IP/hour"),
        help_text=_(
            "PoW challenges issued per IP per hour; 0 = unlimited; over-budget requests "
            "degrade to another enabled puzzle type"
        ),
    )
    CAPTCHA_FAIL_STEP = serializers.CharField(
        required=False,
        default="3,8,20",
        max_length=32,
        label=_("Failure ladder"),
        help_text=_(
            "Failure ladder: 3,8,20 means 3 failures -> force hard, 8 -> 15 min cooldown, "
            "20 -> 1 hour cooldown; 0,0,0 disables"
        ),
    )
    CAPTCHA_HONEYPOT_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Enable honeypot"),
        help_text=_("Hidden decoy field; filling it proves automation and is denied (no false positives)"),
    )
    CAPTCHA_ALERT_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Enable alerting"),
        help_text=_("Send a site notification when the deny rate or IP challenge spike crosses the threshold"),
    )
    CAPTCHA_ALERT_WINDOW_MINUTES = serializers.IntegerField(
        required=False,
        default=10,
        min_value=1,
        max_value=1440,
        label=_("Alert window (minutes)"),
        help_text=_("Statistics window for alerting; the same alert fires at most once per window"),
    )
    CAPTCHA_ALERT_DENY_RATE = serializers.FloatField(
        required=False,
        default=0.5,
        min_value=0.0,
        max_value=1.0,
        label=_("Alert deny rate"),
        help_text=_("Trigger when deny decisions reach this share of the window (0-1)"),
    )
    CAPTCHA_ALERT_MIN_SAMPLES = serializers.IntegerField(
        required=False,
        default=50,
        min_value=1,
        max_value=100000,
        label=_("Alert minimum samples"),
        help_text=_("Do not alert until the window has enough samples; avoids false alarms on low traffic"),
    )
    CAPTCHA_LOG_RETENTION_DAYS = serializers.IntegerField(
        required=False,
        default=30,
        min_value=0,
        max_value=365,
        label=_("Log retention (days)"),
        help_text=_("CaptchaLog retention in days; 0 = keep forever; a daily beat task purges expired rows"),
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        keys = ["CAPTCHA_RISK_T_ALLOW", "CAPTCHA_RISK_T_LIGHT", "CAPTCHA_RISK_T_HARD", "CAPTCHA_RISK_T_DENY"]
        values = [int(effective_value(self, key, attrs, getattr(settings, key, 0)) or 0) for key in keys]
        if values != sorted(values) or len(set(values)) != len(values):
            raise serializers.ValidationError(_("Thresholds must be strictly ascending"))
        # 分档上界包含（PoW 分档难度 ≤ MAX 封顶）：运行期 pow.bits_for 会静默
        # min(value, cap)，超限保存被静默降档——保存期直接给出可读错误
        cap = int(
            effective_value(self, "CAPTCHA_POW_BITS_MAX", attrs, getattr(settings, "CAPTCHA_POW_BITS_MAX", 20)) or 0
        )
        for key in ("CAPTCHA_POW_BITS_ALLOW", "CAPTCHA_POW_BITS_LIGHT", "CAPTCHA_POW_BITS_HARD"):
            value = int(effective_value(self, key, attrs, getattr(settings, key, 0)) or 0)
            if value > cap:
                raise serializers.ValidationError(
                    {key: _("PoW difficulty must not exceed the bits cap (%(cap)s)") % {"cap": cap}}
                )
        step = str(effective_value(self, "CAPTCHA_FAIL_STEP", attrs, getattr(settings, "CAPTCHA_FAIL_STEP", "")) or "")
        if step:
            parts = step.split(",")
            if len(parts) != 3 or any(not part.strip().isdigit() for part in parts):
                raise serializers.ValidationError({"CAPTCHA_FAIL_STEP": _("Expected three comma-separated integers")})
        return attrs


__all__ = ["SecurityCaptchaRiskSerializer"]
