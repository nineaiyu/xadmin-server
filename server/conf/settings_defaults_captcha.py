#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""验证码风险告警默认值（窗口统计 + 去重 + 通知配额）。

从 settings_defaults.py 拆出的独立小域：告警阈值/配额调整不影响其它安全键，
也避免主默认值字典继续逼近单文件行数门禁。
"""

CAPTCHA_ALERT_DEFAULTS = {
    # 告警（接既有通知渠道）：窗口内拦截率异常 / 同 IP 挑战突增
    "CAPTCHA_ALERT_ENABLED": True,
    "CAPTCHA_ALERT_WINDOW_MINUTES": 10,
    "CAPTCHA_ALERT_DENY_RATE": 0.5,
    "CAPTCHA_ALERT_MIN_SAMPLES": 50,
    # 每窗口全局告警上限（0 = 不限）：防海量不同 IP 造成通知风暴，超限合并一条汇总
    "CAPTCHA_ALERT_MAX_PER_WINDOW": 10,
}
