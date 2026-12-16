#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""验证码校验编排：单飞守卫、尝试计数、风险合并与 ticket 签发。

``VerifyMixin`` 只覆盖「校验挑战」这一段；尝试计数 ``_attempts`` 与校验同域，
留在本模块（挑战侧不复用），对外类型由 ``captcha.services.InteractiveCaptcha`` 组合。
"""

import time
from typing import Any

from django.conf import settings

from captcha import cache as captcha_cache
from captcha import flow, risk, tickets
from captcha import signals as sig
from captcha.backends import get_backend
from captcha.challenge_flow import answer_passed, emit_verify, failure_dims, load_stored_challenge
from captcha.const import (
    CAPTCHA_DECISION_CHALLENGE,
    CAPTCHA_DECISION_DENY,
    CAPTCHA_TYPE_POW,
    captcha_globally_enabled,
    current_risk_mode,
)
from captcha.errors import CaptchaInvalidError, CaptchaServiceError
from captcha.meta import challenge_ttl, max_attempts


def _attempts(challenge_id: str) -> int:
    try:
        attempts = captcha_cache.incr_attempt(challenge_id, challenge_ttl())
    except Exception as exc:  # noqa: BLE001 尝试计数不可用同样拒绝
        raise CaptchaInvalidError() from exc
    if attempts > max_attempts():
        captcha_cache.delete_challenge(challenge_id)
        raise CaptchaInvalidError()
    return attempts


class VerifyMixin:
    """校验编排：单飞守卫、答案判定、风险合并、失败阶梯与 ticket 签发。"""

    def verify(self, challenge_id: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """校验入口：同一 challenge 单飞，防止并发请求各自签发 ticket。"""
        with captcha_cache.challenge_guard(challenge_id) as acquired:
            if not acquired:
                raise CaptchaInvalidError()
            return self._verify_unlocked(challenge_id, *args, **kwargs)

    def _verify_unlocked(
        self,
        challenge_id: str,
        captcha_type: str,
        scene: str,
        answer: Any,
        track: Any = None,
        ip: str = "",
        action: str = "",
        gen_time: Any = None,
        nonce: Any = None,
        sign: Any = None,
        ua: str = "",
        env: Any = None,
        pow_answer: Any = None,
        input_mode: str = "",
        honeypot: bool = False,
        account: str = "",
        accept_language: str = "",
        sec_ch_ua: str = "",
        xff_inconsistent: bool = False,
        sid: str = "",
    ) -> dict[str, Any]:
        started = time.monotonic()
        sig.record_verify(ip)
        if not self._validate_action(scene, action):
            raise CaptchaInvalidError()
        stored = load_stored_challenge(challenge_id, captcha_type, scene, sid, action)
        backend = get_backend(captcha_type)
        if backend is None:
            captcha_cache.delete_challenge(challenge_id)
            raise CaptchaInvalidError()
        effective_answer = pow_answer if captcha_type == CAPTCHA_TYPE_POW and pow_answer is not None else answer
        attempts = _attempts(challenge_id)
        # 前端以挑战下发的服务端 ts 作为 gen_time：窗口至少要覆盖挑战本身的有效期
        sign_window = max(int(getattr(settings, "CAPTCHA_VERIFY_SIGN_WINDOW", 300) or 300), challenge_ttl() + 60)
        if tickets.verify_sign_enforced() and not tickets.verify_request_signature(
            str(stored.get("ck") or ""),
            challenge_id,
            captcha_type,
            scene,
            effective_answer,
            gen_time,
            nonce,
            sign,
            window=sign_window,
        ):
            raise CaptchaInvalidError()
        difficulty = str(stored.get("difficulty") or "normal")
        passed = answer_passed(backend, stored, effective_answer, captcha_type, difficulty, track, input_mode)
        ctx = flow.RiskContext(
            scene=scene,
            action=action,
            env=env,
            ip=ip,
            ua=ua,
            accept_language=accept_language,
            sec_ch_ua=sec_ch_ua,
            account=account,
            honeypot=honeypot,
            xff_inconsistent=xff_inconsistent,
        )
        verify_result = flow.assess_verify(
            ctx, passed=passed, pow_ok=passed, track=track, input_mode=input_mode, captcha_type=captcha_type
        )
        merged = risk.stricter(flow.stored_result(stored), verify_result) if verify_result else None
        enforce = current_risk_mode() == "enforce" and merged is not None
        dims = failure_dims(ctx, action)
        failure = self._verify_failure_reason(enforce, merged, dims, ctx, captcha_type)
        emit_verify(ctx, stored, attempts, started, passed, merged, failure)
        if failure or not passed:
            return self._verify_failed(
                challenge_id,
                scene=scene,
                ip=ip,
                action=action,
                account=account,
                ctx=ctx,
                dims=dims,
                attempts=attempts,
                limit=max_attempts(),
            )
        return self._verify_passed(
            challenge_id,
            ctx=ctx,
            scene=scene,
            action=action,
            captcha_type=captcha_type,
            ip=ip,
            merged=merged,
            enforce=enforce,
            sid=sid,
            ticket_fp=str(stored.get("fp") or ctx.fp),
            ticket_ip=str(stored.get("ip_hash") or ctx.ip_hash),
        )

    @staticmethod
    def _validate_action(scene: str, action: str) -> bool:
        if not captcha_globally_enabled():
            return False
        if tickets.action_binding_enabled():
            return bool(action) and tickets.action_allowed_for_scene(scene, action)
        return not action or tickets.action_allowed_for_scene(scene, action)

    @staticmethod
    def _verify_failure_reason(
        enforce: bool,
        merged: risk.RiskResult | None,
        dims: list[tuple[str, str]],
        ctx: flow.RiskContext,
        captcha_type: str,
    ) -> str:
        if not enforce:
            return ""
        from captcha import disposal

        if disposal.cooldown_remaining(dims):
            return "cooldown"
        if merged is not None and merged.decision == CAPTCHA_DECISION_DENY:
            return "deny"
        return ""

    def _verify_failed(
        self,
        challenge_id: str,
        *,
        scene: str,
        ip: str,
        action: str,
        account: str,
        ctx: flow.RiskContext,
        dims: list[tuple[str, str]],
        attempts: int,
        limit: int,
    ) -> dict[str, Any]:
        from captcha import disposal

        disposal.register_failure(dims)
        sig.record_account_fail(account)
        sig.record_hist(ctx.fp, False)
        if attempts >= limit:
            captcha_cache.delete_challenge(challenge_id)
            raise CaptchaInvalidError()
        return {"passed": False}

    def _verify_passed(
        self,
        challenge_id: str,
        *,
        ctx: flow.RiskContext,
        scene: str,
        action: str,
        captcha_type: str,
        ip: str,
        merged: risk.RiskResult | None,
        enforce: bool,
        sid: str = "",
        ticket_fp: str = "",
        ticket_ip: str = "",
    ) -> dict[str, Any]:
        from captcha import disposal

        disposal.clear_failures(failure_dims(ctx, action))
        sig.record_hist(ctx.fp, True)
        captcha_cache.delete_challenge(challenge_id)
        decision = merged.decision if enforce and merged else CAPTCHA_DECISION_CHALLENGE
        ticket_mode = flow.ticket_mode_for(decision)
        ttl = tickets.ticket_ttl_for(ticket_mode)
        try:
            if not captcha_cache.reserve_ticket_slot(ip):
                raise CaptchaInvalidError()
            ticket = tickets.issue_ticket(
                scene=scene,
                action=action,
                mode=ticket_mode,
                captcha_type=captcha_type,
                ttl=ttl,
                fp=ticket_fp or ctx.fp,
                ip_hash=ticket_ip or ctx.ip_hash,
                sid_hash=sig.hash_value(sid),
            )
        except CaptchaServiceError:
            raise
        except Exception as exc:  # noqa: BLE001 ticket 写入失败 = 本次校验不可用（fail-closed）
            captcha_cache.release_ticket_slot(ip)
            raise CaptchaInvalidError() from exc
        return {"passed": True, "ticket": ticket, "expires_in": ttl}
