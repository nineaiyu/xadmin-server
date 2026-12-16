#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""验证码风险信号提取（L0）：客户端环境包 / 轨迹 / 服务端旁路信号。

按职责拆分为两个实现模块，本文件只做门面再导出（导入面、常量与行为完全不变）：

- ``captcha/signals_env.py``：环境版本、指纹与加盐哈希、UA 分类、环境包一致性信号、
  网络判定（CIDR / XFF / 私网）与稳定摘要；
- ``captcha/signals_counters.py``：缓存键前缀常量、轨迹特征、速率 / 账号失败 /
  历史信誉 / 挑战-校验计数与 IP-指纹扩散判定。

既有 ``from captcha import signals`` / ``sig.xxx`` / ``from captcha.signals import xxx``
全部继续可用。信号一律映射为布尔命中，由 ``captcha/risk.py`` 按 DB 规则表加权，
保证「可解释、可单独关闭、可改分」。
隐私口径：只处理摘要与类别，不落明文 IP / UA / 账号。
"""

from captcha.signals_counters import (
    ACCT_FAIL_PREFIX,
    AUDIO_PREFIX,
    FREQ_FP_PREFIX,
    FREQ_IP_PREFIX,
    HIST_PREFIX,
    PHASE_CHALLENGE_PREFIX,
    PHASE_VERIFY_PREFIX,
    SPREAD_FP_PREFIX,
    SPREAD_IP_PREFIX,
    TICKET_RATE_PREFIX,
    TYPE_MIX_PREFIX,
    account_fail_count,
    audio_abuse_hit,
    challenge_abandon_hit,
    fp_ip_spread_hit,
    freq_fp_hit,
    freq_ip_hit,
    hist_good_hit,
    ip_fp_spread_hit,
    record_account_fail,
    record_audio,
    record_challenge,
    record_hist,
    record_ticket_consume,
    record_verify,
    ticket_velocity_hit,
    track_metrics,
    track_signals,
    type_fixation_hit,
)
from captcha.signals_counters import _counter as _counter
from captcha.signals_counters import _spread_add as _spread_add
from captcha.signals_counters import _spread_count as _spread_count
from captcha.signals_env import _CHROME_RE as _CHROME_RE
from captcha.signals_env import _MOBILE_RE as _MOBILE_RE
from captcha.signals_env import (
    ENV_VERSION,
    classify_ua,
    dump_digest,
    env_signals,
    env_version,
    fingerprint,
    fp_salt,
    hash_ip,
    hash_value,
    in_cidrs,
    is_headless,
    is_private_ip,
    xff_inconsistent,
)
from captcha.signals_env import _as_float as _as_float
from captcha.signals_env import _as_int as _as_int
from captcha.signals_env import _primary_language as _primary_language
from captcha.signals_env import _screen_dict as _screen_dict

__all__ = [
    "ACCT_FAIL_PREFIX",
    "AUDIO_PREFIX",
    "ENV_VERSION",
    "FREQ_FP_PREFIX",
    "FREQ_IP_PREFIX",
    "HIST_PREFIX",
    "PHASE_CHALLENGE_PREFIX",
    "PHASE_VERIFY_PREFIX",
    "SPREAD_FP_PREFIX",
    "SPREAD_IP_PREFIX",
    "TICKET_RATE_PREFIX",
    "TYPE_MIX_PREFIX",
    "account_fail_count",
    "audio_abuse_hit",
    "challenge_abandon_hit",
    "classify_ua",
    "dump_digest",
    "env_signals",
    "env_version",
    "fingerprint",
    "fp_ip_spread_hit",
    "fp_salt",
    "freq_fp_hit",
    "freq_ip_hit",
    "hash_ip",
    "hash_value",
    "hist_good_hit",
    "in_cidrs",
    "ip_fp_spread_hit",
    "is_headless",
    "is_private_ip",
    "record_account_fail",
    "record_audio",
    "record_challenge",
    "record_hist",
    "record_ticket_consume",
    "record_verify",
    "ticket_velocity_hit",
    "track_metrics",
    "track_signals",
    "type_fixation_hit",
    "xff_inconsistent",
]
