#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""captcha app 对外服务契约层。

其他 app 需要使用验证码能力时，只允许从本模块导入：

- ``InteractiveCaptcha``：统一题型编排（挑战 / 校验 / ticket 消费 / 音频）；
- ``build_captcha_meta`` / ``enabled_captcha_types``：能力清单投影。

禁止直接 import ``captcha.backends`` 等内部实现，避免 app 间横向依赖扩散。
实际实现按「挑战 / 校验 / 票据」分段落在同级模块（``services_challenge`` /
``services_verify`` / ``services_ticket``）里，本模块只做组合与再导出，
保证 ``InteractiveCaptcha`` 的类名、方法签名与导入路径不变。
"""

from captcha.errors import CaptchaInvalidError, CaptchaServiceError
from captcha.meta import (
    build_captcha_meta,
    enabled_captcha_types,
    preview_image_captcha,
    preview_interactive_challenge,
)
from captcha.services_challenge import ChallengeMixin
from captcha.services_ticket import TicketMixin
from captcha.services_verify import VerifyMixin


class InteractiveCaptcha(ChallengeMixin, VerifyMixin, TicketMixin):
    """交互式验证码编排：生成挑战 -> 服务端校验 -> 签发一次性签名 ticket。"""


__all__ = [
    "CaptchaInvalidError",
    "CaptchaServiceError",
    "InteractiveCaptcha",
    "build_captcha_meta",
    "enabled_captcha_types",
    "preview_image_captcha",
    "preview_interactive_challenge",
]
