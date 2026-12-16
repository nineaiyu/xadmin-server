#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""验证码风险信号（环境面）：指纹 / 环境包一致性 / UA 分类 / 网络判定。

由 ``captcha/signals.py`` 按职责拆出的「环境 / 指纹 / 网络」半区：全部为纯函数
（只读配置与摘要，不读写缓存），信号一律映射为布尔命中，由 ``captcha/risk.py``
按 DB 规则表加权，保证「可解释、可单独关闭、可改分」。
隐私口径：只处理摘要与类别，不落明文 IP / UA / 账号。

调用面不变：``captcha.signals`` 门面再导出本模块全部名字。
"""

import hashlib
import ipaddress
import json
import re
from typing import Any

from django.conf import settings

ENV_VERSION = 1

_MOBILE_RE = re.compile(r"Mobile|Android|iPhone|iPad|iPod", re.I)
_CHROME_RE = re.compile(r"Chrome/|Chromium/|Edg/|OPR/", re.I)


def fp_salt() -> str:
    """指纹/网段哈希盐：显式配置优先，否则由票据密钥派生（换盐即断历史关联）。"""
    configured = str(getattr(settings, "CAPTCHA_FP_SALT", "") or "").strip()
    if configured:
        return configured
    from captcha.tickets import _derived_secret

    return _derived_secret()


def hash_value(value: str) -> str:
    """加盐 SHA-256；空值返回空串（不产生可关联的固定哈希）。"""
    value = str(value or "").strip()
    if not value:
        return ""
    return hashlib.sha256(f"{fp_salt()}|{value}".encode()).hexdigest()


def hash_ip(ip: str) -> str:
    """IP 按 /24（IPv4）或 /64（IPv6）前缀哈希：保留网段信号，不可反推个体。"""
    ip = str(ip or "").strip()
    if not ip:
        return ""
    try:
        addr = ipaddress.ip_address(ip)
        network = (
            ipaddress.ip_network(f"{addr}/24", strict=False)
            if addr.version == 4
            else ipaddress.ip_network(f"{addr}/64", strict=False)
        )
        return hash_value(str(network))
    except ValueError:
        return hash_value(ip)


def _screen_dict(env: Any) -> dict[str, Any]:
    """``env.screen`` 必须为对象；畸形值一律按空对象处理（客户端可传任意结构）。"""
    if not isinstance(env, dict):
        return {}
    screen = env.get("screen")
    return screen if isinstance(screen, dict) else {}


def _as_int(value: Any) -> int:
    """宽松转 int：非数值 / 布尔 / 溢出值一律按 0（信号层不得抛异常）。"""
    if isinstance(value, bool) or value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


def _as_float(value: Any) -> float:
    if isinstance(value, bool) or value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0


def fingerprint(env: Any, ua: str = "") -> str:
    """客户端指纹 = 环境摘要 + UA 大类的哈希（不含明文）。"""
    if not isinstance(env, dict):
        return hash_value(ua)
    screen = _screen_dict(env)
    parts = [
        str(env.get("timezone") or ""),
        str(env.get("language") or ""),
        str(screen.get("width") or ""),
        str(screen.get("height") or ""),
        str(screen.get("dpr") or ""),
        str(env.get("cores") or ""),
        str(env.get("touch") or ""),
        str(env.get("canvas") or ""),
        str(env.get("webgl") or ""),
        classify_ua(ua),
    ]
    return hash_value("|".join(parts))


def classify_ua(ua: str) -> str:
    if not ua:
        return "other"
    if re.search(r"Headless", ua, re.I):
        return "headless"
    if _MOBILE_RE.search(ua):
        return "mobile"
    if "Mozilla" in ua or "Chrome" in ua or "Safari" in ua:
        return "desktop"
    return "other"


def _primary_language(value: str) -> str:
    return str(value or "").split(",")[0].split(";")[0].strip().lower().replace("_", "-")


def env_signals(env: Any, ua: str = "", accept_language: str = "", sec_ch_ua: str = "") -> dict[str, bool]:
    """环境包与服务端旁路的一致性信号。"""
    data = env if isinstance(env, dict) else {}
    screen = _screen_dict(data)
    language = str(data.get("language") or "")
    timezone_name = str(data.get("timezone") or "")
    width = _as_int(screen.get("width"))
    height = _as_int(screen.get("height"))
    dpr = _as_float(screen.get("dpr"))
    contradiction = False
    try:
        from zoneinfo import ZoneInfo

        if timezone_name:
            ZoneInfo(timezone_name)
    except Exception:  # noqa: BLE001 非法时区即矛盾
        contradiction = True
    if (width and not 320 <= width <= 10000) or (height and not 240 <= height <= 10000):
        contradiction = True
    if dpr and not 0.5 <= dpr <= 5:
        contradiction = True
    client_lang = _primary_language(language)
    server_lang = _primary_language(accept_language)
    if client_lang and server_lang and client_lang != server_lang:
        contradiction = True
    return {
        "env_missing": data.get("v") != ENV_VERSION,
        "env_headless": bool(data.get("webdriver")) or bool(re.search(r"Headless", ua or "", re.I)),
        "env_contradiction": contradiction,
        "ua_mismatch": bool(_CHROME_RE.search(ua or "")) and not bool(sec_ch_ua),
    }


def is_headless(ua: str) -> bool:
    return bool(re.search(r"Headless", ua or "", re.I))


def in_cidrs(ip: str, raw: str) -> bool:
    """IP 是否命中逗号分隔 CIDR 清单（空清单恒 False）。"""
    ip = str(ip or "").strip()
    if not ip or not raw:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for item in str(raw).split(","):
        item = item.strip()
        if not item:
            continue
        try:
            if addr in ipaddress.ip_network(item, strict=False):
                return True
        except ValueError:
            continue
    return False


def xff_inconsistent(meta: Any) -> bool:
    """X-Forwarded-For 链路一致性（仅在配置了可信代理清单时判定，避免误伤）。

    - 未配置 ``TRUSTED_PROXY_IPS``：无法判断，恒 False；
    - 直连地址不在可信代理清单却携带 XFF：头不可信（伪造）；
    - 可信代理转发但链中存在非法地址：链路异常。
    """
    xff = str((meta or {}).get("HTTP_X_FORWARDED_FOR") or "").strip()
    if not xff:
        return False
    from common.settings_contract import kernel_setting

    trusted = kernel_setting("TRUSTED_PROXY_IPS") or []
    if not trusted:
        return False
    remote = str((meta or {}).get("REMOTE_ADDR") or "").strip()
    try:
        trusted_networks = [ipaddress.ip_network(str(item), strict=False) for item in trusted]
        remote_addr = ipaddress.ip_address(remote)
    except ValueError:
        return True
    if not any(remote_addr in network for network in trusted_networks):
        return True
    for hop in xff.split(","):
        try:
            ipaddress.ip_address(hop.strip())
        except ValueError:
            return True
    return False


def is_private_ip(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(str(ip or "").strip())
    except ValueError:
        return False
    return addr.is_private or addr.is_loopback


def env_version(env: Any) -> str:
    if not isinstance(env, dict):
        return ""
    return str(env.get("v") or "")


def dump_digest(value: Any) -> str:
    """调试/测试用的稳定摘要（不落原始环境包）。"""
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:16]
