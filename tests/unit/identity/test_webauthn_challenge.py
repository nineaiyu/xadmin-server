# -*- coding: utf-8 -*-
"""Passkey 挑战值的一次性消费（并发单胜者 + 下一次挑战不受影响）。

背景：``consume_challenge`` 原先是 get → 常量时间比较 → delete 三步，并发提交同一
挑战时两个请求都能通过比较并各自放行（挑战重放）。改为复用内核
``common.cache.storage.atomic_get_delete``（add 互斥标记 + get/delete）后钉死三条语义：

1. 并发消费同一挑战只有一方成功，其余方按已消费拒绝；
2. 提交错误的挑战值不消费合法挑战（不能让攻击者用错值烧掉对方的挑战）；
3. 消费成功后互斥标记必须释放——挑战键按用户 + 场景复用，标记残留会让下一次挑战
   在标记 TTL 内被一律判成已消费。
"""

import threading
from types import SimpleNamespace

import pytest

from identity.utils.webauthn import SCENE_AUTHENTICATE, SCENE_REGISTER, consume_challenge, generate_challenge

pytestmark = pytest.mark.django_db


class TestConsumeChallengeIsAtomic:
    def test_concurrent_consume_single_winner(self):
        user = SimpleNamespace(pk=910001)
        challenge = generate_challenge(user, SCENE_REGISTER)
        outcomes: list[bool] = []
        lock = threading.Lock()
        barrier = threading.Barrier(8)

        def worker() -> None:
            barrier.wait()
            result = consume_challenge(user, SCENE_REGISTER, challenge)
            with lock:
                outcomes.append(result)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        assert outcomes.count(True) == 1, outcomes
        assert outcomes.count(False) == 7, outcomes

    def test_mismatch_does_not_consume(self):
        user = SimpleNamespace(pk=910002)
        challenge = generate_challenge(user, SCENE_AUTHENTICATE)

        assert consume_challenge(user, SCENE_AUTHENTICATE, "not-the-challenge") is False
        # 不匹配不消费：正确挑战值随后仍可用
        assert consume_challenge(user, SCENE_AUTHENTICATE, challenge) is True

    def test_next_challenge_consumable_after_success(self):
        user = SimpleNamespace(pk=910003)
        first = generate_challenge(user, SCENE_AUTHENTICATE)
        assert consume_challenge(user, SCENE_AUTHENTICATE, first) is True

        # 互斥标记已释放：同一用户 + 场景的下一次挑战可正常消费
        second = generate_challenge(user, SCENE_AUTHENTICATE)
        assert consume_challenge(user, SCENE_AUTHENTICATE, second) is True
