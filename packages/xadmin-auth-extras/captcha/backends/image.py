#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""图片字符验证码题型（统一协议）。

图片码不再使用 DB ``CaptchaStore`` / ``captcha_key``：题目文本与答案只进
Redis 挑战密文，校验通过后签发与其他题型一致的 ticket。默认权重 0，
只作为无障碍回退或显式请求题型使用。
"""

import secrets
from pathlib import Path
from typing import Any

from django.conf import settings

from captcha.backends.art import png_data_uri
from captcha.backends.base import CaptchaChallenge, ChallengeBackend
from captcha.backends.pow import PowBackend
from captcha.const import CAPTCHA_DIFFICULTY_EASY
from captcha.helpers import get_challenge
from captcha.rendering import render_challenge


def _audio_text(challenge: str) -> str:
    if settings.CAPTCHA_CHALLENGE_FUNCT == "captcha.helpers.math_challenge":
        return challenge.replace("*", " times ").replace("-", " minus ").replace("+", " plus ")
    return ", ".join(list(challenge))


class ImageBackend(ChallengeBackend):
    type = "image"

    def generate(self, difficulty: str = "normal", *, include_pow: bool | None = None) -> CaptchaChallenge:
        challenge, response = get_challenge()()
        image = render_challenge(challenge, 1)
        answer = str(response).strip().lower()
        secret: dict[str, Any] = {
            "answer": answer,
            "audio_text": _audio_text(challenge),
            "asset_id": "builtin-image",
        }
        payload: dict[str, Any] = {
            "background": png_data_uri(image),
            "width": image.width,
            "height": image.height,
            "length": len(answer),
            "audio": Path(str(getattr(settings, "CAPTCHA_FLITE_PATH", "") or "")).is_file(),
        }
        want_pow = (
            bool(getattr(settings, "CAPTCHA_POW_FOR_IMAGE_FALLBACK", True)) if include_pow is None else include_pow
        )
        if want_pow:
            proof = PowBackend().generate(CAPTCHA_DIFFICULTY_EASY)
            secret["pow"] = proof.secret
            payload["pow"] = proof.payload
        return CaptchaChallenge(type=self.type, secret=secret, payload=payload)

    def verify(self, secret: dict[str, Any], answer: Any, difficulty: str = "normal") -> bool:
        # 内嵌 PoW 必须无条件校验：裸字符串答案不得绕过算力轴
        if secret.get("pow"):
            if not isinstance(answer, dict):
                return False
            if not PowBackend().verify(secret["pow"], answer.get("pow_answer")):
                return False
        value = answer.get("code") if isinstance(answer, dict) else answer
        if not isinstance(value, str):
            return False
        expected = str(secret.get("answer") or "")
        # 按字节比较：compare_digest 对含非 ASCII 的 str 抛 TypeError，而答案是
        # 客户端可控字段，非 ASCII 提交必须判为不通过（契约：任何类型/字段异常都不通过）
        return bool(expected) and secrets.compare_digest(
            value.strip().lower().encode("utf-8", "surrogatepass"),
            expected.encode("utf-8", "surrogatepass"),
        )
