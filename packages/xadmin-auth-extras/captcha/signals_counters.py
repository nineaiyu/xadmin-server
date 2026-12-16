#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""验证码风险信号（旁路面）：轨迹特征 / 速率 / 账号失败 / 历史信誉 / 挑战计数。

由 ``captcha/signals.py`` 按职责拆出的「计数 / 信誉」半区：缓存键前缀常量与全部
读写缓存的信号函数都在本模块。所有函数要么是纯计算（轨迹特征），要么只做缓存
自增 / 读取；缓存不可用时一律 fail-open（返回「未命中」），不向调用方抛异常。
信号一律映射为布尔命中，由 ``captcha/risk.py`` 按 DB 规则表加权。

哈希口径不在本模块重造：``hash_value`` / ``hash_ip`` 一律从 ``captcha.signals_env``
导入（单向依赖，env 模块不反向依赖本模块）。调用面不变：``captcha.signals``
门面再导出本模块全部名字。
"""

from typing import Any

from django.core.cache import cache

from captcha import cache as captcha_cache
from captcha.signals_env import hash_ip, hash_value

#: 挑战速率 / 指纹并发 / 历史信誉的缓存前缀（TTL 见各函数）
FREQ_IP_PREFIX = "captcha_freq_ip"
FREQ_FP_PREFIX = "captcha_freq_fp"
HIST_PREFIX = "captcha_hist"
ACCT_FAIL_PREFIX = "captcha_acct_fail"
PHASE_CHALLENGE_PREFIX = "captcha_phase_challenge"
PHASE_VERIFY_PREFIX = "captcha_phase_verify"
TYPE_MIX_PREFIX = "captcha_type_mix"
AUDIO_PREFIX = "captcha_audio"
TICKET_RATE_PREFIX = "captcha_ticket_rate"
SPREAD_IP_PREFIX = "captcha_spread_ip"
SPREAD_FP_PREFIX = "captcha_spread_fp"


def track_metrics(track: Any, input_mode: str = "") -> dict[str, Any]:
    """轨迹特征：直线度 / 速度方差 / 时长 / 最大速度；键盘操作单独标记。"""
    points = [p for p in (track or []) if isinstance(p, dict)]
    result: dict[str, Any] = {
        "points": len(points),
        "duration_ms": 0,
        "straightness": 0.0,
        "speed_variance": 1.0,
        "max_speed": 0.0,
        "keyboard": str(input_mode or "").lower() == "keyboard",
    }
    if len(points) < 2:
        return result
    try:
        times = [float(p.get("t") or 0) for p in points]
        xs = [float(p.get("x") or 0) for p in points]
        ys = [float(p.get("y") or 0) for p in points]
    except (TypeError, ValueError):
        return result
    duration = max(times) - min(times)
    path = sum(((xs[i + 1] - xs[i]) ** 2 + (ys[i + 1] - ys[i]) ** 2) ** 0.5 for i in range(len(points) - 1))
    displacement = ((xs[-1] - xs[0]) ** 2 + (ys[-1] - ys[0]) ** 2) ** 0.5
    speeds = []
    for i in range(len(points) - 1):
        dt = max(times[i + 1] - times[i], 1.0)
        speeds.append(((xs[i + 1] - xs[i]) ** 2 + (ys[i + 1] - ys[i]) ** 2) ** 0.5 / dt)
    mean = sum(speeds) / len(speeds) if speeds else 0.0
    variance = sum((s - mean) ** 2 for s in speeds) / len(speeds) if speeds else 0.0
    result.update(
        duration_ms=int(duration),
        straightness=round(displacement / path, 4) if path else 0.0,
        speed_variance=round(variance, 4),
        max_speed=round(max(speeds) if speeds else 0.0, 4),
    )
    return result


def track_signals(metrics: dict[str, Any], complex_type: bool = True) -> dict[str, bool]:
    """轨迹规则命中；键盘路径不参与任何「像脚本」的扣分。"""
    if metrics.get("keyboard"):
        return {"track_straight": False, "track_uniform": False, "track_toofast": False, "track_teleport": False}
    return {
        "track_straight": float(metrics.get("straightness") or 0) > 0.98,
        "track_uniform": metrics.get("speed_variance") is not None and float(metrics["speed_variance"]) < 0.5,
        "track_toofast": complex_type and 0 < int(metrics.get("duration_ms") or 0) < 400,
        "track_teleport": float(metrics.get("max_speed") or 0) > 50,
    }


def freq_ip_hit(ip: str, limit: int = 10, window: int = 60) -> bool:
    """同 IP 挑战速率：挑战入口自增，超过窗口阈值即命中。"""
    key = f"{FREQ_IP_PREFIX}_{hash_ip(ip)}"
    try:
        return captcha_cache.incr_counter(key, window) > limit
    except Exception:  # noqa: BLE001 缓存不可用 = 无法判定（不误伤）
        return False


def freq_fp_hit(fp: str, limit: int = 3, window: int = 60) -> bool:
    key = f"{FREQ_FP_PREFIX}_{fp}"
    if not fp:
        return False
    try:
        return captcha_cache.incr_counter(key, window) > limit
    except Exception:  # noqa: BLE001
        return False


def account_fail_count(account: str) -> int:
    if not account:
        return 0
    try:
        return int(cache.get(f"{ACCT_FAIL_PREFIX}_{hash_value(account)}", 0) or 0)
    except Exception:  # noqa: BLE001
        return 0


def record_account_fail(account: str, window: int = 900) -> None:
    if not account:
        return
    key = f"{ACCT_FAIL_PREFIX}_{hash_value(account)}"
    try:
        captcha_cache.incr_counter(key, window)
    except Exception:  # noqa: BLE001
        pass


def hist_good_hit(fp: str) -> bool:
    """历史信誉：同指纹 7 天内成功 ≥3 且无失败（负分项）。"""
    if not fp:
        return False
    try:
        data = cache.get(f"{HIST_PREFIX}_{fp}") or {}
        return int(data.get("success", 0) or 0) >= 3 and int(data.get("fail", 0) or 0) == 0
    except Exception:  # noqa: BLE001
        return False


def record_hist(fp: str, success: bool, window: int = 7 * 24 * 3600) -> None:
    if not fp:
        return
    key = f"{HIST_PREFIX}_{fp}"
    try:
        data = dict(cache.get(key) or {})
        data["success" if success else "fail"] = int(data.get("success" if success else "fail", 0)) + 1
        cache.set(key, data, window)
    except Exception:  # noqa: BLE001
        pass


def _counter(key: str, window: int = 600) -> int:
    try:
        return captcha_cache.incr_counter(key, window)
    except Exception:  # noqa: BLE001
        return 0


def record_challenge(ip: str, fp: str = "", captcha_type: str = "") -> None:
    """挑战期计数：abandon 比、题型固定化、IP/指纹扩散。"""
    if ip:
        _counter(f"{PHASE_CHALLENGE_PREFIX}_{hash_ip(ip)}")
    if ip and captcha_type:
        key = f"{TYPE_MIX_PREFIX}_{hash_ip(ip)}"
        try:
            data = dict(cache.get(key) or {})
            data[captcha_type] = int(data.get(captcha_type, 0) or 0) + 1
            data["_total"] = int(data.get("_total", 0) or 0) + 1
            cache.set(key, data, 600)
        except Exception:  # noqa: BLE001
            pass
    if ip and fp:
        _spread_add(f"{SPREAD_IP_PREFIX}_{hash_ip(ip)}", fp)
        _spread_add(f"{SPREAD_FP_PREFIX}_{fp}", hash_ip(ip))


def record_verify(ip: str) -> None:
    if ip:
        _counter(f"{PHASE_VERIFY_PREFIX}_{hash_ip(ip)}")


def record_audio(ip: str) -> None:
    if ip:
        _counter(f"{AUDIO_PREFIX}_{hash_ip(ip)}")


def record_ticket_consume(ip: str) -> None:
    if ip:
        _counter(f"{TICKET_RATE_PREFIX}_{hash_ip(ip)}")


def _spread_add(key: str, value: str) -> int:
    try:
        client = cache.client.get_client()
        client.sadd(key, value)
        client.expire(key, 600)
        return int(client.scard(key))
    except Exception:  # noqa: BLE001 非 Redis / 故障 = 不判定
        return 0


def _spread_count(key: str) -> int:
    try:
        return int(cache.client.get_client().scard(key))
    except Exception:  # noqa: BLE001
        return 0


def challenge_abandon_hit(ip: str) -> bool:
    if not ip:
        return False
    try:
        challenges = int(cache.get(f"{PHASE_CHALLENGE_PREFIX}_{hash_ip(ip)}", 0) or 0)
        verifies = int(cache.get(f"{PHASE_VERIFY_PREFIX}_{hash_ip(ip)}", 0) or 0)
        return challenges >= 10 and challenges > max(verifies, 1) * 5
    except Exception:  # noqa: BLE001
        return False


def type_fixation_hit(ip: str) -> bool:
    if not ip:
        return False
    try:
        data = dict(cache.get(f"{TYPE_MIX_PREFIX}_{hash_ip(ip)}") or {})
        total = int(data.pop("_total", 0) or 0)
        if total < 10 or not data:
            return False
        return max(int(value or 0) for value in data.values()) / total >= 0.9
    except Exception:  # noqa: BLE001
        return False


def audio_abuse_hit(ip: str) -> bool:
    if not ip:
        return False
    try:
        return int(cache.get(f"{AUDIO_PREFIX}_{hash_ip(ip)}", 0) or 0) > 20
    except Exception:  # noqa: BLE001
        return False


def ticket_velocity_hit(ip: str) -> bool:
    if not ip:
        return False
    try:
        return int(cache.get(f"{TICKET_RATE_PREFIX}_{hash_ip(ip)}", 0) or 0) > 5
    except Exception:  # noqa: BLE001
        return False


def ip_fp_spread_hit(ip: str, limit: int = 5) -> bool:
    return bool(ip) and _spread_count(f"{SPREAD_IP_PREFIX}_{hash_ip(ip)}") > limit


def fp_ip_spread_hit(fp: str, limit: int = 5) -> bool:
    return bool(fp) and _spread_count(f"{SPREAD_FP_PREFIX}_{fp}") > limit
