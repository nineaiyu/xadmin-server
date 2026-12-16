# -*- coding: utf-8 -*-
"""captcha.signals 按职责拆分守护：旧导入面不变、实现落在新模块、门面无重复定义。

拆分口径：环境/指纹/网络在 ``captcha.signals_env``、计数/信誉在 ``captcha.signals_counters``，
``captcha.signals`` 只做门面再导出。守护点是「行为与调用面逐字节等价」：

- 旧路径 ``captcha.signals`` 的全部公共名（含缓存键前缀常量）仍可导入，且与拆分模块
  是同一对象（不是第二份实现）；
- 实现归属由 ``__module__`` 固定，门面不再定义任何函数 / 常量（防实现回流）；
- 缓存键前缀字面量固定（键名漂移 = 在线数据失联，属于静默回归）；
- 关键纯函数与阈值语义不变量（指纹确定性、网段哈希、键盘轨迹豁免、放弃率阈值）。
"""

import ast
import inspect
from pathlib import Path

from django.core.cache import cache

from captcha import signals, signals_counters, signals_env

#: 拆分后实现落在 ``signals_env`` 的名字（门面只再导出）
ENV_NAMES = [
    "ENV_VERSION",
    "classify_ua",
    "dump_digest",
    "env_signals",
    "env_version",
    "fingerprint",
    "fp_salt",
    "hash_ip",
    "hash_value",
    "in_cidrs",
    "is_headless",
    "is_private_ip",
    "xff_inconsistent",
]

#: 拆分后实现落在 ``signals_counters`` 的名字（门面只再导出）
COUNTERS_NAMES = [
    "ACCT_FAIL_PREFIX",
    "AUDIO_PREFIX",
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
    "fp_ip_spread_hit",
    "freq_fp_hit",
    "freq_ip_hit",
    "hist_good_hit",
    "ip_fp_spread_hit",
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
]

#: 缓存键前缀字面量：对外可观测的数据契约，改名即历史计数失联
PREFIX_VALUES = {
    "FREQ_IP_PREFIX": "captcha_freq_ip",
    "FREQ_FP_PREFIX": "captcha_freq_fp",
    "HIST_PREFIX": "captcha_hist",
    "ACCT_FAIL_PREFIX": "captcha_acct_fail",
    "PHASE_CHALLENGE_PREFIX": "captcha_phase_challenge",
    "PHASE_VERIFY_PREFIX": "captcha_phase_verify",
    "TYPE_MIX_PREFIX": "captcha_type_mix",
    "AUDIO_PREFIX": "captcha_audio",
    "TICKET_RATE_PREFIX": "captcha_ticket_rate",
    "SPREAD_IP_PREFIX": "captcha_spread_ip",
    "SPREAD_FP_PREFIX": "captcha_spread_fp",
}

PUBLIC_NAMES = ENV_NAMES + COUNTERS_NAMES

#: 模块级私有件（拆分前就在同一模块，保留可访问性以免外部引用断链）
PRIVATE_NAMES = [
    "_CHROME_RE",
    "_MOBILE_RE",
    "_as_float",
    "_as_int",
    "_counter",
    "_primary_language",
    "_screen_dict",
    "_spread_add",
    "_spread_count",
]


def _module_defs(path: str) -> set[str]:
    """模块顶层函数定义名集合。"""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    return {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


class TestImportSurface:
    def test_legacy_import_surface_is_complete(self):
        for name in PUBLIC_NAMES:
            assert hasattr(signals, name), f"captcha.signals 缺少 {name}"
        for name in PRIVATE_NAMES:
            assert hasattr(signals, name), f"captcha.signals 缺少 {name}"

    def test_all_covers_public_names(self):
        assert set(signals.__all__) == set(PUBLIC_NAMES)

    def test_env_version_constant_unchanged(self):
        assert signals.ENV_VERSION == 1
        assert signals_env.ENV_VERSION == 1

    def test_cache_key_prefixes_unchanged(self):
        for name, value in PREFIX_VALUES.items():
            assert getattr(signals, name) == value, f"{name} 缓存键前缀被改动"
            assert getattr(signals_counters, name) == value


class TestImplementationOwnership:
    def test_env_names_live_in_signals_env(self):
        for name in ENV_NAMES:
            obj = getattr(signals, name)
            if inspect.isfunction(obj):
                assert obj.__module__ == "captcha.signals_env", f"{name} 不在 signals_env"

    def test_counter_names_live_in_signals_counters(self):
        for name in COUNTERS_NAMES:
            obj = getattr(signals, name)
            if inspect.isfunction(obj):
                assert obj.__module__ == "captcha.signals_counters", f"{name} 不在 signals_counters"

    def test_reexports_are_same_objects_not_second_implementations(self):
        for name in ENV_NAMES:
            assert getattr(signals, name) is getattr(signals_env, name)
        for name in COUNTERS_NAMES:
            assert getattr(signals, name) is getattr(signals_counters, name)
        for name in PRIVATE_NAMES:
            owner = signals_env if hasattr(signals_env, name) else signals_counters
            assert getattr(signals, name) is getattr(owner, name)

    def test_facade_defines_nothing(self):
        tree = ast.parse(Path(signals.__file__).read_text(encoding="utf-8"))
        defined: set[str] = set()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defined.add(node.name)
            if isinstance(node, ast.Assign):
                defined.update(target.id for target in node.targets if isinstance(target, ast.Name))
        # 门面只允许 __all__ 这一处赋值
        assert defined <= {"__all__"}, f"门面回流了实现：{sorted(defined - {'__all__'})}"
        assert not (defined & set(PUBLIC_NAMES))

    def test_split_modules_do_not_duplicate_definitions(self):
        assert _module_defs(signals_env.__file__).isdisjoint(_module_defs(signals_counters.__file__))

    def test_split_modules_exist(self):
        assert Path(signals_env.__file__).is_file()
        assert Path(signals_counters.__file__).is_file()


class TestPureFunctionInvariants:
    def test_fingerprint_is_deterministic(self):
        env = {
            "v": 1,
            "timezone": "Asia/Shanghai",
            "language": "zh-CN",
            "screen": {"width": 1920, "height": 1080, "dpr": 2},
            "cores": 8,
            "touch": False,
            "canvas": "canvas-hash",
            "webgl": "webgl-hash",
        }
        ua = "Mozilla/5.0 Chrome/126.0 Safari/537.36"
        first = signals.fingerprint(env, ua)
        assert first
        assert first == signals.fingerprint(dict(env), ua)
        assert first != signals.fingerprint({**env, "screen": {**env["screen"], "width": 1366}}, ua)
        # 非 dict 环境包退化为 UA 哈希（不抛异常）
        assert signals.fingerprint("x", ua) == signals.hash_value(ua)

    def test_hash_ip_keeps_network_segment_only(self):
        assert signals.hash_ip("") == ""
        # 同 /24 同哈希
        assert signals.hash_ip("192.168.1.10") == signals.hash_ip("192.168.1.99")
        assert signals.hash_ip("192.168.1.10") != signals.hash_ip("192.168.2.10")
        # IPv6 按 /64
        assert signals.hash_ip("2001:db8:1:2::1") == signals.hash_ip("2001:db8:1:2::abcd")
        assert signals.hash_ip("2001:db8:1:2::1") != signals.hash_ip("2001:db8:1:3::1")
        # 非法地址退化为整串哈希
        assert signals.hash_ip("not-an-ip") == signals.hash_value("not-an-ip")

    def test_track_signals_keyboard_branch_is_exempt(self):
        suspicious = {"straightness": 0.999, "speed_variance": 0.01, "duration_ms": 100, "max_speed": 999.0}
        assert signals.track_signals({**suspicious, "keyboard": True}) == {
            "track_straight": False,
            "track_uniform": False,
            "track_toofast": False,
            "track_teleport": False,
        }
        hits = signals.track_signals(suspicious)
        assert all(hits.values())
        # 简单题型不判「过快」
        assert signals.track_signals(suspicious, complex_type=False)["track_toofast"] is False
        # 键盘输入由 track_metrics 标记（大小写不敏感），轨迹点缺失也不抛异常
        assert signals.track_metrics([], "Keyboard")["keyboard"] is True
        assert signals.track_metrics([], "")["keyboard"] is False


class TestChallengeAbandonThreshold:
    """放弃率阈值语义固定为「挑战 ≥10 且 挑战 > max(校验,1)*5」。"""

    IP = "10.201.7.7"

    @staticmethod
    def _clean() -> None:
        try:
            cache.delete_pattern("captcha_*")
        except AttributeError:
            pass

    def setup_method(self):
        self._clean()

    def teardown_method(self):
        self._clean()

    def test_empty_ip_is_not_hit(self):
        assert signals.challenge_abandon_hit("") is False

    def test_threshold_requires_ten_challenges(self):
        for _ in range(9):
            signals.record_challenge(self.IP)
        assert signals.challenge_abandon_hit(self.IP) is False
        signals.record_challenge(self.IP)
        assert signals.challenge_abandon_hit(self.IP) is True

    def test_verify_ratio_releases_the_hit(self):
        for _ in range(10):
            signals.record_challenge(self.IP)
        assert signals.challenge_abandon_hit(self.IP) is True
        signals.record_verify(self.IP)
        assert signals.challenge_abandon_hit(self.IP) is True
        signals.record_verify(self.IP)
        assert signals.challenge_abandon_hit(self.IP) is False
