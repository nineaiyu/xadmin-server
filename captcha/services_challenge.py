#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""验证码挑战编排：出题校验、风险决策与挑战响应组装。

``ChallengeMixin`` 只覆盖「生成挑战」这一段，不感知校验与票据；对外类型由
``captcha.services.InteractiveCaptcha`` 组合，行为与拆分前逐字节一致。
"""

import secrets
import time
import uuid
from typing import Any

from django.conf import settings

from captcha import cache as captcha_cache
from captcha import disposal, flow, risk, telemetry, tickets
from captcha import signals as sig
from captcha.backends import get_backend
from captcha.challenge_flow import early_decision, emit_decision, failure_dims
from captcha.const import (
    CAPTCHA_DECISION_CHALLENGE,
    CAPTCHA_DECISION_HARD,
    CAPTCHA_DECISION_LIGHT,
    CAPTCHA_SCENE_SWITCHES,
    CAPTCHA_TYPE_POW,
    captcha_globally_enabled,
    captcha_scene_enabled,
    current_risk_mode,
)
from captcha.errors import CaptchaInvalidError
from captcha.meta import challenge_ttl, enabled_captcha_types


def _build_payload(
    ctx: flow.RiskContext,
    *,
    scene: str,
    action: str,
    generated: Any,
    difficulty: str,
    decision: str,
    assessed: risk.RiskResult | None,
    enforce: bool,
    sid_hash: str = "",
) -> dict[str, Any]:
    return {
        "type": generated.type,
        "scene": scene,
        "secret": generated.secret,
        "action": action,
        "decision": decision if enforce else "",
        "risk": assessed.score if assessed else 0,
        "risk_reasons": assessed.reasons if assessed else [],
        "fp": ctx.fp,
        "ip_hash": ctx.ip_hash,
        "difficulty": difficulty,
        "sid_hash": sid_hash,
        "asset_id": str((generated.secret or {}).get("asset_id") or ""),
    }


class ChallengeMixin:
    """出题编排：场景与题型校验、风险决策、挑战落缓存并返回响应体。"""

    def challenge(
        self,
        captcha_type: str | None = None,
        scene: str = "login",
        action: str = "",
        env: Any = None,
        ip: str = "",
        ua: str = "",
        accept_language: str = "",
        sec_ch_ua: str = "",
        account: str = "",
        honeypot: bool = False,
        xff_inconsistent: bool = False,
        sid: str = "",
    ) -> dict[str, Any]:
        if scene not in CAPTCHA_SCENE_SWITCHES:
            raise CaptchaInvalidError()
        if not captcha_globally_enabled() or not captcha_scene_enabled(scene):
            raise CaptchaInvalidError()
        if action and not tickets.action_allowed_for_scene(scene, action):
            raise CaptchaInvalidError()
        types = enabled_captcha_types(scene)
        if not types or (captcha_type and captcha_type not in types):
            raise CaptchaInvalidError()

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
        assessed = flow.assess_challenge(ctx)
        enforce = current_risk_mode() == "enforce" and assessed is not None
        # 失败阶梯第一档：连续失败达阈值后，下一题强制难题型（只升不降；信任网段不参与）
        if (
            enforce
            and assessed is not None
            and not assessed.trusted
            and disposal.forced_hard(failure_dims(ctx, action))
        ):
            if risk.severity(assessed.decision) < risk.severity(CAPTCHA_DECISION_HARD):
                assessed.decision = CAPTCHA_DECISION_HARD
                assessed.reasons.append("fail_ladder")
        early_decision(ctx, assessed, scene, action)
        decision = assessed.decision if enforce and assessed else CAPTCHA_DECISION_CHALLENGE
        if decision == CAPTCHA_DECISION_LIGHT and not bool(getattr(settings, "CAPTCHA_POW_ENABLED", True)):
            decision = CAPTCHA_DECISION_CHALLENGE
        selected, difficulty = flow.pick_type(ctx, types, captcha_type, decision)
        selected = flow.avoid_pow_budget(ctx.ip_hash, types, selected)
        backend = get_backend(selected)
        if backend is None:
            raise CaptchaInvalidError()

        generated = backend.generate(difficulty)
        challenge_id = uuid.uuid4().hex
        ttl = challenge_ttl()
        # 会话 sid 在同一浏览器内复用：每个挑战都换新 cookie 会让多标签页
        # 互相顶掉对方，先出的题因 sid 不再匹配而永远无法校验。
        session_id = str(sid or "").strip()
        if not 16 <= len(session_id) <= 128:
            session_id = secrets.token_urlsafe(32)
        payload = _build_payload(
            ctx,
            scene=scene,
            action=action,
            generated=generated,
            difficulty=difficulty,
            decision=decision,
            assessed=assessed,
            enforce=enforce,
            sid_hash=sig.hash_value(session_id),
        )
        ck = ""
        if tickets.verify_sign_enforced():
            ck = tickets.new_session_key()
            payload["ck"] = ck
        try:
            captcha_cache.store_challenge(challenge_id, payload, ttl)
        except Exception as exc:  # noqa: BLE001 缓存不可用 = 无法出题（fail-closed）
            raise CaptchaInvalidError() from exc
        sig.record_challenge(ip, fp=ctx.fp, captcha_type=generated.type)
        result = self._challenge_result(challenge_id, generated, ttl, ck, enforce, decision, difficulty, ctx, assessed)
        # 服务端时间：verify 加签以它为时间基准，客户端时钟偏差不再导致必败
        result["ts"] = int(time.time())
        result["_sid"] = session_id
        return result

    def _challenge_result(
        self,
        challenge_id: str,
        generated: Any,
        ttl: int,
        ck: str,
        enforce: bool,
        decision: str,
        difficulty: str,
        ctx: flow.RiskContext,
        assessed: risk.RiskResult | None,
    ) -> dict[str, Any]:
        if generated.type == CAPTCHA_TYPE_POW:
            result: dict[str, Any] = {
                "challenge_id": challenge_id,
                "type": generated.type,
                "ttl": ttl,
                "pow": generated.payload,
            }
        else:
            result = {"challenge_id": challenge_id, "type": generated.type, "ttl": ttl, **generated.payload}
        if ck:
            result["ck"] = ck
        if assessed is not None:
            emit_decision(
                ctx,
                assessed,
                phase="challenge",
                captcha_type=generated.type,
                difficulty=difficulty,
                asset_id=str((generated.secret or {}).get("asset_id") or ""),
            )
        else:
            telemetry.emit(
                phase="challenge", scene=ctx.scene, action=ctx.action, mode=current_risk_mode(), type=generated.type
            )
        return result
