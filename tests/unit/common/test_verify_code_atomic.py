# -*- coding: utf-8 -*-
"""验证码校验的原子一次性（防「同码双花」）。

背景：``SendAndVerifyCodeUtil.verify`` 原先是 get → 常量时间比较 → delete 三步，
并发提交同一邮件/短信码时每个请求都能通过比较并各自放行（一码多用）；内核已有
``common/cache/storage.atomic_get_delete``（add 互斥标记 + get/delete），这里把它
用在成功路径上，并钉死三条语义：

1. 并发提交同一码只有一方通过，其余方按「已过期/已使用」拒绝；
2. 输错不消费验证码（可重试语义不变，不能被并发修复误伤）；
3. 成功校验后重新发码可立即校验（互斥标记必须随成功清理释放，否则新码在标记
   TTL 内会被一律判成已使用）。

同文件还守护发送侧：``SendAndVerifyCodeUtil.__rata`` 原先是 ``cache.get`` 检查后
在 ``__send`` 里 ``cache.set``，并发发码的两个请求会同时通过检查；改为 ``cache.add``
原子占位后只允许一方真正发出。
"""

import threading

import pytest
from django.core.cache import cache

from common.cache.storage import ATOMIC_CONSUME_MARKER_SUFFIX
from common.utils.verify_code import CodeError, CodeExpired, CodeSendOverRate, SendAndVerifyCodeUtil

pytestmark = pytest.mark.django_db


def _issue(target, code):
    """直接向缓存写入验证码（dryrun：不触发真实投递）。"""
    SendAndVerifyCodeUtil(target, code=code, backend="email", dryrun=True).gen_and_send()
    return code


class TestVerifyIsAtomic:
    def test_marker_held_means_already_consumed(self):
        """互斥标记已被占（并发方正在消费）：后到者必须判已使用，不得二次放行。"""
        util = SendAndVerifyCodeUtil("verify_marker_held")
        _issue("verify_marker_held", "123456")
        assert cache.add(f"{util.key}{ATOMIC_CONSUME_MARKER_SUFFIX}", 1, 60)

        with pytest.raises(CodeExpired):
            SendAndVerifyCodeUtil("verify_marker_held").verify("123456")

    def test_concurrent_verify_single_winner(self):
        _issue("verify_concurrent", "654321")
        outcomes: list[object] = []
        lock = threading.Lock()
        barrier = threading.Barrier(8)

        def worker() -> None:
            barrier.wait()
            try:
                outcome: object = SendAndVerifyCodeUtil("verify_concurrent").verify("654321")
            except CodeExpired:
                outcome = "expired"
            except CodeError:
                outcome = "error"
            with lock:
                outcomes.append(outcome)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        # 恰好一个赢家：并发的八个校验只有一方放行（重放窗口关闭）
        assert outcomes.count(True) == 1, outcomes
        assert all(item is True or item == "expired" for item in outcomes), outcomes


class TestRetrySemanticsPreserved:
    def test_wrong_code_does_not_consume(self):
        """输错不消费验证码：改正后仍可成功（与并发修复前的重试语义一致）。"""
        _issue("verify_retry", "123456")

        with pytest.raises(CodeError):
            SendAndVerifyCodeUtil("verify_retry").verify("999999")

        assert SendAndVerifyCodeUtil("verify_retry").verify("123456") is True

    def test_marker_released_after_success(self):
        """成功校验后同目标重新发码可立即校验（标记不残留）。"""
        target = "verify_resend"
        _issue(target, "111111")
        assert SendAndVerifyCodeUtil(target).verify("111111") is True

        _issue(target, "222222")
        assert SendAndVerifyCodeUtil(target).verify("222222") is True

    def test_failed_attempts_survive_resend(self):
        """重发不重置失败计数：防止用「重发」无限刷新试码次数。"""
        target = "verify_resend_attempts"
        util = SendAndVerifyCodeUtil(target, code="123456", backend="email", dryrun=True)
        util.gen_and_send()
        for _ in range(4):
            with pytest.raises(CodeError):
                SendAndVerifyCodeUtil(target).verify("000000")

        # 模拟重发新码（直接写缓存避开发送限流；重发路径本身不改失败计数）
        cache.set(util.key, "654321", util.timeout)
        with pytest.raises(CodeError):
            SendAndVerifyCodeUtil(target).verify("111111")

        # 第 5 次失败已作废当前码：新码正确也判过期（计数若被重发清零，这里会通过）
        with pytest.raises(CodeExpired):
            SendAndVerifyCodeUtil(target).verify("654321")


class TestSendRateIsAtomic:
    """发送间隔限流必须是原子占位：并发发码只允许一方真正发出。"""

    def test_concurrent_send_single_winner(self):
        """先查后写会放行全部并发请求；原子占位下只有一方发出，其余按限流拒绝。"""
        target = "send_rate_concurrent"
        outcomes: list[str] = []
        lock = threading.Lock()
        barrier = threading.Barrier(8)

        def worker() -> None:
            barrier.wait()
            try:
                SendAndVerifyCodeUtil(target, code="123456", backend="email", dryrun=True).gen_and_send()
                outcome = "sent"
            except CodeSendOverRate:
                outcome = "over_rate"
            with lock:
                outcomes.append(outcome)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        assert outcomes.count("sent") == 1, outcomes
        assert outcomes.count("over_rate") == 7, outcomes

    def test_rate_window_released_after_verify_success(self):
        """校验成功后限流键随清码一起释放：下一次发码立即可用，不必等满间隔。"""
        target = "send_rate_after_verify"
        _issue(target, "112233")
        with pytest.raises(CodeSendOverRate):
            _issue(target, "445566")

        assert SendAndVerifyCodeUtil(target).verify("112233") is True
        _issue(target, "778899")
        assert SendAndVerifyCodeUtil(target).verify("778899") is True

    def test_rate_window_released_after_send_failure(self, monkeypatch):
        """发送失败同样释放限流键：一条没送出的验证码不该让用户等满整个间隔。"""

        class _BrokenSender:
            @staticmethod
            def apply_async(*args, **kwargs):
                raise RuntimeError("smtp down")

        target = "send_rate_after_failure"
        monkeypatch.setattr("common.utils.verify_code.send_mail_async", _BrokenSender)
        with pytest.raises(RuntimeError):
            SendAndVerifyCodeUtil(target, code="101010", backend="email").gen_and_send()

        monkeypatch.undo()
        _issue(target, "202020")
        assert SendAndVerifyCodeUtil(target).verify("202020") is True
