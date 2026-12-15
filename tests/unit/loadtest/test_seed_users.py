# -*- coding: utf-8 -*-
"""压测种子用户的物理清理：软删行不得占住 username 唯一约束。"""

import pytest

from identity.models import UserInfo
from loadtest.seed_users import PERF_PREFIX, wipe_seed_users

pytestmark = pytest.mark.django_db


def test_wipe_seed_users_removes_soft_deleted_rows():
    user = UserInfo.objects.create_user(username=f"{PERF_PREFIX}soft_deleted")
    user.delete()  # 软删：默认管理器看不到，但唯一索引仍占位
    assert not UserInfo.objects.filter(pk=user.pk).exists()
    assert UserInfo.all_objects.filter(pk=user.pk).exists()

    deleted = wipe_seed_users()

    assert deleted == 1
    assert not UserInfo.all_objects.filter(pk=user.pk).exists()


def test_wipe_seed_users_keeps_non_seed_users():
    keeper = UserInfo.objects.create_user(username="keep_me")

    wipe_seed_users()

    assert UserInfo.objects.filter(pk=keeper.pk).exists()
