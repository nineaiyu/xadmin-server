#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""验证码票据与音频：一次性消费签名 ticket、读取图片题音频文本。

``TicketMixin`` 只覆盖「票据 / 音频」这一段，不感知出题与校验细节；
对外类型由 ``captcha.services.InteractiveCaptcha`` 组合，行为与拆分前逐字节一致。
"""

from captcha import cache as captcha_cache
from captcha import signals as sig
from captcha import telemetry, tickets
from captcha.challenge_flow import strict_binding
from captcha.const import CAPTCHA_TYPE_IMAGE, current_risk_mode
from captcha.errors import CaptchaInvalidError


class TicketMixin:
    """票据与音频：一次性消费签名 ticket、按 sid 绑定读取音频文本。"""

    def consume_ticket(
        self, ticket: str, scene: str, ip: str = "", action: str = "", fp: str = "", sid: str = ""
    ) -> bool:
        """一次性消费签名 ticket 并校验 (scene, action, sid, fp) 强绑定。"""
        ticket = str(ticket or "").strip()
        if not ticket:
            return False
        try:
            payload = tickets.consume_ticket_payload(
                ticket,
                scene,
                action=action,
                ip_hash=sig.hash_ip(ip),
                fp_hash=sig.hash_value(fp),
                sid_hash=sig.hash_value(sid),
            )
        except Exception:  # noqa: BLE001 缓存不可用 = 拒绝
            return False
        passed = payload is not None
        telemetry.emit(
            phase="consume",
            scene=scene,
            action=action,
            mode=current_risk_mode(),
            passed=passed,
            ip_hash=sig.hash_ip(ip),
            key_id=str((payload or {}).get("kid") or ""),
        )
        if ip:
            sig.record_ticket_consume(ip)
            # 只有成功消费才回收名额：无效票据也释放会让攻击者用伪造票把计数清零
            if passed:
                captcha_cache.release_ticket_slot(ip)
        return passed

    def audio(self, challenge_id: str, sid: str = "") -> str:
        """读取图片题音频文本；题型 / sid 不符一律按无效挑战处理。"""
        try:
            stored = captcha_cache.load_challenge(challenge_id)
        except Exception as exc:  # noqa: BLE001
            raise CaptchaInvalidError() from exc
        if not stored or stored.get("type") != CAPTCHA_TYPE_IMAGE:
            raise CaptchaInvalidError()
        if strict_binding():
            expected = str(stored.get("sid_hash") or "")
            if not sid or not expected or expected != sig.hash_value(sid):
                raise CaptchaInvalidError()
        text = str((stored.get("secret") or {}).get("audio_text") or "")
        if not text:
            raise CaptchaInvalidError()
        return text
